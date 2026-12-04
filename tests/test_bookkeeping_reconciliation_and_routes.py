"""Phase 4 Bank Reconciliation, CSV/PDF Ingestion, Journeys C/D/E, and HTTP Route tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.core.config import Settings, get_settings
from backend.db.bookkeeping.accounting import get_trial_balance
from backend.db.document_extractions import document_extractions_table
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    ExtractedBankStatementPayload,
    ExtractedBankTransactionRow,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")
ADMIN = UUID("11111111-1111-4111-8111-111111111113")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def _seed_db(session: SqliteAsyncSession) -> None:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Sharma Traders Pvt Ltd",
                    "gstin": "29AABCS1429B1ZS",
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
                    "display_name": "Dev Client",
                    "email": "client@relay.local",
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


def _make_route_client(session: SqliteAsyncSession) -> TestClient:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


async def _bootstrap_http_org(http: TestClient) -> tuple[str, dict[str, str]]:
    rev = {"X-Dev-Role": "reviewer"}
    r_coa = http.post("/api/v1/bookkeeping/accounts/seed-default", headers=rev)
    assert r_coa.status_code == 200
    by_code = {row["code"]: row["id"] for row in r_coa.json()}
    r_per = http.post("/api/v1/bookkeeping/periods", headers=rev, json={"period_code": "2026-11"})
    assert r_per.status_code == 201
    r_bank = http.post(
        "/api/v1/reconciliation/bank-accounts",
        headers=rev,
        json={
            "account_name": "HDFC Current A/c",
            "bank_name": "HDFC Bank",
            "account_number_last4": "4321",
            "ifsc_code": "HDFC0001234",
            "opening_balance": "10000.00",
        },
    )
    assert r_bank.status_code == 201
    return r_bank.json()["id"], by_code


async def test_phase1_documents_rejects_csv_and_reconciliation_csv_hardens() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    await _seed_db(session)
    http = _make_route_client(session)
    bank_acct_id, _ = await _bootstrap_http_org(http)

    # Phase 1 /api/v1/documents upload MUST remain restricted to PDF/images (no regression!)
    phase1_csv = http.post(
        "/api/v1/documents",
        data={"kind": "bank_statement"},
        files={"file": ("stmt.csv", b"Date,Narration,Debit,Credit\n", "text/csv")},
    )
    assert phase1_csv.status_code == 400

    # Dedicated reconciliation CSV rejects binary PDF masquerading as CSV
    bad_pdf = http.post(
        f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/import-csv",
        files={"file": ("fake.csv", b"%PDF-1.7\nhello", "text/csv")},
    )
    assert bad_pdf.status_code == 400

    # CSV accepts reverse-chronological statement with formula injection & 2 same-day txns
    csv_payload = (
        b"Transaction Date,Narration,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
        b'12/11/2026,"=HYPERLINK(""http://evil"",""UPI COFFEE CAFE"")",500.00,,9000.00\n'
        b"12/11/2026,UPI COFFEE CAFE,500.00,,9500.00\n"
    )
    imported = http.post(
        f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/import-csv",
        files={"file": ("hdfc_nov.csv", csv_payload, "text/csv")},
    )
    assert imported.status_code == 201
    body = imported.json()
    assert body["statement"]["imported_count"] == 2
    assert any(
        "CSV_FORMULA_PREFIX_SANITIZED" in w for w in body["statement"]["continuity_warnings"]
    )
    assert "STATEMENT_ORDER_REVERSE_CHRONOLOGICAL" in body["statement"]["continuity_warnings"]
    assert not body["transactions"][0]["narration"].startswith("=")

    # Overlapping CSV with different filename/header row covering Nov 12 + new Nov 14 txn
    csv_overlap = (
        b"Transaction Date,Narration,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
        b"12/11/2026,UPI COFFEE CAFE,500.00,,9500.00\n"
        b'12/11/2026,"=HYPERLINK(""http://evil"",""UPI COFFEE CAFE"")",500.00,,9000.00\n'
        b"14/11/2026,NEFT CLIENT PAYMENT 001,,2500.00,11500.00\n"
    )
    imported_overlap = http.post(
        f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/import-csv",
        files={"file": ("hdfc_overlap.csv", csv_overlap, "text/csv")},
    )
    assert imported_overlap.status_code == 201
    ov_body = imported_overlap.json()
    assert ov_body["statement"]["skipped_duplicate_count"] == 2
    assert ov_body["statement"]["imported_count"] == 1


async def test_journey_c_full_monthly_close_matching_adjustment_and_reconciliation() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    await _seed_db(session)
    http = _make_route_client(session)
    bank_acct_id, by_code = await _bootstrap_http_org(http)

    # Opening balance journal so Bank GL starts at 10,000.00 (client blocked, reviewer allowed)
    rev = {"X-Dev-Role": "reviewer"}
    assert (
        http.post(
            "/api/v1/bookkeeping/journals",
            json={
                "entry_date": "2026-11-01",
                "memo": "Client blocked manual post",
                "idempotency_key": "open-bank-client-blocked",
                "auto_post": True,
                "lines": [
                    {"account_id": by_code["1010"], "debit": "10000.00"},
                    {"account_id": by_code["3000"], "credit": "10000.00"},
                ],
            },
        ).status_code
        == 403
    )
    r_open = http.post(
        "/api/v1/bookkeeping/journals",
        headers=rev,
        json={
            "entry_date": "2026-11-01",
            "memo": "Opening Bank Balance",
            "idempotency_key": "open-bank-1",
            "auto_post": True,
            "lines": [
                {"account_id": by_code["1010"], "debit": "10000.00"},
                {"account_id": by_code["3000"], "credit": "10000.00"},
            ],
        },
    )
    assert r_open.status_code == 201

    # Sales Invoice INV-SALE-001 (1180.00) & Purchase Bill BILL-009 (2360.00):
    # client may submit draft invoices, but only reviewer/admin may post to GL!
    r_sale = http.post(
        "/api/v1/bookkeeping/invoices",
        json={
            "direction": "sales",
            "party": {"name": "Asha Retail"},
            "invoice_number": "INV-SALE-001",
            "invoice_date": "2026-11-05",
            "taxable_total": "1000.00",
            "cgst_total": "90.00",
            "sgst_total": "90.00",
            "grand_total": "1180.00",
        },
    )
    assert r_sale.status_code == 201
    sale_id = r_sale.json()["id"]
    assert http.post(f"/api/v1/bookkeeping/invoices/{sale_id}/post").status_code == 403
    assert http.post(f"/api/v1/bookkeeping/invoices/{sale_id}/post", headers=rev).status_code == 200

    r_bill = http.post(
        "/api/v1/bookkeeping/invoices",
        json={
            "direction": "purchase",
            "party": {"name": "Ramesh Steel Co"},
            "invoice_number": "BILL-009",
            "invoice_date": "2026-11-06",
            "taxable_total": "2000.00",
            "cgst_total": "180.00",
            "sgst_total": "180.00",
            "grand_total": "2360.00",
        },
    )
    assert r_bill.status_code == 201
    bill_id = r_bill.json()["id"]
    assert http.post(f"/api/v1/bookkeeping/invoices/{bill_id}/post", headers=rev).status_code == 200

    # Bank CSV with 1 receipt (1180), 1 payment (2360), and 1 bank charge (118) => Closing 8702.00
    csv_bytes = (
        b"Date,Narration,Reference,Debit,Credit,Balance\n"
        b"2026-11-08,NEFT Asha Retail INV-SALE-001,UTR9911,,1180.00,11180.00\n"
        b"2026-11-10,IMPS Ramesh Steel BILL-009,UTR8822,2360.00,,8820.00\n"
        b"2026-11-15,HDFC BANK CHG SMS AMC,CHG118,118.00,,8702.00\n"
    )
    r_imp = http.post(
        f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/import-csv",
        files={"file": ("nov2026.csv", csv_bytes, "text/csv")},
    )
    assert r_imp.status_code == 201
    txns = r_imp.json()["transactions"]
    fee_txn_id = txns[2]["id"]

    # Deterministic matching requires reviewer role (client -> 403)
    assert (
        http.post(
            f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/match",
            json={"period": "2026-11"},
        ).status_code
        == 403
    )
    r_match = http.post(
        f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/match",
        headers=rev,
        json={"period": "2026-11"},
    )
    assert r_match.status_code == 200
    assert r_match.json()["auto_matched_count"] == 2
    assert r_match.json()["unmatched_count"] == 1

    # Start reconciliation session (reviewer only; client may view report)
    r_sess = http.post(
        "/api/v1/reconciliation/sessions",
        headers=rev,
        json={
            "bank_account_id": bank_acct_id,
            "period": "2026-11",
            "statement_opening_balance": "10000.00",
            "statement_closing_balance": "8702.00",
        },
    )
    assert r_sess.status_code == 201
    sess_id = r_sess.json()["id"]

    # Completion blocked while fee txn (118.00) is unmatched
    r_complete_fail = http.post(
        f"/api/v1/reconciliation/sessions/{sess_id}/complete",
        headers={"X-Dev-Role": "reviewer"},
    )
    assert r_complete_fail.status_code == 409

    # Suggest & reviewer-approve bank-only adjustment for 118.00 fee (client cannot approve!)
    r_sug = http.get(f"/api/v1/reconciliation/transactions/{fee_txn_id}/adjustment-suggestion")
    assert r_sug.status_code == 200
    assert r_sug.json()["suggested_account_code"] == "5200"

    r_client_forbid = http.post(
        f"/api/v1/reconciliation/transactions/{fee_txn_id}/approve-adjustment",
        json={},
    )
    assert r_client_forbid.status_code == 403

    r_adj = http.post(
        f"/api/v1/reconciliation/transactions/{fee_txn_id}/approve-adjustment",
        headers={"X-Dev-Role": "reviewer"},
        json={"notes": "Approved monthly SMS/AMC fee"},
    )
    assert r_adj.status_code == 200
    assert r_adj.json()["bank_transaction"]["match_status"] == "adjusted"

    # Now report shows 0 unexplained difference & ready_to_complete == True
    r_rep = http.get(f"/api/v1/reconciliation/sessions/{sess_id}/report")
    assert r_rep.status_code == 200
    rep = r_rep.json()
    assert rep["ready_to_complete"] is True
    assert rep["unexplained_difference"] == "0.00"
    assert rep["session"]["book_closing_balance"] == "8702.00"

    # Reviewer completes reconciliation & Trial Balance stays balanced
    r_done = http.post(
        f"/api/v1/reconciliation/sessions/{sess_id}/complete",
        headers={"X-Dev-Role": "reviewer"},
    )
    assert r_done.status_code == 200
    assert r_done.json()["status"] == "completed"

    r_tb = http.get("/api/v1/bookkeeping/trial-balance")
    assert r_tb.status_code == 200
    assert r_tb.json()["is_balanced"] is True

    # Controlled reopen requires staff role
    assert (
        http.post(
            f"/api/v1/reconciliation/sessions/{sess_id}/reopen",
            json={"reason": "Should be forbidden for client"},
        ).status_code
        == 403
    )
    r_reopen = http.post(
        f"/api/v1/reconciliation/sessions/{sess_id}/reopen",
        headers={"X-Dev-Role": "reviewer"},
        json={"reason": "Auditor verification"},
    )
    assert r_reopen.status_code == 200
    assert r_reopen.json()["status"] == "reopened"


async def test_journey_d_e_ambiguity_high_debit_partial_unmatch_and_isolation() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    await _seed_db(session)
    http = _make_route_client(session)
    bank_acct_id, by_code = await _bootstrap_http_org(http)

    # Create two identical-amount sales invoices (2500.00) on same date to trigger ambiguity!
    rev = {"X-Dev-Role": "reviewer"}
    for num, cname in [("AMB-01", "Alpha Trading"), ("AMB-02", "Alpha Trading")]:
        r = http.post(
            "/api/v1/bookkeeping/invoices",
            json={
                "direction": "sales",
                "party": {"name": cname},
                "invoice_number": num,
                "invoice_date": "2026-11-10",
                "taxable_total": "2500.00",
                "grand_total": "2500.00",
            },
        )
        assert r.status_code == 201
        assert (
            http.post(
                f"/api/v1/bookkeeping/invoices/{r.json()['id']}/post", headers=rev
            ).status_code
            == 200
        )

    # Also create a USD invoice (currency mismatch guard must prevent matching INR bank txn!)
    r_usd = http.post(
        "/api/v1/bookkeeping/invoices",
        json={
            "direction": "sales",
            "party": {"name": "US Client Inc"},
            "invoice_number": "USD-100",
            "invoice_date": "2026-11-11",
            "currency": "USD",
            "taxable_total": "2500.00",
            "grand_total": "2500.00",
        },
    )
    assert r_usd.status_code == 201

    # Also create a 1000.00 purchase bill PART-01 for partial payment + unmatch reversal check
    r_part = http.post(
        "/api/v1/bookkeeping/invoices",
        json={
            "direction": "purchase",
            "party": {"name": "Metro Stationery"},
            "invoice_number": "PART-01",
            "invoice_date": "2026-11-09",
            "taxable_total": "1000.00",
            "grand_total": "1000.00",
        },
    )
    part_bill_id = r_part.json()["id"]
    assert (
        http.post(f"/api/v1/bookkeeping/invoices/{part_bill_id}/post", headers=rev).status_code
        == 200
    )

    # CSV: (1) ambiguous credit 2500 Alpha Trading, (2) high debit 6500, (3) partial 600 PART-01
    csv_bytes = (
        b"Date,Narration,Debit,Credit,Balance\n"
        b"2026-11-11,NEFT ALPHA TRADING,,2500.00,12500.00\n"
        b"2026-11-12,NEFT UNKNOWN LOGISTICS,6500.00,,6000.00\n"
        b"2026-11-13,UPI METRO PART-01,600.00,,5400.00\n"
    )
    r_imp = http.post(
        f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/import-csv",
        files={"file": ("amb.csv", csv_bytes, "text/csv")},
    )
    assert r_imp.status_code == 201
    txns = r_imp.json()["transactions"]
    partial_txn_id = txns[2]["id"]

    r_match = http.post(
        f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/match",
        headers=rev,
        json={"period": "2026-11"},
    )
    assert r_match.status_code == 200
    mbody = r_match.json()
    assert mbody["auto_matched_count"] == 0
    assert mbody["ambiguous_count"] == 1
    assert mbody["partial_suggested_count"] == 1
    assert mbody["unmatched_high_value_debit_reviews"] == 1

    # Partial manual match against PART-01 -> invoice becomes partially_paid (600/1000)
    r_man_part = http.post(
        "/api/v1/reconciliation/matches/manual",
        headers={"X-Dev-Role": "reviewer"},
        json={
            "bank_transaction_id": partial_txn_id,
            "target_type": "invoice",
            "target_id": part_bill_id,
            "allocated_amount": "600.00",
            "allow_partial": True,
        },
    )
    assert r_man_part.status_code == 200
    assert r_man_part.json()["bank_transaction"]["match_status"] == "matched"
    part_inv = http.get(f"/api/v1/bookkeeping/invoices/{part_bill_id}").json()
    assert part_inv["workflow_status"] == "partially_paid"
    assert part_inv["remaining_amount"] == "400.00"

    # Unmatching cleanly reverses settlement journal and restores remaining_amount == 1000.00
    r_unmatch = http.post(
        f"/api/v1/reconciliation/transactions/{partial_txn_id}/unmatch",
        headers={"X-Dev-Role": "reviewer"},
        json={"reason": "Wrong bill selected"},
    )
    assert r_unmatch.status_code == 200
    assert r_unmatch.json()["match_status"] == "unmatched"
    part_inv_after = http.get(f"/api/v1/bookkeeping/invoices/{part_bill_id}").json()
    assert part_inv_after["workflow_status"] == "posted"
    assert part_inv_after["remaining_amount"] == "1000.00"

    # Cross-tenant guard: client requesting ORG_B -> 403; reviewer -> []
    assert (
        http.get(f"/api/v1/reconciliation/bank-accounts?organization_id={ORG_B}").status_code == 403
    )
    assert (
        http.get(
            f"/api/v1/reconciliation/bank-accounts?organization_id={ORG_B}",
            headers={"X-Dev-Role": "reviewer"},
        ).json()
        == []
    )

    # Confirm PDF bank_statement extraction import validates masked last4 mismatch safely
    doc_id = uuid4()
    ext_id = uuid4()
    now = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(documents_table).values(
            id=doc_id,
            organization_id=ORG_A,
            client_uploaded_by=CLIENT_A,
            client_uploader_role="client",
            kind="bank_statement",
            storage_path=f"relay_sanjeet/{ORG_A}/{doc_id}/stmt.pdf",
            status="processed",
            original_filename="stmt.pdf",
            content_type="application/pdf",
            size_bytes=2000,
            uploaded_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    pdf_stmt = ExtractedBankStatementPayload(
        bank_name="HDFC Bank",
        account_number_last4="9999",  # mismatches 4321
        currency="INR",
        transactions=[
            ExtractedBankTransactionRow(
                date=date(2026, 11, 20),
                narration="UPI PDF PAYMENT",
                direction="debit",
                amount=Decimal("250.00"),
                balance=Decimal("5150.00"),
            )
        ],
    ).model_dump(mode="json")
    await session.execute(
        sa.insert(document_extractions_table).values(
            id=ext_id,
            organization_id=ORG_A,
            document_id=doc_id,
            idempotency_key="pdf-stmt-1",
            content_sha256="b" * 64,
            extractor_version="bookkeeping_v1",
            llm_mode="fake",
            prompt_version="v1",
            status="completed",
            doc_type=BookkeepingDocType.bank_statement.value,
            extraction_method="pdf_text",
            extracted_payload=pdf_stmt,
            field_confidences={},
            source_evidence=[],
            validation_status="valid",
            validation_errors=[],
            validation_warnings=[],
            attempt_count=1,
            created_at=now,
            updated_at=now,
        )
    )
    r_bad_last4 = http.post(
        f"/api/v1/reconciliation/bank-accounts/{bank_acct_id}/import-pdf-extraction/{ext_id}"
    )
    assert r_bad_last4.status_code == 409

    # Trial balance remains 100% balanced after all settlements, reversals & unmatches
    tb = await get_trial_balance(session, organization_id=ORG_A, currency="INR")
    assert tb.is_balanced is True
