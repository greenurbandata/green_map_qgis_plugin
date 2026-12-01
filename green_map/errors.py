"""Errores legibles al guardar en Green Map desde QGIS.

QGIS (proveedor OAPIF) solo dice que la edición ha fallado: no enseña el motivo
que manda la API (un valor no válido, un campo calculado, permisos…). Este
módulo mira las respuestas de las escrituras (POST, PUT, PATCH, DELETE) al
servicio OGC de Green Map y, si fallan, emite el mensaje de la API traducido.

Se engancha con `QgsNetworkAccessManager.setReplyPreprocessor`: la conexión a
`finished` se hace antes de que el proveedor conecte las suyas, así se lee el
cuerpo con `peek()` (sin consumirlo) antes que él. Las peticiones pueden ir en
otros hilos: el aviso se emite como señal y Qt lo entrega en el hilo principal.
"""

from __future__ import annotations

import json

from qgis.core import QgsNetworkAccessManager
from qgis.PyQt.QtCore import QObject, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkAccessManager, QNetworkRequest

from .i18n import tr

_WRITE_OPERATIONS = {
    QNetworkAccessManager.Operation.PostOperation,
    QNetworkAccessManager.Operation.PutOperation,
    QNetworkAccessManager.Operation.DeleteOperation,
    QNetworkAccessManager.Operation.CustomOperation,  # PATCH
}
# Códigos de la API con texto propio en el plugin (el resto, el de la API).
# (código de la API, clave de i18n.py). Pares y no un dict literal: los
# analizadores de seguridad toman una clave con «token» por una contraseña.
_CODES = dict((
    ("ogc_invalid_feature", "err_invalid_feature"),
    ("invalid_value", "err_invalid_value"),
    ("ogc_read_only_field", "err_read_only_field"),
    ("ogc_geometry_required", "err_geometry_required"),
    ("ogc_read_only_collection", "err_read_only_collection"),
    ("api_token_read_only", "err_access_read_only"),
    ("role_forbidden", "err_role_forbidden"),
    ("ogc_precondition_failed", "err_precondition"),
    ("not_found", "err_not_found"),
    ("project_forbidden", "err_role_forbidden"),
))


def save_error_message(status: int | None, content: bytes) -> str:
    """Texto para el usuario a partir del cuerpo de error de la API."""
    try:
        body = json.loads(content.decode("utf-8")) if content else {}
    except (ValueError, UnicodeDecodeError):
        body = {}
    if not isinstance(body, dict):
        body = {}
    code = body.get("code")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    detail = body.get("detail")
    if isinstance(detail, dict):
        params = {**detail, **params}
        detail = detail.get("message")
    if code in _CODES:
        field = params.get("field") or ""
        return tr(_CODES[code], field=field, detail=detail or "").strip()
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, list) and detail:  # validación de FastAPI (422)
        first = detail[0] if isinstance(detail[0], dict) else {}
        return tr("err_invalid_value", field=".".join(str(p) for p in first.get("loc", [])[1:]),
                  detail=first.get("msg", ""))
    return tr("err_http", status=status or "?")


class SaveErrorWatcher(QObject):
    """Emite `failed(mensaje)` cuando Green Map rechaza un cambio hecho en QGIS."""

    failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.prefix = ""
        self._id = QgsNetworkAccessManager.setReplyPreprocessor(self._preprocess)

    def set_api_url(self, api_url: str) -> None:
        self.prefix = f"{api_url.rstrip('/')}/ogc/" if api_url else ""

    def stop(self) -> None:
        if self._id:
            QgsNetworkAccessManager.removeReplyPreprocessor(self._id)
            self._id = ""

    def _preprocess(self, request: QNetworkRequest, reply) -> None:
        try:
            if not self.prefix or reply.operation() not in _WRITE_OPERATIONS:
                return
            if not request.url().toString().startswith(self.prefix):
                return
            reply.finished.connect(lambda r=reply: self._finished(r))
        except Exception:  # noqa: BLE001 (nunca romper las peticiones de QGIS)
            return

    def _finished(self, reply) -> None:
        try:
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if not status or int(status) < 400:
                return
            content = bytes(reply.peek(max(0, reply.bytesAvailable())))
            self.failed.emit(save_error_message(int(status), content))
        except Exception:  # noqa: BLE001
            return
