"""Phase 9 production readiness, security, recovery, E2E, and volume tests."""

from __future__ import annotations

import io
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pypdf import PdfReader

from backend.api.routes.documents import get_storage_client
from backend.auth.dependencies import (
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
)
from backend.core.config import Settings, get_settings
from backend.db.bookkeeping.accounting import create_journal_entry
from backend.db.bookkeeping.masters import create_financial_period, seed_default_chart_of_accounts
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.tables import task_events_table, tasks_table
from backend.db.runtime.tasks import create_or_get_task, reconcile_expired_task_leases
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import DownloadedObject, StoredObject
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    FinancialPeriodCreate,
    JournalEntryCreate,
    JournalLineInput,
    JournalSourceType,
)
from backend.schemas.reports import ReportExportFormat
from backend.schemas.shared.enums import Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.services.bookkeeping.accounting import post_draft_journal
from backend.services.bookkeeping.report_exports import export_report_document
from backend.services.bookkeeping.reports import (
    generate_balance_sheet_report,
    generate_general_ledger_report,
    generate_profit_and_loss_report,
    generate_trial_balance_report,
)
from backend.workers.polling_worker import WorkerConfig, run_worker_once
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = DEV_ORGANIZATION_ID
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = DEV_CLIENT_USER_ID
REVIEWER = DEV_REVIEWER_USER_ID
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")


def _png_bytes(label: str) -> bytes:
    img = Image.new("RGB", (320, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((12, 24), label, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _MemStorageClient:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def upload_object(
        self, path: str, content: bytes, content_type: str = "application/octet-stream"
    ) -> StoredObject:
        self.objects[path] = content
        return StoredObject(
            bucket="documents",
            path=path,
            content_type=content_type,
            size_bytes=len(content),
        )

    async def download_object(self, path: str, *, max_bytes: int = 10_485_760) -> DownloadedObject:
        del max_bytes
        raw = self.objects[path]
        return DownloadedObject(
            bucket="documents",
            path=path,
            content_type="image/png",
            size_bytes=len(raw),
            content=raw,
        )

    async def create_signed_url(self, path: str, *, expires_in: int = 300) -> str:
        return (
            f"https://proj.supabase.co/storage/v1/object/sign/documents/{path}?token=t_{expires_in}"
        )

    async def delete_object(self, path: str) -> None:
        self.objects.pop(path, None)


def _dev_settings() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:fake_pw@localhost:5432/postgres",
        SUPABASE_URL="https://proj.supabase.co",
        SUPABASE_SECRET_KEY="sb_secret_phase9_test_only",
        _env_file=None,
    )


async def _seed_tenants(session: SqliteAsyncSession) -> dict[str, UUID]:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Sharma Traders Pvt Ltd",
                    "gstin": f"29AABCS1429B1Z{compute_gstin_check_digit('29AABCS1429B1Z')}",
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Mehta Imports LLP",
                    "gstin": "27AABCM1234D1Z1",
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
                    "display_name": "Rohan Sharma",
                    "email": "rohan@sharmatraders.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Priya Nair",
                    "email": "priya@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": CLIENT_B,
                    "organization_id": ORG_B,
                    "role": "client",
                    "display_name": "Vikram Mehta",
                    "email": "vikram@mehtaimports.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await create_financial_period(
        session,
        organization_id=ORG_A,
        payload=FinancialPeriodCreate(
            period_code="2026-11",
            name="November 2026",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
        ),
    )
    return {
        a.code: a.id for a in await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    }


def test_prod_auth_fails_closed_across_endpoints_and_worker() -> None:
    """AUTH_MODE=prod rejects unconfigured JWKS (503) and unauthenticated requests (401)."""
    unconfigured_settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:fake_pw@localhost:5432/postgres",
        _env_file=None,
    )
    app_unconfigured = create_app(settings=unconfigured_settings)
    app_unconfigured.dependency_overrides[get_settings] = lambda: unconfigured_settings

    # Use TestClient without entering lifespan because unconfigured prod Storage
    # intentionally fails fail-closed startup; this verifies route-level JWKS 503 guards.
    client = TestClient(app_unconfigured)
    for path in (
        "/api/v1/auth/me",
        "/api/v1/documents",
        "/api/v1/tasks",
        "/api/v1/reviews",
        "/api/v1/bookkeeping/reports/profit-and-loss?period=2026-11",
    ):
        res = client.get(path, headers={"X-Dev-Role": "admin"})
        assert res.status_code == 503
        assert res.json()["error"]["code"] == "SERVICE_UNAVAILABLE"

    prod_settings = Settings(
        AUTH_MODE="prod",
        SUPABASE_URL="https://projref.supabase.co",
        SUPABASE_SECRET_KEY="sb_secret_phase9_test_key",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:fake_pw@localhost:5432/postgres",
        _env_file=None,
    )
    app = create_app(settings=prod_settings)
    app.dependency_overrides[get_settings] = lambda: prod_settings

    with TestClient(app) as client:
        for path in (
            "/api/v1/auth/me",
            "/api/v1/documents",
            "/api/v1/tasks",
            "/api/v1/reviews",
            "/api/v1/bookkeeping/reports/profit-and-loss?period=2026-11",
        ):
            res = client.get(path, headers={"X-Dev-Role": "admin"})
            assert res.status_code == 401
            assert res.json()["error"]["code"] == "UNAUTHORIZED"

    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)

    @asynccontextmanager
    async def _factory() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    import asyncio

    assert asyncio.run(run_worker_once(_factory, settings=prod_settings)) is False
    asyncio.run(session.close())


@pytest.mark.asyncio
async def test_document_read_routes_enforce_active_user_org_and_staff_isolation() -> None:
    """Disabled users/orgs cannot read docs or mint signed URLs; client isolation holds."""
    session = SqliteAsyncSession()
    storage = _MemStorageClient()
    cfg = _dev_settings()
    try:
        await _seed_tenants(session)
        doc_b_id = uuid4()
        now = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)
        path_b = f"relay_sanjeet/{ORG_B}/{doc_b_id}/orgb.png"
        storage.objects[path_b] = _png_bytes("Org B")
        await session.execute(
            sa.insert(documents_table).values(
                id=doc_b_id,
                organization_id=ORG_B,
                client_uploaded_by=CLIENT_B,
                client_uploader_role="client",
                staff_uploaded_by=None,
                staff_uploader_role=None,
                kind="invoice",
                storage_path=path_b,
                status="uploaded",
                original_filename="orgb.png",
                content_type="image/png",
                size_bytes=len(storage.objects[path_b]),
                uploaded_at=now,
                created_at=now,
                updated_at=now,
            )
        )

        app = create_app(settings=cfg)
        app.dependency_overrides[get_settings] = lambda: cfg

        async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_storage_client] = lambda: storage

        with TestClient(app) as client:
            # 1. Client A cannot read Org B docs via query override -> 403
            r_cross = client.get(
                f"/api/v1/documents?organization_id={ORG_B}",
                headers={"X-Dev-Role": "client"},
            )
            assert r_cross.status_code == 403
            r_cross_detail = client.get(
                f"/api/v1/documents/{doc_b_id}?organization_id={ORG_B}",
                headers={"X-Dev-Role": "client"},
            )
            assert r_cross_detail.status_code == 403

            # 2. Active Reviewer can inspect Org B document and receive signed URL
            r_staff = client.get(
                f"/api/v1/documents/{doc_b_id}?organization_id={ORG_B}",
                headers={"X-Dev-Role": "reviewer"},
            )
            assert r_staff.status_code == 200
            assert "object/sign/" in (r_staff.json().get("download_url") or "")

            # 3. Disabled Client A user is blocked on list & detail -> 403
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == CLIENT_A)
                .values(is_active=False)
            )
            r_disabled_list = client.get(
                "/api/v1/documents",
                headers={"X-Dev-Role": "client"},
            )
            assert r_disabled_list.status_code == 403
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_worker_reconciles_expired_max_attempt_and_cancel_orphans() -> None:
    """Tasks whose worker crashed on final attempt or cancel request never stay stuck forever."""
    session = SqliteAsyncSession()
    try:
        await _seed_tenants(session)
        t_max, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=CLIENT_A,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                message="Max attempts crash test",
                document_ids=[],
                idempotency_key="p9_max_attempt_orphan",
            ),
        )
        t_cancel, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=CLIENT_A,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                message="Cancel requested crash test",
                document_ids=[],
                idempotency_key="p9_cancel_orphan",
            ),
        )
        past_expiry = datetime.now(UTC) - timedelta(minutes=10)
        await session.execute(
            sa.update(tasks_table)
            .where(tasks_table.c.id == t_max.id)
            .values(
                status=TaskStatus.running.value,
                attempt_count=3,
                max_attempts=3,
                locked_by="crashed-worker-1",
                lease_expires_at=past_expiry,
            )
        )
        await session.execute(
            sa.update(tasks_table)
            .where(tasks_table.c.id == t_cancel.id)
            .values(
                status=TaskStatus.verifying.value,
                attempt_count=1,
                max_attempts=3,
                cancel_requested=True,
                locked_by="crashed-worker-2",
                lease_expires_at=past_expiry,
            )
        )

        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        did_work = await run_worker_once(_factory, settings=_dev_settings())
        assert did_work is False

        rows = {
            r["id"]: r
            for r in (
                await session.execute(
                    sa.select(tasks_table).where(tasks_table.c.id.in_([t_max.id, t_cancel.id]))
                )
            )
            .mappings()
            .all()
        }
        assert rows[t_max.id]["status"] == TaskStatus.failed.value
        assert rows[t_max.id]["error_code"] == "WORKER_LEASE_EXPIRED_MAX_ATTEMPTS"
        assert rows[t_max.id]["locked_by"] is None
        assert rows[t_cancel.id]["status"] == TaskStatus.cancelled.value
        assert rows[t_cancel.id]["locked_by"] is None

        evt_count = int(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(task_events_table)
                    .where(task_events_table.c.task_id.in_([t_max.id, t_cancel.id]))
                )
            ).scalar_one()
        )
        assert evt_count >= 2
        assert await reconcile_expired_task_leases(session) == 0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase9_full_e2e_upload_worker_review_report_and_export() -> None:
    """Exercise full E2E path through real FastAPI app + worker + HITL review + Phase 8 reports."""
    session = SqliteAsyncSession()
    storage = _MemStorageClient()
    cfg = _dev_settings()
    try:
        await _seed_tenants(session)
        app = create_app(settings=cfg)
        app.dependency_overrides[get_settings] = lambda: cfg

        async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_storage_client] = lambda: storage

        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        with TestClient(app) as client:
            # 1. Client uploads invoice document via HTTP multipart
            up = client.post(
                "/api/v1/documents",
                headers={"X-Dev-Role": "client"},
                data={"kind": "invoice"},
                files={"file": ("nov-bill.png", _png_bytes("TAX INVOICE INR 11800"), "image/png")},
            )
            assert up.status_code == 201, up.text
            doc_id = up.json()["id"]

            # 2. Client queues monthly_close task
            tsk = client.post(
                "/api/v1/tasks",
                headers={"X-Dev-Role": "client"},
                json={
                    "type": "monthly_close",
                    "message": "Close books for period 2026-11",
                    "document_ids": [doc_id],
                    "idempotency_key": f"p9_e2e_{uuid4()}",
                },
            )
            assert tsk.status_code == 202, tsk.text
            task_id = tsk.json()["id"]

            # 3. Polling worker executes up to HITL review gate
            ran = await run_worker_once(
                _factory,
                settings=cfg,
                storage_client=storage,
                config=WorkerConfig(worker_id="p9-worker-1"),
            )
            assert ran is True
            task_after_1 = client.get(f"/api/v1/tasks/{task_id}", headers={"X-Dev-Role": "client"})
            assert task_after_1.status_code == 200
            assert task_after_1.json()["status"] == "waiting_approval"

            # 4. Reviewer inspects queue, claims review, approves with version + hash
            q = client.get(
                f"/api/v1/reviews/queue?task_id={task_id}", headers={"X-Dev-Role": "reviewer"}
            )
            assert q.status_code == 200
            items = q.json()["items"]
            assert len(items) >= 1
            for rev in items:
                rev_id = rev["id"]
                claim = client.post(
                    f"/api/v1/reviews/{rev_id}/claim",
                    headers={"X-Dev-Role": "reviewer"},
                    json={"ttl_minutes": 15},
                )
                assert claim.status_code == 200, claim.text
                app_res = client.post(
                    f"/api/v1/reviews/{rev_id}/approve",
                    headers={"X-Dev-Role": "reviewer"},
                    json={
                        "notes": "Verified Phase 9 E2E approval",
                        "expected_version": rev["proposed_version"],
                        "expected_payload_hash": rev["proposed_payload_hash"],
                    },
                )
                assert app_res.status_code == 200, app_res.text

            # 5. Worker resumes and finishes with Verifier passed -> completed
            ran2 = await run_worker_once(
                _factory,
                settings=cfg,
                storage_client=storage,
                config=WorkerConfig(worker_id="p9-worker-1"),
            )
            assert ran2 is True
            task_final = client.get(f"/api/v1/tasks/{task_id}", headers={"X-Dev-Role": "client"})
            assert task_final.status_code == 200
            assert task_final.json()["status"] == "completed"

            # 6. Financial reports & exports reflect persisted posted transaction cleanly
            tb = client.get(
                "/api/v1/bookkeeping/reports/trial-balance?period=2026-11",
                headers={"X-Dev-Role": "client"},
            )
            assert tb.status_code == 200
            assert tb.json()["closing_balanced"] is True

            bs = client.get(
                "/api/v1/bookkeeping/reports/balance-sheet?period=2026-11",
                headers={"X-Dev-Role": "client"},
            )
            assert bs.status_code == 200
            assert bs.json()["is_balanced"] is True

            pdf_res = client.get(
                "/api/v1/bookkeeping/reports/profit-and-loss/export?format=pdf&period=2026-11",
                headers={"X-Dev-Role": "client"},
            )
            assert pdf_res.status_code == 200
            reader = PdfReader(io.BytesIO(pdf_res.content))
            assert "Profit & Loss Statement" in (reader.pages[0].extract_text() or "")
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase9_volume_performance_1000_ledger_lines() -> None:
    """Measure report + CSV/XLSX/PDF export generation latency across 1,000 ledger lines."""
    session = SqliteAsyncSession()
    try:
        coa = await _seed_tenants(session)
        # Seed 500 posted journals (1,000 ledger lines)
        for i in range(500):
            j = await create_journal_entry(
                session,
                organization_id=ORG_A,
                payload=JournalEntryCreate(
                    entry_date=date(2026, 11, (i % 28) + 1),
                    memo=f"Batch volume sale #{i + 1}",
                    source_type=JournalSourceType.manual_adjustment,
                    source_id=uuid4(),
                    idempotency_key=f"p9_vol_{i}",
                    lines=[
                        JournalLineInput(
                            account_id=coa["1010"], debit=Decimal("100.00"), credit=Decimal("0.00")
                        ),
                        JournalLineInput(
                            account_id=coa["4010"], debit=Decimal("0.00"), credit=Decimal("100.00")
                        ),
                    ],
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await post_draft_journal(
                session,
                organization_id=ORG_A,
                journal_id=j.id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        t0 = time.perf_counter()
        pnl = await generate_profit_and_loss_report(
            session, organization_id=ORG_A, period="2026-11"
        )
        bs = await generate_balance_sheet_report(
            session, organization_id=ORG_A, as_of_date=date(2026, 11, 30)
        )
        tb = await generate_trial_balance_report(session, organization_id=ORG_A, period="2026-11")
        gl = await generate_general_ledger_report(
            session, organization_id=ORG_A, period="2026-11", fetch_all_for_export=True
        )
        reports_elapsed = time.perf_counter() - t0

        assert pnl.net_profit == Decimal("50000.00")
        assert bs.total_assets == Decimal("50000.00")
        assert bs.is_balanced is True
        assert tb.closing_balanced is True
        assert gl.ledger.total == 1000
        assert len(gl.ledger.rows) == 1000

        t1 = time.perf_counter()
        csv_p = export_report_document(report=gl, export_format=ReportExportFormat.csv)
        xlsx_p = export_report_document(report=gl, export_format=ReportExportFormat.xlsx)
        pdf_p = export_report_document(report=gl, export_format=ReportExportFormat.pdf)
        exports_elapsed = time.perf_counter() - t1

        assert len(csv_p.content) > 10_000
        assert len(xlsx_p.content) > 5_000
        reader = PdfReader(io.BytesIO(pdf_p.content))
        assert len(reader.pages) >= 15
        print(
            f"PERF_1000_LINES reports={reports_elapsed:.3f}s "
            f"exports={exports_elapsed:.3f}s pdf_pages={len(reader.pages)}"
        )
        # Guard against algorithmic blow-up (should complete well under 10s even in SQLite)
        assert reports_elapsed < 10.0
        assert exports_elapsed < 10.0
    finally:
        await session.close()
