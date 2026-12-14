"""Inställningar som kan ändras i gränssnittet (sparas i databasen)."""
from __future__ import annotations

from .db import session_scope
from .models import AppSetting

DEFAULTS = {
    "respektera_reklamspaerr": "1",
}

LABELS = {
    "respektera_reklamspaerr": "Räkna inte företag med reklamspärr hos SCB som kvalificerade",
}

_cache: dict[str, str] = {}


def get(key: str) -> str:
    if key in _cache:
        return _cache[key]
    try:
        with session_scope() as s:
            row = s.get(AppSetting, key)
            value = row.value if row else DEFAULTS.get(key, "")
    except Exception:  # noqa: BLE001 - tabellen kan saknas före init
        value = DEFAULTS.get(key, "")
    _cache[key] = value
    return value


def get_bool(key: str, default: bool = False) -> bool:
    value = get(key)
    if value == "":
        return default
    return value in {"1", "true", "ja"}


def set_value(key: str, value: str) -> None:
    with session_scope() as s:
        row = s.get(AppSetting, key)
        if row:
            row.value = value
        else:
            s.add(AppSetting(key=key, value=value))
    _cache[key] = value


def clear_cache() -> None:
    _cache.clear()
