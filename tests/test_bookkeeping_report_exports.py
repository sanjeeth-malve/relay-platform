"""Tests for Phase 8 CSV, XLSX, and PDF report exports, formula safety, and RBAC."""

from __future__ import annotations

import asyncio
import csv
import io
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from backend.core.config import Settings, get_settings
from backend.db.bookkeeping.masters import create_account
from backend.db.session import get_db_session
from backend.main import create_app
from backend.schemas.accounting import AccountCreate, AccountType
from backend.schemas.reports import FinancialReportType, ReportExportFormat
from backend.services.bookkeeping.report_exports import (
    export_report_document,
    sanitize_filename,
    sanitize_spreadsheet_text,
)
from backend.services.bookkeeping.reports import (
    generate_balance_sheet_report,
    generate_general_ledger_report,
    generate_profit_and_loss_report,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession
from tests.test_bookkeeping_reports import (
    CLIENT_A,
    ORG_A,
    ORG_B,
    _post_manual_journal,
    _seed_orgs_and_coa,
)


def test_spreadsheet_formula_injection_and_filename_sanitization() -> None:
    """Neutralize dangerous formula prefixes while keeping negative monetary strings valid."""
    assert sanitize_spreadsheet_text("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert sanitize_spreadsheet_text("  +cmd|' /C calc'!A0") == "'  +cmd|' /C calc'!A0"
    assert sanitize_spreadsheet_text("-2+cmd") == "'-2+cmd"
    assert sanitize_spreadsheet_text("@SUM(1+1)") == "'@SUM(1+1)"
    assert sanitize_spreadsheet_text("\t=1+1") == "'\t=1+1"
    # Valid negative monetary decimals remain unquoted numeric values
    assert sanitize_spreadsheet_text("-1500.00") == "-1500.00"
    assert sanitize_spreadsheet_text("1250.50") == "1250.50"

    assert sanitize_filename("../../etc/passwd\r\nSet-Cookie: bad") == "etc-passwd-Set-Cookie-bad"


@pytest.mark.asyncio
async def test_csv_xlsx_pdf_exports_match_report_values_and_protect_formulas() -> None:
    """Exported CSV, XLSX, and PDF preserve exact report figures and sanitize hostile memos."""
    session = SqliteAsyncSession()
    try:
        coa_a, _ = await _seed_orgs_and_coa(session)
        hostile_acct = await create_account(
            session,
            organization_id=ORG_A,
            payload=AccountCreate(
                code="5399",
                name="=cmd|' /C calc'!A0 Travel",
                account_type=AccountType.expense,
            ),
        )
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 5),
            memo="Sales for Nov",
            lines=[
                (coa_a["1010"], "15000.00", "0.00"),
                (coa_a["4010"], "0.00", "15000.00"),
            ],
        )
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 8),
            memo='=HYPERLINK("http://evil","click") Reimbursement',
            lines=[
                (hostile_acct.id, "2500.00", "0.00"),
                (coa_a["1010"], "0.00", "2500.00"),
            ],
        )

        pnl = await generate_profit_and_loss_report(
            session, organization_id=ORG_A, period="2026-11", compare_prior_period=True
        )
        assert pnl.net_profit == Decimal("12500.00")

        # 1. CSV verification
        csv_payload = export_report_document(report=pnl, export_format=ReportExportFormat.csv)
        csv_text = csv_payload.content.decode("utf-8-sig")
        assert "'=cmd|' /C calc'!A0 Travel" in csv_text
        parsed_rows = list(csv.reader(io.StringIO(csv_text)))
        net_row = next(r for r in parsed_rows if r and r[0] == "NET PROFIT / (LOSS)")
        assert net_row[3] == "12500.00"

        # 2. XLSX verification
        xlsx_payload = export_report_document(report=pnl, export_format=ReportExportFormat.xlsx)
        with zipfile.ZipFile(io.BytesIO(xlsx_payload.content), "r") as zf:
            names = set(zf.namelist())
            assert {
                "[Content_Types].xml",
                "xl/workbook.xml",
                "xl/styles.xml",
                "xl/worksheets/sheet1.xml",
                "xl/worksheets/sheet2.xml",
            }.issubset(names)
            ws1_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            ET.fromstring(ws1_xml)
            assert "'=cmd|' /C calc'!A0 Travel" in ws1_xml
            assert "<v>12500.00</v>" in ws1_xml

        # 3. PDF verification via pypdf text extraction
        gl = await generate_general_ledger_report(session, organization_id=ORG_A, period="2026-11")
        pdf_payload = export_report_document(report=gl, export_format=ReportExportFormat.pdf)
        reader = PdfReader(io.BytesIO(pdf_payload.content))
        assert len(reader.pages) >= 1
        extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        assert "Sharma Traders Pvt Ltd" in extracted
        assert "General Ledger Report" in extracted
        assert "Page 1 of " in extracted

        # 4. Empty balance sheet exports cleanly without crashing
        empty_bs = await generate_balance_sheet_report(
            session, organization_id=ORG_A, as_of_date=date(2025, 1, 1)
        )
        for fmt in (ReportExportFormat.csv, ReportExportFormat.xlsx, ReportExportFormat.pdf):
            res = export_report_document(report=empty_bs, export_format=fmt)
            assert len(res.content) > 50
    finally:
        await session.close()


def test_report_export_http_endpoints_headers_and_tenant_isolation() -> None:
    """Verify export HTTP route content types, headers, 422 validation, and 403 isolation."""
    session = SqliteAsyncSession()
    settings = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:fake_pw@localhost:5432/postgres",
        _env_file=None,
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db

    with TestClient(app) as client:
        asyncio.run(_seed_orgs_and_coa(session))
        headers = {
            "X-Dev-User-Id": str(CLIENT_A),
            "X-Dev-Org-Id": str(ORG_A),
            "X-Dev-Role": "client",
        }
        for fmt, expected_ct in (
            ("csv", "text/csv"),
            ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("pdf", "application/pdf"),
        ):
            res = client.get(
                f"/api/v1/bookkeeping/reports/{FinancialReportType.profit_and_loss.value}/export"
                f"?format={fmt}&period=2026-11",
                headers=headers,
            )
            assert res.status_code == 200, res.text
            assert expected_ct in res.headers["content-type"]
            assert "attachment; filename=" in res.headers["content-disposition"]
            assert res.headers.get("cache-control") == "no-store"

        # Cross-tenant denied for client
        denied = client.get(
            f"/api/v1/bookkeeping/reports/balance-sheet/export?format=pdf&period=2026-11&organization_id={ORG_B}",
            headers=headers,
        )
        assert denied.status_code == 403

        # Invalid format rejected cleanly
        bad_fmt = client.get(
            "/api/v1/bookkeeping/reports/trial-balance/export?format=docx&period=2026-11",
            headers=headers,
        )
        assert bad_fmt.status_code == 422
