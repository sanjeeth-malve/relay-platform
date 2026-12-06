"""Comprehensive offline WP-11B tests: ES256 JWKS auth, CR-012 tenancy, routes, and worker."""

from __future__ import annotations

import ast
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from backend.agents.framework import AgentSpec, run_agent
from backend.auth.dependencies import (
    AuthContext,
    SupabaseJWKSCache,
    clear_jwks_cache,
    get_auth_user_verifier,
    get_jwks_cache,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import ForbiddenError
from backend.core.events import InMemoryRuntimeEventSink
from backend.core.llm import LLMGenerationResult, ScriptedFakeModelClient
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.memberships import create_organization_membership, revoke_organization_membership
from backend.db.runtime.reviews import create_or_get_review_item
from backend.db.runtime.tasks import create_or_get_task, record_task_event
from backend.db.session import get_db_session
from backend.db.tenancy import staff_organization_memberships_table
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole, ReviewerPermission
from backend.schemas.shared.enums import (
    AgentResultStatus,
    DocumentKind,
    DocumentStatus,
    EventType,
    Role,
    TaskType,
)
from backend.schemas.shared.tasks import TaskCreate
from backend.tools.framework import (
    ExecutionContext,
    ToolExecutionStatus,
    ToolRegistry,
    ToolRisk,
    ToolSpec,
    execute_tool,
)
from backend.workers.polling_worker import run_worker_once
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

REPO_ROOT = Path(__file__).resolve().parent.parent

SUPABASE_URL = "https://relay-wp11b-test.supabase.co"
JWKS_URL = f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json"
ISSUER = f"{SUPABASE_URL}/auth/v1"

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
ORG_C = UUID("22222222-2222-4222-8222-222222222288")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")
REVIEWER_1 = UUID("11111111-1111-4111-8111-111111111112")
ADMIN_1 = UUID("11111111-1111-4111-8111-111111111113")
UNPROVISIONED_UID = UUID("99999999-9999-4999-8999-999999999999")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _generate_ec_keypair(kid: str) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    pub_dict = jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    pub_dict["kid"] = kid
    pub_dict["use"] = "sig"
    pub_dict["alg"] = "ES256"
    return private_key, pub_dict


def _sign_es256(
    private_key: ec.EllipticCurvePrivateKey,
    *,
    kid: str,
    sub: str,
    iss: str = ISSUER,
    aud: str = "authenticated",
    exp_delta_seconds: int = 3600,
    nbf_delta_seconds: int | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": sub,
        "iss": iss,
        "aud": aud,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=exp_delta_seconds)).timestamp()),
    }
    if nbf_delta_seconds is not None:
        payload["nbf"] = int((now + timedelta(seconds=nbf_delta_seconds)).timestamp())
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, private_key, algorithm="ES256", headers={"kid": kid})


def _prod_settings(**overrides: Any) -> Settings:
    data: dict[str, Any] = {
        "AUTH_MODE": "prod",
        "LLM_MODE": "fake",
        "SUPABASE_URL": SUPABASE_URL,
        "DB_SCHEMA": "relay_sanjeet",
        "_env_file": None,
    }
    data.update(overrides)
    return Settings(**data)


async def _seed_wp11b_tenants(session: SqliteAsyncSession) -> None:
    session.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS staff_organization_memberships (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            staff_role TEXT NOT NULL,
            organization_id TEXT NOT NULL,
            is_active INTEGER NOT NULL,
            granted_by TEXT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    for mig in (
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))
    session.conn.execute("ALTER TABLE organization_memberships ADD COLUMN permissions TEXT NULL")
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Sharma Traders Pvt Ltd",
                    "gstin": _gstin("29AABCS1429B1Z"),
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Mehta Exports LLP",
                    "gstin": _gstin("27AABCM9999B1Z"),
                    "state_code": "27",
                    "business_type": "llp",
                    "filing_frequency": "quarterly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_C,
                    "name": "Inactive Inactive Co",
                    "gstin": _gstin("29AABCI1111B1Z"),
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": False,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await session.execute(
        sa.insert(user_profiles_table).values(
            [
                {
                    "id": CLIENT_A,
                    "organization_id": ORG_A,
                    "role": "client",
                    "display_name": "Client A",
                    "email": "client_a@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": CLIENT_B,
                    "organization_id": ORG_B,
                    "role": "client",
                    "display_name": "Client B",
                    "email": "client_b@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER_1,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer 1",
                    "email": "reviewer1@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ADMIN_1,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Admin 1",
                    "email": "admin1@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    # Explicit active memberships ONLY for ORG_A (no ORG_B membership for reviewer or admin!)
    await session.execute(
        sa.insert(staff_organization_memberships_table).values(
            [
                {
                    "id": uuid4(),
                    "user_id": REVIEWER_1,
                    "staff_role": "reviewer",
                    "organization_id": ORG_A,
                    "is_active": True,
                    "granted_by": ADMIN_1,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": uuid4(),
                    "user_id": ADMIN_1,
                    "staff_role": "admin",
                    "organization_id": ORG_A,
                    "is_active": True,
                    "granted_by": None,
                    "created_at": now,
                    "updated_at": now,
                },
                # Membership for inactive ORG_C must NOT show up as authorized!
                {
                    "id": uuid4(),
                    "user_id": ADMIN_1,
                    "staff_role": "admin",
                    "organization_id": ORG_C,
                    "is_active": True,
                    "granted_by": None,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await create_organization_membership(
        session,
        organization_id=ORG_A,
        user_id=CLIENT_A,
        role=BusinessRole.client,
        is_owner=True,
    )
    await create_organization_membership(
        session,
        organization_id=ORG_B,
        user_id=CLIENT_B,
        role=BusinessRole.client,
        is_owner=True,
    )
    await create_organization_membership(
        session,
        organization_id=ORG_A,
        user_id=REVIEWER_1,
        role=BusinessRole.reviewer,
        permissions=[ReviewerPermission.review_approve],
    )
    await session.commit()


def _build_prod_http(
    session: SqliteAsyncSession,
    *,
    jwks_keys: list[dict[str, Any]],
    settings: Settings | None = None,
    transport_counter: dict[str, int] | None = None,
) -> TestClient:
    cfg = settings or _prod_settings()
    counts = transport_counter if transport_counter is not None else {"calls": 0}

    async def _handler(request: httpx.Request) -> httpx.Response:
        counts["calls"] += 1
        assert str(request.url) == JWKS_URL
        return httpx.Response(200, json={"keys": jwks_keys})

    async def _auth_user_handler(request: httpx.Request) -> httpx.Response:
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

    get_jwks_cache().set_transport(httpx.MockTransport(_handler))
    get_auth_user_verifier().set_transport(httpx.MockTransport(_auth_user_handler))

    app = create_app(settings=cfg)
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


async def test_es256_jwt_verification_rejects_bad_claims_alg_none_and_hs256() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    priv_1, jwk_1 = _generate_ec_keypair("kid-1")
    priv_other, _ = _generate_ec_keypair("kid-1")
    try:
        await _seed_wp11b_tenants(session)
        http = _build_prod_http(session, jwks_keys=[jwk_1])

        valid_token = _sign_es256(priv_1, kid="kid-1", sub=str(CLIENT_A))
        ok = http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {valid_token}"})
        assert ok.status_code == 200
        assert ok.json()["user_id"] == str(CLIENT_A)
        assert ok.json()["organization_id"] == str(ORG_A)
        assert ok.json()["role"] == "client"
        assert ok.json()["client"]["name"] == "Sharma Traders Pvt Ltd"
        assert len(ok.json()["authorized_organizations"]) == 1

        # Missing / bad auth scheme / malformed
        assert http.get("/api/v1/auth/me").status_code == 401
        assert (
            http.get("/api/v1/auth/me", headers={"Authorization": "Basic abc"}).status_code == 401
        )
        assert (
            http.get("/api/v1/auth/me", headers={"Authorization": "Bearer not.a.jwt"}).status_code
            == 401
        )

        # Forged EC signature
        forged = _sign_es256(priv_other, kid="kid-1", sub=str(CLIENT_A))
        assert (
            http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code
            == 401
        )

        # Expired & not-yet-valid
        expired = _sign_es256(priv_1, kid="kid-1", sub=str(CLIENT_A), exp_delta_seconds=-60)
        assert (
            http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code
            == 401
        )
        future_nbf = _sign_es256(priv_1, kid="kid-1", sub=str(CLIENT_A), nbf_delta_seconds=300)
        assert (
            http.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {future_nbf}"}
            ).status_code
            == 401
        )

        # Wrong issuer, wrong audience, non-UUID sub
        wrong_iss = _sign_es256(
            priv_1, kid="kid-1", sub=str(CLIENT_A), iss="https://evil.supabase.co/auth/v1"
        )
        assert (
            http.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {wrong_iss}"}
            ).status_code
            == 401
        )
        wrong_aud = _sign_es256(priv_1, kid="kid-1", sub=str(CLIENT_A), aud="anon")
        assert (
            http.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {wrong_aud}"}
            ).status_code
            == 401
        )
        bad_sub = _sign_es256(priv_1, kid="kid-1", sub="not-a-uuid")
        assert (
            http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_sub}"}).status_code
            == 401
        )

        # alg=none and HS256 rejected explicitly
        import base64

        def _b64(obj: dict[str, Any]) -> str:
            raw = json.dumps(obj, separators=(",", ":")).encode()
            return base64.urlsafe_b64encode(raw).decode().rstrip("=")

        alg_none_hdr = _b64({"alg": "none", "typ": "JWT", "kid": "kid-1"})
        alg_none_body = _b64(
            {"sub": str(CLIENT_A), "iss": ISSUER, "aud": "authenticated", "exp": 9999999999}
        )
        alg_none = f"{alg_none_hdr}.{alg_none_body}."
        assert (
            http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {alg_none}"}).status_code
            == 401
        )
        hs_tok = jwt.encode(
            {"sub": str(CLIENT_A), "iss": ISSUER, "aud": "authenticated", "exp": 9999999999},
            "supersecret-hmac-key-at-least-32-bytes!",
            algorithm="HS256",
            headers={"kid": "kid-1"},
        )
        assert (
            http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {hs_tok}"}).status_code
            == 401
        )
    finally:
        clear_jwks_cache()
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        await session.close()


async def test_jwks_caching_rotation_single_refresh_and_fail_closed_outage() -> None:
    priv_1, jwk_1 = _generate_ec_keypair("kid-1")
    priv_2, jwk_2 = _generate_ec_keypair("kid-2")
    fetch_count = 0
    current_keys: list[dict[str, Any]] = [jwk_1]
    fail_outage = False

    async def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        if fail_outage:
            return httpx.Response(503, json={"error": "down"})
        return httpx.Response(200, json={"keys": current_keys})

    cache = SupabaseJWKSCache(ttl_seconds=300.0, transport=httpx.MockTransport(_handler))
    # Initial fetch caches kid-1
    k1 = await cache.get_signing_key(JWKS_URL, "kid-1")
    assert k1.key_id == "kid-1"
    # Repeated lookup uses cache without HTTP fetch
    await cache.get_signing_key(JWKS_URL, "kid-1")
    assert fetch_count == 1

    # Key rotation adds kid-2: unknown kid triggers ONE refresh and succeeds
    current_keys = [jwk_1, jwk_2]
    k2 = await cache.get_signing_key(JWKS_URL, "kid-2")
    assert k2.key_id == "kid-2"
    assert fetch_count == 2

    # Unknown nonexistent kid refreshes once and raises 401
    from backend.core.errors import ServiceUnavailableError, UnauthorizedError

    with pytest.raises(UnauthorizedError):
        await cache.get_signing_key(JWKS_URL, "kid-missing")
    assert fetch_count == 3

    # Outage on fresh lookup fails closed with 503
    cache.clear()
    fail_outage = True
    with pytest.raises(ServiceUnavailableError):
        await cache.get_signing_key(JWKS_URL, "kid-1")

    # Unused priv vars check
    assert priv_1 and priv_2


async def test_prod_identity_spoofing_inactive_profiles_and_auth_me_scoping() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    priv_1, jwk_1 = _generate_ec_keypair("kid-1")
    try:
        await _seed_wp11b_tenants(session)
        http = _build_prod_http(session, jwks_keys=[jwk_1])

        # X-Dev-Role cannot escalate even WITH a valid client JWT
        client_spoof = _sign_es256(
            priv_1,
            kid="kid-1",
            sub=str(CLIENT_A),
            extra_claims={
                "role": "service_role",
                "app_metadata": {"role": "admin"},
                "user_metadata": {"organization_id": str(ORG_B)},
            },
        )
        spoof_header_resp = http.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {client_spoof}", "X-Dev-Role": "admin"},
        )
        assert spoof_header_resp.status_code == 403

        # JWT metadata/app_metadata claims NEVER grant admin or Org B to a client user
        me_client = http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {client_spoof}"})
        assert me_client.status_code == 200
        assert me_client.json()["role"] == "client"
        assert me_client.json()["organization_id"] == str(ORG_A)

        # Client cannot override X-Organization-Id on /auth/me
        assert (
            http.get(
                "/api/v1/auth/me",
                headers={
                    "Authorization": f"Bearer {client_spoof}",
                    "X-Organization-Id": str(ORG_B),
                },
            ).status_code
            == 403
        )

        # Unprovisioned user fails closed (403)
        unprov_tok = _sign_es256(priv_1, kid="kid-1", sub=str(UNPROVISIONED_UID))
        assert (
            http.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {unprov_tok}"}
            ).status_code
            == 403
        )

        # Reviewer without X-Organization-Id: organization_id=None, client=None,
        # authorized_organizations returns ONLY active memberships (ORG_A only; ORG_C is inactive)
        rev_me_tok = _sign_es256(priv_1, kid="kid-1", sub=str(REVIEWER_1))
        me_unscoped = http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {rev_me_tok}"})
        assert me_unscoped.status_code == 200
        body = me_unscoped.json()
        assert body["role"] == "reviewer"
        assert body["organization_id"] is None
        assert body["client"] is None
        assert [o["id"] for o in body["authorized_organizations"]] == [str(ORG_A)]

        # With valid X-Organization-Id=ORG_A -> client and organization_id populated
        me_org_a = http.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {rev_me_tok}", "X-Organization-Id": str(ORG_A)},
        )
        assert me_org_a.status_code == 200
        assert me_org_a.json()["organization_id"] == str(ORG_A)
        assert me_org_a.json()["client"]["id"] == str(ORG_A)

        # Without membership in ORG_B -> 403; malformed header -> 400
        assert (
            http.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {rev_me_tok}", "X-Organization-Id": str(ORG_B)},
            ).status_code
            == 403
        )
        assert (
            http.get(
                "/api/v1/auth/me",
                headers={
                    "Authorization": f"Bearer {rev_me_tok}",
                    "X-Organization-Id": "not-uuid",
                },
            ).status_code
            == 400
        )

        # Legacy platform admin without organization_memberships: role='admin',
        # authorized_organizations=[], and cannot scope into client organizations (403)
        adm_me_tok = _sign_es256(priv_1, kid="kid-1", sub=str(ADMIN_1))
        adm_unscoped = http.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {adm_me_tok}"}
        )
        assert adm_unscoped.status_code == 200
        adm_body = adm_unscoped.json()
        assert adm_body["role"] == "admin"
        assert adm_body["organization_id"] is None
        assert adm_body["client"] is None
        assert adm_body["authorized_organizations"] == []
        for org_hdr in (str(ORG_A), str(ORG_B)):
            assert (
                http.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {adm_me_tok}", "X-Organization-Id": org_hdr},
                ).status_code
                == 403
            )

        # Inactive user profile fails closed even with valid JWT
        async with session.begin():
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == REVIEWER_1)
                .values(is_active=False)
            )
        rev_tok = _sign_es256(priv_1, kid="kid-1", sub=str(REVIEWER_1))
        assert (
            http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {rev_tok}"}).status_code
            == 403
        )
    finally:
        clear_jwks_cache()
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        await session.close()


async def test_cr012_route_enforcement_across_all_endpoints_sse_and_revocation() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    priv_1, jwk_1 = _generate_ec_keypair("kid-1")
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    doc_b_id = uuid4()
    task_b_id = uuid4()
    review_a_id = uuid4()
    review_b_id = uuid4()
    try:
        await _seed_wp11b_tenants(session)
        async with session.begin():
            await session.execute(
                sa.insert(documents_table).values(
                    id=doc_b_id,
                    organization_id=ORG_B,
                    client_uploaded_by=CLIENT_B,
                    client_uploader_role="client",
                    kind=DocumentKind.invoice.value,
                    storage_path=f"relay_sanjeet/{ORG_B}/{doc_b_id}/b.pdf",
                    original_filename="b.pdf",
                    content_type="application/pdf",
                    size_bytes=123,
                    status=DocumentStatus.uploaded.value,
                    created_at=now,
                    updated_at=now,
                )
            )
            t_b, _ = await create_or_get_task(
                session,
                organization_id=ORG_B,
                created_by=CLIENT_B,
                actor_role=Role.client,
                payload=TaskCreate(type=TaskType.monthly_close, idempotency_key="orgb-task-1"),
            )
            task_b_id = t_b.id
            await record_task_event(
                session,
                organization_id=ORG_B,
                task_id=task_b_id,
                event_type=EventType.task_status,
                event_subtype="task.queued",
                data={"secret_org": "B"},
            )
            rev_a, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.approve_invoice",
                entity_type="invoice",
                entity_id=uuid4(),
                kind="approval",
                summary="Approve Org A invoice",
                evidence={},
                suggested_action="Approve",
                proposed_payload={"entity_id": str(uuid4())},
                requested_by=CLIENT_A,
            )
            review_a_id = rev_a["id"]
            rev_b, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_B,
                action_type="bookkeeping.approve_invoice",
                entity_type="invoice",
                entity_id=uuid4(),
                kind="approval",
                summary="Approve Org B invoice",
                evidence={},
                suggested_action="Approve",
                proposed_payload={"entity_id": str(uuid4())},
                requested_by=CLIENT_B,
                task_id=task_b_id,
            )
            review_b_id = rev_b["id"]

        http = _build_prod_http(session, jwks_keys=[jwk_1])
        client_a_tok = _sign_es256(priv_1, kid="kid-1", sub=str(CLIENT_A))
        rev_tok = _sign_es256(priv_1, kid="kid-1", sub=str(REVIEWER_1))
        admin_tok = _sign_es256(priv_1, kid="kid-1", sub=str(ADMIN_1))

        # 1. Client bound to ORG_A cannot access ORG_B on any route or SSE
        for path in (
            f"/api/v1/documents?organization_id={ORG_B}",
            f"/api/v1/bookkeeping/accounts?organization_id={ORG_B}",
            f"/api/v1/bookkeeping/reports/profit-and-loss?organization_id={ORG_B}",
            f"/api/v1/tax/gst/periods?organization_id={ORG_B}",
            f"/api/v1/tasks?organization_id={ORG_B}",
            f"/api/v1/reviews?organization_id={ORG_B}",
        ):
            assert (
                http.get(path, headers={"Authorization": f"Bearer {client_a_tok}"}).status_code
                == 403
            )

        assert (
            http.get(
                f"/api/v1/tasks/{task_b_id}/events",
                headers={"Authorization": f"Bearer {client_a_tok}"},
            ).status_code
            == 404
        )
        assert (
            http.get(
                f"/api/v1/reviews/{review_b_id}/detail",
                headers={"Authorization": f"Bearer {client_a_tok}"},
            ).status_code
            == 404
        )

        # 2. Reviewer MUST supply X-Organization-Id; query param NEVER substitutes
        for tok in (rev_tok,):
            for path in (
                "/api/v1/documents",
                "/api/v1/bookkeeping/accounts",
                "/api/v1/bookkeeping/reports/profit-and-loss",
                "/api/v1/tax/gst/periods",
                "/api/v1/tasks",
                "/api/v1/reviews",
                "/api/v1/reviews/queue",
                f"/api/v1/tasks/{task_b_id}/events",
            ):
                # Missing X-Organization-Id -> 400
                assert http.get(path, headers={"Authorization": f"Bearer {tok}"}).status_code == 400
                # Query param alone without header -> STILL 400
                sep = "&" if "?" in path else "?"
                assert (
                    http.get(
                        f"{path}{sep}organization_id={ORG_A}",
                        headers={"Authorization": f"Bearer {tok}"},
                    ).status_code
                    == 400
                )

            # Query param mismatch against X-Organization-Id -> 403
            assert (
                http.get(
                    f"/api/v1/tax/gst/periods?organization_id={ORG_B}",
                    headers={"Authorization": f"Bearer {tok}", "X-Organization-Id": str(ORG_A)},
                ).status_code
                == 403
            )

            # Unauthorized Org B header -> 403 across read & write
            assert (
                http.get(
                    "/api/v1/tasks",
                    headers={"Authorization": f"Bearer {tok}", "X-Organization-Id": str(ORG_B)},
                ).status_code
                == 403
            )
            assert (
                http.post(
                    f"/api/v1/reviews/{review_b_id}/approve",
                    headers={"Authorization": f"Bearer {tok}", "X-Organization-Id": str(ORG_B)},
                ).status_code
                == 403
            )

            # Authorized Org A header CANNOT access Org B task, SSE, or review (404)
            assert (
                http.get(
                    f"/api/v1/tasks/{task_b_id}/events",
                    headers={"Authorization": f"Bearer {tok}", "X-Organization-Id": str(ORG_A)},
                ).status_code
                == 404
            )
            assert (
                http.get(
                    f"/api/v1/reviews/{review_b_id}/detail",
                    headers={"Authorization": f"Bearer {tok}", "X-Organization-Id": str(ORG_A)},
                ).status_code
                == 404
            )
            assert (
                http.post(
                    f"/api/v1/reviews/{review_b_id}/approve",
                    headers={"Authorization": f"Bearer {tok}", "X-Organization-Id": str(ORG_A)},
                ).status_code
                == 404
            )

            # Authorized Org A access works cleanly (tasks POST + SSE + review detail)
            ok_task = http.post(
                "/api/v1/tasks",
                json={"type": "monthly_close", "idempotency_key": f"staff-{tok[:8]}"},
                headers={"Authorization": f"Bearer {tok}", "X-Organization-Id": str(ORG_A)},
            )
            assert ok_task.status_code == 202
            tid = ok_task.json()["id"]
            ok_sse = http.get(
                f"/api/v1/tasks/{tid}/events",
                headers={"Authorization": f"Bearer {tok}", "X-Organization-Id": str(ORG_A)},
            )
            assert ok_sse.status_code == 200
            assert "text/event-stream" in ok_sse.headers["content-type"]

        # Legacy platform admin without organization_memberships cannot access org-scoped routes
        for org_hdr in (str(ORG_A), str(ORG_B)):
            assert (
                http.get(
                    "/api/v1/tasks",
                    headers={"Authorization": f"Bearer {admin_tok}", "X-Organization-Id": org_hdr},
                ).status_code
                == 403
            )
            assert (
                http.post(
                    f"/api/v1/reviews/{review_b_id}/approve",
                    headers={"Authorization": f"Bearer {admin_tok}", "X-Organization-Id": org_hdr},
                ).status_code
                == 403
            )

        # Reviewer CAN approve Org A review with X-Organization-Id=ORG_A
        ok_rev = http.post(
            f"/api/v1/reviews/{review_a_id}/approve",
            headers={"Authorization": f"Bearer {rev_tok}", "X-Organization-Id": str(ORG_A)},
        )
        assert ok_rev.status_code == 200
        assert ok_rev.json()["status"] == "approved"

        # 3. Revoking reviewer membership immediately invalidates ORG_A access
        async with session.begin():
            await revoke_organization_membership(
                session, organization_id=ORG_A, target_user_id=REVIEWER_1
            )
        revoked_resp = http.get(
            "/api/v1/bookkeeping/accounts",
            headers={"Authorization": f"Bearer {rev_tok}", "X-Organization-Id": str(ORG_A)},
        )
        assert revoked_resp.status_code == 403
    finally:
        clear_jwks_cache()
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        await session.close()


class _EchoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str


class _EchoOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    echoed: str


async def test_prod_tool_executor_agent_runner_and_worker_enforce_org_and_membership() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_wp11b_tenants(session)
        sink = InMemoryRuntimeEventSink()
        prod_cfg = _prod_settings()

        reg = ToolRegistry()

        async def _safe_handler(db: Any, args: _EchoInput, ctx: ExecutionContext) -> _EchoOut:
            return _EchoOut(echoed=f"{ctx.organization_id}:{args.value}")

        reg.register(
            ToolSpec(
                name="test.safe_read",
                domain="bookkeeping",
                description="Safe read tool",
                input_schema=_EchoInput,
                output_schema=_EchoOut,
                risk_level=ToolRisk.read,
                read_only=True,
                allowed_roles=frozenset({Role.client, Role.reviewer, Role.admin}),
                allow_system_execution=True,
                handler=_safe_handler,
            )
        )
        reg.register(
            ToolSpec(
                name="test.restricted_write",
                domain="bookkeeping",
                description="No system execution",
                input_schema=_EchoInput,
                output_schema=_EchoOut,
                risk_level=ToolRisk.write,
                read_only=False,
                allowed_roles=frozenset({Role.reviewer, Role.admin}),
                allow_system_execution=False,
                handler=_safe_handler,
            )
        )

        # 1. Reviewer authorized in ORG_A succeeds in prod, denied in ORG_B
        rev_org_a = ExecutionContext.from_auth_context(
            AuthContext(user_id=REVIEWER_1, organization_id=ORG_A, role=Role.reviewer),
            agent_name="bookkeeping",
            allowed_tools=["test.safe_read"],
            settings=prod_cfg,
        )
        ok_res = await execute_tool(
            "test.safe_read",
            {"value": "ok"},
            rev_org_a,
            session=session,
            registry=reg,
            event_sink=sink,
            settings=prod_cfg,
        )
        assert ok_res.status == ToolExecutionStatus.succeeded

        rev_org_b = ExecutionContext.from_auth_context(
            AuthContext(user_id=REVIEWER_1, organization_id=None, role=Role.reviewer),
            organization_id=ORG_B,
            agent_name="bookkeeping",
            allowed_tools=["test.safe_read"],
            settings=prod_cfg,
        )
        denied_res = await execute_tool(
            "test.safe_read",
            {"value": "x"},
            rev_org_b,
            session=session,
            registry=reg,
            event_sink=sink,
            settings=prod_cfg,
        )
        assert denied_res.status == ToolExecutionStatus.denied

        # 2. Task-scoped system execution requires task_id and blocks allow_system_execution=False
        task_id_a = uuid4()
        async with session.begin():
            t_created, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(type=TaskType.monthly_close, idempotency_key="worker-prod-1"),
            )
            task_id_a = t_created.id

        sys_ctx = ExecutionContext.for_system(
            organization_id=ORG_A,
            user_id=CLIENT_A,
            agent_name="tax",
            allowed_tools=["test.safe_read", "test.restricted_write"],
            task_id=task_id_a,
            settings=prod_cfg,
        )
        sys_ok = await execute_tool(
            "test.safe_read",
            {"value": "sys"},
            sys_ctx,
            session=session,
            registry=reg,
            event_sink=sink,
            settings=prod_cfg,
        )
        assert sys_ok.status == ToolExecutionStatus.succeeded

        sys_blocked = await execute_tool(
            "test.restricted_write",
            {"value": "conseq"},
            sys_ctx,
            session=session,
            registry=reg,
            event_sink=sink,
            settings=prod_cfg,
        )
        assert sys_blocked.status == ToolExecutionStatus.denied
        assert sys_blocked.error_code == "SYSTEM_EXECUTION_FORBIDDEN"

        # 3. Runner upgrades auth_mode to cfg.AUTH_MODE="prod" and denies unauthorized staff
        class _RunnerIn(BaseModel):
            model_config = ConfigDict(extra="forbid")
            period: str

        spec = AgentSpec(
            name="bookkeeping",
            domain="bookkeeping",
            description="Test agent",
            system_prompt="Prompt",
            input_schema=_RunnerIn,
            allowed_tools=frozenset({"test.safe_read"}),
            allow_no_tool_completion=True,
        )
        fake_llm = ScriptedFakeModelClient(
            turns=[
                LLMGenerationResult(
                    llm_mode="fake",
                    model_id="fake-agent-model",
                    text=json.dumps(
                        {
                            "status": "completed",
                            "summary": "Done",
                            "confidence": 0.95,
                            "data": {"ok": True},
                        }
                    ),
                )
            ]
        )
        agent_ok = await run_agent(
            spec,
            task_input={"period": "2026-11"},
            execution_context=ExecutionContext(
                organization_id=ORG_A,
                user_id=REVIEWER_1,
                role=Role.reviewer,
                task_id=task_id_a,
                agent_name="bookkeeping",
                allowed_tools=frozenset({"test.safe_read"}),
                auth_mode="dev",  # Runner MUST enforce prod mode from settings
            ),
            session=session,
            tool_registry=reg,
            event_sink=sink,
            model_client=fake_llm,
            settings=prod_cfg,
        )
        assert agent_ok.status == AgentResultStatus.completed

        agent_denied = await run_agent(
            spec,
            task_input={"period": "2026-11"},
            execution_context=ExecutionContext(
                organization_id=ORG_B,
                user_id=REVIEWER_1,
                role=Role.reviewer,
                task_id=task_id_a,
                agent_name="bookkeeping",
                allowed_tools=frozenset({"test.safe_read"}),
                auth_mode="dev",
            ),
            session=session,
            tool_registry=reg,
            event_sink=sink,
            model_client=fake_llm,
            settings=prod_cfg,
        )
        assert agent_denied.status == AgentResultStatus.failed

        # 4. Polling worker executes queued ORG_A client task in AUTH_MODE=prod under ORG_A scope
        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        processed = await run_worker_once(_factory, settings=prod_cfg)
        assert processed is True

        # Revoking CLIENT_A profile causes queued task worker execution in prod to fail closed
        async with session.begin():
            t2, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(type=TaskType.monthly_close, idempotency_key="worker-prod-2"),
            )
            t3, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(type=TaskType.monthly_close, idempotency_key="worker-prod-3"),
            )
            from backend.db.runtime.tables import tasks_table

            await session.execute(
                sa.update(tasks_table)
                .where(tasks_table.c.id == t3.id)
                .values(next_run_at=datetime.now(UTC) + timedelta(seconds=60))
            )
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == CLIENT_A)
                .values(is_active=False)
            )
        processed_revoked = await run_worker_once(_factory, settings=prod_cfg)
        assert processed_revoked is True
        from backend.db.runtime.tasks import get_task_row
        from backend.workflows.execute_task import execute_task

        t2_row = await get_task_row(session, task_id=t2.id, organization_id=ORG_A)
        assert t2_row is not None
        assert t2_row["status"] in ("queued", "failed")
        assert t2_row["error_code"] in ("FORBIDDEN", "WORKER_EXECUTION_ERROR")
        assert "inactive" in str(t2_row["error_message"]).lower()

        with pytest.raises(ForbiddenError):
            await execute_task(
                task_id=t3.id,
                organization_id=ORG_A,
                user_id=CLIENT_A,
                task_type=TaskType.monthly_close,
                message=None,
                document_ids=[],
                session=session,
                settings=prod_cfg,
            )
    finally:
        await session.close()


def test_every_route_handler_enforces_central_organization_resolution() -> None:
    """Static AST audit guaranteeing no domain/runtime route trusts raw org_id."""
    route_files = [
        REPO_ROOT / "backend" / "api" / "routes" / name
        for name in (
            "documents.py",
            "bookkeeping_reports.py",
            "bookkeeping.py",
            "tax.py",
            "reviews.py",
            "tasks.py",
        )
    ]
    allowed_helpers = {
        "resolve_scoped_organization_id",
        "_resolve_verified_org_id",
        "_verified_tx",
        "_resolve_tax_org_and_actor",
        "resolve_verified_report_org_id",
        "_run_verified_review_write",
    }
    for path in route_files:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in tree.body:
            if not isinstance(node, ast.AsyncFunctionDef) or not node.decorator_list:
                continue
            is_route = any(
                isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and isinstance(dec.func.value, ast.Name)
                and dec.func.value.id == "router"
                for dec in node.decorator_list
            )
            if not is_route:
                continue
            seg = ast.get_source_segment(src, node) or ""
            assert any(h in seg for h in allowed_helpers), (
                f"{path.name}:{node.name} does not invoke central org-resolution helper"
            )
            assert "current_user.organization_id" not in seg, (
                f"{path.name}:{node.name} accesses raw current_user.organization_id directly"
            )
