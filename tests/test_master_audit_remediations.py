"""Regression tests for Master Engineering Audit & Remediation (Fixes H1-H6)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.agents.verifier.verifier import verify_task_execution
from backend.auth.dependencies import (
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
    VerifiedJwtIdentity,
    get_verified_jwt_identity,
)
from backend.core.config import Settings, get_settings
from backend.db.bookkeeping.accounting import (
    update_accounting_expense_fields,
    update_accounting_invoice_fields,
)
from backend.db.bookkeeping.masters import (
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.tables import (
    accounting_invoices_table,
)
from backend.db.document_extractions import (
    document_extractions_table,
    get_document_extraction_by_id,
)
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.reviews import approve_review_item, create_or_get_review_item
from backend.db.runtime.tables import review_items_table
from backend.db.runtime.tasks import (
    create_or_get_task,
    get_task_row,
)
from backend.integrations.supabase_storage import DownloadedObject
from backend.main import create_app
from backend.rules.bookkeeping.accounting_rules import build_expense_posting_lines
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    AccountingInvoiceWorkflowStatus,
    ExpenseClassification,
    ExpenseCreate,
    ExpenseFromExtractionRequest,
    FinancialPeriodCreate,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    ExtractionValidationStatus,
    PartyInfo,
)
from backend.schemas.reviews import ReviewCategory
from backend.schemas.shared.enums import (
    DocumentKind,
    DocumentStatus,
    Role,
    TaskStatus,
    TaskType,
)
from backend.schemas.shared.tasks import TaskCreate
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    create_accounting_expense,
    create_accounting_invoice,
    create_expense_from_extraction,
    post_accounting_expense,
    revalidate_accounting_invoice,
)
from backend.tools.bookkeeping.approval import (
    _invoice_payload_snapshot,
    verify_expense_posting_approval,
    verify_invoice_posting_approval,
)
from backend.tools.bookkeeping.schemas import (
    BookkeepingPostExpenseToolInput,
    BookkeepingPostInvoiceToolInput,
)
from backend.tools.framework import ExecutionContext
from backend.workers import WorkerConfig, run_worker_once
from tests.helpers.fake_pg_session import SqliteAsyncSession


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _settings(**overrides: Any) -> Settings:
    params: dict[str, Any] = {
        "AUTH_MODE": "dev",
        "LLM_MODE": "fake",
        "DB_SCHEMA": "relay_test",
        "_env_file": None,
    }
    params.update(overrides)
    return Settings(**params)


def _session_factory(session: SqliteAsyncSession) -> Any:
    @asynccontextmanager
    async def _factory() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    return _factory


async def _seed_org_and_users(
    session: SqliteAsyncSession, *, period: str = "2026-11"
) -> tuple[UUID, UUID, UUID]:
    org_id = DEV_ORGANIZATION_ID
    client_id = DEV_CLIENT_USER_ID
    reviewer_id = DEV_REVIEWER_USER_ID
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    async with session.begin():
        await session.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name="Audit Remediation Traders",
                gstin=_gstin("29AABCA1234A1Z"),
                state_code="29",
                business_type="pvt_ltd",
                filing_frequency="monthly",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        await session.execute(
            sa.insert(user_profiles_table).values(
                [
                    {
                        "id": client_id,
                        "organization_id": org_id,
                        "role": "client",
                        "display_name": "Audit Client",
                        "email": "client@audit.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": reviewer_id,
                        "organization_id": None,
                        "role": "reviewer",
                        "display_name": "Audit Reviewer",
                        "email": "reviewer@audit.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )
        await seed_default_chart_of_accounts(session, organization_id=org_id, currency="INR")
        await create_financial_period(
            session,
            organization_id=org_id,
            payload=FinancialPeriodCreate(period_code=period),
            actor_user_id=reviewer_id,
            actor_role="reviewer",
        )
    return org_id, client_id, reviewer_id


# ---------------------------------------------------------------------------
# H1: POST /api/v1/onboarding/logo storage upload keyword parity (`path=`)
# ---------------------------------------------------------------------------


def test_h1_onboarding_logo_upload_passes_exact_path_kwarg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class _StrictSignatureStorageClient:
        def __init__(self, settings: Settings) -> None:
            self.settings = settings

        async def __aenter__(self) -> _StrictSignatureStorageClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def upload_object(
            self,
            path: str,
            content: bytes,
            content_type: str,
            *,
            upsert: bool = False,
        ) -> str:
            calls.append(
                {
                    "path": path,
                    "size": len(content),
                    "content_type": content_type,
                    "upsert": upsert,
                }
            )
            return path

    monkeypatch.setattr(
        "backend.api.routes.onboarding.SupabaseStorageClient",
        _StrictSignatureStorageClient,
    )

    cfg = _settings(
        SUPABASE_URL="https://example.supabase.co",
        SUPABASE_SECRET_KEY="test-secret-key",
        DB_SCHEMA="relay_prod",
    )
    user_id = uuid4()
    app = create_app(cfg)
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_verified_jwt_identity] = lambda: VerifiedJwtIdentity(
        user_id=user_id,
        email="founder@biz.in",
        email_verified=True,
        full_name="Founder",
        auth_provider="google",
    )
    client = TestClient(app)

    minimal_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
        b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    )
    resp = client.post(
        "/api/v1/onboarding/logo",
        files={"file": ("brand.png", minimal_png, "image/png")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["logo_storage_path"].startswith(f"relay_prod/onboarding/{user_id}/")
    assert len(calls) == 1
    assert calls[0]["path"] == body["logo_storage_path"]
    assert calls[0]["content_type"] == "image/png"


# ---------------------------------------------------------------------------
# H2: Full invoice/expense approval snapshots & revalidate invalidation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_h2_snapshot_tamper_invalidation_and_revalidate_invalidation() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        org_id, client_id, reviewer_id = await _seed_org_and_users(session)
        ctx = ExecutionContext(
            organization_id=org_id,
            user_id=reviewer_id,
            role=Role.reviewer,
            agent_name="bookkeeping",
            allowed_tools=frozenset({"bookkeeping.post_approved_invoice"}),
            auth_mode="dev",
        )

        # 1. Invoice approval hash covers cess_total / round_off / lines / currency
        async with session.begin():
            inv = await create_accounting_invoice(
                session,
                organization_id=org_id,
                payload=AccountingInvoiceCreate(
                    direction="purchase",
                    invoice_number="H2-INV-01",
                    invoice_date=date(2026, 11, 5),
                    period="2026-11",
                    party=PartyInfo(
                        name="Cess Supplier",
                        gstin=_gstin("29AABCS1429B1Z"),
                        state_code="29",
                    ),
                    taxable_total=Decimal("1000.00"),
                    cgst_total=Decimal("90.00"),
                    sgst_total=Decimal("90.00"),
                    igst_total=Decimal("0.00"),
                    cess_total=Decimal("20.00"),
                    round_off=Decimal("0.00"),
                    grand_total=Decimal("1200.00"),
                    lines=[
                        AccountingInvoiceLineInput(
                            description="Carbonated beverage supply",
                            quantity=Decimal("1"),
                            unit_price=Decimal("1000.00"),
                            taxable_value=Decimal("1000.00"),
                            gst_rate=Decimal("18.00"),
                            cgst=Decimal("90.00"),
                            sgst=Decimal("90.00"),
                        )
                    ],
                ),
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            inv = await revalidate_accounting_invoice(
                session,
                organization_id=org_id,
                invoice_id=inv.id,
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            inv = await update_accounting_invoice_fields(
                session,
                organization_id=org_id,
                invoice_id=inv.id,
                updates={"workflow_status": AccountingInvoiceWorkflowStatus.approved.value},
                actor_user_id=reviewer_id,
                actor_role="reviewer",
                event_type="invoice.approved",
            )
            rev_row, _ = await create_or_get_review_item(
                session,
                organization_id=org_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv.id,
                kind="invoice_approval",
                summary="Approve H2-INV-01",
                evidence={},
                suggested_action="Approve",
                proposed_payload=_invoice_payload_snapshot(inv),
                requested_by=client_id,
                review_category=ReviewCategory.invoice_approval,
            )
            await approve_review_item(
                session,
                organization_id=org_id,
                review_id=rev_row["id"],
                decided_by=reviewer_id,
                actor_role="reviewer",
            )

        # Mutate ONLY round_off and cess_total in DB without touching grand_total/taxable_total
        async with session.begin():
            await update_accounting_invoice_fields(
                session,
                organization_id=org_id,
                invoice_id=inv.id,
                updates={
                    "cess_total": Decimal("19.00"),
                    "round_off": Decimal("1.00"),
                },
                actor_user_id=reviewer_id,
                actor_role="reviewer",
                event_type="invoice.corrected",
            )
        async with session.begin():
            check_res = await verify_invoice_posting_approval(
                session,
                BookkeepingPostInvoiceToolInput(invoice_id=inv.id, idempotency_key="h2-inv-chk"),
                ctx,
            )
        assert check_res.approved is False
        assert "changed after approval" in check_res.reason.lower()

        # 2. revalidate_accounting_invoice invalidates unconsumed approved review when downgraded
        async with session.begin():
            inv2 = await create_accounting_invoice(
                session,
                organization_id=org_id,
                payload=AccountingInvoiceCreate(
                    direction="sales",
                    invoice_number="H2-REVAL-01",
                    invoice_date=date(2026, 11, 6),
                    period="2026-11",
                    party=PartyInfo(
                        name="Reval Buyer",
                        gstin=_gstin("27AABCR1234A1Z"),
                        state_code="27",
                    ),
                    taxable_total=Decimal("500.00"),
                    igst_total=Decimal("90.00"),
                    grand_total=Decimal("590.00"),
                    lines=[
                        AccountingInvoiceLineInput(
                            description="Consulting",
                            quantity=Decimal("1"),
                            unit_price=Decimal("500.00"),
                            taxable_value=Decimal("500.00"),
                            gst_rate=Decimal("18.00"),
                            igst=Decimal("90.00"),
                        )
                    ],
                ),
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            inv2 = await update_accounting_invoice_fields(
                session,
                organization_id=org_id,
                invoice_id=inv2.id,
                updates={"workflow_status": AccountingInvoiceWorkflowStatus.approved.value},
                actor_user_id=reviewer_id,
                actor_role="reviewer",
                event_type="invoice.approved",
            )
            rev2, _ = await create_or_get_review_item(
                session,
                organization_id=org_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv2.id,
                kind="invoice_approval",
                summary="Approve H2-REVAL-01",
                evidence={},
                suggested_action="Approve",
                proposed_payload=_invoice_payload_snapshot(inv2),
                requested_by=client_id,
                review_category=ReviewCategory.invoice_approval,
            )
            await approve_review_item(
                session,
                organization_id=org_id,
                review_id=rev2["id"],
                decided_by=reviewer_id,
                actor_role="reviewer",
            )
            # Introduce arithmetic mismatch so revalidate transitions out of approved
            await session.execute(
                sa.update(accounting_invoices_table)
                .where(accounting_invoices_table.c.id == inv2.id)
                .values(grand_total=Decimal("999.00"))
            )
            reval_out = await revalidate_accounting_invoice(
                session,
                organization_id=org_id,
                invoice_id=inv2.id,
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            assert reval_out.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
        async with session.begin():
            rev2_after = (
                (
                    await session.execute(
                        sa.select(review_items_table).where(review_items_table.c.id == rev2["id"])
                    )
                )
                .mappings()
                .one()
            )
            assert rev2_after["status"] == "invalidated"

        # 3. Expense approval hash covers cgst / cess / round_off / currency / is_business
        async with session.begin():
            exp = await create_accounting_expense(
                session,
                organization_id=org_id,
                payload=ExpenseCreate(
                    vendor_name="Cafe Cess",
                    expense_date=date(2026, 11, 7),
                    taxable_amount=Decimal("100.00"),
                    cgst_amount=Decimal("5.00"),
                    sgst_amount=Decimal("5.00"),
                    cess_amount=Decimal("2.00"),
                    round_off=Decimal("-0.20"),
                    total_amount=Decimal("111.80"),
                ),
                actor_user_id=client_id,
                actor_role="client",
            )
            exp = await approve_accounting_expense(
                session,
                organization_id=org_id,
                expense_id=exp.id,
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            await update_accounting_expense_fields(
                session,
                organization_id=org_id,
                expense_id=exp.id,
                updates={"cgst_amount": Decimal("6.00"), "sgst_amount": Decimal("4.00")},
                actor_user_id=reviewer_id,
                actor_role="reviewer",
                event_type="expense.edited",
            )
        async with session.begin():
            exp_chk = await verify_expense_posting_approval(
                session,
                BookkeepingPostExpenseToolInput(expense_id=exp.id, idempotency_key="h2-exp-chk"),
                ctx,
            )
        assert exp_chk.approved is False
        assert "changed after approval" in exp_chk.reason.lower()
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# H3: Step 4 monthly close re-evaluates fresh on resume after blocker review
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_h3_monthly_close_blocker_resume_runs_fresh_iteration() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    factory = _session_factory(session)
    cfg = _settings()

    class _NoopStorage:
        async def download_object(self, path: str) -> DownloadedObject:
            raise AssertionError(f"Unexpected download for {path}")

    try:
        org_id, client_id, reviewer_id = await _seed_org_and_users(session, period="2026-11")
        async with session.begin():
            blocker_exp = await create_accounting_expense(
                session,
                organization_id=org_id,
                payload=ExpenseCreate(
                    vendor_name="Blocker Coffee Co",
                    expense_date=date(2026, 11, 5),
                    period="2026-11",
                    taxable_amount=Decimal("100.00"),
                    total_amount=Decimal("100.00"),
                    expense_classification=ExpenseClassification.ambiguous,
                    is_business_expense=False,
                    category_confidence=0.40,
                ),
                actor_user_id=client_id,
                actor_role="client",
            )
            task_row, _ = await create_or_get_task(
                session,
                organization_id=org_id,
                created_by=client_id,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    period="2026-11",
                    message="Close 2026-11",
                    document_ids=[],
                    idempotency_key="h3-close-loop-1",
                ),
            )

        # Pass 1: Created by client -> pauses for staff authorization
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="h3-w0", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=_NoopStorage(),
            )
            is True
        )
        async with session.begin():
            auth_rev = (
                (
                    await session.execute(
                        sa.select(review_items_table).where(
                            review_items_table.c.task_id == task_row.id,
                            review_items_table.c.action_type == "bookkeeping.run_monthly_close",
                        )
                    )
                )
                .mappings()
                .one()
            )
            await approve_review_item(
                session,
                organization_id=org_id,
                review_id=auth_rev["id"],
                decided_by=reviewer_id,
                actor_role="reviewer",
                notes="Authorize staff execution",
            )

        # Pass 2: Step 4 runs iter-0, sees pending review -> waiting_approval + close blocker review
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="h3-w1", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=_NoopStorage(),
            )
            is True
        )
        async with session.begin():
            t1 = await get_task_row(session, organization_id=org_id, task_id=task_row.id)
            assert t1 is not None
            assert t1["status"] == TaskStatus.waiting_approval.value
            blocker_rev = (
                (
                    await session.execute(
                        sa.select(review_items_table).where(
                            review_items_table.c.task_id == task_row.id,
                            review_items_table.c.action_type
                            == "bookkeeping.resolve_close_blockers",
                        )
                    )
                )
                .mappings()
                .one()
            )
            # Resolve the pending expense classification review (personal -> excluded from GL)
            # and approve the close blocker -> task re-queues for fresh close iteration.
            await approve_accounting_expense(
                session,
                organization_id=org_id,
                expense_id=blocker_exp.id,
                actor_user_id=reviewer_id,
                actor_role="reviewer",
                classification=ExpenseClassification.personal,
                sync_shared_review=False,
            )
            await approve_review_item(
                session,
                organization_id=org_id,
                review_id=blocker_rev["id"],
                decided_by=reviewer_id,
                actor_role="reviewer",
                notes="Pending blocker resolved cleanly",
            )

        # Pass 3: Resumed task MUST run iter-1 (not replay stale needs_review iter-0!) and complete
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="h3-w2", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=_NoopStorage(),
            )
            is True
        )
        async with session.begin():
            t2 = await get_task_row(session, organization_id=org_id, task_id=task_row.id)
            assert t2 is not None
            assert t2["status"] == TaskStatus.completed.value
            assert t2["summary_output"]["close_summary"]["outcome_status"] == "ready_to_close"
            assert t2["summary_output"]["close_summary"]["period_closed"] is True
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# H4 & H5: Worker shutdown CancelledError race & heartbeat failure resilience
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_h4_shutdown_race_when_execute_task_cancels_before_heartbeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    factory = _session_factory(session)
    cfg = _settings()
    try:
        org_id, client_id, _ = await _seed_org_and_users(session)
        async with session.begin():
            t_row, _ = await create_or_get_task(
                session,
                organization_id=org_id,
                created_by=client_id,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    period="2026-11",
                    idempotency_key="h4-race-1",
                ),
            )

        stop_event = asyncio.Event()

        async def _racing_execute_task(*args: Any, **kwargs: Any) -> Any:
            _ = args, kwargs
            stop_event.set()
            # Raise CancelledError immediately before _heartbeat_loop wakes to set cancel_reason
            raise asyncio.CancelledError

        monkeypatch.setattr("backend.workers.polling_worker.execute_task", _racing_execute_task)
        await run_worker_once(
            factory,
            config=WorkerConfig(worker_id="h4-w1", mode="tasks", heartbeat_interval_seconds=60.0),
            settings=cfg,
            stop_event=stop_event,
        )
        async with session.begin():
            final = await get_task_row(session, organization_id=org_id, task_id=t_row.id)
            assert final is not None
            assert final["status"] == TaskStatus.queued.value
            assert final["interruption_count"] == 1
            assert final["locked_by"] is None
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_h5_heartbeat_transient_recovery_and_persistent_lease_loss_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Part 1: Single transient OperationalError on heartbeat recovers cleanly
    s1 = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    f1 = _session_factory(s1)
    cfg = _settings()
    try:
        org_id, client_id, _ = await _seed_org_and_users(s1)
        async with s1.begin():
            t1, _ = await create_or_get_task(
                s1,
                organization_id=org_id,
                created_by=client_id,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    period="2026-11",
                    idempotency_key="h5-transient-1",
                ),
            )

        from backend.workers import polling_worker as pw

        orig_hb = pw.heartbeat_task_lease
        hb_calls = 0

        async def _flaky_hb(*args: Any, **kwargs: Any) -> tuple[bool, bool]:
            nonlocal hb_calls
            hb_calls += 1
            if hb_calls == 1:
                raise OperationalError("SELECT 1", {}, Exception("transient db hiccup"))
            return await orig_hb(*args, **kwargs)

        async def _patient_execute_task(*args: Any, **kwargs: Any) -> Any:
            _ = args, kwargs
            while hb_calls < 2:
                await asyncio.sleep(0.02)
            return None

        monkeypatch.setattr(pw, "heartbeat_task_lease", _flaky_hb)
        monkeypatch.setattr(pw, "execute_task", _patient_execute_task)

        await pw.run_worker_once(
            f1,
            config=WorkerConfig(
                worker_id="h5-w1",
                mode="tasks",
                heartbeat_interval_seconds=0.03,
                lease_seconds=2.0,
            ),
            settings=cfg,
        )
        assert hb_calls >= 2
    finally:
        await s1.close()

    # Part 2: Persistent heartbeat failure past lease threshold cancels exec_task_coro as lease_lost
    s2 = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    f2 = _session_factory(s2)
    try:
        org_id2, client_id2, _ = await _seed_org_and_users(s2)
        async with s2.begin():
            t2, _ = await create_or_get_task(
                s2,
                organization_id=org_id2,
                created_by=client_id2,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    period="2026-11",
                    idempotency_key="h5-fatal-1",
                ),
            )

        from backend.workers import polling_worker as pw

        async def _always_fail_hb(*args: Any, **kwargs: Any) -> tuple[bool, bool]:
            _ = args, kwargs
            raise OperationalError("SELECT 1", {}, Exception("db down"))

        exec_cancelled = False

        async def _long_execute_task(*args: Any, **kwargs: Any) -> Any:
            nonlocal exec_cancelled
            _ = args, kwargs
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                exec_cancelled = True
                raise

        monkeypatch.setattr(pw, "heartbeat_task_lease", _always_fail_hb)
        monkeypatch.setattr(pw, "execute_task", _long_execute_task)

        await pw.run_worker_once(
            f2,
            config=WorkerConfig(
                worker_id="h5-w2",
                mode="tasks",
                heartbeat_interval_seconds=0.03,
                lease_seconds=0.15,
            ),
            settings=cfg,
        )
        assert exec_cancelled is True
        async with s2.begin():
            row2 = await get_task_row(s2, organization_id=org_id2, task_id=t2.id)
            assert row2 is not None
            # lease_lost MUST NOT permanently cancel the task
            assert row2["status"] in (TaskStatus.planning.value, TaskStatus.running.value)
    finally:
        await s2.close()


# ---------------------------------------------------------------------------
# H6: Expense receipt cess_total & round_off preserved through posting & Verifier
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_h6_expense_cess_and_round_off_extraction_posting_and_verifier() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        org_id, client_id, reviewer_id = await _seed_org_and_users(session)
        doc_id = uuid4()
        now = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
        async with session.begin():
            await session.execute(
                sa.insert(documents_table).values(
                    id=doc_id,
                    organization_id=org_id,
                    client_uploaded_by=client_id,
                    client_uploader_role="client",
                    kind=DocumentKind.invoice.value,
                    status=DocumentStatus.processed.value,
                    original_filename="fuel_receipt.png",
                    content_type="image/png",
                    size_bytes=100,
                    storage_path=f"{org_id}/fuel.png",
                    uploaded_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            ext_id = uuid4()
            await session.execute(
                sa.insert(document_extractions_table).values(
                    id=ext_id,
                    document_id=doc_id,
                    organization_id=org_id,
                    idempotency_key=f"ext-{ext_id}",
                    content_sha256="a" * 64,
                    extractor_version="test-v1",
                    llm_mode="fake",
                    model_id="fake-gemini",
                    prompt_version="v1",
                    status="completed",
                    doc_type=BookkeepingDocType.expense_receipt.value,
                    extraction_method="fake",
                    ocr_used=False,
                    raw_extracted_payload={
                        "merchant_name": "Fuel & Beverage Co",
                        "receipt_date": "2026-11-10",
                        "period": "2026-11",
                        "taxable_total": "100.00",
                        "cgst_total": "9.00",
                        "sgst_total": "9.00",
                        "igst_total": "0.00",
                        "cess_total": "2.00",
                        "round_off": "-0.35",
                        "grand_total": "119.65",
                        "currency": "INR",
                        "category_confidence": 0.99,
                    },
                    extracted_payload={
                        "merchant_name": "Fuel & Beverage Co",
                        "receipt_date": "2026-11-10",
                        "period": "2026-11",
                        "taxable_total": "100.00",
                        "cgst_total": "9.00",
                        "sgst_total": "9.00",
                        "igst_total": "0.00",
                        "cess_total": "2.00",
                        "round_off": "-0.35",
                        "grand_total": "119.65",
                        "currency": "INR",
                        "category_confidence": 0.99,
                    },
                    field_confidences={},
                    source_evidence={},
                    validation_status=ExtractionValidationStatus.valid.value,
                    validation_errors=[],
                    validation_warnings=[],
                    attempt_count=1,
                    overall_confidence=Decimal("0.9900"),
                    correction_history=[],
                    created_at=now,
                    updated_at=now,
                )
            )
            ext = await get_document_extraction_by_id(
                session, organization_id=org_id, extraction_id=ext_id
            )
            assert ext is not None
            exp = await create_expense_from_extraction(
                session,
                organization_id=org_id,
                request=ExpenseFromExtractionRequest(extraction_id=ext.id),
                actor_user_id=client_id,
                actor_role="client",
            )
            assert exp.cess_amount == Decimal("2.00")
            assert exp.round_off == Decimal("-0.35")
            assert exp.total_amount == Decimal("119.65")

            exp = await approve_accounting_expense(
                session,
                organization_id=org_id,
                expense_id=exp.id,
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            posted_exp, journal = await post_accounting_expense(
                session,
                organization_id=org_id,
                expense_id=exp.id,
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            assert posted_exp.workflow_status.value == "posted"
            assert journal.total_debit == Decimal("120.00")
            assert journal.total_credit == Decimal("120.00")

            # Also verify positive round_off balancing
            pos_lines = build_expense_posting_lines(
                is_business_expense=True,
                taxable_amount=Decimal("100.00"),
                gst_total=Decimal("18.00"),
                cess_amount=Decimal("2.00"),
                round_off=Decimal("0.40"),
                total_amount=Decimal("120.40"),
                party_id=None,
                expense_account_id=uuid4(),
                drawings_account_id=uuid4(),
                input_gst_account_id=uuid4(),
                payment_account_id=uuid4(),
                rounding_account_id=uuid4(),
                memo_prefix="PosRound",
            )
            assert sum(ln.debit for ln in pos_lines) == Decimal("120.40")
            assert sum(ln.credit for ln in pos_lines) == Decimal("120.40")

            task_row, _ = await create_or_get_task(
                session,
                organization_id=org_id,
                created_by=client_id,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    period="2026-11",
                    document_ids=[doc_id],
                    idempotency_key="h6-verify-1",
                ),
            )

        async with session.begin():
            verdict = await verify_task_execution(
                session,
                organization_id=org_id,
                task_id=task_row.id,
                target_period="2026-11",
            )
        doc_chk = next(c for c in verdict.checks if c.name == "document_accounting_consistency")
        assert doc_chk.passed is True, doc_chk.detail
    finally:
        await session.close()
