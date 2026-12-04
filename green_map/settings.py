"""Ajustes del complemento (QgsSettings, sección «green_map/»). El token no se
guarda aquí: va cifrado en el almacén de autenticación de QGIS (auth.py) y
aquí solo queda el id de esa configuración."""

from __future__ import annotations

from qgis.core import QgsSettings

_PREFIX = "green_map/"
# Cada cuánto se buscan cambios (refresh.py: una petición pequeña; solo se
# recargan las capas que cambian).
DEFAULT_REFRESH_MINUTES = 1


def _settings() -> QgsSettings:
    return QgsSettings()


def get(key: str, default=None):
    return _settings().value(_PREFIX + key, default)


def set_value(key: str, value) -> None:
    _settings().setValue(_PREFIX + key, value)


def remove(key: str) -> None:
    _settings().remove(_PREFIX + key)


def web_url() -> str:
    return str(get("web_url", "") or "").strip().rstrip("/")


def api_url() -> str:
    return str(get("api_url", "") or "").strip().rstrip("/")


def authcfg() -> str:
    return str(get("authcfg", "") or "")


def email() -> str:
    return str(get("email", "") or "")


def expires_at() -> str:
    return str(get("expires_at", "") or "")


def refresh_minutes() -> int:
    try:
        return max(0, int(get("refresh_minutes", DEFAULT_REFRESH_MINUTES)))
    except (TypeError, ValueError):
        return DEFAULT_REFRESH_MINUTES


def last_project() -> int | None:
    try:
        value = get("last_project")
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def save_session(*, api: str, authcfg_id: str, account: str, expires: str) -> None:
    set_value("api_url", api.rstrip("/"))
    set_value("authcfg", authcfg_id)
    set_value("email", account)
    set_value("expires_at", expires)


def clear_session() -> None:
    for key in ("authcfg", "email", "expires_at"):
        remove(key)


def flag(key: str, default: bool) -> bool:
    """Ajuste sí/no (QgsSettings puede devolverlo como texto)."""
    value = get(key, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes")
