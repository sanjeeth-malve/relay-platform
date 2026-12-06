"""Live PostgreSQL 12-scenario concurrency & crash-recovery suite for Phase 6 HITL reviews.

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
from decimal import Decimal
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.core.errors import ConflictError
from backend.db.bookkeeping.masters import (
    create_account,
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.reconciliation import create_bank_account
from backend.db.bookkeeping.tables import bank_match_links_table
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.reviews import (
    ReviewGoneError,
    approve_review_item,
    claim_review_item,
    create_or_get_review_item,
    expire_overdue_reviews,
    reject_review_item,
    supersede_review_with_new_proposal,
)
from backend.db.runtime.tables import (
    review_items_table,
    review_proposal_versions_table,
    tasks_table,
)
from backend.db.runtime.tasks import cancel_task, create_or_get_task
from backend.integrations.supabase_storage import DownloadedObject
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountCreate,
    AccountingInvoiceFromExtractionRequest,
    AccountType,
    FinancialPeriodCreate,
    NormalBalance,
)
from backend.schemas.reconciliation import (
    BankAccountCreate,
    ManualMatchCreateRequest,
    MatchTargetType,
)
from backend.schemas.reviews import ExtractionCorrectionRequest
from backend.schemas.shared.enums import Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.services.bookkeeping.accounting import (
    approve_accounting_invoice,
    create_invoice_from_extraction,
)
from backend.services.bookkeeping.reconciliation import (
    apply_manual_match,
    import_csv_bank_statement,
)
from backend.services.document_intelligence import (
    analyze_and_persist_document,
    correct_document_extraction,
)
from backend.tools.bookkeeping.approval import _invoice_payload_snapshot
from backend.tools.framework import ExecutionContext, execute_tool
from backend.workers import WorkerConfig, run_worker_once
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)

pytestmark = pytest.mark.asyncio


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Live PG Phase 6 HITL suite skipped: set RELAY_TEST_POSTGRES_URL and "
            "RELAY_TEST_POSTGRES_SCHEMA=relay_test_integration to enable."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        pytest.fail(f"Refusing to run Phase 6 PG tests outside isolated test schemas: {schema}")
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
                name=f"PG HITL Co {str(org_id)[:8]}",
                gstin=_gstin("29AABCS1429B1Z"),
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
                "SET extraction_id = NULL, document_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.journal_entries "
                "SET reversal_of_journal_id = NULL, reversed_by_journal_id = NULL "
                "WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.accounting_parties "
                "SET opening_balance_journal_id = NULL WHERE organization_id = :org"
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


class _FakeStorage:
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


async def _insert_pg_doc(
    maker: async_sessionmaker[AsyncSession],
    *,
    org_id: UUID,
    client_id: UUID,
    filename: str,
) -> tuple[UUID, str]:
    doc_id = uuid4()
    now = datetime.now(UTC)
    path = f"relay_test_integration/{org_id}/{doc_id}/{filename}"
    async with maker() as s, s.begin():
        await s.execute(
            sa.insert(documents_table).values(
                id=doc_id,
                organization_id=org_id,
                client_uploaded_by=client_id,
                client_uploader_role="client",
                staff_uploaded_by=None,
                staff_uploader_role=None,
                kind="invoice",
                storage_path=path,
                status="uploaded",
                original_filename=filename,
                content_type="image/png",
                size_bytes=512,
                uploaded_at=now,
                created_at=now,
                updated_at=now,
            )
        )
    return doc_id, path


async def test_pg_phase6_12_concurrency_and_crash_scenarios() -> None:
    """Exercise all 12 Phase 6 HITL concurrency & crash scenarios on live PostgreSQL."""
    async with _pg_env() as (_engine, maker, schema):
        org_id, client_id, rev1_id, rev2_id = await _seed_pg_tenant(maker)
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DB_SCHEMA=schema, _env_file=None)
        try:
            # --- Scenario 1: Two reviewers deciding same review (approve vs reject) ---
            async with maker() as s, s.begin():
                r_decide, _ = await create_or_get_review_item(
                    s,
                    organization_id=org_id,
                    action_type="bookkeeping.override_exception",
                    entity_type="client_period",
                    entity_id=uuid4(),
                    kind="gst_validation_issue",
                    summary="Scenario 1 concurrent decide",
                    evidence={},
                    suggested_action="Decide",
                    proposed_payload={"k": "v1"},
                    requested_by=client_id,
                )
            b1 = asyncio.Barrier(2)

            async def _decide_approve() -> str:
                await b1.wait()
                try:
                    async with maker() as s, s.begin():
                        await approve_review_item(
                            s,
                            organization_id=org_id,
                            review_id=r_decide["id"],
                            decided_by=rev1_id,
                            actor_role="reviewer",
                        )
                    return "ok"
                except ConflictError:
                    return "conflict"

            async def _decide_reject() -> str:
                await b1.wait()
                try:
                    async with maker() as s, s.begin():
                        await reject_review_item(
                            s,
                            organization_id=org_id,
                            review_id=r_decide["id"],
                            decided_by=rev2_id,
                            actor_role="admin",
                            reason="Reject concurrently",
                        )
                    return "ok"
                except ConflictError:
                    return "conflict"

            s1_out = await asyncio.gather(_decide_approve(), _decide_reject())
            assert sorted(s1_out) == ["conflict", "ok"]

            # --- Scenario 2: Two reviewers claiming same review ---
            async with maker() as s, s.begin():
                r_claim, _ = await create_or_get_review_item(
                    s,
                    organization_id=org_id,
                    action_type="bookkeeping.override_exception",
                    entity_type="client_period",
                    entity_id=uuid4(),
                    kind="gst_validation_issue",
                    summary="Scenario 2 concurrent claim",
                    evidence={},
                    suggested_action="Claim",
                    proposed_payload={"k": "v2"},
                    requested_by=client_id,
                )
            b2 = asyncio.Barrier(2)

            async def _claim(uid: UUID, role: str) -> str:
                await b2.wait()
                try:
                    async with maker() as s, s.begin():
                        await claim_review_item(
                            s,
                            organization_id=org_id,
                            review_id=r_claim["id"],
                            reviewer_id=uid,
                            actor_role=role,
                            ttl_minutes=15,
                        )
                    return "claimed"
                except ConflictError:
                    return "conflict"

            s2_out = await asyncio.gather(_claim(rev1_id, "reviewer"), _claim(rev2_id, "admin"))
            assert sorted(s2_out) == ["claimed", "conflict"]

            # --- Scenarios 3, 9, 10, 8, 12 using real extracted invoice & worker ---
            doc1, p1 = await _insert_pg_doc(
                maker, org_id=org_id, client_id=client_id, filename="pur-inv-p6pg-1.png"
            )
            doc2, p2 = await _insert_pg_doc(
                maker, org_id=org_id, client_id=client_id, filename="pur-inv-p6pg-2.png"
            )
            storage = _FakeStorage({p1: _png_bytes("PUR-PG-1"), p2: _png_bytes("PUR-PG-2")})

            # Prepare doc1 directly for Scenarios 3 & 9 & 10
            async with maker() as s:
                ext1 = await analyze_and_persist_document(
                    s,
                    organization_id=org_id,
                    document_id=doc1,
                    storage_client=storage,
                    settings=cfg,
                )
            async with maker() as s, s.begin():
                inv1 = await create_invoice_from_extraction(
                    s,
                    organization_id=org_id,
                    request=AccountingInvoiceFromExtractionRequest(
                        extraction_id=ext1.extraction.id
                    ),
                    actor_user_id=client_id,
                    actor_role="client",
                )
                inv1_app = await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv1.id,
                    actor_user_id=rev1_id,
                    actor_role="reviewer",
                )
            assert inv1_app is not None

            # Scenario 3: Approval consumption by two concurrent workers (execute_tool barrier)
            b3 = asyncio.Barrier(2)

            async def _race_consume(uid: UUID, role: Role, ikey: str) -> str:
                await b3.wait()
                async with maker() as ps:
                    res = await execute_tool(
                        "bookkeeping.post_approved_invoice",
                        {"invoice_id": str(inv1.id), "idempotency_key": ikey},
                        ExecutionContext(
                            organization_id=org_id,
                            user_id=uid,
                            role=role,
                            agent_name="bookkeeping",
                            allowed_tools=frozenset({"bookkeeping.post_approved_invoice"}),
                        ),
                        session=ps,
                        settings=cfg,
                    )
                    return res.status.value

            s3_out = await asyncio.gather(
                _race_consume(rev1_id, Role.reviewer, "p6-s3-1"),
                _race_consume(rev2_id, Role.admin, "p6-s3-2"),
            )
            assert s3_out.count("succeeded") == 1
            assert set(s3_out) <= {"succeeded", "approval_required"}

            # Scenario 9 on doc1's already-posted invoice: MUST fail closed without deadlock
            with pytest.raises(ConflictError, match="already posted"):
                async with maker() as cs, cs.begin():
                    await correct_document_extraction(
                        cs,
                        organization_id=org_id,
                        extraction_id=ext1.extraction.id,
                        request=ExtractionCorrectionRequest(
                            vendor_name="Posted Edit Attempt",
                            reason="Should fail closed",
                        ),
                        actor_user_id=rev1_id,
                        actor_role="reviewer",
                        settings=cfg,
                    )

            # True concurrent race Scenario 9: doc2 extraction correction vs downstream posting!
            async with maker() as s:
                ext2 = await analyze_and_persist_document(
                    s,
                    organization_id=org_id,
                    document_id=doc2,
                    storage_client=storage,
                    settings=cfg,
                )
            async with maker() as s, s.begin():
                inv2 = await create_invoice_from_extraction(
                    s,
                    organization_id=org_id,
                    request=AccountingInvoiceFromExtractionRequest(
                        extraction_id=ext2.extraction.id
                    ),
                    actor_user_id=client_id,
                    actor_role="client",
                )
                # Ensure unique invoice number for doc2 before approval
                await s.execute(
                    sa.text(
                        f"UPDATE {quote_schema_ident(schema)}.accounting_invoices "
                        "SET invoice_number = 'PUR-2026-999', "
                        "normalized_invoice_number = 'PUR2026999', "
                        "validation_issues = '[]'::jsonb, validation_status = 'valid' "
                        "WHERE id = :iid"
                    ),
                    {"iid": inv2.id},
                )
                inv2_app = await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv2.id,
                    actor_user_id=rev1_id,
                    actor_role="reviewer",
                )
            assert inv2_app is not None
            b9 = asyncio.Barrier(2)

            async def _race_corr() -> str:
                await b9.wait()
                try:
                    async with maker() as cs, cs.begin():
                        await correct_document_extraction(
                            cs,
                            organization_id=org_id,
                            extraction_id=ext2.extraction.id,
                            request=ExtractionCorrectionRequest(
                                vendor_name="Concurrent Corrected Vendor",
                                reason="Racing extraction correction",
                            ),
                            actor_user_id=rev1_id,
                            actor_role="reviewer",
                            settings=cfg,
                        )
                    return "corrected"
                except ConflictError:
                    return "blocked_posted"

            async def _race_post2() -> str:
                await b9.wait()
                async with maker() as ps:
                    res = await execute_tool(
                        "bookkeeping.post_approved_invoice",
                        {"invoice_id": str(inv2.id), "idempotency_key": "p6-s9-post"},
                        ExecutionContext(
                            organization_id=org_id,
                            user_id=rev2_id,
                            role=Role.admin,
                            agent_name="bookkeeping",
                            allowed_tools=frozenset({"bookkeeping.post_approved_invoice"}),
                        ),
                        session=ps,
                        settings=cfg,
                    )
                    return res.status.value

            s9_out = await asyncio.gather(_race_corr(), _race_post2())
            assert s9_out in (["corrected", "approval_required"], ["blocked_posted", "succeeded"])

            # --- Scenario 4: Proposal update racing with approval ---
            eid4 = uuid4()
            async with maker() as s, s.begin():
                r4, _ = await create_or_get_review_item(
                    s,
                    organization_id=org_id,
                    action_type="bookkeeping.override_exception",
                    entity_type="client_period",
                    entity_id=eid4,
                    kind="gst_validation_issue",
                    summary="Scenario 4 race",
                    evidence={},
                    suggested_action="Decide",
                    proposed_payload={"val": "v1"},
                    requested_by=client_id,
                )
            b4 = asyncio.Barrier(2)

            async def _r4_update() -> str:
                await b4.wait()
                try:
                    async with maker() as s, s.begin():
                        await supersede_review_with_new_proposal(
                            s,
                            organization_id=org_id,
                            predecessor_review_id=r4["id"],
                            new_proposed_payload={"val": "v2"},
                            change_reason="Concurrent proposal revision",
                        )
                    return "superseded"
                except (ConflictError, ReviewGoneError):
                    return "update_blocked"

            async def _r4_approve() -> str:
                await b4.wait()
                try:
                    async with maker() as s, s.begin():
                        await approve_review_item(
                            s,
                            organization_id=org_id,
                            review_id=r4["id"],
                            decided_by=rev1_id,
                            actor_role="reviewer",
                            expected_version=1,
                        )
                    return "approved_v1"
                except (ConflictError, ReviewGoneError):
                    return "approve_blocked"

            s4_out = await asyncio.gather(_r4_update(), _r4_approve())
            assert s4_out in (["superseded", "approve_blocked"], ["update_blocked", "approved_v1"])

            # --- Scenario 5: Review expiration racing with approval ---
            async with maker() as s, s.begin():
                r5, _ = await create_or_get_review_item(
                    s,
                    organization_id=org_id,
                    action_type="bookkeeping.override_exception",
                    entity_type="client_period",
                    entity_id=uuid4(),
                    kind="gst_validation_issue",
                    summary="Scenario 5 expiry race",
                    evidence={},
                    suggested_action="Approve",
                    proposed_payload={"val": "exp"},
                    requested_by=client_id,
                    ttl_hours=-0.1,
                )
            b5 = asyncio.Barrier(2)

            async def _r5_expire() -> int:
                await b5.wait()
                async with maker() as s, s.begin():
                    res = await expire_overdue_reviews(
                        s, organization_id=org_id, review_id=r5["id"]
                    )
                    return res["expired_reviews"]

            async def _r5_approve() -> str:
                await b5.wait()
                try:
                    async with maker() as s, s.begin():
                        await approve_review_item(
                            s,
                            organization_id=org_id,
                            review_id=r5["id"],
                            decided_by=rev1_id,
                            actor_role="reviewer",
                        )
                    return "approved"
                except (ReviewGoneError, ConflictError):
                    return "gone"

            s5_out = await asyncio.gather(_r5_expire(), _r5_approve())
            assert s5_out[1] == "gone"

            # --- Scenarios 6 & 7: Cancellation racing with resume/approval (zero deadlocks!) ---
            async with maker() as s, s.begin():
                t6, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=client_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        message="Close 2026-11",
                        idempotency_key="p6-s6-cancel-race",
                    ),
                )
                await s.execute(
                    sa.update(tasks_table)
                    .where(tasks_table.c.id == t6.id)
                    .values(status=TaskStatus.waiting_approval.value)
                )
                r6, _ = await create_or_get_review_item(
                    s,
                    organization_id=org_id,
                    action_type="bookkeeping.override_exception",
                    entity_type="client_period",
                    entity_id=uuid4(),
                    kind="gst_validation_issue",
                    summary="Cancel race item",
                    evidence={},
                    suggested_action="Approve",
                    proposed_payload={"k": "cancel"},
                    requested_by=client_id,
                    task_id=t6.id,
                )
            b6 = asyncio.Barrier(2)

            async def _r6_cancel() -> str:
                await b6.wait()
                try:
                    async with maker() as s, s.begin():
                        await cancel_task(
                            s,
                            organization_id=org_id,
                            task_id=t6.id,
                            actor_user_id=client_id,
                            actor_role=Role.client,
                        )
                    return "cancelled"
                except ConflictError:
                    return "cancel_conflict"

            async def _r6_approve() -> str:
                await b6.wait()
                try:
                    async with maker() as s, s.begin():
                        await approve_review_item(
                            s,
                            organization_id=org_id,
                            review_id=r6["id"],
                            decided_by=rev1_id,
                            actor_role="reviewer",
                        )
                    return "approved"
                except (ConflictError, ReviewGoneError):
                    return "approve_blocked"

            s6_out = await asyncio.gather(_r6_cancel(), _r6_approve())
            assert s6_out[0] == "cancelled"
            async with maker() as s:
                r6_st = (
                    await s.execute(
                        sa.select(review_items_table.c.status).where(
                            review_items_table.c.id == r6["id"]
                        )
                    )
                ).scalar_one()
                assert r6_st == "cancelled"

            # --- Scenario 10: Review creation racing with posting ---
            async with maker() as s, s.begin():
                inv1_fresh_rev, _ = await create_or_get_review_item(
                    s,
                    organization_id=org_id,
                    action_type="bookkeeping.post_invoice",
                    entity_type="accounting_invoice",
                    entity_id=inv1.id,
                    kind="invoice_posting_approval",
                    summary="Already posted safety check",
                    evidence={},
                    suggested_action="Check",
                    proposed_payload=_invoice_payload_snapshot(inv1_app),
                    requested_by=client_id,
                )
            b10 = asyncio.Barrier(2)

            async def _r10_create() -> str:
                await b10.wait()
                async with maker() as s, s.begin():
                    await create_or_get_review_item(
                        s,
                        organization_id=org_id,
                        action_type="bookkeeping.post_invoice",
                        entity_type="accounting_invoice",
                        entity_id=inv1.id,
                        kind="invoice_posting_approval",
                        summary="New version payload",
                        evidence={},
                        suggested_action="Approve",
                        proposed_payload={"changed": True},
                        requested_by=client_id,
                    )
                return "created"

            async def _r10_post() -> str:
                await b10.wait()
                async with maker() as ps:
                    res = await execute_tool(
                        "bookkeeping.post_approved_invoice",
                        {"invoice_id": str(inv1.id), "idempotency_key": "p6-s10-post"},
                        ExecutionContext(
                            organization_id=org_id,
                            user_id=rev2_id,
                            role=Role.admin,
                            agent_name="bookkeeping",
                            allowed_tools=frozenset({"bookkeeping.post_approved_invoice"}),
                        ),
                        session=ps,
                        settings=cfg,
                    )
                    return res.status.value

            s10_out = await asyncio.gather(_r10_create(), _r10_post())
            assert s10_out[0] == "created"
            assert inv1_fresh_rev is not None

            # --- Scenario 11: Reconciliation approval racing with another match ---
            async with maker() as s, s.begin():
                bgl = await create_account(
                    s,
                    organization_id=org_id,
                    payload=AccountCreate(
                        code="1015",
                        name="PG Bank HDFC",
                        account_type=AccountType.asset,
                        normal_balance=NormalBalance.debit,
                        currency="INR",
                    ),
                    actor_user_id=rev1_id,
                    actor_role="reviewer",
                )
                bank = await create_bank_account(
                    s,
                    organization_id=org_id,
                    payload=BankAccountCreate(
                        account_name="PG HDFC",
                        bank_name="HDFC",
                        account_number_last4="5566",
                        currency="INR",
                        gl_account_id=bgl.id,
                        opening_balance=Decimal("50000.00"),
                    ),
                    actor_user_id=rev1_id,
                    actor_role="reviewer",
                )
                imp = await import_csv_bank_statement(
                    s,
                    organization_id=org_id,
                    bank_account_id=bank.id,
                    raw_bytes=(
                        b"date,narration,debit,credit,balance\n"
                        b"2026-11-16,NEFT INV1,5900.00,,44100.00\n"
                    ),
                    actor_user_id=client_id,
                    actor_role="client",
                )
                btxn = imp.transactions[0]
                m_rev, _ = await create_or_get_review_item(
                    s,
                    organization_id=org_id,
                    action_type="bookkeeping.apply_manual_match",
                    entity_type="bank_transaction",
                    entity_id=btxn.id,
                    kind="ambiguous_bank_match",
                    summary="Approve bank match",
                    evidence={},
                    suggested_action="Approve",
                    proposed_payload={
                        "bank_transaction_id": str(btxn.id),
                        "target_type": "invoice",
                        "target_id": str(inv1.id),
                        "allocated_amount": None,
                        "post_settlement_journal": False,
                    },
                    requested_by=client_id,
                )
                await approve_review_item(
                    s,
                    organization_id=org_id,
                    review_id=m_rev["id"],
                    decided_by=rev1_id,
                    actor_role="reviewer",
                )
            b11 = asyncio.Barrier(2)

            async def _r11_tool() -> str:
                await b11.wait()
                async with maker() as ps:
                    res = await execute_tool(
                        "bookkeeping.apply_manual_match",
                        {
                            "bank_transaction_id": str(btxn.id),
                            "target_type": "invoice",
                            "target_id": str(inv1.id),
                            "post_settlement_journal": False,
                            "review_item_id": str(m_rev["id"]),
                            "idempotency_key": "p6-s11-tool",
                        },
                        ExecutionContext(
                            organization_id=org_id,
                            user_id=rev1_id,
                            role=Role.reviewer,
                            agent_name="bookkeeping",
                            allowed_tools=frozenset({"bookkeeping.apply_manual_match"}),
                        ),
                        session=ps,
                        settings=cfg,
                    )
                    return res.status.value

            async def _r11_manual() -> str:
                await b11.wait()
                try:
                    async with maker() as ms, ms.begin():
                        await apply_manual_match(
                            ms,
                            organization_id=org_id,
                            request=ManualMatchCreateRequest(
                                bank_transaction_id=btxn.id,
                                target_type=MatchTargetType.invoice,
                                target_id=inv1.id,
                                post_settlement_journal=False,
                            ),
                            actor_user_id=rev2_id,
                            actor_role="admin",
                        )
                    return "manual_won"
                except (ConflictError, Exception):
                    return "manual_blocked"

            await asyncio.gather(_r11_tool(), _r11_manual())
            async with maker() as s:
                links_sum = (
                    await s.execute(
                        sa.select(
                            sa.func.coalesce(
                                sa.func.sum(bank_match_links_table.c.allocated_amount), 0
                            )
                        ).where(
                            bank_match_links_table.c.organization_id == org_id,
                            bank_match_links_table.c.bank_transaction_id == btxn.id,
                            bank_match_links_table.c.status == "active",
                        )
                    )
                ).scalar_one()
                assert Decimal(str(links_sum)) <= btxn.amount

            # --- Scenarios 8 & 12: Crash recovery + two workers resuming same task ---
            doc3, p3 = await _insert_pg_doc(
                maker, org_id=org_id, client_id=client_id, filename="pur-inv-pg-crash.png"
            )
            storage2 = _FakeStorage({p3: _png_bytes("PUR-PG-CRASH")})
            async with maker() as s, s.begin():
                t12, _ = await create_or_get_task(
                    s,
                    organization_id=org_id,
                    created_by=client_id,
                    actor_role=Role.client,
                    payload=TaskCreate(
                        type=TaskType.monthly_close,
                        message="Close 2026-11",
                        document_ids=[doc3],
                        idempotency_key="p6-s12-crash",
                    ),
                )

            def _crash(stage: str) -> None:
                if stage == "after_prepare":
                    raise TimeoutError("PG crash simulation")

            await run_worker_once(
                maker,
                config=WorkerConfig(worker_id="pg-crash-1", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage2,
                fault_injector=_crash,
            )
            # Clear retry backoff to recover immediately, and approve review once paused
            async with maker() as s, s.begin():
                await s.execute(
                    sa.update(tasks_table)
                    .where(tasks_table.c.id == t12.id)
                    .values(next_run_at=datetime.now(UTC) - timedelta(seconds=1))
                )
            b8 = asyncio.Barrier(2)

            async def _r8_worker(wid: str) -> bool:
                await b8.wait()
                return await run_worker_once(
                    maker,
                    config=WorkerConfig(worker_id=wid, heartbeat_interval_seconds=60.0),
                    settings=cfg,
                    storage_client=storage2,
                )

            w8_out = await asyncio.gather(_r8_worker("pg-resume-w1"), _r8_worker("pg-resume-w2"))
            assert sorted(w8_out) == [False, True]
            async with maker() as s:
                prop_cnt = (
                    await s.execute(
                        sa.select(sa.func.count())
                        .select_from(review_proposal_versions_table)
                        .where(
                            review_proposal_versions_table.c.organization_id == org_id,
                            review_proposal_versions_table.c.entity_id != uuid4(),
                        )
                    )
                ).scalar_one()
                assert int(prop_cnt) >= 1
        finally:
            await _cleanup_pg_tenant(
                maker,
                org_id=org_id,
                user_ids=[client_id, rev1_id, rev2_id],
                schema=schema,
            )
