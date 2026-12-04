"""«Historial» de un elemento: quién lo cambió en Green Map, cuándo, desde
dónde (web, QGIS o Mergin) y qué campos.

Acción de las capas de Green Map (clic derecho en «Identificar», formulario),
añadida por `layers.add_history_action`; vale también sin conexión (pide el
historial al servicio del que vino la capa). Datos:
`GET …/collections/{capa}/items/{id}/history` (API, ogc_history_service.py,
que lee `public.change_log`). Los nombres de los campos y los valores de los
desplegables salen del formulario de la capa.
"""

from __future__ import annotations

from datetime import datetime

from qgis.core import QgsApplication, QgsProject, QgsVectorLayer
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from . import api, layers, settings
from .i18n import tr

GEOMETRY_FIELD = "geom"


def history_url(layer: QgsVectorLayer, feature_id: int) -> str:
    collection = layer.customProperty(layers.PROP_COLLECTION, "")
    return f"{layers.remote_url(layer)}/collections/{collection}/items/{feature_id}/history"


def format_date(value: str) -> str:
    """Fecha y hora locales: «03/12/2026 11:30»."""
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return value or ""


def who(change: dict) -> str:
    actor = change.get("actor")
    if actor:
        return actor.get("name") or tr("history_unknown_account", id=actor.get("id"))
    if change.get("source") == "mergin":
        return "Mergin Maps"
    return tr("history_outside")


def source_label(source: str | None) -> str:
    return {"web": tr("history_source_web"), "qgis": "QGIS", "mergin": "Mergin Maps"}.get(
        source or "", "—")


def action_label(action: str) -> str:
    return tr(f"history_action_{action}") if action in {"insert", "update", "delete", "restore"} \
        else action


def _field_label(layer: QgsVectorLayer | None, name: str) -> str:
    if name == GEOMETRY_FIELD:
        return tr("history_geometry")
    if layer is None:
        return name
    index = layer.fields().indexOf(name)
    return layer.attributeDisplayName(index) if index >= 0 else name


def _value(layer: QgsVectorLayer | None, name: str, value) -> str:
    """El valor como en el formulario (etiqueta del desplegable si la tiene)."""
    if value is None or value == "":
        return "∅"
    if layer is not None:
        index = layer.fields().indexOf(name)
        if index >= 0:
            setup = layer.editorWidgetSetup(index)
            formatter = QgsApplication.fieldFormatterRegistry().fieldFormatter(setup.type())
            try:
                shown = formatter.representValue(layer, index, setup.config(), None, value)
            except Exception:  # noqa: BLE001 - si no se puede representar, el valor tal cual
                shown = None
            if shown:
                return str(shown)
    if isinstance(value, bool):
        return tr("yes") if value else tr("no")
    return str(value)


def describe_fields(change: dict, layer: QgsVectorLayer | None) -> str:
    """«Estado: Bueno → Malo; Geometría» (una línea por campo)."""
    lines = []
    for field in change.get("fields") or []:
        name = field.get("name", "")
        label = _field_label(layer, name)
        if name == GEOMETRY_FIELD:
            lines.append(label)
        else:
            lines.append(f"{label}: {_value(layer, name, field.get('old'))} → "
                         f"{_value(layer, name, field.get('new'))}")
    return "\n".join(lines)


def rows(document: dict, layer: QgsVectorLayer | None) -> list[list[str]]:
    """Filas de la tabla: fecha, quién, desde dónde, qué y los cambios."""
    return [
        [format_date(c.get("at", "")), who(c), source_label(c.get("source")),
         action_label(c.get("action", "")), describe_fields(c, layer)]
        for c in document.get("changes") or []
    ]


class HistoryDialog(QDialog):
    COLUMNS = ("history_col_date", "history_col_who", "history_col_source",
               "history_col_action", "history_col_changes")

    def __init__(self, title: str, document: dict, layer: QgsVectorLayer | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 420)
        layout = QVBoxLayout(self)
        data = rows(document, layer)
        if not document.get("available", True):
            note = tr("history_not_available")
        elif not data:
            note = tr("history_empty")
        else:
            note = tr("history_count", count=len(data))
        self.note = QLabel(note)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.table = QTableWidget(len(data), len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels([tr(key) for key in self.COLUMNS])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        for r, values in enumerate(data):
            for c, value in enumerate(values):
                self.table.setItem(r, c, QTableWidgetItem(value))
        header = self.table.horizontalHeader()
        for c in range(len(self.COLUMNS) - 1):
            header.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(self.COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        self.table.resizeRowsToContents()
        self.table.setVisible(bool(data))
        layout.addWidget(self.table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def _parent():
    try:
        from qgis.utils import iface

        return iface.mainWindow() if iface else None
    except Exception:  # noqa: BLE001
        return None


# Ventanas abiertas (no modales: se pueden ver varias a la vez).
_OPEN: list[HistoryDialog] = []


def show_history(layer_id: str, feature_id) -> HistoryDialog | None:
    """Lo llama la acción «Historial» (`[% @layer_id %]`, `[% "id" %]`)."""
    parent = _parent()
    layer = QgsProject.instance().mapLayer(layer_id)
    try:
        fid = int(str(feature_id).strip())
    except (TypeError, ValueError):
        QMessageBox.information(parent, tr("history_title"), tr("history_new_feature"))
        return None
    if not isinstance(layer, QgsVectorLayer) or not settings.authcfg():
        QMessageBox.information(parent, tr("history_title"), tr("history_login"))
        return None
    try:
        document = api.get_json(history_url(layer, fid), settings.authcfg())
    except api.ApiError as exc:
        QMessageBox.warning(parent, tr("history_title"), tr("history_failed", error=str(exc)))
        return None
    title = tr("history_window", layer=layer.name(), id=fid)
    dialog = HistoryDialog(title, document, layer, parent)
    _OPEN[:] = [d for d in _OPEN if d.isVisible()] + [dialog]
    dialog.show()
    return dialog
