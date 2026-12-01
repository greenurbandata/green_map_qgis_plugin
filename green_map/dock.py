"""Panel del complemento: sesión, proyecto, capas y actualización."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsCsException,
    QgsMessageLog,
    QgsProject,
    QgsRectangle,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import api, auth, layers, settings, styles
from .i18n import language, tr


@contextmanager
def _busy():
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


def _format_date(value: str) -> str:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%d/%m/%Y")
    except ValueError:
        return value


def _expired(value: str) -> bool:
    if not value:
        return False
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() <= datetime.now().timestamp()
    except ValueError:
        return False


class GreenMapDock(QDockWidget):
    def __init__(self, iface, parent=None, error_watcher=None):
        super().__init__(tr("dock_title"), parent)
        self.iface = iface
        self.error_watcher = error_watcher
        self.setObjectName("GreenMapDock")
        self.login_flow: auth.BrowserLogin | None = None
        self.projects: list[dict] = []
        self._projects_loaded = False
        self._build()
        self.web_input.setText(settings.web_url())
        self.refresh_input.setValue(settings.refresh_minutes())
        self.styles_check.setChecked(settings.flag("apply_styles", True))
        self.labels_check.setChecked(settings.flag("show_labels", False))
        index = self.basemap_combo.findData(settings.get("basemap", "osm"))
        self.basemap_combo.setCurrentIndex(max(0, index))
        self.update_session()
        self.visibilityChanged.connect(self._on_visible)

    # --- interfaz -------------------------------------------------------------
    def _build(self) -> None:
        body = QWidget(self)
        layout = QVBoxLayout(body)

        session = QGroupBox(tr("menu"), body)
        session_layout = QVBoxLayout(session)
        form = QFormLayout()
        self.web_input = QLineEdit(session)
        self.web_input.setPlaceholderText(tr("web_url_placeholder"))
        form.addRow(tr("web_url"), self.web_input)
        session_layout.addLayout(form)
        self.status_label = QLabel(session)
        self.status_label.setWordWrap(True)
        session_layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        self.login_button = QPushButton(tr("login"), session)
        self.login_button.clicked.connect(self.login)
        self.cancel_button = QPushButton(tr("cancel"), session)
        self.cancel_button.clicked.connect(self.cancel_login)
        self.logout_button = QPushButton(tr("logout"), session)
        self.logout_button.clicked.connect(self.logout)
        for button in (self.login_button, self.cancel_button, self.logout_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        session_layout.addLayout(buttons)
        layout.addWidget(session)

        self.project_box = QGroupBox(tr("project"), body)
        project_layout = QVBoxLayout(self.project_box)
        row = QHBoxLayout()
        self.project_combo = QComboBox(self.project_box)
        self.project_combo.currentIndexChanged.connect(self._on_project_changed)
        row.addWidget(self.project_combo, 1)
        self.reload_button = QToolButton(self.project_box)
        self.reload_button.setText("⟳")
        self.reload_button.setToolTip(tr("reload_projects"))
        self.reload_button.clicked.connect(self.load_projects)
        row.addWidget(self.reload_button)
        project_layout.addLayout(row)
        project_layout.addWidget(QLabel(tr("layers"), self.project_box))
        self.layer_list = QListWidget(self.project_box)
        project_layout.addWidget(self.layer_list, 1)
        refresh = QHBoxLayout()
        refresh.addWidget(QLabel(tr("refresh"), self.project_box))
        self.refresh_input = QSpinBox(self.project_box)
        self.refresh_input.setRange(0, 240)
        self.refresh_input.setSpecialValueText(tr("refresh_off"))
        self.refresh_input.setSuffix(tr("minutes"))
        refresh.addWidget(self.refresh_input)
        refresh.addStretch(1)
        project_layout.addLayout(refresh)
        self.styles_check = QCheckBox(tr("apply_styles"), self.project_box)
        self.styles_check.setToolTip(tr("apply_styles_tip"))
        self.styles_check.toggled.connect(lambda on: settings.set_value("apply_styles", on))
        project_layout.addWidget(self.styles_check)
        self.labels_check = QCheckBox(tr("show_labels"), self.project_box)
        self.labels_check.toggled.connect(self._on_labels_toggled)
        project_layout.addWidget(self.labels_check)
        basemap = QHBoxLayout()
        basemap.addWidget(QLabel(tr("basemap"), self.project_box))
        self.basemap_combo = QComboBox(self.project_box)
        self.basemap_combo.addItem(tr("basemap_none"), "")
        for key, (name, _source) in layers.BASEMAPS.items():
            self.basemap_combo.addItem(name, key)
        self.basemap_combo.setToolTip(tr("basemap_tip"))
        self.basemap_combo.currentIndexChanged.connect(
            lambda _i: settings.set_value("basemap", self.basemap_combo.currentData() or ""))
        basemap.addWidget(self.basemap_combo, 1)
        self.basemap_button = QToolButton(self.project_box)
        self.basemap_button.setText("+")
        self.basemap_button.setToolTip(tr("basemap_add"))
        self.basemap_button.clicked.connect(self.add_basemap)
        basemap.addWidget(self.basemap_button)
        project_layout.addLayout(basemap)
        actions = QHBoxLayout()
        self.load_button = QPushButton(tr("load"), self.project_box)
        self.load_button.clicked.connect(self.load_layers)
        self.forms_button = QPushButton(tr("update_forms_styles"), self.project_box)
        self.forms_button.setToolTip(tr("update_forms_tip"))
        self.forms_button.clicked.connect(self.update_forms)
        actions.addWidget(self.load_button)
        actions.addWidget(self.forms_button)
        actions.addStretch(1)
        project_layout.addLayout(actions)
        self.import_button = QPushButton(tr("import_open"), self.project_box)
        self.import_button.setToolTip(tr("import_open_tip"))
        self.import_button.clicked.connect(self.open_import)
        project_layout.addWidget(self.import_button)
        self.hint_label = QLabel(tr("hint_edit"), self.project_box)
        self.hint_label.setWordWrap(True)
        project_layout.addWidget(self.hint_label)
        self.manage_label = QLabel(self.project_box)
        self.manage_label.setOpenExternalLinks(True)
        project_layout.addWidget(self.manage_label)
        layout.addWidget(self.project_box, 1)

        self.setWidget(body)

    def _message(self, text: str, level=Qgis.MessageLevel.Info, duration: int = 6) -> None:
        self.iface.messageBar().pushMessage(tr("menu"), text, level, duration)

    def update_session(self) -> None:
        logged = bool(settings.authcfg())
        waiting = self.login_flow is not None
        expired = logged and _expired(settings.expires_at())
        if waiting:
            text = tr("waiting_browser")
        elif not logged:
            text = tr("not_logged")
        else:
            text = tr("logged_as", email=settings.email() or "—")
            if settings.expires_at():
                text += " " + (tr("expired") if expired else tr("expires", date=_format_date(settings.expires_at())))
        self.status_label.setText(text)
        self.web_input.setEnabled(not waiting)
        # Con sesión solo se vuelve a iniciar si el acceso ha caducado.
        self.login_button.setVisible(not waiting and (not logged or expired))
        self.cancel_button.setVisible(waiting)
        self.logout_button.setVisible(logged and not waiting)
        self.project_box.setEnabled(logged and not waiting)
        web = settings.web_url()
        self.manage_label.setText(f'<a href="{web}">{tr("manage_tokens")}</a>' if web else "")

    def _on_visible(self, visible: bool) -> None:
        if visible and not self._projects_loaded and settings.authcfg():
            self.load_projects()

    # --- sesión -----------------------------------------------------------------
    def login(self) -> None:
        web = self.web_input.text().strip().rstrip("/")
        if not web.startswith(("https://", "http://")):
            self._message(tr("bad_web_url"), Qgis.MessageLevel.Warning)
            return
        settings.set_value("web_url", web)
        self.login_flow = auth.BrowserLogin(self)
        self.login_flow.succeeded.connect(self._on_login_ok)
        self.login_flow.failed.connect(self._on_login_failed)
        try:
            self.login_flow.start(web)
        except OSError as exc:
            self.login_flow = None
            self._message(tr("login_failed", error=str(exc)), Qgis.MessageLevel.Critical)
        self.update_session()

    def cancel_login(self) -> None:
        if self.login_flow:
            self.login_flow.cancel()
        self.login_flow = None
        self.update_session()

    def _on_login_ok(self, fields: dict) -> None:
        self.login_flow = None
        try:
            config_id = auth.save_credentials(fields.get("email", ""), fields["token"], settings.authcfg())
        except RuntimeError as exc:
            self._message(tr("login_failed", error=str(exc)), Qgis.MessageLevel.Critical, 10)
            self.update_session()
            return
        settings.save_session(api=fields["api_url"], authcfg_id=config_id,
                              account=fields.get("email", ""), expires=fields.get("expires_at", ""))
        self._message(tr("login_ok"), Qgis.MessageLevel.Success)
        if self.error_watcher is not None:
            self.error_watcher.set_api_url(settings.api_url())
        self.reconnect_layers()
        self.update_session()
        self.load_projects()
        self.raise_()

    def _on_login_failed(self, reason: str) -> None:
        self.login_flow = None
        key = {"denied": "login_denied", "timeout": "login_timeout"}.get(reason)
        self._message(tr(key) if key else tr("login_failed", error=reason), Qgis.MessageLevel.Warning)
        self.update_session()

    def logout(self, revoke: bool = True) -> None:
        if revoke and settings.authcfg():
            try:
                with _busy():
                    api.revoke_token(settings.api_url(), settings.authcfg())
            except api.ApiError:
                pass  # ya no valía (caducado o revocado): solo se borra de QGIS
        auth.remove_credentials(settings.authcfg())
        settings.clear_session()
        if self.error_watcher is not None:
            self.error_watcher.set_api_url("")
        self.projects = []
        self._projects_loaded = False
        self.project_combo.clear()
        self.layer_list.clear()
        self.update_session()

    def _api_failed(self, exc: api.ApiError) -> None:
        if exc.unauthorized:
            # Token caducado, revocado o la contraseña cambió: hay que volver
            # a iniciar sesión.
            self.logout(revoke=False)
            self._message(tr("session_expired"), Qgis.MessageLevel.Warning, 10)
        else:
            self._message(tr("network_error", error=str(exc)), Qgis.MessageLevel.Critical, 10)

    # --- proyectos y capas ------------------------------------------------------
    def current_project(self) -> dict | None:
        data = self.project_combo.currentData()
        return data if isinstance(data, dict) else None

    def load_projects(self) -> None:
        try:
            with _busy():
                self.projects = api.projects(settings.api_url(), settings.authcfg())
        except api.ApiError as exc:
            self._api_failed(exc)
            return
        self._projects_loaded = True
        last = settings.last_project()
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        selected = 0
        for index, project in enumerate(self.projects):
            self.project_combo.addItem(project["name"], project)
            if project["id"] == last:
                selected = index
        self.project_combo.blockSignals(False)
        if not self.projects:
            self.layer_list.clear()
            self._message(tr("no_projects"), Qgis.MessageLevel.Warning)
            return
        self.project_combo.setCurrentIndex(selected)
        self._on_project_changed()

    def _on_project_changed(self, *_args) -> None:
        self.layer_list.clear()
        project = self.current_project()
        if not project:
            return
        self.hint_label.setVisible(bool(project.get("can_edit")))
        # Importar: los roles que editan el inventario con un acceso de edición.
        self.import_button.setVisible(bool(project.get("can_edit")))
        try:
            with _busy():
                collections = api.collections(project["url"], settings.authcfg())
        except api.ApiError as exc:
            self._api_failed(exc)
            return
        loaded = {lyr.customProperty(layers.PROP_COLLECTION) for lyr in layers.loaded_layers(project["id"])}
        for collection in collections:
            title = collection.get("title") or collection["id"]
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, collection)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            if collection["id"] in loaded:
                item.setText(tr("already_loaded", layer=title))
                item.setCheckState(Qt.CheckState.Unchecked)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            else:
                item.setCheckState(Qt.CheckState.Checked)
            self.layer_list.addItem(item)

    def _checked_collections(self) -> list[dict]:
        return [
            self.layer_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.layer_list.count())
            if self.layer_list.item(i).checkState() == Qt.CheckState.Checked
        ]

    def _apply_form(self, layer, project: dict, collection_id: str) -> bool:
        try:
            form = api.layer_form(project["url"], collection_id, settings.authcfg(), language())
        except api.ApiError as exc:
            if exc.unauthorized:
                raise
            self._message(tr("form_failed", layer=layer.name(), error=str(exc)), Qgis.MessageLevel.Warning)
            return False
        layers.apply_form(layer, form)
        return True

    def _apply_style(self, layer, project: dict, collection_id: str) -> None:
        if self.styles_check.isChecked():
            try:
                doc = api.layer_style(project["url"], collection_id, settings.authcfg(), language())
            except api.ApiError as exc:
                if exc.unauthorized:
                    raise
                self._message(tr("style_failed", layer=layer.name(), error=str(exc)), Qgis.MessageLevel.Warning)
                doc = None
            if doc:
                styles.apply_style(layer, doc)
        styles.set_labels(layer, self.labels_check.isChecked())
        layers.add_web_action(layer, settings.web_url(), tr("open_in_web"))

    def _on_labels_toggled(self, enabled: bool) -> None:
        settings.set_value("show_labels", enabled)
        for layer in layers.green_map_layers():
            styles.set_labels(layer, enabled)

    def add_basemap(self) -> None:
        kind = self.basemap_combo.currentData()
        if kind and layers.add_basemap(kind) is None:
            self._message(tr("basemap_failed"), Qgis.MessageLevel.Warning)

    def reconnect_layers(self) -> int:
        """Capas de Green Map del proyecto de QGIS que usaban otra sesión: pasan
        a la actual (al abrir un .qgz antiguo o tras volver a iniciar sesión)."""
        authcfg = settings.authcfg()
        if not authcfg:
            return 0
        count = 0
        for layer in layers.green_map_layers():
            if layers.needs_reconnect(layer, authcfg):
                layers.reconnect(layer, authcfg)
                count += 1
        if count:
            self._message(tr("reconnected", count=count), Qgis.MessageLevel.Success)
        return count

    def load_layers(self) -> None:
        project = self.current_project()
        if not project:
            return
        minutes = self.refresh_input.value()
        settings.set_value("refresh_minutes", minutes)
        settings.set_value("last_project", project["id"])
        first_load = not layers.loaded_layers(project["id"])
        empty_project = not QgsProject.instance().mapLayers()
        created = []
        try:
            with _busy():
                for collection in self._checked_collections():
                    layer = layers.create_layer(project["url"], project["id"], collection, settings.authcfg())
                    if not layer.isValid():
                        self._message(tr("layer_failed", layer=layer.name()), Qgis.MessageLevel.Warning)
                        continue
                    self._apply_form(layer, project, collection["id"])
                    layers.set_auto_refresh(layer, minutes)
                    created.append(layer)
                for layer in created:
                    # Ya en el proyecto o no: el estilo necesita la geometría de la capa.
                    self._apply_style(layer, project, layer.customProperty(layers.PROP_COLLECTION))
        except api.ApiError as exc:
            self._api_failed(exc)
            return
        if created:
            layers.add_to_project(created, project["name"])
            if empty_project and self.basemap_combo.currentData():
                self.add_basemap()
            if first_load:
                self._zoom_to(created)
            self._message(tr("loaded", count=len(created), project=project["name"]), Qgis.MessageLevel.Success)
        self._on_project_changed()

    def open_import(self) -> None:
        project = self.current_project()
        if not project:
            return
        from .import_dialog import ImportDialog

        ImportDialog(self.iface, project, self).exec()

    def update_forms(self) -> None:
        project = self.current_project()
        if not project:
            return
        loaded = layers.loaded_layers(project["id"])
        if not loaded:
            self._message(tr("no_loaded_layers"))
            return
        minutes = self.refresh_input.value()
        settings.set_value("refresh_minutes", minutes)
        count = 0
        try:
            with _busy():
                for layer in loaded:
                    collection_id = layer.customProperty(layers.PROP_COLLECTION)
                    if self._apply_form(layer, project, collection_id):
                        count += 1
                    self._apply_style(layer, project, collection_id)
                    layers.set_auto_refresh(layer, minutes)
        except api.ApiError as exc:
            self._api_failed(exc)
            return
        self._message(tr("forms_updated", count=count), Qgis.MessageLevel.Success)

    def _zoom_to(self, created: list) -> None:
        canvas = self.iface.mapCanvas()
        target = canvas.mapSettings().destinationCrs()
        extent = QgsRectangle()
        extent.setMinimal()
        for layer in created:
            rect = layer.extent()
            if rect.isEmpty() or not rect.isFinite():
                continue
            transform = QgsCoordinateTransform(layer.crs(), target, QgsProject.instance())
            try:
                rect = transform.transformBoundingBox(rect)
            except QgsCsException as exc:
                # Extensión que no se puede pasar al sistema del mapa: esa capa
                # no cuenta para el encuadre (queda en el registro de QGIS).
                QgsMessageLog.logMessage(f"{layer.name()}: {exc}", tr("menu"), Qgis.MessageLevel.Warning)
                rect = None
            if rect is not None:
                extent.combineExtentWith(rect)
        if not extent.isEmpty() and extent.isFinite():
            extent.scale(1.05)
            canvas.setExtent(extent)
            canvas.refresh()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt)
        self.cancel_login()
        super().closeEvent(event)
