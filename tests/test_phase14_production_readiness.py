"""Phase 14 Production Readiness, Security, DB Pool, Worker Resilience & Infra Regression Suite."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.auth.dependencies import clear_jwks_cache, get_jwks_cache
from backend.core.config import Settings, get_settings
from backend.db.connection import (
    create_db_engine,
    dispose_db_engine,
    validate_production_database_config,
)
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tables import tasks_table
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import StorageConfigurationError
from backend.main import create_app, validate_api_startup_settings
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.workers import WorkerConfig, polling_worker, run_worker_loop
from backend.workers.__main__ import run_worker_process, validate_worker_startup_settings
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

REPO_ROOT = Path(__file__).resolve().parents[1]
_MIGRATION_11_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "20261203090000_sanjeet_tax_gst_compliance.sql"
)


class _OpsSqliteSession(SqliteAsyncSession):
    def _load_schema(self, *, load_phase4: bool = True, load_runtime: bool = True) -> None:
        super()._load_schema(load_phase4=load_phase4, load_runtime=load_runtime)
        self.conn.executescript(
            _convert_ddl_for_sqlite(_MIGRATION_11_PATH.read_text(encoding="utf-8"))
        )


def _make_es256_jwt(
    *,
    sub: str,
    supabase_url: str,
    kid: str = "p14-kid",
) -> tuple[str, dict[str, str]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(priv.public_key()))
    jwk["kid"] = kid
    jwk["use"] = "sig"
    jwk["alg"] = "ES256"
    now = int(datetime.now(UTC).timestamp())
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    tok = jwt.encode(
        {
            "sub": sub,
            "aud": "authenticated",
            "iss": f"{supabase_url}/auth/v1",
            "iat": now - 5,
            "exp": now + 3600,
        },
        pem,
        algorithm="ES256",
        headers={"kid": kid},
    )
    return tok, jwk


async def test_health_live_ready_ops_and_security_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _OpsSqliteSession()
    try:
        org_id = uuid4()
        cli_id = uuid4()
        rev_id = uuid4()
        now = datetime.now(UTC)
        await session.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name="Phase14 Ops Org",
                gstin=f"29AABCP1401A1Z{compute_gstin_check_digit('29AABCP1401A1Z')}",
                state_code="29",
                business_type="private_limited",
                filing_frequency="monthly",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        await session.execute(
            sa.insert(user_profiles_table).values(
                [
                    {
                        "id": cli_id,
                        "organization_id": org_id,
                        "role": "client",
                        "display_name": "P14 Client",
                        "email": "p14cli@test.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": rev_id,
                        "organization_id": None,
                        "role": "reviewer",
                        "display_name": "P14 Reviewer",
                        "email": "p14rev@test.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )
        await session.execute(
            sa.insert(tasks_table).values(
                id=uuid4(),
                organization_id=org_id,
                created_by=cli_id,
                type="monthly_close",
                status="running",
                message="Expired lease check",
                document_ids=[],
                idempotency_key=f"p14-exp-{uuid4()}",
                request_fingerprint="a" * 64,
                attempt_count=1,
                max_attempts=3,
                next_run_at=now,
                lease_expires_at=now - timedelta(minutes=5),
                created_at=now,
                updated_at=now,
            )
        )

        sb_url = "https://p14-health.supabase.co"
        tok_cli, jwk = _make_es256_jwt(sub=str(cli_id), supabase_url=sb_url, kid="p14-kid-1")
        priv_rev_tok, jwk_rev = _make_es256_jwt(
            sub=str(rev_id), supabase_url=sb_url, kid="p14-kid-2"
        )

        clear_jwks_cache()
        keys_payload = {"keys": [jwk]}
        get_jwks_cache().set_transport(
            httpx.MockTransport(
                lambda req: (
                    httpx.Response(200, json=keys_payload)
                    if req.url.path.endswith("/.well-known/jwks.json")
                    else httpx.Response(404)
                )
            )
        )

        # In real/prod config without Gemini API key, DB readiness STILL succeeds (200)
        settings = Settings(
            AUTH_MODE="prod",
            LLM_MODE="real",
            DB_SCHEMA="relay_test_integration",
            DATABASE_URL="postgresql://relay:SuperSecretPass99@db.example.com:5432/postgres?sslmode=require",
            SUPABASE_URL=sb_url,
            SUPABASE_SECRET_KEY="sb_secret_p14_ops_test_key",
            CORS_ORIGINS=["https://app.relay.example.com"],
            _env_file=None,
        )
        app = create_app(settings=settings)
        app.dependency_overrides[get_settings] = lambda: settings

        async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        app.dependency_overrides[get_db_session] = _override_db

        with TestClient(app) as client:
            r_live = client.get("/api/v1/health/live", headers={"X-Request-ID": "req-p14-1"})
            assert r_live.status_code == 200
            assert r_live.json()["status"] == "ok"
            assert r_live.headers["X-Request-ID"] == "req-p14-1"
            assert r_live.headers["X-Content-Type-Options"] == "nosniff"
            assert r_live.headers["X-Frame-Options"] == "DENY"
            assert r_live.headers["Cache-Control"] == "no-store"

            r_ready = client.get("/api/v1/health/ready")
            assert r_ready.status_code == 200, r_ready.text
            assert r_ready.json()["status"] == "ready"
            assert r_ready.json()["database"] == "ok"
            assert "SuperSecretPass99" not in r_ready.text

            # Ops endpoint enforces strict auth/RBAC
            assert client.get("/api/v1/health/ops").status_code == 401
            assert (
                client.get(
                    "/api/v1/health/ops", headers={"Authorization": f"Bearer {tok_cli}"}
                ).status_code
                == 403
            )

            keys_payload["keys"] = [jwk, jwk_rev]
            clear_jwks_cache()
            monkeypatch.setenv("RELAY_OPS_OPERATOR_USER_IDS", str(rev_id))
            r_ops = client.get(
                "/api/v1/health/ops", headers={"Authorization": f"Bearer {priv_rev_tok}"}
            )
            assert r_ops.status_code == 200, r_ops.text
            ops_body = r_ops.json()
            assert ops_body["status"] == "degraded"  # expired_lease_tasks == 1
            assert ops_body["expired_lease_tasks"] == 1
            gemini_dep = next(d for d in ops_body["dependencies"] if d["name"] == "gemini")
            assert gemini_dep["non_blocking"] is True
            assert gemini_dep["status"] == "unconfigured"
            storage_dep = next(
                d for d in ops_body["dependencies"] if d["name"] == "supabase_storage"
            )
            assert storage_dep["status"] == "configured"

            # Payload size ceiling guard rejects > 12 MiB cleanly (413)
            r_big = client.post(
                "/api/v1/documents",
                headers={"Content-Length": str(13 * 1024 * 1024)},
            )
            assert r_big.status_code == 413

        # Unconfigured DB + wildcard CORS fails closed (503) on /health/ready
        bad_settings = Settings(
            AUTH_MODE="prod",
            LLM_MODE="fake",
            DB_SCHEMA="relay_sanjeet",
            DATABASE_URL=None,
            SUPABASE_URL="https://p14-health.supabase.co",
            SUPABASE_SECRET_KEY="sb_secret_p14_ops_test_key",
            CORS_ORIGINS=["*"],
            _env_file=None,
        )
        bad_app = create_app(settings=bad_settings)
        bad_app.dependency_overrides[get_settings] = lambda: bad_settings
        with TestClient(bad_app) as bad_client:
            assert bad_client.get("/api/v1/health/live").status_code == 200
            r_bad_ready = bad_client.get("/api/v1/health/ready")
            assert r_bad_ready.status_code == 503
            assert r_bad_ready.json()["status"] == "unready"
            assert any("Wildcard CORS" in i for i in r_bad_ready.json()["blocking_issues"])
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        await session.close()


async def test_db_pool_pgbouncer_defaults_and_ssl_validation() -> None:
    pooler_settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test_integration",
        DATABASE_URL="postgresql://user:SecretPoolPass@aws-0-ap-south-1.pooler.supabase.com:6543/postgres?sslmode=require",
        SUPABASE_URL="https://proj.supabase.co",
        _env_file=None,
    )
    assert validate_production_database_config(pooler_settings) == []

    engine = create_db_engine(pooler_settings)
    try:
        assert engine.pool.size() == 5  # type: ignore[attr-defined]
    finally:
        await dispose_db_engine(engine)

    insecure_remote = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test_integration",
        DATABASE_URL="postgresql://user:SecretPoolPass@db.remote.example.com:5432/postgres?sslmode=disable",
        SUPABASE_URL="https://proj.supabase.co",
        _env_file=None,
    )
    issues = validate_production_database_config(insecure_remote)
    assert any("sslmode=disable" in i for i in issues)

    prefer_remote = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test_integration",
        DATABASE_URL="postgresql://user:SecretPoolPass@db.remote.example.com:5432/postgres?sslmode=prefer",
        SUPABASE_URL="https://proj.supabase.co",
        _env_file=None,
    )
    prefer_issues = validate_production_database_config(prefer_remote)
    assert any("sslmode=prefer" in i for i in prefer_issues)

    missing_ssl_remote = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test_integration",
        DATABASE_URL="postgresql://user:SecretPoolPass@db.remote.example.com:5432/postgres",
        SUPABASE_URL="https://proj.supabase.co",
        _env_file=None,
    )
    missing_issues = validate_production_database_config(missing_ssl_remote)
    assert any("sslmode=require" in i for i in missing_issues)

    worker_issues = validate_worker_startup_settings(
        Settings(
            AUTH_MODE="prod", LLM_MODE="real", DATABASE_URL=None, SUPABASE_URL="", _env_file=None
        )
    )
    assert any("DATABASE_URL" in i for i in worker_issues)
    assert any("OPENAI_API_KEY" in i for i in worker_issues)

    gemini_worker_issues = validate_worker_startup_settings(
        Settings(
            AUTH_MODE="prod",
            LLM_MODE="gemini",
            DATABASE_URL=None,
            SUPABASE_URL="",
            _env_file=None,
        )
    )
    assert any("GEMINI_API_KEY" in i for i in gemini_worker_issues)


async def test_worker_loop_survives_transient_db_errors_and_redacts_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0
    stop_event = asyncio.Event()
    secret_pw = "UltraSecretPgPass987!"
    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test_integration",
        DATABASE_URL=f"postgresql://postgres:{secret_pw}@localhost:5432/postgres",
        _env_file=None,
    )

    @asynccontextmanager
    async def _flaky_factory() -> AsyncIterator[SqliteAsyncSession]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError(
                "SELECT 1",
                {},
                Exception(f"connection failed to postgresql://postgres:{secret_pw}@localhost:5432"),
            )
        sess = SqliteAsyncSession(load_phase4=True, load_runtime=True)
        stop_event.set()
        try:
            yield sess
        finally:
            await sess.close()

    with caplog.at_level(logging.WARNING):
        await run_worker_loop(
            _flaky_factory,
            stop_event=stop_event,
            config=WorkerConfig(
                worker_id="p14-resilient-worker",
                poll_interval_seconds=0.01,
                retry_base_seconds=0.01,
                retry_max_seconds=0.02,
            ),
            settings=cfg,
        )

    assert calls >= 2
    assert secret_pw not in caplog.text
    assert any("transient DB/IO failure" in rec.message for rec in caplog.records)


def test_deployment_and_backup_artifacts_present_and_hardened() -> None:
    backend_df = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    frontend_df = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    nginx_conf = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    backup_doc = (REPO_ROOT / "docs" / "OPERATIONS_BACKUP_AND_RECOVERY.md").read_text(
        encoding="utf-8"
    )
    topo_doc = (REPO_ROOT / "docs" / "DEPLOYMENT_TOPOLOGY.md").read_text(encoding="utf-8")

    assert "USER relay" in backend_df
    assert "/api/v1/health/live" in backend_df
    assert "exec uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}" in backend_df
    assert "os.environ.get('PORT') or '8000'" in backend_df
    assert "nginx-unprivileged" in frontend_df
    assert "proxy_buffering off;" in nginx_conf
    assert "client_max_body_size 12m;" in nginx_conf
    assert '"backend.workers"' in compose
    assert "no-new-privileges:true" in compose
    assert ".env" in dockerignore
    assert "RPO" in backup_doc and "RTO" in backup_doc and "pg_restore" in backup_doc
    assert "Manual Browser Acceptance Checklist" in topo_doc
    assert "Vectors Pvt Ltd" in topo_doc


async def test_prod_storage_api_worker_startup_and_readiness_rejection(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_key = "sb_secret_live_super_secret_token_xyz"
    db_secret = "DbSuperSecret99!"
    valid_db = (
        f"postgresql://relay:{db_secret}@aws-0-ap-south-1.pooler.supabase.com:6543"
        "/postgres?sslmode=require"
    )

    # 1. Dev mode compatibility: missing Storage credentials still start cleanly
    dev_cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test_integration",
        DATABASE_URL=None,
        SUPABASE_URL="",
        SUPABASE_SECRET_KEY=None,
        _env_file=None,
    )
    assert validate_api_startup_settings(dev_cfg) == []
    dev_app = create_app(settings=dev_cfg)
    dev_app.dependency_overrides[get_settings] = lambda: dev_cfg
    with TestClient(dev_app) as dev_client:
        assert dev_client.get("/api/v1/health/live").status_code == 200

    # 2. Prod API startup rejection across invalid Storage configs without touching network/DB
    invalid_prod_cases = [
        ("missing URL", "", secret_key, "documents", "https:// URL"),
        ("non-HTTPS URL", "http://proj.supabase.co", secret_key, "documents", "must use https://"),
        (
            "embedded URL creds",
            "https://user:UrlCredSecret77@proj.supabase.co",
            secret_key,
            "documents",
            "credentials",
        ),
        ("missing secret", "https://proj.supabase.co", None, "documents", "SUPABASE_SECRET_KEY"),
        (
            "whitespace secret",
            "https://proj.supabase.co",
            "   ",
            "documents",
            "SUPABASE_SECRET_KEY",
        ),
        ("invalid bucket", "https://proj.supabase.co", secret_key, "../bad", "STORAGE_BUCKET"),
    ]
    for _label, url, key, bucket, expected_msg in invalid_prod_cases:
        bad_cfg = Settings(
            AUTH_MODE="prod",
            LLM_MODE="fake",
            DB_SCHEMA="relay_test_integration",
            DATABASE_URL=valid_db,
            SUPABASE_URL=url,
            SUPABASE_SECRET_KEY=key,
            STORAGE_BUCKET=bucket,
            CORS_ORIGINS=["https://app.relay.example.com"],
            _env_file=None,
        )
        assert any(expected_msg in issue for issue in validate_api_startup_settings(bad_cfg))
        bad_app = create_app(settings=bad_cfg)
        with pytest.raises(StorageConfigurationError) as startup_exc, TestClient(bad_app):
            pass
        exc_text = str(startup_exc.value)
        assert expected_msg in exc_text
        assert secret_key not in exc_text
        assert db_secret not in exc_text
        assert "UrlCredSecret77" not in exc_text

        # Readiness endpoint also fails closed with 503 and redacts all secrets
        readiness_app = create_app(settings=bad_cfg)
        readiness_app.dependency_overrides[get_settings] = lambda cfg=bad_cfg: cfg
        readiness_client = TestClient(readiness_app)
        ready_resp = readiness_client.get("/api/v1/health/ready")
        assert ready_resp.status_code == 503
        ready_json = ready_resp.json()
        assert ready_json["status"] == "unready"
        assert any(expected_msg in issue for issue in ready_json["blocking_issues"])
        assert secret_key not in ready_resp.text
        assert db_secret not in ready_resp.text
        assert "UrlCredSecret77" not in ready_resp.text

    # 3. Worker startup rejects bad prod Storage config before opening DB/Storage clients
    monkeypatch.setattr(
        "backend.workers.__main__.create_db_engine",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            AssertionError("DB engine must not open on invalid startup")
        ),
    )
    bad_worker_cfg = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test_integration",
        DATABASE_URL=valid_db,
        SUPABASE_URL="http://insecure.supabase.co",
        SUPABASE_SECRET_KEY=secret_key,
        STORAGE_BUCKET="../bad",
        _env_file=None,
    )
    worker_issues = validate_worker_startup_settings(bad_worker_cfg)
    assert any("must use https://" in i for i in worker_issues)
    assert any("STORAGE_BUCKET" in i for i in worker_issues)

    capsys.readouterr()
    exit_code = await run_worker_process(settings=bad_worker_cfg)
    worker_stderr = capsys.readouterr().err
    assert exit_code == 1
    assert db_secret not in worker_stderr
    assert secret_key not in worker_stderr
    assert "Worker startup config error:" in worker_stderr
    assert "must use https://" in worker_stderr
    assert "STORAGE_BUCKET" in worker_stderr

    # 4. /health/ops must mark non-HTTPS prod SUPABASE_URL as unconfigured
    session = _OpsSqliteSession()
    try:
        org_id = uuid4()
        rev_id = uuid4()
        now = datetime.now(UTC)
        await session.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name="Ops Storage Check Org",
                gstin=f"29AABCP1409A1Z{compute_gstin_check_digit('29AABCP1409A1Z')}",
                state_code="29",
                business_type="private_limited",
                filing_frequency="monthly",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        await session.execute(
            sa.insert(user_profiles_table).values(
                id=rev_id,
                organization_id=None,
                role="reviewer",
                display_name="Ops Reviewer",
                email="opsrev@test.local",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        bad_ops_url = "http://proj-ops.supabase.co"
        tok_rev, jwk_rev = _make_es256_jwt(sub=str(rev_id), supabase_url=bad_ops_url, kid="ops-k1")
        clear_jwks_cache()
        get_jwks_cache().set_transport(
            httpx.MockTransport(
                lambda req: (
                    httpx.Response(200, json={"keys": [jwk_rev]})
                    if req.url.path.endswith("/.well-known/jwks.json")
                    else httpx.Response(404)
                )
            )
        )
        ops_cfg = Settings(
            AUTH_MODE="prod",
            LLM_MODE="fake",
            DB_SCHEMA="relay_test_integration",
            DATABASE_URL=valid_db,
            SUPABASE_URL=bad_ops_url,
            SUPABASE_SECRET_KEY=secret_key,
            STORAGE_BUCKET="documents",
            _env_file=None,
        )
        ops_app = create_app(settings=ops_cfg)
        ops_app.dependency_overrides[get_settings] = lambda: ops_cfg

        async def _override_ops_db() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        ops_app.dependency_overrides[get_db_session] = _override_ops_db
        ops_client = TestClient(ops_app)
        monkeypatch.setenv("RELAY_OPS_OPERATOR_USER_IDS", str(rev_id))
        r_ops = ops_client.get("/api/v1/health/ops", headers={"Authorization": f"Bearer {tok_rev}"})
        assert r_ops.status_code == 200, r_ops.text
        storage_dep = next(
            d for d in r_ops.json()["dependencies"] if d["name"] == "supabase_storage"
        )
        assert storage_dep["status"] == "unconfigured"
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        await session.close()


def test_worker_config_defaults_and_validation() -> None:
    default_cfg = WorkerConfig()
    assert default_cfg.poll_interval_seconds == 3.0
    assert default_cfg.maintenance_interval_seconds == 30.0

    custom_cfg = WorkerConfig(poll_interval_seconds=5.0, maintenance_interval_seconds=45.0)
    assert custom_cfg.poll_interval_seconds == 5.0
    assert custom_cfg.maintenance_interval_seconds == 45.0

    for bad_kwargs in (
        {"poll_interval_seconds": 0.0},
        {"poll_interval_seconds": -1.0},
        {"poll_interval_seconds": float("nan")},
        {"poll_interval_seconds": float("inf")},
        {"poll_interval_seconds": 3601.0},
        {"poll_interval_seconds": True},
        {"maintenance_interval_seconds": 0.0},
        {"maintenance_interval_seconds": -5.0},
        {"maintenance_interval_seconds": float("inf")},
        {"maintenance_interval_seconds": 86401.0},
        {"retry_base_seconds": 10.0, "retry_max_seconds": 5.0},
    ):
        with pytest.raises(ValueError):
            WorkerConfig(**bad_kwargs)


async def test_worker_polling_schedule_and_independent_lease_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        org_id = uuid4()
        cli_id = uuid4()
        expired_task_id = uuid4()
        now = datetime.now(UTC)
        await session.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name="Batch3 Schedule Org",
                gstin=f"29AABCP1430A1Z{compute_gstin_check_digit('29AABCP1430A1Z')}",
                state_code="29",
                business_type="private_limited",
                filing_frequency="monthly",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        await session.execute(
            sa.insert(user_profiles_table).values(
                id=cli_id,
                organization_id=org_id,
                role="client",
                display_name="Batch3 Client",
                email="batch3@test.local",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )

        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        fake_now = [1000.0]
        poll_calls: list[dict[str, object]] = []
        expire_calls: list[float] = []
        reconcile_calls: list[float] = []
        claim_calls: list[float] = []
        executed_tasks: list[str] = []
        waited_timeouts: list[float] = []

        orig_expire = polling_worker.expire_overdue_reviews
        orig_reconcile = polling_worker.reconcile_expired_task_leases
        orig_claim = polling_worker.claim_next_task

        async def _spy_expire(sess: object) -> dict[str, int]:
            expire_calls.append(fake_now[0])
            return await orig_expire(sess)  # type: ignore[arg-type]

        async def _spy_reconcile(sess: object) -> int:
            reconcile_calls.append(fake_now[0])
            return await orig_reconcile(sess)  # type: ignore[arg-type]

        async def _spy_claim(sess: object, **kwargs: object) -> object:
            claim_calls.append(fake_now[0])
            return await orig_claim(sess, **kwargs)  # type: ignore[arg-type]

        async def _fake_execute_task(**kwargs: object) -> None:
            executed_tasks.append(str(kwargs["task_id"]))

        stop_event = asyncio.Event()

        async def _fake_wait_for_stop(ev: asyncio.Event, timeout: float) -> None:
            waited_timeouts.append(timeout)
            fake_now[0] += timeout
            # Insert an expired active-lease task right after Poll 1's wait so Poll 2
            # (non-maintenance poll at t=1003.0) proves claim_next_task recovers it independently.
            if len(waited_timeouts) == 1:
                await session.execute(
                    sa.insert(tasks_table).values(
                        id=expired_task_id,
                        organization_id=org_id,
                        created_by=cli_id,
                        type="monthly_close",
                        status="running",
                        message="Recover expired lease without sweep",
                        document_ids=[],
                        idempotency_key=f"b3-exp-{uuid4()}",
                        request_fingerprint="b" * 64,
                        attempt_count=1,
                        max_attempts=3,
                        next_run_at=now,
                        locked_by="crashed-worker",
                        lease_expires_at=now - timedelta(minutes=2),
                        lease_fencing_token=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
            elif len(waited_timeouts) >= 11:
                # Stop after Poll 11 (at t=1030.0) completes its 30s maintenance sweep.
                ev.set()

        orig_run_worker_once = polling_worker.run_worker_once

        async def _spy_run_worker_once(factory: object, **kwargs: object) -> bool:
            did_work = await orig_run_worker_once(factory, **kwargs)  # type: ignore[arg-type]
            poll_calls.append(
                {
                    "t": fake_now[0],
                    "run_maintenance": kwargs.get("run_maintenance"),
                    "did_work": did_work,
                }
            )
            if fake_now[0] >= 1030.0 and did_work is False:
                stop_event.set()
            return did_work

        monkeypatch.setattr(polling_worker, "expire_overdue_reviews", _spy_expire)
        monkeypatch.setattr(polling_worker, "reconcile_expired_task_leases", _spy_reconcile)
        monkeypatch.setattr(polling_worker, "claim_next_task", _spy_claim)
        monkeypatch.setattr(polling_worker, "execute_task", _fake_execute_task)
        monkeypatch.setattr(polling_worker, "_wait_for_stop", _fake_wait_for_stop)
        monkeypatch.setattr(polling_worker, "run_worker_once", _spy_run_worker_once)

        cfg = Settings(
            AUTH_MODE="dev", LLM_MODE="fake", DB_SCHEMA="relay_test_integration", _env_file=None
        )
        worker_cfg = WorkerConfig(worker_id="batch3-worker", heartbeat_interval_seconds=120.0)

        await run_worker_loop(
            _factory,
            stop_event=stop_event,
            config=worker_cfg,
            settings=cfg,
            clock=lambda: fake_now[0],
        )

        # Maintenance sweeps occur ONLY on Poll 1 (t=1000.0) and Poll 12 (t=1030.0), not every poll.
        assert expire_calls == [1000.0, 1030.0]
        assert reconcile_calls == [1000.0, 1030.0]
        # Claiming runs on EVERY poll iteration regardless of maintenance schedule.
        assert len(claim_calls) == len(poll_calls) == 12
        # Poll 2 (t=1003.0, run_maintenance=False) recovered and executed the expired-lease task.
        assert poll_calls[0]["run_maintenance"] is True
        assert poll_calls[1]["run_maintenance"] is False
        assert poll_calls[1]["did_work"] is True
        assert executed_tasks == [str(expired_task_id)]
        assert poll_calls[-1]["t"] == 1030.0
        assert poll_calls[-1]["run_maintenance"] is True
        # Idle polls slept using the 3.0s default interval.
        assert waited_timeouts and all(t == 3.0 for t in waited_timeouts)
    finally:
        await session.close()


async def test_worker_loop_prompt_shutdown_interrupts_poll_wait() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        entered_wait = asyncio.Event()
        stop_event = asyncio.Event()
        poll_count = 0

        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            nonlocal poll_count
            poll_count += 1
            entered_wait.set()
            yield session

        cfg = Settings(
            AUTH_MODE="dev", LLM_MODE="fake", DB_SCHEMA="relay_test_integration", _env_file=None
        )
        worker_cfg = WorkerConfig(worker_id="batch3-shutdown-worker")
        assert worker_cfg.poll_interval_seconds == 3.0

        loop_task = asyncio.create_task(
            run_worker_loop(
                _factory,
                stop_event=stop_event,
                config=worker_cfg,
                settings=cfg,
            )
        )
        await asyncio.wait_for(entered_wait.wait(), timeout=2.0)
        # Allow run_worker_once() to finish Poll 1 and enter the 3.0s stop_event.wait().
        await asyncio.sleep(0.05)

        started = time.monotonic()
        stop_event.set()
        await asyncio.wait_for(loop_task, timeout=1.0)
        elapsed = time.monotonic() - started

        assert poll_count >= 2  # sweep + claim on poll 1
        assert elapsed < 0.5  # must wake promptly, not block for the 3.0s poll interval
    finally:
        await session.close()


def test_production_dependencies_separated_and_pinned() -> None:
    import re
    import tomllib

    pyproject_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime_deps = pyproject_data["project"]["dependencies"]
    dev_deps = pyproject_data["project"]["optional-dependencies"]["dev"]

    def _pkg_name(spec: str) -> str:
        base = re.split(r"[<>=\[!~; ]", spec.strip(), maxsplit=1)[0]
        return re.sub(r"[-_.]+", "-", base).lower()

    runtime_names = {_pkg_name(d) for d in runtime_deps}
    dev_names = {_pkg_name(d) for d in dev_deps}
    forbidden_prod = {"pytest", "pytest-asyncio", "ruff", "pluggy", "iniconfig"}
    assert runtime_names.isdisjoint(forbidden_prod)
    assert {"pytest", "pytest-asyncio", "ruff"}.issubset(dev_names)

    req_lines = [
        line.strip()
        for line in (REPO_ROOT / "requirements-prod.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert req_lines
    pinned_versions: dict[str, str] = {}
    for line in req_lines:
        assert "==" in line and not line.startswith("-e"), f"Unpinned production dep: {line}"
        name, version = line.split("==", 1)
        pinned_versions[_pkg_name(name)] = version

    assert set(pinned_versions).isdisjoint(forbidden_prod)
    for dep_name in runtime_names:
        assert dep_name in pinned_versions, f"Missing {dep_name} in requirements-prod.txt"

    backend_df = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "requirements-prod.txt" in backend_df
    assert "--only-binary :all:" in backend_df
    assert "--no-deps ." in backend_df
    assert "USER relay" in backend_df

    ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert 'pip install -c requirements-prod.txt -e ".[dev]"' in ci_yml
    assert "pip check" in ci_yml

    # Guard against FastAPI / opentelemetry-api 1.46+ get_logger() signature mismatch
    otel_specs = [d for d in runtime_deps if _pkg_name(d) == "opentelemetry-api"]
    assert otel_specs and "<1.46.0" in otel_specs[0]
    otel_ver = tuple(int(p) for p in pinned_versions["opentelemetry-api"].split(".")[:3])
    assert (1, 44, 0) <= otel_ver < (1, 46, 0)

    import inspect

    import opentelemetry._logs as otel_logs

    sig = inspect.signature(otel_logs.get_logger)
    pos_params = [
        p
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    assert len(pos_params) >= 3
    assert "schema_url" in sig.parameters


def test_caddy_compose_and_cloudflare_pages_ingress_hardened() -> None:
    import yaml

    compose_data = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose_data["services"]
    assert {"caddy", "api", "worker"}.issubset(services)

    # API must never publish a host port directly; only Caddy exposes 80 and 443.
    assert "ports" not in services["api"]
    assert "ports" not in services["worker"]
    assert services["caddy"]["ports"] == ["80:80", "443:443"]
    assert "/api/v1/health/live" in " ".join(services["api"]["healthcheck"]["test"])
    assert services["worker"]["healthcheck"] == {"disable": True}
    assert "caddy_data" in compose_data["volumes"]
    assert "caddy_config" in compose_data["volumes"]
    assert compose_data["networks"]["relay_internal"]["internal"] is True
    assert "relay_internal" in services["caddy"]["networks"]
    assert "relay_internal" in services["api"]["networks"]

    caddyfile = (REPO_ROOT / "Caddyfile").read_text(encoding="utf-8")
    assert "api.example.invalid" in caddyfile
    assert "max_size 12MiB" in caddyfile
    assert "flush_interval -1" in caddyfile
    assert "Strict-Transport-Security" in caddyfile
    assert "reverse_proxy api:8000" in caddyfile

    redirects = (REPO_ROOT / "frontend" / "public" / "_redirects").read_text(encoding="utf-8")
    assert redirects.strip() == "/* /index.html 200"


def test_backup_db_script_security_verification_and_retention(tmp_path: Path) -> None:
    import subprocess

    from scripts.backup_db import (
        DAILY_RETENTION_COUNT,
        WEEKLY_RETENTION_COUNT,
        BackupConfigurationError,
        BackupExecutionError,
        decrypt_db_backup_file,
        resolve_pg_dump_env,
        run_db_backup,
    )

    session_dsn = (
        "postgresql://postgres.projref:DbPassSecret_123@"
        "aws-0-ap-south-1.pooler.supabase.com:5432/postgres?sslmode=require"
    )
    enc_key = "BackupEncKey_VerySecret_123456"
    sample_archive = b"PGDMP-custom-archive-bytes-" + (b"\x01\x02\x03\x04" * 64)

    # Reject PgBouncer transaction pooler and missing remote TLS
    with pytest.raises(BackupConfigurationError, match="Session Pooler"):
        resolve_pg_dump_env(
            "postgresql://u:p@aws-0-ap-south-1.pooler.supabase.com:6543/postgres?sslmode=require"
        )
    with pytest.raises(BackupConfigurationError, match="Session Pooler"):
        resolve_pg_dump_env(
            "postgresql://u:p@db.remote.example.com:5432/postgres?pgbouncer=true&sslmode=require"
        )
    with pytest.raises(BackupConfigurationError, match="sslmode=require"):
        resolve_pg_dump_env("postgresql://u:p@db.remote.example.com:5432/postgres")

    dry = run_db_backup(
        output_dir=tmp_path,
        cadence="daily",
        schema="relay_prod",
        database_url=session_dsn,
        encryption_key=enc_key,
        dry_run=True,
    )
    assert dry.dry_run is True
    assert dry.target_port == 5432

    seen_cmds: list[list[str]] = []
    seen_envs: list[dict[str, str]] = []

    def _mock_runner(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(cmd)
        seen_envs.append(env)
        if cmd[0] == "pg_dump":
            dump_path = Path(cmd[cmd.index("--file") + 1])
            dump_path.write_bytes(sample_archive)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[0] == "pg_restore":
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="; TOC\n123; 0 0 TABLE DATA relay_prod ledger_entries\n",
                stderr="",
            )
        raise AssertionError(f"Unexpected command: {cmd}")

    res = run_db_backup(
        output_dir=tmp_path,
        cadence="daily",
        schema="relay_prod",
        database_url=session_dsn,
        encryption_key=enc_key,
        runner=_mock_runner,
    )
    assert res.encrypted_file is not None and res.encrypted_file.exists()
    assert res.meta_file is not None and res.meta_file.exists()
    assert res.transport_sha256 is not None
    assert res.toc_entries_count == 1
    assert not list((tmp_path / "daily").glob("*.tmp"))

    # Decrypting authenticates header metadata and recovers exact plaintext archive bytes
    restored_dump = tmp_path / "restored.dump"
    header = decrypt_db_backup_file(res.encrypted_file, restored_dump, passphrase=enc_key)
    assert restored_dump.read_bytes() == sample_archive
    assert header["alg"] == "AES-256-GCM-CHUNKED"
    assert header["schema"] == "relay_prod"

    meta_json = json.loads(res.meta_file.read_text(encoding="utf-8"))
    assert "transport_sha256_non_auth" in meta_json
    assert "does NOT provide cryptographic authenticity" in meta_json["checksum_notice"]
    assert "DbPassSecret_123" not in res.meta_file.read_text(encoding="utf-8")
    assert enc_key not in res.meta_file.read_text(encoding="utf-8")

    # Secrets must NEVER appear in CLI args, and DB child processes must not receive encryption key
    for cmd, env in zip(seen_cmds, seen_envs, strict=True):
        joined = " ".join(cmd)
        assert "DbPassSecret_123" not in joined
        assert enc_key not in joined
        assert env["PGPASSWORD"] == "DbPassSecret_123"
        assert "BACKUP_ENCRYPTION_KEY" not in env

    # Retention keeps 7 daily and 4 weekly schema dumps without touching unrelated files
    daily_dir = tmp_path / "daily"
    unrelated_keep = daily_dir / "other_schema_keep.dump.enc"
    unrelated_keep.write_bytes(b"unrelated")
    parent_keep = tmp_path / "relay_relay_prod_20250101T000000Z.dump.enc"
    parent_keep.write_bytes(b"parent")
    for i in range(9):
        stem = f"relay_relay_prod_2026010{i}T000000Z"
        (daily_dir / f"{stem}.dump.enc").write_bytes(b"enc")
        (daily_dir / f"{stem}.dump.enc.meta.json").write_text("{}\n", encoding="utf-8")
    run_db_backup(
        output_dir=tmp_path,
        cadence="daily",
        schema="relay_prod",
        database_url=session_dsn,
        encryption_key=enc_key,
        runner=_mock_runner,
    )
    daily_schema_dumps = [p for p in daily_dir.glob("relay_relay_prod_*.dump.enc") if p.is_file()]
    assert len(daily_schema_dumps) == DAILY_RETENTION_COUNT
    assert unrelated_keep.exists()
    assert parent_keep.exists()

    weekly_dir = tmp_path / "weekly"
    weekly_dir.mkdir(parents=True, exist_ok=True)
    for i in range(6):
        stem = f"relay_relay_prod_2026020{i}T000000Z"
        (weekly_dir / f"{stem}.dump.enc").write_bytes(b"enc")
    run_db_backup(
        output_dir=tmp_path,
        cadence="weekly",
        schema="relay_prod",
        database_url=session_dsn,
        encryption_key=enc_key,
        runner=_mock_runner,
    )
    assert len(list(weekly_dir.glob("relay_relay_prod_*.dump.enc"))) == WEEKLY_RETENTION_COUNT

    # Errors must redact secrets
    def _failing_runner(cmd: list[str], _env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr=f"fatal connecting {session_dsn} key={enc_key}"
        )

    with pytest.raises(BackupExecutionError) as err_exc:
        run_db_backup(
            output_dir=tmp_path,
            cadence="daily",
            schema="relay_prod",
            database_url=session_dsn,
            encryption_key=enc_key,
            runner=_failing_runner,
        )
    assert "DbPassSecret_123" not in str(err_exc.value)
    assert enc_key not in str(err_exc.value)
    assert not list(daily_dir.glob("*.dump.tmp"))


def test_backup_db_aead_tamper_truncation_header_and_temp_hardening(tmp_path: Path) -> None:
    import struct
    import subprocess

    from scripts.backup_db import (
        BackupAuthenticationError,
        cleanup_stale_temp_dumps,
        decrypt_db_backup_file,
        encrypt_db_dump_file,
        run_db_backup,
    )

    enc_key = "BackupEncKey_AEAD_Secret_987654"
    wrong_key = "WrongEncKey_AEAD_Secret_000000"
    plain_src = tmp_path / "source.dump"
    payload = b"RELAY_CHUNK_" * 20  # 240 bytes -> 4 chunks at chunk_size=64
    plain_src.write_bytes(payload)

    enc_a = tmp_path / "a.dump.enc"
    enc_b = tmp_path / "b.dump.enc"
    encrypt_db_dump_file(
        plain_src,
        enc_a,
        passphrase=enc_key,
        schema="relay_prod",
        cadence="daily",
        timestamp_utc="20261204T230000Z",
        toc_entries_count=4,
        chunk_size=64,
    )
    encrypt_db_dump_file(
        plain_src,
        enc_b,
        passphrase=enc_key,
        schema="relay_prod",
        cadence="daily",
        timestamp_utc="20261204T230000Z",
        toc_entries_count=4,
        chunk_size=64,
    )

    raw_a = enc_a.read_bytes()
    raw_b = enc_b.read_bytes()
    # Unique random salt (16B) and nonce prefix (8B) per encryption
    assert raw_a[8:24] != raw_b[8:24]
    assert raw_a[24:32] != raw_b[24:32]

    # 1. Wrong key rejected without creating plaintext output
    wrong_out = tmp_path / "wrong.dump"
    with pytest.raises(BackupAuthenticationError):
        decrypt_db_backup_file(enc_a, wrong_out, passphrase=wrong_key)
    assert not wrong_out.exists()

    # 2. Ciphertext tampering rejected
    tampered_ct = bytearray(raw_a)
    tampered_ct[-5] ^= 0xFF
    tampered_ct_path = tmp_path / "tampered_ct.dump.enc"
    tampered_ct_path.write_bytes(bytes(tampered_ct))
    with pytest.raises(BackupAuthenticationError):
        decrypt_db_backup_file(tampered_ct_path, tmp_path / "out_ct.dump", passphrase=enc_key)

    # 3. Tampered authenticated header metadata rejected (even with valid JSON syntax)
    (hlen,) = struct.unpack(">I", raw_a[32:36])
    hdr_end = 36 + hlen
    orig_hdr = json.loads(raw_a[36:hdr_end].decode("utf-8"))
    orig_hdr["toc_entries_count"] = 999
    fake_hdr_bytes = json.dumps(orig_hdr, sort_keys=True, separators=(",", ":")).encode("utf-8")
    tampered_hdr_path = tmp_path / "tampered_hdr.dump.enc"
    tampered_hdr_path.write_bytes(
        raw_a[:32] + struct.pack(">I", len(fake_hdr_bytes)) + fake_hdr_bytes + raw_a[hdr_end:]
    )
    with pytest.raises(BackupAuthenticationError):
        decrypt_db_backup_file(tampered_hdr_path, tmp_path / "out_hdr.dump", passphrase=enc_key)

    # 4. Mid-stream and chunk-boundary truncation rejected
    trunc_path = tmp_path / "truncated.dump.enc"
    trunc_path.write_bytes(raw_a[: len(raw_a) - 30])
    with pytest.raises(BackupAuthenticationError):
        decrypt_db_backup_file(trunc_path, tmp_path / "out_trunc.dump", passphrase=enc_key)

    # Chopping off the entire last chunk (is_final=1 frame) also rejected
    first_frame_is_final_pos = hdr_end
    (_, first_ct_len) = struct.unpack(
        ">BI", raw_a[first_frame_is_final_pos : first_frame_is_final_pos + 5]
    )
    chopped_path = tmp_path / "chopped.dump.enc"
    chopped_path.write_bytes(raw_a[: first_frame_is_final_pos + 5 + first_ct_len])
    with pytest.raises(BackupAuthenticationError, match="missing final chunk marker"):
        decrypt_db_backup_file(chopped_path, tmp_path / "out_chop.dump", passphrase=enc_key)

    # 5. Stale plaintext temp dump cleanup removes only crashed relay_<schema>*.dump.tmp files
    daily_dir = tmp_path / "backup_root" / "daily"
    daily_dir.mkdir(parents=True)
    stale_tmp = daily_dir / ".relay_relay_prod_20260101T000000Z.99999.dump.tmp"
    stale_tmp.write_bytes(b"stale-plaintext-secret")
    unrelated_tmp = daily_dir / "operator_notes.dump.tmp"
    unrelated_tmp.write_bytes(b"keep-me")
    cleaned = cleanup_stale_temp_dumps(daily_dir, schema="relay_prod")
    assert cleaned == [stale_tmp]
    assert not stale_tmp.exists()
    assert unrelated_tmp.exists()

    # Normal run succeeds cleanly and removes temp dumps before completion
    def _runner(cmd: list[str], _env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "pg_dump":
            Path(cmd[cmd.index("--file") + 1]).write_bytes(payload)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="; TOC\n1; 0 0 TABLE DATA t\n", stderr="")

    res = run_db_backup(
        output_dir=tmp_path / "backup_root",
        cadence="daily",
        schema="relay_prod",
        database_url="postgresql://user:pw@localhost:5432/postgres",
        encryption_key=enc_key,
        runner=_runner,
    )
    assert res.encrypted_file is not None
    out_plain = tmp_path / "roundtrip.dump"
    decrypt_db_backup_file(res.encrypted_file, out_plain, passphrase=enc_key)
    assert out_plain.read_bytes() == payload


async def test_backup_storage_incremental_encryption_and_integrity(tmp_path: Path) -> None:
    from backend.integrations.supabase_storage import SupabaseStorageClient
    from scripts.backup_storage import StorageInventoryItem, decrypt_bytes, run_storage_backup

    org_a = uuid4()
    org_b = uuid4()
    doc_a = uuid4()
    doc_missing = uuid4()
    user_onboard = uuid4()
    logo_id = uuid4()

    valid_doc_path = f"relay_sanjeet/{org_a}/{doc_a}/invoice.pdf"
    logo_path = f"relay_sanjeet/onboarding/{user_onboard}/{logo_id}/logo.png"
    missing_path = f"relay_sanjeet/{org_a}/{doc_missing}/missing.pdf"
    cross_tenant_path = f"relay_sanjeet/{org_b}/{doc_a}/spoof.pdf"

    pdf_bytes = b"%PDF-1.4\ninvoice-data"
    logo_bytes = b"\x89PNG\r\n\x1a\nlogo"
    enc_key = "StorageBackupKey_Secret_987654"
    downloads = 0

    def _handler(req: httpx.Request) -> httpx.Response:
        nonlocal downloads
        downloads += 1
        path_str = req.url.path
        if path_str.endswith("/invoice.pdf"):
            return httpx.Response(
                200, content=pdf_bytes, headers={"content-type": "application/pdf"}
            )
        if path_str.endswith("/logo.png"):
            return httpx.Response(200, content=logo_bytes, headers={"content-type": "image/png"})
        return httpx.Response(404, text="Object not found")

    cfg = Settings(
        AUTH_MODE="prod",
        SUPABASE_URL="https://projref.supabase.co",
        SUPABASE_SECRET_KEY="sb_secret_storage_backup_test",
        STORAGE_BUCKET="documents",
        _env_file=None,
    )
    client = SupabaseStorageClient(cfg, transport=httpx.MockTransport(_handler))

    good_inventory = [
        StorageInventoryItem(
            storage_path=valid_doc_path,
            source_table="documents",
            record_id=str(doc_a),
            organization_id=str(org_a),
            user_id=None,
            content_type="application/pdf",
            db_size_bytes=len(pdf_bytes),
        ),
        StorageInventoryItem(
            storage_path=logo_path,
            source_table="business_registrations",
            record_id=str(uuid4()),
            organization_id=None,
            user_id=str(user_onboard),
            content_type="image/png",
            db_size_bytes=None,
        ),
    ]

    first = await run_storage_backup(
        inventory=good_inventory,
        storage_client=client,
        output_dir=tmp_path / "storage",
        bucket="documents",
        schema="relay_sanjeet",
        encryption_key=enc_key,
    )
    assert first.downloaded == 2
    assert first.skipped_existing == 0
    assert not first.has_integrity_failures
    assert downloads == 2

    enc_doc_file = tmp_path / "storage" / "objects" / f"{valid_doc_path}.enc"
    assert enc_doc_file.exists()
    assert decrypt_bytes(enc_doc_file.read_bytes(), enc_key) == pdf_bytes

    # Second run skips unchanged objects incrementally (zero redundant downloads)
    second = await run_storage_backup(
        inventory=good_inventory,
        storage_client=client,
        output_dir=tmp_path / "storage",
        bucket="documents",
        schema="relay_sanjeet",
        encryption_key=enc_key,
    )
    assert second.downloaded == 0
    assert second.skipped_existing == 2
    assert downloads == 2

    # Missing object and cross-tenant mismatch are both flagged loudly
    bad_inventory = [
        StorageInventoryItem(
            storage_path=missing_path,
            source_table="documents",
            record_id=str(doc_missing),
            organization_id=str(org_a),
            user_id=None,
            content_type="application/pdf",
            db_size_bytes=128,
        ),
        StorageInventoryItem(
            storage_path=cross_tenant_path,
            source_table="documents",
            record_id=str(doc_a),
            organization_id=str(org_a),
            user_id=None,
            content_type="application/pdf",
            db_size_bytes=10,
        ),
    ]
    bad_res = await run_storage_backup(
        inventory=bad_inventory,
        storage_client=client,
        output_dir=tmp_path / "storage",
        bucket="documents",
        schema="relay_sanjeet",
        encryption_key=enc_key,
    )
    assert bad_res.has_integrity_failures
    assert bad_res.missing_objects == [missing_path]
    assert bad_res.invalid_paths == [cross_tenant_path]

    backup_doc = (REPO_ROOT / "docs" / "OPERATIONS_BACKUP_AND_RECOVERY.md").read_text(
        encoding="utf-8"
    )
    assert "UNRESOLVED" in backup_doc
    assert "UNVERIFIED" in backup_doc
    assert "scripts/backup_db.py" in backup_doc
    assert "scripts/backup_storage.py" in backup_doc
