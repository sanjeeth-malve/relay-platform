"""Read-only database queries supporting Phase 8 deterministic financial reports."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.bookkeeping.accounting import POSTED_LEDGER_STATUSES
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    accounting_invoices_table,
    accounts_table,
    as_decimal,
    bank_accounts_table,
    financial_periods_table,
    journal_entries_table,
    ledger_entries_table,
    reconciliation_sessions_table,
)
from backend.db.documents import clients_table
from backend.rules.bookkeeping.accounting_rules import quantize_money
from backend.schemas.accounting import (
    AccountingInvoiceWorkflowStatus,
    AccountType,
    ExpenseWorkflowStatus,
    JournalStatus,
    NormalBalance,
)


async def fetch_organization_report_context(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str | None,
    currency: str,
    start_date: date | None,
    end_date: date | None,
) -> dict[str, Any]:
    """Load organization name/GSTIN, period status, draft counts, and reconciliation count."""
    client_row = (
        (
            await session.execute(
                sa.select(
                    clients_table.c.name,
                    clients_table.c.gstin,
                ).where(clients_table.c.id == organization_id)
            )
        )
        .mappings()
        .first()
    )

    period_status: str | None = None
    if period is not None:
        period_row = (
            (
                await session.execute(
                    sa.select(financial_periods_table.c.status).where(
                        financial_periods_table.c.organization_id == organization_id,
                        financial_periods_table.c.period_code == period,
                    )
                )
            )
            .mappings()
            .first()
        )
        if period_row is not None:
            period_status = str(period_row["status"])

    je = journal_entries_table
    draft_clauses: list[Any] = [
        je.c.organization_id == organization_id,
        je.c.currency == currency,
        je.c.status == JournalStatus.draft.value,
    ]
    if start_date is not None:
        draft_clauses.append(je.c.entry_date >= start_date)
    if end_date is not None:
        draft_clauses.append(je.c.entry_date <= end_date)
    draft_journals_count = int(
        (
            await session.execute(sa.select(sa.func.count()).select_from(je).where(*draft_clauses))
        ).scalar_one()
    )

    rs = reconciliation_sessions_table
    recon_clauses: list[Any] = [
        rs.c.organization_id == organization_id,
        rs.c.currency == currency,
        rs.c.status == "completed",
    ]
    if period is not None:
        recon_clauses.append(rs.c.period == period)
    recon_completed_count = int(
        (
            await session.execute(sa.select(sa.func.count()).select_from(rs).where(*recon_clauses))
        ).scalar_one()
    )

    return {
        "organization_name": str(client_row["name"]) if client_row else "RELAY Organization",
        "organization_gstin": str(client_row["gstin"])
        if client_row and client_row["gstin"]
        else None,
        "period_status": period_status,
        "draft_journals_excluded_count": draft_journals_count,
        "reconciliation_completed_count": recon_completed_count,
    }


async def fetch_org_accounts_map(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str,
) -> dict[UUID, dict[str, Any]]:
    """Fetch all accounts for an organization and currency keyed by account UUID."""
    acc = accounts_table
    rows = (
        (
            await session.execute(
                sa.select(
                    acc.c.id,
                    acc.c.code,
                    acc.c.name,
                    acc.c.account_type,
                    acc.c.normal_balance,
                    acc.c.parent_id,
                    acc.c.is_system,
                    acc.c.is_active,
                )
                .where(
                    acc.c.organization_id == organization_id,
                    acc.c.currency == currency,
                )
                .order_by(acc.c.code.asc())
            )
        )
        .mappings()
        .all()
    )
    return {row["id"]: dict(row) for row in rows}


async def fetch_bank_gl_account_ids(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str,
) -> set[UUID]:
    """Fetch GL account IDs registered in active/existing bank accounts."""
    ba = bank_accounts_table
    rows = (
        await session.execute(
            sa.select(ba.c.gl_account_id).where(
                ba.c.organization_id == organization_id,
                ba.c.currency == currency,
            )
        )
    ).all()
    return {row[0] for row in rows if row[0] is not None}


async def fetch_posted_account_aggregates(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str,
    start_date: date | None = None,
    end_date: date | None = None,
    end_date_exclusive: bool = False,
) -> list[dict[str, Any]]:
    """Aggregate debit and credit totals per account strictly from posted/reversed journals."""
    le = ledger_entries_table
    je = journal_entries_table
    acc = accounts_table

    clauses: list[Any] = [
        le.c.organization_id == organization_id,
        le.c.currency == currency,
        je.c.status.in_(POSTED_LEDGER_STATUSES),
    ]
    if start_date is not None:
        clauses.append(le.c.entry_date >= start_date)
    if end_date is not None:
        clauses.append(
            le.c.entry_date < end_date if end_date_exclusive else le.c.entry_date <= end_date
        )

    stmt = (
        sa.select(
            acc.c.id.label("account_id"),
            acc.c.code.label("account_code"),
            acc.c.name.label("account_name"),
            acc.c.account_type,
            acc.c.normal_balance,
            acc.c.parent_id,
            acc.c.is_system,
            sa.func.coalesce(sa.func.sum(le.c.debit), Decimal("0.00")).label("total_debit"),
            sa.func.coalesce(sa.func.sum(le.c.credit), Decimal("0.00")).label("total_credit"),
        )
        .select_from(
            le.join(
                je,
                sa.and_(
                    je.c.id == le.c.journal_id,
                    je.c.organization_id == le.c.organization_id,
                ),
            ).join(
                acc,
                sa.and_(
                    acc.c.id == le.c.account_id,
                    acc.c.organization_id == le.c.organization_id,
                ),
            )
        )
        .where(*clauses)
        .group_by(
            acc.c.id,
            acc.c.code,
            acc.c.name,
            acc.c.account_type,
            acc.c.normal_balance,
            acc.c.parent_id,
            acc.c.is_system,
        )
        .order_by(acc.c.code.asc())
    )
    rows = (await session.execute(stmt)).mappings().all()
    result: list[dict[str, Any]] = []
    for row in rows:
        result.append(
            {
                "account_id": row["account_id"],
                "account_code": str(row["account_code"]),
                "account_name": str(row["account_name"]),
                "account_type": AccountType(row["account_type"]),
                "normal_balance": NormalBalance(row["normal_balance"]),
                "parent_id": row["parent_id"],
                "is_system": bool(row["is_system"]),
                "total_debit": quantize_money(as_decimal(row["total_debit"])),
                "total_credit": quantize_money(as_decimal(row["total_credit"])),
            }
        )
    return result


async def fetch_posted_journal_lines_for_cash_flow(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str,
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    """Fetch all posted ledger lines within [start_date, end_date] ordered by journal."""
    le = ledger_entries_table
    je = journal_entries_table
    acc = accounts_table

    stmt = (
        sa.select(
            le.c.journal_id,
            je.c.entry_number,
            le.c.entry_date,
            le.c.line_no,
            le.c.account_id,
            acc.c.code.label("account_code"),
            acc.c.name.label("account_name"),
            acc.c.account_type,
            acc.c.normal_balance,
            acc.c.parent_id,
            le.c.debit,
            le.c.credit,
            le.c.source_type,
        )
        .select_from(
            le.join(
                je,
                sa.and_(
                    je.c.id == le.c.journal_id,
                    je.c.organization_id == le.c.organization_id,
                ),
            ).join(
                acc,
                sa.and_(
                    acc.c.id == le.c.account_id,
                    acc.c.organization_id == le.c.organization_id,
                ),
            )
        )
        .where(
            le.c.organization_id == organization_id,
            le.c.currency == currency,
            je.c.status.in_(POSTED_LEDGER_STATUSES),
            le.c.entry_date >= start_date,
            le.c.entry_date <= end_date,
        )
        .order_by(le.c.entry_date.asc(), le.c.journal_id.asc(), le.c.line_no.asc())
    )
    rows = (await session.execute(stmt)).mappings().all()
    return [
        {
            "journal_id": row["journal_id"],
            "entry_number": str(row["entry_number"]),
            "entry_date": row["entry_date"],
            "line_no": int(row["line_no"]),
            "account_id": row["account_id"],
            "account_code": str(row["account_code"]),
            "account_name": str(row["account_name"]),
            "account_type": AccountType(row["account_type"]),
            "normal_balance": NormalBalance(row["normal_balance"]),
            "parent_id": row["parent_id"],
            "debit": quantize_money(as_decimal(row["debit"])),
            "credit": quantize_money(as_decimal(row["credit"])),
            "source_type": str(row["source_type"]),
        }
        for row in rows
    ]


async def fetch_gst_records_for_range(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str,
    start_date: date,
    end_date: date,
) -> dict[str, Any]:
    """Fetch invoices and expenses in [start_date, end_date] distinguishing posted vs unposted."""
    inv = accounting_invoices_table
    exp = accounting_expenses_table
    je = journal_entries_table

    inv_rows = (
        (
            await session.execute(
                sa.select(
                    inv.c.id,
                    inv.c.direction,
                    inv.c.document_kind,
                    inv.c.is_reverse_charge,
                    inv.c.taxable_total,
                    inv.c.cgst_total,
                    inv.c.sgst_total,
                    inv.c.igst_total,
                    inv.c.cess_total,
                    inv.c.grand_total,
                    inv.c.workflow_status,
                    inv.c.posted_journal_id,
                    je.c.status.label("journal_status"),
                )
                .select_from(
                    inv.outerjoin(
                        je,
                        sa.and_(
                            je.c.id == inv.c.posted_journal_id,
                            je.c.organization_id == inv.c.organization_id,
                        ),
                    )
                )
                .where(
                    inv.c.organization_id == organization_id,
                    inv.c.currency == currency,
                    inv.c.invoice_date >= start_date,
                    inv.c.invoice_date <= end_date,
                )
            )
        )
        .mappings()
        .all()
    )

    exp_rows = (
        (
            await session.execute(
                sa.select(
                    exp.c.id,
                    exp.c.is_business_expense,
                    exp.c.taxable_amount,
                    exp.c.cgst_amount,
                    exp.c.sgst_amount,
                    exp.c.igst_amount,
                    exp.c.total_amount,
                    exp.c.workflow_status,
                    exp.c.posted_journal_id,
                    je.c.status.label("journal_status"),
                )
                .select_from(
                    exp.outerjoin(
                        je,
                        sa.and_(
                            je.c.id == exp.c.posted_journal_id,
                            je.c.organization_id == exp.c.organization_id,
                        ),
                    )
                )
                .where(
                    exp.c.organization_id == organization_id,
                    exp.c.currency == currency,
                    exp.c.expense_date >= start_date,
                    exp.c.expense_date <= end_date,
                )
            )
        )
        .mappings()
        .all()
    )

    active_inv_statuses = {
        AccountingInvoiceWorkflowStatus.posted.value,
        AccountingInvoiceWorkflowStatus.partially_paid.value,
        AccountingInvoiceWorkflowStatus.paid.value,
    }
    posted_invoices: list[dict[str, Any]] = []
    draft_or_unposted_invoice_count = 0
    for row in inv_rows:
        is_posted = (
            row["workflow_status"] in active_inv_statuses
            and row["posted_journal_id"] is not None
            and row["journal_status"] == JournalStatus.posted.value
        )
        if is_posted:
            posted_invoices.append(dict(row))
        else:
            draft_or_unposted_invoice_count += 1

    posted_expenses: list[dict[str, Any]] = []
    draft_or_unposted_expense_count = 0
    non_business_expense_excluded_count = 0
    for row in exp_rows:
        is_posted = (
            row["workflow_status"] == ExpenseWorkflowStatus.posted.value
            and row["posted_journal_id"] is not None
            and row["journal_status"] == JournalStatus.posted.value
        )
        if not is_posted:
            draft_or_unposted_expense_count += 1
        elif not bool(row["is_business_expense"]):
            non_business_expense_excluded_count += 1
        else:
            posted_expenses.append(dict(row))

    return {
        "posted_invoices": posted_invoices,
        "posted_expenses": posted_expenses,
        "draft_or_unposted_invoice_count": draft_or_unposted_invoice_count,
        "draft_or_unposted_expense_count": draft_or_unposted_expense_count,
        "non_business_expense_excluded_count": non_business_expense_excluded_count,
    }
