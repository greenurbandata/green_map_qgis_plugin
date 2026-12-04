"""Peticiones a la API de Green Map con la red de QGIS (proxy, certificados y
autenticación de QGIS). La autenticación es la configuración «Básica» que crea
auth.py: usuario = correo, contraseña = token personal `gm_…`, que la API
acepta solo en el servicio OGC (`/api/v1/ogc/…`)."""

from __future__ import annotations

import json
from urllib.parse import urlencode

from qgis.core import QgsBlockingNetworkRequest
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest


class ApiError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code

    @property
    def unauthorized(self) -> bool:
        return self.status == 401


def _error_message(content: bytes) -> tuple[str | None, str | None]:
    """(código, mensaje) del cuerpo de error de la API: `{detail, code}`."""
    try:
        body = json.loads(content.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, None
    if not isinstance(body, dict):
        return None, None
    detail = body.get("detail")
    if isinstance(detail, dict):
        detail = detail.get("message") or detail.get("code")
    return body.get("code"), detail if isinstance(detail, str) else None


def _check(blocking, url: str) -> bytes:
    reply = blocking.reply()
    status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
    content = bytes(reply.content())
    if status and status >= 400 or (not status and blocking.errorMessage()):
        code, message = _error_message(content)
        raise ApiError(message or blocking.errorMessage() or f"HTTP {status}", status, code)
    return content


def delete(url: str, authcfg: str = "") -> None:
    request = QNetworkRequest(QUrl(url))
    blocking = QgsBlockingNetworkRequest()
    if authcfg:
        blocking.setAuthCfg(authcfg)
    blocking.deleteResource(request)
    _check(blocking, url)


def get_json(url: str, authcfg: str = "", params: dict | None = None) -> dict:
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"
    request = QNetworkRequest(QUrl(url))
    request.setRawHeader(b"Accept", b"application/json")
    blocking = QgsBlockingNetworkRequest()
    if authcfg:
        blocking.setAuthCfg(authcfg)
    error = blocking.get(request, True)
    reply = blocking.reply()
    status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
    content = bytes(reply.content())
    if error != QgsBlockingNetworkRequest.ErrorCode.NoError or (status and status >= 400):
        code, message = _error_message(content)
        raise ApiError(message or blocking.errorMessage() or f"HTTP {status}", status, code)
    try:
        return json.loads(content.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError(f"Invalid JSON from {url}", status) from exc


def ogc_root(api_url: str) -> str:
    """`https://api…/api/v1` → `https://api…/api/v1/ogc`."""
    return f"{api_url.rstrip('/')}/ogc"


def projects(api_url: str, authcfg: str) -> list[dict]:
    """[{id, name, url, can_edit}] de la cuenta (o el proyecto del token)."""
    return get_json(f"{ogc_root(api_url)}/projects", authcfg).get("projects", [])


def collections(project_url: str, authcfg: str) -> list[dict]:
    return get_json(f"{project_url}/collections", authcfg).get("collections", [])


def layer_form(project_url: str, collection_id: str, authcfg: str, lang: str) -> dict:
    return get_json(f"{project_url}/collections/{collection_id}/form", authcfg, {"lang": lang})


def layer_style(project_url: str, collection_id: str, authcfg: str, lang: str) -> dict:
    """Simbología de la capa (iconos y colores de la web)."""
    return get_json(f"{project_url}/collections/{collection_id}/style", authcfg, {"lang": lang})


def revoke_token(api_url: str, authcfg: str) -> None:
    """El token con el que se llama deja de valer (cerrar sesión)."""
    delete(f"{ogc_root(api_url)}/token", authcfg)


# --- importación (la de la web, bajo /ogc/projects/{id}/imports) ---------------------
def _send(method: str, url: str, authcfg: str, body: bytes = b"", content_type: str | None = None,
          params: dict | None = None) -> dict:
    from qgis.PyQt.QtCore import QByteArray

    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"
    request = QNetworkRequest(QUrl(url))
    request.setRawHeader(b"Accept", b"application/json")
    if content_type:
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, content_type)
    blocking = QgsBlockingNetworkRequest()
    if authcfg:
        blocking.setAuthCfg(authcfg)
    data = QByteArray(body)
    if method == "PUT":
        blocking.put(request, data)
    else:
        blocking.post(request, data, True)
    content = _check(blocking, url)
    try:
        return json.loads(content.decode("utf-8")) if content else {}
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError(f"Invalid JSON from {url}") from exc


def import_tables(project_url: str, authcfg: str, lang: str) -> list[dict]:
    return get_json(f"{project_url}/imports/tables", authcfg, {"lang": lang})


def import_preview(project_url: str, table: str, path: str, authcfg: str, lang: str) -> dict:
    """Sube el fichero (GeoPackage) y devuelve el avance con el mapeo propuesto."""
    import uuid
    from pathlib import Path

    boundary = f"----greenmap{uuid.uuid4().hex}"
    name = Path(path).name
    content = Path(path).read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
    return _send("POST", f"{project_url}/imports/preview", authcfg, body,
                 f"multipart/form-data; boundary={boundary}", {"target_table": table, "lang": lang})


def import_mapping(project_url: str, import_id: str, mapping: dict, authcfg: str) -> dict:
    return _send("PUT", f"{project_url}/imports/{import_id}/mapping", authcfg,
                 json.dumps(mapping).encode("utf-8"), "application/json")


def import_confirm(project_url: str, import_id: str, authcfg: str, lang: str) -> dict:
    return _send("POST", f"{project_url}/imports/{import_id}/confirm", authcfg, params={"lang": lang})


def qgis_layers(project_url: str, collection_ids: list[str], authcfg: str, lang: str) -> dict | None:
    """Formulario y estilo de varias capas en una petición: {forms, styles,
    errors}. None si la API es anterior (sin la ruta): entonces se piden capa a
    capa."""
    try:
        return get_json(f"{project_url}/qgis-layers", authcfg,
                        {"collections": ",".join(collection_ids), "lang": lang})
    except ApiError as exc:
        if exc.status == 404:
            return None
        raise


def revisions_url(project_url: str) -> str:
    """Huellas de las capas del proyecto ({"revisions": {capa: huella}})."""
    return f"{project_url}/revisions"


# --- filtro por zona (2026-12-03) ------------------------------------------------------
def scoped_url(project_url: str, scope: str) -> str:
    """Servicio del proyecto filtrado por una zona (`gz-<id>`, `d-<id>`, `z-<id>`):
    las capas cargadas desde aquí solo bajan lo que toca esa zona."""
    return f"{project_url}/in/{scope}" if scope else project_url


def scopes(project_url: str, authcfg: str) -> dict:
    """{green_zones|districts|zones: [{scope, label}]}. Vacío con una API
    anterior (sin la ruta)."""
    try:
        return get_json(f"{project_url}/scopes", authcfg).get("scopes", {})
    except ApiError as exc:
        if exc.status == 404:
            return {}
        raise


# --- versiones de los elementos y escrituras (conflictos y sin conexión) ---------------
VERSION_CHUNK = 500


def versions(project_url: str, collection_id: str, ids: list[int], authcfg: str) -> dict[str, str | None]:
    """`gm_version` actual de cada id (None si ya no existe en Green Map)."""
    out: dict[str, str | None] = {}
    wanted = sorted({int(i) for i in ids})
    for start in range(0, len(wanted), VERSION_CHUNK):
        chunk = wanted[start:start + VERSION_CHUNK]
        data = get_json(f"{project_url}/collections/{collection_id}/versions", authcfg,
                        {"ids": ",".join(str(i) for i in chunk)})
        out.update(data.get("versions", {}))
    return out


def item(project_url: str, collection_id: str, feature_id: int, authcfg: str) -> dict:
    return get_json(f"{project_url}/collections/{collection_id}/items/{feature_id}", authcfg)


def send(method: str, url: str, authcfg: str = "", body: dict | None = None,
         timeout_ms: int = 60_000) -> tuple[int, bytes, str]:
    """Petición con cualquier verbo (PATCH incluido, que QgsBlockingNetworkRequest
    no tiene). Devuelve (estado, cuerpo, Location)."""
    from qgis.core import QgsApplication, QgsNetworkAccessManager
    from qgis.PyQt.QtCore import QByteArray, QEventLoop, QTimer
    from qgis.PyQt.QtNetwork import QNetworkReply

    request = QNetworkRequest(QUrl(url))
    request.setRawHeader(b"Accept", b"application/json")
    data = QByteArray(json.dumps(body).encode("utf-8") if body is not None else b"")
    if body is not None:
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/geo+json")
    if authcfg:
        QgsApplication.authManager().updateNetworkRequest(request, authcfg)
    reply = QgsNetworkAccessManager.instance().sendCustomRequest(request, method.encode("ascii"), data)
    if not reply.isFinished():
        loop = QEventLoop()
        reply.finished.connect(loop.quit)
        QTimer.singleShot(timeout_ms, loop.quit)
        loop.exec()
    if not reply.isFinished():
        reply.abort()
        reply.deleteLater()
        raise ApiError(f"Timeout: {method} {url}")
    status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
    content = bytes(reply.readAll())
    location = bytes(reply.rawHeader(b"Location")).decode("utf-8", "replace")
    error = reply.error()
    message = reply.errorString()
    reply.deleteLater()
    if status >= 400 or (not status and error != QNetworkReply.NetworkError.NoError):
        code, detail = _error_message(content)
        raise ApiError(detail or message or f"HTTP {status}", status or None, code)
    return status, content, location


def create_item(project_url: str, collection_id: str, feature: dict, authcfg: str) -> int | None:
    """Alta; devuelve el id nuevo (de `Location`)."""
    _status, _content, location = send("POST", f"{project_url}/collections/{collection_id}/items",
                                       authcfg, feature)
    tail = location.rstrip("/").rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else None


def patch_item(project_url: str, collection_id: str, feature_id: int, changes: dict, authcfg: str) -> None:
    send("PATCH", f"{project_url}/collections/{collection_id}/items/{feature_id}", authcfg, changes)


def delete_item(project_url: str, collection_id: str, feature_id: int, authcfg: str) -> None:
    send("DELETE", f"{project_url}/collections/{collection_id}/items/{feature_id}", authcfg)
