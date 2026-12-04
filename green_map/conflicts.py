"""Avisos de conflicto: otra persona ha cambiado en Green Map un elemento que
estás editando en QGIS.

Cada elemento trae `gm_version`, una huella de sus atributos y su geometría
que calcula la API. La capa guarda la que había al cargarla; la actual se pide
con `GET …/collections/{capa}/versions?ids=…`. Si no coinciden, alguien lo ha
cambiado (en la web, en otro QGIS, desde Mergin…).

- Mientras editas: al tocar un elemento se comprueba (agrupando unos segundos)
  y, si ha cambiado, se avisa en la barra de mensajes.
- Al guardar: antes de enviar nada a Green Map, se comprueban todos los
  elementos cambiados o borrados y se pregunta qué hacer: guardar los tuyos
  (sobrescribir) o quedarte con los suyos (en esos elementos se descartan tus
  cambios: se ponen los valores actuales de Green Map).

QGIS no deja cancelar un guardado desde el complemento: las dos opciones
guardan el resto de cambios.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from qgis.core import Qgis, QgsFeatureRequest, QgsJsonUtils, QgsMessageLog
from qgis.PyQt.QtCore import QObject, QTimer
from qgis.PyQt.QtWidgets import QMessageBox

from . import api, layers, settings
from .i18n import tr

VERSION_FIELD = "gm_version"
# Espera tras el último cambio antes de comprobar (agrupa los cambios seguidos).
CHECK_DELAY_MS = 3000
MINE, THEIRS = "mine", "theirs"


@dataclass
class Conflict:
    fid: int
    id: int
    deleted_by_me: bool
    gone: bool  # ya no existe en Green Map


def edited_fids(layer) -> set[int]:
    """Elementos ya guardados en Green Map que tienen cambios sin guardar."""
    buffer = layer.editBuffer()
    if buffer is None:
        return set()
    fids = set(buffer.changedAttributeValues().keys()) | set(buffer.changedGeometries().keys())
    fids |= set(buffer.deletedFeatureIds())
    return {fid for fid in fids if fid >= 0}


def original_versions(layer, fids) -> dict[int, tuple[int, str]]:
    """{fid: (id, gm_version)} tal como se cargaron (los datos del proveedor,
    sin los cambios pendientes)."""
    names = layer.fields().names()
    if VERSION_FIELD not in names or "id" not in names or not fids:
        return {}
    out = {}
    request = QgsFeatureRequest().setFilterFids(list(fids))
    request.setFlags(QgsFeatureRequest.Flag.NoGeometry)
    for feature in layer.dataProvider().getFeatures(request):
        feature_id, version = feature["id"], feature[VERSION_FIELD]
        if feature_id is None or version is None or str(version) in ("", "NULL"):
            continue
        try:
            out[feature.id()] = (int(feature_id), str(version))
        except (TypeError, ValueError):
            continue
    return out


def find_conflicts(layer, fids=None, authcfg: str | None = None) -> list[Conflict]:
    url = layers.project_url(layer)
    collection = layer.customProperty(layers.PROP_COLLECTION, "")
    if not url or not collection:
        return []
    buffer = layer.editBuffer()
    originals = original_versions(layer, edited_fids(layer) if fids is None else fids)
    if not originals:
        return []
    current = api.versions(url, collection, [fid_id for fid_id, _ in originals.values()],
                           settings.authcfg() if authcfg is None else authcfg)
    conflicts = []
    for fid, (feature_id, version) in sorted(originals.items()):
        now = current.get(str(feature_id))
        if now == version:
            continue
        conflicts.append(Conflict(fid, feature_id,
                                  bool(buffer is not None and buffer.isFeatureDeleted(fid)),
                                  now is None))
    return conflicts


def use_theirs(layer, conflicts: list[Conflict], authcfg: str | None = None) -> int:
    """En los elementos en conflicto, cambia lo que has tocado por lo que hay
    ahora en Green Map. Los que has borrado se borran igual (QGIS no permite
    deshacer un borrado concreto) y los que ya no existen no se pueden
    recuperar. Devuelve cuántos se han cambiado."""
    url = layers.project_url(layer)
    collection = layer.customProperty(layers.PROP_COLLECTION, "")
    authcfg = settings.authcfg() if authcfg is None else authcfg
    buffer = layer.editBuffer()
    fields = layer.fields()
    done = 0
    for conflict in conflicts:
        if conflict.gone or conflict.deleted_by_me or buffer is None:
            continue
        doc = api.item(url, collection, conflict.id, authcfg)
        server = QgsJsonUtils.stringToFeatureList(json.dumps(doc), fields)
        if not server:
            continue
        theirs = server[0]
        for index in list(buffer.changedAttributeValues().get(conflict.fid, {}).keys()):
            name = fields.at(index).name()
            layer.changeAttributeValue(conflict.fid, index, theirs[name] if name in theirs.fields().names() else None)
        if buffer.isFeatureGeometryChanged(conflict.fid) and theirs.hasGeometry():
            layer.changeGeometry(conflict.fid, theirs.geometry())
        done += 1
    return done


class ConflictGuard(QObject):
    """Vigila las capas de Green Map que se editan. `ask` decide al guardar
    (se sustituye en los tests)."""

    def __init__(self, iface=None, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.watched: set[str] = set()
        self.pending: dict[str, set[int]] = {}
        self.warned: dict[str, set[int]] = {}
        self.layers_by_id: dict[str, object] = {}
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.check_pending)
        self.ask = self._ask
        self.last_result: tuple[str, list[Conflict]] | None = None

    # --- conexión con las capas -----------------------------------------------------
    def watch(self, layer) -> None:
        if layer.id() in self.watched or layers.is_offline(layer):
            return
        if not layer.customProperty(layers.PROP_PROJECT, ""):
            return
        self.watched.add(layer.id())
        self.layers_by_id[layer.id()] = layer
        layer_id = layer.id()
        layer.beforeCommitChanges.connect(lambda _stop, lyr=layer: self.before_commit(lyr))
        layer.editingStarted.connect(lambda lid=layer_id: self._reset(lid))
        layer.editingStopped.connect(lambda lid=layer_id: self._reset(lid))
        layer.attributeValueChanged.connect(lambda fid, _i, _v, lid=layer_id: self._touched(lid, fid))
        layer.geometryChanged.connect(lambda fid, _g, lid=layer_id: self._touched(lid, fid))
        layer.featureDeleted.connect(lambda fid, lid=layer_id: self._touched(lid, fid))
        layer.willBeDeleted.connect(lambda lid=layer_id: self._forget(lid))

    def watch_all(self, candidates=None) -> None:
        for layer in candidates if candidates is not None else layers.green_map_layers():
            if hasattr(layer, "editBuffer"):
                self.watch(layer)

    def _forget(self, layer_id: str) -> None:
        self.watched.discard(layer_id)
        self.layers_by_id.pop(layer_id, None)
        self._reset(layer_id)

    def _reset(self, layer_id: str) -> None:
        self.pending.pop(layer_id, None)
        self.warned.pop(layer_id, None)

    def stop(self) -> None:
        self.timer.stop()

    # --- mientras se edita ------------------------------------------------------------
    def _touched(self, layer_id: str, fid: int) -> None:
        if fid < 0 or fid in self.warned.get(layer_id, set()):
            return
        self.pending.setdefault(layer_id, set()).add(fid)
        self.timer.start(CHECK_DELAY_MS)

    def check_pending(self) -> list[Conflict]:
        """Comprueba los elementos tocados desde la última vez y avisa de los
        que ha cambiado otra persona. Devuelve los conflictos nuevos."""
        found = []
        pending, self.pending = self.pending, {}
        for layer_id, fids in pending.items():
            layer = self.layers_by_id.get(layer_id)
            if layer is None or not layer.isEditable():
                continue
            try:
                conflicts = find_conflicts(layer, fids)
            except api.ApiError as exc:
                QgsMessageLog.logMessage(f"{layer.name()}: {exc}", tr("menu"), Qgis.MessageLevel.Warning)
                continue
            if not conflicts:
                continue
            self.warned.setdefault(layer_id, set()).update(c.fid for c in conflicts)
            found.extend(conflicts)
            self._message(tr("conflict_editing", layer=layer.name(), ids=_ids(conflicts)),
                          Qgis.MessageLevel.Warning, 15)
        return found

    # --- al guardar ---------------------------------------------------------------------
    def before_commit(self, layer) -> None:
        self.last_result = None
        try:
            conflicts = find_conflicts(layer)
        except api.ApiError as exc:
            # Sin red o sin sesión: se guarda como siempre (QGIS dará el error).
            QgsMessageLog.logMessage(f"{layer.name()}: {exc}", tr("menu"), Qgis.MessageLevel.Warning)
            return
        if not conflicts:
            return
        choice = self.ask(layer, conflicts)
        self.last_result = (choice, conflicts)
        if choice == THEIRS:
            try:
                changed = use_theirs(layer, conflicts)
            except api.ApiError as exc:
                self._message(tr("conflict_failed", error=str(exc)), Qgis.MessageLevel.Critical, 15)
                return
            self._message(tr("conflict_kept_theirs", layer=layer.name(), count=changed),
                          Qgis.MessageLevel.Info, 10)
        else:
            self._message(tr("conflict_kept_mine", layer=layer.name(), count=len(conflicts)),
                          Qgis.MessageLevel.Info, 10)

    def _ask(self, layer, conflicts: list[Conflict]) -> str:
        parent = self.iface.mainWindow() if self.iface is not None else None
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("conflict_title"))
        box.setText(tr("conflict_text", layer=layer.name(), count=len(conflicts), ids=_ids(conflicts)))
        notes = []
        if any(c.deleted_by_me for c in conflicts):
            notes.append(tr("conflict_note_deleted"))
        if any(c.gone for c in conflicts):
            notes.append(tr("conflict_note_gone"))
        box.setInformativeText("\n\n".join([tr("conflict_question")] + notes))
        mine = box.addButton(tr("conflict_mine"), QMessageBox.ButtonRole.AcceptRole)
        theirs = box.addButton(tr("conflict_theirs"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(theirs)
        box.setEscapeButton(theirs)
        box.exec()
        return MINE if box.clickedButton() is mine else THEIRS

    def _message(self, text: str, level, duration: int) -> None:
        if self.iface is not None:
            self.iface.messageBar().pushMessage(tr("menu"), text, level, duration)
        QgsMessageLog.logMessage(text, tr("menu"), level)


def _ids(conflicts: list[Conflict], limit: int = 10) -> str:
    ids = [str(c.id) for c in conflicts]
    return ", ".join(ids[:limit]) + ("…" if len(ids) > limit else "")
