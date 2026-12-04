"""Deterministic Phase 8 financial statement and report calculation services."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError
from backend.db.bookkeeping.accounting import get_general_ledger, get_trial_balance
from backend.db.bookkeeping.reports import (
    fetch_bank_gl_account_ids,
    fetch_gst_records_for_range,
    fetch_org_accounts_map,
    fetch_organization_report_context,
    fetch_posted_account_aggregates,
    fetch_posted_journal_lines_for_cash_flow,
)
from backend.db.bookkeeping.tables import as_decimal
from backend.rules.bookkeeping.accounting_rules import (
    compute_normal_balance_signed,
    default_month_bounds,
    derive_period_from_date,
    quantize_money,
)
from backend.schemas.accounting import AccountType, GeneralLedgerOut
from backend.schemas.reports import (
    BalanceSheetReportOut,
    CashFlowItemOut,
    CashFlowStatementOut,
    ExtendedTrialBalanceReportOut,
    ExtendedTrialBalanceRowOut,
    GeneralLedgerReportOut,
    GstPartySummaryOut,
    GstSummaryReportOut,
    ProfitAndLossReportOut,
    ReportBasisMetadata,
    StatementLineItemOut,
    UnclassifiedAccountDisclosure,
)

_ZERO = Decimal("0.00")
_MAX_REPORT_RANGE_DAYS = 3660
_MAX_GL_EXPORT_ROWS = 5000

_OPERATING_REVENUE_CODES = frozenset({"4010"})
_OTHER_INCOME_CODES = frozenset({"4900"})
_COGS_CODES = frozenset({"5010"})
_OPERATING_EXPENSE_CODES = frozenset({"5100", "5110", "5120", "5200"})
_OTHER_EXPENSE_CODES = frozenset({"5900", "5910"})
_CASH_BANK_CODES = frozenset({"1000", "1010"})
_CURRENT_ASSET_CODES = frozenset({"1000", "1010", "1100", "1200"})
_CURRENT_LIABILITY_CODES = frozenset({"2010", "2100"})
_EQUITY_CODES = frozenset({"3000", "3010"})


def _resolve_report_date_range(
    *,
    period: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[date, date, str | None]:
    """Validate and resolve inclusive (start_date, end_date, effective_period)."""
    if (start_date is None) != (end_date is None):
        raise BadRequestError(
            "Both start_date and end_date must be provided together for a custom range."
        )
    if start_date is not None and end_date is not None:
        if start_date > end_date:
            raise BadRequestError("start_date must be on or before end_date.")
        if (end_date - start_date).days > _MAX_REPORT_RANGE_DAYS:
            raise BadRequestError(
                f"Date range cannot exceed {_MAX_REPORT_RANGE_DAYS} days for reporting."
            )
        return start_date, end_date, period

    if period is not None:
        p_start, p_end = default_month_bounds(period)
        return p_start, p_end, period

    today_period = derive_period_from_date(date.today())
    d_start, d_end = default_month_bounds(today_period)
    return d_start, d_end, today_period


def _resolve_as_of_date(
    *,
    period: str | None = None,
    as_of_date: date | None = None,
) -> tuple[date, str | None]:
    if as_of_date is not None:
        return as_of_date, period
    if period is not None:
        _, p_end = default_month_bounds(period)
        return p_end, period
    return date.today(), derive_period_from_date(date.today())


def _resolve_comparative_range(
    *,
    start_date: date,
    end_date: date,
    period: str | None,
) -> tuple[date, date]:
    if period is not None and (start_date, end_date) == default_month_bounds(period):
        prev_month_last = start_date - timedelta(days=1)
        return default_month_bounds(derive_period_from_date(prev_month_last))
    span_days = (end_date - start_date).days + 1
    prior_end = start_date - timedelta(days=1)
    prior_start = prior_end - timedelta(days=span_days - 1)
    return prior_start, prior_end


def _indian_fy_start(as_of_date: date) -> date:
    if as_of_date.month >= 4:
        return date(as_of_date.year, 4, 1)
    return date(as_of_date.year - 1, 4, 1)


def _lineage_codes(
    account_id: UUID,
    account_code: str,
    accounts_map: dict[UUID, dict[str, Any]],
) -> list[str]:
    """Return [account_code, parent_code, ...] safely without following cycles."""
    codes = [account_code]
    visited: set[UUID] = {account_id}
    cursor = accounts_map.get(account_id, {}).get("parent_id")
    while cursor is not None and cursor not in visited:
        visited.add(cursor)
        parent = accounts_map.get(cursor)
        if parent is None:
            break
        codes.append(str(parent["code"]))
        cursor = parent.get("parent_id")
    return codes


def _classify_pnl_account(
    row: dict[str, Any],
    accounts_map: dict[UUID, dict[str, Any]],
) -> tuple[str, str | None]:
    codes = _lineage_codes(row["account_id"], row["account_code"], accounts_map)
    acct_type: AccountType = row["account_type"]
    if acct_type == AccountType.income:
        for code in codes:
            if code in _OPERATING_REVENUE_CODES:
                return "operating_revenue", None
            if code in _OTHER_INCOME_CODES:
                return "other_income", None
        return (
            "unclassified_income",
            "Custom income account is not mapped under Operating Revenue (4010) "
            "or Other Income (4900).",
        )
    if acct_type == AccountType.expense:
        for code in codes:
            if code in _COGS_CODES:
                return "cogs", None
            if code in _OPERATING_EXPENSE_CODES:
                return "operating_expense", None
            if code in _OTHER_EXPENSE_CODES:
                return "other_expense", None
        return (
            "unclassified_expense",
            "Custom expense account is not mapped under COGS (5010), "
            "Operating Expenses (5100-5200), or Other Expenses (5900-5910).",
        )
    return "non_pnl", None


def _classify_balance_sheet_account(
    row: dict[str, Any],
    accounts_map: dict[UUID, dict[str, Any]],
    bank_gl_account_ids: set[UUID],
) -> tuple[str, str | None]:
    codes = _lineage_codes(row["account_id"], row["account_code"], accounts_map)
    acct_type: AccountType = row["account_type"]
    if acct_type == AccountType.asset:
        if row["account_id"] in bank_gl_account_ids or any(
            code in _CURRENT_ASSET_CODES for code in codes
        ):
            return "current_asset", None
        return (
            "unclassified_asset",
            "Asset account lacks Current vs Non-Current COA classification metadata.",
        )
    if acct_type == AccountType.liability:
        if any(code in _CURRENT_LIABILITY_CODES for code in codes):
            return "current_liability", None
        return (
            "unclassified_liability",
            "Liability account lacks Current vs Non-Current COA classification metadata.",
        )
    if acct_type == AccountType.equity:
        return "equity", None
    return "non_bs", None


def _signed_account_balance(row: dict[str, Any]) -> Decimal:
    return compute_normal_balance_signed(
        normal_balance=row["normal_balance"],
        debit_total=row["total_debit"],
        credit_total=row["total_credit"],
    )


def _compute_variance_pct(*, current: Decimal, prior: Decimal) -> str | None:
    if prior == _ZERO:
        return None
    pct = quantize_money(((current - prior) * Decimal("100")) / abs(prior))
    return f"{pct:.2f}"


def _build_metadata(
    *,
    organization_id: UUID,
    ctx: dict[str, Any],
    currency: str,
    period: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    as_of_date: date | None = None,
) -> ReportBasisMetadata:
    return ReportBasisMetadata(
        organization_id=organization_id,
        organization_name=ctx["organization_name"],
        organization_gstin=ctx["organization_gstin"],
        currency=currency,
        period=period,
        period_status=ctx["period_status"],
        start_date=start_date,
        end_date=end_date,
        as_of_date=as_of_date,
        generated_at=datetime.now(UTC),
        posted_only=True,
        draft_journals_excluded_count=ctx["draft_journals_excluded_count"],
        reconciliation_completed_count=ctx["reconciliation_completed_count"],
    )


async def generate_profit_and_loss_report(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
    period: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    compare_prior_period: bool = False,
) -> ProfitAndLossReportOut:
    """Compute Profit & Loss Statement strictly from posted ledger entries."""
    eff_start, eff_end, eff_period = _resolve_report_date_range(
        period=period, start_date=start_date, end_date=end_date
    )
    ctx = await fetch_organization_report_context(
        session,
        organization_id=organization_id,
        period=eff_period,
        currency=currency,
        start_date=eff_start,
        end_date=eff_end,
    )
    accounts_map = await fetch_org_accounts_map(
        session, organization_id=organization_id, currency=currency
    )
    current_rows = await fetch_posted_account_aggregates(
        session,
        organization_id=organization_id,
        currency=currency,
        start_date=eff_start,
        end_date=eff_end,
    )

    compare_start: date | None = None
    compare_end: date | None = None
    prior_by_account: dict[UUID, dict[str, Any]] = {}
    if compare_prior_period:
        compare_start, compare_end = _resolve_comparative_range(
            start_date=eff_start, end_date=eff_end, period=eff_period
        )
        prior_rows = await fetch_posted_account_aggregates(
            session,
            organization_id=organization_id,
            currency=currency,
            start_date=compare_start,
            end_date=compare_end,
        )
        prior_by_account = {
            r["account_id"]: r
            for r in prior_rows
            if r["account_type"] in (AccountType.income, AccountType.expense)
        }

    current_by_account: dict[UUID, dict[str, Any]] = {
        r["account_id"]: r
        for r in current_rows
        if r["account_type"] in (AccountType.income, AccountType.expense)
    }

    all_ids = list(
        sorted(
            set(current_by_account.keys()) | set(prior_by_account.keys()),
            key=lambda aid: (
                accounts_map.get(aid, {}).get("code", ""),
                str(aid),
            ),
        )
    )

    buckets: dict[str, list[StatementLineItemOut]] = defaultdict(list)
    unclassified: list[UnclassifiedAccountDisclosure] = []

    for account_id in all_ids:
        cur_row = current_by_account.get(account_id)
        prv_row = prior_by_account.get(account_id)
        ref_row = cur_row or prv_row
        assert ref_row is not None

        cur_amt = _signed_account_balance(cur_row) if cur_row is not None else _ZERO
        prv_amt = _signed_account_balance(prv_row) if prv_row is not None else _ZERO
        if cur_amt == _ZERO and (not compare_prior_period or prv_amt == _ZERO):
            continue

        classification, reason = _classify_pnl_account(ref_row, accounts_map)
        variance_amt = quantize_money(cur_amt - prv_amt) if compare_prior_period else None
        variance_pct = (
            _compute_variance_pct(current=cur_amt, prior=prv_amt) if compare_prior_period else None
        )
        item = StatementLineItemOut(
            account_id=account_id,
            account_code=ref_row["account_code"],
            account_name=ref_row["account_name"],
            account_type=ref_row["account_type"],
            normal_balance=ref_row["normal_balance"],
            classification=classification,
            amount=cur_amt,
            prior_amount=prv_amt if compare_prior_period else None,
            variance_amount=variance_amt,
            variance_pct=variance_pct,
        )
        buckets[classification].append(item)
        if reason is not None:
            unclassified.append(
                UnclassifiedAccountDisclosure(
                    account_id=account_id,
                    account_code=ref_row["account_code"],
                    account_name=ref_row["account_name"],
                    account_type=ref_row["account_type"],
                    amount=cur_amt,
                    reason=reason,
                )
            )

    def _sum_items(items: list[StatementLineItemOut]) -> Decimal:
        return quantize_money(sum((i.amount for i in items), _ZERO))

    def _sum_prior(items: list[StatementLineItemOut]) -> Decimal:
        return quantize_money(sum((i.prior_amount or _ZERO for i in items), _ZERO))

    total_operating_revenue = _sum_items(buckets["operating_revenue"])
    total_cogs = _sum_items(buckets["cogs"])
    gross_profit = quantize_money(total_operating_revenue - total_cogs)
    total_operating_expenses = _sum_items(buckets["operating_expense"])
    operating_profit = quantize_money(gross_profit - total_operating_expenses)
    total_other_income = _sum_items(buckets["other_income"])
    total_other_expenses = _sum_items(buckets["other_expense"])
    total_unclassified_income = _sum_items(buckets["unclassified_income"])
    total_unclassified_expenses = _sum_items(buckets["unclassified_expense"])

    total_income = quantize_money(
        total_operating_revenue + total_other_income + total_unclassified_income
    )
    total_expenses = quantize_money(
        total_cogs + total_operating_expenses + total_other_expenses + total_unclassified_expenses
    )
    net_profit = quantize_money(total_income - total_expenses)

    prior_total_income: Decimal | None = None
    prior_total_expenses: Decimal | None = None
    prior_net_profit: Decimal | None = None
    net_profit_variance: Decimal | None = None
    if compare_prior_period:
        prior_total_income = quantize_money(
            _sum_prior(buckets["operating_revenue"])
            + _sum_prior(buckets["other_income"])
            + _sum_prior(buckets["unclassified_income"])
        )
        prior_total_expenses = quantize_money(
            _sum_prior(buckets["cogs"])
            + _sum_prior(buckets["operating_expense"])
            + _sum_prior(buckets["other_expense"])
            + _sum_prior(buckets["unclassified_expense"])
        )
        prior_net_profit = quantize_money(prior_total_income - prior_total_expenses)
        net_profit_variance = quantize_money(net_profit - prior_net_profit)

    disclosures = [
        "Computed strictly from posted and reversed-settled journals; draft journals are excluded."
    ]
    if ctx["draft_journals_excluded_count"] > 0:
        disclosures.append(
            f"{ctx['draft_journals_excluded_count']} draft journal(s) in range were excluded."
        )
    if unclassified:
        disclosures.append(
            f"{len(unclassified)} custom income/expense account(s) are included in "
            "Net Profit under Unclassified sections."
        )

    return ProfitAndLossReportOut(
        metadata=_build_metadata(
            organization_id=organization_id,
            ctx=ctx,
            currency=currency,
            period=eff_period,
            start_date=eff_start,
            end_date=eff_end,
        ),
        comparative_enabled=compare_prior_period,
        compare_start_date=compare_start,
        compare_end_date=compare_end,
        revenue_items=buckets["operating_revenue"],
        cogs_items=buckets["cogs"],
        operating_expense_items=buckets["operating_expense"],
        other_income_items=buckets["other_income"],
        other_expense_items=buckets["other_expense"],
        unclassified_income_items=buckets["unclassified_income"],
        unclassified_expense_items=buckets["unclassified_expense"],
        total_operating_revenue=total_operating_revenue,
        total_cogs=total_cogs,
        gross_profit=gross_profit,
        total_operating_expenses=total_operating_expenses,
        operating_profit=operating_profit,
        total_other_income=total_other_income,
        total_other_expenses=total_other_expenses,
        total_unclassified_income=total_unclassified_income,
        total_unclassified_expenses=total_unclassified_expenses,
        total_income=total_income,
        total_expenses=total_expenses,
        net_profit=net_profit,
        prior_total_income=prior_total_income,
        prior_total_expenses=prior_total_expenses,
        prior_net_profit=prior_net_profit,
        net_profit_variance=net_profit_variance,
        unclassified_accounts=unclassified,
        disclosures=disclosures,
    )


async def generate_balance_sheet_report(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
    period: str | None = None,
    as_of_date: date | None = None,
) -> BalanceSheetReportOut:
    """Compute cumulative Balance Sheet as of date from posted ledger entries."""
    eff_as_of, eff_period = _resolve_as_of_date(period=period, as_of_date=as_of_date)
    fy_start = _indian_fy_start(eff_as_of)

    ctx = await fetch_organization_report_context(
        session,
        organization_id=organization_id,
        period=eff_period,
        currency=currency,
        start_date=None,
        end_date=eff_as_of,
    )
    accounts_map = await fetch_org_accounts_map(
        session, organization_id=organization_id, currency=currency
    )
    bank_gl_ids = await fetch_bank_gl_account_ids(
        session, organization_id=organization_id, currency=currency
    )
    cumulative_rows = await fetch_posted_account_aggregates(
        session,
        organization_id=organization_id,
        currency=currency,
        end_date=eff_as_of,
    )
    prior_fy_rows = await fetch_posted_account_aggregates(
        session,
        organization_id=organization_id,
        currency=currency,
        end_date=fy_start,
        end_date_exclusive=True,
    )

    buckets: dict[str, list[StatementLineItemOut]] = defaultdict(list)
    unclassified: list[UnclassifiedAccountDisclosure] = []

    cumulative_income_net = _ZERO
    cumulative_expense_net = _ZERO
    for row in cumulative_rows:
        bal = _signed_account_balance(row)
        if row["account_type"] == AccountType.income:
            cumulative_income_net = quantize_money(cumulative_income_net + bal)
            continue
        if row["account_type"] == AccountType.expense:
            cumulative_expense_net = quantize_money(cumulative_expense_net + bal)
            continue
        if bal == _ZERO:
            continue

        classification, reason = _classify_balance_sheet_account(row, accounts_map, bank_gl_ids)
        buckets[classification].append(
            StatementLineItemOut(
                account_id=row["account_id"],
                account_code=row["account_code"],
                account_name=row["account_name"],
                account_type=row["account_type"],
                normal_balance=row["normal_balance"],
                classification=classification,
                amount=bal,
            )
        )
        if reason is not None:
            unclassified.append(
                UnclassifiedAccountDisclosure(
                    account_id=row["account_id"],
                    account_code=row["account_code"],
                    account_name=row["account_name"],
                    account_type=row["account_type"],
                    amount=bal,
                    reason=reason,
                )
            )

    prior_fy_income = _ZERO
    prior_fy_expense = _ZERO
    for row in prior_fy_rows:
        bal = _signed_account_balance(row)
        if row["account_type"] == AccountType.income:
            prior_fy_income = quantize_money(prior_fy_income + bal)
        elif row["account_type"] == AccountType.expense:
            prior_fy_expense = quantize_money(prior_fy_expense + bal)

    prior_earnings_retained = quantize_money(prior_fy_income - prior_fy_expense)
    cumulative_unclosed_earnings = quantize_money(cumulative_income_net - cumulative_expense_net)
    current_period_earnings = quantize_money(cumulative_unclosed_earnings - prior_earnings_retained)

    def _sum_items(items: list[StatementLineItemOut]) -> Decimal:
        return quantize_money(sum((i.amount for i in items), _ZERO))

    total_current_assets = _sum_items(buckets["current_asset"])
    total_non_current_assets = _sum_items(buckets["non_current_asset"])
    total_unclassified_assets = _sum_items(buckets["unclassified_asset"])
    total_assets = quantize_money(
        total_current_assets + total_non_current_assets + total_unclassified_assets
    )

    total_current_liabilities = _sum_items(buckets["current_liability"])
    total_non_current_liabilities = _sum_items(buckets["non_current_liability"])
    total_unclassified_liabilities = _sum_items(buckets["unclassified_liability"])
    total_liabilities = quantize_money(
        total_current_liabilities + total_non_current_liabilities + total_unclassified_liabilities
    )

    equity_accounts_total = _sum_items(buckets["equity"])
    total_equity = quantize_money(
        equity_accounts_total + prior_earnings_retained + current_period_earnings
    )
    total_liabilities_and_equity = quantize_money(total_liabilities + total_equity)
    imbalance_amount = quantize_money(total_assets - total_liabilities_and_equity)
    is_balanced = imbalance_amount == _ZERO

    disclosures = [
        f"Cumulative statement as of {eff_as_of.isoformat()} "
        f"(Indian FY start {fy_start.isoformat()}).",
        "Posted and reversed-settled journals included; draft journals excluded.",
    ]
    if not is_balanced:
        disclosures.append(
            f"OUT OF BALANCE ALERT: Assets exceed Liabilities + Equity by {imbalance_amount:.2f}."
        )
    if unclassified:
        disclosures.append(
            f"{len(unclassified)} balance-sheet account(s) lack Current vs Non-Current COA tagging."
        )

    return BalanceSheetReportOut(
        metadata=_build_metadata(
            organization_id=organization_id,
            ctx=ctx,
            currency=currency,
            period=eff_period,
            as_of_date=eff_as_of,
        ),
        current_assets=buckets["current_asset"],
        non_current_assets=buckets["non_current_asset"],
        unclassified_assets=buckets["unclassified_asset"],
        total_current_assets=total_current_assets,
        total_non_current_assets=total_non_current_assets,
        total_unclassified_assets=total_unclassified_assets,
        total_assets=total_assets,
        current_liabilities=buckets["current_liability"],
        non_current_liabilities=buckets["non_current_liability"],
        unclassified_liabilities=buckets["unclassified_liability"],
        total_current_liabilities=total_current_liabilities,
        total_non_current_liabilities=total_non_current_liabilities,
        total_unclassified_liabilities=total_unclassified_liabilities,
        total_liabilities=total_liabilities,
        equity_items=buckets["equity"],
        prior_earnings_retained=prior_earnings_retained,
        current_period_earnings=current_period_earnings,
        total_equity=total_equity,
        total_liabilities_and_equity=total_liabilities_and_equity,
        is_balanced=is_balanced,
        imbalance_amount=imbalance_amount,
        unclassified_accounts=unclassified,
        disclosures=disclosures,
    )


async def generate_trial_balance_report(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
    period: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    include_zero_balance: bool = False,
) -> ExtendedTrialBalanceReportOut:
    """Compute Opening / Period Activity / Closing Trial Balance reusing get_trial_balance."""
    eff_start, eff_end, eff_period = _resolve_report_date_range(
        period=period, start_date=start_date, end_date=end_date
    )
    opening_cutoff = eff_start - timedelta(days=1)

    ctx = await fetch_organization_report_context(
        session,
        organization_id=organization_id,
        period=eff_period,
        currency=currency,
        start_date=eff_start,
        end_date=eff_end,
    )
    opening_tb = await get_trial_balance(
        session,
        organization_id=organization_id,
        currency=currency,
        as_of_date=opening_cutoff,
        include_zero_balance=True,
    )
    closing_tb = await get_trial_balance(
        session,
        organization_id=organization_id,
        currency=currency,
        as_of_date=eff_end,
        include_zero_balance=True,
    )

    opening_by_id = {row.account_id: row for row in opening_tb.rows}
    rows: list[ExtendedTrialBalanceRowOut] = []
    tot_op_dr = _ZERO
    tot_op_cr = _ZERO
    tot_per_dr = _ZERO
    tot_per_cr = _ZERO
    tot_cl_dr = _ZERO
    tot_cl_cr = _ZERO

    for cl in closing_tb.rows:
        op = opening_by_id.get(cl.account_id)
        op_tot_dr = op.total_debit if op else _ZERO
        op_tot_cr = op.total_credit if op else _ZERO
        op_net_dr = op.net_debit if op else _ZERO
        op_net_cr = op.net_credit if op else _ZERO

        per_dr = quantize_money(cl.total_debit - op_tot_dr)
        per_cr = quantize_money(cl.total_credit - op_tot_cr)
        cl_net_dr = cl.net_debit
        cl_net_cr = cl.net_credit

        has_activity = any(
            amt != _ZERO for amt in (op_net_dr, op_net_cr, per_dr, per_cr, cl_net_dr, cl_net_cr)
        )
        if not include_zero_balance and not has_activity:
            continue

        tot_op_dr = quantize_money(tot_op_dr + op_net_dr)
        tot_op_cr = quantize_money(tot_op_cr + op_net_cr)
        tot_per_dr = quantize_money(tot_per_dr + per_dr)
        tot_per_cr = quantize_money(tot_per_cr + per_cr)
        tot_cl_dr = quantize_money(tot_cl_dr + cl_net_dr)
        tot_cl_cr = quantize_money(tot_cl_cr + cl_net_cr)

        rows.append(
            ExtendedTrialBalanceRowOut(
                account_id=cl.account_id,
                account_code=cl.account_code,
                account_name=cl.account_name,
                account_type=cl.account_type,
                normal_balance=cl.normal_balance,
                currency=cl.currency,
                opening_debit=op_net_dr,
                opening_credit=op_net_cr,
                period_debit=per_dr,
                period_credit=per_cr,
                closing_debit=cl_net_dr,
                closing_credit=cl_net_cr,
            )
        )

    closing_imbalance = quantize_money(tot_cl_dr - tot_cl_cr)
    return ExtendedTrialBalanceReportOut(
        metadata=_build_metadata(
            organization_id=organization_id,
            ctx=ctx,
            currency=currency,
            period=eff_period,
            start_date=eff_start,
            end_date=eff_end,
            as_of_date=eff_end,
        ),
        rows=rows,
        total_opening_debits=tot_op_dr,
        total_opening_credits=tot_op_cr,
        total_period_debits=tot_per_dr,
        total_period_credits=tot_per_cr,
        total_closing_debits=tot_cl_dr,
        total_closing_credits=tot_cl_cr,
        opening_balanced=(tot_op_dr == tot_op_cr),
        period_balanced=(tot_per_dr == tot_per_cr),
        closing_balanced=(closing_imbalance == _ZERO),
        closing_imbalance_amount=closing_imbalance,
    )


def _classify_cash_flow_counterparty(
    *,
    account_id: UUID,
    account_code: str,
    account_type: AccountType,
    accounts_map: dict[UUID, dict[str, Any]],
) -> tuple[str, str | None]:
    codes = _lineage_codes(account_id, account_code, accounts_map)
    if account_type in (AccountType.income, AccountType.expense):
        return "operating", None
    if account_type == AccountType.asset:
        if any(code in _CURRENT_ASSET_CODES for code in codes):
            return "operating", None
        return (
            "unclassified",
            "Asset account is not mapped as Cash/Bank or working-capital receivable/tax asset.",
        )
    if account_type == AccountType.liability:
        if any(code in _CURRENT_LIABILITY_CODES for code in codes):
            return "operating", None
        return (
            "unclassified",
            "Liability account is not mapped as working-capital payable/GST vs long-term debt.",
        )
    if account_type == AccountType.equity or any(code in _EQUITY_CODES for code in codes):
        return "financing", None
    return "unclassified", "Account type lacks Cash Flow classification metadata."


async def generate_cash_flow_report(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
    period: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> CashFlowStatementOut:
    """Compute Cash Flow Statement from posted cash/bank journal counterparty movements."""
    eff_start, eff_end, eff_period = _resolve_report_date_range(
        period=period, start_date=start_date, end_date=end_date
    )
    ctx = await fetch_organization_report_context(
        session,
        organization_id=organization_id,
        period=eff_period,
        currency=currency,
        start_date=eff_start,
        end_date=eff_end,
    )
    accounts_map = await fetch_org_accounts_map(
        session, organization_id=organization_id, currency=currency
    )
    bank_gl_ids = await fetch_bank_gl_account_ids(
        session, organization_id=organization_id, currency=currency
    )

    cash_account_ids: set[UUID] = set(bank_gl_ids)
    for acct_id, acct in accounts_map.items():
        codes = _lineage_codes(acct_id, str(acct["code"]), accounts_map)
        if any(c in _CASH_BANK_CODES for c in codes):
            cash_account_ids.add(acct_id)

    cash_account_codes = sorted(
        str(accounts_map[aid]["code"]) for aid in cash_account_ids if aid in accounts_map
    )

    opening_agg = await fetch_posted_account_aggregates(
        session,
        organization_id=organization_id,
        currency=currency,
        end_date=eff_start,
        end_date_exclusive=True,
    )
    closing_agg = await fetch_posted_account_aggregates(
        session,
        organization_id=organization_id,
        currency=currency,
        end_date=eff_end,
    )
    opening_cash = quantize_money(
        sum(
            (
                r["total_debit"] - r["total_credit"]
                for r in opening_agg
                if r["account_id"] in cash_account_ids
            ),
            _ZERO,
        )
    )
    ledger_closing_cash = quantize_money(
        sum(
            (
                r["total_debit"] - r["total_credit"]
                for r in closing_agg
                if r["account_id"] in cash_account_ids
            ),
            _ZERO,
        )
    )

    period_lines = await fetch_posted_journal_lines_for_cash_flow(
        session,
        organization_id=organization_id,
        currency=currency,
        start_date=eff_start,
        end_date=eff_end,
    )

    lines_by_journal: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for line in period_lines:
        lines_by_journal[line["journal_id"]].append(line)

    buckets: dict[tuple[str, UUID], Decimal] = defaultdict(lambda: _ZERO)
    account_meta: dict[UUID, dict[str, Any]] = {}
    notes_by_account: dict[tuple[str, UUID], str] = {}
    internal_transfers = _ZERO

    for journal_lines in lines_by_journal.values():
        cash_lines = [ln for ln in journal_lines if ln["account_id"] in cash_account_ids]
        if not cash_lines:
            continue
        non_cash_lines = [ln for ln in journal_lines if ln["account_id"] not in cash_account_ids]
        net_cash_delta = quantize_money(
            sum((ln["debit"] - ln["credit"] for ln in cash_lines), _ZERO)
        )
        if not non_cash_lines:
            # Pure cash-to-cash transfer (e.g. Cash deposited to Bank)
            gross_move = quantize_money(sum((ln["debit"] for ln in cash_lines), _ZERO))
            internal_transfers = quantize_money(internal_transfers + gross_move)
            continue

        if net_cash_delta == _ZERO:
            continue

        # Attribute net cash delta to each non-cash counterpart line.
        # In a balanced journal: sum(cash_delta) + sum(non_cash_delta) == 0,
        # hence sum(cash_delta) == sum(non_cash_credit - non_cash_debit)!
        non_cash_impacts: list[tuple[dict[str, Any], Decimal]] = [
            (ln, quantize_money(ln["credit"] - ln["debit"])) for ln in non_cash_lines
        ]
        total_counterparty_impact = quantize_money(sum((amt for _, amt in non_cash_impacts), _ZERO))

        if total_counterparty_impact == net_cash_delta:
            for ln, impact_amt in non_cash_impacts:
                if impact_amt == _ZERO:
                    continue
                aid = ln["account_id"]
                account_meta[aid] = ln
                category, note = _classify_cash_flow_counterparty(
                    account_id=aid,
                    account_code=ln["account_code"],
                    account_type=ln["account_type"],
                    accounts_map=accounts_map,
                )
                key = (category, aid)
                buckets[key] = quantize_money(buckets[key] + impact_amt)
                if note and key not in notes_by_account:
                    notes_by_account[key] = note
        else:
            # Ambiguous split fallback kept explicitly in unclassified rather than guessed
            lead_ln = non_cash_lines[0]
            aid = lead_ln["account_id"]
            account_meta[aid] = lead_ln
            key = ("unclassified", aid)
            buckets[key] = quantize_money(buckets[key] + net_cash_delta)
            notes_by_account[key] = (
                "Journal contains offsetting non-cash movements not uniquely attributable."
            )

    def _build_category_items(category: str) -> list[CashFlowItemOut]:
        items: list[CashFlowItemOut] = []
        for (cat, aid), amount in buckets.items():
            if cat != category or amount == _ZERO:
                continue
            meta = account_meta[aid]
            items.append(
                CashFlowItemOut(
                    account_id=aid,
                    account_code=meta["account_code"],
                    account_name=meta["account_name"],
                    account_type=meta["account_type"],
                    category=category,
                    amount=amount,
                    note=notes_by_account.get((cat, aid)),
                )
            )
        items.sort(key=lambda item: (item.account_code, str(item.account_id)))
        return items

    op_items = _build_category_items("operating")
    inv_items = _build_category_items("investing")
    fin_items = _build_category_items("financing")
    unc_items = _build_category_items("unclassified")

    net_op = quantize_money(sum((i.amount for i in op_items), _ZERO))
    net_inv = quantize_money(sum((i.amount for i in inv_items), _ZERO))
    net_fin = quantize_money(sum((i.amount for i in fin_items), _ZERO))
    net_unc = quantize_money(sum((i.amount for i in unc_items), _ZERO))
    net_change = quantize_money(net_op + net_inv + net_fin + net_unc)
    closing_cash = quantize_money(opening_cash + net_change)
    reconciles = closing_cash == ledger_closing_cash

    assumptions = [
        "Direct cash-basis attribution derived from posted journals touching Cash (1000), "
        "Bank (1010), or registered bank GL accounts.",
        "Contra transfers solely between cash/bank accounts net to zero and are excluded.",
        "Equity (3000/3010) maps to Financing; revenue, expense, A/R, A/P, and GST "
        "map to Operating.",
    ]
    limitations = [
        "Indirect accrual bridge is omitted because COA lacks fixed-asset/debt flags.",
        "Unmapped balance-sheet counterparties appear under Unclassified Cash Movements.",
    ]
    if internal_transfers > _ZERO:
        assumptions.append(
            "Internal cash/bank contra transfers excluded from inflows/outflows: "
            f"INR {internal_transfers:.2f}."
        )

    return CashFlowStatementOut(
        metadata=_build_metadata(
            organization_id=organization_id,
            ctx=ctx,
            currency=currency,
            period=eff_period,
            start_date=eff_start,
            end_date=eff_end,
        ),
        cash_account_codes=cash_account_codes,
        operating_activities=op_items,
        investing_activities=inv_items,
        financing_activities=fin_items,
        unclassified_cash_movements=unc_items,
        net_cash_from_operating=net_op,
        net_cash_from_investing=net_inv,
        net_cash_from_financing=net_fin,
        net_cash_unclassified=net_unc,
        net_cash_change=net_change,
        opening_cash_balance=opening_cash,
        closing_cash_balance=closing_cash,
        ledger_closing_cash_balance=ledger_closing_cash,
        reconciles_to_cash_balance=reconciles,
        internal_cash_transfers_excluded=internal_transfers,
        assumptions=assumptions,
        limitations=limitations,
    )


async def generate_general_ledger_report(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
    account_id: UUID | None = None,
    period: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    party_id: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
    fetch_all_for_export: bool = False,
) -> GeneralLedgerReportOut:
    """Wrap existing get_general_ledger with report metadata and export paging support."""
    if start_date is not None and end_date is not None and start_date > end_date:
        raise BadRequestError("start_date must be on or before end_date.")
    if (
        start_date is not None
        and end_date is not None
        and (end_date - start_date).days > _MAX_REPORT_RANGE_DAYS
    ):
        raise BadRequestError(f"Date range cannot exceed {_MAX_REPORT_RANGE_DAYS} days.")

    eff_start = start_date
    eff_end = end_date
    if eff_start is None and eff_end is None and period is not None:
        eff_start, eff_end = default_month_bounds(period)

    ctx = await fetch_organization_report_context(
        session,
        organization_id=organization_id,
        period=period,
        currency=currency,
        start_date=eff_start,
        end_date=eff_end,
    )

    if not fetch_all_for_export:
        ledger = await get_general_ledger(
            session,
            organization_id=organization_id,
            currency=currency,
            account_id=account_id,
            period=period,
            date_from=eff_start,
            date_to=eff_end,
            party_id=party_id,
            limit=limit,
            offset=offset,
        )
        truncated = ledger.total > (offset + len(ledger.rows))
    else:
        collected_rows = []
        page_offset = 0
        first_page: GeneralLedgerOut | None = None
        while len(collected_rows) < _MAX_GL_EXPORT_ROWS:
            page = await get_general_ledger(
                session,
                organization_id=organization_id,
                currency=currency,
                account_id=account_id,
                period=period,
                date_from=eff_start,
                date_to=eff_end,
                party_id=party_id,
                limit=500,
                offset=page_offset,
            )
            if first_page is None:
                first_page = page
            collected_rows.extend(page.rows)
            if len(collected_rows) >= page.total or not page.rows:
                break
            page_offset += 500
        assert first_page is not None
        collected_rows = collected_rows[:_MAX_GL_EXPORT_ROWS]
        ledger = GeneralLedgerOut(
            organization_id=first_page.organization_id,
            currency=first_page.currency,
            account_id=first_page.account_id,
            period=first_page.period,
            date_from=first_page.date_from,
            date_to=first_page.date_to,
            opening_balance=first_page.opening_balance,
            rows=collected_rows,
            total=first_page.total,
            limit=500,
            offset=0,
        )
        truncated = first_page.total > len(collected_rows)

    closing_balance: Decimal | None = None
    if account_id is not None:
        if ledger.rows:
            closing_balance = ledger.rows[-1].running_balance
        elif ledger.opening_balance is not None:
            closing_balance = ledger.opening_balance

    disclosures = [
        "General Ledger includes posted/reversed-settled lines with SQL running balances."
    ]
    if truncated:
        disclosures.append(
            f"Showing {len(ledger.rows)} of {ledger.total} matching lines; "
            "narrow filters or paginate for remainder."
        )

    return GeneralLedgerReportOut(
        metadata=_build_metadata(
            organization_id=organization_id,
            ctx=ctx,
            currency=currency,
            period=period,
            start_date=eff_start,
            end_date=eff_end,
        ),
        ledger=ledger,
        closing_balance=closing_balance,
        truncated_for_limit=truncated,
        disclosures=disclosures,
    )


def _accumulate_gst_bucket(
    rows: list[dict[str, Any]], *, is_expense: bool = False
) -> GstPartySummaryOut:
    taxable = _ZERO
    cgst = _ZERO
    sgst = _ZERO
    igst = _ZERO
    cess = _ZERO
    inv_total = _ZERO
    for r in rows:
        if is_expense:
            taxable = quantize_money(taxable + as_decimal(r["taxable_amount"]))
            cgst = quantize_money(cgst + as_decimal(r["cgst_amount"]))
            sgst = quantize_money(sgst + as_decimal(r["sgst_amount"]))
            igst = quantize_money(igst + as_decimal(r["igst_amount"]))
            inv_total = quantize_money(inv_total + as_decimal(r["total_amount"]))
        else:
            taxable = quantize_money(taxable + as_decimal(r["taxable_total"]))
            cgst = quantize_money(cgst + as_decimal(r["cgst_total"]))
            sgst = quantize_money(sgst + as_decimal(r["sgst_total"]))
            igst = quantize_money(igst + as_decimal(r["igst_total"]))
            cess = quantize_money(cess + as_decimal(r["cess_total"]))
            inv_total = quantize_money(inv_total + as_decimal(r["grand_total"]))
    total_tax = quantize_money(cgst + sgst + igst + cess)
    return GstPartySummaryOut(
        document_count=len(rows),
        taxable_value=taxable,
        cgst=cgst,
        sgst=sgst,
        igst=igst,
        cess=cess,
        total_tax=total_tax,
        invoice_value=inv_total,
    )


async def generate_gst_summary_report(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
    period: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> GstSummaryReportOut:
    """Compute Management GST Summary strictly from posted accounting invoices and expenses."""
    eff_start, eff_end, eff_period = _resolve_report_date_range(
        period=period, start_date=start_date, end_date=end_date
    )
    ctx = await fetch_organization_report_context(
        session,
        organization_id=organization_id,
        period=eff_period,
        currency=currency,
        start_date=eff_start,
        end_date=eff_end,
    )
    gst_data = await fetch_gst_records_for_range(
        session,
        organization_id=organization_id,
        currency=currency,
        start_date=eff_start,
        end_date=eff_end,
    )

    posted_invoices: list[dict[str, Any]] = gst_data["posted_invoices"]
    posted_expenses: list[dict[str, Any]] = gst_data["posted_expenses"]

    outward_inv_rows = [
        r
        for r in posted_invoices
        if r["direction"] == "sales" and r["document_kind"] != "credit_note"
    ]
    outward_cn_rows = [
        r
        for r in posted_invoices
        if r["direction"] == "sales" and r["document_kind"] == "credit_note"
    ]
    inward_inv_rows = [
        r
        for r in posted_invoices
        if r["direction"] == "purchase" and r["document_kind"] != "credit_note"
    ]
    inward_cn_rows = [
        r
        for r in posted_invoices
        if r["direction"] == "purchase" and r["document_kind"] == "credit_note"
    ]

    outward_supplies = _accumulate_gst_bucket(outward_inv_rows)
    outward_credit_notes = _accumulate_gst_bucket(outward_cn_rows)
    inward_invoice_purchases = _accumulate_gst_bucket(inward_inv_rows)
    inward_credit_notes = _accumulate_gst_bucket(inward_cn_rows)
    posted_business_expenses = _accumulate_gst_bucket(posted_expenses, is_expense=True)

    net_outward_taxable_sales = quantize_money(
        outward_supplies.taxable_value - outward_credit_notes.taxable_value
    )
    output_cgst = quantize_money(outward_supplies.cgst - outward_credit_notes.cgst)
    output_sgst = quantize_money(outward_supplies.sgst - outward_credit_notes.sgst)
    output_igst = quantize_money(outward_supplies.igst - outward_credit_notes.igst)
    output_cess = quantize_money(outward_supplies.cess - outward_credit_notes.cess)
    total_output_gst = quantize_money(output_cgst + output_sgst + output_igst + output_cess)

    net_taxable_purchases = quantize_money(
        inward_invoice_purchases.taxable_value
        - inward_credit_notes.taxable_value
        + posted_business_expenses.taxable_value
    )
    input_cgst = quantize_money(
        inward_invoice_purchases.cgst - inward_credit_notes.cgst + posted_business_expenses.cgst
    )
    input_sgst = quantize_money(
        inward_invoice_purchases.sgst - inward_credit_notes.sgst + posted_business_expenses.sgst
    )
    input_igst = quantize_money(
        inward_invoice_purchases.igst - inward_credit_notes.igst + posted_business_expenses.igst
    )
    input_cess = quantize_money(
        inward_invoice_purchases.cess - inward_credit_notes.cess + posted_business_expenses.cess
    )
    eligible_itc_total = quantize_money(input_cgst + input_sgst + input_igst + input_cess)

    rcm_rows = [r for r in inward_inv_rows if bool(r["is_reverse_charge"])]
    rcm_bucket = _accumulate_gst_bucket(rcm_rows)

    net_cgst_position = quantize_money(output_cgst - input_cgst)
    net_sgst_position = quantize_money(output_sgst - input_sgst)
    net_igst_position = quantize_money(output_igst - input_igst)
    net_cess_position = quantize_money(output_cess - input_cess)
    net_gst_position = quantize_money(total_output_gst - eligible_itc_total)

    sales_count = len(outward_inv_rows) + len(outward_cn_rows)
    purchase_count = len(inward_inv_rows) + len(inward_cn_rows)
    draft_inv_count = int(gst_data["draft_or_unposted_invoice_count"])
    draft_exp_count = int(gst_data["draft_or_unposted_expense_count"])
    non_bus_count = int(gst_data["non_business_expense_excluded_count"])

    disclosures = [
        "Only active posted invoices and business expenses linked to posted journals "
        "are included; reversed or draft documents are excluded."
    ]
    if draft_inv_count > 0 or draft_exp_count > 0:
        disclosures.append(
            f"Excluded {draft_inv_count} draft/unposted/reversed invoice(s) "
            f"and {draft_exp_count} draft/unposted/reversed expense(s)."
        )
    if non_bus_count > 0:
        disclosures.append(
            f"Excluded {non_bus_count} posted non-business/personal expense(s) from eligible ITC."
        )
    if rcm_bucket.document_count > 0:
        disclosures.append(
            f"Includes {rcm_bucket.document_count} reverse-charge purchase invoice(s) "
            f"(taxable INR {rcm_bucket.taxable_value:.2f}); confirm RCM treatment before filing."
        )

    return GstSummaryReportOut(
        metadata=_build_metadata(
            organization_id=organization_id,
            ctx=ctx,
            currency=currency,
            period=eff_period,
            start_date=eff_start,
            end_date=eff_end,
        ),
        outward_supplies=outward_supplies,
        outward_credit_notes=outward_credit_notes,
        net_outward_taxable_sales=net_outward_taxable_sales,
        output_cgst=output_cgst,
        output_sgst=output_sgst,
        output_igst=output_igst,
        output_cess=output_cess,
        total_output_gst=total_output_gst,
        inward_invoice_purchases=inward_invoice_purchases,
        inward_credit_notes=inward_credit_notes,
        posted_business_expenses=posted_business_expenses,
        net_taxable_purchases=net_taxable_purchases,
        input_cgst=input_cgst,
        input_sgst=input_sgst,
        input_igst=input_igst,
        input_cess=input_cess,
        eligible_itc_total=eligible_itc_total,
        reverse_charge_purchase_taxable=rcm_bucket.taxable_value,
        reverse_charge_purchase_tax=rcm_bucket.total_tax,
        net_cgst_position=net_cgst_position,
        net_sgst_position=net_sgst_position,
        net_igst_position=net_igst_position,
        net_cess_position=net_cess_position,
        net_gst_position=net_gst_position,
        posted_sales_invoice_count=sales_count,
        posted_purchase_invoice_count=purchase_count,
        posted_expense_count=len(posted_expenses),
        draft_or_unposted_invoice_count=draft_inv_count,
        draft_or_unposted_expense_count=draft_exp_count,
        non_business_expense_excluded_count=non_bus_count,
        disclaimer=(
            "Management GST Summary compiled from posted RELAY accounting records. "
            "Not a statutory GST return (GSTR-1/GSTR-3B) or GSTN reconciliation."
        ),
        disclosures=disclosures,
    )
