"""Comprehensive deterministic accounting tests for Phase 8 financial reports."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.core.config import Settings, get_settings
from backend.core.errors import BadRequestError
from backend.db.bookkeeping.accounting import create_journal_entry
from backend.db.bookkeeping.masters import (
    create_account,
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.tables import ledger_entries_table
from backend.db.documents import clients_table, user_profiles_table
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountCreate,
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    AccountType,
    ExpenseClassification,
    ExpenseCreate,
    FinancialPeriodCreate,
    InvoiceDocumentKind,
    JournalEntryCreate,
    JournalLineInput,
    JournalReversalRequest,
    JournalSourceType,
    PartyInfo,
)
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    approve_accounting_invoice,
    create_accounting_expense,
    create_accounting_invoice,
    post_accounting_expense,
    post_accounting_invoice,
    post_draft_journal,
    reverse_posted_journal,
)
from backend.services.bookkeeping.reports import (
    generate_balance_sheet_report,
    generate_cash_flow_report,
    generate_general_ledger_report,
    generate_gst_summary_report,
    generate_profit_and_loss_report,
    generate_trial_balance_report,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def _seed_orgs_and_coa(
    session: SqliteAsyncSession,
) -> tuple[dict[str, UUID], dict[str, UUID]]:
    now = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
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
                    "name": "Mehta Imports LLP",
                    "gstin": _gstin("27AABCM1234D1Z"),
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
    for org_id in (ORG_A, ORG_B):
        await create_financial_period(
            session,
            organization_id=org_id,
            payload=FinancialPeriodCreate(
                period_code="2026-10",
                name="October 2026",
                start_date=date(2026, 10, 1),
                end_date=date(2026, 10, 31),
            ),
        )
        await create_financial_period(
            session,
            organization_id=org_id,
            payload=FinancialPeriodCreate(
                period_code="2026-11",
                name="November 2026",
                start_date=date(2026, 11, 1),
                end_date=date(2026, 11, 30),
            ),
        )
        await create_financial_period(
            session,
            organization_id=org_id,
            payload=FinancialPeriodCreate(
                period_code="2026-12",
                name="December 2026",
                start_date=date(2026, 12, 1),
                end_date=date(2026, 12, 31),
            ),
        )
    coa_a = {
        a.code: a.id for a in await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    }
    coa_b = {
        a.code: a.id for a in await seed_default_chart_of_accounts(session, organization_id=ORG_B)
    }
    return coa_a, coa_b


async def _post_manual_journal(
    session: SqliteAsyncSession,
    *,
    organization_id: UUID,
    entry_date: date,
    memo: str,
    lines: list[tuple[UUID, str, str]],
    source_type: JournalSourceType = JournalSourceType.manual_adjustment,
    post_immediately: bool = True,
) -> UUID:
    j = await create_journal_entry(
        session,
        organization_id=organization_id,
        payload=JournalEntryCreate(
            entry_date=entry_date,
            memo=memo,
            source_type=source_type,
            source_id=uuid4(),
            idempotency_key=f"rep_test_{uuid4()}",
            lines=[
                JournalLineInput(account_id=aid, debit=Decimal(dr), credit=Decimal(cr))
                for aid, dr, cr in lines
            ],
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    if post_immediately:
        await post_draft_journal(
            session,
            organization_id=organization_id,
            journal_id=j.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
    return j.id


@pytest.mark.asyncio
async def test_reports_complete_worked_example_and_draft_reversal_isolation() -> None:
    """Verify exact manual-calculated P&L, Balance Sheet, Trial Balance, Cash Flow & GL."""
    session = SqliteAsyncSession()
    try:
        coa_a, coa_b = await _seed_orgs_and_coa(session)

        # Prior period (2026-10): Owner invests 50,000 into Bank & Sales 4,000 received in Bank
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 10, 5),
            memo="Initial owner capital contribution",
            lines=[
                (coa_a["1010"], "50000.00", "0.00"),
                (coa_a["3000"], "0.00", "50000.00"),
            ],
        )
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 10, 20),
            memo="Oct service revenue collected in bank",
            lines=[
                (coa_a["1010"], "4000.00", "0.00"),
                (coa_a["4010"], "0.00", "4000.00"),
            ],
        )
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 10, 25),
            memo="Oct utilities paid",
            lines=[
                (coa_a["5110"], "1000.00", "0.00"),
                (coa_a["1010"], "0.00", "1000.00"),
            ],
        )
        # Oct net profit = 4000 - 1000 = 3000.00. Opening Nov Bank = 53000.00, Capital = 50000.00.

        # November 2026 (2026-11) activity:
        # 1) Sales invoice: Taxable 10000 + CGST 900 + SGST 900 = 11800 (AR -> Sales + Output GST)
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 5),
            memo="Sales invoice INV-101 posted",
            lines=[
                (coa_a["1100"], "11800.00", "0.00"),
                (coa_a["4010"], "0.00", "10000.00"),
                (coa_a["2100"], "0.00", "1800.00"),
            ],
        )
        # Customer pays INV-101 into Bank
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 10),
            memo="Receipt against INV-101",
            lines=[
                (coa_a["1010"], "11800.00", "0.00"),
                (coa_a["1100"], "0.00", "11800.00"),
            ],
        )
        # 2) Direct purchases (COGS) on credit: 3000 + Input GST 540 = 3540
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 12),
            memo="Vendor purchase bill",
            lines=[
                (coa_a["5010"], "3000.00", "0.00"),
                (coa_a["1200"], "540.00", "0.00"),
                (coa_a["2010"], "0.00", "3540.00"),
            ],
        )
        # 3) Rent paid in Cash: 2000; first transfer 5000 from Bank to Cash (contra)
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 14),
            memo="ATM withdrawal bank to cash",
            lines=[
                (coa_a["1000"], "5000.00", "0.00"),
                (coa_a["1010"], "0.00", "5000.00"),
            ],
        )
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 15),
            memo="Office rent paid in cash",
            lines=[
                (coa_a["5100"], "2000.00", "0.00"),
                (coa_a["1000"], "0.00", "2000.00"),
            ],
        )
        # 4) Owner drawings from Bank: 5000 (contra-equity debit)
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 18),
            memo="Owner withdrawal",
            lines=[
                (coa_a["3010"], "5000.00", "0.00"),
                (coa_a["1010"], "0.00", "5000.00"),
            ],
        )
        # 5) Posted journal that gets REVERSED in the same period -> must net to 0.00!
        rev_target_id = await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 20),
            memo="Erroneous duplicate revenue",
            lines=[
                (coa_a["1100"], "7500.00", "0.00"),
                (coa_a["4010"], "0.00", "7500.00"),
            ],
        )
        await reverse_posted_journal(
            session,
            organization_id=ORG_A,
            journal_id=rev_target_id,
            payload=JournalReversalRequest(
                reason="Reversed erroneous entry",
                reversal_date=date(2026, 11, 21),
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        # 6) Sales Credit Note in Nov: -1000 Sales, -180 Output GST, -1180 AR
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 22),
            memo="Sales credit note CN-01",
            lines=[
                (coa_a["4010"], "1000.00", "0.00"),
                (coa_a["2100"], "180.00", "0.00"),
                (coa_a["1100"], "0.00", "1180.00"),
            ],
        )
        # 7) DRAFT journal in Nov -> MUST be excluded from all statements!
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 25),
            memo="Draft unposted bonus accrual",
            lines=[
                (coa_a["5120"], "99999.00", "0.00"),
                (coa_a["1010"], "0.00", "99999.00"),
            ],
            post_immediately=False,
        )
        # 8) Other org (ORG_B) activity -> MUST NEVER leak into ORG_A!
        await _post_manual_journal(
            session,
            organization_id=ORG_B,
            entry_date=date(2026, 11, 15),
            memo="Other org revenue",
            lines=[
                (coa_b["1010"], "888888.00", "0.00"),
                (coa_b["4010"], "0.00", "888888.00"),
            ],
        )

        # ---- Check Profit & Loss (2026-11) with comparative 2026-10 ----
        # Nov Net Sales = 10000 - 1000 = 9000.00 (Oct = 4000.00)
        # Nov COGS = 3000.00 -> Gross Profit = 6000.00
        # Nov OpEx (Rent) = 2000.00 -> Operating Profit = 4000.00, Net Profit = 4000.00
        # Oct Net Profit = 3000.00 -> variance = +1000.00 (+33.33%)
        pnl = await generate_profit_and_loss_report(
            session,
            organization_id=ORG_A,
            period="2026-11",
            compare_prior_period=True,
        )
        assert pnl.total_operating_revenue == Decimal("9000.00")
        assert pnl.total_cogs == Decimal("3000.00")
        assert pnl.gross_profit == Decimal("6000.00")
        assert pnl.total_operating_expenses == Decimal("2000.00")
        assert pnl.net_profit == Decimal("4000.00")
        assert pnl.prior_total_income == Decimal("4000.00")
        assert pnl.prior_total_expenses == Decimal("1000.00")
        assert pnl.prior_net_profit == Decimal("3000.00")
        assert pnl.net_profit_variance == Decimal("1000.00")
        assert pnl.metadata.draft_journals_excluded_count == 1
        sales_line = next(i for i in pnl.revenue_items if i.account_code == "4010")
        assert sales_line.prior_amount == Decimal("4000.00")
        assert sales_line.variance_amount == Decimal("5000.00")
        assert sales_line.variance_pct == "125.00"

        # ---- Check Balance Sheet as of 2026-11-30 ----
        # Assets:
        #   Cash (1000): 5000 - 2000 = 3000.00
        #   Bank (1010): 53000 + 11800 - 5000 - 5000 = 54800.00
        #   AR (1100): 11800 - 11800 - 1180 = -1180.00 (credit balance from CN after full receipt)
        #   Input GST (1200): 540.00
        #   Total Assets = 3000 + 54800 - 1180 + 540 = 57160.00
        # Liabilities:
        #   AP (2010): 3540.00
        #   Output GST (2100): 1800 - 180 = 1620.00
        #   Total Liabilities = 5160.00
        # Equity:
        #   Owner Capital (3000): 50000.00
        #   Owner Drawings (3010): -5000.00 (contra-equity reduces equity!)
        #   FY Current Earnings (Oct 3000 + Nov 4000): 7000.00
        #   Total Equity = 50000 - 5000 + 7000 = 52000.00
        # L + E = 5160 + 52000 = 57160.00 == Total Assets!
        bs = await generate_balance_sheet_report(
            session,
            organization_id=ORG_A,
            as_of_date=date(2026, 11, 30),
        )
        assert bs.total_assets == Decimal("57160.00")
        assert bs.total_liabilities == Decimal("5160.00")
        assert bs.current_period_earnings == Decimal("7000.00")
        assert bs.prior_earnings_retained == Decimal("0.00")
        assert bs.total_equity == Decimal("52000.00")
        assert bs.total_liabilities_and_equity == Decimal("57160.00")
        assert bs.is_balanced is True
        assert bs.imbalance_amount == Decimal("0.00")

        # ---- Check Trial Balance (2026-11) Opening + Period + Closing ----
        tb = await generate_trial_balance_report(
            session,
            organization_id=ORG_A,
            period="2026-11",
        )
        assert tb.opening_balanced is True
        assert tb.period_balanced is True
        assert tb.closing_balanced is True
        assert tb.closing_imbalance_amount == Decimal("0.00")
        # Opening net Dr/Cr: Bank 53000 + Utilities 1000 vs Capital 50000 + Sales 4000
        assert tb.total_opening_debits == Decimal("54000.00")
        assert tb.total_opening_credits == Decimal("54000.00")
        bank_tb = next(r for r in tb.rows if r.account_code == "1010")
        assert bank_tb.opening_debit == Decimal("53000.00")
        assert bank_tb.period_debit == Decimal("11800.00")
        assert bank_tb.period_credit == Decimal("10000.00")
        assert bank_tb.closing_debit == Decimal("54800.00")

        # ---- Check General Ledger Running Balance on Bank (1010) in 2026-11 ----
        gl = await generate_general_ledger_report(
            session,
            organization_id=ORG_A,
            account_id=coa_a["1010"],
            period="2026-11",
        )
        assert gl.ledger.opening_balance == Decimal("53000.00")
        # Rows in Nov: +11800 (64800), -5000 (59800), -5000 (54800)
        assert [r.running_balance for r in gl.ledger.rows] == [
            Decimal("64800.00"),
            Decimal("59800.00"),
            Decimal("54800.00"),
        ]
        assert gl.closing_balance == Decimal("54800.00")

        # ---- Check Cash Flow Statement (2026-11) ----
        # Opening Cash+Bank (Oct 31) = 53000.00
        # Operating cash inflows: AR collection +11800.00
        # Operating cash outflows: Rent -2000.00 => Net Operating = +9800.00
        # Financing cash outflows: Owner Drawings -5000.00 => Net Financing = -5000.00
        # Contra Bank->Cash 5000.00 excluded cleanly from flows!
        # Net Cash Change = +4800.00 => Closing Cash+Bank = 57800.00 (Cash 3000 + Bank 54800)
        cf = await generate_cash_flow_report(
            session,
            organization_id=ORG_A,
            period="2026-11",
        )
        assert cf.opening_cash_balance == Decimal("53000.00")
        assert cf.net_cash_from_operating == Decimal("9800.00")
        assert cf.net_cash_from_investing == Decimal("0.00")
        assert cf.net_cash_from_financing == Decimal("-5000.00")
        assert cf.net_cash_change == Decimal("4800.00")
        assert cf.closing_cash_balance == Decimal("57800.00")
        assert cf.ledger_closing_cash_balance == Decimal("57800.00")
        assert cf.reconciles_to_cash_balance is True
        assert cf.internal_cash_transfers_excluded == Decimal("5000.00")
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_balance_sheet_prior_fy_retained_earnings_and_overdraft() -> None:
    """Verify FY retained earnings split and negative asset (bank overdraft) handling."""
    session = SqliteAsyncSession()
    try:
        coa_a, _ = await _seed_orgs_and_coa(session)
        # Prior Indian FY (March 2026, before April 1 FY start)
        await create_financial_period(
            session,
            organization_id=ORG_A,
            payload=FinancialPeriodCreate(
                period_code="2026-03",
                name="March 2026",
                start_date=date(2026, 3, 1),
                end_date=date(2026, 3, 31),
            ),
        )
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 3, 10),
            memo="FY25-26 sales",
            lines=[
                (coa_a["1010"], "2500.00", "0.00"),
                (coa_a["4010"], "0.00", "2500.00"),
            ],
        )
        # Current FY (Nov 2026) large rent pushes Bank negative (-1500.00 overdraft)
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 5),
            memo="Large rent causing bank overdraft",
            lines=[
                (coa_a["5100"], "4000.00", "0.00"),
                (coa_a["1010"], "0.00", "4000.00"),
            ],
        )
        bs = await generate_balance_sheet_report(
            session,
            organization_id=ORG_A,
            as_of_date=date(2026, 11, 30),
        )
        assert bs.total_assets == Decimal("-1500.00")
        assert bs.prior_earnings_retained == Decimal("2500.00")
        assert bs.current_period_earnings == Decimal("-4000.00")
        assert bs.total_equity == Decimal("-1500.00")
        assert bs.is_balanced is True
        assert bs.imbalance_amount == Decimal("0.00")
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_unclassified_accounts_surfaced_without_fabricating() -> None:
    """Custom COA accounts outside system codes appear in Unclassified disclosures."""
    session = SqliteAsyncSession()
    try:
        coa_a, _ = await _seed_orgs_and_coa(session)
        machinery = await create_account(
            session,
            organization_id=ORG_A,
            payload=AccountCreate(
                code="1500",
                name="Machinery & Equipment",
                account_type=AccountType.asset,
            ),
        )
        travel = await create_account(
            session,
            organization_id=ORG_A,
            payload=AccountCreate(
                code="5350",
                name="Custom Travel Allowance",
                account_type=AccountType.expense,
            ),
        )
        await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 8),
            memo="Purchase machinery + travel",
            lines=[
                (machinery.id, "20000.00", "0.00"),
                (travel.id, "1500.00", "0.00"),
                (coa_a["1010"], "0.00", "21500.00"),
            ],
        )
        pnl = await generate_profit_and_loss_report(
            session, organization_id=ORG_A, period="2026-11"
        )
        assert pnl.total_unclassified_expenses == Decimal("1500.00")
        assert pnl.net_profit == Decimal("-1500.00")
        assert any(u.account_code == "5350" for u in pnl.unclassified_accounts)

        bs = await generate_balance_sheet_report(
            session, organization_id=ORG_A, as_of_date=date(2026, 11, 30)
        )
        assert bs.total_unclassified_assets == Decimal("20000.00")
        assert any(u.account_code == "1500" for u in bs.unclassified_accounts)
        assert bs.is_balanced is True

        cf = await generate_cash_flow_report(session, organization_id=ORG_A, period="2026-11")
        assert cf.net_cash_from_operating == Decimal("-1500.00")
        assert cf.net_cash_unclassified == Decimal("-20000.00")
        assert any(u.account_code == "1500" for u in cf.unclassified_cash_movements)
        assert cf.net_cash_change == Decimal("-21500.00")
        assert cf.reconciles_to_cash_balance is True
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_balance_sheet_never_hides_imbalance_on_corrupted_ledger() -> None:
    """If underlying ledger rows are out of balance, Balance Sheet exposes exact imbalance."""
    session = SqliteAsyncSession()
    try:
        coa_a, _ = await _seed_orgs_and_coa(session)
        j_id = await _post_manual_journal(
            session,
            organization_id=ORG_A,
            entry_date=date(2026, 11, 5),
            memo="Balanced base entry",
            lines=[
                (coa_a["1010"], "1000.00", "0.00"),
                (coa_a["3000"], "0.00", "1000.00"),
            ],
        )
        # Simulate corrupted one-sided ledger row in DB
        await session.execute(
            sa.insert(ledger_entries_table).values(
                id=uuid4(),
                organization_id=ORG_A,
                journal_id=j_id,
                line_no=99,
                entry_date=date(2026, 11, 5),
                period="2026-11",
                account_id=coa_a["1010"],
                account_code="1010",
                party_id=None,
                currency="INR",
                debit=Decimal("250.00"),
                credit=Decimal("0.00"),
                source_type="manual",
                source_id=uuid4(),
                memo="Corrupted row",
                created_at=datetime(2026, 11, 5, 10, 0, tzinfo=UTC),
            )
        )
        bs = await generate_balance_sheet_report(
            session, organization_id=ORG_A, as_of_date=date(2026, 11, 30)
        )
        assert bs.is_balanced is False
        assert bs.imbalance_amount == Decimal("250.00")
        assert any("OUT OF BALANCE ALERT" in d for d in bs.disclosures)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_gst_summary_report_and_empty_ranges() -> None:
    """Verify GST Summary includes active posted docs, subtracts CNs, excludes drafts/personal."""
    session = SqliteAsyncSession()
    try:
        coa_a, _ = await _seed_orgs_and_coa(session)

        # Posted sales invoice: 10000 + 900 CGST + 900 SGST = 11800
        s_inv = await create_accounting_invoice(
            session,
            organization_id=ORG_A,
            payload=AccountingInvoiceCreate(
                direction="sales",
                document_kind=InvoiceDocumentKind.invoice,
                invoice_number="INV-2026-001",
                invoice_date=date(2026, 11, 5),
                party=PartyInfo(
                    name="Alpha Retail", gstin=_gstin("29AABCA1234F1Z"), state_code="29"
                ),
                lines=[
                    AccountingInvoiceLineInput(
                        description="Consulting",
                        unit_price=Decimal("10000.00"),
                        taxable_value=Decimal("10000.00"),
                        gst_rate=Decimal("18"),
                        cgst=Decimal("900.00"),
                        sgst=Decimal("900.00"),
                    )
                ],
                taxable_total=Decimal("10000.00"),
                cgst_total=Decimal("900.00"),
                sgst_total=Decimal("900.00"),
                grand_total=Decimal("11800.00"),
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await approve_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=s_inv.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await post_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=s_inv.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

        # Posted sales credit note: 2000 + 180 CGST + 180 SGST = 2360
        s_cn = await create_accounting_invoice(
            session,
            organization_id=ORG_A,
            payload=AccountingInvoiceCreate(
                direction="sales",
                document_kind=InvoiceDocumentKind.credit_note,
                invoice_number="CN-2026-001",
                invoice_date=date(2026, 11, 10),
                party=PartyInfo(
                    name="Alpha Retail", gstin=_gstin("29AABCA1234F1Z"), state_code="29"
                ),
                lines=[
                    AccountingInvoiceLineInput(
                        description="Rebate",
                        unit_price=Decimal("2000.00"),
                        taxable_value=Decimal("2000.00"),
                        gst_rate=Decimal("18"),
                        cgst=Decimal("180.00"),
                        sgst=Decimal("180.00"),
                    )
                ],
                taxable_total=Decimal("2000.00"),
                cgst_total=Decimal("180.00"),
                sgst_total=Decimal("180.00"),
                grand_total=Decimal("2360.00"),
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await approve_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=s_cn.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await post_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=s_cn.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

        # Unposted draft sales invoice -> excluded and counted
        await create_accounting_invoice(
            session,
            organization_id=ORG_A,
            payload=AccountingInvoiceCreate(
                direction="sales",
                document_kind=InvoiceDocumentKind.invoice,
                invoice_number="INV-DRAFT-99",
                invoice_date=date(2026, 11, 12),
                party=PartyInfo(name="Beta Corp"),
                lines=[],
                taxable_total=Decimal("50000.00"),
                cgst_total=Decimal("4500.00"),
                sgst_total=Decimal("4500.00"),
                grand_total=Decimal("59000.00"),
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

        # Posted business expense with IGST 360 (taxable 2000)
        bus_exp = await create_accounting_expense(
            session,
            organization_id=ORG_A,
            payload=ExpenseCreate(
                vendor_name="Cloud Host India",
                expense_date=date(2026, 11, 14),
                expense_account_id=coa_a["5110"],
                payment_account_id=coa_a["1010"],
                taxable_amount=Decimal("2000.00"),
                igst_amount=Decimal("360.00"),
                total_amount=Decimal("2360.00"),
                expense_classification=ExpenseClassification.business,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await approve_accounting_expense(
            session,
            organization_id=ORG_A,
            expense_id=bus_exp.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await post_accounting_expense(
            session,
            organization_id=ORG_A,
            expense_id=bus_exp.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

        # Posted personal/non-business expense -> excluded from ITC
        per_exp = await create_accounting_expense(
            session,
            organization_id=ORG_A,
            payload=ExpenseCreate(
                vendor_name="Personal Dining",
                expense_date=date(2026, 11, 16),
                expense_account_id=coa_a["3010"],
                payment_account_id=coa_a["1010"],
                taxable_amount=Decimal("1000.00"),
                cgst_amount=Decimal("90.00"),
                sgst_amount=Decimal("90.00"),
                total_amount=Decimal("1180.00"),
                expense_classification=ExpenseClassification.personal,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await approve_accounting_expense(
            session,
            organization_id=ORG_A,
            expense_id=per_exp.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await post_accounting_expense(
            session,
            organization_id=ORG_A,
            expense_id=per_exp.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

        gst = await generate_gst_summary_report(session, organization_id=ORG_A, period="2026-11")
        assert gst.net_outward_taxable_sales == Decimal("8000.00")
        assert gst.output_cgst == Decimal("720.00")
        assert gst.output_sgst == Decimal("720.00")
        assert gst.total_output_gst == Decimal("1440.00")
        assert gst.net_taxable_purchases == Decimal("2000.00")
        assert gst.input_igst == Decimal("360.00")
        assert gst.eligible_itc_total == Decimal("360.00")
        assert gst.net_gst_position == Decimal("1080.00")
        assert gst.draft_or_unposted_invoice_count == 1
        assert gst.non_business_expense_excluded_count == 1
        assert "Not a statutory GST return" in gst.disclaimer

        # Empty period check (2026-12) returns clean zeros across all reports
        empty_pnl = await generate_profit_and_loss_report(
            session, organization_id=ORG_A, period="2026-12"
        )
        assert empty_pnl.net_profit == Decimal("0.00")
        empty_tb = await generate_trial_balance_report(
            session, organization_id=ORG_A, period="2026-12"
        )
        assert empty_tb.closing_balanced is True
        empty_cf = await generate_cash_flow_report(session, organization_id=ORG_A, period="2026-12")
        assert empty_cf.reconciles_to_cash_balance is True
        empty_gst = await generate_gst_summary_report(
            session, organization_id=ORG_A, period="2026-12"
        )
        assert empty_gst.net_gst_position == Decimal("0.00")

        with pytest.raises(BadRequestError):
            await generate_profit_and_loss_report(
                session,
                organization_id=ORG_A,
                start_date=date(2026, 11, 30),
                end_date=date(2026, 11, 1),
            )
    finally:
        await session.close()


def test_reports_http_endpoints_auth_and_tenant_isolation() -> None:
    """Verify HTTP endpoints work cleanly and block cross-tenant access for client users."""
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
        # Seed orgs + accounts inside event loop via client portal portal helper
        import asyncio

        asyncio.run(_seed_orgs_and_coa(session))

        headers_client_a = {
            "X-Dev-User-Id": str(CLIENT_A),
            "X-Dev-Org-Id": str(ORG_A),
            "X-Dev-Role": "client",
        }
        for path in (
            "/api/v1/bookkeeping/reports/profit-and-loss?period=2026-11",
            "/api/v1/bookkeeping/reports/balance-sheet?period=2026-11",
            "/api/v1/bookkeeping/reports/trial-balance?period=2026-11",
            "/api/v1/bookkeeping/reports/cash-flow?period=2026-11",
            "/api/v1/bookkeeping/reports/general-ledger?period=2026-11",
            "/api/v1/bookkeeping/reports/gst-summary?period=2026-11",
        ):
            res = client.get(path, headers=headers_client_a)
            assert res.status_code == 200, res.text

            forbidden_res = client.get(f"{path}&organization_id={ORG_B}", headers=headers_client_a)
            assert forbidden_res.status_code == 403
