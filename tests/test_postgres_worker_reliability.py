"""Opt-in live PostgreSQL 17 integration tests for worker reliability & Migration 21."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, validate_db_schema
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tables import utcnow
from backend.db.runtime.tasks import (
    StaleTaskLeaseError,
    cancel_task,
    claim_next_task,
    create_or_get_task,
    get_task_row,
    reconcile_expired_task_leases,
    release_task_lease_on_shutdown,
)
from backend.schemas.shared.enums import Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)

pytestmark = pytest.mark.asyncio


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Live PG worker reliability suite skipped: set RELAY_TEST_POSTGRES_URL and "
            "RELAY_TEST_POSTGRES_SCHEMA=relay_test_integration to enable."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        pytest.fail(f"Refusing to run PG tests outside isolated test schemas: {schema}")
    return raw_url, schema


@asynccontextmanager
async def _pg_env() -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession], str]]:
    url, schema = _resolve_live_pg()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    if "?" in raw_dsn:
        b, q = raw_dsn.split("?", 1)
        ps = [x for x in q.split("&") if not x.startswith("sslmode=")]
        raw_dsn = f"{b}?{'&'.join(ps)}" if ps else b
    conn = await asyncpg.connect(raw_dsn, ssl="require" if "supabase" in raw_dsn else None)
    try:
        migs = discover_migrations(DEFAULT_MIGRATIONS_DIR)
        await apply_migrations_on_connection(conn, schema=schema, migrations=migs, dry_run=False)
    finally:
        await conn.close()

    settings = Settings(DATABASE_URL=url, DB_SCHEMA=schema, _env_file=None)
    engine = create_db_engine(settings, pool_size=6, max_overflow=4)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker, schema
    finally:
        await dispose_db_engine(engine)


async def test_postgres_migration21_interruption_shutdown_and_fencing() -> None:
    async with _pg_env() as (_engine, maker, schema):
        org_id = uuid4()
        user_id = uuid4()
        now = utcnow()
        try:
            async with maker() as s, s.begin():
                await s.execute(
                    sa.insert(clients_table).values(
                        id=org_id,
                        name=f"PG Org {org_id.hex[:6]}",
                        gstin=f"29ABCDE{org_id.hex[:5].upper()}1Z5",
                        state_code="29",
                        business_type="pvt_ltd",
                        filing_frequency="monthly",
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await s.execute(
                    sa.insert(user_profiles_table).values(
                        id=user_id,
                        organization_id=org_id,
                        role="client",
                        display_name="PG Owner",
                        email=f"pg-owner-{user_id.hex[:6]}@example.com",
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                )
                t_row, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=user_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        period="2026-11",
                        idempotency_key=f"pg-rel-{org_id.hex[:8]}",
                    ),
                )

            # 1. Initial claim -> attempt_count=1, interruption_count=0; shutdown release -> queued.
            claim_ts = utcnow() + timedelta(seconds=1)
            async with maker() as s, s.begin():
                c1 = await claim_next_task(
                    s, worker_id="pg-w1", lease_seconds=120.0, organization_id=org_id, now=claim_ts
                )
                assert c1 is not None
                assert c1["attempt_count"] == 1
                assert c1["interruption_count"] == 0
                tok1 = int(c1["lease_fencing_token"])

            async with maker() as s, s.begin():
                rel = await release_task_lease_on_shutdown(
                    s,
                    organization_id=org_id,
                    task_id=t_row.id,
                    expected_worker_id="pg-w1",
                    expected_fencing_token=tok1,
                    now=claim_ts,
                )
                assert rel == "requeued"

            # Stale fencing token must fail closed.
            async with maker() as s, s.begin():
                with pytest.raises(StaleTaskLeaseError):
                    await release_task_lease_on_shutdown(
                        s,
                        organization_id=org_id,
                        task_id=t_row.id,
                        expected_worker_id="pg-w1",
                        expected_fencing_token=tok1,
                    )

            # 2. Reclaim -> attempt_count=1, interruption_count=1; concurrent cancel preserved!
            async with maker() as s, s.begin():
                c2 = await claim_next_task(
                    s, worker_id="pg-w2", lease_seconds=1.0, organization_id=org_id, now=claim_ts
                )
                assert c2 is not None
                assert c2["attempt_count"] == 1
                assert c2["interruption_count"] == 1
                tok2 = int(c2["lease_fencing_token"])

            later = now + timedelta(seconds=10)
            async with maker() as s, s.begin():
                c3 = await claim_next_task(
                    s, worker_id="pg-w3", lease_seconds=60.0, organization_id=org_id, now=later
                )
                assert c3 is not None
                assert c3["attempt_count"] == 1
                assert c3["interruption_count"] == 2
                tok3 = int(c3["lease_fencing_token"])
                assert tok3 > tok2

            async with maker() as s, s.begin():
                await cancel_task(
                    s,
                    organization_id=org_id,
                    task_id=t_row.id,
                    actor_user_id=user_id,
                    actor_role=Role.client,
                )
            async with maker() as s, s.begin():
                rel_cancel = await release_task_lease_on_shutdown(
                    s,
                    organization_id=org_id,
                    task_id=t_row.id,
                    expected_worker_id="pg-w3",
                    expected_fencing_token=tok3,
                    now=later,
                )
                assert rel_cancel == "cancelled"

            async with maker() as s:
                final_row = await get_task_row(s, organization_id=org_id, task_id=t_row.id)
                assert final_row is not None
                assert final_row["status"] == TaskStatus.cancelled.value
                assert bool(final_row["cancel_requested"]) is True
                _ = await reconcile_expired_task_leases(s, organization_id=org_id, now=later)
        finally:
            async with maker() as s, s.begin():
                await s.execute(
                    sa.text(f'DELETE FROM "{schema}".audit_events WHERE organization_id = :org'),
                    {"org": org_id},
                )
                await s.execute(
                    sa.text(f'DELETE FROM "{schema}".task_events WHERE organization_id = :org'),
                    {"org": org_id},
                )
                await s.execute(
                    sa.text(f'DELETE FROM "{schema}".tasks WHERE organization_id = :org'),
                    {"org": org_id},
                )
                await s.execute(
                    sa.text(f'DELETE FROM "{schema}".user_profiles WHERE id = :uid'),
                    {"uid": user_id},
                )
                await s.execute(
                    sa.text(f'DELETE FROM "{schema}".clients WHERE id = :org'),
                    {"org": org_id},
                )
