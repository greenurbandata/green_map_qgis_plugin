"""Inicio de sesión desde el navegador y credenciales en el almacén de QGIS.

1. `BrowserLogin` escucha en 127.0.0.1 (puerto libre al azar) y abre la web en
   `/qgis/authorize?port=…&state=…&client=…`.
2. El usuario inicia sesión en la web (contraseña o Google) y pulsa
   «Autorizar». La web crea un token personal y lo manda con un formulario POST
   a `http://127.0.0.1:<port>/callback`, junto con `state`, `api_url`, `email` y
   `expires_at` (o `error=access_denied` si cancela).
3. Se comprueba `state` (lo generó este proceso) y se guarda el token como una
   configuración «Básica» del almacén cifrado de QGIS (`save_credentials`).

Es el esquema de las aplicaciones de escritorio de OAuth (RFC 8252,
redirección a loopback). El plugin nunca ve la contraseña de la cuenta y el
token no cierra la sesión de la web. Ver docs/DECISIONS.md de la API
(2026-11-27, plugin de QGIS).
"""

from __future__ import annotations

import hmac
import html
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

from qgis.core import Qgis, QgsApplication, QgsAuthMethodConfig
from qgis.PyQt.QtCore import QObject, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtNetwork import QHostAddress, QTcpServer

from .i18n import tr

LOGIN_TIMEOUT_MS = 5 * 60 * 1000
_MAX_REQUEST_BYTES = 64 * 1024
AUTH_CONFIG_NAME = "Green Map"


def _page(title: str, message: str) -> bytes:
    body = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{html.escape(title)}</title>"
        "<style>body{font-family:system-ui,sans-serif;background:#f8fafc;color:#1e293b;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:1rem}"
        "main{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:2rem;max-width:28rem}"
        "h1{color:#15803d;font-size:1.25rem;margin:0 0 .5rem}</style></head>"
        f"<body><main><h1>{html.escape(title)}</h1><p>{html.escape(message)}</p></main></body></html>"
    )
    return body.encode("utf-8")


def _response(status: str, body: bytes) -> bytes:
    head = (
        f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
        "Referrer-Policy: no-referrer\r\nConnection: close\r\n\r\n"
    )
    return head.encode("ascii") + body


def parse_http_request(data: bytes) -> tuple[str, str, dict[str, str]] | None:
    """(método, ruta, campos del formulario o de la query) o None si aún no ha
    llegado entero. Solo lo justo para el POST de la web."""
    head_end = data.find(b"\r\n\r\n")
    if head_end < 0:
        return None
    head = data[:head_end].decode("latin-1")
    lines = head.split("\r\n")
    try:
        method, target, _ = lines[0].split(" ", 2)
    except ValueError:
        return ("", "", {})
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    length = int(headers.get("content-length") or 0)
    body = data[head_end + 4:]
    if len(body) < length:
        return None
    parts = urlsplit(target)
    raw = body[:length].decode("utf-8", "replace") if method == "POST" else parts.query
    fields = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
    return method, parts.path, fields


class BrowserLogin(QObject):
    """Una espera de autorización. Emite `succeeded(dict)` con los campos de la
    web o `failed(str)` con el motivo: `denied`, `timeout` o un error."""

    succeeded = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.server = QTcpServer(self)
        self.server.newConnection.connect(self._on_connection)
        self.state = secrets.token_urlsafe(32)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self._finish(error="timeout"))
        self._buffers: dict = {}
        self._done = False

    @property
    def port(self) -> int:
        return self.server.serverPort()

    def authorize_url(self, web_url: str) -> str:
        client = f"QGIS {Qgis.version().split('-')[0]}"
        query = urlencode({"port": self.port, "state": self.state, "client": client})
        return f"{web_url.rstrip('/')}/qgis/authorize?{query}"

    def start(self, web_url: str, open_browser: bool = True) -> str:
        if not self.server.listen(QHostAddress(QHostAddress.SpecialAddress.LocalHost), 0):
            raise OSError(self.server.errorString())
        self.timer.start(LOGIN_TIMEOUT_MS)
        url = self.authorize_url(web_url)
        if open_browser:
            QDesktopServices.openUrl(QUrl(url))
        return url

    def cancel(self) -> None:
        self._finish(error="cancelled", emit=False)

    def _on_connection(self) -> None:
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            self._buffers[socket] = b""
            socket.readyRead.connect(lambda s=socket: self._on_ready(s))
            socket.disconnected.connect(lambda s=socket: self._forget(s))

    def _forget(self, socket) -> None:
        self._buffers.pop(socket, None)
        socket.deleteLater()

    def _reply(self, socket, status: str, title_key: str, message_key: str) -> None:
        socket.write(_response(status, _page(tr(title_key), tr(message_key))))
        socket.flush()
        socket.disconnectFromHost()

    def _on_ready(self, socket) -> None:
        data = self._buffers.get(socket, b"") + bytes(socket.readAll())
        if len(data) > _MAX_REQUEST_BYTES:
            self._reply(socket, "413 Payload Too Large", "menu", "browser_bad_request")
            return
        self._buffers[socket] = data
        parsed = parse_http_request(data)
        if parsed is None:
            return
        method, path, fields = parsed
        if self._done or path != "/callback" or method != "POST":
            self._reply(socket, "404 Not Found", "menu", "browser_bad_request")
            return
        if not hmac.compare_digest(fields.get("state", ""), self.state):
            # Otra página no puede colar un token: no conoce `state`.
            self._reply(socket, "400 Bad Request", "menu", "browser_bad_request")
            return
        if fields.get("error"):
            self._reply(socket, "200 OK", "menu", "browser_cancelled")
            self._finish(error="denied")
            return
        if not fields.get("token", "").startswith("gm_") or not fields.get("api_url", "").startswith("http"):
            self._reply(socket, "400 Bad Request", "menu", "browser_bad_request")
            return
        self._reply(socket, "200 OK", "browser_done_title", "browser_done")
        self._finish(fields=fields)

    def _finish(self, fields: dict | None = None, error: str | None = None, emit: bool = True) -> None:
        if self._done:
            return
        self._done = True
        self.timer.stop()
        # Se deja de escuchar enseguida; las conexiones abiertas terminan solas.
        self.server.close()
        if not emit:
            return
        # Se avisa en la siguiente vuelta del bucle de eventos, fuera del slot
        # del socket: quien lo recibe hace peticiones bloqueantes (con su
        # propio bucle) y el socket se borra al desconectarse.
        if fields is not None:
            QTimer.singleShot(0, lambda: self.succeeded.emit(fields))
        else:
            QTimer.singleShot(0, lambda: self.failed.emit(error or "error"))


def save_credentials(account: str, token: str, existing_id: str = "") -> str:
    """Guarda (o actualiza) la configuración «Básica» de Green Map en el
    almacén de autenticación de QGIS y devuelve su id. QGIS pide la contraseña
    maestra la primera vez."""
    manager = QgsApplication.authManager()
    if manager.isDisabled():
        raise RuntimeError(manager.disabledMessage())
    if not manager.masterPasswordIsSet() and not manager.setMasterPassword(True):
        raise RuntimeError(tr("auth_store_failed"))
    config = QgsAuthMethodConfig("Basic")
    config.setName(AUTH_CONFIG_NAME)
    config.setConfig("username", account or "green-map")
    config.setConfig("password", token)
    if existing_id and existing_id in manager.configIds():
        config.setId(existing_id)
        ok = manager.updateAuthenticationConfig(config)
    else:
        result = manager.storeAuthenticationConfig(config)
        ok = result[0] if isinstance(result, tuple) else bool(result)
        if isinstance(result, tuple) and len(result) > 1:
            config = result[1]
    if not ok or not config.id():
        raise RuntimeError(tr("auth_store_failed"))
    return config.id()


def remove_credentials(config_id: str) -> None:
    if config_id:
        manager = QgsApplication.authManager()
        if config_id in manager.configIds():
            manager.removeAuthenticationConfig(config_id)
