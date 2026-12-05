"""Offline E2E, security, recovery, Verifier, and worker tests for the shared platform runtime."""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend.agents.verifier.verifier import verify_task_execution
from backend.auth.dependencies import (
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import BadRequestError, ConflictError, ForbiddenError
from backend.db.bookkeeping.accounting import (
    get_accounting_invoice,
    list_accounting_invoices,
)
from backend.db.bookkeeping.masters import (
    close_financial_period,
    create_account,
    create_financial_period,
    get_financial_period_by_code,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.masters import (
    create_review_item as create_bk_review_item,
)
from backend.db.bookkeeping.masters import (
    decide_review_item as decide_bk_review_item,
)
from backend.db.bookkeeping.reconciliation import create_bank_account
from backend.db.bookkeeping.tables import (
    accounting_invoices_table,
    bank_match_links_table,
    bank_transactions_table,
)
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.reviews import (
    create_or_get_review_item,
    decide_review_item,
    verify_and_consume_review_approval,
)
from backend.db.runtime.tables import (
    review_items_table,
    tasks_table,
    tool_executions_table,
    utcnow,
)
from backend.db.runtime.tasks import (
    StaleTaskLeaseError,
    claim_next_task,
    create_or_get_task,
    heartbeat_task_lease,
    list_workflow_checkpoints,
    update_task_progress,
)
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import DownloadedObject
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountCreate,
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    AccountType,
    BookkeepingReviewDecisionRequest,
    BookkeepingReviewStatus,
    FinancialPeriodCreate,
    FinancialPeriodStatus,
    NormalBalance,
)
from backend.schemas.bookkeeping import PartyInfo
from backend.schemas.reconciliation import BankAccountCreate
from backend.schemas.shared.enums import DocumentKind, ReviewStatus, Role, TaskStatus, TaskType
from backend.schemas.shared.reviews import ReviewDecision
from backend.schemas.shared.tasks import TaskCreate
from backend.services.bookkeeping.accounting import (
    approve_accounting_invoice,
    create_accounting_invoice,
)
from backend.services.bookkeeping.reconciliation import (
    import_csv_bank_statement,
)
from backend.tools.framework import (
    ExecutionContext,
    ToolExecutionStatus,
    ToolRegistry,
    ToolRisk,
    ToolSpec,
    execute_tool,
)
from backend.workers import WorkerConfig, run_worker_once
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = DEV_ORGANIZATION_ID
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = DEV_CLIENT_USER_ID
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")
REVIEWER = DEV_REVIEWER_USER_ID
ADMIN = DEV_ADMIN_USER_ID


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _png_bytes(label: str) -> bytes:
    img = Image.new("RGB", (240, 80), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((10, 20), label, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeStorage:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = dict(objects)

    async def download_object(self, path: str, *, max_bytes: int = 10_485_760) -> DownloadedObject:
        del max_bytes
        raw = self._objects[path]
        return DownloadedObject(
            bucket="documents",
            path=path,
            content_type="image/png",
            size_bytes=len(raw),
            content=raw,
        )


def _session_factory(session: SqliteAsyncSession):
    @asynccontextmanager
    async def _ctx() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    return _ctx


def _settings(auth_mode: str = "dev") -> Settings:
    return Settings(
        AUTH_MODE=auth_mode,  # type: ignore[arg-type]
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:secret_pw_never_leak@localhost:5432/postgres",
        SUPABASE_SECRET_KEY="sb_secret_runtime_test_only",
        _env_file=None,
    )


async def _seed_base_tenants(session: SqliteAsyncSession) -> None:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Sharma Traders Pvt Ltd",
                    "gstin": _gstin("29AABCS1429B1Z"),
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Other Tenant LLP",
                    "gstin": _gstin("27AABCO1234K1Z"),
                    "state_code": "27",
                    "business_type": "llp",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await session.execute(
        sa.insert(user_profiles_table).values(
            [
                {
                    "id": CLIENT_A,
                    "organization_id": ORG_A,
                    "role": "client",
                    "display_name": "Client A",
                    "email": "client-a@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": CLIENT_B,
                    "organization_id": ORG_B,
                    "role": "client",
                    "display_name": "Client B",
                    "email": "client-b@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer",
                    "email": "reviewer@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ADMIN,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Admin",
                    "email": "admin@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    async with session.begin():
        await seed_default_chart_of_accounts(session, organization_id=ORG_A)
        await create_financial_period(
            session,
            organization_id=ORG_A,
            payload=FinancialPeriodCreate(period_code="2026-11"),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await seed_default_chart_of_accounts(session, organization_id=ORG_B)


async def _insert_doc(
    session: SqliteAsyncSession,
    *,
    org_id: UUID,
    uploader_id: UUID,
    filename: str,
    kind: DocumentKind = DocumentKind.invoice,
    is_staff: bool = False,
) -> tuple[UUID, str]:
    doc_id = uuid4()
    now = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    path = f"relay_sanjeet/{org_id}/{doc_id}/{filename}"
    await session.execute(
        sa.insert(documents_table).values(
            id=doc_id,
            organization_id=org_id,
            client_uploaded_by=None if is_staff else uploader_id,
            client_uploader_role=None if is_staff else "client",
            staff_uploaded_by=uploader_id if is_staff else None,
            staff_uploader_role="reviewer" if is_staff else None,
            kind=kind.value,
            storage_path=path,
            status="uploaded",
            original_filename=filename,
            content_type="image/png",
            size_bytes=1000,
            uploaded_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()
    return doc_id, path


def _http_client(session: SqliteAsyncSession, *, auth_mode: str = "dev") -> TestClient:
    cfg = _settings(auth_mode=auth_mode)
    app = create_app(settings=cfg)
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


async def test_e2e_client_task_pause_human_approve_worker_resume_and_sse_replay() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_base_tenants(session)
        inv_doc, inv_path = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="pur-inv-104.png"
        )
        exp_doc, exp_path = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="upi-coffee-receipt.png"
        )
        other_doc, _ = await _insert_doc(
            session, org_id=ORG_B, uploader_id=CLIENT_B, filename="orgb-inv.png"
        )

        storage = _FakeStorage(
            {inv_path: _png_bytes("PUR-104"), exp_path: _png_bytes("UPI COFFEE")}
        )
        cfg = _settings()
        http = _http_client(session)

        # Cross-tenant document_ids rejected cleanly
        cross_resp = http.post(
            "/api/v1/tasks",
            json={
                "type": "monthly_close",
                "message": "Close 2026-11",
                "document_ids": [str(other_doc)],
                "idempotency_key": "cross-doc-1",
            },
        )
        assert cross_resp.status_code == 404

        # Client enqueues monthly close task -> queued (never ran inline on FastAPI request)
        create_resp = http.post(
            "/api/v1/tasks",
            json={
                "type": "monthly_close",
                "message": "Process uploaded docs and close 2026-11",
                "document_ids": [str(inv_doc), str(exp_doc)],
                "idempotency_key": "e2e-close-1",
            },
        )
        assert create_resp.status_code == 202
        task_id = UUID(create_resp.json()["id"])
        assert create_resp.json()["status"] == "queued"

        # Worker pass 1: client context extracts & stages drafts, then pauses in waiting_approval
        factory = _session_factory(session)
        worked_1 = await run_worker_once(
            factory,
            config=WorkerConfig(worker_id="w-1", heartbeat_interval_seconds=60.0),
            settings=cfg,
            storage_client=storage,
        )
        assert worked_1 is True

        detail_1 = http.get(f"/api/v1/tasks/{task_id}")
        assert detail_1.status_code == 200
        assert detail_1.json()["status"] == "waiting_approval"

        revs = http.get(f"/api/v1/reviews?task_id={task_id}").json()
        assert revs["total"] == 2
        assert all(r["status"] == "pending" for r in revs["items"])

        # Client cannot approve own review items -> 403
        for item in revs["items"]:
            assert (
                http.post(
                    f"/api/v1/reviews/{item['id']}/decide",
                    json={"status": "approved", "decision": {"notes": "self attempt"}},
                ).status_code
                == 403
            )

        # Reviewer approves first item -> second still pending, task stays waiting_approval
        r_first = http.post(
            f"/api/v1/reviews/{revs['items'][0]['id']}/decide",
            headers={"X-Dev-Role": "reviewer"},
            json={"status": "approved", "decision": {"notes": "ok 1"}},
        )
        assert r_first.status_code == 200
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "waiting_approval"

        # Reviewer approves second item -> task automatically requeues to queued
        r_second = http.post(
            f"/api/v1/reviews/{revs['items'][1]['id']}/decide",
            headers={"X-Dev-Role": "reviewer"},
            json={"status": "approved", "decision": {"notes": "ok 2"}},
        )
        assert r_second.status_code == 200
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "queued"

        # Worker pass 2: consumes single-use approvals, posts GL, closes period,
        # verifies & simulates.
        worked_2 = await run_worker_once(
            factory,
            config=WorkerConfig(worker_id="w-2", heartbeat_interval_seconds=60.0),
            settings=cfg,
            storage_client=storage,
        )
        assert worked_2 is True

        detail_2 = http.get(f"/api/v1/tasks/{task_id}").json()
        assert detail_2["status"] == "completed"
        assert detail_2["summary_output"]["verifier"]["passed"] is True
        assert len(detail_2["simulated_actions"]) == 1
        assert "secret_pw_never_leak" not in json.dumps(detail_2)

        async with session.begin():
            fp = await get_financial_period_by_code(
                session, organization_id=ORG_A, period_code="2026-11"
            )
            assert fp is not None
            assert fp.status == FinancialPeriodStatus.closed

        # Operational routes: /runs, /tools, /reviews/{id}/history, and SSE Last-Event-ID replay
        runs = http.get(f"/api/v1/tasks/{task_id}/runs").json()
        assert {r["agent_name"] for r in runs} >= {
            "supervisor",
            "intake",
            "bookkeeping",
            "verifier",
        }

        tools = http.get(f"/api/v1/tasks/{task_id}/tools").json()
        assert len(tools) >= 5
        assert all(t["status"] in ("succeeded", "replayed") for t in tools)

        hist = http.get(f"/api/v1/reviews/{revs['items'][0]['id']}/history").json()
        assert hist["review"]["consumed_at"] is not None
        assert hist["review"]["consumed_by_execution_id"] is not None
        assert len(hist["audit_events"]) >= 3

        sse_all = http.get(f"/api/v1/tasks/{task_id}/events")
        assert sse_all.status_code == 200
        lines = [line for line in sse_all.text.splitlines() if line.startswith("id:")]
        all_ids = [int(line.split(":", 1)[1].strip()) for line in lines]
        assert all_ids == sorted(all_ids)
        assert len(all_ids) >= 8

        replay = http.get(
            f"/api/v1/tasks/{task_id}/events",
            headers={"Last-Event-ID": str(all_ids[2])},
        )
        replay_ids = [
            int(line.split(":", 1)[1].strip())
            for line in replay.text.splitlines()
            if line.startswith("id:")
        ]
        assert replay_ids == all_ids[3:]
    finally:
        await session.close()


async def test_crash_checkpoint_recovery_single_use_and_payload_tamper_invalidation() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_base_tenants(session)
        inv_doc, inv_path = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="pur-inv-104.png"
        )
        storage = _FakeStorage({inv_path: _png_bytes("PUR-104")})
        cfg = _settings()
        factory = _session_factory(session)

        async with session.begin():
            task_out, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    document_ids=[inv_doc],
                    idempotency_key="crash-test-1",
                ),
            )

        # Simulate worker crash right after checkpoint step 1 (after_intake)
        def _boom_after_intake(stage: str) -> None:
            if stage == "after_intake":
                raise RuntimeError("Simulated worker SIGKILL mid-flight")

        worked_crash = await run_worker_once(
            factory,
            config=WorkerConfig(worker_id="w-crash", heartbeat_interval_seconds=60.0),
            settings=cfg,
            storage_client=storage,
            fault_injector=_boom_after_intake,
        )
        assert worked_crash is True

        async with session.begin():
            cps = await list_workflow_checkpoints(
                session, organization_id=ORG_A, task_id=task_out.id
            )
            assert [c["step_index"] for c in cps] == [0, 1]

        # Re-queue failed crashed task as recovery worker and run without fault ->
        # resumes from step 1.
        await session.execute(
            sa.update(tasks_table)
            .where(tasks_table.c.id == task_out.id)
            .values(
                status="queued",
                locked_by=None,
                lease_expires_at=None,
                next_run_at=datetime.now(UTC),
            )
        )
        await session.commit()

        await run_worker_once(
            factory,
            config=WorkerConfig(worker_id="w-recover", heartbeat_interval_seconds=60.0),
            settings=cfg,
            storage_client=storage,
        )

        # Should pause cleanly for review approval; now approve then verify tamper
        # invalidation & single-use.
        invs, _ = await list_accounting_invoices(session, organization_id=ORG_A, limit=10)
        assert len(invs) == 1
        inv = invs[0]

        revs = (
            (
                await session.execute(
                    sa.select(review_items_table).where(review_items_table.c.task_id == task_out.id)
                )
            )
            .mappings()
            .all()
        )
        assert len(revs) == 1
        rev_id = revs[0]["id"]

        async with session.begin():
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=rev_id,
                decided_by=REVIEWER,
                actor_role="reviewer",
                decision=ReviewDecision(status=ReviewStatus.approved, decision={"notes": "ok"}),
            )

        # Tamper invoice amount AFTER approval -> approval check must invalidate review & deny post!
        async with session.begin():
            await session.execute(
                sa.update(accounting_invoices_table)
                .where(
                    accounting_invoices_table.c.id == inv.id,
                    accounting_invoices_table.c.organization_id == ORG_A,
                )
                .values(grand_total=Decimal("9999.00"))
            )

        rev_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REVIEWER,
            role=Role.reviewer,
            task_id=task_out.id,
            agent_name="bookkeeping",
            allowed_tools=frozenset({"bookkeeping.post_approved_invoice"}),
        )
        tamper_res = await execute_tool(
            "bookkeeping.post_approved_invoice",
            {"invoice_id": str(inv.id)},
            rev_ctx,
            session=session,
            settings=cfg,
        )
        assert tamper_res.status == ToolExecutionStatus.approval_required
        assert "changed after approval" in (tamper_res.error_message or "").lower()

        inv_after = await get_accounting_invoice(session, organization_id=ORG_A, invoice_id=inv.id)
        assert inv_after is not None and inv_after.posted_journal_id is None
    finally:
        await session.close()


async def test_anti_self_approval_expiry_rejection_cancel_and_db_idempotency() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_base_tenants(session)
        doc_id, path = await _insert_doc(
            session,
            org_id=ORG_A,
            uploader_id=REVIEWER,
            filename="pur-inv-104.png",
            is_staff=True,
        )
        storage = _FakeStorage({path: _png_bytes("PUR-104")})
        cfg = _settings()
        factory = _session_factory(session)

        # 1. Reviewer starts task -> reviewer cannot self-approve -> admin rejects ->
        # zero GL postings.
        async with session.begin():
            t1, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=REVIEWER,
                actor_role=Role.reviewer,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    document_ids=[doc_id],
                    idempotency_key="self-app-test-1",
                ),
            )

        await run_worker_once(factory, settings=cfg, storage_client=storage)
        revs = (
            (
                await session.execute(
                    sa.select(review_items_table).where(review_items_table.c.task_id == t1.id)
                )
            )
            .mappings()
            .all()
        )
        assert len(revs) == 1
        rev_id = revs[0]["id"]

        # Self-approval attempt MUST raise ForbiddenError
        with pytest.raises(ForbiddenError, match="own request"):
            async with session.begin():
                await decide_review_item(
                    session,
                    organization_id=ORG_A,
                    review_id=rev_id,
                    decided_by=REVIEWER,
                    actor_role="reviewer",
                    decision=ReviewDecision(status=ReviewStatus.approved),
                )

        # Admin rejects review -> worker resumes -> task fails cleanly without GL posting
        async with session.begin():
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=rev_id,
                decided_by=ADMIN,
                actor_role="admin",
                decision=ReviewDecision(
                    status=ReviewStatus.rejected, decision={"notes": "Bad bill"}
                ),
            )
        await run_worker_once(factory, settings=cfg, storage_client=storage)
        t1_row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == t1.id)))
            .mappings()
            .one()
        )
        assert t1_row["status"] == TaskStatus.failed.value
        assert t1_row["error_code"] == "REVIEW_REJECTED"

        # 2. Expired review TTL rejected with 409 Conflict
        async with session.begin():
            exp_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=uuid4(),
                kind="ttl_test",
                summary="Expiring item",
                evidence={},
                suggested_action="Check",
                proposed_payload={"a": 1},
                requested_by=CLIENT_A,
                ttl_hours=-1.0,
            )
        with pytest.raises(ConflictError, match="expired"):
            async with session.begin():
                await decide_review_item(
                    session,
                    organization_id=ORG_A,
                    review_id=exp_rev["id"],
                    decided_by=REVIEWER,
                    actor_role="reviewer",
                    decision=ReviewDecision(status=ReviewStatus.approved),
                )

        # 3. Single-use approval check blocks second consumption
        target_eid = uuid4()
        async with session.begin():
            su_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="custom.single_use_action",
                entity_type="accounting_invoice",
                entity_id=target_eid,
                kind="single_use",
                summary="Approve once",
                evidence={},
                suggested_action="Approve",
                proposed_payload={"x": "100.00"},
                requested_by=CLIENT_A,
            )
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=su_rev["id"],
                decided_by=REVIEWER,
                actor_role="reviewer",
                decision=ReviewDecision(status=ReviewStatus.approved),
            )
            exec_id_1 = uuid4()
            await session.execute(
                sa.insert(tool_executions_table).values(
                    id=exec_id_1,
                    organization_id=ORG_A,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                    tool_name="bookkeeping.post_approved_invoice",
                    risk_level="consequential",
                    args_hash="a" * 64,
                    status="succeeded",
                    idempotent_replay=False,
                    args_sanitized={},
                    started_at=datetime.now(UTC),
                    created_at=datetime.now(UTC),
                )
            )
            await verify_and_consume_review_approval(
                session,
                organization_id=ORG_A,
                review_id=su_rev["id"],
                expected_action_type="custom.single_use_action",
                expected_entity_type="accounting_invoice",
                expected_entity_id=target_eid,
                live_payload={"x": "100.00"},
                executing_actor_id=REVIEWER,
                consume=True,
                tool_execution_id=exec_id_1,
            )
        with pytest.raises(ConflictError, match="already been consumed"):
            async with session.begin():
                await verify_and_consume_review_approval(
                    session,
                    organization_id=ORG_A,
                    review_id=su_rev["id"],
                    expected_action_type="custom.single_use_action",
                    expected_entity_type="accounting_invoice",
                    expected_entity_id=target_eid,
                    live_payload={"x": "100.00"},
                    executing_actor_id=REVIEWER,
                    consume=True,
                    tool_execution_id=uuid4(),
                )

        # 4. DB-backed Tool Executor idempotency WITHOUT InMemoryToolIdempotencyStore!
        db_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REVIEWER,
            role=Role.reviewer,
            agent_name="bookkeeping",
            allowed_tools=frozenset({"bookkeeping.extract_document"}),
        )
        with pytest.MonkeyPatch.context():
            from backend.tools.bookkeeping import use_bookkeeping_tool_deps

            with use_bookkeeping_tool_deps(storage_client=storage, settings=cfg):
                e1 = await execute_tool(
                    "bookkeeping.extract_document",
                    {"document_id": str(doc_id), "idempotency_key": "db-idem-key-1"},
                    db_ctx,
                    session=session,
                    idempotency_store=None,
                    settings=cfg,
                )
                assert e1.status == ToolExecutionStatus.succeeded
                e2 = await execute_tool(
                    "bookkeeping.extract_document",
                    {"document_id": str(doc_id), "idempotency_key": "db-idem-key-1"},
                    db_ctx,
                    session=session,
                    idempotency_store=None,
                    settings=cfg,
                )
                assert e2.status == ToolExecutionStatus.replayed
                assert e2.idempotent_replay is True
                e_conf = await execute_tool(
                    "bookkeeping.extract_document",
                    {
                        "document_id": str(doc_id),
                        "extractor_version": "bookkeeping_v2",
                        "idempotency_key": "db-idem-key-1",
                    },
                    db_ctx,
                    session=session,
                    idempotency_store=None,
                    settings=cfg,
                )
                assert e_conf.status == ToolExecutionStatus.failed
                assert e_conf.error_code == "IDEMPOTENCY_CONFLICT"
    finally:
        await session.close()


async def test_supervisor_unsupported_verifier_fail_closed_cancel_and_422_json() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_base_tenants(session)
        cfg = _settings()
        http = _http_client(session)
        factory = _session_factory(session)

        # ErrorEnvelope JSON fix: invalid Period path returns 422 JSON cleanly
        # (not 500 ValueError crash).
        r_422 = http.get("/api/v1/bookkeeping/periods/2026-13/close-status")
        assert r_422.status_code == 422
        assert r_422.json()["error"]["code"] == "VALIDATION_ERROR"

        # Unsupported workflow domains are rejected server-side at task creation (422)
        for unsupported_type in (
            "compliance_check",
            "insurance_claim",
            "hiring_shortlist",
            "support_chat",
        ):
            u_resp = http.post(
                "/api/v1/tasks",
                json={
                    "type": unsupported_type,
                    "message": "Unsupported workflow attempt",
                    "document_ids": [],
                    "idempotency_key": f"unsup-{unsupported_type}",
                },
            )
            assert u_resp.status_code == 422

        # Legacy or out-of-band unsupported DB task rows are safely rejected by the worker
        legacy_task_id = uuid4()
        async with session.begin():
            await session.execute(
                sa.insert(tasks_table).values(
                    id=legacy_task_id,
                    organization_id=ORG_A,
                    created_by=CLIENT_A,
                    type="insurance_claim",
                    status=TaskStatus.queued.value,
                    message="Legacy claim",
                    document_ids=[],
                    idempotency_key="legacy-unsup-1",
                    request_fingerprint="legacy-unsup-fp",
                    target_period=None,
                    plan=None,
                    summary_output=None,
                    error_code=None,
                    error_message=None,
                    attempt_count=0,
                    max_attempts=3,
                    next_run_at=utcnow(),
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    lease_fencing_token=0,
                    cancel_requested=False,
                    cancelled_by=None,
                    cancelled_at=None,
                    started_at=None,
                    completed_at=None,
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
        await run_worker_once(factory, settings=cfg)
        u_detail = http.get(f"/api/v1/tasks/{legacy_task_id}").json()
        assert u_detail["status"] == "failed"
        assert u_detail["error_code"] == "UNSUPPORTED_WORKFLOW_DOMAIN"

        # Independent Verifier catches false period_closed=True & duplicate
        # over-allocated bank match.
        async with session.begin():
            t_v, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=REVIEWER,
                actor_role=Role.reviewer,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Verify 2026-11",
                    document_ids=[],
                    idempotency_key="ver-check-1",
                ),
            )
            bank_gl = await create_account(
                session,
                organization_id=ORG_A,
                payload=AccountCreate(
                    code="1012",
                    name="HDFC Operating",
                    account_type=AccountType.asset,
                    normal_balance=NormalBalance.debit,
                    currency="INR",
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            bank_acct = await create_bank_account(
                session,
                organization_id=ORG_A,
                payload=BankAccountCreate(
                    account_name="HDFC",
                    bank_name="HDFC Bank",
                    account_number_last4="4321",
                    currency="INR",
                    gl_account_id=bank_gl.id,
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await import_csv_bank_statement(
                session,
                organization_id=ORG_A,
                bank_account_id=bank_acct.id,
                raw_bytes=(
                    b"Date,Description,Debit,Credit,Balance\n2026-11-16,NEFT TEST,500.00,,4500.00\n"
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            txns = (
                (
                    await session.execute(
                        sa.select(bank_transactions_table).where(
                            bank_transactions_table.c.organization_id == ORG_A
                        )
                    )
                )
                .mappings()
                .all()
            )
            await session.execute(
                sa.insert(bank_match_links_table).values(
                    id=uuid4(),
                    organization_id=ORG_A,
                    bank_transaction_id=txns[0]["id"],
                    target_type="invoice",
                    target_id=uuid4(),
                    allocated_amount=Decimal("600.00"),
                    match_kind="manual",
                    confidence=Decimal("1.0000"),
                    match_reasons=[],
                    status="active",
                    created_at=datetime.now(UTC),
                )
            )

        verdict = await verify_task_execution(
            session,
            organization_id=ORG_A,
            task_id=t_v.id,
            target_period="2026-11",
            claimed_period_closed=True,
        )
        assert verdict.passed is False
        assert any("over-allocated" in b.lower() for b in verdict.blockers)
        assert any("not closed" in b.lower() for b in verdict.blockers)

        # AUTH_MODE=prod fails closed on unconfigured JWKS (503) and missing Bearer tokens (401)
        prod_unconf = _http_client(session, auth_mode="prod")
        assert prod_unconf.get("/api/v1/tasks").status_code == 503
        assert prod_unconf.get("/api/v1/reviews").status_code == 503

        prod_cfg = Settings(
            AUTH_MODE="prod",
            SUPABASE_URL="https://projref.supabase.co",
            LLM_MODE="fake",
            _env_file=None,
        )
        prod_app = create_app(settings=prod_cfg)
        prod_app.dependency_overrides[get_settings] = lambda: prod_cfg
        prod_http = TestClient(prod_app)
        assert prod_http.get("/api/v1/tasks").status_code == 401
        assert prod_http.get("/api/v1/reviews").status_code == 401
        # Queued staff task without active staff_organization_memberships fails closed in prod
        assert await run_worker_once(factory, settings=_settings(auth_mode="prod")) is True
        from backend.db.runtime.tasks import get_task_row

        t_v_row = await get_task_row(session, task_id=t_v.id, organization_id=ORG_A)
        assert t_v_row is not None
        assert t_v_row["status"] in ("queued", "failed")
        assert t_v_row["error_code"] is not None
    finally:
        await session.close()


async def test_phase5_fencing_tokens_terminal_transitions_and_admin_cancel() -> None:
    """HIGH-2 & LOW-1: fencing tokens, terminal transitions, admin cancel."""
    session = SqliteAsyncSession(load_phase4=True)
    try:
        await _seed_base_tenants(session)
        http = _http_client(session, auth_mode="dev")
        admin_hdr = {"X-Dev-Role": "admin"}

        async with session.begin():
            t1, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    idempotency_key="fence-task-1",
                ),
            )

        # Claim by worker 1 -> lease_fencing_token=1; force expiry -> worker 2 reclaims -> token=2
        async with session.begin():
            c1 = await claim_next_task(session, worker_id="w1", lease_seconds=5)
            assert c1 is not None and c1["id"] == t1.id
            assert c1["lease_fencing_token"] == 1
            await session.execute(
                sa.update(tasks_table)
                .where(tasks_table.c.id == t1.id)
                .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=10))
            )

        async with session.begin():
            c2 = await claim_next_task(session, worker_id="w2", lease_seconds=60)
            assert c2 is not None and c2["id"] == t1.id
            assert c2["lease_fencing_token"] == 2

        # Stale worker 1 heartbeat & progress writes fail closed without clobbering w2
        async with session.begin():
            hb_stale, _ = await heartbeat_task_lease(
                session,
                organization_id=ORG_A,
                task_id=t1.id,
                worker_id="w1",
                fencing_token=1,
            )
            assert hb_stale is False
            with pytest.raises(StaleTaskLeaseError):
                await update_task_progress(
                    session,
                    organization_id=ORG_A,
                    task_id=t1.id,
                    status=TaskStatus.running,
                    expected_worker_id="w1",
                    expected_fencing_token=1,
                )

        # Worker 2 completes task legitimately; subsequent overwrite out of terminal state rejected
        async with session.begin():
            await update_task_progress(
                session,
                organization_id=ORG_A,
                task_id=t1.id,
                status=TaskStatus.running,
                expected_worker_id="w2",
                expected_fencing_token=2,
            )
            await update_task_progress(
                session,
                organization_id=ORG_A,
                task_id=t1.id,
                status=TaskStatus.completed,
                summary_output={"done": True},
                expected_worker_id="w2",
                expected_fencing_token=2,
            )
            with pytest.raises(ConflictError):
                await update_task_progress(
                    session,
                    organization_id=ORG_A,
                    task_id=t1.id,
                    status=TaskStatus.failed,
                    error_code="LATE_FAIL",
                )

        # LOW-1: Client cancel rejected -> 403; Admin org-scoped cancel -> 200
        async with session.begin():
            t2, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    idempotency_key="cancel-task-2",
                ),
            )
        assert (
            http.post(
                f"/api/v1/tasks/{t2.id}/cancel?organization_id={ORG_B}",
                headers={"X-Dev-Role": "client"},
            ).status_code
            == 403
        )
        r_admin_cancel = http.post(
            f"/api/v1/tasks/{t2.id}/cancel?organization_id={ORG_A}", headers=admin_hdr
        )
        assert r_admin_cancel.status_code == 200
        assert r_admin_cancel.json()["status"] == "cancelled"
    finally:
        await session.close()


async def test_phase5_canonical_approvals_edits_actor_checks_and_tool_reservations() -> None:
    """MEDIUM-1, MEDIUM-2, MEDIUM-3, MEDIUM-4 regressions."""
    session = SqliteAsyncSession(load_phase4=True)
    try:
        await _seed_base_tenants(session)
        inactive_rev = UUID("11111111-1111-4111-8111-111111111188")
        now = datetime.now(UTC)
        await session.execute(
            sa.insert(user_profiles_table).values(
                id=inactive_rev,
                organization_id=None,
                role="reviewer",
                display_name="Deactivated Reviewer",
                email="inactive@relay.local",
                is_active=False,
                created_at=now,
                updated_at=now,
            )
        )
        async with session.begin():
            nov = await get_financial_period_by_code(
                session, organization_id=ORG_A, period_code="2026-11"
            )
            assert nov is not None
            inv = await create_accounting_invoice(
                session,
                organization_id=ORG_A,
                payload=AccountingInvoiceCreate(
                    direction="sales",
                    party=PartyInfo(name="Alpha Customer", state_code="29"),
                    invoice_number="M-001",
                    invoice_date=date(2026, 11, 10),
                    lines=[
                        AccountingInvoiceLineInput(
                            description="Consulting",
                            quantity=Decimal("1"),
                            unit_price=Decimal("1000.00"),
                            taxable_value=Decimal("1000.00"),
                            gst_rate=Decimal("18.00"),
                            cgst=Decimal("90.00"),
                            sgst=Decimal("90.00"),
                        )
                    ],
                    taxable_total=Decimal("1000.00"),
                    cgst_total=Decimal("90.00"),
                    sgst_total=Decimal("90.00"),
                    grand_total=Decimal("1180.00"),
                ),
                actor_user_id=CLIENT_A,
                actor_role=Role.client,
            )

        # MEDIUM-2: deactivated/system/client actors blocked across services & HTTP routes
        http = _http_client(session, auth_mode="dev")
        async with session.begin():
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == REVIEWER)
                .values(is_active=False)
            )
        inactive_hdr = {"X-Dev-Role": "reviewer"}
        assert (
            http.get(
                f"/api/v1/bookkeeping/invoices?organization_id={ORG_A}",
                headers=inactive_hdr,
            ).status_code
            == 403
        )
        assert (
            http.post(
                f"/api/v1/bookkeeping/periods/{nov.id}/close?organization_id={ORG_A}",
                headers=inactive_hdr,
            ).status_code
            == 403
        )
        async with session.begin():
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == REVIEWER)
                .values(is_active=True)
            )
        with pytest.raises(ForbiddenError):
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv.id,
                actor_user_id=inactive_rev,
                actor_role="reviewer",
            )
        with pytest.raises(ForbiddenError):
            await close_financial_period(
                session,
                organization_id=ORG_A,
                period_id=nov.id,
                actor_user_id=inactive_rev,
                actor_role="reviewer",
            )

        # MEDIUM-1: manually forged inv.reviewed_by without canonical review_items FAILS CLOSED
        async with session.begin():
            await session.execute(
                sa.update(accounting_invoices_table)
                .where(accounting_invoices_table.c.id == inv.id)
                .values(workflow_status="approved", reviewed_by=REVIEWER, reviewed_at=now)
            )
        t_task = None
        async with session.begin():
            t_task, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    idempotency_key="m1-task",
                ),
            )
        rev_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REVIEWER,
            role=Role.reviewer,
            task_id=t_task.id,
            agent_name="bookkeeping",
            allowed_tools=frozenset({"bookkeeping.post_approved_invoice"}),
        )
        forged_post = await execute_tool(
            "bookkeeping.post_approved_invoice",
            {"invoice_id": str(inv.id), "idempotency_key": "forged-inv-post"},
            rev_ctx,
            session=session,
            settings=_settings(),
        )
        assert forged_post.status == ToolExecutionStatus.approval_required

        # Reset to needs_review; create canonical review via REVIEWER -> strict edits (MEDIUM-3)
        async with session.begin():
            await session.execute(
                sa.update(accounting_invoices_table)
                .where(accounting_invoices_table.c.id == inv.id)
                .values(workflow_status="needs_review", reviewed_by=None, reviewed_at=None)
            )
            bk_rev = await create_bk_review_item(
                session,
                organization_id=ORG_A,
                entity_type="accounting_invoice",
                entity_id=inv.id,
                kind="invoice_review",
                summary="Verify invoice before posting",
                evidence={},
                suggested_action="Approve or modify",
            )
            sh_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv.id,
                kind="invoice_review",
                summary="Approve GL posting",
                evidence={},
                suggested_action="Approve",
                proposed_payload={
                    "id": str(inv.id),
                    "direction": "sales",
                    "invoice_number": "M-001",
                    "period": "2026-11",
                    "party_name": "Alpha Customer",
                    "taxable_total": "1000.00",
                    "cgst_total": "90.00",
                    "sgst_total": "90.00",
                    "igst_total": "0.00",
                    "grand_total": "1180.00",
                    "validation_status": "valid",
                },
                requested_by=CLIENT_A,
                task_id=t_task.id,
                bookkeeping_review_item_id=bk_rev.id,
            )

        # MEDIUM-3: unsupported / empty modified / approved edits fail with BadRequestError
        with pytest.raises(BadRequestError):
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=sh_rev["id"],
                decided_by=ADMIN,
                actor_role="admin",
                decision=ReviewDecision(
                    status=ReviewStatus.approved, decision={"edits": {"invoice_number": "X"}}
                ),
            )
        with pytest.raises(BadRequestError):
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=sh_rev["id"],
                decided_by=ADMIN,
                actor_role="admin",
                decision=ReviewDecision(
                    status=ReviewStatus.modified, decision={"edits": {"unknown_magic": True}}
                ),
            )

        # Valid modified edits via bookkeeping review delegation -> revalidates -> posts cleanly
        async with session.begin():
            await decide_bk_review_item(
                session,
                organization_id=ORG_A,
                review_id=bk_rev.id,
                decided_by=ADMIN,
                actor_role="admin",
                payload=BookkeepingReviewDecisionRequest(
                    status=BookkeepingReviewStatus.modified,
                    notes="Corrected invoice number",
                    edits={"invoice_number": "M-001-CORR", "reason": "Corrected stamp"},
                ),
            )
        posted_corr = await execute_tool(
            "bookkeeping.post_approved_invoice",
            {"invoice_id": str(inv.id), "idempotency_key": "corr-post-1"},
            rev_ctx,
            session=session,
            settings=_settings(),
        )
        assert posted_corr.status == ToolExecutionStatus.succeeded
        assert posted_corr.output["invoice"]["invoice_number"] == "M-001-CORR"  # type: ignore[index]

        # MEDIUM-3: deciding review when parent task is cancelled -> ConflictError
        async with session.begin():
            t_cancel, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    idempotency_key="m3-cancel-task",
                ),
            )
            r_cancel, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.apply_manual_match",
                entity_type="bank_transaction",
                entity_id=uuid4(),
                kind="manual_match",
                summary="Cancel block test",
                evidence={},
                suggested_action="Approve",
                proposed_payload={"k": "v"},
                requested_by=CLIENT_A,
                task_id=t_cancel.id,
            )
            await session.execute(
                sa.update(tasks_table)
                .where(tasks_table.c.id == t_cancel.id)
                .values(status="cancelled", cancel_requested=True)
            )
        with pytest.raises(ConflictError):
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=r_cancel["id"],
                decided_by=ADMIN,
                actor_role="admin",
                decision=ReviewDecision(status=ReviewStatus.approved),
            )

        # MEDIUM-4: manages_own_transactions 'started' reservation, expiry & audit fail-closed
        from pydantic import BaseModel

        class _OwnTxIn(BaseModel):
            idempotency_key: str | None = None
            val: str

        class _OwnTxOut(BaseModel):
            echo: str

        async def _own_tx_handler(_s, inp, _ctx):
            return _OwnTxOut(echo=inp.val)

        custom_reg = ToolRegistry()
        custom_reg.register(
            ToolSpec(
                name="test.own_tx_tool",
                domain="bookkeeping",
                version="1.0.0",
                description="test manages_own_transactions",
                risk_level=ToolRisk.write,
                input_schema=_OwnTxIn,
                output_schema=_OwnTxOut,
                handler=_own_tx_handler,
                allowed_roles=frozenset({Role.reviewer}),
                supports_idempotency=True,
                manages_own_transactions=True,
            )
        )
        own_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REVIEWER,
            role=Role.reviewer,
            task_id=t_task.id,
            agent_name="bookkeeping",
            allowed_tools=frozenset({"test.own_tx_tool"}),
        )
        # Seed active 'started' reservation -> concurrent call gets IDEMPOTENCY_IN_PROGRESS
        stale_or_active_id = uuid4()
        from backend.tools.framework.executor import _compute_request_hash

        req_h = _compute_request_hash(
            "test.own_tx_tool",
            "1.0.0",
            {"idempotency_key": "k-prog", "val": "a"},
        )
        async with session.begin():
            await session.execute(
                sa.insert(tool_executions_table).values(
                    id=stale_or_active_id,
                    organization_id=ORG_A,
                    task_id=t_task.id,
                    agent_run_id=None,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                    agent_name="bookkeeping",
                    tool_name="test.own_tx_tool",
                    risk_level="write",
                    idempotency_key="k-prog",
                    args_hash=req_h,
                    status="started",
                    idempotent_replay=False,
                    review_item_id=None,
                    args_sanitized={"val": "a"},
                    output_summary=None,
                    error_code=None,
                    error_message=None,
                    reservation_expires_at=datetime.now(UTC) + timedelta(seconds=120),
                    started_at=datetime.now(UTC),
                    completed_at=None,
                    created_at=datetime.now(UTC),
                )
            )
        in_prog = await execute_tool(
            "test.own_tx_tool",
            {"idempotency_key": "k-prog", "val": "a"},
            own_ctx,
            session=session,
            registry=custom_reg,
            settings=_settings(),
        )
        assert in_prog.status == ToolExecutionStatus.failed
        assert in_prog.error_code == "IDEMPOTENCY_IN_PROGRESS"

        # Expire reservation -> recovers atomically & executes cleanly
        async with session.begin():
            await session.execute(
                sa.update(tool_executions_table)
                .where(tool_executions_table.c.id == stale_or_active_id)
                .values(reservation_expires_at=datetime.now(UTC) - timedelta(seconds=5))
            )
        recovered = await execute_tool(
            "test.own_tx_tool",
            {"idempotency_key": "k-prog", "val": "a"},
            own_ctx,
            session=session,
            registry=custom_reg,
            settings=_settings(),
        )
        assert recovered.status == ToolExecutionStatus.succeeded
        assert recovered.output == {"echo": "a"}

        # Audit persistence failure fails closed with AUDIT_PERSISTENCE_FAILED
        with patch(
            "backend.tools.framework.executor._write_tool_persistence_in_tx",
            side_effect=RuntimeError("simulated audit db outage"),
        ):
            failed_audit = await execute_tool(
                "test.own_tx_tool",
                {"idempotency_key": "k-audit-fail", "val": "b"},
                own_ctx,
                session=session,
                registry=custom_reg,
                settings=_settings(),
            )
        assert failed_audit.status == ToolExecutionStatus.failed
        assert failed_audit.error_code == "AUDIT_PERSISTENCE_FAILED"
    finally:
        await session.close()
