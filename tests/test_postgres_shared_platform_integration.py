"""Opt-in live PostgreSQL integration tests for shared runtime concurrency, leases & safety.

Runs ONLY against isolated `relay_test_integration` schema when RELAY_TEST_POSTGRES_URL is set.
Never touches `relay_sanjeet`, `public`, auth, storage, or production schemas.
"""

from __future__ import annotations

import asyncio
import io
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from PIL import Image, ImageDraw
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.core.errors import ConflictError
from backend.db.bookkeeping.accounting import get_trial_balance, list_accounting_invoices
from backend.db.bookkeeping.masters import (
    create_financial_period,
    get_financial_period_by_code,
    seed_default_chart_of_accounts,
)
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.reviews import create_or_get_review_item, decide_review_item
from backend.db.runtime.tables import review_items_table, tasks_table, tool_executions_table
from backend.db.runtime.tasks import (
    StaleTaskLeaseError,
    cancel_task,
    claim_next_task,
    create_or_get_task,
    heartbeat_task_lease,
    list_task_events,
    list_workflow_checkpoints,
    update_task_progress,
)
from backend.integrations.supabase_storage import DownloadedObject
from backend.schemas.accounting import FinancialPeriodCreate, FinancialPeriodStatus
from backend.schemas.shared.enums import ReviewStatus, Role, TaskStatus, TaskType
from backend.schemas.shared.reviews import ReviewDecision
from backend.schemas.shared.tasks import TaskCreate
from backend.tools.framework import (
    ExecutionContext,
    ToolExecutionStatus,
    ToolRegistry,
    ToolRisk,
    ToolSpec,
    execute_tool,
)
from backend.workers import WorkerConfig, run_worker_once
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
            "Live PG shared runtime suite skipped: set RELAY_TEST_POSTGRES_URL and "
            "RELAY_TEST_POSTGRES_SCHEMA=relay_test_integration to enable."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        pytest.fail(
            f"Refusing to run shared PG runtime tests outside isolated test schemas: {schema}"
        )
    return raw_url, schema


@asynccontextmanager
async def _pg_env() -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession], str]]:
    from backend.db.connection import create_db_engine, dispose_db_engine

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
    engine = create_db_engine(settings, pool_size=8, max_overflow=6)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker, schema
    finally:
        await dispose_db_engine(engine)


async def _seed_pg_tenant(
    maker: async_sessionmaker[AsyncSession],
) -> tuple[UUID, UUID, UUID, UUID]:
    org_id = uuid4()
    client_id = uuid4()
    rev1_id = uuid4()
    rev2_id = uuid4()
    now = datetime.now(UTC)
    async with maker() as s, s.begin():
        await s.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name=f"PG Runtime Co {str(org_id)[:8]}",
                gstin=None,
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
                [
                    {
                        "id": client_id,
                        "organization_id": org_id,
                        "role": "client",
                        "display_name": "PG Client",
                        "email": f"c-{str(client_id)[:8]}@test.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": rev1_id,
                        "organization_id": None,
                        "role": "reviewer",
                        "display_name": "PG Reviewer 1",
                        "email": f"r1-{str(rev1_id)[:8]}@test.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": rev2_id,
                        "organization_id": None,
                        "role": "admin",
                        "display_name": "PG Admin 2",
                        "email": f"r2-{str(rev2_id)[:8]}@test.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )
        await seed_default_chart_of_accounts(s, organization_id=org_id)
        await create_financial_period(
            s,
            organization_id=org_id,
            payload=FinancialPeriodCreate(period_code="2026-11"),
            actor_user_id=rev1_id,
            actor_role="reviewer",
        )
    return org_id, client_id, rev1_id, rev2_id


async def _cleanup_pg_tenant(
    maker: async_sessionmaker[AsyncSession],
    *,
    org_id: UUID,
    user_ids: list[UUID],
    schema: str,
) -> None:
    quoted = quote_schema_ident(schema)
    async with maker() as s, s.begin():
        for stmt in (
            (
                f"UPDATE {quoted}.accounting_invoices "
                "SET posted_journal_id = NULL, last_reversed_journal_id = NULL, "
                "last_reversal_journal_id = NULL, extraction_id = NULL, "
                "document_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.accounting_expenses "
                "SET posted_journal_id = NULL, last_reversed_journal_id = NULL, "
                "last_reversal_journal_id = NULL, extraction_id = NULL, "
                "document_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.bank_statements "
                "SET extraction_id = NULL, document_id = NULL "
                "WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.journal_entries "
                "SET reversal_of_journal_id = NULL, reversed_by_journal_id = NULL "
                "WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.accounting_parties "
                "SET opening_balance_journal_id = NULL "
                "WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.bank_transactions "
                "SET adjustment_journal_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.bank_match_links "
                "SET settlement_journal_id = NULL WHERE organization_id = :org"
            ),
            (f"UPDATE {quoted}.accounts SET parent_id = NULL WHERE organization_id = :org"),
            (
                f"UPDATE {quoted}.review_items "
                "SET predecessor_review_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.review_proposal_versions "
                "SET predecessor_version_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.tool_executions "
                "SET review_item_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.document_extractions "
                "SET task_id = NULL, agent_run_id = NULL, corrected_by = NULL "
                "WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.bookkeeping_review_items "
                "SET task_id = NULL WHERE organization_id = :org"
            ),
        ):
            await s.execute(sa.text(stmt), {"org": org_id})

        for tbl in (
            "simulated_actions",
            "audit_events",
            "workflow_checkpoints",
            "review_information_requests",
            "review_proposal_versions",
            "review_items",
            "tool_executions",
            "agent_runs",
            "task_events",
            "task_documents",
            "tasks",
            "bank_match_links",
            "bank_transactions",
            "reconciliation_sessions",
            "bank_statements",
            "bank_accounts",
            "bookkeeping_review_items",
            "bookkeeping_audit_events",
            "accounting_expenses",
            "accounting_invoices",
            "ledger_entries",
            "accounting_parties",
            "journal_entries",
            "financial_periods",
            "accounts",
            "document_extractions",
            "documents",
        ):
            await s.execute(
                sa.text(f"DELETE FROM {quoted}.{tbl} WHERE organization_id = :org"),
                {"org": org_id},
            )
        for uid in user_ids:
            await s.execute(
                sa.text(f"DELETE FROM {quoted}.user_profiles WHERE id = :uid"),
                {"uid": uid},
            )
        await s.execute(
            sa.text(f"DELETE FROM {quoted}.clients WHERE id = :org"),
            {"org": org_id},
        )


def _png_bytes(label: str) -> bytes:
    img = Image.new("RGB", (240, 80), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((10, 20), label, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeDownloadStorage:
    def __init__(self, objs: dict[str, bytes]) -> None:
        self._objs = dict(objs)

    async def download_object(self, path: str, *, max_bytes: int = 10_485_760) -> DownloadedObject:
        del max_bytes
        raw = self._objs[path]
        return DownloadedObject(
            bucket="documents",
            path=path,
            content_type="image/png",
            size_bytes=len(raw),
            content=raw,
        )


async def test_pg_skip_locked_workers_readonly_tx_self_approval_and_e2e() -> None:
    async with _pg_env() as (_engine, maker, schema):
        org_id, client_id, rev1_id, rev2_id = await _seed_pg_tenant(maker)
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DB_SCHEMA=schema, _env_file=None)
        try:
            # 1. Insert document + enqueue monthly close task
            doc_id = uuid4()
            now = datetime.now(UTC)
            doc_path = f"{schema}/{org_id}/{doc_id}/pur-inv-104.png"
            async with maker() as s, s.begin():
                await s.execute(
                    sa.insert(documents_table).values(
                        id=doc_id,
                        organization_id=org_id,
                        client_uploaded_by=client_id,
                        client_uploader_role="client",
                        kind="invoice",
                        storage_path=doc_path,
                        status="uploaded",
                        original_filename="pur-inv-104.png",
                        content_type="image/png",
                        size_bytes=900,
                        uploaded_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                )
                task_out, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=client_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        message="Close 2026-11",
                        document_ids=[doc_id],
                        idempotency_key="pg-e2e-1",
                    ),
                )

            storage = _FakeDownloadStorage({doc_path: _png_bytes("PUR-104")})

            # 2. Race two workers concurrently on ONE task (FOR UPDATE SKIP LOCKED -> only 1 claims)
            w_results = await asyncio.gather(
                run_worker_once(
                    maker,
                    config=WorkerConfig(worker_id="pg-w-1", heartbeat_interval_seconds=60.0),
                    settings=cfg,
                    storage_client=storage,
                ),
                run_worker_once(
                    maker,
                    config=WorkerConfig(worker_id="pg-w-2", heartbeat_interval_seconds=60.0),
                    settings=cfg,
                    storage_client=storage,
                ),
            )
            assert sum(1 for r in w_results if r) == 1

            async with maker() as s:
                revs = (
                    (
                        await s.execute(
                            sa.select(review_items_table).where(
                                review_items_table.c.task_id == task_out.id
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                assert len(revs) == 1
                rev_id = revs[0]["id"]

            # 3. DB CHECK enforces anti-self-approval if SQL tries decided_by == requested_by
            with pytest.raises(IntegrityError):
                async with maker() as s, s.begin():
                    await s.execute(
                        sa.update(review_items_table)
                        .where(review_items_table.c.id == rev_id)
                        .values(status="approved", decided_by=client_id)
                    )

            # 4. Concurrent staff review decide race -> strictly ONE wins, second hits ConflictError
            async def _try_decide(uid: UUID) -> str:
                async with maker() as ds, ds.begin():
                    try:
                        await decide_review_item(
                            ds,
                            organization_id=org_id,
                            review_id=rev_id,
                            decided_by=uid,
                            actor_role="reviewer" if uid == rev1_id else "admin",
                            decision=ReviewDecision(
                                status=ReviewStatus.approved, decision={"notes": "ok"}
                            ),
                        )
                        return "ok"
                    except Exception as exc:
                        return f"err:{exc.__class__.__name__}"

            d_outcomes = await asyncio.gather(_try_decide(rev1_id), _try_decide(rev2_id))
            assert d_outcomes.count("ok") == 1
            assert d_outcomes.count("err:ConflictError") == 1

            # 5. Resume task in worker -> GL posted, period closed, Verifier passed
            resumed = await run_worker_once(
                maker,
                config=WorkerConfig(worker_id="pg-w-resume", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            assert resumed is True

            async with maker() as s:
                t_row = (
                    (await s.execute(sa.select(tasks_table).where(tasks_table.c.id == task_out.id)))
                    .mappings()
                    .one()
                )
                assert t_row["status"] == TaskStatus.completed.value
                events = await list_task_events(s, organization_id=org_id, task_id=task_out.id)
                assert len(events) >= 8
                fp = await get_financial_period_by_code(
                    s, organization_id=org_id, period_code="2026-11"
                )
                assert fp is not None and fp.status == FinancialPeriodStatus.closed
                tb = await get_trial_balance(s, organization_id=org_id, period="2026-11")
                assert tb.is_balanced is True

            # 6. PostgreSQL SET LOCAL TRANSACTION READ ONLY rejects raw INSERT inside read_only tool
            from pydantic import BaseModel

            class _ROIn(BaseModel):
                v: str = "x"

            class _ROOut(BaseModel):
                ok: bool = True

            async def _raw_sql_bypass_handler(
                rs: AsyncSession, _inp: _ROIn, _ctx: ExecutionContext
            ) -> _ROOut:
                # Call raw SELECT/UPDATE via sqlalchemy text to verify READ ONLY
                # blocks even DML.
                await rs.execute(sa.text("SELECT set_config('relay.ro_test', '1', true)"))
                # Direct INSERT/DELETE in READ ONLY pg tx raises ReadOnlySqlTransaction.
                await rs.execute(
                    sa.text("DELETE FROM clients WHERE id = :oid"),
                    {"oid": str(uuid4())},
                )
                return _ROOut()

            # Register in isolated local ToolRegistry with read_only=True
            ro_reg = ToolRegistry()
            ro_reg.register(
                ToolSpec(
                    name="pg_test.ro_check",
                    version="1.0.0",
                    domain="pg_test",
                    description="Verify PG read-only tx",
                    risk_level=ToolRisk.read,
                    read_only=True,
                    allowed_roles=frozenset({Role.reviewer}),
                    input_schema=_ROIn,
                    output_schema=_ROOut,
                    handler=_raw_sql_bypass_handler,
                )
            )
            async with maker() as ros:
                ro_res = await execute_tool(
                    "pg_test.ro_check",
                    {},
                    ExecutionContext(
                        organization_id=org_id,
                        user_id=rev1_id,
                        role=Role.reviewer,
                        agent_name="bookkeeping",
                        allowed_tools=frozenset({"pg_test.ro_check"}),
                    ),
                    session=ros,
                    registry=ro_reg,
                    settings=cfg,
                )
                assert ro_res.status == ToolExecutionStatus.denied
                assert "mutating" in (ro_res.error_message or "").lower()

            # Direct DB check confirming SET LOCAL TRANSACTION READ ONLY blocks raw writes
            async with maker() as pg_s, pg_s.begin():
                await pg_s.execute(sa.text("SET LOCAL TRANSACTION READ ONLY"))
                with pytest.raises(DBAPIError, match="read-only transaction"):
                    await pg_s.execute(
                        sa.update(clients_table)
                        .where(clients_table.c.id == org_id)
                        .values(name="Blocked")
                    )

            # 7. Stale worker lease expiry recovery + crash checkpoint resume in PG
            async with maker() as s, s.begin():
                stale_t, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=client_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        message="Stale recovery",
                        document_ids=[],
                        idempotency_key="pg-stale-1",
                    ),
                )
                expired_at = datetime.now(UTC) - timedelta(minutes=5)
                await s.execute(
                    sa.update(tasks_table)
                    .where(tasks_table.c.id == stale_t.id)
                    .values(
                        status="running",
                        locked_by="dead-worker",
                        locked_at=expired_at,
                        lease_expires_at=expired_at,
                    )
                )
            recovered = await run_worker_once(
                maker,
                config=WorkerConfig(worker_id="pg-w-recover"),
                settings=cfg,
                storage_client=storage,
            )
            assert recovered is True
        finally:
            await _cleanup_pg_tenant(
                maker,
                org_id=org_id,
                user_ids=[client_id, rev1_id, rev2_id],
                schema=schema,
            )


async def test_pg_crash_checkpoint_resume_and_concurrent_single_use_consume() -> None:
    async with _pg_env() as (_engine, maker, schema):
        org_id, client_id, rev1_id, rev2_id = await _seed_pg_tenant(maker)
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DB_SCHEMA=schema, _env_file=None)
        try:
            doc_id = uuid4()
            now = datetime.now(UTC)
            doc_path = f"{schema}/{org_id}/{doc_id}/pur-inv-104.png"
            async with maker() as s, s.begin():
                await s.execute(
                    sa.insert(documents_table).values(
                        id=doc_id,
                        organization_id=org_id,
                        client_uploaded_by=client_id,
                        client_uploader_role="client",
                        kind="invoice",
                        storage_path=doc_path,
                        status="uploaded",
                        original_filename="pur-inv-104.png",
                        content_type="image/png",
                        size_bytes=900,
                        uploaded_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                )
                task_out, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=client_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        message="Crash recover 2026-11",
                        document_ids=[doc_id],
                        idempotency_key="pg-crash-rec-1",
                    ),
                )

            storage = _FakeDownloadStorage({doc_path: _png_bytes("PUR-104")})

            def _crash_after_intake(stage: str) -> None:
                if stage == "after_intake":
                    raise RuntimeError("Simulated mid-flight PG worker crash")

            await run_worker_once(
                maker,
                config=WorkerConfig(worker_id="pg-crash-w1", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
                fault_injector=_crash_after_intake,
            )

            async with maker() as s:
                cps = await list_workflow_checkpoints(
                    s, organization_id=org_id, task_id=task_out.id
                )
                assert [c["step_index"] for c in cps] == [0, 1]

            # Re-queue crashed task -> fresh worker resumes from checkpoint step 1
            # and pauses at review.
            async with maker() as s, s.begin():
                await s.execute(
                    sa.update(tasks_table)
                    .where(tasks_table.c.id == task_out.id)
                    .values(
                        status="queued",
                        locked_by=None,
                        lease_expires_at=None,
                        next_run_at=datetime.now(UTC),
                    )
                )

            await run_worker_once(
                maker,
                config=WorkerConfig(worker_id="pg-crash-w2", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )

            async with maker() as s:
                revs = (
                    (
                        await s.execute(
                            sa.select(review_items_table).where(
                                review_items_table.c.task_id == task_out.id
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                assert len(revs) == 1
                rev_id = revs[0]["id"]
                invs, _ = await list_accounting_invoices(s, organization_id=org_id, limit=5)
                assert len(invs) == 1
                inv_id = invs[0].id

            async with maker() as s, s.begin():
                await decide_review_item(
                    s,
                    organization_id=org_id,
                    review_id=rev_id,
                    decided_by=rev1_id,
                    actor_role="reviewer",
                    decision=ReviewDecision(status=ReviewStatus.approved, decision={"notes": "ok"}),
                )

            # Race two concurrent direct post_approved_invoice tool calls with
            # different idempotency keys.
            async def _race_post(worker_actor: UUID, ikey: str) -> str:
                async with maker() as ps:
                    res = await execute_tool(
                        "bookkeeping.post_approved_invoice",
                        {"invoice_id": str(inv_id), "idempotency_key": ikey},
                        ExecutionContext(
                            organization_id=org_id,
                            user_id=worker_actor,
                            role=Role.reviewer if worker_actor == rev1_id else Role.admin,
                            task_id=task_out.id,
                            agent_name="bookkeeping",
                            allowed_tools=frozenset({"bookkeeping.post_approved_invoice"}),
                        ),
                        session=ps,
                        settings=cfg,
                    )
                    return res.status.value

            post_outcomes = await asyncio.gather(
                _race_post(rev1_id, "race-post-1"),
                _race_post(rev2_id, "race-post-2"),
            )
            assert post_outcomes.count("succeeded") == 1
            assert set(post_outcomes) <= {"succeeded", "approval_required"}
        finally:
            await _cleanup_pg_tenant(
                maker,
                org_id=org_id,
                user_ids=[client_id, rev1_id, rev2_id],
                schema=schema,
            )


async def test_pg_barrier_fencing_cancel_races_and_idempotency_reservations() -> None:
    """Live PG barrier concurrency suite for fencing tokens, cancel races & tool reservations."""
    async with _pg_env() as (_engine, maker, schema):
        org_id, client_id, rev1_id, rev2_id = await _seed_pg_tenant(maker)
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DB_SCHEMA=schema, _env_file=None)
        try:
            # 1. Stale-worker fencing + two-worker claim race on real PostgreSQL
            async with maker() as s, s.begin():
                t_claim, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=client_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        message="Close 2026-11",
                        idempotency_key="pg-claim-race",
                    ),
                )

            claim_barrier = asyncio.Barrier(2)

            async def _race_claim(wid: str) -> tuple[str, int | None]:
                await claim_barrier.wait()
                async with maker() as cs, cs.begin():
                    claimed = await claim_next_task(cs, worker_id=wid, lease_seconds=5)
                    return wid, (int(claimed["lease_fencing_token"]) if claimed else None)

            claim_res = await asyncio.gather(_race_claim("pg-race-w1"), _race_claim("pg-race-w2"))
            winners = [w for w, tok in claim_res if tok is not None]
            assert len(winners) == 1
            winner_wid = winners[0]
            loser_wid = "pg-race-w2" if winner_wid == "pg-race-w1" else "pg-race-w1"
            winner_tok = [tok for _, tok in claim_res if tok is not None][0]
            assert winner_tok == 1

            # Expire winner's lease -> loser reclaims token=2; stale worker fenced
            async with maker() as s, s.begin():
                await s.execute(
                    sa.update(tasks_table)
                    .where(tasks_table.c.id == t_claim.id)
                    .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=15))
                )
            async with maker() as s, s.begin():
                reclaimed = await claim_next_task(s, worker_id=loser_wid, lease_seconds=60)
                assert reclaimed is not None and reclaimed["id"] == t_claim.id
                assert int(reclaimed["lease_fencing_token"]) == 2

            async with maker() as s, s.begin():
                stale_hb, _ = await heartbeat_task_lease(
                    s,
                    organization_id=org_id,
                    task_id=t_claim.id,
                    worker_id=winner_wid,
                    fencing_token=winner_tok,
                )
                assert stale_hb is False
                with pytest.raises(StaleTaskLeaseError):
                    await update_task_progress(
                        s,
                        organization_id=org_id,
                        task_id=t_claim.id,
                        status=TaskStatus.completed,
                        expected_worker_id=winner_wid,
                        expected_fencing_token=winner_tok,
                    )

            # 2. Barrier race: cancel_task vs complete (update_task_progress)
            async with maker() as s, s.begin():
                t_cxl, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=client_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        message="Close 2026-11",
                        idempotency_key="pg-cancel-vs-complete",
                    ),
                )
                cxl_claim = await claim_next_task(s, worker_id="pg-cxl-w1", lease_seconds=60)
                assert cxl_claim is not None and cxl_claim["id"] == t_cxl.id
                cxl_tok = int(cxl_claim["lease_fencing_token"])
                await update_task_progress(
                    s,
                    organization_id=org_id,
                    task_id=t_cxl.id,
                    status=TaskStatus.running,
                    expected_worker_id="pg-cxl-w1",
                    expected_fencing_token=cxl_tok,
                )

            cc_barrier = asyncio.Barrier(2)

            async def _do_cancel() -> str:
                await cc_barrier.wait()
                async with maker() as xs, xs.begin():
                    try:
                        await cancel_task(
                            xs,
                            organization_id=org_id,
                            task_id=t_cxl.id,
                            actor_user_id=rev1_id,
                            actor_role=Role.reviewer,
                        )
                        return "cancelled"
                    except ConflictError:
                        return "conflict_terminal"

            async def _do_complete() -> str:
                await cc_barrier.wait()
                async with maker() as xs, xs.begin():
                    try:
                        await update_task_progress(
                            xs,
                            organization_id=org_id,
                            task_id=t_cxl.id,
                            status=TaskStatus.completed,
                            summary_output={"done": True},
                            expected_worker_id="pg-cxl-w1",
                            expected_fencing_token=cxl_tok,
                        )
                        return "completed"
                    except StaleTaskLeaseError:
                        return "fenced_cancelled"

            _cxl_res, _comp_res = await asyncio.gather(_do_cancel(), _do_complete())
            async with maker() as s:
                final_cxl_row = (
                    (await s.execute(sa.select(tasks_table).where(tasks_table.c.id == t_cxl.id)))
                    .mappings()
                    .one()
                )
                # Once cancel or complete wins first, state remains terminal
                if _comp_res == "fenced_cancelled":
                    assert _cxl_res == "cancelled"
                    assert (
                        final_cxl_row["status"] == TaskStatus.cancelled.value
                        or bool(final_cxl_row["cancel_requested"]) is True
                    )
                else:
                    assert _comp_res == "completed"
                    assert _cxl_res == "conflict_terminal"
                    assert final_cxl_row["status"] == TaskStatus.completed.value

            # 3. Barrier race: cancel_task vs decide_review_item -> cannot BOTH complete/resume
            async with maker() as s, s.begin():
                t_rev_race, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=client_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        message="Close 2026-11",
                        idempotency_key="pg-cancel-vs-decide",
                    ),
                )
                await s.execute(
                    sa.update(tasks_table)
                    .where(tasks_table.c.id == t_rev_race.id)
                    .values(status=TaskStatus.waiting_approval.value)
                )
                rev_race_item, _ = await create_or_get_review_item(
                    s,
                    organization_id=org_id,
                    action_type="bookkeeping.apply_manual_match",
                    entity_type="bank_transaction",
                    entity_id=uuid4(),
                    kind="manual_match",
                    summary="Cancel vs decide race",
                    evidence={},
                    suggested_action="Approve",
                    proposed_payload={"a": 1},
                    requested_by=client_id,
                    task_id=t_rev_race.id,
                )

            cr_barrier = asyncio.Barrier(2)

            async def _race_cancel_task() -> str:
                await cr_barrier.wait()
                async with maker() as xs, xs.begin():
                    await cancel_task(
                        xs,
                        organization_id=org_id,
                        task_id=t_rev_race.id,
                        actor_user_id=rev2_id,
                        actor_role=Role.admin,
                    )
                    return "cancelled"

            async def _race_decide_rev() -> str:
                await cr_barrier.wait()
                async with maker() as xs, xs.begin():
                    try:
                        await decide_review_item(
                            xs,
                            organization_id=org_id,
                            review_id=rev_race_item["id"],
                            decided_by=rev1_id,
                            actor_role="reviewer",
                            decision=ReviewDecision(status=ReviewStatus.approved),
                        )
                        return "decided"
                    except Exception as exc:
                        return f"err:{exc.__class__.__name__}"

            _rc, rd = await asyncio.gather(_race_cancel_task(), _race_decide_rev())
            async with maker() as s:
                tr_row = (
                    (
                        await s.execute(
                            sa.select(tasks_table).where(tasks_table.c.id == t_rev_race.id)
                        )
                    )
                    .mappings()
                    .one()
                )
                assert tr_row["status"] == TaskStatus.cancelled.value
                assert rd in ("decided", "err:ConflictError", "err:ReviewGoneError")

            # 4. Concurrent manages_own_transactions tool execution barrier race on live Postgres
            from pydantic import BaseModel

            class _PgOwnIn(BaseModel):
                idempotency_key: str | None = None
                payload_val: str

            class _PgOwnOut(BaseModel):
                ok: bool
                val: str

            run_count = {"calls": 0}
            inside_handler = asyncio.Event()
            release_handler = asyncio.Event()

            async def _slow_own_tx_handler(_s: AsyncSession, inp: _PgOwnIn, _ctx: ExecutionContext):
                run_count["calls"] += 1
                inside_handler.set()
                await release_handler.wait()
                return _PgOwnOut(ok=True, val=inp.payload_val)

            pg_reg = ToolRegistry()
            pg_reg.register(
                ToolSpec(
                    name="pg.test_own_tx",
                    domain="bookkeeping",
                    version="1.0.0",
                    description="PG concurrent own-tx idempotency reservation test",
                    risk_level=ToolRisk.write,
                    input_schema=_PgOwnIn,
                    output_schema=_PgOwnOut,
                    handler=_slow_own_tx_handler,
                    allowed_roles=frozenset({Role.reviewer}),
                    supports_idempotency=True,
                    manages_own_transactions=True,
                )
            )
            pg_ctx = ExecutionContext(
                organization_id=org_id,
                user_id=rev1_id,
                role=Role.reviewer,
                task_id=t_claim.id,
                agent_name="bookkeeping",
                allowed_tools=frozenset({"pg.test_own_tx"}),
            )

            async def _invoke_owner() -> str:
                async with maker() as ms:
                    res = await execute_tool(
                        "pg.test_own_tx",
                        {"idempotency_key": "pg-own-k1", "payload_val": "v1"},
                        pg_ctx,
                        session=ms,
                        registry=pg_reg,
                        settings=cfg,
                    )
                    return f"{res.status.value}:{res.error_code or 'OK'}"

            owner_task = asyncio.create_task(_invoke_owner())
            await inside_handler.wait()

            async with maker() as cs1, maker() as cs2:
                dup_in_flight = await execute_tool(
                    "pg.test_own_tx",
                    {"idempotency_key": "pg-own-k1", "payload_val": "v1"},
                    pg_ctx,
                    session=cs1,
                    registry=pg_reg,
                    settings=cfg,
                )
                conflict_in_flight = await execute_tool(
                    "pg.test_own_tx",
                    {"idempotency_key": "pg-own-k1", "payload_val": "v2"},
                    pg_ctx,
                    session=cs2,
                    registry=pg_reg,
                    settings=cfg,
                )

            assert dup_in_flight.status == ToolExecutionStatus.failed
            assert dup_in_flight.error_code == "IDEMPOTENCY_IN_PROGRESS"
            assert conflict_in_flight.status == ToolExecutionStatus.failed
            assert conflict_in_flight.error_code == "IDEMPOTENCY_CONFLICT"

            release_handler.set()
            owner_out = await owner_task
            assert owner_out == "succeeded:OK"
            assert run_count["calls"] == 1

            # Replay after completion -> idempotent replay, handler NOT re-run
            async with maker() as rs:
                replayed = await execute_tool(
                    "pg.test_own_tx",
                    {"idempotency_key": "pg-own-k1", "payload_val": "v1"},
                    pg_ctx,
                    session=rs,
                    registry=pg_reg,
                    settings=cfg,
                )
            assert replayed.status == ToolExecutionStatus.replayed
            assert replayed.output == {"ok": True, "val": "v1"}
            assert run_count["calls"] == 1

            # Verify partial unique index blocks duplicate active 'started' rows on raw PG INSERT
            with pytest.raises(IntegrityError):
                async with maker() as dup_s, dup_s.begin():
                    await dup_s.execute(
                        sa.insert(tool_executions_table).values(
                            id=uuid4(),
                            organization_id=org_id,
                            task_id=t_claim.id,
                            agent_run_id=None,
                            actor_user_id=rev1_id,
                            actor_role="reviewer",
                            agent_name="bookkeeping",
                            tool_name="pg.test_own_tx",
                            risk_level="write",
                            idempotency_key="pg-own-k1",
                            args_hash="abc",
                            status="started",
                            idempotent_replay=False,
                            review_item_id=None,
                            args_sanitized={},
                            output_summary=None,
                            error_code=None,
                            error_message=None,
                            reservation_expires_at=datetime.now(UTC) + timedelta(seconds=60),
                            started_at=datetime.now(UTC),
                            completed_at=None,
                            created_at=datetime.now(UTC),
                        )
                    )
        finally:
            await _cleanup_pg_tenant(
                maker,
                org_id=org_id,
                user_ids=[client_id, rev1_id, rev2_id],
                schema=schema,
            )
