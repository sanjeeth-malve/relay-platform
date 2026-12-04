"""Offline API integration, auth boundary, and contract checks for Bookkeeping Phase 5."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend.api.routes.documents import get_storage_client
from backend.core.config import Settings, get_settings
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import DownloadedObject
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from tests.helpers.fake_pg_session import SqliteAsyncSession

REPO_ROOT = Path(__file__).resolve().parent.parent

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
UNKNOWN_ORG = UUID("22222222-2222-4222-8222-222222222888")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")
ADMIN = UUID("11111111-1111-4111-8111-111111111113")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _test_settings() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:fake_secret_pw@localhost:5432/postgres",
        SUPABASE_SECRET_KEY="sb_secret_phase5_route_test_only",
        _env_file=None,
    )


def _png_bytes(label: str) -> bytes:
    img = Image.new("RGB", (240, 80), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((10, 20), label, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeDownloadStorage:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = dict(objects)

    async def download_object(self, path: str, *, max_bytes: int = 10_485_760) -> DownloadedObject:
        del max_bytes
        if path not in self._objects:
            raise KeyError(f"Missing fake object: {path}")
        raw = self._objects[path]
        return DownloadedObject(
            bucket="documents",
            path=path,
            content_type="image/png",
            size_bytes=len(raw),
            content=raw,
        )


async def _seed_orgs_and_users(session: SqliteAsyncSession) -> None:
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
                    "name": "Other Co LLP",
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
                    "display_name": "Dev Reviewer",
                    "email": "reviewer@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ADMIN,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Dev Admin",
                    "email": "admin@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )


def _build_client(session: SqliteAsyncSession, storage: _FakeDownloadStorage) -> TestClient:
    settings = _test_settings()
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_storage_client] = lambda: storage
    return TestClient(app)


async def test_bookkeeping_document_extract_and_list_extractions_routes() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    try:
        await _seed_orgs_and_users(session)
        doc_a = uuid4()
        doc_b = uuid4()
        path_a = f"relay_sanjeet/{ORG_A}/{doc_a}/pur-inv-104.png"
        path_b = f"relay_sanjeet/{ORG_B}/{doc_b}/other-inv.png"
        now = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
        await session.execute(
            sa.insert(documents_table).values(
                [
                    {
                        "id": doc_a,
                        "organization_id": ORG_A,
                        "client_uploaded_by": CLIENT_A,
                        "client_uploader_role": "client",
                        "kind": "invoice",
                        "storage_path": path_a,
                        "status": "uploaded",
                        "original_filename": "pur-inv-104.png",
                        "content_type": "image/png",
                        "size_bytes": 1200,
                        "uploaded_at": now,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": doc_b,
                        "organization_id": ORG_B,
                        "client_uploaded_by": CLIENT_B,
                        "client_uploader_role": "client",
                        "kind": "invoice",
                        "storage_path": path_b,
                        "status": "uploaded",
                        "original_filename": "other-inv.png",
                        "content_type": "image/png",
                        "size_bytes": 1200,
                        "uploaded_at": now,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )
        storage = _FakeDownloadStorage({path_a: _png_bytes("PUR-104"), path_b: _png_bytes("B-1")})
        http = _build_client(session, storage)

        # Client triggers extraction on own document with deterministic fake LLM
        r_ext = http.post(f"/api/v1/bookkeeping/documents/{doc_a}/extract")
        assert r_ext.status_code == 200
        ext_body = r_ext.json()
        assert ext_body["reused_cached"] is False
        assert ext_body["extraction"]["doc_type"] == "purchase_invoice"
        assert ext_body["extraction"]["llm_mode"] == "fake"
        assert ext_body["extraction"]["status"] == "completed"
        assert "fake_secret_pw" not in r_ext.text
        assert "sb_secret" not in r_ext.text

        # Second call reuses cached extraction idempotently
        r_ext2 = http.post(f"/api/v1/bookkeeping/documents/{doc_a}/extract")
        assert r_ext2.status_code == 200
        assert r_ext2.json()["reused_cached"] is True

        # Listing extractions for doc_a returns single cached record
        r_list = http.get(f"/api/v1/bookkeeping/documents/{doc_a}/extractions")
        assert r_list.status_code == 200
        assert len(r_list.json()) == 1
        assert r_list.json()[0]["id"] == ext_body["extraction"]["id"]

        # Reject forged actor/tenant/task fields on POST /extract
        r_forged = http.post(
            f"/api/v1/bookkeeping/documents/{doc_a}/extract",
            json={"actor_user_id": str(REVIEWER), "actor_role": "reviewer"},
        )
        assert r_forged.status_code == 422

        # Cross-tenant isolation: client from ORG_A cannot extract or list ORG_B documents
        assert (
            http.post(
                f"/api/v1/bookkeeping/documents/{doc_a}/extract?organization_id={ORG_B}"
            ).status_code
            == 403
        )
        assert http.post(f"/api/v1/bookkeeping/documents/{doc_b}/extract").status_code == 404
        assert http.get(f"/api/v1/bookkeeping/documents/{doc_b}/extractions").status_code == 404

        # Invalid/system X-Dev-Role cannot escalate privileges; AUTH_MODE=prod fails closed
        assert (
            http.post(
                f"/api/v1/bookkeeping/documents/{doc_a}/extract",
                headers={"X-Dev-Role": "system"},
            ).status_code
            == 400
        )
        prod_settings = Settings(
            AUTH_MODE="prod",
            SUPABASE_URL="https://projref.supabase.co",
            LLM_MODE="fake",
            _env_file=None,
        )
        prod_app = create_app(settings=prod_settings)
        prod_app.dependency_overrides[get_settings] = lambda: prod_settings
        prod_http = TestClient(prod_app)
        assert prod_http.post(f"/api/v1/bookkeeping/documents/{doc_a}/extract").status_code == 401
        assert (
            prod_http.post("/api/v1/bookkeeping/periods/2026-11/monthly-close").status_code == 401
        )

        # Inactive user profile fails closed even in AUTH_MODE=dev
        await session.execute(
            sa.update(user_profiles_table)
            .where(user_profiles_table.c.id == CLIENT_A)
            .values(is_active=False)
        )
        assert http.post(f"/api/v1/bookkeeping/documents/{doc_a}/extract").status_code == 403
        assert http.get("/api/v1/bookkeeping/periods/2026-11/close-status").status_code == 403
    finally:
        await session.close()


async def test_bookkeeping_close_status_and_monthly_close_api_security_lifecycle() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    try:
        await _seed_orgs_and_users(session)
        doc_a = uuid4()
        path_a = f"relay_sanjeet/{ORG_A}/{doc_a}/pur-inv-104.png"
        now = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
        await session.execute(
            sa.insert(documents_table).values(
                id=doc_a,
                organization_id=ORG_A,
                client_uploaded_by=CLIENT_A,
                client_uploader_role="client",
                kind="invoice",
                storage_path=path_a,
                status="uploaded",
                original_filename="pur-inv-104.png",
                content_type="image/png",
                size_bytes=1200,
                uploaded_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        storage = _FakeDownloadStorage({path_a: _png_bytes("PUR-104")})
        http = _build_client(session, storage)
        rev_headers = {"X-Dev-Role": "reviewer"}

        # Client cannot invoke monthly close
        r_client_close = http.post(
            "/api/v1/bookkeeping/periods/2026-11/monthly-close",
            json={"auto_post_eligible": True},
        )
        assert r_client_close.status_code == 403

        # Malformed period and cross-tenant close-status checks fail cleanly
        assert http.get("/api/v1/bookkeeping/periods/2026-13/close-status").status_code == 422
        assert (
            http.get(
                f"/api/v1/bookkeeping/periods/2026-11/close-status?organization_id={ORG_B}"
            ).status_code
            == 403
        )
        assert (
            http.get(
                f"/api/v1/bookkeeping/periods/2026-11/close-status?organization_id={UNKNOWN_ORG}",
                headers=rev_headers,
            ).status_code
            == 404
        )

        # Forged approval/actor fields are strictly rejected with 422
        for bad_payload in [
            {"human_approved_bank_matching": True},
            {"bank_matching_approved_by": str(ADMIN)},
            {"apply_exact_bank_matches": True},
            {"post_settlement_journals": True},
            {"actor_user_id": str(ADMIN), "actor_role": "admin"},
            {"organization_id": str(ORG_B)},
        ]:
            resp = http.post(
                "/api/v1/bookkeeping/periods/2026-11/monthly-close",
                headers=rev_headers,
                json=bad_payload,
            )
            assert resp.status_code == 422

        # Seed default COA and open period 2026-11 as reviewer
        assert (
            http.post("/api/v1/bookkeeping/accounts/seed-default", headers=rev_headers).status_code
            == 200
        )
        assert (
            http.post(
                "/api/v1/bookkeeping/periods",
                headers=rev_headers,
                json={"period_code": "2026-11"},
            ).status_code
            == 201
        )

        # First monthly close pass stages draft purchase invoice and refuses to auto-post unapproved
        r_close_1 = http.post(
            "/api/v1/bookkeeping/periods/2026-11/monthly-close",
            headers=rev_headers,
            json={"auto_post_eligible": True, "run_bank_matching": False},
        )
        assert r_close_1.status_code == 200
        b1 = r_close_1.json()
        assert b1["workflow_mode"] == "domain_orchestration_only"
        assert b1["shared_task_executed"] is False
        assert b1["verifier_checked"] is False
        assert b1["document_outcomes"][0]["disposition"] == "staged_invoice"
        assert b1["posting_outcomes"][0]["status"] == "skipped_requires_approval"
        assert b1["period_status"]["posted_invoices"] == 0
        assert b1["trial_balance"]["is_balanced"] is True

        inv_id = b1["document_outcomes"][0]["target_entity_id"]
        assert inv_id is not None

        # Human reviewer explicitly approves the staged invoice
        r_app = http.post(f"/api/v1/bookkeeping/invoices/{inv_id}/approve", headers=rev_headers)
        assert r_app.status_code == 200
        assert r_app.json()["workflow_status"] == "approved"

        # Second monthly close pass posts human-approved invoice and reports ready_to_close
        r_close_2 = http.post(
            "/api/v1/bookkeeping/periods/2026-11/monthly-close",
            headers=rev_headers,
            json={"auto_post_eligible": True, "run_bank_matching": True},
        )
        assert r_close_2.status_code == 200
        b2 = r_close_2.json()
        assert b2["posting_outcomes"][0]["status"] == "posted"
        assert b2["period_status"]["posted_invoices"] == 1
        assert b2["trial_balance"]["is_balanced"] is True
        assert b2["outcome_status"] == "ready_to_close"

        r_status = http.get(
            "/api/v1/bookkeeping/periods/2026-11/close-status",
            headers=rev_headers,
        )
        assert r_status.status_code == 200
        sbody = r_status.json()
        assert sbody["period_status"]["posted_invoices"] == 1
        assert sbody["trial_balance"]["is_balanced"] is True
    finally:
        await session.close()


async def test_propose_bank_adjustment_endpoint_records_authenticated_actor_audit() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    try:
        await _seed_orgs_and_users(session)
        http = _build_client(session, _FakeDownloadStorage({}))
        rev_headers = {"X-Dev-Role": "reviewer"}

        assert (
            http.post("/api/v1/bookkeeping/accounts/seed-default", headers=rev_headers).status_code
            == 200
        )
        r_bank = http.post(
            "/api/v1/reconciliation/bank-accounts",
            headers=rev_headers,
            json={
                "account_name": "HDFC Operating",
                "bank_name": "HDFC Bank",
                "account_number_last4": "4321",
                "currency": "INR",
            },
        )
        assert r_bank.status_code == 201
        bank_acct_id = r_bank.json()["id"]

        csv_bytes = (
            b"Date,Description,Debit,Credit,Balance\n2026-11-18,SMS ALERT CHARGES,150.00,,5000.00\n"
        )
        r_imp = http.post(
            f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/import-csv",
            files={"file": ("chg.csv", csv_bytes, "text/csv")},
        )
        assert r_imp.status_code == 201
        txn_id = r_imp.json()["transactions"][0]["id"]

        r_prop = http.post(f"/api/v1/reconciliation/transactions/{txn_id}/propose-adjustment")
        assert r_prop.status_code == 200
        assert UUID(r_prop.json()["review_item_id"])

        r_aud = http.get(
            f"/api/v1/bookkeeping/audit-events?entity_type=bank_transaction&entity_id={txn_id}"
        )
        assert r_aud.status_code == 200
        events = r_aud.json()["items"]
        proposed = [ev for ev in events if ev["event_type"] == "bank_adjustment.proposed"]
        assert len(proposed) == 1
        assert proposed[0]["actor_user_id"] == str(CLIENT_A)
        assert proposed[0]["actor_role"] == "client"
    finally:
        await session.close()


def test_cr010_and_locked_lead_boundaries_remain_unmodified() -> None:
    cr_text = (REPO_ROOT / "docs" / "contracts" / "CHANGE_REQUESTS.md").read_text(encoding="utf-8")
    assert "APPROVED (Project-Owner-Confirmed on 2026-12-03 — Active Ownership Transfer)" in cr_text
    assert "| CR-010 |" in cr_text
    assert "| CR-011 |" in cr_text
    assert (
        "Project-owner-confirmed Lead approval on 2026-12-03 "
        "(Lead identity & exact approval timestamp not recorded)" in cr_text
    )

    # CR-011 approved workflow package contains only deterministic workflow orchestration.
    wf_dir = REPO_ROOT / "backend" / "workflows"
    children = sorted(p.name for p in wf_dir.iterdir() if p.name != "__pycache__")
    assert children == [
        ".gitkeep",
        "__init__.py",
        "execute_task.py",
        "gst_return_prep.py",
        "hitl_reprocessing.py",
    ], f"Unexpected files in {wf_dir}: {children}"

    # Unassigned domains must remain absent until explicit team split.
    for domain in ("claims", "hiring", "support"):
        assert not (REPO_ROOT / "backend" / "agents" / domain).exists()
        assert not (REPO_ROOT / "backend" / "api" / "routes" / f"{domain}.py").exists()
