"""Comprehensive offline tests for Phase 6 Human-in-the-Loop (HITL) review system.

Covers:
1. Canonical lifecycle state machine, claiming/releasing/reassignment, self-approval & role gates.
2. Version pinning, SHA-256 hash binding, HTTP 410 REVIEW_GONE expiry/cancellation, single-use.
3. Immutable proposal versions, sanitized evidence/history assembly, keyset pagination & filtering.
4. Bookkeeping extraction correction, downstream invalidation, validation, and posted guards.
5. Five workflows: Approval, Rejection + Category Policy, Change Request -> v2,
   Information Request -> waiting_input -> Client Response -> New Doc Extraction, Crash Recovery.
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend.auth.dependencies import (
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
    AuthContext,
    get_current_user,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import ForbiddenError
from backend.db.bookkeeping.accounting import (
    get_accounting_invoice,
    get_trial_balance,
    list_accounting_invoices,
)
from backend.db.bookkeeping.masters import (
    create_account,
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.reconciliation import (
    create_bank_account,
    get_bank_transaction,
)
from backend.db.bookkeeping.tables import (
    accounting_invoices_table,
)
from backend.db.document_extractions import get_document_extraction_by_id
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.reviews import (
    approve_review_item,
    create_or_get_review_item,
    reject_review_item,
    verify_and_consume_review_approval,
)
from backend.db.runtime.tables import (
    review_items_table,
    tasks_table,
)
from backend.db.runtime.tasks import create_or_get_task
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import DownloadedObject
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountCreate,
    AccountingInvoiceFromExtractionRequest,
    AccountingInvoiceWorkflowStatus,
    AccountType,
    FinancialPeriodCreate,
    NormalBalance,
)
from backend.schemas.bookkeeping import (
    DocumentExtractionOut,
    ExtractionValidationStatus,
)
from backend.schemas.reconciliation import BankAccountCreate
from backend.schemas.reviews import (
    ReviewCategory,
)
from backend.schemas.shared.enums import DocumentKind, Role, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.services.bookkeeping.accounting import (
    create_invoice_from_extraction,
    post_accounting_invoice,
)
from backend.services.bookkeeping.reconciliation import (
    import_csv_bank_statement,
)
from backend.services.document_intelligence import (
    analyze_and_persist_document,
)
from backend.tools.framework import (
    ExecutionContext,
    ToolExecutionStatus,
    execute_tool,
)
from backend.workers import WorkerConfig, run_worker_once
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = DEV_ORGANIZATION_ID
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = DEV_CLIENT_USER_ID
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")
REVIEWER = DEV_REVIEWER_USER_ID
REVIEWER_2 = UUID("33333333-3333-4333-8333-333333333399")
INACTIVE_REVIEWER = UUID("33333333-3333-4333-8333-333333333388")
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


def _settings() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:secret_pw_never_leak@localhost:5432/postgres",
        SUPABASE_SECRET_KEY="sb_secret_phase6_test_only",
        _env_file=None,
    )


async def _seed_tenants(session: SqliteAsyncSession) -> None:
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
                    "display_name": "Reviewer 1",
                    "email": "reviewer1@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER_2,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer 2",
                    "email": "reviewer2@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": INACTIVE_REVIEWER,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Inactive Reviewer",
                    "email": "inactive@relay.local",
                    "is_active": False,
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


def _http_client(session: SqliteAsyncSession) -> TestClient:
    cfg = _settings()
    app = create_app(settings=cfg)
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


def _http_client_as(
    session: SqliteAsyncSession, *, user_id: UUID, organization_id: UUID, role: Role
) -> TestClient:
    cfg = _settings()
    app = create_app(settings=cfg)
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    async def _override_user() -> AuthContext:
        return AuthContext(user_id=user_id, organization_id=organization_id, role=role)

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    return TestClient(app)


async def test_phase6_claiming_reassign_permissions_version_hash_and_410_expiry() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_tenants(session)
        http = _http_client(session)

        # Seed a review item with admin-only required_permission + sensitive evidence keys.
        async with session.begin():
            task_out, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    idempotency_key="p6-perm-task",
                ),
            )
            rev_perm, created = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.approve_adjustment",
                entity_type="bank_transaction",
                entity_id=uuid4(),
                kind="bank_only_adjustment",
                summary="Approve high-value bank adjustment",
                evidence={
                    "storage_path": "relay_sanjeet/secret/doc.pdf",
                    "signed_url": "https://example.invalid?token=secret_123",
                    "amount": "2500.00",
                },
                suggested_action="Approve bank adjustment.",
                proposed_payload={"amount": "2500.00", "currency": "INR"},
                requested_by=REVIEWER,
                task_id=task_out.id,
                required_permission="admin",
            )
            assert created is True
            rev_std, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.override_exception",
                entity_type="client_period",
                entity_id=uuid4(),
                kind="gst_validation_issue",
                summary="Approve exception override",
                evidence={"invoice_number": "INV-1"},
                suggested_action="Approve",
                proposed_payload={"invoice_number": "INV-1", "grand_total": "1180.00"},
                requested_by=CLIENT_A,
                task_id=task_out.id,
            )

        # 1. Permission gates: client blocked (403); non-admin reviewer blocked on admin item (403)
        assert http.post(f"/api/v1/reviews/{rev_std['id']}/claim").status_code == 403
        assert (
            http.post(
                f"/api/v1/reviews/{rev_perm['id']}/claim",
                headers={"X-Dev-Role": "reviewer"},
            ).status_code
            == 403
        )
        # Requester self-approval/self-claim blocked even with matching staff role
        async with session.begin():
            rev_self, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=uuid4(),
                kind="invoice_posting_approval",
                summary="Self approval check",
                evidence={},
                suggested_action="Approve",
                proposed_payload={"invoice_number": "SELF-1"},
                requested_by=REVIEWER,
                task_id=task_out.id,
            )
        with pytest.raises(ForbiddenError, match="own request"):
            async with session.begin():
                await approve_review_item(
                    session,
                    organization_id=ORG_A,
                    review_id=rev_self["id"],
                    decided_by=REVIEWER,
                    actor_role="reviewer",
                )
        # Clean up extra test item before queue pagination assertions
        async with session.begin():
            await reject_review_item(
                session,
                organization_id=ORG_A,
                review_id=rev_self["id"],
                decided_by=ADMIN,
                actor_role="admin",
                reason="Test cleanup rejection",
            )

        # Inactive reviewer profile blocked (via real authenticated identity override)
        http_inactive = _http_client_as(
            session, user_id=INACTIVE_REVIEWER, organization_id=ORG_A, role=Role.reviewer
        )
        assert (
            http_inactive.post(
                f"/api/v1/reviews/{rev_std['id']}/approve",
                json={"notes": "inactive"},
            ).status_code
            == 403
        )

        # 2. Exclusive claiming + conflict + release + admin reassign
        http_rev2 = _http_client_as(
            session, user_id=REVIEWER_2, organization_id=ORG_A, role=Role.reviewer
        )
        claim1 = http.post(
            f"/api/v1/reviews/{rev_std['id']}/claim",
            headers={"X-Dev-Role": "reviewer"},
            json={"ttl_minutes": 30, "expected_version": 1},
        )
        assert claim1.status_code == 200
        assert claim1.json()["status"] == "claimed"
        assert claim1.json()["claimed_by"] == str(REVIEWER)

        # Second reviewer cannot claim or approve while active claim held by REVIEWER -> 409
        claim2 = http_rev2.post(
            f"/api/v1/reviews/{rev_std['id']}/claim",
            json={"ttl_minutes": 30},
        )
        assert claim2.status_code == 409
        approve_conflict = http_rev2.post(
            f"/api/v1/reviews/{rev_std['id']}/approve",
            json={"notes": "bypass claim"},
        )
        assert approve_conflict.status_code == 409

        # Reviewer cannot call admin-only /reassign -> 403
        assert (
            http.post(
                f"/api/v1/reviews/{rev_std['id']}/reassign",
                headers={"X-Dev-Role": "reviewer"},
                json={"assignee_user_id": str(REVIEWER_2), "reason": "Reassign attempt"},
            ).status_code
            == 403
        )
        # Admin CAN reassign cleanly
        reassigned = http.post(
            f"/api/v1/reviews/{rev_std['id']}/reassign",
            headers={"X-Dev-Role": "admin"},
            json={"assignee_user_id": str(REVIEWER_2), "reason": "Load balancing queue"},
        )
        assert reassigned.status_code == 200
        assert reassigned.json()["claimed_by"] == str(REVIEWER_2)
        assert reassigned.json()["assigned_reviewer_id"] == str(REVIEWER_2)

        # Wrong reviewer cannot release REVIEWER_2's claim; holder can
        assert (
            http.post(
                f"/api/v1/reviews/{rev_std['id']}/release",
                headers={"X-Dev-Role": "reviewer"},
            ).status_code
            == 403
        )
        rel_ok = http_rev2.post(
            f"/api/v1/reviews/{rev_std['id']}/release",
            json={"reason": "Releasing cleanly"},
        )
        assert rel_ok.status_code == 200
        assert rel_ok.json()["status"] == "pending"

        # 3. Stale version & payload hash rejection (409)
        bad_ver = http.post(
            f"/api/v1/reviews/{rev_std['id']}/approve",
            headers={"X-Dev-Role": "reviewer"},
            json={"expected_version": 99},
        )
        assert bad_ver.status_code == 409
        bad_hash = http.post(
            f"/api/v1/reviews/{rev_std['id']}/approve",
            headers={"X-Dev-Role": "reviewer"},
            json={"expected_payload_hash": "0" * 64},
        )
        assert bad_hash.status_code == 409

        # 4. Detail, versions, evidence scrubbing, tenant isolation & queue pagination
        detail_resp = http.get(
            f"/api/v1/reviews/{rev_perm['id']}/detail",
            headers={"X-Dev-Role": "admin"},
        )
        assert detail_resp.status_code == 200
        bundle = detail_resp.json()
        assert len(bundle["proposal_versions"]) == 1
        assert bundle["proposal_versions"][0]["version_number"] == 1
        assert bundle["review"]["evidence"]["storage_path"] == "[REDACTED]"
        assert bundle["review"]["evidence"]["signed_url"] == "[REDACTED]"

        # Cross-tenant Org B client blocked (404) from Org A review detail/versions/history
        http_client_b = _http_client_as(
            session, user_id=CLIENT_B, organization_id=ORG_B, role=Role.client
        )
        cross_resp = http_client_b.get(f"/api/v1/reviews/{rev_std['id']}/detail")
        assert cross_resp.status_code == 404

        q1 = http.get(
            "/api/v1/reviews/queue?limit=1",
            headers={"X-Dev-Role": "admin"},
        )
        assert q1.status_code == 200
        q1_data = q1.json()
        assert len(q1_data["items"]) == 1
        assert q1_data["has_more"] is True
        assert q1_data["next_cursor"] is not None
        q2 = http.get(
            f"/api/v1/reviews/queue?limit=1&cursor={q1_data['next_cursor']}",
            headers={"X-Dev-Role": "admin"},
        )
        assert q2.status_code == 200
        assert len(q2.json()["items"]) == 1
        assert q2.json()["items"][0]["id"] != q1_data["items"][0]["id"]

        # 5. TTL Expiry returns 410 REVIEW_GONE AND persists status='expired'
        async with session.begin():
            exp_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=uuid4(),
                kind="invoice_posting_approval",
                summary="Short TTL review",
                evidence={},
                suggested_action="Approve",
                proposed_payload={"x": "1.00"},
                requested_by=CLIENT_A,
                ttl_hours=-1.0,
            )
        exp_resp = http.post(
            f"/api/v1/reviews/{exp_rev['id']}/approve",
            headers={"X-Dev-Role": "reviewer"},
            json={"notes": "too late"},
        )
        assert exp_resp.status_code == 410
        assert exp_resp.json()["error"]["code"] == "REVIEW_GONE"
        persisted_exp = (
            await session.execute(
                sa.select(review_items_table.c.status).where(
                    review_items_table.c.id == exp_rev["id"]
                )
            )
        ).scalar_one()
        assert persisted_exp == "expired"
    finally:
        await session.close()


async def test_phase6_extraction_correction_invalidation_and_posted_guard() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_tenants(session)
        http = _http_client(session)
        inv_doc, inv_path = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="pur-inv-corr-1.png"
        )
        storage = _FakeStorage({inv_path: _png_bytes("PUR-CORR-1")})
        cfg = _settings()

        res = await analyze_and_persist_document(
            session,
            organization_id=ORG_A,
            document_id=inv_doc,
            storage_client=storage,
            settings=cfg,
        )
        ext_id = res.extraction.id

        # Client blocked from correcting extraction -> 403
        assert (
            http.post(
                f"/api/v1/bookkeeping/extractions/{ext_id}/correct",
                json={"invoice_number": "CORR-999", "reason": "Client cannot edit"},
            ).status_code
            == 403
        )

        # Create unposted invoice + approved review on it to test extraction correction invalidation
        async with session.begin():
            inv = await create_invoice_from_extraction(
                session,
                organization_id=ORG_A,
                request=AccountingInvoiceFromExtractionRequest(extraction_id=ext_id),
                actor_user_id=CLIENT_A,
                actor_role="client",
            )
            inv_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv.id,
                kind="invoice_posting_approval",
                summary="Approve ORIG-1",
                evidence={},
                suggested_action="Approve",
                proposed_payload={"id": str(inv.id), "invoice_number": inv.invoice_number},
                requested_by=CLIENT_A,
            )
            await approve_review_item(
                session,
                organization_id=ORG_A,
                review_id=inv_rev["id"],
                decided_by=REVIEWER,
                actor_role="reviewer",
                notes="Approved pre-correction",
            )

        # Invalid GST math correction deterministically flagged (needs_review / invalid validation)
        bad_math = http.post(
            f"/api/v1/bookkeeping/extractions/{ext_id}/correct?organization_id={ORG_A}",
            headers={"X-Dev-Role": "reviewer", "X-Dev-User-Id": str(REVIEWER)},
            json={
                "total_amount": "9999.00",
                "reason": "Testing bad total catches arithmetic mismatch",
            },
        )
        assert bad_math.status_code == 200
        bad_out = DocumentExtractionOut.model_validate(bad_math.json())
        assert bad_out.raw_extracted_payload is not None
        assert len(bad_out.correction_history) == 1
        assert bad_out.validation_status != ExtractionValidationStatus.valid
        # Prior unposted invoice review MUST be invalidated cleanly and never auto-posted
        inv_after = await get_accounting_invoice(session, organization_id=ORG_A, invoice_id=inv.id)
        assert inv_after is not None
        assert inv_after.posted_journal_id is None
        assert inv_after.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
        rev_after = (
            await session.execute(
                sa.select(review_items_table.c.status).where(
                    review_items_table.c.id == inv_rev["id"]
                )
            )
        ).scalar_one()
        assert rev_after == "invalidated"

        # Valid correction restores validation cleanly while keeping raw_extracted_payload intact
        good_corr = await execute_tool(
            "bookkeeping.correct_extraction",
            {
                "extraction_id": str(ext_id),
                "total_amount": res.extraction.extracted_payload["grand_total"],
                "vendor_name": "Corrected Supplier Co",
                "reason": "Restore matching invoice total and fix supplier name",
            },
            ExecutionContext(
                organization_id=ORG_A,
                user_id=REVIEWER,
                role=Role.reviewer,
                agent_name="bookkeeping",
                allowed_tools=frozenset({"bookkeeping.correct_extraction"}),
            ),
            session=session,
            settings=cfg,
        )
        assert good_corr.status == ToolExecutionStatus.succeeded
        latest_ext = await get_document_extraction_by_id(
            session, extraction_id=ext_id, organization_id=ORG_A
        )
        assert latest_ext is not None
        assert len(latest_ext.correction_history) == 2
        assert latest_ext.raw_extracted_payload == res.extraction.extracted_payload
        assert latest_ext.extracted_payload["supplier"]["name"] == "Corrected Supplier Co"

        # Now post the invoice, and confirm subsequent extraction correction fails closed (409)
        async with session.begin():
            await session.execute(
                sa.update(accounting_invoices_table)
                .where(accounting_invoices_table.c.id == inv.id)
                .values(
                    workflow_status="approved", reviewed_by=REVIEWER, reviewed_at=datetime.now(UTC)
                )
            )
            await post_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv.id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
        posted_corr = http.post(
            f"/api/v1/bookkeeping/extractions/{ext_id}/correct?organization_id={ORG_A}",
            headers={"X-Dev-Role": "reviewer", "X-Dev-User-Id": str(REVIEWER)},
            json={"vendor_name": "Late Edit", "reason": "Must fail on posted invoice"},
        )
        assert posted_corr.status_code == 409
    finally:
        await session.close()


async def test_phase6_workflow_path_change_request_reprocessing_and_v2_approval() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_tenants(session)
        http = _http_client(session)
        inv_doc, inv_path = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="pur-inv-reproc.png"
        )
        storage = _FakeStorage({inv_path: _png_bytes("PUR-REPROC")})
        cfg = _settings()
        factory = _session_factory(session)

        # Create task & run initial worker pass -> waiting_approval
        task_resp = http.post(
            "/api/v1/tasks",
            json={
                "type": "monthly_close",
                "message": "Process invoice and close 2026-11",
                "document_ids": [str(inv_doc)],
                "idempotency_key": "p6-reproc-e2e-1",
            },
        )
        assert task_resp.status_code == 202
        task_id = UUID(task_resp.json()["id"])

        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="p6-w1", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "waiting_approval"

        q_items = http.get(
            f"/api/v1/reviews/queue?task_id={task_id}",
            headers={"X-Dev-Role": "reviewer"},
        ).json()["items"]
        assert len(q_items) == 1
        r1_id = UUID(q_items[0]["id"])
        assert q_items[0]["proposed_version"] == 1

        # Reviewer requests structured changes -> changes_requested -> task queued
        chg_resp = http.post(
            f"/api/v1/reviews/{r1_id}/request-changes",
            headers={"X-Dev-Role": "reviewer", "X-Dev-User-Id": str(REVIEWER)},
            json={
                "comments": "Correct invoice number from OCR",
                "changes": [
                    {
                        "field": "invoice_number",
                        "previous_value": q_items[0]["proposed_payload"]["invoice_number"],
                        "requested_value": "PUR-FIXED-2026",
                        "reason": "Match PDF scan header",
                        "required": True,
                    }
                ],
                "expected_version": 1,
            },
        )
        assert chg_resp.status_code == 200
        assert chg_resp.json()["status"] == "changes_requested"
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "queued"

        # Worker pass 2: runs corrective reprocessing -> v1 superseded, v2 pending
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="p6-w2", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "waiting_approval"

        versions = http.get(
            f"/api/v1/reviews/{r1_id}/versions",
            headers={"X-Dev-Role": "reviewer"},
        ).json()
        assert len(versions) == 2
        assert versions[0]["version_number"] == 1
        assert versions[1]["version_number"] == 2
        assert versions[1]["payload"]["invoice_number"] == "PUR-FIXED-2026"
        assert versions[1]["predecessor_review_id"] == str(r1_id)

        r2_id = UUID(versions[1]["review_item_id"])
        assert r2_id != r1_id
        # Old v1 is superseded -> cannot be approved (410)
        assert (
            http.post(
                f"/api/v1/reviews/{r1_id}/approve",
                headers={"X-Dev-Role": "reviewer"},
                json={},
            ).status_code
            == 410
        )

        # Reviewer explicitly approves v2 -> task queued -> worker completes GL posting & verifier!
        app2 = http.post(
            f"/api/v1/reviews/{r2_id}/approve",
            headers={"X-Dev-Role": "reviewer", "X-Dev-User-Id": str(REVIEWER)},
            json={"notes": "Corrected v2 looks accurate", "expected_version": 2},
        )
        assert app2.status_code == 200
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "queued"

        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="p6-w3", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )
        final_task = http.get(f"/api/v1/tasks/{task_id}").json()
        assert final_task["status"] == "completed"

        invs, _ = await list_accounting_invoices(session, organization_id=ORG_A)
        assert len(invs) == 1
        assert invs[0].invoice_number == "PUR-FIXED-2026"
        assert invs[0].posted_journal_id is not None
        r2_final = http.get(
            f"/api/v1/reviews/{r2_id}/detail", headers={"X-Dev-Role": "reviewer"}
        ).json()
        assert r2_final["review"]["status"] == "consumed"
        tb = await get_trial_balance(session, organization_id=ORG_A, period="2026-11")
        assert tb.is_balanced is True
    finally:
        await session.close()


async def test_phase6_workflow_path_information_request_response_and_reextraction() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_tenants(session)
        http = _http_client(session)
        doc1, path1 = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="pur-inv-info-1.png"
        )
        doc2, path2 = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="upi-coffee-receipt.png"
        )
        storage = _FakeStorage({path1: _png_bytes("PUR-INFO-1"), path2: _png_bytes("UPI COFFEE")})
        cfg = _settings()
        factory = _session_factory(session)

        task_id = UUID(
            http.post(
                "/api/v1/tasks",
                json={
                    "type": "monthly_close",
                    "message": "Close 2026-11",
                    "document_ids": [str(doc1)],
                    "idempotency_key": "p6-info-e2e-1",
                },
            ).json()["id"]
        )
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="p6-info-w1", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )

        r1_id = UUID(http.get(f"/api/v1/reviews?task_id={task_id}").json()["items"][0]["id"])

        # Staff requests missing client explanation & supporting document (client_only)
        req_info = http.post(
            f"/api/v1/reviews/{r1_id}/request-info",
            headers={"X-Dev-Role": "reviewer", "X-Dev-User-Id": str(REVIEWER)},
            json={
                "question": "Please upload the supporting receipt and confirm business purpose.",
                "explanation": "Audit trail requires receipt backup.",
                "required_fields": ["business_purpose"],
                "required_document_kind": "invoice",
                "responder_policy": "client_only",
            },
        )
        assert req_info.status_code == 200
        assert req_info.json()["status"] == "information_requested"
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "waiting_input"

        # Worker must NOT claim or execute waiting_input task
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="p6-info-spin"),
                settings=cfg,
                storage_client=storage,
            )
            is False
        )

        # Policy checks: staff blocked on client_only (403); missing required_field blocked (400)
        assert (
            http.post(
                f"/api/v1/reviews/{r1_id}/respond-info",
                headers={"X-Dev-Role": "reviewer", "X-Dev-User-Id": str(REVIEWER)},
                json={"response_text": "Staff try", "response_data": {"business_purpose": "x"}},
            ).status_code
            == 403
        )
        assert (
            http.post(
                f"/api/v1/reviews/{r1_id}/respond-info",
                json={
                    "response_text": "Uploaded doc without required field",
                    "response_data": {},
                    "linked_document_ids": [str(doc2)],
                },
            ).status_code
            == 400
        )

        # Valid client response attaches doc2 & resumes task -> extracts ONLY newly supplied doc2
        ok_info = http.post(
            f"/api/v1/reviews/{r1_id}/respond-info",
            json={
                "response_text": "Uploaded supporting receipt for office coffee meeting",
                "response_data": {"business_purpose": "Client hospitality"},
                "linked_document_ids": [str(doc2)],
            },
        )
        assert ok_info.status_code == 200
        assert ok_info.json()["status"] == "pending"
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "queued"

        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="p6-info-w2", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "waiting_approval"

        # Both doc1 review + newly staged doc2 expense review must exist cleanly
        all_revs = http.get(f"/api/v1/reviews?task_id={task_id}").json()["items"]
        assert len(all_revs) == 2
        for item in all_revs:
            assert (
                http.post(
                    f"/api/v1/reviews/{item['id']}/approve",
                    headers={"X-Dev-Role": "reviewer", "X-Dev-User-Id": str(REVIEWER)},
                    json={"notes": "Approved after info supplied"},
                ).status_code
                == 200
            )
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="p6-info-w3", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "completed"
    finally:
        await session.close()


async def test_phase6_rejection_policy_and_cancel_invalidates_reviews() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_tenants(session)
        http = _http_client(session)
        inv_doc, inv_path = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="pur-inv-rej.png"
        )
        storage = _FakeStorage({inv_path: _png_bytes("PUR-REJ")})
        cfg = _settings()
        factory = _session_factory(session)

        # 1. Explicit discard disposition on validation_exception allowed without failing task
        async with session.begin():
            t_disc, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    document_ids=[inv_doc],
                    idempotency_key="p6-discard-task",
                ),
            )
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="p6-disc-w1", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )
        inv_list, _ = await list_accounting_invoices(session, organization_id=ORG_A)
        assert len(inv_list) == 1
        # Mark validation_exception review as discard explicitly
        async with session.begin():
            exc_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.override_exception",
                entity_type="accounting_invoice",
                entity_id=inv_list[0].id,
                kind="gst_validation_issue",
                summary="Exception check",
                evidence={},
                suggested_action="Discard duplicate or approve override",
                proposed_payload={"invoice_id": str(inv_list[0].id)},
                requested_by=CLIENT_A,
                task_id=t_disc.id,
            )
            await reject_review_item(
                session,
                organization_id=ORG_A,
                review_id=exc_rev["id"],
                decided_by=REVIEWER,
                actor_role="reviewer",
                reason="Confirmed duplicate scan — discard",
                disposition="discard",
            )
        # Task cancellation also cancels pending posting review -> 410 REVIEW_GONE on approve!
        inv_rev_id = UUID(
            http.get(f"/api/v1/reviews?task_id={t_disc.id}&status=pending").json()["items"][0]["id"]
        )
        cancel_resp = http.post(f"/api/v1/tasks/{t_disc.id}/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "cancelled"
        assert (
            http.post(
                f"/api/v1/reviews/{inv_rev_id}/approve",
                headers={"X-Dev-Role": "reviewer"},
                json={},
            ).status_code
            == 410
        )

        # 2. Cross-category misuse blocked & rejected bank reconciliation never marks txn matched
        async with session.begin():
            bank_gl = await create_account(
                session,
                organization_id=ORG_A,
                payload=AccountCreate(
                    code="1012",
                    name="Main HDFC GL",
                    account_type=AccountType.asset,
                    normal_balance=NormalBalance.debit,
                    currency="INR",
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            bank = await create_bank_account(
                session,
                organization_id=ORG_A,
                payload=BankAccountCreate(
                    account_name="Main HDFC",
                    bank_name="HDFC",
                    account_number_last4="4321",
                    currency="INR",
                    gl_account_id=bank_gl.id,
                    opening_balance=Decimal("50000.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            imported = await import_csv_bank_statement(
                session,
                organization_id=ORG_A,
                bank_account_id=bank.id,
                raw_bytes=(
                    b"date,narration,debit,credit,balance\n"
                    b"2026-11-16,NEFT SUPPLIER X,1180.00,,48820.00\n"
                ),
                actor_user_id=CLIENT_A,
                actor_role="client",
            )
            txn = imported.transactions[0]
            bk_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.apply_manual_match",
                entity_type="bank_transaction",
                entity_id=txn.id,
                kind="ambiguous_bank_match",
                summary="Approve match",
                evidence={},
                suggested_action="Approve",
                proposed_payload={
                    "bank_transaction_id": str(txn.id),
                    "target_type": "invoice",
                    "target_id": str(inv_list[0].id),
                    "allocated_amount": "1180.00",
                    "post_settlement_journal": False,
                },
                requested_by=CLIENT_A,
            )
            await reject_review_item(
                session,
                organization_id=ORG_A,
                review_id=bk_rev["id"],
                decided_by=REVIEWER,
                actor_role="reviewer",
                reason="Wrong vendor invoice match",
            )

        # Attempting to execute consequential match against rejected bank review fails closed
        match_attempt = await execute_tool(
            "bookkeeping.apply_manual_match",
            {
                "bank_transaction_id": str(txn.id),
                "target_type": "invoice",
                "target_id": str(inv_list[0].id),
                "allocated_amount": "1180.00",
                "post_settlement_journal": False,
                "review_item_id": str(bk_rev["id"]),
                "idempotency_key": "rej-match-try",
            },
            ExecutionContext(
                organization_id=ORG_A,
                user_id=REVIEWER,
                role=Role.reviewer,
                agent_name="bookkeeping",
                allowed_tools=frozenset({"bookkeeping.apply_manual_match"}),
            ),
            session=session,
            settings=cfg,
        )
        assert match_attempt.status == ToolExecutionStatus.approval_required
        txn_after = await get_bank_transaction(
            session, organization_id=ORG_A, bank_transaction_id=txn.id
        )
        assert txn_after is not None
        assert txn_after.is_reconciled is False
        assert txn_after.matched_amount == Decimal("0.00")

        # Cross-category guard: invoice verifier cannot accept exception review ID even if approved
        async with session.begin():
            cat_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.override_exception",
                entity_type="client_period",
                entity_id=inv_list[0].id,
                kind="gst_validation_issue",
                summary="Wrong category test",
                evidence={},
                suggested_action="Approve",
                proposed_payload={"id": str(inv_list[0].id)},
                requested_by=CLIENT_A,
            )
            await approve_review_item(
                session,
                organization_id=ORG_A,
                review_id=cat_rev["id"],
                decided_by=REVIEWER,
                actor_role="reviewer",
            )
        with pytest.raises(ForbiddenError, match="category"):
            async with session.begin():
                await verify_and_consume_review_approval(
                    session,
                    organization_id=ORG_A,
                    review_id=cat_rev["id"],
                    expected_action_type="bookkeeping.override_exception",
                    expected_entity_type="client_period",
                    expected_entity_id=inv_list[0].id,
                    live_payload={"id": str(inv_list[0].id)},
                    executing_actor_id=REVIEWER,
                    consume=True,
                    tool_execution_id=uuid4(),
                    expected_category=ReviewCategory.invoice_approval,
                )
    finally:
        await session.close()


async def test_phase6_workflow_crash_recovery_and_bank_adjustment_tool() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_tenants(session)
        http = _http_client(session)
        inv_doc, inv_path = await _insert_doc(
            session, org_id=ORG_A, uploader_id=CLIENT_A, filename="pur-inv-crash.png"
        )
        storage = _FakeStorage({inv_path: _png_bytes("PUR-CRASH")})
        cfg = _settings()
        factory = _session_factory(session)

        task_id = UUID(
            http.post(
                "/api/v1/tasks",
                json={
                    "type": "monthly_close",
                    "message": "Close 2026-11",
                    "document_ids": [str(inv_doc)],
                    "idempotency_key": "p6-crash-e2e-1",
                },
            ).json()["id"]
        )

        # Simulate worker crash right after Step 2 (prepare checkpoint committed)
        def _crash_after_prepare(stage: str) -> None:
            if stage == "after_prepare":
                raise TimeoutError("Simulated worker crash after prepare")

        await run_worker_once(
            factory,
            config=WorkerConfig(worker_id="crash-w1", heartbeat_interval_seconds=60.0),
            settings=cfg,
            storage_client=storage,
            fault_injector=_crash_after_prepare,
        )
        # Re-queue cleanly (bypassing backoff delay) and recover from checkpoint
        async with session.begin():
            await session.execute(
                sa.update(tasks_table)
                .where(tasks_table.c.id == task_id)
                .values(next_run_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="crash-w2", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "waiting_approval"

        revs = http.get(f"/api/v1/reviews?task_id={task_id}").json()["items"]
        assert len(revs) == 1
        r1_id = UUID(revs[0]["id"])
        assert (
            http.post(
                f"/api/v1/reviews/{r1_id}/approve",
                headers={"X-Dev-Role": "reviewer"},
                json={"notes": "Recovered cleanly"},
            ).status_code
            == 200
        )
        assert (
            await run_worker_once(
                factory,
                config=WorkerConfig(worker_id="crash-w3", heartbeat_interval_seconds=60.0),
                settings=cfg,
                storage_client=storage,
            )
            is True
        )
        assert http.get(f"/api/v1/tasks/{task_id}").json()["status"] == "completed"

        # Verify consequential bank adjustment approval via Tool Executor + single-use consumption
        # ('2026-11' is now closed after crash-w3; open '2026-12' for the new adjustment test)
        async with session.begin():
            await create_financial_period(
                session,
                organization_id=ORG_A,
                payload=FinancialPeriodCreate(period_code="2026-12"),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            bank_gl2 = await create_account(
                session,
                organization_id=ORG_A,
                payload=AccountCreate(
                    code="1013",
                    name="Adj HDFC GL",
                    account_type=AccountType.asset,
                    normal_balance=NormalBalance.debit,
                    currency="INR",
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            bank = await create_bank_account(
                session,
                organization_id=ORG_A,
                payload=BankAccountCreate(
                    account_name="Adj HDFC",
                    bank_name="HDFC",
                    account_number_last4="9876",
                    currency="INR",
                    gl_account_id=bank_gl2.id,
                    opening_balance=Decimal("10000.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            imp = await import_csv_bank_statement(
                session,
                organization_id=ORG_A,
                bank_account_id=bank.id,
                raw_bytes=(
                    b"date,narration,debit,credit,balance\n"
                    b"2026-12-18,SMS ALERT CHARGE,118.00,,9882.00\n"
                ),
                actor_user_id=CLIENT_A,
                actor_role="client",
            )
            txn = imp.transactions[0]
            adj_rev, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.approve_adjustment",
                entity_type="bank_transaction",
                entity_id=txn.id,
                kind="bank_only_adjustment",
                summary="Approve bank charge adjustment",
                evidence={"narration": txn.narration},
                suggested_action="Approve adjustment posting.",
                proposed_payload={
                    "bank_transaction_id": str(txn.id),
                    "bank_account_id": str(bank.id),
                    "direction": txn.direction,
                    "amount": f"{txn.amount:.2f}",
                    "currency": txn.currency,
                    "offset_account_id": None,
                },
                requested_by=CLIENT_A,
                required_permission="admin",
            )
        # Non-admin reviewer cannot approve admin-gated adjustment
        assert (
            http.post(
                f"/api/v1/reviews/{adj_rev['id']}/approve",
                headers={"X-Dev-Role": "reviewer"},
                json={},
            ).status_code
            == 403
        )
        # Admin approves adjustment
        assert (
            http.post(
                f"/api/v1/reviews/{adj_rev['id']}/approve",
                headers={"X-Dev-Role": "admin"},
                json={"notes": "Approved bank charge"},
            ).status_code
            == 200
        )
        adj_res = await execute_tool(
            "bookkeeping.approve_adjustment",
            {
                "bank_transaction_id": str(txn.id),
                "review_item_id": str(adj_rev["id"]),
                "idempotency_key": "adj-exec-1",
            },
            ExecutionContext(
                organization_id=ORG_A,
                user_id=ADMIN,
                role=Role.admin,
                agent_name="bookkeeping",
                allowed_tools=frozenset({"bookkeeping.approve_adjustment"}),
            ),
            session=session,
            settings=cfg,
        )
        assert adj_res.status == ToolExecutionStatus.succeeded
        hist = http.get(
            f"/api/v1/reviews/{adj_rev['id']}/history",
            headers={"X-Dev-Role": "admin"},
        ).json()
        assert hist["review"]["status"] == "consumed"
        assert hist["consumed_execution"] is not None
    finally:
        await session.close()


async def test_approve_and_supersede_are_mutually_exclusive() -> None:
    """Approval and supersession must be mutually exclusive for the same proposal version."""
    from backend.core.errors import ConflictError
    from backend.db.runtime.reviews import ReviewGoneError, supersede_review_with_new_proposal

    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_tenants(session)

        # Case 1: Approval wins -> supersession must be rejected with ConflictError
        async with session.begin():
            rev_approve_first, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.override_exception",
                entity_type="client_period",
                entity_id=uuid4(),
                kind="gst_validation_issue",
                summary="Approve first",
                evidence={},
                suggested_action="Decide",
                proposed_payload={"val": "v1"},
                requested_by=CLIENT_A,
            )
            await approve_review_item(
                session,
                organization_id=ORG_A,
                review_id=rev_approve_first["id"],
                decided_by=REVIEWER,
                actor_role="reviewer",
                expected_version=1,
            )
        with pytest.raises(ConflictError, match="already approved"):
            async with session.begin():
                await supersede_review_with_new_proposal(
                    session,
                    organization_id=ORG_A,
                    predecessor_review_id=rev_approve_first["id"],
                    new_proposed_payload={"val": "v2"},
                    change_reason="Late supersession",
                )

        # Case 2: Supersession wins -> approval must be rejected with ReviewGoneError
        async with session.begin():
            rev_supersede_first, _ = await create_or_get_review_item(
                session,
                organization_id=ORG_A,
                action_type="bookkeeping.override_exception",
                entity_type="client_period",
                entity_id=uuid4(),
                kind="gst_validation_issue",
                summary="Supersede first",
                evidence={},
                suggested_action="Decide",
                proposed_payload={"val": "v1"},
                requested_by=CLIENT_A,
            )
            await supersede_review_with_new_proposal(
                session,
                organization_id=ORG_A,
                predecessor_review_id=rev_supersede_first["id"],
                new_proposed_payload={"val": "v2"},
                change_reason="Supersede first",
            )
        with pytest.raises(ReviewGoneError):
            async with session.begin():
                await approve_review_item(
                    session,
                    organization_id=ORG_A,
                    review_id=rev_supersede_first["id"],
                    decided_by=REVIEWER,
                    actor_role="reviewer",
                    expected_version=1,
                )
    finally:
        await session.close()
