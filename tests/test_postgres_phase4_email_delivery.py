"""Live PostgreSQL integration tests for Phase 4 Task 4.4 concurrent delivery & safe recovery."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.email_outbox import (
    StaleEmailOutboxLeaseError,
    enqueue_email_outbox,
    get_email_outbox_entry,
    mark_email_outbox_sent,
)
from backend.integrations.email_provider import EmailDeliveryOutcome, MockEmailProvider
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.email import EmailOutboxCreate, EmailOutboxStatus
from backend.services.email.crypto import encrypt_email_context
from backend.services.email.delivery import process_email_outbox_batch
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip("Set RELAY_TEST_POSTGRES_URL to run Phase 4 live PostgreSQL delivery tests.")
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    return raw_url, schema


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def test_postgres_concurrent_delivery_and_safe_lease_recovery() -> None:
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
    now = datetime.now(UTC)
    seed_conn = await asyncpg.connect(raw_dsn)
    try:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await seed_conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, created_at, updated_at) VALUES "
                "($1, 'PG Delivery Org', $2, '29', 'pvt_ltd', 'monthly', TRUE, $3, $3)",
                org_id,
                _gstin(f"29AABCP{org_id.int % 9000 + 1000}H1Z"),
                now,
            )
    finally:
        await seed_conn.close()

    try:
        # 1. Concurrent FOR UPDATE SKIP LOCKED delivery of 2 distinct encrypted invitations
        inv_ids = [uuid4(), uuid4()]
        async with factory() as s, s.begin():
            for idx, iid in enumerate(inv_ids):
                await enqueue_email_outbox(
                    s,
                    EmailOutboxCreate(
                        organization_id=org_id,
                        email_type="reviewer_invitation",
                        recipient_email=f"pg-del-{idx}@example.com",
                        template_id="reviewer_invitation",
                        template_vars={
                            "organization_name": "PG Delivery Org",
                            "inviter_display_name": "Owner",
                            "expires_at_iso": "2026-12-09T00:00:00Z",
                        },
                        idempotency_key=f"pg-del:{iid}",
                        correlation_type="invitation",
                        correlation_id=iid,
                    ),
                    encrypted_context_builder=lambda oid, ii=iid: encrypt_email_context(
                        {"invitation_url": f"https://app.relay.local/inv/{ii}"},
                        outbox_id=oid,
                        organization_id=org_id,
                        correlation_type="invitation",
                        correlation_id=ii,
                        settings=settings,
                    ),
                )

        p1 = MockEmailProvider()
        p2 = MockEmailProvider()
        o1, o2 = await asyncio.gather(
            process_email_outbox_batch(
                factory,
                worker_id="pg-del-w1",
                settings=settings,
                email_provider=p1,
                batch_size=1,
                organization_id=org_id,
            ),
            process_email_outbox_batch(
                factory,
                worker_id="pg-del-w2",
                settings=settings,
                email_provider=p2,
                batch_size=1,
                organization_id=org_id,
            ),
        )
        assert o1.sent == 1 and o2.sent == 1
        assert len({p1.sent_messages[0].outbox_id, p2.sent_messages[0].outbox_id}) == 2

        # 2. Provider accepts message, worker crashes before marking sent, lease expires:
        #    - No unsafe automatic duplicate dispatch
        #    - Transitions to uncertain, retaining encrypted_context & encryption_key_id
        #    - Never automatically claimed again
        #    - Stale original worker cannot overwrite reconciled result
        crash_inv_id = uuid4()
        async with factory() as s, s.begin():
            crash_row, _ = await enqueue_email_outbox(
                s,
                EmailOutboxCreate(
                    organization_id=org_id,
                    email_type="reviewer_invitation",
                    recipient_email="crash-after-send@example.com",
                    template_id="reviewer_invitation",
                    template_vars={
                        "organization_name": "PG Delivery Org",
                        "inviter_display_name": "Owner",
                        "expires_at_iso": "2026-12-09T00:00:00Z",
                    },
                    idempotency_key=f"pg-del:crash:{crash_inv_id}",
                    correlation_type="invitation",
                    correlation_id=crash_inv_id,
                    max_attempts=3,
                ),
                encrypted_context_builder=lambda oid: encrypt_email_context(
                    {"invitation_url": f"https://app.relay.local/inv/{crash_inv_id}"},
                    outbox_id=oid,
                    organization_id=org_id,
                    correlation_type="invitation",
                    correlation_id=crash_inv_id,
                    settings=settings,
                ),
            )

        dispatched_calls: list[str] = []

        class _AcceptThenCrashProvider(MockEmailProvider):
            async def send(self, message, *, timeout_seconds=10.0):  # type: ignore[override]
                dispatched_calls.append(str(message.outbox_id))
                raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await process_email_outbox_batch(
                factory,
                worker_id="pg-crasher",
                settings=settings,
                email_provider=_AcceptThenCrashProvider(),
                lease_seconds=1,
                organization_id=org_id,
            )
        assert len(dispatched_calls) == 1

        # Concurrent recovery + delivery workers: lease reconciles to uncertain, never re-dispatched
        p_after = MockEmailProvider()
        future_now = datetime.now(UTC) + timedelta(seconds=10)
        r_a, r_b = await asyncio.gather(
            process_email_outbox_batch(
                factory,
                worker_id="pg-rec-1",
                settings=settings,
                email_provider=p_after,
                organization_id=org_id,
                now_fn=lambda: future_now,
                run_maintenance=True,
            ),
            process_email_outbox_batch(
                factory,
                worker_id="pg-rec-2",
                settings=settings,
                email_provider=p_after,
                organization_id=org_id,
                now_fn=lambda: future_now,
                run_maintenance=True,
            ),
        )
        assert r_a.claimed == 0 and r_b.claimed == 0
        assert len(p_after.sent_messages) == 0

        async with factory() as s:
            raw_row = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT status, encrypted_context, encryption_key_id, "
                            "lease_fencing_token FROM email_outbox WHERE id = :id"
                        ),
                        {"id": crash_row.id},
                    )
                )
                .mappings()
                .one()
            )
            assert raw_row["status"] == EmailOutboxStatus.uncertain.value
            assert raw_row["encrypted_context"] is not None
            assert raw_row["encryption_key_id"] == "k1"
            assert int(raw_row["lease_fencing_token"]) == 2

            # Stale original worker (token=1) cannot overwrite reconciled result
            with pytest.raises(StaleEmailOutboxLeaseError):
                await mark_email_outbox_sent(
                    s,
                    organization_id=org_id,
                    outbox_id=crash_row.id,
                    expected_worker_id="pg-crasher",
                    expected_fencing_token=1,
                    provider_name="mock",
                    provider_message_id="stale-msg",
                )

        # 3. Safe pre-dispatch transient failure (retry_scheduled) IS safely retried
        async with factory() as s, s.begin():
            trans_row, _ = await enqueue_email_outbox(
                s,
                EmailOutboxCreate(
                    organization_id=org_id,
                    email_type="organization_notification",
                    recipient_email="pg-safe-retry@example.com",
                    template_id="organization_notification",
                    template_vars={
                        "organization_name": "PG Delivery Org",
                        "title": "Transient",
                        "message": "Safe retry",
                    },
                    idempotency_key="pg-del:safe-retry",
                    max_attempts=3,
                ),
            )
        t_start = datetime.now(UTC)
        out_t1 = await process_email_outbox_batch(
            factory,
            worker_id="pg-w-trans",
            settings=settings,
            email_provider=MockEmailProvider(
                default_outcome=EmailDeliveryOutcome.transient_failure
            ),
            retry_base_seconds=5.0,
            jitter_fn=lambda c: c,
            organization_id=org_id,
            now_fn=lambda: t_start,
        )
        assert out_t1.retried == 1
        out_t2 = await process_email_outbox_batch(
            factory,
            worker_id="pg-w-trans2",
            settings=settings,
            email_provider=MockEmailProvider(default_outcome=EmailDeliveryOutcome.sent),
            organization_id=org_id,
            now_fn=lambda: t_start + timedelta(seconds=10),
        )
        assert out_t2.sent == 1
        async with factory() as s:
            assert (
                await get_email_outbox_entry(s, organization_id=org_id, outbox_id=trans_row.id)
            ).status == EmailOutboxStatus.sent

        # 4. Misconfigured / disabled provider: 0 rows claimed and attempt_count == 0
        async with factory() as s, s.begin():
            nc_row, _ = await enqueue_email_outbox(
                s,
                EmailOutboxCreate(
                    organization_id=org_id,
                    email_type="organization_notification",
                    recipient_email="pg-noclaim@example.com",
                    template_id="organization_notification",
                    template_vars={
                        "organization_name": "PG Delivery Org",
                        "title": "No Claim",
                        "message": "Provider disabled",
                    },
                    idempotency_key="pg-del:noclaim",
                ),
            )
        disabled_cfg = Settings(
            DATABASE_URL=url,
            DB_SCHEMA=schema,
            AUTH_MODE="prod",
            LLM_MODE="fake",
            EMAIL_PROVIDER="disabled",
            _env_file=None,
        )
        out_nc = await process_email_outbox_batch(
            factory,
            worker_id="pg-w-disabled",
            settings=disabled_cfg,
            email_provider=None,
            organization_id=org_id,
        )
        assert out_nc.claimed == 0
        async with factory() as s:
            nc_fetched = await get_email_outbox_entry(
                s, organization_id=org_id, outbox_id=nc_row.id
            )
            assert nc_fetched.status == EmailOutboxStatus.pending
            assert nc_fetched.attempt_count == 0
    finally:
        async with factory() as s, s.begin():
            await s.execute(
                sa.text("DELETE FROM email_outbox WHERE organization_id = :org"),
                {"org": org_id},
            )
            await s.execute(
                sa.text("DELETE FROM clients WHERE id = :org"),
                {"org": org_id},
            )
        await dispose_db_engine(engine)
