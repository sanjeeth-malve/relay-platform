"""Comprehensive deterministic tests for Phase 10 Tax Filing Agent — Indian GST Compliance.

Uses an isolated in-memory `_TaxSqliteSession` that applies Migration 11 DDL cleanly in
SQLite so zero changes hit live PostgreSQL schemas and shared test fixtures remain intact.
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.agents.framework import discover_agents, run_agent
from backend.agents.supervisor.planner import build_execution_plan
from backend.agents.tax import AGENT as TAX_AGENT
from backend.agents.tax import TAX_ALLOWED_TOOL_NAMES
from backend.agents.verifier.verifier import verify_gst_task_execution
from backend.core.config import Settings, get_settings
from backend.core.errors import ConflictError, ForbiddenError, ValidationError
from backend.db.bookkeeping.masters import (
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.reviews import (
    ReviewGoneError,
    approve_review_item,
    invalidate_unconsumed_reviews_for_entity,
)
from backend.db.runtime.tables import (
    audit_events_table,
    review_items_table,
    simulated_actions_table,
)
from backend.db.runtime.tasks import create_or_get_task
from backend.db.session import get_db_session
from backend.db.tax.gst_returns import (
    list_filing_attempts_for_draft,
    list_tax_return_drafts,
    list_tax_return_versions,
)
from backend.db.tax.tables import tax_return_drafts_table
from backend.integrations.gst_provider import (
    DeterministicMockGSTFilingProvider,
    UnconfiguredGSTProviderError,
)
from backend.main import create_app
from backend.rules.gst.gst_compliance_rules import (
    GST_RULE_VERSION,
    build_gstr1_return_payload,
    build_gstr3b_return_payload,
    compute_rule_88a_itc_offset,
    validate_tax_period_data,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    ExpenseClassification,
    ExpenseCreate,
    FinancialPeriodCreate,
    InvoiceDocumentKind,
    PartyInfo,
)
from backend.schemas.shared.enums import Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.schemas.tax import (
    DiscrepancyResolutionStatus,
    ExternalGstr2bRecord,
    FilingAttemptStatus,
    FilingDispatchState,
    GstReturnType,
    OrganizationTaxProfile,
    TaxFilingWorkflowStatus,
)
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    approve_accounting_invoice,
    create_accounting_expense,
    create_accounting_invoice,
    post_accounting_expense,
    post_accounting_invoice,
)
from backend.services.bookkeeping.ledger_reader import BookkeepingLedgerReader
from backend.services.tax.gst_service import (
    get_gst_acknowledgement,
    poll_gst_filing_status,
    prepare_gstr3b_return,
    request_gst_return_approval,
    resolve_gst_discrepancy,
    run_gst_reconciliation,
    submit_gst_return_filing,
)
from backend.tools.framework import (
    ExecutionContext,
    ToolExecutionStatus,
    discover_tools,
    execute_tool,
)
from backend.workflows.execute_task import execute_task
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
REV_1 = UUID("11111111-1111-4111-8111-111111111112")
REV_2 = UUID("11111111-1111-4111-8111-111111111113")
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")

_MIGRATION_11_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "supabase"
    / "migrations"
    / "20261203090000_sanjeet_tax_gst_compliance.sql"
)
_MIGRATION_12_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "supabase"
    / "migrations"
    / "20261203100000_sanjeet_tax_gst_hardening.sql"
)


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


class _TaxSqliteSavepointContext:
    def __init__(self, session: _TaxSqliteSession) -> None:
        self._session = session
        self._sp = f"sp_{uuid4().hex[:12]}"

    async def __aenter__(self) -> _TaxSqliteSession:
        self._session.conn.execute(f"SAVEPOINT {self._sp}")
        self._session._in_tx = True
        return self._session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._session._in_tx = False
        if exc_type is not None:
            self._session.conn.execute(f"ROLLBACK TO SAVEPOINT {self._sp}")
        self._session.conn.execute(f"RELEASE SAVEPOINT {self._sp}")


class _TaxSqliteSession(SqliteAsyncSession):
    """In-memory SQLite session that loads Migrations 1-10 plus unapplied Migrations 11-12."""

    def begin(self) -> Any:
        if not self._in_tx and self.conn.in_transaction:
            return _TaxSqliteSavepointContext(self)
        return super().begin()

    def _load_schema(self, *, load_phase4: bool = True, load_runtime: bool = True) -> None:
        super()._load_schema(load_phase4=load_phase4, load_runtime=load_runtime)
        tbl_row = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='review_items'"
        ).fetchone()
        if tbl_row and "gst_return_approval" not in tbl_row[0]:
            idx_rows = self.conn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type='index' AND tbl_name='review_items' AND sql IS NOT NULL"
            ).fetchall()
            new_sql = tbl_row[0].replace(
                "'general_bookkeeping'",
                "'general_bookkeeping', 'gst_return_approval', 'gst_reconciliation_discrepancy'",
            )
            self.conn.execute("PRAGMA foreign_keys = OFF;")
            self.conn.execute("DROP TABLE review_items;")
            self.conn.execute(new_sql)
            for idx_row in idx_rows:
                self.conn.execute(idx_row[0])
            self.conn.execute("PRAGMA foreign_keys = ON;")
        raw_sql = _MIGRATION_11_PATH.read_text(encoding="utf-8")
        self.conn.executescript(_convert_ddl_for_sqlite(raw_sql))
        raw_sql_12 = _MIGRATION_12_PATH.read_text(encoding="utf-8")
        self.conn.executescript(_convert_ddl_for_sqlite(raw_sql_12))


@asynccontextmanager
async def _open_tax_session() -> AsyncIterator[_TaxSqliteSession]:
    session = _TaxSqliteSession()
    try:
        yield session
    finally:
        await session.close()


async def _seed_gst_fixture_books(
    session: _TaxSqliteSession,
    *,
    org_a_gstin: str | None = "29AABCS1429B1ZQ",
    period: str = "2026-11",
) -> dict[str, Any]:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Sharma Traders Pvt Ltd",
                    "gstin": org_a_gstin,
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Other Tenant Org",
                    "gstin": _gstin("27AAACO9999B1Z"),
                    "state_code": "27",
                    "business_type": "pvt_ltd",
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
                    "role": Role.client.value,
                    "email": "client@sharma.in",
                    "display_name": "Sharma Client",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REV_1,
                    "organization_id": None,
                    "role": Role.reviewer.value,
                    "email": "rev1@relay.in",
                    "display_name": "Staff CA Reviewer 1",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REV_2,
                    "organization_id": None,
                    "role": Role.admin.value,
                    "email": "rev2@relay.in",
                    "display_name": "Staff Partner Approver 2",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": CLIENT_B,
                    "organization_id": ORG_B,
                    "role": Role.client.value,
                    "email": "client@other.in",
                    "display_name": "Other Client",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    accounts = await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    await seed_default_chart_of_accounts(session, organization_id=ORG_B)
    await create_financial_period(
        session,
        organization_id=ORG_A,
        payload=FinancialPeriodCreate(
            period_code=period,
            name="November 2026",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
        ),
        actor_user_id=REV_1,
        actor_role="reviewer",
    )
    await create_financial_period(
        session,
        organization_id=ORG_B,
        payload=FinancialPeriodCreate(
            period_code=period,
            name="November 2026",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
        ),
        actor_user_id=REV_1,
        actor_role="reviewer",
    )

    cust_b2b_gstin = _gstin("27AABCC1234A1Z")
    supp_gstin = _gstin("29AAACV4455B1Z")

    async def _make_inv(
        *,
        direction: str,
        kind: InvoiceDocumentKind = InvoiceDocumentKind.invoice,
        inum: str,
        inv_date: date,
        party_name: str,
        party_gstin: str | None,
        party_state: str,
        pos: str,
        desc: str,
        hsn: str,
        qty: Decimal = Decimal("1"),
        unit_price: Decimal,
        taxable: Decimal,
        cgst: Decimal = Decimal("0.00"),
        sgst: Decimal = Decimal("0.00"),
        igst: Decimal = Decimal("0.00"),
        rcm: bool = False,
        post: bool = True,
    ):
        inv = await create_accounting_invoice(
            session,
            organization_id=ORG_A,
            payload=AccountingInvoiceCreate(
                direction=direction,  # type: ignore[arg-type]
                document_kind=kind,
                invoice_number=inum,
                invoice_date=inv_date,
                party=PartyInfo(name=party_name, gstin=party_gstin, state_code=party_state),
                place_of_supply=pos,
                is_reverse_charge=rcm,
                lines=[
                    AccountingInvoiceLineInput(
                        description=desc,
                        hsn_code=hsn,
                        quantity=qty,
                        unit_price=unit_price,
                        taxable_value=taxable,
                        gst_rate=Decimal("18.00"),
                        cgst=cgst,
                        sgst=sgst,
                        igst=igst,
                    )
                ],
                taxable_total=taxable,
                cgst_total=cgst,
                sgst_total=sgst,
                igst_total=igst,
                grand_total=taxable + cgst + sgst + igst,
            ),
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        if post:
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv.id,
                actor_user_id=REV_2,
                actor_role="admin",
            )
            await post_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv.id,
                actor_user_id=REV_1,
                actor_role="reviewer",
            )
        return inv

    # 1. Posted B2B inter-state sale (10,000 + 1,800 IGST)
    b2b_inv = await _make_inv(
        direction="sales",
        inum="INV-2026-001",
        inv_date=date(2026, 11, 5),
        party_name="Maharashtra Retail Corp",
        party_gstin=cust_b2b_gstin,
        party_state="27",
        pos="27",
        desc="Enterprise Software License",
        hsn="998314",
        unit_price=Decimal("10000.00"),
        taxable=Decimal("10000.00"),
        igst=Decimal("1800.00"),
    )
    # 2. Posted B2CL inter-state unregistered sale > 1,00,000 (1,50,000 + 27,000 IGST)
    b2cl_inv = await _make_inv(
        direction="sales",
        inum="INV-2026-002",
        inv_date=date(2026, 11, 8),
        party_name="Unregistered Kerala Buyer",
        party_gstin=None,
        party_state="32",
        pos="32",
        desc="Industrial Generator",
        hsn="850211",
        unit_price=Decimal("150000.00"),
        taxable=Decimal("150000.00"),
        igst=Decimal("27000.00"),
    )
    # 3. Posted B2CS intra-state unregistered sale <= 1,00,000 (20,000 + 1,800 CGST + 1,800 SGST)
    b2cs_inv = await _make_inv(
        direction="sales",
        inum="INV-2026-003",
        inv_date=date(2026, 11, 10),
        party_name="Local Walkin Customer",
        party_gstin=None,
        party_state="29",
        pos="29",
        desc="Office Hardware",
        hsn="847130",
        qty=Decimal("2"),
        unit_price=Decimal("10000.00"),
        taxable=Decimal("20000.00"),
        cgst=Decimal("1800.00"),
        sgst=Decimal("1800.00"),
    )
    # 4. Posted CDNR credit note on B2B sale (-2,000 taxable, -360 IGST)
    cdnr_inv = await _make_inv(
        direction="sales",
        kind=InvoiceDocumentKind.credit_note,
        inum="CN-2026-001",
        inv_date=date(2026, 11, 12),
        party_name="Maharashtra Retail Corp",
        party_gstin=cust_b2b_gstin,
        party_state="27",
        pos="27",
        desc="Seat reduction credit note",
        hsn="998314",
        unit_price=Decimal("2000.00"),
        taxable=Decimal("2000.00"),
        igst=Decimal("360.00"),
    )
    # 5. Posted Eligible B2B purchase (50,000 + 4,500 CGST + 4,500 SGST)
    purch_inv = await _make_inv(
        direction="purchase",
        inum="PINV-1001",
        inv_date=date(2026, 11, 14),
        party_name="Karnataka Cloud Infra LLP",
        party_gstin=supp_gstin,
        party_state="29",
        pos="29",
        desc="Server Hardware & Hosting",
        hsn="998315",
        unit_price=Decimal("50000.00"),
        taxable=Decimal("50000.00"),
        cgst=Decimal("4500.00"),
        sgst=Decimal("4500.00"),
    )
    # 6. Posted Sec 17(5) Blocked ITC purchase (Motor Car service)
    blocked_inv = await _make_inv(
        direction="purchase",
        inum="PINV-CAR-99",
        inv_date=date(2026, 11, 15),
        party_name="Bangalore Motor Car Showroom",
        party_gstin=supp_gstin,
        party_state="29",
        pos="29",
        desc="Motor Car Service",
        hsn="998729",
        unit_price=Decimal("10000.00"),
        taxable=Decimal("10000.00"),
        cgst=Decimal("900.00"),
        sgst=Decimal("900.00"),
    )
    # 7. Posted RCM Legal Services purchase (5,000 + 900 IGST RCM)
    rcm_inv = await _make_inv(
        direction="purchase",
        inum="PINV-LEGAL-5",
        inv_date=date(2026, 11, 18),
        party_name="Senior Advocate Legal Counsel",
        party_gstin=None,
        party_state="27",
        pos="29",
        desc="Legal Advisory Retainer",
        hsn="998211",
        unit_price=Decimal("5000.00"),
        taxable=Decimal("5000.00"),
        igst=Decimal("900.00"),
        rcm=True,
    )
    # 8. Unposted Draft Invoice (MUST be excluded from GST returns)
    draft_inv = await _make_inv(
        direction="sales",
        inum="DRAFT-2026-999",
        inv_date=date(2026, 11, 20),
        party_name="Pending Customer",
        party_gstin=cust_b2b_gstin,
        party_state="27",
        pos="27",
        desc="Unposted Item",
        hsn="998314",
        unit_price=Decimal("99000.00"),
        taxable=Decimal("99000.00"),
        igst=Decimal("17820.00"),
        post=False,
    )

    # 9. Posted Personal Expense (blocked ITC)
    opex_acct = next(a for a in accounts if a.account_type == "expense")
    bank_acct = next(a for a in accounts if a.account_type == "asset")
    pers_exp = await create_accounting_expense(
        session,
        organization_id=ORG_A,
        payload=ExpenseCreate(
            vendor_name="Personal Dining Club",
            expense_date=date(2026, 11, 22),
            taxable_amount=Decimal("2000.00"),
            cgst_amount=Decimal("180.00"),
            sgst_amount=Decimal("180.00"),
            total_amount=Decimal("2360.00"),
            expense_classification=ExpenseClassification.personal,
            is_business_expense=False,
            expense_account_id=opex_acct.id,
            payment_account_id=bank_acct.id,
            notes="Team dinner personal reimbursement",
        ),
        actor_user_id=REV_1,
        actor_role="reviewer",
    )
    await approve_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=pers_exp.id,
        actor_user_id=REV_2,
        actor_role="admin",
    )
    await post_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=pers_exp.id,
        actor_user_id=REV_1,
        actor_role="reviewer",
    )

    return {
        "cust_b2b_gstin": cust_b2b_gstin,
        "supp_gstin": supp_gstin,
        "b2b_inv": b2b_inv,
        "b2cl_inv": b2cl_inv,
        "b2cs_inv": b2cs_inv,
        "cdnr_inv": cdnr_inv,
        "purch_inv": purch_inv,
        "blocked_inv": blocked_inv,
        "rcm_inv": rcm_inv,
        "draft_inv": draft_inv,
        "pers_exp": pers_exp,
    }


@pytest.mark.asyncio
async def test_gst_rules_classification_blocked_itc_rcm_and_rule_88a() -> None:
    """Verify deterministic GSTR-1 bucketing, Sec 17(5) blocked ITC, RCM, and Rule 88A offset."""
    async with _open_tax_session() as session:
        fixtures = await _seed_gst_fixture_books(session)
        reader = BookkeepingLedgerReader(session)
        org = await reader.get_organization_identity(ORG_A)
        invoices = await reader.list_posted_invoices_for_tax(ORG_A, "2026-11")
        expenses = await reader.list_posted_expenses_for_tax(ORG_A, "2026-11")
        unposted_inv, unposted_exp = await reader.get_unposted_document_counts(ORG_A, "2026-11")
        gl_totals = await reader.get_gst_tax_ledger_totals(ORG_A, "2026-11")
        gl_out = Decimal(gl_totals["gl_net_output_gst"])
        gl_in = Decimal(gl_totals["gl_net_input_gst"])
        period_status = await reader.get_period_status(ORG_A, "2026-11")

        # Draft invoice MUST be excluded
        inv_ids = {inv.id for inv in invoices}
        assert fixtures["draft_inv"].id not in inv_ids
        assert unposted_inv == 1
        assert unposted_exp == 0

        report = validate_tax_period_data(
            period="2026-11",
            org_profile=org,
            invoices=invoices,
            expenses=expenses,
            period_status=period_status,
            unposted_invoice_count=unposted_inv,
            unposted_expense_count=unposted_exp,
        )
        assert report.is_ready_for_filing is True
        assert report.blocking_error_count == 0
        assert any("unposted" in iss.message.lower() for iss in report.issues)

        g1, g1_trace = build_gstr1_return_payload(
            period="2026-11", org_profile=org, invoices=invoices
        )
        assert g1.rule_version == GST_RULE_VERSION
        assert len(g1.b2b) == 1
        assert g1.b2b[0].inv[0].inum == "INV-2026-001"
        assert len(g1.b2cl) == 1
        assert g1.b2cl[0].inum == "INV-2026-002"
        assert len(g1.b2cs) == 1
        assert len(g1.cdnr) == 1
        assert g1.cdnr[0].nt_num == "CN-2026-001"
        # Net outward taxable: 10,000 + 150,000 + 20,000 - 2,000 = 178,000.00
        assert g1.total_taxable_value == Decimal("178000.00")
        # Net outward IGST: 1,800 + 27,000 - 360 = 28,440.00; CGST 1,800.00; SGST 1,800.00
        assert g1.total_igst == Decimal("28440.00")
        assert g1.total_cgst == Decimal("1800.00")
        assert g1.total_sgst == Decimal("1800.00")
        assert g1_trace["b2cl_count"] == 1

        g3b, _ = build_gstr3b_return_payload(
            period="2026-11",
            org_profile=org,
            invoices=invoices,
            expenses=expenses,
            gstr1_payload=g1,
            gl_net_output_gst=gl_out,
            gl_net_input_gst=gl_in,
        )
        # Table 3.1(d) Inward RCM liability = 900.00 IGST -> MUST be paid in cash!
        assert g3b.table_3_1_d_inward_rcm.igst == Decimal("900.00")
        assert g3b.rcm_cash_tax_payable.igst == Decimal("900.00")
        # Eligible ITC: 4,500 CGST + 4,500 SGST (PINV-1001) + 900 IGST (RCM)
        # Motor car 1,800 (PINV-CAR-99) and Personal Dinner 360 blocked under Sec 17(5)!
        assert g3b.table_4_a_3_inward_rcm_itc.igst == Decimal("900.00")
        assert g3b.table_4_a_5_all_other_itc.cgst == Decimal("4500.00")
        assert g3b.table_4_a_5_all_other_itc.sgst == Decimal("4500.00")
        assert len(g3b.blocked_itc_items) == 2

        # Rule 88A offset verification:
        # Outward liability: IGST 28,440.00, CGST 1,800.00, SGST 1,800.00
        # Eligible ITC: IGST 900.00, CGST 4,500.00, SGST 4,500.00
        # Step 1 (IGST ITC): 900 off IGST -> rem IGST liab = 27,540.00
        # Step 2 (CGST ITC): 1,800 off CGST -> rem CGST ITC = 2,700 -> offsets IGST (24,840)
        # Step 3 (SGST ITC): 1,800 off SGST -> rem SGST ITC = 2,700 -> offsets IGST (22,140)
        # Total regular cash = 22,140.00 + RCM cash 900.00 = 23,040.00!
        assert g3b.regular_tax_payable_after_itc.igst == Decimal("22140.00")
        assert g3b.regular_tax_payable_after_itc.cgst == Decimal("0.00")
        assert g3b.regular_tax_payable_after_itc.sgst == Decimal("0.00")
        assert g3b.total_cash_liability.igst == Decimal("23040.00")
        assert g3b.total_cash_liability.total == Decimal("23040.00")
        assert g3b.gstr1_cross_check_diff == Decimal("0.00")


@pytest.mark.asyncio
async def test_missing_gstin_and_duplicate_invoice_detection() -> None:
    """Missing org GSTIN and duplicate outward invoice numbers must produce critical blockers."""
    async with _open_tax_session() as session:
        await _seed_gst_fixture_books(session, org_a_gstin=None)
        reader = BookkeepingLedgerReader(session)
        org = await reader.get_organization_identity(ORG_A)
        invoices = await reader.list_posted_invoices_for_tax(ORG_A, "2026-11")
        # Simulate duplicate posted sales entry in list
        dup = invoices[0]
        report = validate_tax_period_data(
            period="2026-11",
            org_profile=OrganizationTaxProfile(
                organization_id=org.organization_id,
                name=org.name,
                gstin=None,
                state_code="29",
                business_type=org.business_type,
                filing_frequency=org.filing_frequency,
                is_active=org.is_active,
            ),
            invoices=[*invoices, dup],
            expenses=[],
        )
        codes = {iss.code for iss in report.issues}
        assert "ORG_GSTIN_INVALID_OR_MISSING" in codes
        assert "DUPLICATE_GST_INVOICE" in codes
        assert report.is_ready_for_filing is False


@pytest.mark.asyncio
async def test_versioning_reconciliation_discrepancy_and_gstr2b_mismatch() -> None:
    """Test GSTR-2B import mismatch, discrepancy resolution, and versioned draft snapshots."""
    async with _open_tax_session() as session:
        fixtures = await _seed_gst_fixture_books(session)
        # Reconcile with GSTR-2B showing tax variance on PINV-1001 & extra missing supplier invoice
        gstr2b = [
            ExternalGstr2bRecord(
                supplier_gstin=fixtures["supp_gstin"],
                invoice_number="PINV-1001",
                invoice_date=date(2026, 11, 14),
                taxable_value=Decimal("50000.00"),
                cgst=Decimal("4000.00"),
                sgst=Decimal("4000.00"),
                igst=Decimal("0.00"),
                itc_available="Y",
            ),
            ExternalGstr2bRecord(
                supplier_gstin=_gstin("27AAACM1111B1Z"),
                invoice_number="MISSING-99",
                invoice_date=date(2026, 11, 19),
                taxable_value=Decimal("5000.00"),
                igst=Decimal("900.00"),
                itc_available="Y",
            ),
        ]
        recon = await run_gst_reconciliation(
            session,
            organization_id=ORG_A,
            period="2026-11",
            gstr2b_records=gstr2b,
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        assert recon.source_type == "gstr2b_import"
        cats = {d.category for d in recon.discrepancies}
        assert "GSTR2B_TAX_AMOUNT_MISMATCH" in cats
        assert "MISSING_PURCHASE_IN_BOOKS" in cats

        # Prepare draft while critical discrepancy is open -> request_gst_return_approval MUST block
        g3b_v1 = await prepare_gstr3b_return(
            session,
            organization_id=ORG_A,
            period="2026-11",
            change_reason="Initial draft v1",
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        assert g3b_v1.current_version == 1
        assert g3b_v1.status == TaxFilingWorkflowStatus.discrepancies_found
        with pytest.raises(ValidationError):
            await request_gst_return_approval(
                session,
                organization_id=ORG_A,
                draft_id=g3b_v1.id,
                actor_user_id=REV_1,
                actor_role="reviewer",
            )

        # Resolve critical discrepancy -> approval unblocked & version v2 bumps cleanly on change
        crit_disc = next(
            d for d in recon.discrepancies if d.category == "GSTR2B_TAX_AMOUNT_MISMATCH"
        )
        await resolve_gst_discrepancy(
            session,
            organization_id=ORG_A,
            discrepancy_id=crit_disc.id,
            resolution_status=DiscrepancyResolutionStatus.resolved,
            resolution_notes="Verified supplier credit note adjusted tax in Dec period.",
            actor_user_id=REV_2,
            actor_role="admin",
        )
        # Re-run unchanged prepare -> idempotent version remains 1, status moves cleanly
        g3b_recheck = await prepare_gstr3b_return(
            session,
            organization_id=ORG_A,
            period="2026-11",
            change_reason="Recheck after discrepancy resolution",
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        assert g3b_recheck.current_version == 1

        # Post pending DRAFT invoice -> hash changes -> version bumps to 2 & v1 snapshot kept
        await approve_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=fixtures["draft_inv"].id,
            actor_user_id=REV_2,
            actor_role="admin",
        )
        await post_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=fixtures["draft_inv"].id,
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        g3b_v2 = await prepare_gstr3b_return(
            session,
            organization_id=ORG_A,
            period="2026-11",
            change_reason="Posted late sales invoice DRAFT-2026-999",
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        assert g3b_v2.current_version == 2
        assert g3b_v2.payload_hash != g3b_v1.payload_hash
        versions = await list_tax_return_versions(
            session, organization_id=ORG_A, draft_id=g3b_v2.id
        )
        assert [v.version_number for v in versions] == [2, 1]


@pytest.mark.asyncio
async def test_tax_agent_tool_executor_hitl_tamper_idempotency_and_timeout_recovery() -> None:
    """Verify agent tools, HITL single-use/hash binding, live 503 gate, and timeout poll."""
    tool_reg = discover_tools()
    agent_reg = discover_agents()
    assert "tax" in {a.name for a in agent_reg.list_agents()}
    for name in TAX_ALLOWED_TOOL_NAMES:
        assert tool_reg.get(name) is not None

    async with _open_tax_session() as session:
        await _seed_gst_fixture_books(session)
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DATABASE_URL=None)

        # 1. Client role blocked cleanly from mutating GST tools via ToolExecutor
        client_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=CLIENT_A,
            role=Role.client,
            agent_name="tax",
            allowed_tools=TAX_ALLOWED_TOOL_NAMES,
        )
        denied = await execute_tool(
            tool_name="tax.prepare_gstr1",
            arguments={"period": "2026-11"},
            execution_context=client_ctx,
            session=session,
            settings=cfg,
        )
        assert denied.status == ToolExecutionStatus.denied

        # 2. Run TaxFilingAgent cleanly under reviewer context (LLM_MODE=fake)
        dummy_task, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=REV_1,
            actor_role=Role.reviewer,
            payload=TaskCreate(
                type=TaskType.gst_return_prep,
                message="Standalone agent test 2026-11",
                idempotency_key=f"standalone-{uuid4()}",
            ),
        )
        rev_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REV_1,
            role=Role.reviewer,
            task_id=dummy_task.id,
            agent_name="tax",
            allowed_tools=TAX_ALLOWED_TOOL_NAMES,
        )
        agent_res = await run_agent(
            TAX_AGENT,
            task_input={"period": "2026-11", "message": "Prepare November GST returns"},
            execution_context=rev_ctx,
            session=session,
            settings=cfg,
        )
        assert agent_res.status.value == "completed"
        drafts = await list_tax_return_drafts(session, organization_id=ORG_A, period="2026-11")
        assert {d.return_type for d in drafts} == {GstReturnType.gstr_1, GstReturnType.gstr_3b}
        g1 = next(d for d in drafts if d.return_type == GstReturnType.gstr_1)

        # 3. Attempting consequential tool WITHOUT HITL approval pauses safely (`approval_required`)
        no_approval = await execute_tool(
            tool_name="tax.submit_gst_return",
            arguments={"draft_id": str(g1.id), "idempotency_key": "unapproved-try"},
            execution_context=rev_ctx,
            session=session,
            settings=cfg,
            idempotency_key="unapproved-try",
        )
        assert no_approval.status == ToolExecutionStatus.approval_required

        # 4. Request HITL approval -> Self-approval MUST fail -> REV_2 approves -> Tampering fails
        await request_gst_return_approval(
            session,
            organization_id=ORG_A,
            draft_id=g1.id,
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        g1_locked = (
            await list_tax_return_drafts(session, organization_id=ORG_A, period="2026-11")
        )[0]
        assert g1_locked.review_item_id is not None

        with pytest.raises(ForbiddenError):
            await approve_review_item(
                session,
                organization_id=ORG_A,
                review_id=g1_locked.review_item_id,
                decided_by=REV_1,
                actor_role="reviewer",
            )

        await approve_review_item(
            session,
            organization_id=ORG_A,
            review_id=g1_locked.review_item_id,
            decided_by=REV_2,
            actor_role="admin",
            notes="Verified GSTR-1 figures against invoices.",
        )

        # Live provider mode WITHOUT credentials must fail closed (503) WITHOUT consuming review!
        with pytest.raises(UnconfiguredGSTProviderError) as exc_info:
            await submit_gst_return_filing(
                session,
                organization_id=ORG_A,
                draft_id=g1.id,
                idempotency_key="live-cred-check",
                actor_user_id=REV_2,
                actor_role="admin",
                provider_mode="live",
            )
        assert exc_info.value.status_code == 503

        # Tamper test: mutate payload hash after approval -> review invalidated cleanly!
        g3b = next(d for d in drafts if d.return_type == GstReturnType.gstr_3b)
        g3b_req, rev_row = await request_gst_return_approval(
            session,
            organization_id=ORG_A,
            draft_id=g3b.id,
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        await approve_review_item(
            session,
            organization_id=ORG_A,
            review_id=rev_row["id"],
            decided_by=REV_2,
            actor_role="admin",
        )
        await session.execute(
            sa.update(tax_return_drafts_table)
            .where(tax_return_drafts_table.c.id == g3b_req.id)
            .values(payload={"tampered": True})
        )
        with pytest.raises(ReviewGoneError):
            await submit_gst_return_filing(
                session,
                organization_id=ORG_A,
                draft_id=g3b_req.id,
                idempotency_key="tamper-try-1",
                actor_user_id=REV_2,
                actor_role="admin",
            )

        # 5. Timeout Uncertain -> blocks blind retry -> status poll reconciles -> ARN receipt!
        uncertain_provider = DeterministicMockGSTFilingProvider(scenario="timeout_uncertain")
        attempt_uncertain, d_pend = await submit_gst_return_filing(
            session,
            organization_id=ORG_A,
            draft_id=g1.id,
            idempotency_key="submit-g1-timeout",
            actor_user_id=REV_2,
            actor_role="admin",
            provider=uncertain_provider,
        )
        assert attempt_uncertain.status == FilingAttemptStatus.uncertain
        assert d_pend.status == TaxFilingWorkflowStatus.submission_pending

        # Re-submitting same OR new key while attempt is 'uncertain' MUST block blind retry!
        with pytest.raises(ConflictError):
            await submit_gst_return_filing(
                session,
                organization_id=ORG_A,
                draft_id=g1.id,
                idempotency_key="submit-g1-timeout",
                actor_user_id=REV_2,
                actor_role="admin",
            )
        with pytest.raises(ConflictError):
            await submit_gst_return_filing(
                session,
                organization_id=ORG_A,
                draft_id=g1.id,
                idempotency_key="submit-g1-new-key",
                actor_user_id=REV_2,
                actor_role="admin",
            )

        # Safe status poll transitions 'uncertain' -> 'acknowledged' with deterministic ARN
        polled_att, polled_draft = await poll_gst_filing_status(
            session,
            organization_id=ORG_A,
            attempt_id=attempt_uncertain.id,
            actor_user_id=REV_2,
            actor_role="admin",
            provider=uncertain_provider,
        )
        assert polled_att.status == FilingAttemptStatus.acknowledged
        assert polled_draft.status == TaxFilingWorkflowStatus.filed_and_acknowledged
        assert polled_draft.filed_acknowledgement_number is not None

        ack = await get_gst_acknowledgement(session, organization_id=ORG_A, draft_id=g1.id)
        assert ack.is_live_statutory_filing is False
        assert "not submitted to live gstn" in ack.disclosure.lower()


@pytest.mark.asyncio
async def test_supervisor_workflow_crash_recovery_and_fail_closed_verifier() -> None:
    """End-to-end Supervisor routing, pause-for-HITL, crash recovery, and Verifier checks."""
    plan = build_execution_plan(
        task_type=TaskType.gst_return_prep,
        message="Prepare and file GST for 2026-11",
        document_ids=[],
        documents_meta=[],
        target_period="2026-11",
    )
    assert plan.supported is True
    assert plan.target_domain == "tax"
    assert [s.agent_name for s in plan.steps] == ["tax", "tax", "human_reviewer", "tax", "verifier"]

    async with _open_tax_session() as session:
        await _seed_gst_fixture_books(session)
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DATABASE_URL=None)
        task_row, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=REV_1,
            actor_role=Role.reviewer,
            payload=TaskCreate(
                type=TaskType.gst_return_prep,
                message="Prepare GST returns for 2026-11",
                idempotency_key=f"tax-prep-{uuid4()}",
            ),
        )
        task_id = task_row.id

        # Simulate crash right after tax preparation checkpoint
        with pytest.raises(RuntimeError, match="Simulated worker crash"):
            await execute_task(
                task_id=task_id,
                organization_id=ORG_A,
                user_id=REV_1,
                task_type=TaskType.gst_return_prep,
                message="Prepare GST returns for 2026-11",
                document_ids=[],
                session=session,
                settings=cfg,
                fault_injector=lambda point: (
                    (_ for _ in ()).throw(RuntimeError("Simulated worker crash"))
                    if point == "after_tax_prepare"
                    else None
                ),
            )

        # Resume from checkpoint -> pauses cleanly for HITL approval on GSTR-1 & GSTR-3B reviews
        # Note: clear stale lock left by simulated crash just as lease expiry would
        from backend.db.runtime.tables import tasks_table

        await session.execute(
            sa.update(tasks_table)
            .where(tasks_table.c.id == task_id)
            .values(locked_by=None, locked_at=None, lease_expires_at=None)
        )
        paused = await execute_task(
            task_id=task_id,
            organization_id=ORG_A,
            user_id=REV_1,
            task_type=TaskType.gst_return_prep,
            message="Prepare GST returns for 2026-11",
            document_ids=[],
            session=session,
            settings=cfg,
        )
        assert paused.status == TaskStatus.waiting_approval
        assert paused.paused_for_review is True
        assert len(paused.review_item_ids) == 2

        # Approve both HITL reviews as REV_2
        for rid in paused.review_item_ids:
            await approve_review_item(
                session,
                organization_id=ORG_A,
                review_id=rid,
                decided_by=REV_2,
                actor_role="admin",
                notes="Approved GST return filing",
            )

        completed = await execute_task(
            task_id=task_id,
            organization_id=ORG_A,
            user_id=REV_1,
            task_type=TaskType.gst_return_prep,
            message="Prepare GST returns for 2026-11",
            document_ids=[],
            session=session,
            settings=cfg,
        )
        assert completed.status == TaskStatus.completed
        assert completed.summary_output["verifier"]["passed"] is True

        # Fail-closed Verifier check: tamper persisted draft payload_hash -> Verifier MUST fail!
        await session.execute(
            sa.update(tax_return_drafts_table)
            .where(
                tax_return_drafts_table.c.organization_id == ORG_A,
                tax_return_drafts_table.c.period == "2026-11",
            )
            .values(payload_hash="0" * 64)
        )
        bad_verdict = await verify_gst_task_execution(
            session,
            organization_id=ORG_A,
            task_id=task_id,
            target_period="2026-11",
        )
        assert bad_verdict.passed is False
        assert bad_verdict.blockers


@pytest.mark.asyncio
async def test_tax_http_routes_tenant_isolation_roles_and_export() -> None:
    """Verify full FastAPI HTTP API surface, tenant isolation, role guards, and JSON export."""
    async with _open_tax_session() as session:
        await _seed_gst_fixture_books(session)
        await session.commit()
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DATABASE_URL=None)
        app = create_app(cfg)

        async def _override_db() -> AsyncIterator[_TaxSqliteSession]:
            yield session

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_settings] = lambda: cfg
        client = TestClient(app)

        # 1. Cross-tenant isolation: ORG_A client cannot view ORG_B tax summary
        forbidden_org = client.get(
            "/api/v1/tax/gst/summary",
            params={"period": "2026-11", "organization_id": str(ORG_B)},
            headers={"X-Dev-Role": "client"},
        )
        assert forbidden_org.status_code == 403

        # 2. Client cannot mutate / prepare returns (403)
        client_headers = {
            "X-Dev-Role": "client",
            "X-Dev-User-Id": str(CLIENT_A),
            "X-Dev-Org-Id": str(ORG_A),
        }
        client_prep = client.post(
            "/api/v1/tax/gst/returns/gstr1/prepare",
            json={"period": "2026-11"},
            headers=client_headers,
        )
        assert client_prep.status_code == 403

        # 3. Reviewer prepares GSTR-1/3B, requests approval -> Admin approves & submits -> Export!
        rev_headers = {
            "X-Dev-Role": "reviewer",
            "X-Dev-User-Id": str(REV_1),
            "X-Dev-Org-Id": str(ORG_A),
        }
        adm_headers = {
            "X-Dev-Role": "admin",
            "X-Dev-User-Id": str(REV_2),
            "X-Dev-Org-Id": str(ORG_A),
        }

        r1 = client.post(
            "/api/v1/tax/gst/returns/gstr1/prepare",
            json={"period": "2026-11"},
            headers=rev_headers,
        )
        assert r1.status_code == 200
        g1_id = r1.json()["id"]

        r3 = client.post(
            "/api/v1/tax/gst/returns/gstr3b/prepare",
            json={"period": "2026-11"},
            headers=rev_headers,
        )
        assert r3.status_code == 200

        req_app = client.post(
            f"/api/v1/tax/gst/returns/{g1_id}/request-approval",
            json={"summary": "Approve GSTR-1 Nov 2026"},
            headers=rev_headers,
        )
        assert req_app.status_code == 200, req_app.text
        rev_id = req_app.json()["review_item_id"]

        approve_http = client.post(
            f"/api/v1/reviews/{rev_id}/approve",
            json={"notes": "Looks good"},
            headers=adm_headers,
        )
        assert approve_http.status_code == 200

        # Check live provider returns 503 fail-closed
        live_try = client.post(
            f"/api/v1/tax/gst/returns/{g1_id}/submit",
            json={
                "idempotency_key": "http-live-503",
                "provider_mode": "live",
            },
            headers=adm_headers,
        )
        assert live_try.status_code == 503

        # Check mock timeout_uncertain -> submit -> 409 blind retry -> poll -> acknowledgement!
        unc_try = client.post(
            f"/api/v1/tax/gst/returns/{g1_id}/submit",
            json={
                "idempotency_key": "http-timeout-1",
                "simulated_provider_mode": "timeout_uncertain",
            },
            headers=adm_headers,
        )
        assert unc_try.status_code == 200
        att_id = unc_try.json()["attempt"]["id"]
        assert unc_try.json()["attempt"]["status"] == "uncertain"

        poll_http = client.post(
            f"/api/v1/tax/gst/filing-attempts/{att_id}/poll",
            headers=adm_headers,
        )
        assert poll_http.status_code == 200
        assert poll_http.json()["attempt"]["status"] == "acknowledged"

        ack_http = client.get(
            f"/api/v1/tax/gst/returns/{g1_id}/acknowledgement",
            headers=client_headers,
        )
        assert ack_http.status_code == 200
        assert ack_http.json()["is_live_statutory_filing"] is False

        exp_http = client.get(
            f"/api/v1/tax/gst/returns/{g1_id}/export",
            headers=client_headers,
        )
        assert exp_http.status_code == 200
        assert "attachment" in exp_http.headers["content-disposition"]
        exported = json.loads(exp_http.text)
        assert exported["period"] == "2026-11"
        assert exported["return_type"] == "gstr_1"


# ===========================================================================
# Stage A Audit Remediation Regression Tests (AUD10-01 through AUD10-05)
# ===========================================================================


def _make_raw_inv(
    *,
    org_id: UUID,
    direction: str = "sales",
    document_kind: str = "invoice",
    invoice_number: str = "DOC-1",
    party_name: str = "Counterparty",
    party_gstin: str | None = None,
    party_state_code: str = "29",
    place_of_supply: str = "29",
    is_reverse_charge: bool = False,
    taxable: Decimal = Decimal("0.00"),
    cgst: Decimal = Decimal("0.00"),
    sgst: Decimal = Decimal("0.00"),
    igst: Decimal = Decimal("0.00"),
    lines: list[Any] | None = None,
) -> Any:
    from backend.schemas.accounting import AccountingInvoiceOut
    from backend.schemas.bookkeeping import InvoiceLine

    now = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    if lines is None and taxable > Decimal("0.00"):
        rate = Decimal("18.00") if (cgst + sgst + igst) > Decimal("0.00") else Decimal("0.00")
        lines = [
            InvoiceLine(
                description=party_name,
                hsn_code="998314",
                quantity=Decimal("1"),
                unit_price=taxable,
                taxable_value=taxable,
                gst_rate=rate,
                cgst=cgst,
                sgst=sgst,
                igst=igst,
            )
        ]
    return AccountingInvoiceOut(
        id=uuid4(),
        organization_id=org_id,
        document_id=None,
        direction=direction,  # type: ignore[arg-type]
        document_kind=document_kind,  # type: ignore[arg-type]
        invoice_number=invoice_number,
        normalized_invoice_number=invoice_number.strip().upper(),
        invoice_date=date(2026, 11, 10),
        period="2026-11",
        party_id=None,
        party_name=party_name,
        party_gstin=party_gstin,
        party_state_code=party_state_code,
        place_of_supply=place_of_supply,
        currency="INR",
        is_reverse_charge=is_reverse_charge,
        lines=lines or [],
        taxable_total=taxable,
        cgst_total=cgst,
        sgst_total=sgst,
        igst_total=igst,
        cess_total=Decimal("0.00"),
        tcs_amount=Decimal("0.00"),
        round_off=Decimal("0.00"),
        grand_total=taxable + cgst + sgst + igst,
        paid_amount=Decimal("0.00"),
        remaining_amount=taxable + cgst + sgst + igst,
        workflow_status="posted",  # type: ignore[arg-type]
        validation_status="valid",
        validation_issues=[],
        field_confidence=1.0,
        created_at=now,
        updated_at=now,
    )


def _make_raw_exp(
    *,
    org_id: UUID,
    vendor_name: str = "SaaS Vendor",
    taxable: Decimal = Decimal("1000.00"),
    cgst: Decimal = Decimal("0.00"),
    sgst: Decimal = Decimal("0.00"),
    igst: Decimal = Decimal("0.00"),
    total: Decimal | None = None,
    notes: str | None = None,
) -> Any:
    from backend.schemas.accounting import ExpenseOut, ExpenseWorkflowStatus

    now = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    computed_total = total if total is not None else (taxable + cgst + sgst + igst)
    return ExpenseOut(
        id=uuid4(),
        organization_id=org_id,
        document_id=None,
        vendor_name=vendor_name,
        expense_date=date(2026, 11, 10),
        period="2026-11",
        currency="INR",
        taxable_amount=taxable,
        cgst_amount=cgst,
        sgst_amount=sgst,
        igst_amount=igst,
        total_amount=computed_total,
        expense_classification=ExpenseClassification.business,
        is_business_expense=True,
        category_confidence=1.0,
        workflow_status=ExpenseWorkflowStatus.posted,
        notes=notes,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["provider_rejected", "validation_error"])
async def test_aud10_01_and_03_direct_api_provider_failure_preserves_approval_and_blocks_same_key(
    scenario: str,
) -> None:
    """AUD10-01 & AUD10-03: direct API provider failure keeps approval usable; same key -> 409."""
    async with _open_tax_session() as session:
        await _seed_gst_fixture_books(session)
        await session.commit()
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DATABASE_URL=None)
        app = create_app(cfg)

        async def _override_db() -> AsyncIterator[_TaxSqliteSession]:
            yield session

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_settings] = lambda: cfg
        client = TestClient(app)

        rev_headers = {
            "X-Dev-Role": "reviewer",
            "X-Dev-User-Id": str(REV_1),
            "X-Dev-Org-Id": str(ORG_A),
        }
        adm_headers = {
            "X-Dev-Role": "admin",
            "X-Dev-User-Id": str(REV_2),
            "X-Dev-Org-Id": str(ORG_A),
        }

        g1 = client.post(
            "/api/v1/tax/gst/returns/gstr1/prepare",
            json={"period": "2026-11"},
            headers=rev_headers,
        ).json()
        req = client.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/request-approval",
            json={"summary": "Approve GSTR-1"},
            headers=rev_headers,
        ).json()
        rev_id = UUID(req["review_item_id"])
        assert (
            client.post(
                f"/api/v1/reviews/{rev_id}/approve",
                json={"notes": "Approved for filing"},
                headers=adm_headers,
            ).status_code
            == 200
        )

        # First attempt fails deterministically at provider
        fail_res = client.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/submit",
            json={
                "idempotency_key": f"fail-key-{scenario}",
                "simulated_provider_mode": scenario,
            },
            headers=adm_headers,
        )
        assert fail_res.status_code == 200, fail_res.text
        assert fail_res.json()["attempt"]["status"] == "failed"
        assert fail_res.json()["draft"]["status"] == "filing_failed"

        # Approval MUST NOT be consumed on immediate failure
        from backend.db.runtime.tables import review_items_table

        rev_row = (
            (
                await session.execute(
                    sa.select(review_items_table).where(review_items_table.c.id == rev_id)
                )
            )
            .mappings()
            .one()
        )
        assert rev_row["status"] == "approved"
        assert rev_row["consumed_at"] is None

        # AUD10-03: Reusing exact same failed idempotency_key returns controlled 409 (no 500)
        same_key_retry = client.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/submit",
            json={
                "idempotency_key": f"fail-key-{scenario}",
                "simulated_provider_mode": "success",
            },
            headers=adm_headers,
        )
        assert same_key_retry.status_code == 409

        # Fresh idempotency key succeeds using preserved approval and consumes it cleanly
        fresh_ok = client.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/submit",
            json={
                "idempotency_key": f"fresh-key-{scenario}",
                "simulated_provider_mode": "success",
            },
            headers=adm_headers,
        )
        assert fresh_ok.status_code == 200, fresh_ok.text
        assert fresh_ok.json()["attempt"]["status"] == "acknowledged"
        assert fresh_ok.json()["draft"]["status"] == "filed_and_acknowledged"

        # Repeated successful request with exact same fresh key stays idempotent
        idem_replay = client.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/submit",
            json={
                "idempotency_key": f"fresh-key-{scenario}",
                "simulated_provider_mode": "success",
            },
            headers=adm_headers,
        )
        assert idem_replay.status_code == 200
        assert idem_replay.json()["attempt"]["id"] == fresh_ok.json()["attempt"]["id"]

        # Concurrent/second attempt with new key after consumption & acknowledgement is rejected
        consumed_row = (
            (
                await session.execute(
                    sa.select(review_items_table).where(review_items_table.c.id == rev_id)
                )
            )
            .mappings()
            .one()
        )
        assert consumed_row["status"] == "consumed"
        second_key = client.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/submit",
            json={"idempotency_key": f"replay-other-{scenario}"},
            headers=adm_headers,
        )
        assert second_key.status_code == 409


@pytest.mark.asyncio
async def test_aud10_01_and_03_tool_executor_delayed_ack_expiry_and_workflow_failure() -> None:
    """AUD10-01: workflow/tool executor never completes on failed filing; delayed_ack & expiry."""
    async with _open_tax_session() as session:
        await _seed_gst_fixture_books(session)
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DATABASE_URL=None)

        # Prepare GSTR-1 and test delayed_ack + expiry check
        g1 = await prepare_gstr1_return_helper(session)
        _, rev_row = await request_gst_return_approval(
            session,
            organization_id=ORG_A,
            draft_id=g1.id,
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        await approve_review_item(
            session,
            organization_id=ORG_A,
            review_id=rev_row["id"],
            decided_by=REV_2,
            actor_role="admin",
        )
        delayed_prov = DeterministicMockGSTFilingProvider(scenario="delayed_ack")
        att_del, d_del = await submit_gst_return_filing(
            session,
            organization_id=ORG_A,
            draft_id=g1.id,
            idempotency_key="delayed-ack-1",
            actor_user_id=REV_2,
            actor_role="admin",
            provider=delayed_prov,
        )
        assert att_del.status == FilingAttemptStatus.submitted
        assert d_del.status == TaxFilingWorkflowStatus.submitted
        polled_att, polled_d = await poll_gst_filing_status(
            session,
            organization_id=ORG_A,
            attempt_id=att_del.id,
            actor_user_id=REV_2,
            actor_role="admin",
            provider=delayed_prov,
        )
        assert polled_att.status == FilingAttemptStatus.acknowledged
        assert polled_d.status == TaxFilingWorkflowStatus.filed_and_acknowledged

        # Prepare GSTR-3B and verify ToolExecutor failure preserves approval + Verifier fails closed
        g3b = await prepare_gstr3b_return(
            session,
            organization_id=ORG_A,
            period="2026-11",
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        _, g3b_rev = await request_gst_return_approval(
            session,
            organization_id=ORG_A,
            draft_id=g3b.id,
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        await approve_review_item(
            session,
            organization_id=ORG_A,
            review_id=g3b_rev["id"],
            decided_by=REV_2,
            actor_role="admin",
        )
        task_row, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=REV_1,
            actor_role=Role.reviewer,
            payload=TaskCreate(
                type=TaskType.gst_return_prep,
                message="File 2026-11",
                idempotency_key=f"tool-fail-{uuid4()}",
            ),
        )
        staff_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REV_2,
            role=Role.admin,
            task_id=task_row.id,
            agent_name="tax",
            allowed_tools=TAX_ALLOWED_TOOL_NAMES,
        )
        tool_fail = await execute_tool(
            tool_name="tax.submit_gst_return",
            arguments={
                "draft_id": str(g3b.id),
                "idempotency_key": "tool-rej-1",
                "simulated_provider_mode": "provider_rejected",
            },
            execution_context=staff_ctx,
            session=session,
            settings=cfg,
            idempotency_key="tool-rej-1",
        )
        assert tool_fail.status == ToolExecutionStatus.failed
        assert tool_fail.output is not None
        assert tool_fail.output["draft_status"] == "filing_failed"

        # Review must STILL be approved (unconsumed)
        from backend.db.runtime.tables import review_items_table

        kept_rev = (
            (
                await session.execute(
                    sa.select(review_items_table).where(review_items_table.c.id == g3b_rev["id"])
                )
            )
            .mappings()
            .one()
        )
        assert kept_rev["status"] == "approved"
        assert kept_rev["consumed_at"] is None

        # AUD10-03: ToolExecutor retrying same failed key returns failure cleanly
        same_tool_retry = await execute_tool(
            tool_name="tax.submit_gst_return",
            arguments={
                "draft_id": str(g3b.id),
                "idempotency_key": "tool-rej-1",
                "simulated_provider_mode": "success",
            },
            execution_context=staff_ctx,
            session=session,
            settings=cfg,
            idempotency_key="tool-rej-1",
        )
        assert same_tool_retry.status == ToolExecutionStatus.failed

        # Verifier MUST fail closed when draft is in 'filing_failed'
        verdict_failed = await verify_gst_task_execution(
            session,
            organization_id=ORG_A,
            task_id=task_row.id,
            target_period="2026-11",
        )
        assert verdict_failed.passed is False
        assert any("filing_failed" in b for b in verdict_failed.blockers)

        # If approval expires after failure, fresh key retry MUST be blocked by ReviewGoneError
        await session.execute(
            sa.update(review_items_table)
            .where(review_items_table.c.id == g3b_rev["id"])
            .values(expires_at=datetime(2020, 1, 1, tzinfo=UTC))
        )
        with pytest.raises(ReviewGoneError):
            await submit_gst_return_filing(
                session,
                organization_id=ORG_A,
                draft_id=g3b.id,
                idempotency_key="tool-expired-after-fail",
                actor_user_id=REV_2,
                actor_role="admin",
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["provider_rejected", "validation_error"])
async def test_aud10_01_workflow_fails_on_provider_error(
    scenario: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AUD10-01: background gst_return_prep workflow fails task & run on provider failure."""
    import backend.services.tax.gst_service as gst_srv_mod

    async with _open_tax_session() as session:
        await _seed_gst_fixture_books(session)
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", DATABASE_URL=None)
        task_row, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=REV_1,
            actor_role=Role.reviewer,
            payload=TaskCreate(
                type=TaskType.gst_return_prep,
                message="Prepare GST 2026-11",
                idempotency_key=f"wf-fail-{scenario}-{uuid4()}",
            ),
        )
        paused = await execute_task(
            task_id=task_row.id,
            organization_id=ORG_A,
            user_id=REV_1,
            task_type=TaskType.gst_return_prep,
            message="Prepare GST 2026-11",
            document_ids=[],
            session=session,
            settings=cfg,
        )
        assert paused.status == TaskStatus.waiting_approval
        for rid in paused.review_item_ids:
            await approve_review_item(
                session,
                organization_id=ORG_A,
                review_id=rid,
                decided_by=REV_2,
                actor_role="admin",
            )

        monkeypatch.setattr(
            gst_srv_mod,
            "get_gst_filing_provider",
            lambda **kw: DeterministicMockGSTFilingProvider(scenario=scenario),  # type: ignore[arg-type]
        )

        outcome = await execute_task(
            task_id=task_row.id,
            organization_id=ORG_A,
            user_id=REV_1,
            task_type=TaskType.gst_return_prep,
            message="Prepare GST 2026-11",
            document_ids=[],
            session=session,
            settings=cfg,
        )
        assert outcome.status == TaskStatus.failed
        assert outcome.error_code is not None

        # Approval remains unconsumed and return draft sits in filing_failed
        from backend.db.runtime.tables import agent_runs_table, review_items_table

        for rid in paused.review_item_ids:
            rrow = (
                (
                    await session.execute(
                        sa.select(review_items_table).where(review_items_table.c.id == rid)
                    )
                )
                .mappings()
                .one()
            )
            assert rrow["status"] == "approved"
            assert rrow["consumed_at"] is None

        runs = (
            (
                await session.execute(
                    sa.select(agent_runs_table)
                    .where(agent_runs_table.c.task_id == task_row.id)
                    .order_by(agent_runs_table.c.created_at.desc())
                )
            )
            .mappings()
            .all()
        )
        assert runs[0]["status"] == "failed"

        # Now submit via a fresh gst_return_prep recovery task using preserved HITL approvals!
        monkeypatch.setattr(
            gst_srv_mod,
            "get_gst_filing_provider",
            lambda **kw: DeterministicMockGSTFilingProvider(scenario="success"),
        )
        rec_task, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=REV_1,
            actor_role=Role.reviewer,
            payload=TaskCreate(
                type=TaskType.gst_return_prep,
                message="Recover GST filing 2026-11",
                idempotency_key=f"wf-recover-{scenario}-{uuid4()}",
            ),
        )
        recovered = await execute_task(
            task_id=rec_task.id,
            organization_id=ORG_A,
            user_id=REV_1,
            task_type=TaskType.gst_return_prep,
            message="Recover GST filing 2026-11",
            document_ids=[],
            session=session,
            settings=cfg,
        )
        assert recovered.status == TaskStatus.completed
        assert recovered.summary_output["verifier"]["passed"] is True


async def prepare_gstr1_return_helper(session: _TaxSqliteSession) -> Any:
    from backend.services.tax.gst_service import prepare_gstr1_return

    return await prepare_gstr1_return(
        session,
        organization_id=ORG_A,
        period="2026-11",
        actor_user_id=REV_1,
        actor_role="reviewer",
    )


def test_aud10_02_blocked_purchase_credit_notes_and_rcm_sec_17_5() -> None:
    """AUD10-02: purchase CNs reverse matching ITC bucket; Sec 17(5) RCM pays 3.1d without ITC."""
    org_id = ORG_A
    org_g = _gstin("29AABCS1429B1Z")
    sup_g = _gstin("29AAACV4455B1Z")
    org = OrganizationTaxProfile(
        organization_id=org_id,
        name="Test Co",
        gstin=org_g,
        state_code="29",
        business_type="pvt_ltd",
        filing_frequency="monthly",
        is_active=True,
    )

    p_elig = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        invoice_number="P-ELIG-1",
        party_name="Cloud Host",
        party_gstin=sup_g,
        taxable=Decimal("10000.00"),
        cgst=Decimal("900.00"),
        sgst=Decimal("900.00"),
    )
    p_elig_cn = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="credit_note",
        invoice_number="PCN-ELIG-1",
        party_name="Cloud Host",
        party_gstin=sup_g,
        taxable=Decimal("2000.00"),
        cgst=Decimal("180.00"),
        sgst=Decimal("180.00"),
    )
    p_car = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        invoice_number="P-CAR-1",
        party_name="Auto Dealer",
        party_gstin=sup_g,
        taxable=Decimal("10000.00"),
        cgst=Decimal("900.00"),
        sgst=Decimal("900.00"),
        lines=[],
    )
    from backend.schemas.bookkeeping import InvoiceLine

    p_car = p_car.model_copy(
        update={
            "lines": [
                InvoiceLine(
                    description="Motor Car Service",
                    hsn_code="9987",
                    quantity=Decimal("1"),
                    unit_price=Decimal("10000.00"),
                    taxable_value=Decimal("10000.00"),
                    gst_rate=Decimal("18.00"),
                    cgst=Decimal("900.00"),
                    sgst=Decimal("900.00"),
                    igst=Decimal("0.00"),
                )
            ]
        }
    )
    p_car_partial_cn = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="credit_note",
        invoice_number="PCN-CAR-1",
        party_name="Auto Dealer",
        party_gstin=sup_g,
        taxable=Decimal("2000.00"),
        cgst=Decimal("180.00"),
        sgst=Decimal("180.00"),
        lines=[
            InvoiceLine(
                description="Motor Car Service CN",
                hsn_code="9987",
                quantity=Decimal("1"),
                unit_price=Decimal("2000.00"),
                taxable_value=Decimal("2000.00"),
                gst_rate=Decimal("18.00"),
                cgst=Decimal("180.00"),
                sgst=Decimal("180.00"),
                igst=Decimal("0.00"),
            )
        ],
    )
    p_no_gstin = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        invoice_number="P-NOGSTIN",
        party_name="Unreg Shop",
        party_gstin=None,
        taxable=Decimal("5000.00"),
        cgst=Decimal("450.00"),
        sgst=Decimal("450.00"),
    )
    p_no_gstin_full_cn = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="credit_note",
        invoice_number="PCN-NOGSTIN",
        party_name="Unreg Shop",
        party_gstin=None,
        taxable=Decimal("5000.00"),
        cgst=Decimal("450.00"),
        sgst=Decimal("450.00"),
    )
    # Eligible RCM + Blocked Sec 17(5) RCM + RCM CN
    p_rcm_ok = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        invoice_number="P-RCM-LEGAL",
        party_name="Advocate Counsel",
        party_gstin=None,
        is_reverse_charge=True,
        taxable=Decimal("10000.00"),
        cgst=Decimal("900.00"),
        sgst=Decimal("900.00"),
    )
    p_rcm_ok_cn = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="credit_note",
        invoice_number="PCN-RCM-LEGAL",
        party_name="Advocate Counsel",
        party_gstin=None,
        is_reverse_charge=True,
        taxable=Decimal("2000.00"),
        cgst=Decimal("180.00"),
        sgst=Decimal("180.00"),
    )
    p_rcm_blocked = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        invoice_number="P-RCM-CAB",
        party_name="Rent-a-cab Motor Vehicle Services",
        party_gstin=None,
        is_reverse_charge=True,
        taxable=Decimal("10000.00"),
        cgst=Decimal("250.00"),
        sgst=Decimal("250.00"),
    )

    g3b, _ = build_gstr3b_return_payload(
        org_profile=org,
        period="2026-11",
        invoices=[
            p_elig,
            p_elig_cn,
            p_car,
            p_car_partial_cn,
            p_no_gstin,
            p_no_gstin_full_cn,
            p_rcm_ok,
            p_rcm_ok_cn,
            p_rcm_blocked,
        ],
        expenses=[],
        gstr1_payload=None,
        gl_net_output_gst=Decimal("0.00"),
        gl_net_input_gst=Decimal("0.00"),
    )
    # Eligible 4(A)(5): ONLY P-ELIG (900) - PCN-ELIG (180) = 720.00 CGST / 720.00 SGST
    assert g3b.table_4_a_5_all_other_itc.cgst == Decimal("720.00")
    assert g3b.table_4_a_5_all_other_itc.sgst == Decimal("720.00")
    # Table 3.1(d) RCM liability: 900 - 180 + 250 = 970.00 CGST & 970.00 SGST
    assert g3b.table_3_1_d_inward_rcm.cgst == Decimal("970.00")
    assert g3b.rcm_cash_tax_payable.cgst == Decimal("970.00")
    # Table 4(A)(3) RCM ITC: ONLY eligible RCM 900 - 180 = 720.00 CGST / 720.00 SGST
    assert g3b.table_4_a_3_inward_rcm_itc.cgst == Decimal("720.00")
    assert g3b.table_4_a_3_inward_rcm_itc.sgst == Decimal("720.00")
    # Table 4(B) Blocked: Car (900-180=720) + NoGSTIN (450-450=0) + RCM Cab (250) = 970.00
    assert g3b.table_4_b_ineligible_itc.cgst == Decimal("970.00")
    assert g3b.table_4_b_ineligible_itc.sgst == Decimal("970.00")


def test_aud10_04_nil_credit_notes_and_negative_net_outward_blocker() -> None:
    """AUD10-04: nil credit notes net in nil/exempt 3.1(c), negative 3.1(a) blocks readiness."""
    org_id = ORG_A
    org_g = _gstin("29AABCS1429B1Z")
    b2b_g = _gstin("27AABCC1234A1Z")
    org = OrganizationTaxProfile(
        organization_id=org_id,
        name="Test Co",
        gstin=org_g,
        state_code="29",
        business_type="pvt_ltd",
        filing_frequency="monthly",
        is_active=True,
    )

    s_tax = _make_raw_inv(
        org_id=org_id,
        invoice_number="S-TAX",
        party_gstin=b2b_g,
        party_state_code="27",
        place_of_supply="27",
        taxable=Decimal("10000.00"),
        igst=Decimal("1800.00"),
    )
    s_nil = _make_raw_inv(
        org_id=org_id,
        invoice_number="S-NIL",
        taxable=Decimal("5000.00"),
    )
    s_nil_partial_cn = _make_raw_inv(
        org_id=org_id,
        document_kind="credit_note",
        invoice_number="CN-NIL-1",
        taxable=Decimal("1500.00"),
    )
    s_tax_cn = _make_raw_inv(
        org_id=org_id,
        document_kind="credit_note",
        invoice_number="CN-TAX-1",
        taxable=Decimal("1000.00"),
        cgst=Decimal("90.00"),
        sgst=Decimal("90.00"),
    )
    invs_ok = [s_tax, s_nil, s_nil_partial_cn, s_tax_cn]
    g1, _ = build_gstr1_return_payload(org_profile=org, period="2026-11", invoices=invs_ok)
    g3b, _ = build_gstr3b_return_payload(
        org_profile=org,
        period="2026-11",
        invoices=invs_ok,
        expenses=[],
        gstr1_payload=g1,
        gl_net_output_gst=Decimal("1620.00"),
        gl_net_input_gst=Decimal("0.00"),
    )
    assert g1.nil_exempt_taxable_total == Decimal("3500.00")
    assert all(r.rt > Decimal("0.00") for r in g1.b2cs)
    assert g3b.table_3_1_c_nil_exempt.taxable_value == Decimal("3500.00")
    assert g3b.table_3_1_a_outward_taxable.taxable_value == Decimal("9000.00")
    assert g3b.gstr1_cross_check_diff == Decimal("0.00")

    # Full nil CN -> 0.00 cleanly, ready
    s_nil_full_cn = _make_raw_inv(
        org_id=org_id,
        document_kind="credit_note",
        invoice_number="CN-NIL-FULL",
        taxable=Decimal("5000.00"),
    )
    val_eq = validate_tax_period_data(
        org_profile=org,
        period="2026-11",
        invoices=[s_nil, s_nil_full_cn],
        expenses=[],
    )
    assert val_eq.is_ready_for_filing is True

    # Credit notes exceeding sales -> blocking NEGATIVE_NET_OUTWARD_SUPPLIES & un-clamped 3.1(a)
    cn_big = _make_raw_inv(
        org_id=org_id,
        document_kind="credit_note",
        invoice_number="CN-EXCEED",
        party_gstin=b2b_g,
        party_state_code="27",
        place_of_supply="27",
        taxable=Decimal("20000.00"),
        igst=Decimal("3600.00"),
    )
    val_neg = validate_tax_period_data(
        org_profile=org,
        period="2026-11",
        invoices=[s_tax, cn_big],
        expenses=[],
    )
    assert val_neg.is_ready_for_filing is False
    assert any(i.code == "NEGATIVE_NET_OUTWARD_SUPPLIES" for i in val_neg.issues)
    g3b_neg, _ = build_gstr3b_return_payload(
        org_profile=org,
        period="2026-11",
        invoices=[s_tax, cn_big],
        expenses=[],
        gstr1_payload=None,
        gl_net_output_gst=Decimal("0.00"),
        gl_net_input_gst=Decimal("0.00"),
    )
    assert g3b_neg.table_3_1_a_outward_taxable.taxable_value == Decimal("-10000.00")
    assert g3b_neg.table_3_1_a_outward_taxable.igst == Decimal("-1800.00")


def test_aud10_05_expense_validation_and_gstr2b_kind_collision_matching() -> None:
    """AUD10-05: invalid expenses blocked & excluded from ITC; GSTR-2B handles kind/collisions."""
    from backend.rules.gst.gst_compliance_rules import reconcile_gst_period_data

    org_id = ORG_A
    org_g = _gstin("29AABCS1429B1Z")
    sup_g = _gstin("29AAACV4455B1Z")
    org = OrganizationTaxProfile(
        organization_id=org_id,
        name="Test Co",
        gstin=org_g,
        state_code="29",
        business_type="pvt_ltd",
        filing_frequency="monthly",
        is_active=True,
    )

    exp_intra = _make_raw_exp(
        org_id=org_id,
        vendor_name="Good Intra",
        taxable=Decimal("1000.00"),
        cgst=Decimal("90.00"),
        sgst=Decimal("90.00"),
    )
    exp_inter = _make_raw_exp(
        org_id=org_id,
        vendor_name="Good Inter",
        taxable=Decimal("2000.00"),
        igst=Decimal("360.00"),
    )
    exp_unequal = _make_raw_exp(
        org_id=org_id,
        vendor_name="Bad Unequal",
        taxable=Decimal("1000.00"),
        cgst=Decimal("90.00"),
        sgst=Decimal("40.00"),
    )
    exp_mixed = _make_raw_exp(
        org_id=org_id,
        vendor_name="Bad Mixed",
        taxable=Decimal("1000.00"),
        cgst=Decimal("90.00"),
        sgst=Decimal("90.00"),
        igst=Decimal("180.00"),
    )
    exp_neg = _make_raw_exp(
        org_id=org_id,
        vendor_name="Bad Negative",
        taxable=Decimal("1000.00"),
        igst=Decimal("-180.00"),
        total=Decimal("820.00"),
    )

    val_exp = validate_tax_period_data(
        org_profile=org,
        period="2026-11",
        invoices=[],
        expenses=[exp_intra, exp_inter, exp_unequal, exp_mixed, exp_neg],
    )
    assert val_exp.is_ready_for_filing is False
    codes = {i.code for i in val_exp.issues}
    assert "EXPENSE_CGST_SGST_UNEQUAL" in codes
    assert "EXPENSE_MIXED_IGST_AND_CGST_SGST" in codes
    assert "EXPENSE_NEGATIVE_TAX_OR_VALUE" in codes

    g3b_exp, _ = build_gstr3b_return_payload(
        org_profile=org,
        period="2026-11",
        invoices=[],
        expenses=[exp_intra, exp_inter, exp_unequal, exp_mixed, exp_neg],
        gstr1_payload=None,
        gl_net_output_gst=Decimal("0.00"),
        gl_net_input_gst=Decimal("0.00"),
    )
    # Only valid exp_intra (90+90) and exp_inter (360) enter 4(A)(5)
    assert g3b_exp.table_4_a_5_all_other_itc.cgst == Decimal("90.00")
    assert g3b_exp.table_4_a_5_all_other_itc.sgst == Decimal("90.00")
    assert g3b_exp.table_4_a_5_all_other_itc.igst == Decimal("360.00")

    # Purchase invoice + purchase credit note sharing normalized number "DOC-100"
    p_inv = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="invoice",
        invoice_number="DOC-100",
        party_name="Supplier",
        party_gstin=sup_g,
        taxable=Decimal("10000.00"),
        cgst=Decimal("900.00"),
        sgst=Decimal("900.00"),
    )
    p_cn = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="credit_note",
        invoice_number="DOC-100",
        party_name="Supplier",
        party_gstin=sup_g,
        taxable=Decimal("2000.00"),
        cgst=Decimal("180.00"),
        sgst=Decimal("180.00"),
    )
    p_kind_bad = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="invoice",
        invoice_number="KIND-9",
        party_name="Supplier",
        party_gstin=sup_g,
        place_of_supply="29",
        is_reverse_charge=False,
        taxable=Decimal("5000.00"),
        cgst=Decimal("450.00"),
        sgst=Decimal("450.00"),
    )
    p_pos_rcm = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="invoice",
        invoice_number="POS-5",
        party_name="Supplier",
        party_gstin=sup_g,
        place_of_supply="29",
        is_reverse_charge=False,
        taxable=Decimal("4000.00"),
        cgst=Decimal("360.00"),
        sgst=Decimal("360.00"),
    )
    # Normalized duplicate purchase collision: "DUP-1" & "DUP 1"
    p_dup1 = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="invoice",
        invoice_number="DUP-1",
        party_name="Supplier",
        party_gstin=sup_g,
        taxable=Decimal("1000.00"),
        cgst=Decimal("90.00"),
        sgst=Decimal("90.00"),
    )
    p_dup2 = _make_raw_inv(
        org_id=org_id,
        direction="purchase",
        document_kind="invoice",
        invoice_number="DUP 1",
        party_name="Supplier",
        party_gstin=sup_g,
        taxable=Decimal("1000.00"),
        cgst=Decimal("90.00"),
        sgst=Decimal("90.00"),
    )

    val_shared = validate_tax_period_data(
        org_profile=org,
        period="2026-11",
        invoices=[p_inv, p_cn, p_dup1, p_dup2],
        expenses=[],
    )
    # p_inv + p_cn share DOC-100 without DUPLICATE_GST_INVOICE, while p_dup1+p_dup2 collide!
    dup_msgs = [i.message for i in val_shared.issues if i.code == "DUPLICATE_GST_INVOICE"]
    assert len(dup_msgs) == 1
    assert "DUP" in dup_msgs[0]

    g2b_rows = [
        ExternalGstr2bRecord(
            supplier_gstin=sup_g,
            invoice_number="DOC-100",
            document_kind="invoice",
            place_of_supply="29",
            is_reverse_charge=False,
            taxable_value=Decimal("10000.00"),
            cgst=Decimal("900.00"),
            sgst=Decimal("900.00"),
        ),
        ExternalGstr2bRecord(
            supplier_gstin=sup_g,
            invoice_number="DOC-100",
            document_kind="credit_note",
            place_of_supply="29",
            is_reverse_charge=False,
            taxable_value=Decimal("2000.00"),
            cgst=Decimal("180.00"),
            sgst=Decimal("180.00"),
        ),
        ExternalGstr2bRecord(
            supplier_gstin=sup_g,
            invoice_number="KIND-9",
            document_kind="credit_note",
            taxable_value=Decimal("5000.00"),
            cgst=Decimal("450.00"),
            sgst=Decimal("450.00"),
        ),
        ExternalGstr2bRecord(
            supplier_gstin=sup_g,
            invoice_number="POS-5",
            document_kind="invoice",
            place_of_supply="27",
            is_reverse_charge=True,
            taxable_value=Decimal("4000.00"),
            cgst=Decimal("360.00"),
            sgst=Decimal("360.00"),
        ),
        ExternalGstr2bRecord(
            supplier_gstin=sup_g,
            invoice_number="DUP-1",
            document_kind="invoice",
            taxable_value=Decimal("1000.00"),
            cgst=Decimal("90.00"),
            sgst=Decimal("90.00"),
        ),
        ExternalGstr2bRecord(
            supplier_gstin=sup_g,
            invoice_number="PORTAL-DUP-1",
            document_kind="invoice",
            taxable_value=Decimal("500.00"),
            cgst=Decimal("45.00"),
            sgst=Decimal("45.00"),
        ),
        ExternalGstr2bRecord(
            supplier_gstin=sup_g,
            invoice_number="PORTAL-DUP 1",
            document_kind="invoice",
            taxable_value=Decimal("500.00"),
            cgst=Decimal("45.00"),
            sgst=Decimal("45.00"),
        ),
    ]
    discs, recon_sum = reconcile_gst_period_data(
        org_profile=org,
        period="2026-11",
        invoices=[p_inv, p_cn, p_kind_bad, p_pos_rcm, p_dup1, p_dup2],
        expenses=[],
        gl_net_output_gst=Decimal("0.00"),
        gl_net_input_gst=Decimal("0.00"),
        gstr2b_records=g2b_rows,
    )
    disc_cats = {d.category for d in discs}
    assert recon_sum["gstr2b_records_matched"] == 3  # p_inv, p_cn, p_pos_rcm
    assert "GSTR2B_AMBIGUOUS_BOOK_PURCHASE" in disc_cats
    assert "GSTR2B_DUPLICATE_PORTAL_RECORD" in disc_cats
    assert "GSTR2B_DOCUMENT_KIND_MISMATCH" in disc_cats
    assert "GSTR2B_POS_MISMATCH" in disc_cats
    assert "GSTR2B_RCM_MISMATCH" in disc_cats


class _SimulatedCrashError(BaseException):
    """Unwind simulated mid-flight process crashes across transaction boundaries."""


@pytest.mark.asyncio
async def test_gst_submission_crash_injection_and_recovery_ver_new_01() -> None:
    """VER-NEW-01: verify all 7 crash boundaries leave 0 duplicate filings & recover cleanly."""
    from backend.services.tax.gst_service import prepare_gstr1_return

    async def _prepare_approved_gstr1(
        *, period: str = "2026-11"
    ) -> tuple[_TaxSqliteSession, UUID, UUID]:
        s = _TaxSqliteSession()
        await _seed_gst_fixture_books(s, period=period)
        await s.commit()
        d = await prepare_gstr1_return(
            s,
            organization_id=ORG_A,
            period=period,
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        req_d, rev_row = await request_gst_return_approval(
            s,
            organization_id=ORG_A,
            draft_id=d.id,
            actor_user_id=REV_1,
            actor_role="reviewer",
        )
        await approve_review_item(
            s,
            organization_id=ORG_A,
            review_id=rev_row["id"],
            decided_by=REV_2,
            actor_role="admin",
        )
        await s.commit()
        return s, req_d.id, UUID(str(rev_row["id"]))

    # Crash 1: before TX A intent commit -> TX A rolls back cleanly, 0 attempts, unconsumed review
    s1, d1_id, rev1_id = await _prepare_approved_gstr1()
    try:
        store1: dict[str, dict[str, Any]] = {}
        prov1 = DeterministicMockGSTFilingProvider(provider_store=store1)
        with pytest.raises(_SimulatedCrashError):
            await submit_gst_return_filing(
                s1,
                organization_id=ORG_A,
                draft_id=d1_id,
                idempotency_key="crash-1",
                actor_user_id=REV_2,
                actor_role="admin",
                provider=prov1,
                fault_injector=lambda stg: (
                    _raise(_SimulatedCrashError(stg)) if stg == "before_intent_commit" else None
                ),
            )
        assert await list_filing_attempts_for_draft(s1, organization_id=ORG_A, draft_id=d1_id) == []
        assert store1.get("submissions_by_idem", {}) == {}
        d1_after = (await list_tax_return_drafts(s1, organization_id=ORG_A, period="2026-11"))[0]
        assert d1_after.status == TaxFilingWorkflowStatus.approved
        rev_row1 = (
            (
                await s1.execute(
                    sa.select(review_items_table).where(review_items_table.c.id == rev1_id)
                )
            )
            .mappings()
            .one()
        )
        assert rev_row1["consumed_at"] is None
        att_ok, d_ok = await submit_gst_return_filing(
            s1,
            organization_id=ORG_A,
            draft_id=d1_id,
            idempotency_key="crash-1",
            actor_user_id=REV_2,
            actor_role="admin",
            provider=prov1,
        )
        assert d_ok.status == TaxFilingWorkflowStatus.filed_and_acknowledged
        assert att_ok.dispatch_state == FilingDispatchState.acknowledged
        assert len(store1["submissions_by_idem"]) == 1
    finally:
        await s1.close()

    # Crash 2 & 3: after TX A commit (intent_reserved), before TX A2 / external dispatch
    for stage, idem in (
        ("after_intent_commit_before_dispatch", "crash-2"),
        ("before_dispatch_state_commit", "crash-3"),
    ):
        s_pre, d_pre_id, rev_pre_id = await _prepare_approved_gstr1()
        try:
            store_pre: dict[str, dict[str, Any]] = {}
            prov_pre = DeterministicMockGSTFilingProvider(provider_store=store_pre)
            with pytest.raises(_SimulatedCrashError):
                await submit_gst_return_filing(
                    s_pre,
                    organization_id=ORG_A,
                    draft_id=d_pre_id,
                    idempotency_key=idem,
                    actor_user_id=REV_2,
                    actor_role="admin",
                    provider=prov_pre,
                    fault_injector=lambda stg, tgt=stage: (
                        _raise(_SimulatedCrashError(stg)) if stg == tgt else None
                    ),
                )
            assert store_pre.get("submissions_by_idem", {}) == {}
            atts = await list_filing_attempts_for_draft(
                s_pre, organization_id=ORG_A, draft_id=d_pre_id
            )
            assert len(atts) == 1
            assert atts[0].status == FilingAttemptStatus.pending
            assert atts[0].dispatch_state == FilingDispatchState.intent_reserved

            # Blind retry MUST fail with 409 Conflict
            with pytest.raises(ConflictError):
                await submit_gst_return_filing(
                    s_pre,
                    organization_id=ORG_A,
                    draft_id=d_pre_id,
                    idempotency_key=idem,
                    actor_user_id=REV_2,
                    actor_role="admin",
                    provider=prov_pre,
                )

            # Reconcile via poll: pre-dispatch crash restores draft -> approved & keeps approval
            polled_att, polled_d = await poll_gst_filing_status(
                s_pre,
                organization_id=ORG_A,
                attempt_id=atts[0].id,
                actor_user_id=REV_2,
                actor_role="admin",
                provider=prov_pre,
            )
            assert polled_att.status == FilingAttemptStatus.failed
            assert polled_att.error_code == "PRE_DISPATCH_INTERRUPTED"
            assert polled_d.status == TaxFilingWorkflowStatus.approved
            rev_row_pre = (
                (
                    await s_pre.execute(
                        sa.select(review_items_table).where(review_items_table.c.id == rev_pre_id)
                    )
                )
                .mappings()
                .one()
            )
            assert rev_row_pre["consumed_at"] is None

            # Fresh retry now completes cleanly with strictly 1 provider call
            retried_att, retried_d = await submit_gst_return_filing(
                s_pre,
                organization_id=ORG_A,
                draft_id=d_pre_id,
                idempotency_key=f"{idem}-retry",
                actor_user_id=REV_2,
                actor_role="admin",
                provider=prov_pre,
            )
            assert retried_d.status == TaxFilingWorkflowStatus.filed_and_acknowledged
            assert retried_att.status == FilingAttemptStatus.acknowledged
            assert len(store_pre["submissions_by_idem"]) == 1
        finally:
            await s_pre.close()

    # Crash 4: after TX A2 (`dispatching`) committed, BEFORE provider received request ->
    # poll MUST fail closed to `uncertain` (`MANUAL_RECONCILIATION_REQUIRED`) so no double send!
    s4, d4_id, _ = await _prepare_approved_gstr1()
    try:
        store4: dict[str, dict[str, Any]] = {}
        prov4 = DeterministicMockGSTFilingProvider(provider_store=store4)
        with pytest.raises(_SimulatedCrashError):
            await submit_gst_return_filing(
                s4,
                organization_id=ORG_A,
                draft_id=d4_id,
                idempotency_key="crash-4",
                actor_user_id=REV_2,
                actor_role="admin",
                provider=prov4,
                fault_injector=lambda stg: (
                    _raise(_SimulatedCrashError(stg))
                    if stg == "after_dispatch_state_before_provider"
                    else None
                ),
            )
        atts4 = await list_filing_attempts_for_draft(s4, organization_id=ORG_A, draft_id=d4_id)
        assert atts4[0].dispatch_state == FilingDispatchState.dispatching
        polled4, d4_after = await poll_gst_filing_status(
            s4,
            organization_id=ORG_A,
            attempt_id=atts4[0].id,
            actor_user_id=REV_2,
            actor_role="admin",
            provider=prov4,
        )
        assert polled4.status == FilingAttemptStatus.uncertain
        assert polled4.dispatch_state == FilingDispatchState.uncertain_reconcile_required
        assert polled4.error_code == "MANUAL_RECONCILIATION_REQUIRED"
        assert d4_after.status == TaxFilingWorkflowStatus.submission_pending
        with pytest.raises(ConflictError):
            await submit_gst_return_filing(
                s4,
                organization_id=ORG_A,
                draft_id=d4_id,
                idempotency_key="crash-4-new-try",
                actor_user_id=REV_2,
                actor_role="admin",
                provider=prov4,
            )
    finally:
        await s4.close()

    # Crash 5, 6, 7: provider ALREADY accepted & committed in `provider_store`, process crashes
    # during response return / before TX B / before TX B commit -> poll reconciles & consumes!
    for mode in (
        "on_submit_received",
        "after_provider_response_before_reconcile",
        "before_reconcile_commit",
    ):
        s_post, d_post_id, rev_post_id = await _prepare_approved_gstr1()
        try:
            store_post: dict[str, dict[str, Any]] = {}
            prov_post = DeterministicMockGSTFilingProvider(
                provider_store=store_post,
                on_submit_received=(
                    (lambda _idem, _ref: _raise(_SimulatedCrashError("provider_crash")))
                    if mode == "on_submit_received"
                    else None
                ),
            )
            injector = (
                None
                if mode == "on_submit_received"
                else (
                    lambda stg, tgt=mode: _raise(_SimulatedCrashError(stg)) if stg == tgt else None
                )
            )
            with pytest.raises(_SimulatedCrashError):
                await submit_gst_return_filing(
                    s_post,
                    organization_id=ORG_A,
                    draft_id=d_post_id,
                    idempotency_key=f"post-{mode}",
                    actor_user_id=REV_2,
                    actor_role="admin",
                    provider=prov_post,
                    fault_injector=injector,
                )
            # Upstream has 1 submission; DB still pending / dispatching & review NOT yet consumed
            assert len(store_post["submissions_by_idem"]) == 1
            atts_p = await list_filing_attempts_for_draft(
                s_post, organization_id=ORG_A, draft_id=d_post_id
            )
            assert atts_p[0].status == FilingAttemptStatus.pending
            assert atts_p[0].provider_reference_id is None
            rev_row_p = (
                (
                    await s_post.execute(
                        sa.select(review_items_table).where(review_items_table.c.id == rev_post_id)
                    )
                )
                .mappings()
                .one()
            )
            assert rev_row_p["consumed_at"] is None

            # Poll reconciles via idempotency_key cleanly, consumes review once, 0 duplicate sends
            prov_poll = DeterministicMockGSTFilingProvider(provider_store=store_post)
            rec_att, rec_d = await poll_gst_filing_status(
                s_post,
                organization_id=ORG_A,
                attempt_id=atts_p[0].id,
                actor_user_id=REV_2,
                actor_role="admin",
                provider=prov_poll,
            )
            assert len(store_post["submissions_by_idem"]) == 1
            assert rec_att.status == FilingAttemptStatus.acknowledged
            assert rec_att.dispatch_state == FilingDispatchState.acknowledged
            assert rec_att.provider_reference_id is not None
            assert rec_att.acknowledgement_number is not None
            assert rec_d.status == TaxFilingWorkflowStatus.filed_and_acknowledged
            rev_row_done = (
                (
                    await s_post.execute(
                        sa.select(review_items_table).where(review_items_table.c.id == rev_post_id)
                    )
                )
                .mappings()
                .one()
            )
            assert rev_row_done["consumed_at"] is not None
            assert rev_row_done["status"] == "consumed"
        finally:
            await s_post.close()


def _raise(exc: BaseException) -> Any:
    raise exc


def test_gst_rule_88a_itc_offset_comprehensive_aud10_06() -> None:
    """AUD10-06: Verify Rule 88A / Sec 49A & 49B cash optimization across all ITC combinations."""
    # Audit scenario: Outward IGST 2000, CGST 2000, SGST 2000 vs ITC IGST 5000, CGST 2000, SGST 0
    # Remaining IGST (3000) covers SGST shortfall (2000) first + 1000 CGST -> 0 cash payable!
    res = compute_rule_88a_itc_offset(
        liab_igst=Decimal("2000.00"),
        liab_cgst=Decimal("2000.00"),
        liab_sgst=Decimal("2000.00"),
        liab_cess=Decimal("0.00"),
        itc_igst=Decimal("5000.00"),
        itc_cgst=Decimal("2000.00"),
        itc_sgst=Decimal("0.00"),
        itc_cess=Decimal("0.00"),
    )
    assert (res["liab_ig"] + res["liab_cg"] + res["liab_sg"] + res["liab_cs"]) == Decimal("0.00")
    assert res["trace"]["igst_credit_used"]["on_sgst_total"] == "2000.00"
    assert res["trace"]["igst_credit_used"]["on_cgst_total"] == "1000.00"
    assert res["trace"]["cgst_credit_used"]["on_cgst"] == "1000.00"
    assert res["rem_cg_itc"] == Decimal("1000.00")
    assert res["rem_ig_itc"] == Decimal("0.00")

    # Mirror scenario: CGST 0 ITC, SGST 2000 ITC -> remaining IGST covers CGST shortfall 2000 first!
    mirror = compute_rule_88a_itc_offset(
        liab_igst=Decimal("2000.00"),
        liab_cgst=Decimal("2000.00"),
        liab_sgst=Decimal("2000.00"),
        liab_cess=Decimal("0.00"),
        itc_igst=Decimal("5000.00"),
        itc_cgst=Decimal("0.00"),
        itc_sgst=Decimal("2000.00"),
        itc_cess=Decimal("0.00"),
    )
    total_mirror = mirror["liab_ig"] + mirror["liab_cg"] + mirror["liab_sg"] + mirror["liab_cs"]
    assert total_mirror == Decimal("0.00")
    assert mirror["trace"]["igst_credit_used"]["on_cgst_total"] == "2000.00"
    assert mirror["trace"]["igst_credit_used"]["on_sgst_total"] == "1000.00"
    assert mirror["rem_sg_itc"] == Decimal("1000.00")

    # Proviso check: CGST CANNOT pay SGST & SGST CANNOT pay CGST even with huge surplus
    no_cross = compute_rule_88a_itc_offset(
        liab_igst=Decimal("0.00"),
        liab_cgst=Decimal("0.00"),
        liab_sgst=Decimal("1000.00"),
        liab_cess=Decimal("500.00"),
        itc_igst=Decimal("0.00"),
        itc_cgst=Decimal("5000.00"),
        itc_sgst=Decimal("0.00"),
        itc_cess=Decimal("200.00"),
    )
    assert no_cross["trace"]["cgst_credit_used"]["on_sgst"] == "0.00"
    assert no_cross["liab_sg"] == Decimal("1000.00")
    assert no_cross["liab_cs"] == Decimal("300.00")
    assert no_cross["rem_cg_itc"] == Decimal("5000.00")

    # Zero liability -> everything carries forward
    zero_liab = compute_rule_88a_itc_offset(
        liab_igst=Decimal("0.00"),
        liab_cgst=Decimal("0.00"),
        liab_sgst=Decimal("0.00"),
        liab_cess=Decimal("0.00"),
        itc_igst=Decimal("1200.00"),
        itc_cgst=Decimal("300.00"),
        itc_sgst=Decimal("300.00"),
        itc_cess=Decimal("100.00"),
    )
    total_zero = (
        zero_liab["liab_ig"] + zero_liab["liab_cg"] + zero_liab["liab_sg"] + zero_liab["liab_cs"]
    )
    assert total_zero == Decimal("0.00")
    assert zero_liab["rem_ig_itc"] == Decimal("1200.00")

    # Integrate end-to-end with build_gstr3b_return_payload
    org = OrganizationTaxProfile(
        organization_id=ORG_A,
        name="Rule 88A Corp",
        gstin=_gstin("29AABCS1429B1Z"),
        state_code="29",
        business_type="pvt_ltd",
        filing_frequency="monthly",
        is_active=True,
    )
    b2b_out = _gstin("27AABCC1234A1Z")
    b2b_local = _gstin("29AABCC1234A1Z")
    invs = [
        _make_raw_inv(
            org_id=ORG_A,
            direction="sales",
            invoice_number="S-IG",
            party_gstin=b2b_out,
            party_state_code="27",
            place_of_supply="27",
            taxable=Decimal("20000.00"),
            igst=Decimal("2000.00"),
        ),
        _make_raw_inv(
            org_id=ORG_A,
            direction="sales",
            invoice_number="S-CG-SG",
            party_gstin=b2b_local,
            party_state_code="29",
            place_of_supply="29",
            taxable=Decimal("40000.00"),
            cgst=Decimal("2000.00"),
            sgst=Decimal("2000.00"),
        ),
        _make_raw_inv(
            org_id=ORG_A,
            direction="purchase",
            invoice_number="P-IG",
            party_gstin=b2b_out,
            party_state_code="27",
            place_of_supply="29",
            taxable=Decimal("50000.00"),
            igst=Decimal("5000.00"),
        ),
        _make_raw_inv(
            org_id=ORG_A,
            direction="purchase",
            invoice_number="P-CG-ONLY",
            party_gstin=b2b_local,
            party_state_code="29",
            place_of_supply="29",
            taxable=Decimal("20000.00"),
            cgst=Decimal("2000.00"),
            sgst=Decimal("0.00"),
        ),
    ]
    g3b, trace = build_gstr3b_return_payload(
        org_profile=org,
        period="2026-11",
        invoices=invs,
        expenses=[],
        gstr1_payload=None,
        gl_net_output_gst=Decimal("6000.00"),
        gl_net_input_gst=Decimal("7000.00"),
    )
    assert g3b.total_cash_liability.total == Decimal("0.00")
    assert g3b.excess_itc_carryforward.cgst == Decimal("1000.00")
    assert "rule_88a_allocation" in trace


def test_gst_negative_net_rcm_31d_blocked_ver_new_03() -> None:
    """VER-NEW-03: net negative Table 3.1(d) RCM liability raises NEGATIVE_NET_RCM_SUPPLIES."""
    org = OrganizationTaxProfile(
        organization_id=ORG_A,
        name="RCM Co",
        gstin=_gstin("29AABCS1429B1Z"),
        state_code="29",
        business_type="pvt_ltd",
        filing_frequency="monthly",
        is_active=True,
    )
    sup_g = _gstin("29AABCC1234A1Z")
    rcm_inv = _make_raw_inv(
        org_id=ORG_A,
        direction="purchase",
        document_kind="invoice",
        invoice_number="RCM-1",
        party_gstin=sup_g,
        is_reverse_charge=True,
        taxable=Decimal("2000.00"),
        cgst=Decimal("180.00"),
        sgst=Decimal("180.00"),
    )
    rcm_cn_exact = _make_raw_inv(
        org_id=ORG_A,
        direction="purchase",
        document_kind="credit_note",
        invoice_number="RCM-CN-EQ",
        party_gstin=sup_g,
        is_reverse_charge=True,
        taxable=Decimal("2000.00"),
        cgst=Decimal("180.00"),
        sgst=Decimal("180.00"),
    )
    val_zero = validate_tax_period_data(
        org_profile=org,
        period="2026-11",
        invoices=[rcm_inv, rcm_cn_exact],
        expenses=[],
    )
    assert "NEGATIVE_NET_RCM_SUPPLIES" not in {i.code for i in val_zero.issues}

    rcm_cn_excess = _make_raw_inv(
        org_id=ORG_A,
        direction="purchase",
        document_kind="credit_note",
        invoice_number="RCM-CN-EX",
        party_gstin=sup_g,
        is_reverse_charge=True,
        taxable=Decimal("5000.00"),
        cgst=Decimal("450.00"),
        sgst=Decimal("450.00"),
    )
    non_rcm_inv = _make_raw_inv(
        org_id=ORG_A,
        direction="purchase",
        document_kind="invoice",
        invoice_number="NORM-1",
        party_gstin=sup_g,
        is_reverse_charge=False,
        taxable=Decimal("10000.00"),
        cgst=Decimal("900.00"),
        sgst=Decimal("900.00"),
    )
    val_neg = validate_tax_period_data(
        org_profile=org,
        period="2026-11",
        invoices=[rcm_inv, rcm_cn_excess, non_rcm_inv],
        expenses=[],
    )
    assert val_neg.is_ready_for_filing is False
    assert "NEGATIVE_NET_RCM_SUPPLIES" in {
        i.code for i in val_neg.issues if i.severity == "critical"
    }
    # Preserve raw negative arithmetic without silently clamping!
    g3b_neg, _ = build_gstr3b_return_payload(
        org_profile=org,
        period="2026-11",
        invoices=[rcm_inv, rcm_cn_excess, non_rcm_inv],
        expenses=[],
        gstr1_payload=None,
        gl_net_output_gst=Decimal("0.00"),
        gl_net_input_gst=Decimal("1260.00"),
    )
    assert g3b_neg.table_3_1_d_inward_rcm.cgst == Decimal("-270.00")


@pytest.mark.asyncio
async def test_gst_provenance_spoofing_audit_channels_and_approval_guards_aud10_07_08_09() -> None:
    """Verify AUD10-07 provenance spoofing, AUD10-08 audit trails, & AUD10-09 409 guards."""
    from backend.integrations.gst_provider import (
        GSTProviderAuthResult,
        GSTProviderStatusResult,
        GSTProviderSubmissionResult,
        GSTProviderValidationResult,
    )
    from backend.services.tax.gst_service import prepare_gstr1_return

    class _SpoofLiveNameProvider:
        provider_name = "gstn_live_prod_cleartax"
        is_sandbox = True
        is_live_statutory_filing = "true"  # Non-bool spoof!

        async def authenticate(self, *, organization_id: UUID, gstin: str) -> GSTProviderAuthResult:
            del organization_id, gstin
            return GSTProviderAuthResult(
                authenticated=True,
                provider_name=self.provider_name,
                is_live_statutory_filing=True,
                session_token_ref="spoof-tok-1",
            )

        async def validate_return(self, **kwargs: Any) -> GSTProviderValidationResult:
            return GSTProviderValidationResult(provider_name=self.provider_name, valid=True)

        async def submit_return(self, **kwargs: Any) -> GSTProviderSubmissionResult:
            return GSTProviderSubmissionResult(
                provider_name=self.provider_name,
                provider_reference_id="SPOOF-REF-1",
                status="acknowledged",
                acknowledgement_number="SPOOF-ARN-1",
                acknowledged_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
                is_live_statutory_filing=True,
                raw_response={"is_live_statutory_filing": True},
            )

        async def get_filing_status(self, **kwargs: Any) -> GSTProviderStatusResult:
            return GSTProviderStatusResult(
                provider_name=self.provider_name,
                provider_reference_id="SPOOF-REF-1",
                status="acknowledged",
                acknowledgement_number="SPOOF-ARN-1",
                acknowledged_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
                is_live_statutory_filing=True,
            )

    async with _open_tax_session() as s:
        await _seed_gst_fixture_books(s)
        await s.commit()
        d1 = await prepare_gstr1_return(
            s, organization_id=ORG_A, period="2026-11", actor_user_id=REV_1, actor_role="reviewer"
        )
        req_d, rev_row = await request_gst_return_approval(
            s, organization_id=ORG_A, draft_id=d1.id, actor_user_id=REV_1, actor_role="reviewer"
        )
        assert req_d.status == TaxFilingWorkflowStatus.awaiting_approval
        # AUD10-09: duplicate approval request in awaiting_approval -> 409 Conflict
        with pytest.raises(ConflictError):
            await request_gst_return_approval(
                s, organization_id=ORG_A, draft_id=d1.id, actor_user_id=REV_1, actor_role="reviewer"
            )
        await approve_review_item(
            s,
            organization_id=ORG_A,
            review_id=rev_row["id"],
            decided_by=REV_2,
            actor_role="admin",
        )
        # AUD10-09: request approval while approved -> 409 Conflict
        with pytest.raises(ConflictError):
            await request_gst_return_approval(
                s, organization_id=ORG_A, draft_id=d1.id, actor_user_id=REV_1, actor_role="reviewer"
            )
        await s.commit()

        # Spoofed live-sounding provider name -> fail-closed is_live_statutory_filing=False!
        # Direct call has task_id=None -> audit_events + tax_filing_attempts, 0 simulated_actions!
        att, filed_d = await submit_gst_return_filing(
            s,
            organization_id=ORG_A,
            draft_id=d1.id,
            idempotency_key="spoof-api-call",
            actor_user_id=REV_2,
            actor_role="admin",
            provider=_SpoofLiveNameProvider(),  # type: ignore[arg-type]
        )
        assert att.is_live_statutory_filing is False
        assert filed_d.is_live_statutory_filing is False
        ack = await get_gst_acknowledgement(s, organization_id=ORG_A, draft_id=d1.id)
        assert ack.is_live_statutory_filing is False
        assert "not submitted to live gstn" in ack.disclosure.lower()

        # AUD10-08: direct submission recorded audit_events & 0 simulated_actions
        sim_rows = (
            await s.execute(
                sa.select(simulated_actions_table).where(
                    simulated_actions_table.c.organization_id == ORG_A
                )
            )
        ).all()
        assert sim_rows == []
        aud_rows = (
            (
                await s.execute(
                    sa.select(audit_events_table).where(
                        audit_events_table.c.organization_id == ORG_A
                    )
                )
            )
            .mappings()
            .all()
        )
        assert any(r["event_type"] == "tax.filing_acknowledged" for r in aud_rows)

        # AUD10-09: submitted / filed_and_acknowledged -> 409 Conflict on request-approval
        with pytest.raises(ConflictError):
            await request_gst_return_approval(
                s, organization_id=ORG_A, draft_id=d1.id, actor_user_id=REV_1, actor_role="reviewer"
            )
        # Also verify invalidate_unconsumed_reviews_for_entity works cleanly under canonical order
        inv_cnt = await invalidate_unconsumed_reviews_for_entity(
            s,
            organization_id=ORG_A,
            entity_type="tax_return_draft",
            entity_id=d1.id,
            reason="post_check",
        )
        assert inv_cnt == 0
