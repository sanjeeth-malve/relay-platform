"""AsyncPG and SQLAlchemy async engine configuration helpers."""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote, urlsplit

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from backend.core.config import Settings, get_settings, validate_db_schema
from backend.core.errors import ServiceUnavailableError
from backend.core.logging import redact_secrets

_ALLOWED_POSTGRES_DRIVERS: frozenset[str] = frozenset(
    {
        "postgres",
        "postgresql",
        "postgresql+asyncpg",
    }
)


class DatabaseConfigurationError(ServiceUnavailableError):
    """Raised when PostgreSQL database configuration is missing or invalid."""


def collect_redaction_secrets(settings: Settings | None = None) -> list[str]:
    """Collect configured secrets plus parsed database URL passwords for log/error redaction."""
    cfg = settings or get_settings()
    collected: list[str] = []
    seen: set[str] = set()

    def _add(val: str | None) -> None:
        if val and val not in seen:
            seen.add(val)
            collected.append(val)

    for secret in cfg.secret_values():
        _add(secret)
    if cfg.DATABASE_URL is not None:
        raw_url = cfg.DATABASE_URL.get_secret_value().strip()
        _add(raw_url)
        parsed = urlsplit(raw_url)
        if parsed.password:
            _add(parsed.password)
            _add(unquote(parsed.password))
    return collected


def engine_connect_args(settings: Settings | None = None) -> dict[str, Any]:
    """Return asyncpg connect_args setting search_path to the validated DB_SCHEMA."""
    cfg = settings or get_settings()
    schema = validate_db_schema(cfg.DB_SCHEMA)
    return {"server_settings": {"search_path": schema}}


def _parse_asyncpg_url(raw_url: str) -> tuple[URL, str | None]:
    """Parse and validate a PostgreSQL DSN, extracting any sslmode query parameter."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise DatabaseConfigurationError(
            "DATABASE_URL is not configured. Set DATABASE_URL in the environment or .env."
        )

    try:
        parsed = make_url(cleaned)
    except (ArgumentError, ValueError):
        raise DatabaseConfigurationError(
            "Invalid DATABASE_URL configuration. "
            "Expected postgresql://, postgres://, or postgresql+asyncpg:// DSN."
        ) from None

    if parsed.drivername not in _ALLOWED_POSTGRES_DRIVERS:
        raise DatabaseConfigurationError(
            "DATABASE_URL must use a PostgreSQL scheme "
            "(postgresql://, postgres://, or postgresql+asyncpg://)."
        )

    if not parsed.host:
        raise DatabaseConfigurationError("DATABASE_URL must specify a PostgreSQL host.")

    query = dict(parsed.query)
    raw_sslmode = query.pop("sslmode", None)
    sslmode = raw_sslmode[0] if isinstance(raw_sslmode, (list, tuple)) else raw_sslmode

    normalized = parsed.set(drivername="postgresql+asyncpg", query=query)
    return normalized, sslmode


def normalize_asyncpg_url(database_url: str) -> str:
    """Validate and normalize a PostgreSQL connection URL to use the asyncpg driver."""
    parsed, _ = _parse_asyncpg_url(database_url)
    return parsed.render_as_string(hide_password=False)


def resolve_database_url(settings: Settings | None = None) -> str:
    """Extract and validate DATABASE_URL from Settings without exposing credentials."""
    cfg = settings or get_settings()
    raw_url = cfg.DATABASE_URL.get_secret_value().strip() if cfg.DATABASE_URL else ""
    if not raw_url:
        raise DatabaseConfigurationError(
            "DATABASE_URL is not configured. Set DATABASE_URL in the environment or .env."
        )
    parsed, _ = _parse_asyncpg_url(raw_url)
    return parsed.render_as_string(hide_password=False)


def _merge_connect_args(
    cfg: Settings,
    *,
    sslmode: str | None,
    extra_connect_args: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge engine_connect_args(cfg) with optional caller/SSL settings safely."""
    base_args = engine_connect_args(cfg)
    merged: dict[str, Any] = dict(extra_connect_args or {})

    # Preserve DB_SCHEMA search_path isolation even if caller supplies server_settings.
    caller_server_settings = merged.get("server_settings")
    if isinstance(caller_server_settings, dict):
        combined_server_settings = {
            **caller_server_settings,
            **base_args["server_settings"],
        }
    else:
        combined_server_settings = dict(base_args["server_settings"])

    merged["server_settings"] = combined_server_settings

    # asyncpg expects `ssl` rather than libpq `sslmode`.
    if sslmode is not None and "ssl" not in merged:
        merged["ssl"] = sslmode

    return merged


def create_db_engine(
    settings: Settings | None = None,
    *,
    pool_pre_ping: bool = True,
    **engine_kwargs: Any,
) -> AsyncEngine:
    """Create a lazy SQLAlchemy AsyncEngine configured for asyncpg and DB_SCHEMA."""
    cfg = settings or get_settings()
    raw_url = cfg.DATABASE_URL.get_secret_value().strip() if cfg.DATABASE_URL else ""
    if not raw_url:
        raise DatabaseConfigurationError(
            "DATABASE_URL is not configured. Set DATABASE_URL in the environment or .env."
        )

    secrets = collect_redaction_secrets(cfg)
    parsed_url, sslmode = _parse_asyncpg_url(raw_url)
    extra_connect_args = engine_kwargs.pop("connect_args", None)
    connect_args = _merge_connect_args(
        cfg,
        sslmode=sslmode,
        extra_connect_args=extra_connect_args if isinstance(extra_connect_args, dict) else None,
    )

    # Never enable SQL echo by default so literals/parameters are not leaked to stdout.
    engine_kwargs.setdefault("echo", False)

    try:
        return create_async_engine(
            parsed_url,
            connect_args=connect_args,
            pool_pre_ping=pool_pre_ping,
            **engine_kwargs,
        )
    except Exception as exc:
        safe_msg = redact_secrets(str(exc), secrets)
        raise DatabaseConfigurationError(
            f"Failed to configure PostgreSQL async engine ({safe_msg})."
        ) from None


async def dispose_db_engine(engine: AsyncEngine | None) -> None:
    """Dispose an AsyncEngine connection pool safely if initialized."""
    if engine is not None:
        await engine.dispose()
