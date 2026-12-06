"""Phase 9.2 Production-Mode Authentication & Membership Security Tests (AUTH_MODE=prod).

Uses synthetic identities, SqliteAsyncSession, and mocked ES256 JWKS / Supabase
HTTP transports. Does not weaken shared fixtures or call external services.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    clear_jwks_cache,
    get_auth_user_verifier,
    get_jwks_cache,
)
from backend.core.config import Settings, get_settings
from backend.db.memberships import (
    create_organization_membership,
    revoke_organization_membership,
    suspend_organization_membership,
)
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole, MembershipStatus
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

SUPABASE_URL = "https://relay-phase9-auth-test.supabase.co"
KID = "phase9-k1"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _generate_ec_keypair(kid: str = KID) -> tuple[ec.EllipticPrivateKey, dict[str, object]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key()
    jwk_dict = jwt.algorithms.ECAlgorithm.to_jwk(pub, as_dict=True)
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "ES256"
    return priv, jwk_dict


def _sign_es256(
    priv: ec.EllipticPrivateKey,
    *,
    sub: UUID,
    email: str,
    kid: str = KID,
    exp_offset_seconds: int = 3600,
    audience: str = "authenticated",
    issuer: str = f"{SUPABASE_URL}/auth/v1",
) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload: dict[str, object] = {
        "sub": str(sub),
        "aud": audience,
        "iss": issuer,
        "iat": now - 10,
        "exp": now + exp_offset_seconds,
        "email": email,
        "role": "authenticated",
        "user_metadata": {"full_name": "Phase9 User"},
        "app_metadata": {"provider": "email"},
    }
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": kid})


def _new_phase9_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
        "20261206000000_sanjeet_reviewer_invitations.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))
    session.conn.execute("ALTER TABLE organization_memberships ADD COLUMN permissions TEXT NULL")
    return session


def _build_prod_client(
    session: SqliteAsyncSession,
    *,
    jwks_handler: object,
) -> TestClient:
    clear_jwks_cache()
    get_jwks_cache().set_transport(httpx.MockTransport(jwks_handler))  # type: ignore[arg-type]

    def _auth_user_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/v1/user"):
            token = req.headers.get("authorization", "").split(" ", 1)[-1]
            claims = jwt.decode(token, options={"verify_signature": False})
            return httpx.Response(
                200,
                json={
                    "id": str(claims["sub"]),
                    "email": claims.get("email"),
                    "email_confirmed_at": "2026-12-06T00:00:00Z",
                },
            )
        return httpx.Response(404)

    get_auth_user_verifier().set_transport(httpx.MockTransport(_auth_user_handler))
    cfg = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_PUBLISHABLE_KEY="test-anon-key",
        SUPABASE_SECRET_KEY="test-secret-key",
        _env_file=None,
    )
    app = create_app(settings=cfg)
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


def _seed_org_and_user(
    session: SqliteAsyncSession,
    *,
    org_id: UUID,
    org_name: str,
    gstin: str,
    user_id: UUID,
    role: str,
    email: str,
    org_col: UUID | None = None,
) -> None:
    now = datetime.now(UTC).isoformat()
    session.conn.execute(
        "INSERT OR IGNORE INTO clients (id, name, gstin, state_code, business_type, "
        "filing_frequency, is_active, created_at, updated_at) "
        "VALUES (?, ?, ?, '27', 'pvt_ltd', 'monthly', 1, ?, ?)",
        (str(org_id), org_name, gstin, now, now),
    )
    session.conn.execute(
        "INSERT OR IGNORE INTO user_profiles (id, organization_id, role, display_name, "
        "email, is_active, created_at, updated_at) VALUES (?, ?, ?, 'User', ?, 1, ?, ?)",
        (str(user_id), str(org_col) if org_col else None, role, email, now, now),
    )
    session.conn.commit()


async def test_prod_auth_valid_client_reviewer_and_dual_role_switching() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase9_session()

    org_a = uuid4()
    org_b = uuid4()
    org_c = uuid4()
    client_a = uuid4()
    reviewer_b = uuid4()
    dual_user = uuid4()

    _seed_org_and_user(
        session,
        org_id=org_a,
        org_name="Org A",
        gstin=_gstin("27AABCP9101H1Z"),
        user_id=client_a,
        role="client",
        email="client-a@p9.test",
        org_col=org_a,
    )
    _seed_org_and_user(
        session,
        org_id=org_b,
        org_name="Org B",
        gstin=_gstin("27AABCP9102H1Z"),
        user_id=reviewer_b,
        role="reviewer",
        email="reviewer-b@p9.test",
    )
    _seed_org_and_user(
        session,
        org_id=org_c,
        org_name="Org C",
        gstin=_gstin("27AABCP9103H1Z"),
        user_id=dual_user,
        role="client",
        email="dual@p9.test",
        org_col=org_a,
    )

    await create_organization_membership(
        session, organization_id=org_a, user_id=client_a, role=BusinessRole.client, is_owner=True
    )
    await create_organization_membership(
        session, organization_id=org_b, user_id=reviewer_b, role=BusinessRole.reviewer
    )
    # Dual-role user: client in Org A, reviewer in Org B
    await create_organization_membership(
        session, organization_id=org_a, user_id=dual_user, role=BusinessRole.client, is_owner=False
    )
    await create_organization_membership(
        session, organization_id=org_b, user_id=dual_user, role=BusinessRole.reviewer
    )

    client = _build_prod_client(
        session,
        jwks_handler=lambda req: (
            httpx.Response(200, json={"keys": [jwk]})
            if req.url.path.endswith("/.well-known/jwks.json")
            else httpx.Response(404)
        ),
    )

    # 1. Valid Client A
    tok_client = _sign_es256(priv, sub=client_a, email="client-a@p9.test")
    resp_client = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_client}"})
    assert resp_client.status_code == 200
    assert resp_client.json()["role"] == "client"
    assert resp_client.json()["organization_id"] == str(org_a)

    # Client cannot access reviewer-only endpoint (403)
    assert (
        client.post(
            f"/api/v1/reviews/{uuid4()}/claim",
            headers={"Authorization": f"Bearer {tok_client}"},
        ).status_code
        == 403
    )

    # 2. Valid Reviewer B (unscoped /auth/me has organization_id=None;
    #    scoped with X-Organization-Id resolves org_b)
    tok_rev = _sign_es256(priv, sub=reviewer_b, email="reviewer-b@p9.test")
    resp_rev = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_rev}"})
    assert resp_rev.status_code == 200
    assert resp_rev.json()["role"] == "reviewer"
    assert resp_rev.json()["organization_id"] is None
    resp_rev_scoped = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_b)},
    )
    assert resp_rev_scoped.status_code == 200
    assert resp_rev_scoped.json()["organization_id"] == str(org_b)
    assert (
        client.get(
            "/api/v1/reviews/queue",
            headers={"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_b)},
        ).status_code
        == 200
    )

    # 3. Dual-role user switches context via X-Organization-Id
    tok_dual = _sign_es256(priv, sub=dual_user, email="dual@p9.test")
    me_a = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tok_dual}", "X-Organization-Id": str(org_a)},
    )
    assert me_a.status_code == 200
    assert me_a.json()["role"] == "client"
    assert me_a.json()["organization_id"] == str(org_a)
    assert (
        client.post(
            f"/api/v1/reviews/{uuid4()}/claim",
            headers={"Authorization": f"Bearer {tok_dual}", "X-Organization-Id": str(org_a)},
        ).status_code
        == 403
    )

    me_b = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tok_dual}", "X-Organization-Id": str(org_b)},
    )
    assert me_b.status_code == 200
    assert me_b.json()["role"] == "reviewer"
    assert me_b.json()["organization_id"] == str(org_b)
    assert (
        client.get(
            "/api/v1/reviews/queue",
            headers={"Authorization": f"Bearer {tok_dual}", "X-Organization-Id": str(org_b)},
        ).status_code
        == 200
    )
    # Reviewer role in Org B passes require_reviewer (404 for unknown review_id, not 403)
    assert (
        client.post(
            f"/api/v1/reviews/{uuid4()}/claim",
            headers={"Authorization": f"Bearer {tok_dual}", "X-Organization-Id": str(org_b)},
        ).status_code
        == 404
    )

    # 4. Unauthorized org override via X-Organization-Id or query param fails
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {tok_dual}", "X-Organization-Id": str(org_c)},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/bookkeeping/periods?organization_id={org_c}",
            headers={"Authorization": f"Bearer {tok_client}"},
        ).status_code
        == 403
    )


async def test_prod_auth_rejects_missing_invalid_expired_jwt_and_x_dev_role() -> None:
    priv, jwk = _generate_ec_keypair()
    other_priv, _other_jwk = _generate_ec_keypair(kid=KID)
    session = _new_phase9_session()
    org_a = uuid4()
    user_a = uuid4()
    _seed_org_and_user(
        session,
        org_id=org_a,
        org_name="Org Auth",
        gstin=_gstin("27AABCP9201H1Z"),
        user_id=user_a,
        role="client",
        email="user-a@p9.test",
        org_col=org_a,
    )
    await create_organization_membership(
        session, organization_id=org_a, user_id=user_a, role=BusinessRole.client, is_owner=True
    )

    client = _build_prod_client(
        session,
        jwks_handler=lambda req: (
            httpx.Response(200, json={"keys": [jwk]})
            if req.url.path.endswith("/.well-known/jwks.json")
            else httpx.Response(404)
        ),
    )

    # Missing auth -> 401
    assert client.get("/api/v1/auth/me").status_code == 401

    # Malformed token -> 401
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": "Bearer not-a-jwt"}).status_code
        == 401
    )

    # Wrong signature -> 401
    bad_sig = _sign_es256(other_priv, sub=user_a, email="user-a@p9.test")
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_sig}"}).status_code
        == 401
    )

    # Expired token -> 401
    expired = _sign_es256(priv, sub=user_a, email="user-a@p9.test", exp_offset_seconds=-120)
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code
        == 401
    )

    # Wrong issuer -> 401
    bad_iss = _sign_es256(
        priv, sub=user_a, email="user-a@p9.test", issuer="https://evil.example.com/auth/v1"
    )
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_iss}"}).status_code
        == 401
    )

    # X-Dev-Role rejected even with valid JWT -> 403
    valid_tok = _sign_es256(priv, sub=user_a, email="user-a@p9.test")
    dev_header_resp = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {valid_tok}", "X-Dev-Role": "reviewer"},
    )
    assert dev_header_resp.status_code == 403


async def test_prod_auth_handles_unavailable_or_invalid_jwks_safely() -> None:
    priv, _jwk = _generate_ec_keypair()
    session = _new_phase9_session()
    user_a = uuid4()
    tok = _sign_es256(priv, sub=user_a, email="jwks@p9.test")

    # 1. Unavailable JWKS (HTTP 503) -> 503 / 401, never 200 or 500
    client_503 = _build_prod_client(
        session,
        jwks_handler=lambda _req: httpx.Response(503, json={"error": "unavailable"}),
    )
    r503 = client_503.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
    assert r503.status_code in (401, 503)

    # 2. Invalid JWKS payload (no keys / malformed) -> 401 / 503
    client_bad_jwks = _build_prod_client(
        session,
        jwks_handler=lambda _req: httpx.Response(200, json={"keys": []}),
    )
    r_bad = client_bad_jwks.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
    assert r_bad.status_code in (401, 503)


async def test_prod_auth_rejects_missing_suspended_and_revoked_memberships() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase9_session()
    org_a = uuid4()
    no_mem_user = uuid4()
    rev_user = uuid4()
    admin_actor = uuid4()

    _seed_org_and_user(
        session,
        org_id=org_a,
        org_name="Org Mem",
        gstin=_gstin("27AABCP9301H1Z"),
        user_id=no_mem_user,
        role="reviewer",
        email="nomem@p9.test",
    )
    _seed_org_and_user(
        session,
        org_id=org_a,
        org_name="Org Mem",
        gstin=_gstin("27AABCP9301H1Z"),
        user_id=rev_user,
        role="reviewer",
        email="revmem@p9.test",
    )
    _seed_org_and_user(
        session,
        org_id=org_a,
        org_name="Org Mem",
        gstin=_gstin("27AABCP9301H1Z"),
        user_id=admin_actor,
        role="client",
        email="owner@p9.test",
        org_col=org_a,
    )

    await create_organization_membership(
        session, organization_id=org_a, user_id=rev_user, role=BusinessRole.reviewer
    )

    client = _build_prod_client(
        session,
        jwks_handler=lambda req: (
            httpx.Response(200, json={"keys": [jwk]})
            if req.url.path.endswith("/.well-known/jwks.json")
            else httpx.Response(404)
        ),
    )

    # 1. Missing membership cannot access org-scoped endpoints
    tok_nomem = _sign_es256(priv, sub=no_mem_user, email="nomem@p9.test")
    assert (
        client.get(
            "/api/v1/reviews/queue",
            headers={"Authorization": f"Bearer {tok_nomem}", "X-Organization-Id": str(org_a)},
        ).status_code
        == 403
    )

    # 2. Active reviewer works initially
    tok_rev = _sign_es256(priv, sub=rev_user, email="revmem@p9.test")
    assert (
        client.get(
            "/api/v1/reviews/queue",
            headers={"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_a)},
        ).status_code
        == 200
    )

    # 3. Suspend membership -> rejected (403)
    suspended = await suspend_organization_membership(
        session, organization_id=org_a, target_user_id=rev_user
    )
    assert suspended.status == MembershipStatus.suspended
    assert (
        client.get(
            "/api/v1/reviews/queue",
            headers={"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_a)},
        ).status_code
        == 403
    )

    # 4. Revoke membership -> rejected (403)
    revoked = await revoke_organization_membership(
        session, organization_id=org_a, target_user_id=rev_user
    )
    assert revoked.status == MembershipStatus.revoked
    assert (
        client.get(
            "/api/v1/reviews/queue",
            headers={"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_a)},
        ).status_code
        == 403
    )
