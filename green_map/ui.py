"""Aspecto del panel: el verde de Green Map en el botón principal y en el
estado de la sesión, iconos de QGIS para las capas y texto secundario con los
colores del tema de QGIS (también en el tema oscuro).

Solo el acento es fijo (verde 700 del icono del complemento, contraste ≥ 4,5:1
con el texto blanco); lo demás sale de la paleta de QGIS."""

from __future__ import annotations

from pathlib import Path

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QPoint, QSize, Qt
from qgis.PyQt.QtGui import QFont, QIcon, QPainter, QPalette, QPixmap
from qgis.PyQt.QtWidgets import QLabel, QPushButton, QToolButton, QWidget

ICON = str(Path(__file__).with_name("icon.svg"))

ACCENT = "#15803d"
ACCENT_HOVER = "#166534"

# Estados de la sesión: (fondo, texto). Claros con texto oscuro: se leen
# igual en el tema claro y en el oscuro.
CHIP_COLORS = {
    "connected": ("#dcfce7", "#166534"),
    "waiting": ("#fef3c7", "#92400e"),
    "expired": ("#fee2e2", "#991b1b"),
    "offline": ("#e5e7eb", "#374151"),
}

PRIMARY_QSS = f"""
QPushButton#GreenMapPrimary {{
    background: {ACCENT}; color: white; border: 1px solid {ACCENT_HOVER};
    border-radius: 4px; padding: 5px 12px; font-weight: 600;
}}
QPushButton#GreenMapPrimary:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#GreenMapPrimary:disabled {{
    background: palette(mid); border-color: palette(mid); color: palette(window);
}}
"""


def theme_icon(name: str) -> QIcon:
    return QgsApplication.getThemeIcon(f"/{name}.svg")


def primary_button(text: str, parent: QWidget, icon: str | None = None) -> QPushButton:
    button = QPushButton(text, parent)
    button.setObjectName("GreenMapPrimary")
    button.setStyleSheet(PRIMARY_QSS)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon:
        button.setIcon(theme_icon(icon))
    return button


def icon_button(icon: str, tooltip: str, parent: QWidget) -> QToolButton:
    """Botón solo con icono (con bocadillo, que es lo que lo explica)."""
    button = QToolButton(parent)
    button.setIcon(theme_icon(icon))
    button.setIconSize(QSize(18, 18))
    button.setAutoRaise(True)
    button.setToolTip(tooltip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def muted(label: QLabel, smaller: bool = True) -> QLabel:
    """Texto secundario: color de texto de ayuda del tema y algo más pequeño."""
    palette = label.palette()
    palette.setColor(QPalette.ColorRole.WindowText, label.palette().color(QPalette.ColorRole.PlaceholderText))
    label.setPalette(palette)
    if smaller:
        font = label.font()
        font.setPointSizeF(max(font.pointSizeF() - 1, 7))
        label.setFont(font)
    return label


def title(label: QLabel) -> QLabel:
    font = label.font()
    font.setPointSizeF(font.pointSizeF() + 3)
    font.setWeight(QFont.Weight.DemiBold)
    label.setFont(font)
    return label


def bold(label: QLabel) -> QLabel:
    font = label.font()
    font.setWeight(QFont.Weight.DemiBold)
    label.setFont(font)
    return label


def set_chip(label: QLabel, state: str, text: str) -> None:
    background, color = CHIP_COLORS.get(state, CHIP_COLORS["offline"])
    label.setText(text)
    label.setStyleSheet(
        f"QLabel {{ background: {background}; color: {color}; border-radius: 9px;"
        " padding: 2px 9px; font-weight: 600; }}"
    )


def logo(size: int = 32) -> QPixmap:
    return QIcon(ICON).pixmap(size, size)


# --- iconos de las capas ---------------------------------------------------------
_GEOMETRY_ICONS = {
    "point": "mIconPointLayer",
    "line": "mIconLineLayer",
    "polygon": "mIconPolygonLayer",
}


def geometry_kind(geometry: str | None) -> str | None:
    """`geometry-multipolygon` → polygon (formato de la API, Part 5)."""
    value = (geometry or "").lower()
    for kind in ("point", "line", "polygon"):
        if kind in value:
            return kind
    return None


def layer_icon(geometry: str | None, editable: bool | None, size: int = 18) -> QIcon:
    """Icono de geometría de QGIS; con un candado si la capa es de solo
    lectura (`editable` False; None si la API no lo dice)."""
    base = theme_icon(_GEOMETRY_ICONS.get(geometry_kind(geometry) or "", "mIconTableLayer"))
    if editable is not False:
        return base
    pixmap = base.pixmap(size, size)
    lock = theme_icon("locked").pixmap(size // 2 + 2, size // 2 + 2)
    painter = QPainter(pixmap)
    painter.drawPixmap(QPoint(size - lock.width(), size - lock.height()), lock)
    painter.end()
    return QIcon(pixmap)
