"""Importar una capa de QGIS a un inventario de Green Map, con la importación de
la web (`/ogc/projects/{id}/imports`: tablas, avance con el mapeo propuesto,
mapeo y confirmación). La capa puede venir de cualquier sitio (shapefile,
GeoPackage, PostGIS, CSV con coordenadas, dibujada a mano): se exporta a un
GeoPackage temporal en EPSG:4326 (la API la pasa al sistema de cada tabla) y se
sube. El mapeo de cada capa y tabla se recuerda para la próxima vez."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)

from . import layers, settings

MAX_BYTES = 100 * 1024 * 1024  # el mismo límite que la web
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


class ExportError(Exception):
    pass


def export_layer(layer: QgsVectorLayer, selected_only: bool = False) -> str:
    """GeoPackage temporal con la capa (o sus elementos seleccionados) en
    EPSG:4326. Devuelve la ruta; quien llama la borra."""
    if selected_only and layer.selectedFeatureCount() == 0:
        raise ExportError("no_selection")
    if not selected_only and layer.featureCount() == 0:
        raise ExportError("empty_layer")
    handle, path = tempfile.mkstemp(prefix="green_map_import_", suffix=".gpkg")
    os.close(handle)
    os.remove(path)  # el escritor crea el fichero
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = "datos"
    options.fileEncoding = "UTF-8"
    options.onlySelectedFeatures = selected_only
    if layer.isSpatial() and layer.crs().isValid() and layer.crs() != WGS84:
        options.ct = QgsCoordinateTransform(layer.crs(), WGS84, QgsProject.instance())
    result = QgsVectorFileWriter.writeAsVectorFormatV3(
        layer, path, QgsProject.instance().transformContext(), options)
    error, message = result[0], result[1]
    if error != QgsVectorFileWriter.WriterError.NoError:
        raise ExportError(message or str(error))
    if os.path.getsize(path) > MAX_BYTES:
        os.remove(path)
        raise ExportError("too_large")
    return path


def geometry_matches(layer: QgsVectorLayer, table_geometry: str | None) -> bool:
    """La geometría de la capa encaja con la de la tabla (`POINT`, `POLYGON`…).
    Sin geometría en la tabla, cualquier capa vale."""
    if not table_geometry:
        return True
    if not layer.isSpatial():
        return False
    kind = QgsWkbTypes.geometryType(layer.wkbType())
    wanted = table_geometry.upper()
    if "POINT" in wanted:
        return kind == QgsWkbTypes.GeometryType.PointGeometry
    if "LINE" in wanted:
        return kind == QgsWkbTypes.GeometryType.LineGeometry
    if "POLYGON" in wanted:
        return kind == QgsWkbTypes.GeometryType.PolygonGeometry
    return True


# --- mapeo recordado --------------------------------------------------------------
def _mapping_key(layer: QgsVectorLayer, table: str) -> str:
    # Solo para acortar la clave del ajuste (no es seguridad).
    digest = hashlib.sha256(f"{layer.source()}|{table}".encode("utf-8")).hexdigest()[:16]
    return f"import_mapping/{digest}"


def saved_mapping(layer: QgsVectorLayer, table: str) -> dict:
    try:
        return json.loads(settings.get(_mapping_key(layer, table), "") or "{}")
    except ValueError:
        return {}


def save_mapping(layer: QgsVectorLayer, table: str, mapping: dict) -> None:
    settings.set_value(_mapping_key(layer, table), json.dumps(mapping))


def initial_mapping(preview: dict, remembered: dict) -> dict:
    """Mapeo de partida: el propuesto por la API, corregido con el de la última
    vez (solo las columnas que siguen existiendo)."""
    columns = set(preview.get("columns", []))
    mapping = {s["field_name"]: s.get("column") for s in preview.get("suggestions", [])}
    for field, column in remembered.items():
        if field in mapping and (column is None or column in columns):
            mapping[field] = column
    return mapping


def missing_required(preview: dict, mapping: dict) -> list[str]:
    return [s.get("label") or s["field_name"] for s in preview.get("suggestions", [])
            if s.get("required") and not mapping.get(s["field_name"])]


def reload_layers(id_project: int, table: str) -> int:
    """Recarga en QGIS las capas de Green Map de esa tabla (los elementos
    nuevos aparecen sin F5)."""
    count = 0
    for layer in layers.loaded_layers(id_project):
        if layer.customProperty(layers.PROP_COLLECTION, "") == table:
            layer.dataProvider().reloadData()
            layer.triggerRepaint()
            count += 1
    return count


def report(result: dict, tr) -> str:
    """Informe en texto del resultado de la importación."""
    lines = [tr("import_done", inserted=result.get("inserted", 0), failed=result.get("failed", 0))]
    errors = result.get("errors") or []
    if errors:
        lines.append("")
        lines.append(tr("import_errors"))
        lines += [tr("import_row", row=int(e.get("row", 0)) + 1, text=e.get("error") or e.get("code", ""))
                  for e in errors]
    warnings = result.get("warnings") or []
    if warnings:
        lines.append("")
        lines.append(tr("import_warnings"))
        lines += [tr("import_row", row=int(w.get("row", 0)) + 1, text=w.get("warning") or w.get("code", ""))
                  for w in warnings]
    return "\n".join(lines)
