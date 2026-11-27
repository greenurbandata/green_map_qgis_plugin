"""Simbología y etiquetas de las capas a partir del estilo de la API
(`GET …/collections/{capa}/style`, green_map_saas_api: ogc_style_service.py):
los mismos iconos y colores que el mapa de la web, con los estilos propios del
proyecto. Los iconos llegan como SVG o PNG y se incrustan en el símbolo
(`base64:`), sin ficheros aparte: el proyecto de QGIS se puede mover a otro
equipo."""

from __future__ import annotations

import base64

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsFillSymbol,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsProperty,
    QgsRasterMarkerSymbolLayer,
    QgsRendererCategory,
    QgsSimpleFillSymbolLayer,
    QgsSimpleLineSymbolLayer,
    QgsSimpleMarkerSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsSymbolLayer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor

PIXELS = Qgis.RenderUnit.Pixels
MILLIMETERS = Qgis.RenderUnit.Millimeters
PROP_LABEL_FIELD = "green_map/label_field"


def _color(value: str, opacity: float = 1.0) -> QColor:
    color = QColor(value or "#000000")
    color.setAlphaF(max(0.0, min(1.0, float(opacity))))
    return color


def _marker(spec: dict) -> QgsMarkerSymbol:
    symbol = QgsMarkerSymbol()
    symbol.deleteSymbolLayer(0)
    size = float(spec.get("size") or 24)
    kind = spec.get("type")
    if kind == "svg":
        data = base64.b64encode(spec["svg"].encode("utf-8")).decode("ascii")
        layer = QgsSvgMarkerSymbolLayer(f"base64:{data}", size)
    elif kind == "image":
        layer = QgsRasterMarkerSymbolLayer(f"base64:{spec['png']}")
        layer.setSize(size)
    else:
        layer = QgsSimpleMarkerSymbolLayer(Qgis.MarkerShape.Circle, size)
        layer.setColor(_color(spec.get("fill", "#0284c7")))
        layer.setStrokeColor(_color(spec.get("stroke", "#ffffff")))
    layer.setSizeUnit(PIXELS)
    symbol.appendSymbolLayer(layer)
    return symbol


def _line(spec: dict) -> QgsLineSymbol:
    symbol = QgsLineSymbol()
    symbol.deleteSymbolLayer(0)
    layer = QgsSimpleLineSymbolLayer(_color(spec.get("color"), spec.get("opacity", 1)))
    layer.setWidth(float(spec.get("width_px") or 2))
    layer.setWidthUnit(PIXELS)
    layer.setPenCapStyle(Qt.PenCapStyle.RoundCap)
    layer.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
    if spec.get("dash"):
        layer.setPenStyle(Qt.PenStyle.DashLine)
    if spec.get("width_expression"):
        layer.setDataDefinedProperty(QgsSymbolLayer.Property.StrokeWidth,
                                     QgsProperty.fromExpression(spec["width_expression"]))
    symbol.appendSymbolLayer(layer)
    return symbol


def _fill(spec: dict) -> QgsFillSymbol:
    symbol = QgsFillSymbol()
    symbol.deleteSymbolLayer(0)
    layer = QgsSimpleFillSymbolLayer(
        _color(spec.get("fill"), spec.get("fill_opacity", 1)),
        Qt.BrushStyle.SolidPattern,
        _color(spec.get("stroke"), spec.get("stroke_opacity", 1)),
    )
    if spec.get("fill_opacity", 1) == 0:
        layer.setBrushStyle(Qt.BrushStyle.NoBrush)
    if spec.get("stroke_width_mm") is not None:
        layer.setStrokeWidth(float(spec["stroke_width_mm"]))
        layer.setStrokeWidthUnit(MILLIMETERS)
    else:
        layer.setStrokeWidth(float(spec.get("stroke_width_px") or 1))
        layer.setStrokeWidthUnit(PIXELS)
    if spec.get("dash"):
        layer.setStrokeStyle(Qt.PenStyle.DashLine)
    symbol.appendSymbolLayer(layer)
    return symbol


def build_symbol(spec: dict | None, layer: QgsVectorLayer):
    """Símbolo de QGIS para un `symbol` de la API, del tipo de la geometría de
    la capa (si no encaja, el símbolo por defecto de QGIS)."""
    geometry = layer.geometryType()
    if not spec:
        return None
    kind = spec.get("type")
    if geometry == Qgis.GeometryType.Point and kind in ("svg", "image", "marker"):
        return _marker(spec)
    if geometry == Qgis.GeometryType.Line and kind == "line":
        return _line(spec)
    if geometry == Qgis.GeometryType.Polygon and kind == "fill":
        return _fill(spec)
    # Capas de geometría genérica (zonas): el contorno simple se adapta.
    if kind == "fill" and geometry == Qgis.GeometryType.Point:
        return _marker({"type": "marker", "fill": spec.get("stroke"), "stroke": "#ffffff", "size": 8})
    if kind == "fill" and geometry == Qgis.GeometryType.Line:
        return _line({"color": spec.get("stroke"), "width_px": spec.get("stroke_width_px") or 1.5})
    return None


def apply_style(layer: QgsVectorLayer, doc: dict) -> bool:
    """Aplica la simbología de la API. Devuelve False si no encaja con la capa
    (se queda la de QGIS)."""
    default = build_symbol(doc.get("default"), layer)
    if doc.get("renderer") == "categorized" and doc.get("field"):
        categories = []
        for category in doc.get("categories", []):
            symbol = build_symbol(category.get("symbol"), layer)
            if symbol is not None:
                categories.append(QgsRendererCategory(category["value"], symbol,
                                                      str(category.get("label") or category["value"])))
        if not categories and default is None:
            return False
        if default is not None:
            # Valor vacío = «resto de valores» (también los que aparezcan después).
            categories.append(QgsRendererCategory("", default, ""))
        layer.setRenderer(QgsCategorizedSymbolRenderer(doc["field"], categories))
    elif default is not None:
        layer.setRenderer(QgsSingleSymbolRenderer(default))
    else:
        return False
    layer.setCustomProperty(PROP_LABEL_FIELD, doc.get("label_field") or "")
    layer.triggerRepaint()
    return True


def set_labels(layer: QgsVectorLayer, enabled: bool) -> bool:
    """Etiqueta la capa con su campo (código del árbol, nombre de la zona…).
    False si la capa no tiene campo de etiqueta."""
    field = layer.customProperty(PROP_LABEL_FIELD, "")
    if not field or layer.fields().indexOf(field) < 0:
        layer.setLabelsEnabled(False)
        return False
    if enabled:
        settings = QgsPalLayerSettings()
        settings.fieldName = field
        settings.enabled = True
        text = QgsTextFormat()
        text.setSize(8)
        text.setColor(QColor("#1e293b"))
        buffer = QgsTextBufferSettings()
        buffer.setEnabled(True)
        buffer.setSize(0.8)
        buffer.setColor(QColor("#ffffff"))
        text.setBuffer(buffer)
        settings.setFormat(text)
        if layer.geometryType() == Qgis.GeometryType.Point:
            settings.placement = Qgis.LabelPlacement.OrderedPositionsAroundPoint
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(enabled)
    layer.triggerRepaint()
    return True
