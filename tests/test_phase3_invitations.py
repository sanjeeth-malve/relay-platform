"""Phase 3 tests for Secure Reviewer Invitation System (auth, tokens, identity, lifecycle)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    clear_jwks_cache,
    get_auth_user_verifier,
    get_jwks_cache,
)
from backend.core.config import Settings, get_settings
from backend.db.invitations import hash_invitation_token
from backend.db.memberships import (
    create_organization_membership,
    list_user_memberships,
    revoke_organization_membership,
)
from backend.db.session import get_db_session
from backend.integrations.invitation_delivery import (
    FakeInvitationDeliveryAdapter,
    NotConfiguredInvitationDeliveryAdapter,
    set_invitation_delivery_adapter,
)
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.invitation import InvitationDeliveryStatus, InvitationStatus
from backend.schemas.membership import BusinessRole, MembershipStatus
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

SUPABASE_URL = "https://relay-phase3-test.supabase.co"
KID = "phase3-k1"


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
    full_name: str | None = "Phase3 User",
    user_metadata_override: dict[str, object] | None = None,
) -> str:
    now = int(datetime.now(UTC).timestamp())
    user_meta: dict[str, object] = {"full_name": full_name} if full_name else {}
    if user_metadata_override:
        user_meta.update(user_metadata_override)
    payload: dict[str, object] = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 5,
        "exp": now + 3600,
        "email": email,
        "role": "authenticated",
        "user_metadata": user_meta,
        "app_metadata": {"provider": "email"},
    }
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _new_phase3_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
        "20261206000000_sanjeet_reviewer_invitations.sql",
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
                    else "2026-12-06T00:00:00Z",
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
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


async def test_phase3_authorization_token_security_and_lifecycle(
    caplog: pytest.LogCaptureFixture,
) -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase3_session()
    fake_delivery = FakeInvitationDeliveryAdapter()
    set_invitation_delivery_adapter(fake_delivery)

    org_a = uuid4()
    org_b = uuid4()
    owner_a = uuid4()
    non_owner_a = uuid4()
    rev_a = uuid4()
    owner_b = uuid4()
    invitee_uid = uuid4()
    other_uid = uuid4()
    now = datetime.now(UTC).isoformat()

    try:
        session.conn.executemany(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, owner_user_id, created_at, updated_at) "
            "VALUES (?, ?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?, ?)",
            [
                (str(org_a), "Alpha Traders", _gstin("29AABCP3001A1Z"), str(owner_a), now, now),
                (str(org_b), "Beta Foods", _gstin("29AABCP3002B1Z"), str(owner_b), now, now),
            ],
        )
        session.conn.executemany(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
            [
                (str(owner_a), str(org_a), "client", "Owner A", "ownera@alpha.in", now, now),
                (str(non_owner_a), str(org_a), "client", "Member A", "mema@alpha.in", now, now),
                (str(rev_a), None, "reviewer", "Rev A", "reva@alpha.in", now, now),
                (str(owner_b), str(org_b), "client", "Owner B", "ownerb@beta.in", now, now),
            ],
        )
        await create_organization_membership(
            session, user_id=owner_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
        )
        await create_organization_membership(
            session,
            user_id=non_owner_a,
            organization_id=org_a,
            role=BusinessRole.client,
            is_owner=False,
        )
        await create_organization_membership(
            session, user_id=rev_a, organization_id=org_a, role=BusinessRole.reviewer
        )
        await create_organization_membership(
            session, user_id=owner_b, organization_id=org_b, role=BusinessRole.client, is_owner=True
        )
        await session.commit()

        tok_owner_a = _sign_es256(priv, sub=owner_a, email="ownera@alpha.in")
        tok_non_owner_a = _sign_es256(priv, sub=non_owner_a, email="mema@alpha.in")
        tok_rev_a = _sign_es256(priv, sub=rev_a, email="reva@alpha.in")
        tok_owner_b = _sign_es256(priv, sub=owner_b, email="ownerb@beta.in")
        tok_invitee = _sign_es256(priv, sub=invitee_uid, email="ca.new@firm.in", full_name="New CA")

        caplog.set_level(logging.DEBUG)
        with _build_prod_client(
            session,
            jwk=jwk,
            unverified_subs={other_uid},
        ) as tc:
            # 1. Unauthenticated, non-owner Client, Reviewer rejected
            assert tc.post("/api/v1/invitations", json={"email": "x@y.in"}).status_code == 401
            assert (
                tc.post(
                    "/api/v1/invitations",
                    headers={"Authorization": f"Bearer {tok_non_owner_a}"},
                    json={"email": "x@y.in"},
                ).status_code
                == 403
            )
            assert (
                tc.post(
                    "/api/v1/invitations",
                    headers={
                        "Authorization": f"Bearer {tok_rev_a}",
                        "X-Organization-Id": str(org_a),
                    },
                    json={"email": "x@y.in"},
                ).status_code
                == 403
            )
            # Extra forbidden payload fields rejected
            assert (
                tc.post(
                    "/api/v1/invitations",
                    headers={"Authorization": f"Bearer {tok_owner_a}"},
                    json={"email": "x@y.in", "role": "client", "organization_id": str(org_b)},
                ).status_code
                == 422
            )
            # Self-invite & existing active reviewer & same-org client rejected
            assert (
                tc.post(
                    "/api/v1/invitations",
                    headers={"Authorization": f"Bearer {tok_owner_a}"},
                    json={"email": "OwnerA@alpha.in"},
                ).status_code
                == 409
            )
            assert (
                tc.post(
                    "/api/v1/invitations",
                    headers={"Authorization": f"Bearer {tok_owner_a}"},
                    json={"email": "reva@alpha.in"},
                ).status_code
                == 409
            )
            assert (
                tc.post(
                    "/api/v1/invitations",
                    headers={"Authorization": f"Bearer {tok_owner_a}"},
                    json={"email": "mema@alpha.in"},
                ).status_code
                == 409
            )

            # 2. Owner A creates invitation -> raw token never in response or DB or logs
            create_res = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
                json={"email": "  CA.New@Firm.IN "},
            )
            assert create_res.status_code == 200
            inv_body = create_res.json()
            inv_id = inv_body["id"]
            assert inv_body["invited_email"] == "ca.new@firm.in"
            assert inv_body["invited_role"] == "reviewer"
            assert inv_body["status"] == InvitationStatus.pending.value
            assert inv_body["delivery_status"] == InvitationDeliveryStatus.sent.value
            assert "token" not in inv_body
            assert "token_hash" not in inv_body

            assert len(fake_delivery.deliveries) == 1
            raw_token_1 = fake_delivery.deliveries[0].raw_token
            assert len(raw_token_1) >= 40
            assert raw_token_1 not in create_res.text

            # DB stores only hash
            db_row = session.conn.execute(
                "SELECT token_hash FROM organization_invitations WHERE id = ?", (inv_id,)
            ).fetchone()
            assert db_row is not None
            assert db_row[0] == hash_invitation_token(raw_token_1)
            assert db_row[0] != raw_token_1

            # Duplicate pending invitation rejected
            assert (
                tc.post(
                    "/api/v1/invitations",
                    headers={"Authorization": f"Bearer {tok_owner_a}"},
                    json={"email": "ca.new@firm.in"},
                ).status_code
                == 409
            )

            # Cross-org Owner B cannot list/resend/cancel Owner A's invitation
            assert (
                tc.post(
                    f"/api/v1/invitations/{inv_id}/cancel",
                    headers={"Authorization": f"Bearer {tok_owner_b}"},
                ).status_code
                == 404
            )
            assert (
                tc.post(
                    f"/api/v1/invitations/{inv_id}/resend",
                    headers={"Authorization": f"Bearer {tok_owner_b}"},
                ).status_code
                == 404
            )

            # 3. Resend rotates token and invalidates old token
            resend_res = tc.post(
                f"/api/v1/invitations/{inv_id}/resend",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
            )
            assert resend_res.status_code == 200
            assert len(fake_delivery.deliveries) == 2
            raw_token_2 = fake_delivery.deliveries[1].raw_token
            assert raw_token_2 != raw_token_1
            assert raw_token_2 not in resend_res.text

            # Old token rejected on inspect & accept
            assert (
                tc.post("/api/v1/invitations/inspect", json={"token": raw_token_1}).status_code
                == 404
            )
            assert (
                tc.post(
                    "/api/v1/invitations/accept",
                    headers={"Authorization": f"Bearer {tok_invitee}"},
                    json={"token": raw_token_1},
                ).status_code
                == 404
            )

            # 4. Inspect valid token returns masked non-disclosing preview
            insp = tc.post("/api/v1/invitations/inspect", json={"token": raw_token_2})
            assert insp.status_code == 200
            insp_json = insp.json()
            assert insp_json["organization_name"] == "Alpha Traders"
            assert insp_json["invited_email_masked"] == "c***@firm.in"
            assert "ca.new@firm.in" not in insp.text
            assert str(org_a) not in insp.text

            # 5. Wrong email / unverified user cannot accept
            tok_wrong_email = _sign_es256(priv, sub=uuid4(), email="someone@else.in")
            assert (
                tc.post(
                    "/api/v1/invitations/accept",
                    headers={"Authorization": f"Bearer {tok_wrong_email}"},
                    json={"token": raw_token_2},
                ).status_code
                == 403
            )
            tok_spoof_unverified = _sign_es256(
                priv,
                sub=other_uid,
                email="ca.new@firm.in",
                user_metadata_override={"email_verified": True},
            )
            assert (
                tc.post(
                    "/api/v1/invitations/accept",
                    headers={"Authorization": f"Bearer {tok_spoof_unverified}"},
                    json={"token": raw_token_2},
                ).status_code
                == 403
            )

            # 6. Intended verified recipient accepts -> Reviewer membership created & idempotent
            acc = tc.post(
                "/api/v1/invitations/accept",
                headers={"Authorization": f"Bearer {tok_invitee}"},
                json={"token": raw_token_2},
            )
            assert acc.status_code == 200
            acc_json = acc.json()
            assert acc_json["invitation"]["status"] == InvitationStatus.accepted.value
            assert acc_json["membership"]["role"] == BusinessRole.reviewer.value
            assert acc_json["membership"]["organization_id"] == str(org_a)
            assert acc_json["membership"]["is_owner"] is False
            assert acc_json["idempotent_replay"] is False

            # Idempotent replay by same user returns 200 idempotent_replay=True
            acc_replay = tc.post(
                "/api/v1/invitations/accept",
                headers={"Authorization": f"Bearer {tok_invitee}"},
                json={"token": raw_token_2},
            )
            assert acc_replay.status_code == 200
            assert acc_replay.json()["idempotent_replay"] is True

            # Different verified user with same email cannot hijack already-accepted token
            tok_hijack = _sign_es256(priv, sub=uuid4(), email="ca.new@firm.in")
            assert (
                tc.post(
                    "/api/v1/invitations/accept",
                    headers={"Authorization": f"Bearer {tok_hijack}"},
                    json={"token": raw_token_2},
                ).status_code
                == 409
            )

            # Cancel of already accepted invitation fails with 409
            assert (
                tc.post(
                    f"/api/v1/invitations/{inv_id}/cancel",
                    headers={"Authorization": f"Bearer {tok_owner_a}"},
                ).status_code
                == 409
            )

            # Logs must never contain raw tokens
            all_logs = "\n".join(r.getMessage() for r in caplog.records)
            assert raw_token_1 not in all_logs
            assert raw_token_2 not in all_logs
    finally:
        set_invitation_delivery_adapter(None)
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()


async def test_phase3_dual_role_preservation_cancel_expiry_and_revoked_reinvite() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase3_session()
    fake_delivery = FakeInvitationDeliveryAdapter()
    set_invitation_delivery_adapter(fake_delivery)

    org_a = uuid4()
    org_b = uuid4()
    owner_a = uuid4()
    owner_b = uuid4()
    now = datetime.now(UTC)

    try:
        session.conn.executemany(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, owner_user_id, created_at, updated_at) "
            "VALUES (?, ?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?, ?)",
            [
                (
                    str(org_a),
                    "Org A",
                    _gstin("29AABCP3003A1Z"),
                    str(owner_a),
                    now.isoformat(),
                    now.isoformat(),
                ),
                (
                    str(org_b),
                    "Org B",
                    _gstin("29AABCP3004B1Z"),
                    str(owner_b),
                    now.isoformat(),
                    now.isoformat(),
                ),
            ],
        )
        session.conn.executemany(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
            "created_at, updated_at) VALUES (?, ?, 'client', ?, ?, 1, ?, ?)",
            [
                (
                    str(owner_a),
                    str(org_a),
                    "Owner A",
                    "ownera@a.in",
                    now.isoformat(),
                    now.isoformat(),
                ),
                (
                    str(owner_b),
                    str(org_b),
                    "Owner B",
                    "ownerb@b.in",
                    now.isoformat(),
                    now.isoformat(),
                ),
            ],
        )
        await create_organization_membership(
            session, user_id=owner_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
        )
        await create_organization_membership(
            session, user_id=owner_b, organization_id=org_b, role=BusinessRole.client, is_owner=True
        )
        await session.commit()

        tok_owner_a = _sign_es256(priv, sub=owner_a, email="ownera@a.in")
        tok_owner_b = _sign_es256(priv, sub=owner_b, email="ownerb@b.in")

        with _build_prod_client(session, jwk=jwk) as tc:
            # 1. Owner A invites Owner B (Client of Org B) -> preserves Org B ownership!
            res = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
                json={"email": "ownerb@b.in"},
            )
            assert res.status_code == 200
            tok_dual = fake_delivery.deliveries[0].raw_token
            acc = tc.post(
                "/api/v1/invitations/accept",
                headers={"Authorization": f"Bearer {tok_owner_b}"},
                json={"token": tok_dual},
            )
            assert acc.status_code == 200
            mems = await list_user_memberships(session, user_id=owner_b)
            assert mems.client_membership is not None
            assert mems.client_membership.organization_id == org_b
            assert mems.client_membership.is_owner is True
            assert [m.organization_id for m in mems.reviewer_memberships] == [org_a]

            # 2. Revoke Reviewer membership, then re-invite -> keeps revoked history
            await revoke_organization_membership(
                session, organization_id=org_a, target_user_id=owner_b
            )
            await session.commit()
            res2 = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
                json={"email": "ownerb@b.in"},
            )
            assert res2.status_code == 200
            tok_reinvite = fake_delivery.deliveries[1].raw_token
            acc2 = tc.post(
                "/api/v1/invitations/accept",
                headers={"Authorization": f"Bearer {tok_owner_b}"},
                json={"token": tok_reinvite},
            )
            assert acc2.status_code == 200
            hist = await list_user_memberships(session, user_id=owner_b, include_inactive=True)
            org_a_rows = [m for m in hist.memberships if m.organization_id == org_a]
            assert len(org_a_rows) == 2
            assert {m.status for m in org_a_rows} == {
                MembershipStatus.revoked,
                MembershipStatus.active,
            }

            # 3. Cancel immediately invalidates token; idempotent cancel
            res_c = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
                json={"email": "cancelme@firm.in"},
            )
            assert res_c.status_code == 200
            cancel_id = res_c.json()["id"]
            cancel_tok = fake_delivery.deliveries[2].raw_token
            assert (
                tc.post(
                    f"/api/v1/invitations/{cancel_id}/cancel",
                    headers={"Authorization": f"Bearer {tok_owner_a}"},
                ).status_code
                == 200
            )
            assert (
                tc.post(
                    f"/api/v1/invitations/{cancel_id}/cancel",
                    headers={"Authorization": f"Bearer {tok_owner_a}"},
                ).status_code
                == 200
            )
            tok_cancel = _sign_es256(priv, sub=uuid4(), email="cancelme@firm.in")
            assert (
                tc.post(
                    "/api/v1/invitations/accept",
                    headers={"Authorization": f"Bearer {tok_cancel}"},
                    json={"token": cancel_tok},
                ).status_code
                == 409
            )

            # 4. Expired invitation is rejected
            res_exp = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
                json={"email": "expired@firm.in"},
            )
            exp_id = res_exp.json()["id"]
            exp_tok = fake_delivery.deliveries[3].raw_token
            created_past = (now - timedelta(hours=2)).isoformat()
            past = (now - timedelta(hours=1)).isoformat()
            session.conn.execute(
                "UPDATE organization_invitations SET created_at = ?, expires_at = ? WHERE id = ?",
                (created_past, past, exp_id),
            )
            session.conn.commit()
            tok_exp = _sign_es256(priv, sub=uuid4(), email="expired@firm.in")
            assert (
                tc.post(
                    "/api/v1/invitations/accept",
                    headers={"Authorization": f"Bearer {tok_exp}"},
                    json={"token": exp_tok},
                ).status_code
                == 409
            )
    finally:
        set_invitation_delivery_adapter(None)
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()


async def test_phase3_delivery_not_configured_and_auth_unavailable_fail_closed() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase3_session()
    set_invitation_delivery_adapter(NotConfiguredInvitationDeliveryAdapter())

    org_a = uuid4()
    owner_a = uuid4()
    now = datetime.now(UTC).isoformat()

    try:
        session.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, owner_user_id, created_at, updated_at) "
            "VALUES (?, 'NotConfigured Org', ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?, ?)",
            (str(org_a), _gstin("29AABCP3005A1Z"), str(owner_a), now, now),
        )
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
            "created_at, updated_at) VALUES (?, ?, 'client', 'Owner A', 'ownera@nc.in', 1, ?, ?)",
            (str(owner_a), str(org_a), now, now),
        )
        await create_organization_membership(
            session, user_id=owner_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
        )
        await session.commit()

        tok_owner_a = _sign_es256(priv, sub=owner_a, email="ownera@nc.in")
        with _build_prod_client(session, jwk=jwk) as tc:
            res = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
                json={"email": "rev@nc.in"},
            )
            assert res.status_code == 200
            assert res.json()["status"] == InvitationStatus.pending.value
            assert res.json()["delivery_status"] == InvitationDeliveryStatus.not_configured.value

        # Supabase Auth unavailable fails closed (503) on accept
        with _build_prod_client(
            session,
            jwk=jwk,
            auth_user_handler=lambda req: httpx.Response(503, json={"error": "down"}),
        ) as tc_down:
            tok_down = _sign_es256(priv, sub=uuid4(), email="rev@nc.in")
            assert (
                tc_down.post(
                    "/api/v1/invitations/accept",
                    headers={"Authorization": f"Bearer {tok_down}"},
                    json={"token": "x" * 32},
                ).status_code
                == 503
            )
    finally:
        set_invitation_delivery_adapter(None)
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()
