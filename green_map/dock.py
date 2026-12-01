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
from qgis.gui import QgsCollapsibleGroupBox
from qgis.PyQt.QtCore import QSize, Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import api, auth, layers, settings, styles, ui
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
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        # Cabecera: logo, cuenta y estado de la sesión.
        header = QHBoxLayout()
        header.setSpacing(10)
        logo = QLabel(body)
        logo.setPixmap(ui.logo(32))
        header.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        titles.addWidget(ui.title(QLabel(tr("menu"), body)))
        self.account_label = QLabel(body)
        self.account_label.setWordWrap(True)
        titles.addWidget(self.account_label)
        self.expiry_label = ui.muted(QLabel(body))
        self.expiry_label.setWordWrap(True)
        titles.addWidget(self.expiry_label)
        header.addLayout(titles, 1)
        side = QVBoxLayout()
        side.setSpacing(2)
        self.status_chip = QLabel(body)
        side.addWidget(self.status_chip, 0, Qt.AlignmentFlag.AlignRight)
        self.logout_button = QPushButton(tr("logout"), body)
        self.logout_button.setFlat(True)
        self.logout_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.logout_button.clicked.connect(self.logout)
        side.addWidget(self.logout_button, 0, Qt.AlignmentFlag.AlignRight)
        header.addLayout(side)
        header.setAlignment(side, Qt.AlignmentFlag.AlignTop)
        header.setAlignment(titles, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)

        # Sesión: la dirección solo hace falta para iniciarla.
        self.web_row = QWidget(body)
        web_layout = QVBoxLayout(self.web_row)
        web_layout.setContentsMargins(0, 0, 0, 0)
        web_layout.setSpacing(3)
        web_layout.addWidget(ui.muted(QLabel(tr("web_url"), self.web_row)))
        self.web_input = QLineEdit(self.web_row)
        self.web_input.setPlaceholderText(tr("web_url_placeholder"))
        self.web_input.setClearButtonEnabled(True)
        web_layout.addWidget(self.web_input)
        layout.addWidget(self.web_row)
        self.status_label = ui.muted(QLabel(body), smaller=False)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        self.login_button = ui.primary_button(tr("login"), body)
        self.login_button.clicked.connect(self.login)
        self.cancel_button = QPushButton(tr("cancel"), body)
        self.cancel_button.clicked.connect(self.cancel_login)
        buttons.addWidget(self.login_button, 1)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

        # Proyecto y capas.
        self.project_box = QGroupBox(tr("project"), body)
        project_layout = QVBoxLayout(self.project_box)
        project_layout.setSpacing(6)
        row = QHBoxLayout()
        self.project_combo = QComboBox(self.project_box)
        self.project_combo.currentIndexChanged.connect(self._on_project_changed)
        row.addWidget(self.project_combo, 1)
        self.reload_button = ui.icon_button("mActionRefresh", tr("reload_projects"), self.project_box)
        self.reload_button.clicked.connect(self.load_projects)
        row.addWidget(self.reload_button)
        project_layout.addLayout(row)

        layers_header = QHBoxLayout()
        layers_header.addWidget(ui.bold(QLabel(tr("layers"), self.project_box)))
        layers_header.addStretch(1)
        self.check_all_button = ui.icon_button("mActionSelectAll", tr("select_all"), self.project_box)
        self.check_all_button.clicked.connect(lambda: self._check_all(True))
        self.check_none_button = ui.icon_button("mActionDeselectAll", tr("select_none"), self.project_box)
        self.check_none_button.clicked.connect(lambda: self._check_all(False))
        layers_header.addWidget(self.check_all_button)
        layers_header.addWidget(self.check_none_button)
        project_layout.addLayout(layers_header)
        self.layer_list = QListWidget(self.project_box)
        self.layer_list.setIconSize(QSize(18, 18))
        self.layer_list.setSpacing(1)
        self.layer_list.setUniformItemSizes(True)
        project_layout.addWidget(self.layer_list, 1)

        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.load_button = ui.primary_button(tr("load"), self.project_box)
        self.load_button.clicked.connect(self.load_layers)
        actions.addWidget(self.load_button, 1)
        self.forms_button = ui.icon_button("mActionFormView", tr("update_forms_tip"), self.project_box)
        self.forms_button.clicked.connect(self.update_forms)
        self.import_button = ui.icon_button("mActionSharingImport", tr("import_open_tip"), self.project_box)
        self.import_button.clicked.connect(self.open_import)
        self.web_button = ui.icon_button("mActionLink", tr("manage_tokens"), self.project_box)
        self.web_button.clicked.connect(self._open_web)
        for button in (self.forms_button, self.import_button, self.web_button):
            actions.addWidget(button)
        project_layout.addLayout(actions)
        self.hint_label = ui.muted(QLabel(tr("hint_edit"), self.project_box))
        self.hint_label.setWordWrap(True)
        project_layout.addWidget(self.hint_label)

        # Opciones: plegadas la primera vez; luego, como se dejaron.
        options = QgsCollapsibleGroupBox(tr("options"), self.project_box)
        options.setObjectName("GreenMapOptions")
        options.setSaveCollapsedState(False)  # lo guarda el complemento (options_open)
        options_layout = QVBoxLayout(options)
        refresh = QHBoxLayout()
        refresh.addWidget(QLabel(tr("refresh"), options))
        self.refresh_input = QSpinBox(options)
        self.refresh_input.setRange(0, 240)
        self.refresh_input.setSpecialValueText(tr("refresh_off"))
        self.refresh_input.setSuffix(tr("minutes"))
        refresh.addWidget(self.refresh_input)
        refresh.addStretch(1)
        options_layout.addLayout(refresh)
        self.styles_check = QCheckBox(tr("apply_styles"), options)
        self.styles_check.setToolTip(tr("apply_styles_tip"))
        self.styles_check.toggled.connect(lambda on: settings.set_value("apply_styles", on))
        options_layout.addWidget(self.styles_check)
        self.labels_check = QCheckBox(tr("show_labels"), options)
        self.labels_check.toggled.connect(self._on_labels_toggled)
        options_layout.addWidget(self.labels_check)
        basemap = QHBoxLayout()
        basemap.addWidget(QLabel(tr("basemap"), options))
        self.basemap_combo = QComboBox(options)
        self.basemap_combo.addItem(tr("basemap_none"), "")
        for key, (name, _source) in layers.BASEMAPS.items():
            self.basemap_combo.addItem(name, key)
        self.basemap_combo.setToolTip(tr("basemap_tip"))
        self.basemap_combo.currentIndexChanged.connect(
            lambda _i: settings.set_value("basemap", self.basemap_combo.currentData() or ""))
        basemap.addWidget(self.basemap_combo, 1)
        self.basemap_button = ui.icon_button("mActionAdd", tr("basemap_add"), options)
        self.basemap_button.clicked.connect(self.add_basemap)
        basemap.addWidget(self.basemap_button)
        options_layout.addLayout(basemap)
        # Después del contenido: plegar oculta los hijos que ya tiene.
        options.setCollapsed(not settings.flag("options_open", False))
        options.collapsedStateChanged.connect(lambda collapsed: settings.set_value("options_open", not collapsed))
        project_layout.addWidget(options)
        layout.addWidget(self.project_box, 1)
        layout.addStretch(0)  # sin sesión (proyecto oculto), todo arriba

        self.setWidget(body)

    def _check_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.layer_list.count()):
            item = self.layer_list.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsEnabled:
                item.setCheckState(state)

    def _open_web(self) -> None:
        web = settings.web_url()
        if web:
            QDesktopServices.openUrl(QUrl(web))

    def _message(self, text: str, level=Qgis.MessageLevel.Info, duration: int = 6) -> None:
        self.iface.messageBar().pushMessage(tr("menu"), text, level, duration)

    def update_session(self) -> None:
        logged = bool(settings.authcfg())
        waiting = self.login_flow is not None
        expired = logged and _expired(settings.expires_at())
        if waiting:
            ui.set_chip(self.status_chip, "waiting", tr("chip_waiting"))
        elif not logged:
            ui.set_chip(self.status_chip, "offline", tr("chip_offline"))
        elif expired:
            ui.set_chip(self.status_chip, "expired", tr("chip_expired"))
        else:
            ui.set_chip(self.status_chip, "connected", tr("chip_connected"))
        self.account_label.setText(settings.email() if logged and settings.email() else tr("not_logged"))
        if logged and settings.expires_at():
            self.expiry_label.setText(
                tr("expired") if expired else tr("expires", date=_format_date(settings.expires_at())))
        else:
            self.expiry_label.setText("")
        self.expiry_label.setVisible(bool(self.expiry_label.text()))
        self.status_label.setText(tr("waiting_browser") if waiting else "")
        self.status_label.setVisible(waiting)
        # La dirección de la web solo hace falta para iniciar sesión.
        needs_login = not logged or expired
        self.web_row.setVisible(needs_login or waiting)
        self.web_input.setEnabled(not waiting)
        # Con sesión solo se vuelve a iniciar si el acceso ha caducado.
        self.login_button.setVisible(not waiting and needs_login)
        self.cancel_button.setVisible(waiting)
        self.logout_button.setVisible(logged and not waiting)
        # Sin sesión no se enseña: solo la cabecera y «Iniciar sesión».
        self.project_box.setVisible(logged)
        self.project_box.setEnabled(logged and not waiting)
        self.web_button.setEnabled(bool(settings.web_url()))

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
        self.reconnect_layers(force=True)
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
            extra = collection.get("x-green-map") or {}
            editable = extra.get("editable")
            item = QListWidgetItem(ui.layer_icon(extra.get("geometry"), editable), title)
            item.setData(Qt.ItemDataRole.UserRole, collection)
            tip = [collection.get("description") or ""]
            if editable is not None:
                tip.append(tr("layer_editable") if editable else tr("layer_read_only"))
            item.setToolTip("\n".join(t for t in tip if t))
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

    def reconnect_layers(self, force: bool = False) -> int:
        """Capas de Green Map del proyecto de QGIS que usaban otra sesión: pasan
        a la actual (al abrir un .qgz antiguo o tras volver a iniciar sesión).
        Con `force` (al iniciar sesión), todas: el token nuevo puede tener otros
        permisos (solo lectura o edición) aunque se guarde en la misma
        configuración. Después se vuelven a pedir sus formularios, que dicen
        qué campos se pueden editar con ese token."""
        authcfg = settings.authcfg()
        if not authcfg:
            return 0
        reconnected = []
        for layer in layers.green_map_layers():
            if force or layers.needs_reconnect(layer, authcfg):
                layers.reconnect(layer, authcfg)
                reconnected.append(layer)
        if reconnected:
            self._refresh_forms(reconnected)
            self._message(tr("reconnected", count=len(reconnected)), Qgis.MessageLevel.Success)
        return len(reconnected)

    def _refresh_forms(self, targets: list) -> None:
        projects = set()
        try:
            with _busy():
                for layer in targets:
                    url = layers.project_url(layer)
                    collection_id = layer.customProperty(layers.PROP_COLLECTION)
                    if url and collection_id:
                        self._apply_form(layer, {"url": url}, collection_id)
                        projects.add(layer.customProperty(layers.PROP_PROJECT))
                for id_project in projects:
                    layers.link_risks_to_trees(id_project, tr("risk_relation"))
        except api.ApiError as exc:
            self._api_failed(exc)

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
            layers.link_risks_to_trees(project["id"], tr("risk_relation"))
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
                layers.link_risks_to_trees(project["id"], tr("risk_relation"))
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
