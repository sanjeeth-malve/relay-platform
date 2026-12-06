"""Live PostgreSQL integration tests for Phase 4 Task 4.5 invitation-to-outbox flow."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import UTC, datetime
from uuid import uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.email_outbox import list_email_outbox_entries
from backend.db.invitations import (
    cancel_reviewer_invitation,
    create_reviewer_invitation,
    record_invitation_delivery_result,
    resend_reviewer_invitation,
)
from backend.db.memberships import create_organization_membership
from backend.integrations.email_provider import (
    EmailDeliveryOutcome,
    EmailMessage,
    EmailSendResult,
    MockEmailProvider,
)
from backend.integrations.invitation_delivery import (
    InvitationDeliveryContext,
    OutboxInvitationDeliveryAdapter,
    set_invitation_delivery_adapter,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.email import EmailOutboxStatus
from backend.schemas.invitation import InvitationDeliveryStatus, InvitationStatus
from backend.schemas.membership import BusinessRole
from backend.services.email.delivery import process_email_outbox_batch
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip("Set RELAY_TEST_POSTGRES_URL to run Phase 4 PostgreSQL invitation tests.")
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    return raw_url, schema


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def test_postgres_invitation_transactional_outbox_and_resend() -> None:
    set_invitation_delivery_adapter(None)
    url, schema = _resolve_live_pg()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")

    mig_conn = await asyncpg.connect(raw_dsn)
    try:
        await apply_migrations_on_connection(
            mig_conn, schema=schema, migrations=discover_migrations(DEFAULT_MIGRATIONS_DIR)
        )
    finally:
        await mig_conn.close()

    key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        EMAIL_PROVIDER="resend",
        EMAIL_PAYLOAD_ENCRYPTION_KEY_ID="k1",
        EMAIL_PAYLOAD_ENCRYPTION_KEYS=json.dumps({"k1": key}),
        _env_file=None,
    )
    engine: AsyncEngine = create_db_engine(
        settings, poolclass=sa.pool.NullPool, pool_pre_ping=False
    )
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)

    org_id = uuid4()
    owner_id = uuid4()
    now = datetime.now(UTC)

    seed_conn = await asyncpg.connect(raw_dsn)
    try:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await seed_conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, owner_user_id, created_at, updated_at) VALUES "
                "($1, 'PG Inv Org', $2, '29', 'pvt_ltd', 'monthly', TRUE, $3, $4, $4)",
                org_id,
                _gstin(f"29AABCP{org_id.int % 9000 + 1000}H1Z"),
                owner_id,
                now,
            )
            await seed_conn.execute(
                "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
                "is_active, created_at, updated_at) VALUES "
                "($1, $3, 'client', 'PG Owner', $2, TRUE, $4, $4)",
                owner_id,
                f"pg-owner-{org_id.hex[:6]}@example.com",
                org_id,
                now,
            )
    finally:
        await seed_conn.close()

    try:
        async with factory() as s, s.begin():
            await create_organization_membership(
                s,
                user_id=owner_id,
                organization_id=org_id,
                role=BusinessRole.client,
                is_owner=True,
                now=now,
            )

        # 1. Atomic create + outbox enqueue
        async with factory() as s, s.begin():
            inv, raw_tok_1, org_name, owner_name = await create_reviewer_invitation(
                s,
                owner_user_id=owner_id,
                organization_id=org_id,
                invited_email=f"pg-rev-{org_id.hex[:6]}@example.com",
            )
            adapter = OutboxInvitationDeliveryAdapter(session=s, settings=settings)
            res = await adapter.send_reviewer_invitation(
                InvitationDeliveryContext(
                    invitation_id=inv.id,
                    organization_id=org_id,
                    organization_name=org_name,
                    recipient_email=inv.invited_email,
                    inviter_display_name=owner_name,
                    invited_role=inv.invited_role.value,
                    expires_at=inv.expires_at,
                    invitation_url=f"https://app.relay.local/invitations/accept?token={raw_tok_1}",
                    raw_token=raw_tok_1,
                    actor_user_id=owner_id,
                    is_resend=False,
                )
            )
            assert res.status == InvitationDeliveryStatus.queued
            await record_invitation_delivery_result(
                s,
                invitation_id=inv.id,
                delivery_status=res.status,
                delivery_error=None,
                sent_at=None,
            )

        # 2. Resend rotates token, cancels first outbox row, and enqueues second
        async with factory() as s, s.begin():
            inv2, raw_tok_2, org_name2, owner_name2 = await resend_reviewer_invitation(
                s,
                owner_user_id=owner_id,
                organization_id=org_id,
                invitation_id=inv.id,
            )
            assert raw_tok_2 != raw_tok_1
            adapter2 = OutboxInvitationDeliveryAdapter(session=s, settings=settings)
            res2 = await adapter2.send_reviewer_invitation(
                InvitationDeliveryContext(
                    invitation_id=inv2.id,
                    organization_id=org_id,
                    organization_name=org_name2,
                    recipient_email=inv2.invited_email,
                    inviter_display_name=owner_name2,
                    invited_role=inv2.invited_role.value,
                    expires_at=inv2.expires_at,
                    invitation_url=f"https://app.relay.local/invitations/accept?token={raw_tok_2}",
                    raw_token=raw_tok_2,
                    actor_user_id=owner_id,
                    is_resend=True,
                )
            )
            await record_invitation_delivery_result(
                s,
                invitation_id=inv2.id,
                delivery_status=res2.status,
                delivery_error=None,
                sent_at=None,
            )

        # 3. Deliver second outbox row -> organization_invitations.delivery_status == 'sent'
        provider = MockEmailProvider(default_outcome=EmailDeliveryOutcome.sent)
        batch_out = await process_email_outbox_batch(
            factory,
            worker_id="pg-inv-worker",
            settings=settings,
            email_provider=provider,
            organization_id=org_id,
        )
        assert batch_out.sent == 1
        assert raw_tok_2 in provider.sent_messages[0].text_body
        assert raw_tok_1 not in provider.sent_messages[0].text_body

        async with factory() as s:
            rows = await list_email_outbox_entries(
                s, organization_id=org_id, correlation_type="invitation", correlation_id=inv.id
            )
            assert sorted(r.status.value for r in rows) == ["cancelled", "sent"]

            inv_db = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT status, delivery_status FROM organization_invitations "
                            "WHERE id = :id"
                        ),
                        {"id": inv.id},
                    )
                )
                .mappings()
                .one()
            )
            assert inv_db["status"] == InvitationStatus.pending.value
            assert inv_db["delivery_status"] == InvitationDeliveryStatus.sent.value

        # 4. Cancel invitation with pending outbox row cancels the outbox row
        async with factory() as s, s.begin():
            inv_c, raw_tok_c, on_c, ow_c = await create_reviewer_invitation(
                s,
                owner_user_id=owner_id,
                organization_id=org_id,
                invited_email=f"pg-cancel-{org_id.hex[:6]}@example.com",
            )
            await OutboxInvitationDeliveryAdapter(
                session=s, settings=settings
            ).send_reviewer_invitation(
                InvitationDeliveryContext(
                    invitation_id=inv_c.id,
                    organization_id=org_id,
                    organization_name=on_c,
                    recipient_email=inv_c.invited_email,
                    inviter_display_name=ow_c,
                    invited_role=inv_c.invited_role.value,
                    expires_at=inv_c.expires_at,
                    invitation_url=f"https://app.relay.local/invitations/accept?token={raw_tok_c}",
                    raw_token=raw_tok_c,
                    actor_user_id=owner_id,
                )
            )
            await cancel_reviewer_invitation(
                s,
                owner_user_id=owner_id,
                organization_id=org_id,
                invitation_id=inv_c.id,
            )
        async with factory() as s:
            c_rows = await list_email_outbox_entries(
                s, organization_id=org_id, correlation_type="invitation", correlation_id=inv_c.id
            )
            assert len(c_rows) == 1
            assert c_rows[0].status == EmailOutboxStatus.cancelled

        # 5. Reproduce actual resend-while-processing race in PostgreSQL
        async with factory() as s, s.begin():
            inv_r, raw_tok_r1, on_r, ow_r = await create_reviewer_invitation(
                s,
                owner_user_id=owner_id,
                organization_id=org_id,
                invited_email=f"pg-race-{org_id.hex[:6]}@example.com",
            )
            res_r1 = await OutboxInvitationDeliveryAdapter(
                session=s, settings=settings
            ).send_reviewer_invitation(
                InvitationDeliveryContext(
                    invitation_id=inv_r.id,
                    organization_id=org_id,
                    organization_name=on_r,
                    recipient_email=inv_r.invited_email,
                    inviter_display_name=ow_r,
                    invited_role=inv_r.invited_role.value,
                    expires_at=inv_r.expires_at,
                    invitation_url=f"https://app.relay.local/invitations/accept?token={raw_tok_r1}",
                    raw_token=raw_tok_r1,
                    actor_user_id=owner_id,
                )
            )
            await record_invitation_delivery_result(
                s,
                invitation_id=inv_r.id,
                delivery_status=res_r1.status,
                delivery_error=None,
                sent_at=None,
            )

        in_send_event = asyncio.Event()
        release_send_event = asyncio.Event()

        class _SlowFailingProvider:
            provider_name = "slow_fail"

            async def send(
                self, message: EmailMessage, *, timeout_seconds: float = 10.0
            ) -> EmailSendResult:
                _ = message, timeout_seconds
                in_send_event.set()
                await release_send_event.wait()
                return EmailSendResult(
                    outcome=EmailDeliveryOutcome.permanent_failure,
                    provider_name="slow_fail",
                    error_code="STALE_PERM_FAIL",
                    error_message="Old delivery failed after resend.",
                )

        worker_task = asyncio.create_task(
            process_email_outbox_batch(
                factory,
                worker_id="pg-race-w1",
                settings=settings,
                email_provider=_SlowFailingProvider(),
                organization_id=org_id,
            )
        )
        await in_send_event.wait()

        # While ob1 is mid-send, owner resends -> rotates token_hash and enqueues ob2
        async with factory() as s, s.begin():
            inv_r2, raw_tok_r2, on_r2, ow_r2 = await resend_reviewer_invitation(
                s,
                owner_user_id=owner_id,
                organization_id=org_id,
                invitation_id=inv_r.id,
            )
            res_r2 = await OutboxInvitationDeliveryAdapter(
                session=s, settings=settings
            ).send_reviewer_invitation(
                InvitationDeliveryContext(
                    invitation_id=inv_r2.id,
                    organization_id=org_id,
                    organization_name=on_r2,
                    recipient_email=inv_r2.invited_email,
                    inviter_display_name=ow_r2,
                    invited_role=inv_r2.invited_role.value,
                    expires_at=inv_r2.expires_at,
                    invitation_url=f"https://app.relay.local/invitations/accept?token={raw_tok_r2}",
                    raw_token=raw_tok_r2,
                    actor_user_id=owner_id,
                    is_resend=True,
                )
            )
            await record_invitation_delivery_result(
                s,
                invitation_id=inv_r2.id,
                delivery_status=res_r2.status,
                delivery_error=None,
                sent_at=None,
            )

        # Release old worker w1 -> ob1 permanent_failure MUST NOT overwrite queued ob2
        release_send_event.set()
        w1_out = await worker_task
        assert w1_out.dead_lettered == 1

        async with factory() as s:
            inv_mid = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT delivery_status FROM organization_invitations WHERE id = :id"
                        ),
                        {"id": inv_r.id},
                    )
                )
                .mappings()
                .one()
            )
            assert inv_mid["delivery_status"] == InvitationDeliveryStatus.queued.value

        # Now ob2 is delivered -> invitation delivery_status becomes 'sent'
        w2_out = await process_email_outbox_batch(
            factory,
            worker_id="pg-race-w2",
            settings=settings,
            email_provider=MockEmailProvider(default_outcome=EmailDeliveryOutcome.sent),
            organization_id=org_id,
        )
        assert w2_out.sent == 1
        async with factory() as s:
            inv_end = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT delivery_status FROM organization_invitations WHERE id = :id"
                        ),
                        {"id": inv_r.id},
                    )
                )
                .mappings()
                .one()
            )
            assert inv_end["delivery_status"] == InvitationDeliveryStatus.sent.value
    finally:
        await dispose_db_engine(engine)
