"""Phase 2 tests for auth state model, email verification, sync-profile, and onboarding."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Depends
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    AuthContext,
    clear_jwks_cache,
    get_auth_user_verifier,
    get_jwks_cache,
    require_verified_email,
)
from backend.core.config import Settings, get_settings
from backend.db.memberships import create_organization_membership
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import AccountAuthState, BusinessRole, WorkspaceType
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

SUPABASE_URL = "https://relay-phase2-test.supabase.co"
KID = "phase2-k1"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _generate_ec_keypair() -> tuple[ec.EllipticPrivateKey, dict[str, object]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key()
    jwk_dict = jwt.algorithms.ECAlgorithm.to_jwk(pub, as_dict=True)
    jwk_dict["kid"] = KID
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "ES256"
    return priv, jwk_dict


def _sign_es256(
    priv: ec.EllipticPrivateKey,
    *,
    sub: UUID,
    email: str,
    full_name: str | None = "Phase2 User",
    user_metadata_override: dict[str, object] | None = None,
    exp_offset_seconds: int = 3600,
) -> str:
    """Sign a realistic standard Supabase access-token JWT (without email_verified claim)."""
    now = int(datetime.now(UTC).timestamp())
    user_meta: dict[str, object] = {"full_name": full_name} if full_name else {}
    if user_metadata_override:
        user_meta.update(user_metadata_override)
    payload: dict[str, object] = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 5,
        "exp": now + exp_offset_seconds,
        "email": email,
        "role": "authenticated",
        "aal": "aal1",
        "user_metadata": user_meta,
        "app_metadata": {"provider": "email"},
    }
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _new_phase2_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))
    return session


def _build_prod_client(
    session: SqliteAsyncSession,
    *,
    jwk: dict[str, object],
    unverified_subs: set[UUID] | None = None,
    auth_user_handler: object | None = None,
) -> TestClient:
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
    unverified = unverified_subs or set()

    def _default_auth_user_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/v1/user"):
            token = req.headers.get("authorization", "").split(" ", 1)[-1]
            claims = jwt.decode(token, options={"verify_signature": False})
            sub_uuid = UUID(str(claims["sub"]))
            return httpx.Response(
                200,
                json={
                    "id": str(sub_uuid),
                    "email": claims.get("email"),
                    "email_confirmed_at": None
                    if sub_uuid in unverified
                    else "2026-12-05T00:00:00Z",
                },
            )
        return httpx.Response(404)

    get_auth_user_verifier().set_transport(
        httpx.MockTransport(auth_user_handler or _default_auth_user_handler)  # type: ignore[arg-type]
    )
    cfg = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_PUBLISHABLE_KEY="test-anon-key",
        SUPABASE_SECRET_KEY="test-secret-key",
        _env_file=None,
    )
    app = create_app(settings=cfg)

    @app.get("/api/v1/_test/verified-only")
    async def _verified_only(ctx: AuthContext = Depends(require_verified_email)) -> dict[str, str]:
        return {"user_id": str(ctx.user_id)}

    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


async def test_unverified_email_blocked_from_onboarding_and_verified_routes() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase2_session()
    user_id = uuid4()
    org_id = uuid4()
    now = datetime.now(UTC).isoformat()
    try:
        session.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, owner_user_id, created_at, updated_at) "
            "VALUES (?, 'Org A', ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?, ?)",
            (str(org_id), _gstin("29AABCP2001A1Z"), str(user_id), now, now),
        )
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
            "created_at, updated_at) "
            "VALUES (?, ?, 'client', 'Unverified User', 'u@test.in', 1, ?, ?)",
            (str(user_id), str(org_id), now, now),
        )
        await create_organization_membership(
            session,
            user_id=user_id,
            organization_id=org_id,
            role=BusinessRole.client,
            is_owner=True,
        )
        await session.commit()

        unreg_id = uuid4()
        tok_unverified_unreg = _sign_es256(priv, sub=unreg_id, email="new@test.in")
        tok_unverified_client = _sign_es256(priv, sub=user_id, email="u@test.in")

        with _build_prod_client(session, jwk=jwk, unverified_subs={unreg_id, user_id}) as tc:
            # 1. Unverified unregistered user: status returns can_register=False; draft/submit 403
            st = tc.get(
                "/api/v1/onboarding/status",
                headers={"Authorization": f"Bearer {tok_unverified_unreg}"},
            )
            assert st.status_code == 200
            assert st.json()["can_register"] is False
            assert st.json()["email_verified"] is False

            draft = tc.put(
                "/api/v1/onboarding/draft",
                headers={"Authorization": f"Bearer {tok_unverified_unreg}"},
                json={"owner_full_name": "Unverified"},
            )
            assert draft.status_code == 403

            # 2. Unverified existing user: /auth/me reports account_state=email_unverified;
            # require_verified_email rejects with 403
            me = tc.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {tok_unverified_client}"},
            )
            assert me.status_code == 200
            assert me.json()["email_verified"] is False
            assert me.json()["account_state"] == AccountAuthState.email_unverified.value

            ver_route = tc.get(
                "/api/v1/_test/verified-only",
                headers={"Authorization": f"Bearer {tok_unverified_client}"},
            )
            assert ver_route.status_code == 403
    finally:
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()


async def test_reviewer_only_and_dual_role_auth_me_and_onboarding_blocking() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase2_session()
    org_a = uuid4()
    org_b = uuid4()
    dual_user = uuid4()
    rev_only_no_org = uuid4()
    now = datetime.now(UTC).isoformat()
    try:
        session.conn.executemany(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, owner_user_id, created_at, updated_at) "
            "VALUES (?, ?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?, ?)",
            [
                (str(org_a), "Org A", _gstin("29AABCP2002A1Z"), str(dual_user), now, now),
                (str(org_b), "Org B", _gstin("29AABCP2003B1Z"), None, now, now),
            ],
        )
        session.conn.executemany(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
            [
                (str(dual_user), str(org_a), "client", "Dual User", "dual@test.in", now, now),
                (
                    str(rev_only_no_org),
                    None,
                    "reviewer",
                    "Unassigned Rev",
                    "rev0@test.in",
                    now,
                    now,
                ),
            ],
        )
        await create_organization_membership(
            session,
            user_id=dual_user,
            organization_id=org_a,
            role=BusinessRole.client,
            is_owner=True,
        )
        await create_organization_membership(
            session,
            user_id=dual_user,
            organization_id=org_b,
            role=BusinessRole.reviewer,
            is_owner=False,
        )
        await session.commit()

        tok_dual = _sign_es256(priv, sub=dual_user, email="dual@test.in")
        tok_rev0 = _sign_es256(priv, sub=rev_only_no_org, email="rev0@test.in")

        with _build_prod_client(session, jwk=jwk) as tc:
            # Dual-role user sees both workspaces and both authorized orgs
            me_dual = tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_dual}"})
            assert me_dual.status_code == 200
            body_dual = me_dual.json()
            assert body_dual["account_state"] == AccountAuthState.dual_role.value
            assert body_dual["available_workspaces"] == [
                WorkspaceType.my_business.value,
                WorkspaceType.review_work.value,
            ]
            assert body_dual["is_owner"] is True
            assert {o["id"] for o in body_dual["authorized_organizations"]} == {
                str(org_a),
                str(org_b),
            }

            # Reviewer-only user with no active memberships gets no_active_membership
            # and is blocked from Client onboarding
            me_rev0 = tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_rev0}"})
            assert me_rev0.status_code == 200
            assert me_rev0.json()["account_state"] == AccountAuthState.no_active_membership.value
            assert me_rev0.json()["available_workspaces"] == []

            ob_rev0 = tc.get(
                "/api/v1/onboarding/status",
                headers={"Authorization": f"Bearer {tok_rev0}"},
            )
            assert ob_rev0.status_code == 200
            assert ob_rev0.json()["can_register"] is False
            assert ob_rev0.json()["lifecycle_state"] == "inactive_or_blocked"
    finally:
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()


async def test_sync_profile_preserves_display_name_and_updates_verified_email_only() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase2_session()
    user_id = uuid4()
    org_id = uuid4()
    now = datetime.now(UTC).isoformat()
    try:
        session.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, owner_user_id, created_at, updated_at) "
            "VALUES (?, 'Org Sync', ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?, ?)",
            (str(org_id), _gstin("29AABCP2004A1Z"), str(user_id), now, now),
        )
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
            "created_at, updated_at) "
            "VALUES (?, ?, 'client', 'Existing Name', 'old@test.in', 1, ?, ?)",
            (str(user_id), str(org_id), now, now),
        )

        tok_unverified = _sign_es256(
            priv,
            sub=user_id,
            email="spoof@test.in",
            full_name="Untrusted Name",
            user_metadata_override={"email_verified": True},
        )
        tok_verified = _sign_es256(
            priv,
            sub=user_id,
            email="verified.new@test.in",
            full_name="New Metadata Name",
        )

        # First call: Auth user has email_confirmed_at = None (even with spoofed user_metadata)
        with _build_prod_client(session, jwk=jwk, unverified_subs={user_id}) as tc:
            r1 = tc.post(
                "/api/v1/auth/sync-profile",
                headers={"Authorization": f"Bearer {tok_unverified}"},
            )
            assert r1.status_code == 200
            assert r1.json()["updated"] is False
            assert r1.json()["account_state"] == AccountAuthState.email_unverified.value

        # Second call: Auth user has email_confirmed_at set -> verified
        with _build_prod_client(session, jwk=jwk) as tc:
            r2 = tc.post(
                "/api/v1/auth/sync-profile",
                headers={"Authorization": f"Bearer {tok_verified}"},
            )
            assert r2.status_code == 200
            assert r2.json()["updated"] is True
            assert r2.json()["email"] == "verified.new@test.in"
            # Existing display_name must NOT be overwritten by JWT metadata
            assert r2.json()["display_name"] == "Existing Name"
    finally:
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()


async def test_phase2_realistic_supabase_jwt_auth_user_lookup_and_fail_closed_cases() -> None:
    """Standard Supabase JWTs (no email_verified claim) use /auth/v1/user & fail closed."""
    priv, jwk = _generate_ec_keypair()
    session = _new_phase2_session()
    user_id = uuid4()
    org_id = uuid4()
    now = datetime.now(UTC).isoformat()

    try:
        session.conn.execute(
            "INSERT INTO clients (id, name, state_code, business_type, filing_frequency, "
            "is_active, created_at, updated_at) VALUES (?, 'Realistic JWT Org', '29', 'pvt_ltd', "
            "'monthly', 1, ?, ?)",
            (str(org_id), now, now),
        )
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
            "created_at, updated_at) VALUES (?, ?, 'client', 'Real User', 'real@test.in', 1, ?, ?)",
            (str(user_id), str(org_id), now, now),
        )
        await create_organization_membership(
            session,
            user_id=user_id,
            organization_id=org_id,
            role=BusinessRole.client,
            is_owner=True,
        )
        await session.commit()

        # Standard Supabase JWT with NO email_verified claim, even with spoofed user_metadata
        std_token = _sign_es256(
            priv,
            sub=user_id,
            email="real@test.in",
            user_metadata_override={"email_verified": True},
        )
        claims = jwt.decode(std_token, options={"verify_signature": False})
        assert "email_verified" not in claims

        # 1. Verified Auth user (email_confirmed_at set) succeeds
        with _build_prod_client(session, jwk=jwk) as tc:
            me = tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {std_token}"})
            assert me.status_code == 200
            assert me.json()["email_verified"] is True
            assert me.json()["account_state"] == AccountAuthState.active_client.value
            v = tc.get(
                "/api/v1/_test/verified-only",
                headers={"Authorization": f"Bearer {std_token}"},
            )
            assert v.status_code == 200

        # 2. Unverified Auth user (email_confirmed_at=None) fails closed despite user_metadata
        with _build_prod_client(session, jwk=jwk, unverified_subs={user_id}) as tc:
            me_unv = tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {std_token}"})
            assert me_unv.status_code == 200
            assert me_unv.json()["email_verified"] is False
            assert me_unv.json()["account_state"] == AccountAuthState.email_unverified.value
            v_unv = tc.get(
                "/api/v1/_test/verified-only",
                headers={"Authorization": f"Bearer {std_token}"},
            )
            assert v_unv.status_code == 403

        # 3. Missing Auth user (404 from /auth/v1/user) fails closed (401)
        with _build_prod_client(
            session,
            jwk=jwk,
            auth_user_handler=lambda req: httpx.Response(404, json={"msg": "User not found"}),
        ) as tc:
            assert (
                tc.get(
                    "/api/v1/auth/me", headers={"Authorization": f"Bearer {std_token}"}
                ).status_code
                == 401
            )
            assert (
                tc.get(
                    "/api/v1/onboarding/status", headers={"Authorization": f"Bearer {std_token}"}
                ).status_code
                == 401
            )

        # 4. Auth service unavailable (503 or network error) fails closed (503)
        with _build_prod_client(
            session,
            jwk=jwk,
            auth_user_handler=lambda req: httpx.Response(503, json={"error": "down"}),
        ) as tc:
            assert (
                tc.get(
                    "/api/v1/auth/me", headers={"Authorization": f"Bearer {std_token}"}
                ).status_code
                == 503
            )
            assert (
                tc.get(
                    "/api/v1/_test/verified-only",
                    headers={"Authorization": f"Bearer {std_token}"},
                ).status_code
                == 503
            )

        def _raise_connect_error(req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("auth service unreachable", request=req)

        with _build_prod_client(session, jwk=jwk, auth_user_handler=_raise_connect_error) as tc:
            assert (
                tc.post(
                    "/api/v1/auth/sync-profile",
                    headers={"Authorization": f"Bearer {std_token}"},
                ).status_code
                == 503
            )

        # 5. Expired or invalid JWT fails closed (401)
        expired_tok = _sign_es256(priv, sub=user_id, email="real@test.in", exp_offset_seconds=-60)
        with _build_prod_client(session, jwk=jwk) as tc:
            assert (
                tc.get(
                    "/api/v1/auth/me", headers={"Authorization": f"Bearer {expired_tok}"}
                ).status_code
                == 401
            )
            assert (
                tc.get(
                    "/api/v1/auth/me", headers={"Authorization": "Bearer invalid.jwt.token"}
                ).status_code
                == 401
            )

        # 6. AUTH_MODE=dev bypasses Supabase Auth lookup cleanly in local dev
        dev_cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
        dev_app = create_app(settings=dev_cfg)
        dev_app.dependency_overrides[get_settings] = lambda: dev_cfg
        with TestClient(dev_app) as dev_tc:
            dev_me = dev_tc.get("/api/v1/auth/me")
            assert dev_me.status_code == 200
            assert dev_me.json()["email_verified"] is True
    finally:
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()
