"""Tests for RELAY backend CORS configuration, preflight handling, and error-path headers."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    clear_jwks_cache,
    get_db_session,
    get_jwks_cache,
    get_optional_db_session,
)
from backend.core.config import DEFAULT_CORS_ORIGINS, Settings, get_settings
from backend.main import create_app
from tests.helpers.fake_pg_session import SqliteAsyncSession

DEPLOYED_FRONTEND_ORIGIN = "https://relay-kzld.onrender.com"
SUPABASE_URL = "https://relay-cors-test.supabase.co"
KID = "kid-cors-1"
ORG_ID = UUID("b1374282-bc9a-46e0-a223-b8950a889a26")
USER_ID = UUID("11111111-0000-4000-8000-000000000099")


def _generate_ec_keypair() -> tuple[ec.EllipticPrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = KID
    jwk["use"] = "sig"
    jwk["alg"] = "ES256"
    return private_key, jwk


def _sign_es256(private_key: ec.EllipticPrivateKey, *, sub: UUID, email: str) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 5,
        "exp": now + 3600,
        "email": email,
        "email_verified": True,
        "app_metadata": {"provider": "email"},
    }
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _seed_sqlite_profile() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    session.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS staff_organization_memberships (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            staff_role TEXT NOT NULL CHECK (staff_role IN ('reviewer', 'admin')),
            organization_id TEXT NOT NULL REFERENCES clients(id) ON DELETE RESTRICT,
            is_active BOOLEAN NOT NULL DEFAULT 1,
            granted_by TEXT REFERENCES user_profiles(id) ON DELETE RESTRICT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CONSTRAINT uq_staff_org_membership_user_org UNIQUE (user_id, organization_id)
        );

        ALTER TABLE user_profiles ADD COLUMN job_title TEXT NULL;
        ALTER TABLE user_profiles ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata';
        ALTER TABLE user_profiles ADD COLUMN avatar_storage_path TEXT NULL;
        ALTER TABLE user_profiles ADD COLUMN preferences_json TEXT NOT NULL DEFAULT '{}';
        """
    )
    now = datetime.now(UTC).isoformat()
    session.conn.execute(
        "INSERT INTO clients "
        "(id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            str(ORG_ID),
            "Relay Demo",
            "29AABCR1234D1Z5",
            "29",
            "pvt_ltd",
            "monthly",
            now,
            now,
        ),
    )
    session.conn.execute(
        "INSERT INTO user_profiles "
        "(id, organization_id, role, display_name, email, job_title, timezone, "
        "avatar_storage_path, preferences_json, is_active, created_at, updated_at) "
        "VALUES (?, ?, 'client', ?, ?, NULL, 'Asia/Kolkata', NULL, '{}', 1, ?, ?)",
        (
            str(USER_ID),
            str(ORG_ID),
            "Cors Test Client",
            "cors@relaydemo.in",
            now,
            now,
        ),
    )
    session.conn.commit()
    return session


def test_default_cors_origins_and_normalization() -> None:
    default_settings = Settings(_env_file=None)
    assert DEPLOYED_FRONTEND_ORIGIN in default_settings.CORS_ORIGINS
    assert "http://localhost:5173" in default_settings.CORS_ORIGINS
    assert "http://127.0.0.1:5173" in default_settings.CORS_ORIGINS
    assert "*" not in default_settings.CORS_ORIGINS
    assert tuple(default_settings.CORS_ORIGINS) == DEFAULT_CORS_ORIGINS

    csv_settings = Settings(
        CORS_ORIGINS="https://relay-kzld.onrender.com/, http://localhost:5173/ , https://relay-kzld.onrender.com",
        _env_file=None,
    )
    assert csv_settings.CORS_ORIGINS == [
        DEPLOYED_FRONTEND_ORIGIN,
        "http://localhost:5173",
    ]

    json_settings = Settings(
        CORS_ORIGINS='["https://relay-kzld.onrender.com/", "http://127.0.0.1:5173"]',
        _env_file=None,
    )
    assert json_settings.CORS_ORIGINS == [
        DEPLOYED_FRONTEND_ORIGIN,
        "http://127.0.0.1:5173",
    ]


def test_cors_preflight_and_profile_get_with_auth_and_origin_enforcement() -> None:
    private_key, jwk = _generate_ec_keypair()
    token = _sign_es256(private_key, sub=USER_ID, email="cors@relaydemo.in")
    session = _seed_sqlite_profile()

    clear_jwks_cache()
    get_jwks_cache().set_transport(
        httpx.MockTransport(
            lambda req: (
                httpx.Response(200, json={"keys": [jwk]})
                if req.url.path.endswith("/.well-known/jwks.json")
                else httpx.Response(404)
            )
        )
    )

    settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://relay:SecretPass@db.example.com:5432/postgres?sslmode=require",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_SECRET_KEY="sb_secret_cors_test",
        _env_file=None,
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_optional_db_session] = _override_db

    try:
        with TestClient(app) as client:
            # 1. Preflight OPTIONS from deployed Render frontend succeeds
            preflight = client.options(
                "/api/v1/profile",
                headers={
                    "Origin": DEPLOYED_FRONTEND_ORIGIN,
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": (
                        "Authorization, Content-Type, X-Organization-Id"
                    ),
                },
            )
            assert preflight.status_code == 200
            assert preflight.headers.get("access-control-allow-origin") == DEPLOYED_FRONTEND_ORIGIN
            assert preflight.headers.get("access-control-allow-credentials") is None
            allow_methods = preflight.headers.get("access-control-allow-methods", "")
            for method in ("GET", "POST", "PATCH", "DELETE", "OPTIONS"):
                assert method in allow_methods
            allow_headers = preflight.headers.get("access-control-allow-headers", "").lower()
            for hdr in ("authorization", "content-type", "x-organization-id"):
                assert hdr in allow_headers

            # 2. Local dev origin remains allowed
            dev_preflight = client.options(
                "/api/v1/profile",
                headers={
                    "Origin": "http://localhost:5173",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert dev_preflight.status_code == 200
            assert (
                dev_preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"
            )

            # 3. Authenticated GET /api/v1/profile succeeds with CORS header
            authed = client.get(
                "/api/v1/profile",
                headers={
                    "Origin": DEPLOYED_FRONTEND_ORIGIN,
                    "Authorization": f"Bearer {token}",
                },
            )
            assert authed.status_code == 200, authed.text
            assert authed.json()["email"] == "cors@relaydemo.in"
            assert authed.headers.get("access-control-allow-origin") == DEPLOYED_FRONTEND_ORIGIN

            # 4. Unauthorized GET /api/v1/profile remains 401 while keeping CORS header
            unauth = client.get(
                "/api/v1/profile",
                headers={"Origin": DEPLOYED_FRONTEND_ORIGIN},
            )
            assert unauth.status_code == 401
            assert unauth.headers.get("access-control-allow-origin") == DEPLOYED_FRONTEND_ORIGIN

            # 5. Unapproved origins must NOT receive Access-Control-Allow-Origin
            for bad_origin in (
                "https://evil.example.com",
                "https://relay-kzld.onrender.com.attacker.test",
                "http://relay-kzld.onrender.com",
            ):
                bad_preflight = client.options(
                    "/api/v1/profile",
                    headers={
                        "Origin": bad_origin,
                        "Access-Control-Request-Method": "GET",
                    },
                )
                assert bad_preflight.status_code == 400
                assert bad_preflight.headers.get("access-control-allow-origin") is None

                bad_get = client.get(
                    "/api/v1/profile",
                    headers={
                        "Origin": bad_origin,
                        "Authorization": f"Bearer {token}",
                    },
                )
                assert bad_get.status_code == 200
                assert bad_get.headers.get("access-control-allow-origin") is None
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        session.conn.close()


def test_cors_strips_wildcard_and_preserves_headers_on_413_and_500_for_allowed_origins() -> None:
    settings = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        CORS_ORIGINS=["*", DEPLOYED_FRONTEND_ORIGIN],
        _env_file=None,
    )
    app = create_app(settings=settings)

    @app.get("/api/v1/_test_unexpected_boom")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("simulated internal failure")

    with TestClient(app, raise_server_exceptions=False) as client:
        # Wildcard '*' is stripped so unapproved origins never match
        assert "*" not in app.state.cors_origins
        evil_r = client.get(
            "/api/v1/health/live",
            headers={"Origin": "https://evil.example.com"},
        )
        assert evil_r.status_code == 200
        assert evil_r.headers.get("access-control-allow-origin") is None

        # Middleware 413 early return preserves CORS headers for approved origin
        r_413 = client.post(
            "/api/v1/documents",
            headers={
                "Origin": DEPLOYED_FRONTEND_ORIGIN,
                "Content-Length": str(13 * 1024 * 1024),
            },
        )
        assert r_413.status_code == 413
        assert r_413.headers.get("access-control-allow-origin") == DEPLOYED_FRONTEND_ORIGIN

        # Unhandled 500 in ServerErrorMiddleware keeps CORS headers ONLY for approved origin
        r_500_ok = client.get(
            "/api/v1/_test_unexpected_boom",
            headers={"Origin": DEPLOYED_FRONTEND_ORIGIN},
        )
        assert r_500_ok.status_code == 500
        assert r_500_ok.headers.get("access-control-allow-origin") == DEPLOYED_FRONTEND_ORIGIN
        assert "Origin" in r_500_ok.headers.get("vary", "")

        r_500_evil = client.get(
            "/api/v1/_test_unexpected_boom",
            headers={"Origin": "https://evil.example.com"},
        )
        assert r_500_evil.status_code == 500
        assert r_500_evil.headers.get("access-control-allow-origin") is None
