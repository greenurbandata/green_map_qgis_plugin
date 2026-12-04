"""Entrada del complemento: botón en la barra de herramientas y en el menú
«Web», que abre y cierra el panel de Green Map. Además, mientras el
complemento está activo:
- avisa con el motivo de la API cuando Green Map rechaza un cambio hecho en
  QGIS (errors.py);
- al abrir un proyecto de QGIS con capas de Green Map, las reconecta con la
  sesión actual o pide iniciarla;
- busca cambios en las capas cada pocos minutos y recarga solo las que han
  cambiado (refresh.py);
- avisa si otra persona ha cambiado en Green Map un elemento que estás
  editando y, al guardar, pregunta qué versión se queda (conflicts.py);
- ayuda en sus formularios: bocadillos en los botones del campo «Árbol» y el
  formulario se oculta mientras se elige el árbol en el mapa (form_helper.py)."""

from __future__ import annotations

from pathlib import Path

from qgis.core import Qgis, QgsProject
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QPushButton

from . import layers, offline, settings
from .conflicts import ConflictGuard
from .errors import SaveErrorWatcher
from .form_helper import FormHelper
from .refresh import RevisionWatcher
from .i18n import tr

ICON = str(Path(__file__).with_name("icon.svg"))


class GreenMapPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.dock = None
        self.error_watcher = None
        self.revision_watcher = None
        self.conflict_guard = None
        self.form_helper = None

    def initGui(self) -> None:  # noqa: N802 (nombre que exige QGIS)
        self.action = QAction(QIcon(ICON), tr("action"), self.iface.mainWindow())
        self.action.setObjectName("GreenMapAction")
        self.action.setCheckable(True)
        self.action.toggled.connect(self._toggle)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToWebMenu(tr("menu"), self.action)
        self.error_watcher = SaveErrorWatcher()
        self.error_watcher.set_api_url(settings.api_url() if settings.authcfg() else "")
        self.error_watcher.failed.connect(self._on_save_failed)
        self.revision_watcher = RevisionWatcher()
        self.conflict_guard = ConflictGuard(self.iface)
        offline.editing()  # registro de lo editado sin conexión (offline.py)
        self.conflict_guard.watch_all()
        QgsProject.instance().layersAdded.connect(self._on_layers_added)
        QgsProject.instance().readProject.connect(self._on_project_read)
        self.form_helper = FormHelper(self.iface)

    def _ensure_dock(self):
        if self.dock is None:
            from .dock import GreenMapDock

            self.dock = GreenMapDock(self.iface, self.iface.mainWindow(), self.error_watcher,
                                     self.revision_watcher)
            self.dock.visibilityChanged.connect(self._sync_action)
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        return self.dock

    def _toggle(self, checked: bool) -> None:
        dock = self._ensure_dock()
        dock.setVisible(checked)
        if checked:
            dock.raise_()

    def show_panel(self) -> None:
        if self.action is not None:
            self.action.setChecked(True)
        self._ensure_dock().raise_()

    def _sync_action(self, visible: bool) -> None:
        if self.action and self.action.isChecked() != visible:
            self.action.blockSignals(True)
            self.action.setChecked(visible)
            self.action.blockSignals(False)

    def _on_save_failed(self, message: str) -> None:
        self.iface.messageBar().pushMessage(
            tr("menu"), tr("save_failed", message=message), Qgis.MessageLevel.Critical, 15)

    def _on_layers_added(self, added) -> None:
        if self.conflict_guard is not None:
            self.conflict_guard.watch_all([lyr for lyr in added if lyr in layers.green_map_layers()])

    def _on_project_read(self, *_args) -> None:
        if self.dock is not None:
            self.dock.update_offline_state()
        if not layers.green_map_layers():
            return
        # Las capas guardadas con la recarga periódica de QGIS pasan al
        # vigilante de huellas (solo lo que cambia).
        if self.revision_watcher is not None:
            for layer in layers.green_map_layers():
                self.revision_watcher.prepare(layer)
        if settings.authcfg():
            self._ensure_dock().reconnect_layers()
            return
        bar = self.iface.messageBar()
        item = bar.createMessage(tr("menu"), tr("reopen_login"))
        button = QPushButton(tr("open_panel"))
        button.clicked.connect(self.show_panel)
        item.layout().addWidget(button)
        bar.pushWidget(item, Qgis.MessageLevel.Warning, 0)

    def unload(self) -> None:
        for signal, slot in ((QgsProject.instance().readProject, self._on_project_read),
                             (QgsProject.instance().layersAdded, self._on_layers_added)):
            try:
                signal.disconnect(slot)
            except TypeError:
                pass
        offline.stop()
        if self.conflict_guard is not None:
            self.conflict_guard.stop()
            self.conflict_guard.deleteLater()
            self.conflict_guard = None
        if self.form_helper is not None:
            self.form_helper.stop()
            self.form_helper.deleteLater()
            self.form_helper = None
        if self.revision_watcher is not None:
            self.revision_watcher.stop()
            self.revision_watcher.deleteLater()
            self.revision_watcher = None
        if self.error_watcher is not None:
            self.error_watcher.stop()
            self.error_watcher.deleteLater()
            self.error_watcher = None
        if self.dock is not None:
            self.dock.cancel_login()
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.action is not None:
            self.iface.removePluginWebMenu(tr("menu"), self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action.deleteLater()
            self.action = None
