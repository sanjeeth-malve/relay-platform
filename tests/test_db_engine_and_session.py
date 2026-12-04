"""Offline tests for async SQLAlchemy engine, session factory, dependency, and lifecycle."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from typing import Any

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

import backend.db.connection as conn_module
from backend.core.config import Settings, get_settings
from backend.db import (
    DatabaseConfigurationError,
    DatabaseManager,
    create_db_engine,
    create_session_factory,
    dispose_db_engine,
    engine_connect_args,
    get_db_manager,
    get_db_session,
    normalize_asyncpg_url,
    resolve_database_url,
)
from backend.db.connection import validate_production_database_config
from backend.main import create_app


class _FakeSession:
    def __init__(self) -> None:
        self.rolled_back = False
        self.closed = False

    async def rollback(self) -> None:
        self.rolled_back = True

    async def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    "raw_url",
    [
        "postgresql://postgres:pw@localhost:5432/relay",
        "postgres://postgres:pw@localhost:5432/relay",
        "postgresql+asyncpg://postgres:pw@localhost:5432/relay",
    ],
)
async def test_engine_configuration_normalizes_postgres_schemes(raw_url: str) -> None:
    settings = Settings(DATABASE_URL=raw_url, DB_SCHEMA="relay_sanjeet", _env_file=None)
    engine = create_db_engine(settings)
    try:
        assert isinstance(engine, AsyncEngine)
        assert engine.url.drivername == "postgresql+asyncpg"
        assert engine.dialect.name == "postgresql"
        assert engine.echo is False
        assert engine.pool._pre_ping is True
    finally:
        await dispose_db_engine(engine)


def test_db_schema_search_path_and_sslmode_propagation(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def _spy_create_async_engine(url: Any, **kwargs: Any) -> str:
        captured["url"] = url
        captured["kwargs"] = kwargs
        return "fake-engine"

    monkeypatch.setattr(conn_module, "create_async_engine", _spy_create_async_engine)

    settings = Settings(
        DATABASE_URL="postgres://user:secretpw@db.example.com:5432/postgres?sslmode=require",
        DB_SCHEMA="relay_sanjeet",
        _env_file=None,
    )
    engine = create_db_engine(
        settings,
        connect_args={"server_settings": {"application_name": "relay", "search_path": "public"}},
    )

    assert engine == "fake-engine"
    assert str(captured["url"].drivername) == "postgresql+asyncpg"
    assert "sslmode" not in captured["url"].query
    assert captured["kwargs"]["connect_args"] == {
        **engine_connect_args(settings),
        "ssl": "require",
        "server_settings": {
            "application_name": "relay",
            "search_path": "relay_sanjeet",
        },
    }
    assert captured["kwargs"]["pool_pre_ping"] is True
    assert captured["kwargs"]["echo"] is False


async def test_session_factory_configuration() -> None:
    settings = Settings(
        DATABASE_URL="postgresql://user:pw@localhost:5432/relay",
        DB_SCHEMA="relay_dev",
        _env_file=None,
    )
    engine = create_db_engine(settings)
    try:
        session_factory = create_session_factory(engine)
        assert session_factory.kw["bind"] is engine
        assert session_factory.kw["autoflush"] is False
        assert session_factory.kw["expire_on_commit"] is False
        assert session_factory.class_ is AsyncSession

        session = session_factory()
        assert isinstance(session, AsyncSession)
        assert session.bind is engine
        assert session.sync_session.bind is engine.sync_engine
        await session.close()
    finally:
        await dispose_db_engine(engine)


async def test_session_dependency_lifecycle_and_cleanup() -> None:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    fake_sessions: list[_FakeSession] = []

    def _fake_factory() -> _FakeSession:
        sess = _FakeSession()
        fake_sessions.append(sess)
        return sess

    manager = get_db_manager(app)
    manager.session_factory = _fake_factory  # type: ignore[assignment]

    test_router = APIRouter(prefix="/_test-db")

    @test_router.get("/ok")
    async def ok_route(session: AsyncSession = Depends(get_db_session)) -> dict[str, bool]:
        assert session is fake_sessions[-1]
        assert session.closed is False
        return {"ok": True}

    @test_router.get("/boom")
    async def boom_route(session: AsyncSession = Depends(get_db_session)) -> None:
        assert session is fake_sessions[-1]
        raise RuntimeError("simulated handler error")

    app.include_router(test_router)

    test_client = TestClient(app, raise_server_exceptions=False)
    ok_resp = test_client.get("/_test-db/ok")
    assert ok_resp.status_code == 200
    assert fake_sessions[0].closed is True
    assert fake_sessions[0].rolled_back is False

    err_resp = test_client.get("/_test-db/boom")
    assert err_resp.status_code == 500
    assert fake_sessions[1].rolled_back is True
    assert fake_sessions[1].closed is True


async def test_database_manager_uninitialized_session_raises() -> None:
    manager = DatabaseManager()
    with pytest.raises(DatabaseConfigurationError, match="DATABASE_URL"):
        async with manager.session():
            pass


def test_missing_and_invalid_database_url_handling_and_secret_redaction(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    for missing in (None, "", "   "):
        cfg = Settings(DATABASE_URL=missing, _env_file=None)
        with pytest.raises(DatabaseConfigurationError, match="DATABASE_URL"):
            resolve_database_url(cfg)
        with pytest.raises(DatabaseConfigurationError, match="DATABASE_URL"):
            create_db_engine(cfg)

    secret = "supersecretdbpw123"
    bad_scheme = Settings(DATABASE_URL=f"mysql://user:{secret}@localhost:3306/db", _env_file=None)
    with pytest.raises(DatabaseConfigurationError) as scheme_exc:
        create_db_engine(bad_scheme)
    assert secret not in str(scheme_exc.value)
    assert scheme_exc.value.__cause__ is None

    malformed = f"postgresql://user:{secret}@host:badport/db"
    with pytest.raises(DatabaseConfigurationError) as malformed_exc:
        normalize_asyncpg_url(malformed)
    assert secret not in str(malformed_exc.value)
    assert malformed_exc.value.__cause__ is None
    assert secret not in caplog.text


def test_missing_database_url_in_fastapi_allows_boot_and_returns_503_on_db_route() -> None:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", DATABASE_URL=None, _env_file=None)
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    probe_router = APIRouter(prefix="/_test-db-missing")

    @probe_router.get("")
    async def needs_db(_session: AsyncSession = Depends(get_db_session)) -> dict[str, bool]:
        return {"ok": True}

    app.include_router(probe_router)

    with TestClient(app) as tc:
        assert get_db_manager(app).is_initialized is False
        health = tc.get("/api/v1/health")
        assert health.status_code == 200

        db_resp = tc.get("/_test-db-missing")
        assert db_resp.status_code == 503
        body = db_resp.json()
        assert body["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "DATABASE_URL" in body["error"]["message"]


async def test_engine_disposal_via_fastapi_lifespan_and_helpers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disposed_engines: list[AsyncEngine] = []

    settings = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DATABASE_URL="postgresql://user:pw@127.0.0.1:1/relay_test",
        DB_SCHEMA="relay_sanjeet",
        _env_file=None,
    )
    app = create_app(settings=settings)
    assert get_db_manager(app).is_initialized is False

    real_dispose = conn_module.dispose_db_engine

    async def _spied_dispose(engine: AsyncEngine | None) -> None:
        if engine is not None:
            disposed_engines.append(engine)
        await real_dispose(engine)

    monkeypatch.setattr("backend.db.session.dispose_db_engine", _spied_dispose)

    with TestClient(app) as tc:
        manager = get_db_manager(app)
        assert manager.is_initialized is True
        started_engine = manager.engine
        assert started_engine is not None
        assert manager.session_factory is not None
        assert tc.get("/api/v1/health").status_code == 200

    assert disposed_engines == [started_engine]
    assert get_db_manager(app).engine is None
    assert get_db_manager(app).session_factory is None

    # Idempotent helper behavior
    await dispose_db_engine(None)
    await get_db_manager(app).dispose()
    assert len(disposed_engines) == 1


def test_no_database_connection_or_engine_created_on_module_import() -> None:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["AUTH_MODE"] = "dev"
    env["LLM_MODE"] = "fake"
    env["DATABASE_URL"] = "postgresql://user:pw@127.0.0.1:1/relay_unreachable"
    env["DB_SCHEMA"] = "relay_sanjeet"

    script = (
        "import socket, asyncpg\n"
        "def _fail(*args, **kwargs):\n"
        "    raise AssertionError('unexpected network/DB connection on import')\n"
        "socket.create_connection = _fail\n"
        "asyncpg.connect = _fail\n"
        "import backend.db\n"
        "import backend.db.connection\n"
        "import backend.db.session\n"
        "import backend.main\n"
        "mgr = backend.db.get_db_manager(backend.main.app)\n"
        "assert mgr.engine is None, 'engine should not be created during module import'\n"
        "assert mgr.session_factory is None\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"


@pytest.mark.parametrize(
    "bad_query",
    [
        "",
        "?sslmode=disable",
        "?sslmode=allow",
        "?sslmode=prefer",
        "?sslmode=invalidmode",
    ],
)
def test_remote_prod_rejects_missing_or_insecure_sslmode_without_leaking_secret(
    bad_query: str,
) -> None:
    secret_pw = "SuperSecretRemotePgPw42!"
    dsn = (
        f"postgresql://postgres:{secret_pw}@db.supabase-remote.example.com:6543/postgres{bad_query}"
    )
    cfg = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=dsn,
        _env_file=None,
    )
    issues = validate_production_database_config(cfg)
    assert len(issues) == 1
    assert "sslmode=" in issues[0]
    assert secret_pw not in issues[0]
    assert dsn not in issues[0]

    with pytest.raises(DatabaseConfigurationError) as exc_info:
        create_db_engine(cfg)
    assert secret_pw not in str(exc_info.value)
    assert "sslmode=" in str(exc_info.value)


@pytest.mark.parametrize("good_ssl", ["require", "verify-ca", "verify-full"])
async def test_remote_prod_accepts_strong_ssl_and_blocks_connect_args_downgrade(
    good_ssl: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def _spy_engine(url: Any, **kwargs: Any) -> str:
        captured["url"] = url
        captured["kwargs"] = kwargs
        return "fake-prod-engine"

    monkeypatch.setattr(conn_module, "create_async_engine", _spy_engine)

    cfg_port_6543 = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=f"postgresql://u:pw@aws-0-ap-south-1.pooler.supabase.com:6543/postgres?sslmode={good_ssl}",
        _env_file=None,
    )
    assert validate_production_database_config(cfg_port_6543) == []
    assert create_db_engine(cfg_port_6543) == "fake-prod-engine"
    assert captured["kwargs"]["connect_args"]["ssl"] == good_ssl
    assert captured["kwargs"]["connect_args"]["statement_cache_size"] == 0

    cfg_query_pgb = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=f"postgresql://u:pw@db.remote.example.com:5432/postgres?pgbouncer=true&sslmode={good_ssl}",
        _env_file=None,
    )
    assert validate_production_database_config(cfg_query_pgb) == []
    assert create_db_engine(cfg_query_pgb) == "fake-prod-engine"
    assert captured["kwargs"]["connect_args"]["ssl"] == good_ssl
    assert captured["kwargs"]["connect_args"]["statement_cache_size"] == 0

    for downgrade in (False, None, "prefer", "allow", "disable"):
        with pytest.raises(DatabaseConfigurationError):
            create_db_engine(cfg_port_6543, connect_args={"ssl": downgrade})


@pytest.mark.parametrize(
    "local_host",
    ["localhost", "127.0.0.1", "[::1]", "postgres", "db"],
)
async def test_local_hosts_remain_compatible_without_sslmode(local_host: str) -> None:
    cfg = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=f"postgresql://postgres:localpw@{local_host}:5432/postgres",
        _env_file=None,
    )
    assert validate_production_database_config(cfg) == []
    engine = create_db_engine(cfg)
    try:
        assert isinstance(engine, AsyncEngine)
    finally:
        await dispose_db_engine(engine)


async def test_custom_pool_size_and_max_overflow_configuration_and_validation() -> None:
    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:localpw@localhost:5432/postgres",
        DB_POOL_SIZE=3,
        DB_MAX_OVERFLOW=2,
        _env_file=None,
    )
    engine = create_db_engine(cfg)
    try:
        assert engine.pool.size() == 3  # type: ignore[attr-defined]
        assert engine.pool._max_overflow == 2  # type: ignore[attr-defined]
    finally:
        await dispose_db_engine(engine)

    with pytest.raises(ValidationError):
        Settings(DB_POOL_SIZE=0, _env_file=None)
    with pytest.raises(ValidationError):
        Settings(DB_POOL_SIZE=-1, _env_file=None)
    with pytest.raises(ValidationError):
        Settings(DB_MAX_OVERFLOW=-1, _env_file=None)

    bad_constructed = Settings.model_construct(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=cfg.DATABASE_URL,
        DB_POOL_SIZE=0,
        DB_MAX_OVERFLOW=-2,
    )
    issues = validate_production_database_config(bad_constructed)
    assert any("DB_POOL_SIZE" in msg for msg in issues)
    assert any("DB_MAX_OVERFLOW" in msg for msg in issues)
    with pytest.raises(DatabaseConfigurationError, match="DB_POOL_SIZE"):
        create_db_engine(bad_constructed)
