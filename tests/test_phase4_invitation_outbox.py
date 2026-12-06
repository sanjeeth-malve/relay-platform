"""Unit tests for Phase 4 Task 4.5: transactional invitation-to-outbox integration."""

from __future__ import annotations

import base64
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    clear_jwks_cache,
    get_auth_user_verifier,
    get_jwks_cache,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import ConflictError
from backend.db.email_outbox import (
    email_outbox_table,
    list_email_outbox_entries,
    retry_email_outbox_entry,
)
from backend.db.invitations import (
    organization_invitations_table,
    sync_invitation_delivery_status_from_outbox,
)
from backend.db.memberships import create_organization_membership
from backend.db.session import get_db_session
from backend.integrations.email_provider import EmailDeliveryOutcome, MockEmailProvider
from backend.integrations.invitation_delivery import set_invitation_delivery_adapter
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.email import EmailOutboxStatus
from backend.schemas.invitation import InvitationDeliveryStatus, InvitationStatus
from backend.schemas.membership import BusinessRole
from backend.services.email.crypto import decrypt_email_context
from backend.services.email.delivery import process_email_outbox_batch
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

SUPABASE_URL = "https://relay-phase4-inv-test.supabase.co"
KID = "phase4-inv-k1"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _generate_ec_keypair() -> tuple[ec.EllipticPrivateKey, dict[str, object]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    jwk_dict = jwt.algorithms.ECAlgorithm.to_jwk(priv.public_key(), as_dict=True)
    jwk_dict["kid"] = KID
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "ES256"
    return priv, jwk_dict


def _sign_es256(priv: ec.EllipticPrivateKey, *, sub: UUID, email: str) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 5,
        "exp": now + 3600,
        "email": email,
        "role": "authenticated",
        "user_metadata": {"full_name": "Test User"},
        "app_metadata": {"provider": "email"},
    }
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _new_phase4_inv_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
        "20261206000000_sanjeet_reviewer_invitations.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))

    m18_sql = (DEFAULT_MIGRATIONS_DIR / "20261206010000_sanjeet_email_outbox.sql").read_text(
        encoding="utf-8"
    )
    session.conn.executescript(
        _convert_ddl_for_sqlite(m18_sql[m18_sql.index("CREATE TABLE email_outbox") :])
    )
    session.conn.executescript(
        """
        PRAGMA foreign_keys = OFF;
        CREATE TABLE organization_invitations_m18 (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
            invited_email TEXT NOT NULL,
            invited_by TEXT NOT NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
            invited_role TEXT NOT NULL DEFAULT 'reviewer',
            token_hash TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            expires_at TEXT NOT NULL,
            accepted_at TEXT NULL,
            accepted_by TEXT NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
            cancelled_at TEXT NULL,
            delivery_status TEXT NOT NULL DEFAULT 'not_configured',
            delivery_error TEXT NULL,
            last_sent_at TEXT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT chk_org_invitations_delivery_status CHECK (
                delivery_status IN (
                    'queued', 'sent', 'uncertain', 'not_configured', 'failed', 'skipped'
                )
            )
        );
        DROP TABLE organization_invitations;
        ALTER TABLE organization_invitations_m18 RENAME TO organization_invitations;
        PRAGMA foreign_keys = ON;
        """
    )
    return session


def _build_client(
    session: SqliteAsyncSession, *, jwk: dict[str, object], settings: Settings, user_id: UUID
) -> TestClient:
    clear_jwks_cache()
    get_jwks_cache().set_transport(
        httpx.MockTransport(lambda _req: httpx.Response(200, json={"keys": [jwk]}))
    )
    get_auth_user_verifier().set_transport(
        httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={"id": str(user_id), "email_confirmed_at": "2026-12-01T00:00:00Z"},
            )
        )
    )
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


def _settings(*, with_crypto: bool = True) -> Settings:
    key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    return Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_SECRET_KEY="test-supabase-secret",
        EMAIL_PROVIDER="mock",
        EMAIL_PAYLOAD_ENCRYPTION_KEY_ID="k1" if with_crypto else "",
        EMAIL_PAYLOAD_ENCRYPTION_KEYS=json.dumps({"k1": key}) if with_crypto else None,
        _env_file=None,
    )


async def test_invitation_create_resend_cancel_and_outbox_atomicity(
    caplog: pytest.LogCaptureFixture,
) -> None:
    set_invitation_delivery_adapter(None)
    priv, jwk = _generate_ec_keypair()
    session = _new_phase4_inv_session()
    settings = _settings(with_crypto=True)
    org_a = uuid4()
    owner_a = uuid4()
    now = datetime.now(UTC).isoformat()

    session.conn.execute(
        "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, owner_user_id, created_at, updated_at) "
        "VALUES (?, 'Phase4 Org', ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?, ?)",
        (str(org_a), _gstin("29AABCP4001A1Z"), str(owner_a), now, now),
    )
    session.conn.execute(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
        "created_at, updated_at) VALUES (?, ?, 'client', 'Owner A', 'ownera@p4.in', 1, ?, ?)",
        (str(owner_a), str(org_a), now, now),
    )
    await create_organization_membership(
        session, user_id=owner_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
    )
    await session.commit()

    tok_owner = _sign_es256(priv, sub=owner_a, email="ownera@p4.in")

    try:
        # 1. Outbox/encryption failure rolls back invitation creation atomically
        bad_settings = _settings(with_crypto=False)
        with _build_client(session, jwk=jwk, settings=bad_settings, user_id=owner_a) as tc_bad:
            res_fail = tc_bad.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner}"},
                json={"email": "fail@p4.in"},
            )
            assert res_fail.status_code == 503
        assert (
            session.conn.execute("SELECT COUNT(*) FROM organization_invitations").fetchone()[0] == 0
        )
        assert session.conn.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0] == 0

        # 2. Successful create -> atomic invitation + outbox enqueue (no raw token leaked)
        with (
            caplog.at_level(logging.INFO),
            _build_client(session, jwk=jwk, settings=settings, user_id=owner_a) as tc,
        ):
            res_ok = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner}"},
                json={"email": "rev1@p4.in"},
            )
            assert res_ok.status_code == 200
            inv_data = res_ok.json()
            assert inv_data["status"] == InvitationStatus.pending.value
            assert inv_data["delivery_status"] == InvitationDeliveryStatus.queued.value
            inv_id = UUID(inv_data["id"])

            outbox_rows = await list_email_outbox_entries(
                session, organization_id=org_a, correlation_type="invitation", correlation_id=inv_id
            )
            assert len(outbox_rows) == 1
            ob1 = outbox_rows[0]
            assert ob1.status == EmailOutboxStatus.pending
            assert ob1.has_encrypted_context is True
            assert "raw_token" not in ob1.template_vars
            assert "invitation_url" not in ob1.template_vars

            raw_ob1 = (
                (
                    await session.execute(
                        sa.select(email_outbox_table).where(email_outbox_table.c.id == ob1.id)
                    )
                )
                .mappings()
                .one()
            )
            dec1 = decrypt_email_context(
                str(raw_ob1["encrypted_context"]),
                outbox_id=ob1.id,
                organization_id=org_a,
                correlation_type="invitation",
                correlation_id=inv_id,
                settings=settings,
            )
            tok_1 = dec1["invitation_url"].split("token=")[1]
            assert tok_1 not in caplog.text
            assert tok_1 not in json.dumps(inv_data)

            # Verify exact rendered invitation email content (fallback URL + security instructions)
            from backend.services.email.templates import render_email_template

            rendered = render_email_template(
                ob1.template_id,
                ob1.template_vars,
                template_version=ob1.template_version,
                sensitive_context=dec1,
            )
            assert rendered.subject == "Invitation to review Phase4 Org on RELAY"
            assert "Owner A" in rendered.text_body
            assert "Phase4 Org" in rendered.text_body
            assert "reviewer" in rendered.text_body
            assert dec1["invitation_url"] in rendered.text_body
            assert dec1["invitation_url"] in rendered.html_body
            assert "explicitly confirm acceptance" in rendered.text_body
            assert "Do not forward" in rendered.html_body
            assert str(org_a) not in rendered.text_body
            assert str(inv_id) not in rendered.text_body

            # 3. Resend failure (missing crypto) rolls back token rotation
            raw_inv_before = (
                (
                    await session.execute(
                        sa.select(organization_invitations_table).where(
                            organization_invitations_table.c.id == inv_id
                        )
                    )
                )
                .mappings()
                .one()
            )
            with _build_client(
                session, jwk=jwk, settings=bad_settings, user_id=owner_a
            ) as tc_bad_rs:
                res_rs_fail = tc_bad_rs.post(
                    f"/api/v1/invitations/{inv_id}/resend",
                    headers={"Authorization": f"Bearer {tok_owner}"},
                )
                assert res_rs_fail.status_code == 503
            raw_inv_after = (
                (
                    await session.execute(
                        sa.select(organization_invitations_table).where(
                            organization_invitations_table.c.id == inv_id
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert raw_inv_after["token_hash"] == raw_inv_before["token_hash"]

            # 4. Resend rotates token, cancels old outbox row, and enqueues new outbox row
            res_rs = tc.post(
                f"/api/v1/invitations/{inv_id}/resend",
                headers={"Authorization": f"Bearer {tok_owner}"},
            )
            assert res_rs.status_code == 200
            assert res_rs.json()["delivery_status"] == InvitationDeliveryStatus.queued.value

            # Old token invalid, new outbox row has new token
            assert tc.post("/api/v1/invitations/inspect", json={"token": tok_1}).status_code == 404
            all_ob = await list_email_outbox_entries(
                session, organization_id=org_a, correlation_type="invitation", correlation_id=inv_id
            )
            assert len(all_ob) == 2
            statuses = {r.id: r.status for r in all_ob}
            assert statuses[ob1.id] == EmailOutboxStatus.cancelled
            ob2 = next(r for r in all_ob if r.id != ob1.id)
            assert ob2.status == EmailOutboxStatus.pending

            # 5. Deliver ob2 via delivery processor -> syncs delivery_status='sent'
            @asynccontextmanager
            async def _factory() -> AsyncIterator[SqliteAsyncSession]:
                yield session

            provider = MockEmailProvider()
            del_out = await process_email_outbox_batch(
                _factory, worker_id="w-p4", settings=settings, email_provider=provider
            )
            assert del_out.sent == 1
            listed = tc.get(
                "/api/v1/invitations", headers={"Authorization": f"Bearer {tok_owner}"}
            ).json()["invitations"]
            assert listed[0]["delivery_status"] == InvitationDeliveryStatus.sent.value
            assert listed[0]["status"] == InvitationStatus.pending.value

            # 6. Uncertain delivery is NOT falsely marked cancelled when invitation is cancelled
            res_unc = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner}"},
                json={"email": "unc-cancel@p4.in"},
            )
            unc_inv_id = UUID(res_unc.json()["id"])
            unc_provider = MockEmailProvider(default_outcome=EmailDeliveryOutcome.uncertain)
            await process_email_outbox_batch(
                _factory, worker_id="w-p4", settings=settings, email_provider=unc_provider
            )
            res_cancel = tc.post(
                f"/api/v1/invitations/{unc_inv_id}/cancel",
                headers={"Authorization": f"Bearer {tok_owner}"},
            )
            assert res_cancel.status_code == 200
            assert res_cancel.json()["status"] == InvitationStatus.cancelled.value
            unc_ob = (
                await list_email_outbox_entries(
                    session,
                    organization_id=org_a,
                    correlation_type="invitation",
                    correlation_id=unc_inv_id,
                )
            )[0]
            assert unc_ob.status == EmailOutboxStatus.uncertain

            # 7. Dead-letter invitation recovery requires secure resend
            res_dl = tc.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner}"},
                json={"email": "dead@p4.in"},
            )
            dl_inv_id = UUID(res_dl.json()["id"])
            await process_email_outbox_batch(
                _factory,
                worker_id="w-p4",
                settings=settings,
                email_provider=MockEmailProvider(
                    default_outcome=EmailDeliveryOutcome.permanent_failure
                ),
            )
            dl_ob = (
                await list_email_outbox_entries(
                    session,
                    organization_id=org_a,
                    correlation_type="invitation",
                    correlation_id=dl_inv_id,
                )
            )[0]
            assert dl_ob.status == EmailOutboxStatus.dead_letter
            with pytest.raises(ConflictError, match="secure invitation resend"):
                await retry_email_outbox_entry(
                    session, organization_id=org_a, outbox_id=dl_ob.id, actor_kind="system"
                )
            res_dl_rs = tc.post(
                f"/api/v1/invitations/{dl_inv_id}/resend",
                headers={"Authorization": f"Bearer {tok_owner}"},
            )
            assert res_dl_rs.status_code == 200
            assert res_dl_rs.json()["delivery_status"] == InvitationDeliveryStatus.queued.value

            # 8. Stale ob1 cannot overwrite newer ob2 status (queued, sent, failed, uncertain)
            #    and cross-org sync is rejected
            assert (
                await sync_invitation_delivery_status_from_outbox(
                    session,
                    organization_id=uuid4(),
                    invitation_id=inv_id,
                    outbox_id=ob2.id,
                    delivery_status=InvitationDeliveryStatus.failed,
                )
                is False
            )
            for target_status in (
                InvitationDeliveryStatus.queued,
                InvitationDeliveryStatus.sent,
                InvitationDeliveryStatus.failed,
                InvitationDeliveryStatus.uncertain,
            ):
                await sync_invitation_delivery_status_from_outbox(
                    session,
                    organization_id=org_a,
                    invitation_id=inv_id,
                    outbox_id=ob2.id,
                    delivery_status=target_status,
                )
                # Older ob1 attempting to overwrite target_status must be ignored
                assert (
                    await sync_invitation_delivery_status_from_outbox(
                        session,
                        organization_id=org_a,
                        invitation_id=inv_id,
                        outbox_id=ob1.id,
                        delivery_status=InvitationDeliveryStatus.failed,
                    )
                    is False
                )
                inv_chk = (
                    (
                        await session.execute(
                            sa.select(organization_invitations_table.c.delivery_status).where(
                                organization_invitations_table.c.id == inv_id
                            )
                        )
                    )
                    .mappings()
                    .one()
                )
                assert inv_chk["delivery_status"] == target_status.value
    finally:
        set_invitation_delivery_adapter(None)
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()


def test_build_invitation_url_prefers_frontend_app_url_and_non_local_https_origin() -> None:
    from backend.api.routes.invitations import _build_invitation_url

    tok = "tok_test_123"
    s_explicit = Settings(
        FRONTEND_APP_URL="https://app.relay.example/",
        CORS_ORIGINS=["http://localhost:5173", "https://fallback.relay.example"],
        _env_file=None,
    )
    assert _build_invitation_url(s_explicit, raw_token=tok) == (
        "https://app.relay.example/invitations/accept?token=tok_test_123"
    )

    s_multi_cors = Settings(
        FRONTEND_APP_URL="",
        CORS_ORIGINS=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "https://relay.vercel.app/",
        ],
        _env_file=None,
    )
    assert _build_invitation_url(s_multi_cors, raw_token=tok) == (
        "https://relay.vercel.app/invitations/accept?token=tok_test_123"
    )

    s_wildcard = Settings(FRONTEND_APP_URL="", CORS_ORIGINS=["*"], _env_file=None)
    assert _build_invitation_url(s_wildcard, raw_token=tok) == (
        "https://app.relay.local/invitations/accept?token=tok_test_123"
    )
