"""Phase 11D Workstream A tests for canonical Business Profile name editing."""

from __future__ import annotations

import json
import sqlite3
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
    get_auth_user_verifier,
    get_db_session,
    get_jwks_cache,
    get_optional_db_session,
)
from backend.core.config import Settings, get_settings
from backend.main import create_app
from tests.helpers.fake_pg_session import SqliteAsyncSession

SUPABASE_URL = "https://relay-wp11d-bizprofile.supabase.co"
KID = "kid-bizprof-1"
ORG_A = UUID("aaaaaaaa-0000-4000-8000-000000000001")
ORG_B = UUID("bbbbbbbb-0000-4000-8000-000000000002")
CLIENT_A = UUID("11111111-0000-4000-8000-000000000001")
CLIENT_B = UUID("22222222-0000-4000-8000-000000000002")
REVIEWER_1 = UUID("33333333-0000-4000-8000-000000000003")
ADMIN_1 = UUID("44444444-0000-4000-8000-000000000004")
UNPROVISIONED = UUID("55555555-0000-4000-8000-000000000005")


def _generate_ec_keypair() -> tuple[ec.EllipticPrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = KID
    jwk["use"] = "sig"
    jwk["alg"] = "ES256"
    return private_key, jwk


def _sign_es256(
    private_key: ec.EllipticPrivateKey,
    *,
    sub: UUID,
    email: str,
) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 5,
        "exp": now + 3600,
        "email": email,
        "user_metadata": {"email_verified": True},
    }
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _seed_sqlite_tenancy() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    # Apply Migration 13 DDL onto the isolated SQLite session for staff_organization_memberships.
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
        """
    )
    now = datetime.now(UTC).isoformat()
    session.conn.execute(
        "INSERT INTO clients "
        "(id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            str(ORG_A),
            "Sharma Traders Pvt Ltd",
            "29AABCS1429B1Z5",
            "29",
            "pvt_ltd",
            "monthly",
            now,
            now,
        ),
    )
    session.conn.execute(
        "INSERT INTO clients "
        "(id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            str(ORG_B),
            "Mehta Logistics LLP",
            "27AAJFM1234K1Z2",
            "27",
            "llp",
            "quarterly",
            now,
            now,
        ),
    )
    for uid, org_id, role, name, email in [
        (CLIENT_A, str(ORG_A), "client", "Asha Sharma", "owner@sharmatraders.in"),
        (CLIENT_B, str(ORG_B), "client", "Vikram Mehta", "owner@mehtalogistics.in"),
        (REVIEWER_1, None, "reviewer", "Firm Reviewer", "reviewer@relay.in"),
        (ADMIN_1, None, "admin", "Org Admin", "admin@relay.in"),
    ]:
        session.conn.execute(
            "INSERT INTO user_profiles "
            "(id, organization_id, role, display_name, email, is_active, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
            (str(uid), org_id, role, name, email, now, now),
        )
    # Reviewer and Admin granted explicit active membership ONLY on ORG_A (never ORG_B).
    for m_id, uid, srole in [
        ("aaaaaaaa-1111-4111-8111-000000000001", REVIEWER_1, "reviewer"),
        ("aaaaaaaa-2222-4222-8222-000000000002", ADMIN_1, "admin"),
    ]:
        session.conn.execute(
            "INSERT INTO staff_organization_memberships "
            "(id, user_id, staff_role, organization_id, is_active, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 1, ?, ?)",
            (m_id, str(uid), srole, str(ORG_A), now, now),
        )
    session.conn.commit()
    return session


def _make_prod_client(
    session: SqliteAsyncSession,
    pub_jwk: dict[str, Any],
) -> TestClient:
    clear_jwks_cache()
    cfg = Settings(
        APP_ENV="test",
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_ANON_KEY="anon",
        DATABASE_URL="postgresql+asyncpg://test:test@localhost:5432/postgres",
    )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_optional_db_session] = _override_db

    def _jwks_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/jwks.json"):
            return httpx.Response(200, json={"keys": [pub_jwk]})
        if request.url.path.endswith("/auth/v1/user"):
            token = request.headers.get("authorization", "").split(" ", 1)[-1]
            claims = jwt.decode(token, options={"verify_signature": False})
            return httpx.Response(
                200,
                json={
                    "id": claims["sub"],
                    "email": claims.get("email"),
                    "email_confirmed_at": "2026-12-05T00:00:00Z",
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_jwks_handler)
    get_jwks_cache().set_transport(transport)
    get_auth_user_verifier().set_transport(transport)
    return TestClient(app)


def test_business_profile_rename_lifecycle_audit_and_concurrency() -> None:
    priv, pub_jwk = _generate_ec_keypair()
    session = _seed_sqlite_tenancy()
    session.conn.row_factory = sqlite3.Row
    try:
        http = _make_prod_client(session, pub_jwk)
        tok_a = _sign_es256(priv, sub=CLIENT_A, email="owner@sharmatraders.in")
        headers_a = {"Authorization": f"Bearer {tok_a}"}

        # 1. Valid client owner rename trims whitespace, updates DB & /auth/me, writes audit event.
        resp = http.patch(
            "/api/v1/auth/business-profile",
            headers=headers_a,
            json={
                "name": "  Sharma Enterprise Pvt Ltd  ",
                "expected_name": "Sharma Traders Pvt Ltd",
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["updated"] is True
        assert data["previous_name"] == "Sharma Traders Pvt Ltd"
        assert data["client"]["name"] == "Sharma Enterprise Pvt Ltd"
        assert data["client"]["gstin"] == "29AABCS1429B1Z5"

        me = http.get("/api/v1/auth/me", headers=headers_a)
        assert me.status_code == 200
        assert me.json()["client"]["name"] == "Sharma Enterprise Pvt Ltd"

        audits = session.conn.execute(
            "SELECT event_type, entity_type, actor_user_id, actor_role, details "
            "FROM audit_events WHERE organization_id = ? AND event_type = ?",
            (str(ORG_A), "business_profile.name_updated"),
        ).fetchall()
        assert len(audits) == 1
        assert audits[0]["entity_type"] == "client"
        assert audits[0]["actor_user_id"] == str(CLIENT_A)
        assert audits[0]["actor_role"] == "client"
        details = json.loads(audits[0]["details"])
        assert details["previous_name"] == "Sharma Traders Pvt Ltd"
        assert details["new_name"] == "Sharma Enterprise Pvt Ltd"

        # 2. Stale form submission (outdated expected_name) fails 409 and preserves newer DB name.
        stale = http.patch(
            "/api/v1/auth/business-profile",
            headers=headers_a,
            json={
                "name": "Stale Overwrite Corp",
                "expected_name": "Sharma Traders Pvt Ltd",
            },
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "STALE_BUSINESS_PROFILE"
        row_after = session.conn.execute(
            "SELECT name FROM clients WHERE id = ?", (str(ORG_A),)
        ).fetchone()
        assert row_after["name"] == "Sharma Enterprise Pvt Ltd"

        # 3. Same-name no-op save succeeds cleanly without adding duplicate audit rows.
        noop = http.patch(
            "/api/v1/auth/business-profile",
            headers=headers_a,
            json={
                "name": "Sharma Enterprise Pvt Ltd",
                "expected_name": "Sharma Enterprise Pvt Ltd",
            },
        )
        assert noop.status_code == 200
        assert noop.json()["updated"] is False
        audit_count = session.conn.execute(
            "SELECT count(*) FROM audit_events WHERE organization_id = ? AND event_type = ?",
            (str(ORG_A), "business_profile.name_updated"),
        ).fetchone()[0]
        assert audit_count == 1
    finally:
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        session.conn.close()


def test_business_profile_validation_rbac_and_cross_tenant_isolation() -> None:
    priv, pub_jwk = _generate_ec_keypair()
    session = _seed_sqlite_tenancy()
    session.conn.row_factory = sqlite3.Row
    try:
        http = _make_prod_client(session, pub_jwk)
        tok_a = _sign_es256(priv, sub=CLIENT_A, email="owner@sharmatraders.in")
        tok_rev = _sign_es256(priv, sub=REVIEWER_1, email="reviewer@relay.in")
        tok_adm = _sign_es256(priv, sub=ADMIN_1, email="admin@relay.in")
        tok_unprov = _sign_es256(priv, sub=UNPROVISIONED, email="new@relay.in")

        # 1. Unauthenticated & unprovisioned rejected
        assert (
            http.patch("/api/v1/auth/business-profile", json={"name": "Valid Name"}).status_code
            == 401
        )
        assert (
            http.patch(
                "/api/v1/auth/business-profile",
                headers={"Authorization": f"Bearer {tok_unprov}"},
                json={"name": "Valid Name"},
            ).status_code
            == 403
        )

        # 2. Validation rejects blank, 1-char, >120 chars, control chars, '<'/'>', and extra fields
        for bad_payload in [
            {"name": "   "},
            {"name": "A"},
            {"name": "X" * 121},
            {"name": "Bad\nName"},
            {"name": "<script>Biz</script>"},
            {"name": "Valid Biz", "gstin": "29AAAAA0000A1Z5"},
            {"name": "Valid Biz", "organization_id": str(ORG_B)},
            {"name": "Valid Biz", "role": "admin"},
        ]:
            res = http.patch(
                "/api/v1/auth/business-profile",
                headers={"Authorization": f"Bearer {tok_a}"},
                json=bad_payload,
            )
            assert res.status_code == 422, f"Expected 422 for {bad_payload}, got {res.status_code}"

        # 3. Cross-tenant header override by client -> 403 and ORG_B unchanged
        cross = http.patch(
            "/api/v1/auth/business-profile",
            headers={"Authorization": f"Bearer {tok_a}", "X-Organization-Id": str(ORG_B)},
            json={"name": "Hijacked Name"},
        )
        assert cross.status_code == 403

        # 4. Reviewer denied (403) even for ORG_A where reviewer has membership
        rev_res = http.patch(
            "/api/v1/auth/business-profile",
            headers={"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(ORG_A)},
            json={"name": "Reviewer Rename Attempt"},
        )
        assert rev_res.status_code == 403

        # 5. Admin without X-Organization-Id -> 400; Admin for non-member ORG_B -> 403
        assert (
            http.patch(
                "/api/v1/auth/business-profile",
                headers={"Authorization": f"Bearer {tok_adm}"},
                json={"name": "Admin Missing Header"},
            ).status_code
            == 400
        )
        assert (
            http.patch(
                "/api/v1/auth/business-profile",
                headers={"Authorization": f"Bearer {tok_adm}", "X-Organization-Id": str(ORG_B)},
                json={"name": "Admin Non Member"},
            ).status_code
            == 403
        )

        # 6. Admin WITH active admin membership on ORG_A succeeds ONLY on ORG_A
        adm_ok = http.patch(
            "/api/v1/auth/business-profile",
            headers={"Authorization": f"Bearer {tok_adm}", "X-Organization-Id": str(ORG_A)},
            json={"name": "Sharma Traders Verified"},
        )
        assert adm_ok.status_code == 200
        assert adm_ok.json()["client"]["name"] == "Sharma Traders Verified"

        # Confirm ORG_B was untouched throughout all attempts
        org_b_name = session.conn.execute(
            "SELECT name FROM clients WHERE id = ?", (str(ORG_B),)
        ).fetchone()["name"]
        assert org_b_name == "Mehta Logistics LLP"
    finally:
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        session.conn.close()
