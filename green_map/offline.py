"""Trabajar sin conexión (2026-12-03): llevarse las capas de Green Map a un
GeoPackage, editarlas en el campo sin red y subir los cambios al volver.

- **Pasar a sin conexión**: `QgsOfflineEditing.convertToOfflineProject` copia
  las capas (con su formulario y su estilo) a un GeoPackage y las cambia en el
  proyecto de QGIS por las locales. Lo que se edita se apunta en las tablas
  `log_*` del GeoPackage. Además, el complemento guarda en él
  (`green_map_ids`) el id de Green Map y la huella (`gm_version`) de cada
  elemento tal como se llevó: con eso sube los cambios y detecta conflictos.
- **Sincronizar**: el complemento sube los cambios con la API (alta, cambio
  solo de lo tocado y borrado), elemento a elemento, y borra del registro lo
  que ya ha subido; si algo falla, sigue sin conexión con lo que falta. Antes
  compara las huellas: si otra persona ha cambiado un elemento que tú también
  has cambiado o borrado, pregunta si sobrescribir o esperar. Al final,
  `QgsOfflineEditing.synchronize` (con el registro ya vacío) vuelve a poner las
  capas conectadas a Green Map.

¿Por qué no subir con `synchronize`? Con capas OAPIF no envía los cambios: el
proveedor no sabe qué elemento del servicio es cada uno si no lo ha descargado
en esa sesión (comprobado con QGIS 3.44, 2026-12-03).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field

from qgis.core import QgsFeatureRequest, QgsJsonExporter, QgsOfflineEditing, QgsProject

from . import api, layers, settings

# Tabla del complemento en el GeoPackage (id de Green Map y huella de cada elemento).
ID_TABLE = "green_map_ids"
VERSION_FIELD = "gm_version"
# Campos que no se suben: la clave del GeoPackage, el id de Green Map y la huella.
_SKIP_FIELDS = {"fid", "id", VERSION_FIELD}


class OfflineError(Exception):
    pass


@dataclass
class Change:
    layer: object
    kind: str  # "add", "update" o "delete"
    fid: int
    id: int | None = None
    version: str | None = None
    attrs: set[str] = field(default_factory=set)
    geometry: bool = False


@dataclass
class SyncResult:
    uploaded: int = 0
    errors: list[str] = field(default_factory=list)
    restored: bool = False


# QGIS apunta lo que se edita sin conexión solo mientras vive un
# QgsOfflineEditing (escucha las capas que se añaden al proyecto): el
# complemento tiene uno toda la sesión, también para los proyectos sin conexión
# que se abren otro día. Si además está activo el complemento «Edición fuera de
# línea» de QGIS, el registro puede salir repetido: aquí se agrupa por elemento.
_EDITING: QgsOfflineEditing | None = None


def editing() -> QgsOfflineEditing:
    global _EDITING
    if _EDITING is None:
        _EDITING = QgsOfflineEditing()
    return _EDITING


def stop() -> None:
    global _EDITING
    if _EDITING is not None:
        _EDITING.deleteLater()
        _EDITING = None


def is_offline_project() -> bool:
    return bool(layers.offline_layers())


def gpkg_path(layer) -> str:
    return layer.source().split("|", 1)[0]


def _log_keys(layer) -> set[str]:
    """Ids con los que el registro de QGIS (`log_layer_ids`) puede nombrar la
    capa: el de la capa original (`remoteLayerId`) o el de la local."""
    return {layer.id(), str(layer.customProperty("remoteLayerId", "") or "")} - {""}


# --- pasar a sin conexión ---------------------------------------------------------------
def go_offline(targets: list, folder: str, file_name: str, suffix: str) -> str:
    """Pasa las capas a sin conexión en `folder/file_name` (GeoPackage).
    Devuelve la ruta del fichero."""
    if not targets:
        raise OfflineError("no_layers")
    if any(layer.isEditable() for layer in targets):
        raise OfflineError("editing")
    for layer in targets:
        # Las capas creadas en paralelo (layers.create_layers) hacen caer la
        # conversión de QGIS: se vuelve a abrir su fuente en este hilo.
        layer.setDataSource(layer.source(), layer.name(), layer.providerType())
    ids = [layer.id() for layer in targets]
    if not editing().convertToOfflineProject(folder, file_name, ids, False,
                                             QgsOfflineEditing.ContainerType.GPKG, suffix):
        raise OfflineError("convert")
    path = f"{folder.rstrip('/').rstrip(chr(92))}/{file_name}"
    record_ids(path)
    return path


def record_ids(path: str) -> int:
    """Apunta el id de Green Map y la huella de cada elemento de las capas sin
    conexión de ese GeoPackage."""
    rows = []
    for layer in layers.offline_layers():
        if gpkg_path(layer).replace("\\", "/") != path.replace("\\", "/"):
            continue
        names = layer.fields().names()
        if "id" not in names:
            continue
        request = QgsFeatureRequest().setFlags(QgsFeatureRequest.Flag.NoGeometry)
        for feature in layer.getFeatures(request):
            version = feature[VERSION_FIELD] if VERSION_FIELD in names else None
            rows.append((layer.id(), feature.id(), _int(feature["id"]), _text(version)))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS green_map_ids "
                   "(layer_id TEXT, fid INTEGER, id INTEGER, version TEXT, PRIMARY KEY (layer_id, fid))")
        db.executemany("INSERT OR REPLACE INTO green_map_ids VALUES (?, ?, ?, ?)", rows)
    return len(rows)


# --- cambios pendientes -------------------------------------------------------------------
def pending_changes(path: str) -> list[Change]:
    """Cambios hechos sin conexión en las capas de ese GeoPackage, por capa y
    elemento."""
    by_layer = {layer.id(): layer for layer in layers.offline_layers()
                if gpkg_path(layer).replace("\\", "/") == path.replace("\\", "/")}
    if not by_layer:
        return []
    with closing(sqlite3.connect(path)) as db, db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "log_layer_ids" not in tables:
            return []
        layer_ids = dict(db.execute("SELECT id, qgis_id FROM log_layer_ids"))

        def rows(sql):
            return db.execute(sql).fetchall() if sql.split(" FROM ")[1].split()[0] in tables else []

        known = {(r[0], r[1]): (r[2], r[3]) for r in rows("SELECT layer_id, fid, id, version FROM green_map_ids")}
        added = rows("SELECT layer_id, fid FROM log_added_features")
        removed = rows("SELECT layer_id, fid FROM log_removed_features")
        updates = rows("SELECT layer_id, fid, attr FROM log_feature_updates")
        geometries = rows("SELECT layer_id, fid FROM log_geometry_updates")

    changes: dict[tuple[str, int], Change] = {}

    by_key = {key: layer for layer in by_layer.values() for key in _log_keys(layer)}

    def change(log_layer, fid, kind) -> Change | None:
        layer = by_key.get(layer_ids.get(log_layer))
        if layer is None:
            return None
        key = (layer.id(), fid)
        if key not in changes:
            feature_id, version = known.get(key, (None, None))
            changes[key] = Change(layer, kind, fid, feature_id, version)
        return changes[key]

    for log_layer, fid in added:
        change(log_layer, fid, "add")
    for log_layer, fid in removed:
        item = change(log_layer, fid, "delete")
        if item is not None:
            item.kind = "delete"
    for log_layer, fid, attr in updates:
        item = change(log_layer, fid, "update")
        if item is not None and 0 <= attr < item.layer.fields().count():
            item.attrs.add(item.layer.fields().at(attr).name())
    for log_layer, fid in geometries:
        item = change(log_layer, fid, "update")
        if item is not None:
            item.geometry = True
    out = []
    for item in changes.values():
        # Añadido y borrado sin conexión: no hay nada que subir.
        if item.kind == "delete" and item.id is None:
            continue
        out.append(item)
    return sorted(out, key=lambda c: (c.layer.name(), c.kind != "add", c.fid))


def find_conflicts(changes: list[Change], authcfg: str | None = None) -> list[Change]:
    """Cambios y borrados de elementos que otra persona ha cambiado (o borrado)
    en Green Map desde que te los llevaste."""
    authcfg = settings.authcfg() if authcfg is None else authcfg
    conflicts = []
    groups: dict[tuple[str, str], list[Change]] = {}
    for item in changes:
        if item.kind == "add" or item.id is None or not item.version:
            continue
        key = (layers.remote_url(item.layer), item.layer.customProperty(layers.PROP_COLLECTION, ""))
        groups.setdefault(key, []).append(item)
    for (url, collection), items in groups.items():
        current = api.versions(url, collection, [i.id for i in items], authcfg)
        conflicts.extend(i for i in items if current.get(str(i.id)) != i.version)
    return conflicts


# --- subir --------------------------------------------------------------------------------
def _feature_json(layer, fid: int) -> dict | None:
    feature = layer.getFeature(fid)
    if not feature.isValid():
        return None
    exporter = QgsJsonExporter(layer)
    exporter.setIncludeGeometry(True)
    return json.loads(exporter.exportFeature(feature))


def upload(changes: list[Change], path: str, authcfg: str | None = None) -> SyncResult:
    """Sube los cambios uno a uno; lo subido sale del registro del GeoPackage."""
    authcfg = settings.authcfg() if authcfg is None else authcfg
    result = SyncResult()
    for item in changes:
        url = layers.remote_url(item.layer)
        collection = item.layer.customProperty(layers.PROP_COLLECTION, "")
        try:
            if item.kind == "delete":
                try:
                    api.delete_item(url, collection, item.id, authcfg)
                except api.ApiError as exc:
                    if exc.status != 404:  # ya no estaba: nada que borrar
                        raise
            else:
                doc = _feature_json(item.layer, item.fid)
                if doc is None:
                    continue
                properties = {k: v for k, v in (doc.get("properties") or {}).items() if k not in _SKIP_FIELDS}
                if item.kind == "add" or item.id is None:
                    new_id = api.create_item(url, collection, {"type": "Feature", "geometry": doc.get("geometry"),
                                                               "properties": properties}, authcfg)
                    _remember(path, item, new_id)
                else:
                    body = {"type": "Feature", "properties": {k: properties.get(k) for k in item.attrs
                                                              if k not in _SKIP_FIELDS}}
                    if item.geometry:
                        body["geometry"] = doc.get("geometry")
                    if body["properties"] or "geometry" in body:
                        api.patch_item(url, collection, item.id, body, authcfg)
            _forget(path, item)
            result.uploaded += 1
        except api.ApiError as exc:
            result.errors.append(f"{item.layer.name()} {item.id or ''}: {exc}".strip())
    return result


def _layer_log_id(db, item: Change) -> int | None:
    for key in _log_keys(item.layer):
        row = db.execute("SELECT id FROM log_layer_ids WHERE qgis_id = ?", (key,)).fetchone()
        if row:
            return row[0]
    return None


def _forget(path: str, item: Change) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        log_id = _layer_log_id(db, item)
        if log_id is None:
            return
        key = (log_id, item.fid)
        db.execute("DELETE FROM log_added_features WHERE layer_id = ? AND fid = ?", key)
        db.execute("DELETE FROM log_removed_features WHERE layer_id = ? AND fid = ?", key)
        db.execute("DELETE FROM log_feature_updates WHERE layer_id = ? AND fid = ?", key)
        db.execute("DELETE FROM log_geometry_updates WHERE layer_id = ? AND fid = ?", key)


def _remember(path: str, item: Change, new_id: int | None) -> None:
    """El elemento dado de alta ya tiene id en Green Map: si después falla
    algo, no se vuelve a dar de alta."""
    if new_id is None:
        return
    item.id = new_id
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT OR REPLACE INTO green_map_ids VALUES (?, ?, ?, ?)",
                   (item.layer.id(), item.fid, new_id, None))


def restore_online() -> bool:
    """Vuelve a poner las capas conectadas a Green Map (con el registro ya
    vacío, `synchronize` no sube nada)."""
    offline_editing = editing()
    if not offline_editing.isOfflineProject():
        return False
    offline_editing.synchronize()
    return not offline_editing.isOfflineProject()


def synchronize(confirm_overwrite=None, authcfg: str | None = None) -> SyncResult:
    """Sube los cambios de todos los GeoPackages sin conexión y, si todo ha
    ido bien, vuelve a conectar las capas. `confirm_overwrite(conflicts)`
    decide si se sobrescriben los cambios ajenos (False: no se sube nada)."""
    paths = sorted({gpkg_path(layer) for layer in layers.offline_layers()})
    result = SyncResult()
    all_changes = {path: pending_changes(path) for path in paths}
    conflicts = find_conflicts([c for items in all_changes.values() for c in items], authcfg)
    if conflicts and (confirm_overwrite is None or not confirm_overwrite(conflicts)):
        raise OfflineError("conflicts")
    for path, changes in all_changes.items():
        partial = upload(changes, path, authcfg)
        result.uploaded += partial.uploaded
        result.errors.extend(partial.errors)
    if not result.errors:
        result.restored = restore_online()
    return result


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _text(value) -> str | None:
    text = str(value) if value is not None else ""
    return text if text and text != "NULL" else None


def project_has_unsaved_file() -> bool:
    return not QgsProject.instance().fileName()
