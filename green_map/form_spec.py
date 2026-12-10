"""Formulario «avanzado» de una capa (riesgos: el QML EVRA del cliente), tal como
lo da la API en `…/collections/{capa}/form`:

- `widget` de cada campo: casilla Sí/No, número con mínimo y máximo, fecha,
  texto largo, adjunto o selección múltiple (los desplegables simples siguen
  siendo «Mapa de valores» con `options`, en layers.apply_form);
- `default`: expresión de QGIS para el valor por defecto (fecha de ahora,
  cliente, código y especie del árbol, y los campos calculados del QML, que se
  recalculan con cada cambio);
- `layout`: pestañas y grupos que se muestran según otro campo.

La selección múltiple de QGIS («Relación de valor») necesita una tabla con los
valores: el complemento guarda cada lista en un GeoPackage de su perfil
(`green_map/listas.gpkg`) y la carga como capa privada (no sale en el panel de
capas). Guarda los valores como `{a,"b c"}`, igual que la web.
"""

from __future__ import annotations

import json
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsAttributeEditorContainer,
    QgsAttributeEditorField,
    QgsDefaultValue,
    QgsEditFormConfig,
    QgsEditorWidgetSetup,
    QgsExpression,
    QgsFeature,
    QgsFields,
    QgsMapLayer,
    QgsOptionalExpression,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)

TREES_LAYER_TOKEN = "@@trees_layer@@"  # el mismo que app/utils/risk_form.py de la API
PROP_TREE_DEFAULTS = "green_map/tree_defaults"
PROP_LIST = "green_map/list"
_NO_MIN, _NO_MAX = -1.7976931348623157e308, 1.7976931348623157e308


# --- controles -------------------------------------------------------------------
def widget_setup(widget: dict, list_layer: QgsVectorLayer | None = None) -> QgsEditorWidgetSetup | None:
    """Control de QGIS para el `widget` de la API, o None (lo pone apply_form)."""
    kind = widget.get("widget")
    if kind == "checkbox":
        return QgsEditorWidgetSetup("CheckBox", {
            "CheckedState": widget.get("checked") or "Sí",
            "UncheckedState": widget.get("unchecked") or "No",
            "TextDisplayMethod": 0,
        })
    if kind == "number":
        precision = int(widget.get("precision") or 0)
        minimum, maximum = widget.get("min"), widget.get("max")
        return QgsEditorWidgetSetup("Range", {
            "AllowNull": True,
            "Min": _NO_MIN if minimum is None else minimum,
            "Max": _NO_MAX if maximum is None else maximum,
            "Step": widget.get("step") or (1 if precision == 0 else 10 ** -precision),
            "Precision": precision,
            "Style": "SpinBox",
        })
    if kind == "datetime":
        return QgsEditorWidgetSetup("DateTime", {
            "allow_null": True, "calendar_popup": True,
            "display_format": "yyyy-MM-dd HH:mm:ss", "field_format": "yyyy-MM-dd HH:mm:ss",
            "field_iso_format": False,
        })
    if kind == "textarea":
        return QgsEditorWidgetSetup("TextEdit", {"IsMultiline": True, "UseHtml": False})
    if kind == "text":
        return QgsEditorWidgetSetup("TextEdit", {"IsMultiline": False, "UseHtml": False})
    if kind == "attachment":
        return QgsEditorWidgetSetup("ExternalResource", {
            "DocumentViewer": 1, "DocumentViewerHeight": 0, "DocumentViewerWidth": 300,
            "FileWidget": True, "FileWidgetButton": True, "RelativeStorage": 1, "StorageMode": 0,
        })
    if kind == "multiselect" and list_layer is not None:
        return QgsEditorWidgetSetup("ValueRelation", {
            "Layer": list_layer.id(), "LayerName": list_layer.name(),
            "LayerSource": list_layer.source(), "LayerProviderName": "ogr",
            "Key": "value", "Value": "value", "AllowMulti": True, "AllowNull": True,
            "OrderByValue": False, "UseCompleter": False, "NofColumns": 1,
            "FilterExpression": "", "Description": "",
        })
    return None


# --- listas para la selección múltiple ---------------------------------------------
def lists_path() -> Path:
    folder = Path(QgsApplication.qgisSettingsDirPath()) / "green_map"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "listas.gpkg"


def _list_layer_name(name: str) -> str:
    return f"Green Map · {name}"


def list_layer(name: str, values: list[str]) -> QgsVectorLayer | None:
    """Capa (privada) con los valores de la lista `name`, la de antes si ya está
    en el proyecto (con los valores al día) o una nueva del GeoPackage."""
    project = QgsProject.instance()
    for layer in project.mapLayers().values():
        if isinstance(layer, QgsVectorLayer) and layer.customProperty(PROP_LIST, "") == name and layer.isValid():
            _refresh_values(layer, values)
            return layer
    path = lists_path()
    table = "lista_" + "".join(c if c.isalnum() else "_" for c in name).lower()
    memory = QgsVectorLayer("None?field=value:string(254)&field=orden:integer", table, "memory")
    feats = []
    for i, value in enumerate(values):
        feat = QgsFeature(memory.fields())
        feat.setAttributes([value, i])
        feats.append(feat)
    memory.dataProvider().addFeatures(feats)
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = table
    options.actionOnExistingFile = (QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
                                    if path.exists() else QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile)
    error = QgsVectorFileWriter.writeAsVectorFormatV3(memory, str(path), project.transformContext(), options)
    if error[0] != QgsVectorFileWriter.WriterError.NoError:
        return None
    layer = QgsVectorLayer(f"{path}|layername={table}", _list_layer_name(name), "ogr")
    if not layer.isValid():
        return None
    layer.setCustomProperty(PROP_LIST, name)
    layer.setFlags(layer.flags() | QgsMapLayer.LayerFlag.Private)
    project.addMapLayer(layer, False)
    return layer


def _refresh_values(layer: QgsVectorLayer, values: list[str]) -> None:
    current = [f["value"] for f in sorted(layer.getFeatures(), key=lambda f: f["orden"] or 0)]
    if current == list(values):
        return
    provider = layer.dataProvider()
    provider.truncate()
    feats = []
    for i, value in enumerate(values):
        feat = QgsFeature(layer.fields())
        feat.setAttribute("value", value)
        feat.setAttribute("orden", i)
        feats.append(feat)
    provider.addFeatures(feats)
    layer.reload()


# --- valores por defecto -------------------------------------------------------------
def apply_defaults(layer: QgsVectorLayer, fields: list[dict]) -> None:
    """Valores por defecto de la API. Los que dependen del arbolado (código y
    especie del árbol) se guardan aparte y los pone `resolve_tree_defaults`
    cuando la capa de arbolado del proyecto está cargada."""
    names = layer.fields()
    tree_defaults = {}
    for field in fields:
        index = names.indexOf(field["name"])
        if index < 0 or "widget" not in field:
            continue
        default = field.get("default")
        if not default:
            layer.setDefaultValueDefinition(index, QgsDefaultValue())
            continue
        if TREES_LAYER_TOKEN in default["expression"]:
            tree_defaults[field["name"]] = default
            continue
        layer.setDefaultValueDefinition(
            index, QgsDefaultValue(default["expression"], bool(default.get("apply_on_update"))))
    layer.setCustomProperty(PROP_TREE_DEFAULTS, json.dumps(tree_defaults, ensure_ascii=False))


def resolve_tree_defaults(layer: QgsVectorLayer, trees: QgsVectorLayer) -> int:
    """Pone los valores por defecto que leen el árbol vinculado (con el id de la
    capa de arbolado). Devuelve cuántos."""
    raw = layer.customProperty(PROP_TREE_DEFAULTS, "") or "{}"
    try:
        defaults = json.loads(raw)
    except ValueError:
        return 0
    done = 0
    for name, default in defaults.items():
        index = layer.fields().indexOf(name)
        if index < 0:
            continue
        expression = default["expression"].replace(TREES_LAYER_TOKEN, trees.id())
        layer.setDefaultValueDefinition(index, QgsDefaultValue(expression, bool(default.get("apply_on_update"))))
        done += 1
    return done


# --- diseño: pestañas y grupos --------------------------------------------------------
def apply_layout(config: QgsEditFormConfig, fields: QgsFields, layout: list[dict]) -> None:
    """Pestañas y grupos («Arrastrar y soltar») con la visibilidad de cada grupo.
    Los campos que no están en la capa se saltan."""
    config.clearTabs()
    root = config.invisibleRootContainer()

    def build(node: dict, parent) -> QgsAttributeEditorContainer | None:
        container = QgsAttributeEditorContainer(str(node.get("label") or ""), parent)
        container.setType(Qgis.AttributeEditorContainerType.Tab if node.get("type") == "tab"
                          else Qgis.AttributeEditorContainerType.GroupBox)
        container.setColumnCount(1)
        if node.get("visibility"):
            container.setVisibilityExpression(QgsOptionalExpression(QgsExpression(node["visibility"]), True))
        for item in node.get("items", []):
            if "field" in item:
                index = fields.indexOf(item["field"])
                if index >= 0:
                    container.addChildElement(QgsAttributeEditorField(item["field"], index, container))
            else:
                child = build(item, container)
                if child is not None:
                    container.addChildElement(child)
        return container if container.children() else None

    for node in layout:
        tab = build(node, root)
        if tab is not None:
            config.addTab(tab)
    config.setLayout(Qgis.AttributeFormLayout.DragAndDrop)


def apply_widgets(layer: QgsVectorLayer, fields: list[dict]) -> int:
    """Controles de los campos con `widget` (salvo los desplegables simples)."""
    names = layer.fields()
    done = 0
    for field in fields:
        widget = field.get("widget")
        index = names.indexOf(field["name"])
        if not widget or index < 0 or widget.get("widget") == "select":
            continue
        lookup = list_layer(widget["list"], widget.get("values") or []) if widget.get("widget") == "multiselect" else None
        setup = widget_setup(widget, lookup)
        if setup is not None:
            layer.setEditorWidgetSetup(index, setup)
            done += 1
    return done

