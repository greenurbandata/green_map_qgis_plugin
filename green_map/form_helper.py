"""Ayudas en los formularios de las capas de Green Map (diálogos de QGIS):

- bocadillos (tooltips) en los botones del campo «Árbol» de los riesgos
  (widget «Referencia a relación»), que QGIS deja sin explicación;
- al pulsar «Elegir en el mapa», el formulario se oculta para ver el mapa y
  vuelve en cuanto se elige el árbol o se cancela (Esc).

No usa código de inicio de formulario (Python incrustado en el proyecto, que
QGIS puede bloquear): el complemento detecta el diálogo cuando recibe el foco
(`QApplication.focusChanged`, poco frecuente; un filtro de eventos global
pasaría por Python cada evento de la aplicación)."""

from __future__ import annotations

from qgis.core import QgsApplication
from qgis.gui import QgsAttributeDialog, QgsRelationReferenceWidget
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QCoreApplication, QObject, QSize, QTimer
from qgis.PyQt.QtWidgets import QApplication, QComboBox, QToolButton

from .i18n import tr
from .layers import PROP_PROJECT

_DONE = "green_map_form_helper"

# Botones de QgsRelationReferenceWidget, reconocidos por su icono del tema.
_BUTTON_ICONS = {
    "/mActionMapIdentification.svg": "identify",
    "/mActionPropertyItem.svg": "open",
    "/mActionHighlightFeature.svg": "highlight",
    "/mRemoveSelectedFeature.svg": "clear",
    "/mActionAdd.svg": "add",
}


def _same_icon(icon, theme_name: str) -> bool:
    theme = QgsApplication.getThemeIcon(theme_name)
    if icon.isNull() or theme.isNull():
        return False
    if icon.cacheKey() == theme.cacheKey():
        return True
    size = QSize(16, 16)
    return icon.pixmap(size).toImage() == theme.pixmap(size).toImage()


# Y por su texto (el original de QGIS, traducido igual que lo traduce QGIS).
_BUTTON_TEXTS = {
    "Select on Map": "identify",
    "Open Related Feature Form": "open",
    "Highlight feature": "highlight",
    "No Selection": "clear",
    "Add New Entry": "add",
}


def button_role(button: QToolButton) -> str | None:
    """identify | open | highlight | clear | add, o None si no se reconoce."""
    action = button.defaultAction()
    icon = action.icon() if action is not None else button.icon()
    for name, role in _BUTTON_ICONS.items():
        if _same_icon(icon, name):
            return role
    text = button.text()
    for source, role in _BUTTON_TEXTS.items():
        if text in (source, QCoreApplication.translate("QgsRelationReferenceWidget", source)):
            return role
    # Respaldo si cambia el icono en otra versión de QGIS.
    if button.isCheckable():
        return "identify"
    if button.popupMode() == QToolButton.ToolButtonPopupMode.MenuButtonPopup:
        return "highlight"
    return None


def add_tooltips(widget: QgsRelationReferenceWidget) -> dict[str, QToolButton]:
    """Pone los bocadillos y devuelve los botones reconocidos por su papel."""
    found: dict[str, QToolButton] = {}
    for button in widget.findChildren(QToolButton):
        role = button_role(button)
        if role and role not in found:
            button.setToolTip(tr(f"form_tip_{role}"))
            found[role] = button
    for combo in widget.findChildren(QComboBox):
        if not combo.toolTip():
            combo.setToolTip(tr("form_tip_choose"))
    return found


class FormHelper(QObject):
    def __init__(self, iface):
        super().__init__(iface.mainWindow())
        self.iface = iface
        self._hidden = None  # (diálogo, herramienta de identificar) mientras se elige
        QApplication.instance().focusChanged.connect(self._on_focus)

    def stop(self) -> None:
        try:
            QApplication.instance().focusChanged.disconnect(self._on_focus)
        except TypeError:
            pass
        self._restore()

    # --- detección del formulario ---------------------------------------------
    def _on_focus(self, _old, new) -> None:
        if new is None or sip.isdeleted(new):
            return
        window = new.window()
        if window is None or not window.inherits("QgsAttributeDialog") or window.property(_DONE):
            return
        window.setProperty(_DONE, True)
        # El formulario, con su método del diálogo: findChildren(QgsAttributeForm)
        # no lo encuentra desde Python.
        dialog = window if isinstance(window, QgsAttributeDialog) else sip.cast(window, QgsAttributeDialog)
        form = dialog.attributeForm()
        layer = form.layer() if form is not None else None
        if layer is None or layer.customProperty(PROP_PROJECT, "") == "":
            return
        for widget in dialog.findChildren(QgsRelationReferenceWidget):
            self.decorate(widget, dialog)

    def decorate(self, widget: QgsRelationReferenceWidget, dialog) -> None:
        buttons = add_tooltips(widget)
        identify = buttons.get("identify")
        if identify is not None and dialog is not None:
            identify.clicked.connect(lambda *_: self._hide_while_picking(dialog))
            widget.foreignKeysChanged.connect(lambda *_: self._restore())

    # --- ocultar mientras se elige en el mapa ---------------------------------
    def _hide_while_picking(self, dialog) -> None:
        # Después de que QGIS active su herramienta de identificar.
        QTimer.singleShot(0, lambda: self._hide_if_picking(dialog))

    def _hide_if_picking(self, dialog) -> None:
        canvas = self.iface.mapCanvas()
        tool = canvas.mapTool()
        # Solo si QGIS está esperando el clic en el mapa (si no, el formulario
        # no volvería). Un diálogo modal no se puede ocultar (cerraría su
        # bucle) y tampoco deja hacer clic en el mapa: ahí no se toca.
        if (tool is None or not tool.inherits("QgsMapToolIdentifyFeature")
                or sip.isdeleted(dialog) or dialog.isModal() or self._hidden):
            return
        self._hidden = (dialog, tool)
        canvas.mapToolSet.connect(self._on_tool_changed)
        dialog.hide()

    def _on_tool_changed(self, new_tool, _old_tool=None) -> None:
        if self._hidden and new_tool is not self._hidden[1]:
            self._restore()

    def _restore(self) -> None:
        if not self._hidden:
            return
        dialog, _tool = self._hidden
        self._hidden = None
        try:
            self.iface.mapCanvas().mapToolSet.disconnect(self._on_tool_changed)
        except TypeError:
            pass
        if not sip.isdeleted(dialog):
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
