"""Phase 5 unit tests for Server-Side Opaque Invitation Authentication Flows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa

from backend.api.routes.invitations import clear_invitation_rate_limiter_for_tests
from backend.core.errors import ConflictError
from backend.db.invitations import (
    cancel_reviewer_invitation,
    create_invitation_auth_flow,
    create_reviewer_invitation,
    hash_invitation_token,
    invitation_auth_flows_table,
    redeem_invitation_auth_flow,
    resend_reviewer_invitation,
)
from backend.db.memberships import create_organization_membership, list_user_memberships
from backend.integrations.invitation_delivery import (
    FakeInvitationDeliveryAdapter,
    set_invitation_delivery_adapter,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite
from tests.test_phase3_invitations import (
    _build_prod_client,
    _generate_ec_keypair,
    _sign_es256,
)


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _new_phase5_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
        "20261206000000_sanjeet_reviewer_invitations.sql",
        "20261206020000_sanjeet_invitation_auth_flows.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))
    return session


async def _seed_org_and_owner(session: SqliteAsyncSession):
    org_id = uuid4()
    owner_id = uuid4()
    now = datetime.now(UTC)
    session.conn.execute(
        "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            str(org_id),
            "Phase5 Flow Org",
            _gstin("27AABCP5555H1Z"),
            "27",
            "pvt_ltd",
            "monthly",
            now.isoformat(),
            now.isoformat(),
        ),
    )
    session.conn.execute(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
        "is_active, created_at, updated_at) VALUES (?, ?, 'client', 'Owner', ?, 1, ?, ?)",
        (str(owner_id), str(org_id), "owner@p5.test", now.isoformat(), now.isoformat()),
    )
    await create_organization_membership(
        session,
        user_id=owner_id,
        organization_id=org_id,
        role=BusinessRole.client,
        is_owner=True,
    )
    session.conn.commit()
    return org_id, owner_id


async def test_phase5_auth_flow_creation_redemption_and_explicit_acceptance() -> None:
    clear_invitation_rate_limiter_for_tests()
    priv, jwk = _generate_ec_keypair()
    session = _new_phase5_session()
    org_id, owner_id = await _seed_org_and_owner(session)
    invitee_id = uuid4()
    wrong_id = uuid4()
    unverified_id = uuid4()

    set_invitation_delivery_adapter(FakeInvitationDeliveryAdapter())
    client = _build_prod_client(
        session,
        jwk=jwk,
        unverified_subs={unverified_id},
    )

    try:
        inv_out, raw_token, _, _ = await create_reviewer_invitation(
            session,
            owner_user_id=owner_id,
            organization_id=org_id,
            invited_email="reviewer@p5.test",
        )
        session.conn.commit()

        # 1. Invalid token rejected for auth-flow creation
        r_bad = client.post(
            "/api/v1/invitations/auth-flow",
            json={"token": "nonexistent-token-123456"},
        )
        assert r_bad.status_code == 404

        # 2. Valid token creates opaque flow_id; DB stores ONLY SHA-256 hash
        r_flow = client.post("/api/v1/invitations/auth-flow", json={"token": raw_token})
        assert r_flow.status_code == 200
        flow_data = r_flow.json()
        flow_id = flow_data["flow_id"]
        assert flow_id != raw_token
        assert len(flow_id) >= 32

        flow_row = (
            (
                await session.execute(
                    sa.select(invitation_auth_flows_table).where(
                        invitation_auth_flows_table.c.invitation_id == inv_out.id
                    )
                )
            )
            .mappings()
            .one()
        )
        assert flow_row["flow_hash"] == hash_invitation_token(flow_id)
        assert flow_row["token_hash_snapshot"] == hash_invitation_token(raw_token)
        assert flow_row["consumed_at"] is None

        # 3. Unverified identity cannot redeem
        unv_jwt = _sign_es256(priv, sub=unverified_id, email="reviewer@p5.test")
        r_unv = client.post(
            "/api/v1/invitations/auth-flow/redeem",
            headers={"Authorization": f"Bearer {unv_jwt}"},
            json={"flow_id": flow_id},
        )
        assert r_unv.status_code == 403

        # 4. Wrong email cannot redeem and does NOT consume the flow
        wrong_jwt = _sign_es256(priv, sub=wrong_id, email="other@p5.test")
        r_wrong = client.post(
            "/api/v1/invitations/auth-flow/redeem",
            headers={"Authorization": f"Bearer {wrong_jwt}"},
            json={"flow_id": flow_id},
        )
        assert r_wrong.status_code == 403

        # 5. Verified intended recipient redeems once -> does NOT create membership yet
        inv_jwt = _sign_es256(priv, sub=invitee_id, email="reviewer@p5.test")
        r_redeem = client.post(
            "/api/v1/invitations/auth-flow/redeem",
            headers={"Authorization": f"Bearer {inv_jwt}"},
            json={"flow_id": flow_id},
        )
        assert r_redeem.status_code == 200
        redeemed = r_redeem.json()
        assert redeemed["organization_name"] == "Phase5 Flow Org"
        assert redeemed["invited_email_masked"] == "r***@p5.test"
        assert redeemed["can_accept"] is True
        accept_proof = redeemed["accept_proof"]

        mems_before = await list_user_memberships(session, user_id=invitee_id)
        assert len(mems_before.reviewer_memberships) == 0

        # 6. Replaying flow_id is rejected
        r_replay = client.post(
            "/api/v1/invitations/auth-flow/redeem",
            headers={"Authorization": f"Bearer {inv_jwt}"},
            json={"flow_id": flow_id},
        )
        assert r_replay.status_code == 409

        # 7. Wrong user cannot use invitee's accept_proof
        r_wrong_proof = client.post(
            "/api/v1/invitations/accept",
            headers={"Authorization": f"Bearer {wrong_jwt}"},
            json={"accept_proof": accept_proof},
        )
        assert r_wrong_proof.status_code == 403

        # 8. Explicit acceptance via accept_proof creates membership & marks invitation accepted
        r_accept = client.post(
            "/api/v1/invitations/accept",
            headers={"Authorization": f"Bearer {inv_jwt}"},
            json={"accept_proof": accept_proof},
        )
        assert r_accept.status_code == 200
        assert r_accept.json()["membership"]["role"] == "reviewer"
        assert r_accept.json()["invitation"]["status"] == "accepted"

        # 9. Replaying accept_proof is rejected
        r_proof_replay = client.post(
            "/api/v1/invitations/accept",
            headers={"Authorization": f"Bearer {inv_jwt}"},
            json={"accept_proof": accept_proof},
        )
        assert r_proof_replay.status_code == 409

        # 10. Accepted invitation cannot create a new flow
        r_after_accept = client.post("/api/v1/invitations/auth-flow", json={"token": raw_token})
        assert r_after_accept.status_code == 409
    finally:
        set_invitation_delivery_adapter(None)
        clear_invitation_rate_limiter_for_tests()
        session.conn.close()


async def test_phase5_flow_invalidation_on_resend_cancel_and_expiry() -> None:
    session = _new_phase5_session()
    org_id, owner_id = await _seed_org_and_owner(session)
    from backend.auth.dependencies import VerifiedJwtIdentity

    invitee = VerifiedJwtIdentity(
        user_id=uuid4(),
        email="inv2@p5.test",
        email_verified=True,
        full_name="Invitee 2",
        auth_provider="supabase",
    )
    try:
        # Resend invalidates prior flow
        inv1, tok1, _, _ = await create_reviewer_invitation(
            session, owner_user_id=owner_id, organization_id=org_id, invited_email="inv2@p5.test"
        )
        flow1 = await create_invitation_auth_flow(session, token=tok1)
        _, tok2, _, _ = await resend_reviewer_invitation(
            session, owner_user_id=owner_id, organization_id=org_id, invitation_id=inv1.id
        )
        with pytest.raises(ConflictError):
            await redeem_invitation_auth_flow(session, identity=invitee, flow_id=flow1.flow_id)

        # New flow works, then cancel invalidates it
        flow2 = await create_invitation_auth_flow(session, token=tok2)
        await cancel_reviewer_invitation(
            session, owner_user_id=owner_id, organization_id=org_id, invitation_id=inv1.id
        )
        with pytest.raises(ConflictError):
            await redeem_invitation_auth_flow(session, identity=invitee, flow_id=flow2.flow_id)
        with pytest.raises(ConflictError):
            await create_invitation_auth_flow(session, token=tok2)

        # Expired flow rejected
        _, tok3, _, _ = await create_reviewer_invitation(
            session,
            owner_user_id=owner_id,
            organization_id=org_id,
            invited_email="exp@p5.test",
            expires_in_hours=1,
        )
        now = datetime.now(UTC)
        flow3 = await create_invitation_auth_flow(session, token=tok3, ttl_minutes=5, now=now)
        with pytest.raises(ConflictError):
            await redeem_invitation_auth_flow(
                session,
                identity=VerifiedJwtIdentity(
                    user_id=uuid4(),
                    email="exp@p5.test",
                    email_verified=True,
                    full_name="Exp",
                    auth_provider="supabase",
                ),
                flow_id=flow3.flow_id,
                now=now + timedelta(minutes=10),
            )
    finally:
        session.conn.close()
