"""Diálogo «Importar datos»: capa de QGIS → inventario de Green Map, con mapeo
de campos e informe del resultado (importer.py)."""

from __future__ import annotations

import os

from qgis.core import Qgis, QgsMapLayerProxyModel
from qgis.gui import QgsMapLayerComboBox
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from . import api, importer, settings
from .dock import _busy
from .i18n import language, tr

NONE_COLUMN = ""


class ImportDialog(QDialog):
    def __init__(self, iface, project: dict, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.project = project
        self.tables: list[dict] = []
        self.preview: dict | None = None
        self.combos: dict[str, QComboBox] = {}
        self.setWindowTitle(tr("import_title", project=project["name"]))
        self.resize(640, 640)
        self._build()
        self._load_tables()

    # --- interfaz ---------------------------------------------------------------
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        intro = QLabel(tr("import_intro"), self)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        self.layer_combo = QgsMapLayerComboBox(self)
        self.layer_combo.setFilters(QgsMapLayerProxyModel.Filter.VectorLayer)
        self.layer_combo.layerChanged.connect(self._reset)
        form.addRow(tr("import_layer"), self.layer_combo)
        self.selected_check = QCheckBox(tr("import_selected"), self)
        self.selected_check.toggled.connect(self._reset)
        form.addRow("", self.selected_check)
        self.table_combo = QComboBox(self)
        self.table_combo.currentIndexChanged.connect(self._reset)
        form.addRow(tr("import_table"), self.table_combo)
        layout.addLayout(form)

        self.notice = QLabel(self)
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)

        self.analyze_button = QPushButton(tr("import_analyze"), self)
        self.analyze_button.clicked.connect(self.analyze)
        layout.addWidget(self.analyze_button)

        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.table = QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels([tr("import_col_field"), tr("import_col_source"),
                                              tr("import_col_example")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        self.result_box = QPlainTextEdit(self)
        self.result_box.setReadOnly(True)
        self.result_box.setVisible(False)
        layout.addWidget(self.result_box, 1)

        buttons = QDialogButtonBox(self)
        self.import_button = buttons.addButton(tr("import_run"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.import_button.setEnabled(False)
        self.import_button.clicked.connect(self.run_import)
        close = buttons.addButton(QDialogButtonBox.StandardButton.Close)
        close.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def _message(self, text: str, level=Qgis.MessageLevel.Warning) -> None:
        self.iface.messageBar().pushMessage(tr("menu"), text, level, 8)

    def _load_tables(self) -> None:
        try:
            with _busy():
                self.tables = api.import_tables(self.project["url"], settings.authcfg(), language())
        except api.ApiError as exc:
            self.notice.setText(tr("import_failed", error=str(exc)))
            self.analyze_button.setEnabled(False)
            return
        self.table_combo.blockSignals(True)
        for table in self.tables:
            self.table_combo.addItem(table.get("label") or table["key"], table)
        self.table_combo.blockSignals(False)
        self._reset()

    def current_table(self) -> dict | None:
        data = self.table_combo.currentData()
        return data if isinstance(data, dict) else None

    def _reset(self, *_args) -> None:
        """Cambió la capa, la tabla o la selección: hay que volver a analizar."""
        self.preview = None
        self.combos = {}
        self.table.setRowCount(0)
        self.summary.setText("")
        self.result_box.setVisible(False)
        self.table.setVisible(True)
        self.import_button.setEnabled(False)
        table = self.current_table()
        notes = []
        if table and table.get("green_zones_missing"):
            notes.append(tr("import_green_zones_missing"))
        if table and table.get("species_missing"):
            notes.append(tr("import_species_missing"))
        layer = self.layer_combo.currentLayer()
        if table and layer and not importer.geometry_matches(layer, table.get("geometry_type")):
            notes.append(tr("import_geometry_mismatch", geometry=table.get("geometry_type")))
        self.notice.setText("\n".join(notes))

    # --- pasos --------------------------------------------------------------------
    def analyze(self) -> None:
        layer = self.layer_combo.currentLayer()
        table = self.current_table()
        if layer is None or table is None:
            return
        self._reset()
        try:
            path = importer.export_layer(layer, self.selected_check.isChecked())
        except importer.ExportError as exc:
            key = {"no_selection": "import_no_selection", "empty_layer": "import_empty",
                   "too_large": "import_too_large"}.get(str(exc))
            self._message(tr(key) if key else tr("import_failed", error=str(exc)))
            return
        try:
            with _busy():
                self.preview = api.import_preview(self.project["url"], table["key"], path,
                                                  settings.authcfg(), language())
        except api.ApiError as exc:
            self._message(tr("import_failed", error=str(exc)))
            return
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        mapping = importer.initial_mapping(self.preview, importer.saved_mapping(layer, table["key"]))
        self._fill_mapping(mapping)
        self.summary.setText(tr("import_summary", rows=self.preview.get("row_count", 0))
                             + (" " + tr("import_geometry_from_file") if self.preview.get("geometry_from_file")
                                else ""))
        self.import_button.setEnabled(True)

    def _fill_mapping(self, mapping: dict) -> None:
        suggestions = self.preview.get("suggestions", [])
        columns = self.preview.get("columns", [])
        self.table.setRowCount(len(suggestions))
        bold = QFont()
        bold.setBold(True)
        for row, suggestion in enumerate(suggestions):
            name = suggestion["field_name"]
            label = suggestion.get("label") or name
            item = QTableWidgetItem(f"{label} *" if suggestion.get("required") else label)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            if suggestion.get("required"):
                item.setFont(bold)
            if suggestion.get("hint"):
                item.setToolTip(suggestion["hint"])
            self.table.setItem(row, 0, item)
            combo = QComboBox(self.table)
            combo.addItem(tr("import_no_column"), NONE_COLUMN)
            for column in columns:
                combo.addItem(column, column)
            index = combo.findData(mapping.get(name) or NONE_COLUMN)
            combo.setCurrentIndex(max(0, index))
            combo.currentIndexChanged.connect(lambda _i, r=row: self._update_example(r))
            self.table.setCellWidget(row, 1, combo)
            self.combos[name] = combo
            self._update_example(row)

    def _update_example(self, row: int) -> None:
        combo = self.table.cellWidget(row, 1)
        column = combo.currentData() if combo else None
        rows = self.preview.get("preview_rows", []) if self.preview else []
        sample = ", ".join(str(r.get(column, "")) for r in rows[:3] if str(r.get(column, "")).strip()) \
            if column else ""
        item = QTableWidgetItem(sample)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.table.setItem(row, 2, item)

    def current_mapping(self) -> dict:
        return {name: (combo.currentData() or None) for name, combo in self.combos.items()}

    def run_import(self) -> None:
        if not self.preview:
            return
        mapping = self.current_mapping()
        missing = importer.missing_required(self.preview, mapping)
        if missing:
            self._message(tr("import_missing_required", fields=", ".join(missing)))
            return
        layer = self.layer_combo.currentLayer()
        table = self.current_table()
        try:
            with _busy():
                api.import_mapping(self.project["url"], self.preview["import_id"], mapping, settings.authcfg())
                result = api.import_confirm(self.project["url"], self.preview["import_id"],
                                            settings.authcfg(), language())
        except api.ApiError as exc:
            self._message(tr("import_failed", error=str(exc)))
            return
        importer.save_mapping(layer, table["key"], mapping)
        reloaded = importer.reload_layers(self.project["id"], table["key"])
        text = importer.report(result, tr)
        if reloaded:
            text += "\n\n" + tr("import_reloaded")
        self.result_box.setPlainText(text)
        self.result_box.setVisible(True)
        self.table.setVisible(False)
        self.import_button.setEnabled(False)
        self.preview = None
        level = Qgis.MessageLevel.Success if not result.get("failed") else Qgis.MessageLevel.Warning
        self._message(tr("import_done", inserted=result.get("inserted", 0), failed=result.get("failed", 0)), level)
