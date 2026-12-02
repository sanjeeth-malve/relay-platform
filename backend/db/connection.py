"""AsyncPG connection configuration helpers."""

from __future__ import annotations

from typing import Any

from backend.core.config import Settings, get_settings, validate_db_schema


def engine_connect_args(settings: Settings | None = None) -> dict[str, Any]:
    """Return asyncpg connect_args setting search_path to the validated DB_SCHEMA."""
    cfg = settings or get_settings()
    schema = validate_db_schema(cfg.DB_SCHEMA)
    return {"server_settings": {"search_path": schema}}
