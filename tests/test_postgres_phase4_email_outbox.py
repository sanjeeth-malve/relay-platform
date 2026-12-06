"""Live PostgreSQL verification for Phase 4 Migration 18, constraints, concurrency & downgrade."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.email_outbox import (
    claim_next_email_outbox_batch,
    enqueue_email_outbox,
    mark_email_outbox_dead_letter,
    mark_email_outbox_sent,
    reconcile_expired_email_outbox_leases,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.email import (
    EmailErrorClassification,
    EmailOutboxCreate,
    EmailOutboxStatus,
)
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)

EXPECTED_MIGRATION_18 = "20261206010000_sanjeet_email_outbox.sql"


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Set RELAY_TEST_POSTGRES_URL to an isolated local PostgreSQL instance to run "
            "Phase 4 live PostgreSQL verification tests."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    return raw_url, schema


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def test_postgres_migration_18_upgrade_downgrade_and_constraints() -> None:
    url, schema = _resolve_live_pg()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")

    # 1. Verify Migration 18 applies idempotently on isolated test schema
    mig_conn = await asyncpg.connect(raw_dsn)
    try:
        all_migs = discover_migrations(DEFAULT_MIGRATIONS_DIR)
        assert any(m.name == EXPECTED_MIGRATION_18 for m in all_migs)
        await apply_migrations_on_connection(mig_conn, schema=schema, migrations=all_migs)
    finally:
        await mig_conn.close()

    # 2. Verify Migration 18 upgrade + downgrade on a throwaway isolated schema
    temp_schema = f"relay_test_m18_{uuid4().hex[:8]}"
    dg_conn = await asyncpg.connect(raw_dsn)
    try:
        all_migs = discover_migrations(DEFAULT_MIGRATIONS_DIR)
        await apply_migrations_on_connection(dg_conn, schema=temp_schema, migrations=all_migs)
        async with dg_conn.transaction():
            await dg_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(temp_schema)};")
            await dg_conn.execute("DROP TABLE email_outbox;")
            await dg_conn.execute(
                "ALTER TABLE organization_invitations "
                "DROP CONSTRAINT chk_org_invitations_delivery_status;"
            )
            await dg_conn.execute(
                "ALTER TABLE organization_invitations "
                "ADD CONSTRAINT chk_org_invitations_delivery_status CHECK ("
                "delivery_status IN ('sent', 'not_configured', 'failed', 'skipped'));"
            )
        # Re-apply Migration 18 after downgrade to confirm clean round-trip
        await dg_conn.execute(
            f"DELETE FROM {quote_schema_ident(temp_schema)}.schema_migrations WHERE filename = $1;",
            EXPECTED_MIGRATION_18,
        )
        await apply_migrations_on_connection(dg_conn, schema=temp_schema, migrations=all_migs)
    finally:
        await dg_conn.execute(f"DROP SCHEMA IF EXISTS {quote_schema_ident(temp_schema)} CASCADE;")
        await dg_conn.close()

    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        _env_file=None,
    )
    engine: AsyncEngine = create_db_engine(
        settings, poolclass=sa.pool.NullPool, pool_pre_ping=False
    )
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)

    org_a = uuid4()
    owner_a = uuid4()
    now = datetime.now(UTC)

    seed_conn = await asyncpg.connect(raw_dsn)
    try:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await seed_conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, created_at, updated_at) VALUES "
                "($1, 'PG Phase4 Org', $2, '29', 'pvt_ltd', 'monthly', TRUE, $3, $3)",
                org_a,
                _gstin(f"29AABCP{org_a.int % 9000 + 1000}H1Z"),
                now,
            )
            await seed_conn.execute(
                "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
                "is_active, created_at, updated_at) VALUES "
                "($1, $3, 'client', 'Owner P4', $2, TRUE, $4, $4)",
                owner_a,
                f"owner-p4-{org_a.hex[:6]}@example.com",
                org_a,
                now,
            )

            # Verify organization_invitations accepts 'queued' and 'uncertain'
            for idx, ds in enumerate(("queued", "uncertain")):
                await seed_conn.execute(
                    "INSERT INTO organization_invitations "
                    "(id, organization_id, invited_email, invited_by, invited_role, token_hash, "
                    "status, expires_at, delivery_status, created_at, updated_at) VALUES "
                    "($1, $2, $3, $4, 'reviewer', $5, 'pending', $6, $7, $8, $8)",
                    uuid4(),
                    org_a,
                    f"rev-{idx}-{org_a.hex[:6]}@example.com",
                    owner_a,
                    f"hash_{idx}_{uuid4().hex}",
                    now + timedelta(hours=24),
                    ds,
                    now,
                )

            # Verify DB constraint rejects terminal row retaining encrypted_context
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            with pytest.raises(asyncpg.CheckViolationError):
                await seed_conn.execute(
                    "INSERT INTO email_outbox "
                    "(id, organization_id, email_type, recipient_email, template_id, "
                    "template_version, template_vars, encrypted_context, encryption_key_id, "
                    "status, provider_idempotency_key, idempotency_key, request_fingerprint, "
                    "sent_at, created_at, updated_at) VALUES "
                    "($1, $2, 'reviewer_invitation', 'r@example.com', 'reviewer_invitation', "
                    "'v1', '{}'::jsonb, 'v1:k1:secret', 'k1', 'sent', 'p1', 'i1', 'fp1', "
                    "$3, $3, $3)",
                    uuid4(),
                    org_a,
                    now,
                )
    finally:
        await seed_conn.close()

    try:
        # 3. Transactional rollback consistency
        async with factory() as s:
            try:
                async with s.begin():
                    await enqueue_email_outbox(
                        s,
                        EmailOutboxCreate(
                            organization_id=org_a,
                            email_type="organization_notification",
                            recipient_email="owner@example.com",
                            template_id="organization_notification",
                            template_vars={"title": "Rolled back"},
                            idempotency_key="pg:rollback:1",
                        ),
                    )
                    raise RuntimeError("Simulated business failure")
            except RuntimeError:
                pass
        async with factory() as s:
            rb_count = await s.execute(
                sa.text(
                    "SELECT COUNT(*) FROM email_outbox "
                    "WHERE organization_id = :org AND idempotency_key = 'pg:rollback:1'"
                ),
                {"org": org_a},
            )
            assert int(rb_count.scalar_one()) == 0

        # 4. Concurrent idempotent enqueue
        async def _concurrent_enqueue() -> tuple[str, bool]:
            async with factory() as s, s.begin():
                out, created = await enqueue_email_outbox(
                    s,
                    EmailOutboxCreate(
                        organization_id=org_a,
                        email_type="organization_notification",
                        recipient_email="owner@example.com",
                        template_id="organization_notification",
                        template_vars={"title": "Concurrent"},
                        idempotency_key="pg:concurrent:1",
                    ),
                )
                return str(out.id), created

        res = await asyncio.gather(_concurrent_enqueue(), _concurrent_enqueue())
        assert res[0][0] == res[1][0]
        assert sorted(r[1] for r in res) == [False, True]

        # 5. Concurrent FOR UPDATE SKIP LOCKED worker claims on 2 distinct rows
        async with factory() as s, s.begin():
            await enqueue_email_outbox(
                s,
                EmailOutboxCreate(
                    organization_id=org_a,
                    email_type="organization_notification",
                    recipient_email="owner@example.com",
                    template_id="organization_notification",
                    template_vars={"title": "Batch 2"},
                    idempotency_key="pg:concurrent:2",
                ),
            )

        async def _claim(wid: str) -> list[UUID]:
            async with factory() as s, s.begin():
                items = await claim_next_email_outbox_batch(
                    s, worker_id=wid, batch_size=1, organization_id=org_a
                )
                return [item.outbox.id for item in items]

        c1, c2 = await asyncio.gather(_claim("pg-w1"), _claim("pg-w2"))
        assert len(c1) == 1 and len(c2) == 1
        assert c1[0] != c2[0]

        # Mark one sent, one dead_letter, and test expired lease reconciliation
        async with factory() as s, s.begin():
            await mark_email_outbox_sent(
                s,
                organization_id=org_a,
                outbox_id=c1[0],
                expected_worker_id="pg-w1",
                expected_fencing_token=1,
                provider_name="mock",
                provider_message_id="pg-msg-1",
            )
            await mark_email_outbox_dead_letter(
                s,
                organization_id=org_a,
                outbox_id=c2[0],
                expected_worker_id="pg-w2",
                expected_fencing_token=1,
                error_code="INVALID_RECIPIENT",
                error_classification=EmailErrorClassification.permanent,
                error_message="Hard bounce",
            )

        async with factory() as s, s.begin():
            exp_row, _ = await enqueue_email_outbox(
                s,
                EmailOutboxCreate(
                    organization_id=org_a,
                    email_type="reviewer_invitation",
                    recipient_email="exp@example.com",
                    template_id="reviewer_invitation",
                    template_vars={"organization_name": "PG Org"},
                    idempotency_key="pg:exp:1",
                    max_attempts=1,
                ),
                encrypted_context_builder=lambda oid: (f"v1:k1:{oid}", "k1"),
            )
            claimed_exp = await claim_next_email_outbox_batch(
                s, worker_id="pg-w3", lease_seconds=1, organization_id=org_a
            )
            assert any(item.outbox.id == exp_row.id for item in claimed_exp)

        async with factory() as s, s.begin():
            reconciled = await reconcile_expired_email_outbox_leases(
                s, organization_id=org_a, now=datetime.now(UTC) + timedelta(seconds=10)
            )
            assert reconciled >= 1
            row_check = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT status, encrypted_context FROM email_outbox WHERE id = :id"
                        ),
                        {"id": exp_row.id},
                    )
                )
                .mappings()
                .one()
            )
            assert row_check["status"] == EmailOutboxStatus.uncertain.value
            assert row_check["encrypted_context"] is not None
    finally:
        await dispose_db_engine(engine)
