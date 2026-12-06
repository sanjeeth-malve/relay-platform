"""AsyncPG and SQLAlchemy async engine configuration helpers."""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote, urlsplit

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from backend.core.config import (
    DEFAULT_DB_MAX_OVERFLOW,
    DEFAULT_DB_POOL_SIZE,
    Settings,
    get_settings,
    validate_db_schema,
)
from backend.core.errors import ServiceUnavailableError
from backend.core.logging import redact_secrets

_ALLOWED_POSTGRES_DRIVERS: frozenset[str] = frozenset(
    {
        "postgres",
        "postgresql",
        "postgresql+asyncpg",
    }
)
_LOCAL_DB_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1", "postgres", "db"})
_REQUIRED_PROD_SSL_MODES: frozenset[str] = frozenset({"require", "verify-ca", "verify-full"})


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


DEFAULT_DB_POOL_RECYCLE_SECONDS = 1800
DEFAULT_DB_POOL_TIMEOUT_SECONDS = 30


def is_local_db_host(host: str | None) -> bool:
    """Return True only for explicit local/Docker-internal database hostnames."""
    cleaned = (host or "").strip().strip("[]").lower()
    return cleaned in _LOCAL_DB_HOSTS


def _validate_remote_prod_sslmode(
    host: str | None,
    sslmode: str | None,
    *,
    auth_mode: str,
) -> str | None:
    """Enforce verified SSL mode on remote Postgres hosts in AUTH_MODE=prod."""
    normalized = sslmode.strip().lower() if isinstance(sslmode, str) and sslmode.strip() else None
    if auth_mode == "prod" and not is_local_db_host(host):
        if normalized is None:
            raise DatabaseConfigurationError(
                "Production DATABASE_URL for remote hosts must explicitly specify "
                "sslmode=require, verify-ca, or verify-full."
            )
        if normalized not in _REQUIRED_PROD_SSL_MODES:
            raise DatabaseConfigurationError(
                "Production DATABASE_URL for remote hosts must use "
                f"sslmode=require, verify-ca, or verify-full (sslmode={normalized} is forbidden)."
            )
    return normalized


def _is_pgbouncer_pooler(parsed_url: URL, raw_query: dict[str, Any]) -> bool:
    """Detect Supabase transaction pooler (port 6543 or pgbouncer=true query param)."""
    if parsed_url.port == 6543:
        return True
    pgb_flag = raw_query.get("pgbouncer")
    if isinstance(pgb_flag, (list, tuple)):
        pgb_flag = pgb_flag[0] if pgb_flag else None
    return str(pgb_flag or "").strip().lower() in ("1", "true", "yes")


def _parse_asyncpg_url(raw_url: str) -> tuple[URL, str | None, bool]:
    """Parse and validate a PostgreSQL DSN, extracting any sslmode/pgbouncer params."""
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
    is_pgbouncer = _is_pgbouncer_pooler(parsed, query)
    query.pop("pgbouncer", None)
    raw_sslmode = query.pop("sslmode", None)
    sslmode = raw_sslmode[0] if isinstance(raw_sslmode, (list, tuple)) else raw_sslmode

    normalized = parsed.set(drivername="postgresql+asyncpg", query=query)
    return normalized, sslmode, is_pgbouncer


def normalize_asyncpg_url(database_url: str) -> str:
    """Validate and normalize a PostgreSQL connection URL to use the asyncpg driver."""
    parsed, _, _ = _parse_asyncpg_url(database_url)
    return parsed.render_as_string(hide_password=False)


def resolve_database_url(settings: Settings | None = None) -> str:
    """Extract and validate DATABASE_URL from Settings without exposing credentials."""
    cfg = settings or get_settings()
    raw_url = cfg.DATABASE_URL.get_secret_value().strip() if cfg.DATABASE_URL else ""
    if not raw_url:
        raise DatabaseConfigurationError(
            "DATABASE_URL is not configured. Set DATABASE_URL in the environment or .env."
        )
    parsed, _, _ = _parse_asyncpg_url(raw_url)
    return parsed.render_as_string(hide_password=False)


def validate_production_database_config(settings: Settings | None = None) -> list[str]:
    """Return blocking production DB configuration issues (empty when safe)."""
    cfg = settings or get_settings()
    issues: list[str] = []
    try:
        validate_db_schema(cfg.DB_SCHEMA)
    except ValueError as exc:
        issues.append(str(exc))

    raw_url = cfg.DATABASE_URL.get_secret_value().strip() if cfg.DATABASE_URL else ""
    if not raw_url:
        issues.append("DATABASE_URL is required.")
        return issues

    try:
        parsed, sslmode, _ = _parse_asyncpg_url(raw_url)
    except DatabaseConfigurationError as exc:
        issues.append(exc.message)
        return issues

    try:
        _validate_remote_prod_sslmode(parsed.host, sslmode, auth_mode=cfg.AUTH_MODE)
    except DatabaseConfigurationError as exc:
        issues.append(exc.message)

    pool_size = getattr(cfg, "DB_POOL_SIZE", DEFAULT_DB_POOL_SIZE)
    max_overflow = getattr(cfg, "DB_MAX_OVERFLOW", DEFAULT_DB_MAX_OVERFLOW)
    if not isinstance(pool_size, int) or isinstance(pool_size, bool) or pool_size < 1:
        issues.append("DB_POOL_SIZE must be an integer >= 1.")
    if not isinstance(max_overflow, int) or isinstance(max_overflow, bool) or max_overflow < 0:
        issues.append("DB_MAX_OVERFLOW must be an integer >= 0.")

    return issues


def validate_development_database_config(settings: Settings | None = None) -> list[str]:
    """Return blocking dev DB configuration issues; forbids remote/production hosts."""
    cfg = settings or get_settings()
    issues: list[str] = []
    try:
        validate_db_schema(cfg.DB_SCHEMA)
    except ValueError as exc:
        issues.append(str(exc))

    raw_url = cfg.DATABASE_URL.get_secret_value().strip() if cfg.DATABASE_URL else ""
    if not raw_url:
        issues.append("DATABASE_URL is required in AUTH_MODE=dev.")
        return issues

    try:
        parsed, _, _ = _parse_asyncpg_url(raw_url)
    except DatabaseConfigurationError as exc:
        issues.append(exc.message)
        return issues

    if not is_local_db_host(parsed.host):
        issues.append(
            "AUTH_MODE=dev requires a local PostgreSQL host (localhost, 127.0.0.1, or ::1); "
            "remote DATABASE_URL hosts are forbidden in dev mode."
        )

    pool_size = getattr(cfg, "DB_POOL_SIZE", DEFAULT_DB_POOL_SIZE)
    max_overflow = getattr(cfg, "DB_MAX_OVERFLOW", DEFAULT_DB_MAX_OVERFLOW)
    if not isinstance(pool_size, int) or isinstance(pool_size, bool) or pool_size < 1:
        issues.append("DB_POOL_SIZE must be an integer >= 1.")
    if not isinstance(max_overflow, int) or isinstance(max_overflow, bool) or max_overflow < 0:
        issues.append("DB_MAX_OVERFLOW must be an integer >= 0.")

    return issues


def _merge_connect_args(
    cfg: Settings,
    *,
    host: str | None,
    sslmode: str | None,
    is_pgbouncer: bool = False,
    extra_connect_args: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge engine_connect_args(cfg) with optional caller/SSL/pooler settings safely."""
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

    # Disable asyncpg prepared-statement cache for PgBouncer / Supabase transaction pooler (6543).
    if is_pgbouncer:
        merged.setdefault("statement_cache_size", 0)

    enforced_ssl = _validate_remote_prod_sslmode(host, sslmode, auth_mode=cfg.AUTH_MODE)
    if "ssl" in merged:
        caller_ssl = merged["ssl"]
        if cfg.AUTH_MODE == "prod" and not is_local_db_host(host):
            if caller_ssl is False or caller_ssl is None:
                raise DatabaseConfigurationError(
                    "Production remote PostgreSQL connections cannot disable TLS via connect_args."
                )
            if (
                isinstance(caller_ssl, str)
                and caller_ssl.strip().lower() not in _REQUIRED_PROD_SSL_MODES
            ):
                raise DatabaseConfigurationError(
                    "Production remote PostgreSQL connect_args['ssl'] cannot downgrade TLS."
                )
    elif enforced_ssl is not None:
        merged["ssl"] = enforced_ssl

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
    parsed_url, sslmode, is_pgbouncer = _parse_asyncpg_url(raw_url)
    extra_connect_args = engine_kwargs.pop("connect_args", None)
    connect_args = _merge_connect_args(
        cfg,
        host=parsed_url.host,
        sslmode=sslmode,
        is_pgbouncer=is_pgbouncer,
        extra_connect_args=extra_connect_args if isinstance(extra_connect_args, dict) else None,
    )

    pool_size = getattr(cfg, "DB_POOL_SIZE", DEFAULT_DB_POOL_SIZE)
    max_overflow = getattr(cfg, "DB_MAX_OVERFLOW", DEFAULT_DB_MAX_OVERFLOW)
    if not isinstance(pool_size, int) or isinstance(pool_size, bool) or pool_size < 1:
        raise DatabaseConfigurationError("DB_POOL_SIZE must be an integer >= 1.")
    if not isinstance(max_overflow, int) or isinstance(max_overflow, bool) or max_overflow < 0:
        raise DatabaseConfigurationError("DB_MAX_OVERFLOW must be an integer >= 0.")

    # Never enable SQL echo by default so literals/parameters are not leaked to stdout.
    engine_kwargs.setdefault("echo", False)
    if getattr(engine_kwargs.get("poolclass"), "__name__", None) != "NullPool":
        engine_kwargs.setdefault("pool_size", pool_size)
        engine_kwargs.setdefault("max_overflow", max_overflow)
        engine_kwargs.setdefault("pool_timeout", DEFAULT_DB_POOL_TIMEOUT_SECONDS)
    engine_kwargs.setdefault("pool_recycle", DEFAULT_DB_POOL_RECYCLE_SECONDS)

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
