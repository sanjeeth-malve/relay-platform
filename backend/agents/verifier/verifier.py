"""Independent fail-closed Verifier inspecting persisted DB invariants."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.bookkeeping.accounting import get_trial_balance
from backend.db.bookkeeping.masters import get_financial_period_by_code
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    accounting_invoices_table,
    as_decimal,
    bank_match_links_table,
    bank_transactions_table,
    bookkeeping_review_items_table,
    journal_entries_table,
    ledger_entries_table,
)
from backend.db.runtime.tables import (
    review_information_requests_table,
    review_items_table,
    tasks_table,
)
from backend.rules.bookkeeping.accounting_rules import quantize_money
from backend.schemas.accounting import FinancialPeriodStatus
from backend.schemas.reviews import (
    ReviewCategory,
    get_review_category_policy,
    infer_review_category,
)


class VerifierCheckItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    passed: bool
    detail: str


class VerifierVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    needs_review: bool = False
    checks: list[VerifierCheckItem] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    summary: str


async def verify_task_execution(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    target_period: str | None = None,
    document_ids: list[UUID] | None = None,
    claimed_period_closed: bool = False,
) -> VerifierVerdict:
    """Verify persisted DB accounting, approval, bank-match, and close invariants fail-closed."""
    checks: list[VerifierCheckItem] = []
    blockers: list[str] = []
    needs_review = False

    # 1. Task exists & is not cancelled
    task_row = (
        (
            await session.execute(
                sa.select(tasks_table).where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if task_row is None or bool(task_row["cancel_requested"]) or task_row["status"] == "cancelled":
        checks.append(
            VerifierCheckItem(
                name="task_active",
                passed=False,
                detail="Task was cancelled or missing during verification.",
            )
        )
        return VerifierVerdict(
            passed=False,
            needs_review=False,
            checks=checks,
            blockers=["Task was cancelled or does not exist."],
            summary="Verification failed: task cancelled or missing.",
        )
    checks.append(
        VerifierCheckItem(name="task_active", passed=True, detail="Task is active in tenant scope.")
    )

    # 2. Check task review items & open information requests fail-closed
    task_reviews = (
        (
            await session.execute(
                sa.select(review_items_table).where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.task_id == task_id,
                )
            )
        )
        .mappings()
        .all()
    )
    open_info_requests = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(review_information_requests_table)
                .where(
                    review_information_requests_table.c.organization_id == organization_id,
                    review_information_requests_table.c.task_id == task_id,
                    review_information_requests_table.c.status == "open",
                )
            )
        ).scalar_one()
    )
    open_reviews = [
        r
        for r in task_reviews
        if r["status"] in ("pending", "claimed", "changes_requested", "information_requested")
    ]
    latest_by_target: dict[tuple[str, str, UUID], Mapping[str, Any]] = {}
    for rev in task_reviews:
        tkey = (str(rev["action_type"]), str(rev["entity_type"]), rev["entity_id"])
        prev = latest_by_target.get(tkey)
        if prev is None or int(rev["proposed_version"]) >= int(prev["proposed_version"]):
            latest_by_target[tkey] = rev

    blocking_rejected: list[Mapping[str, Any]] = []
    for rev in latest_by_target.values():
        st = str(rev["status"])
        if st in ("expired", "invalidated", "cancelled"):
            blocking_rejected.append(rev)
        elif st == "rejected":
            cat_str = str(rev.get("review_category") or ReviewCategory.general_bookkeeping.value)
            if cat_str == ReviewCategory.general_bookkeeping.value:
                cat_str = infer_review_category(
                    action_type=str(rev["action_type"]),
                    kind=str(rev["kind"]),
                    entity_type=str(rev["entity_type"]),
                ).value
            policy = get_review_category_policy(cat_str)
            dec_obj = rev.get("decision") or {}
            disposition = dec_obj.get("disposition") if isinstance(dec_obj, dict) else None
            if not (
                policy.rejection_behavior == "discard_if_explicit"
                and disposition in ("discard", "exclude", "ignore")
            ):
                blocking_rejected.append(rev)

    unconsumed_consequential = [
        rev
        for rev in task_reviews
        if rev["action_type"]
        in (
            "bookkeeping.post_invoice",
            "bookkeeping.post_expense",
            "bookkeeping.apply_manual_match",
            "bookkeeping.apply_approved_bank_matches",
            "bookkeeping.approve_adjustment",
        )
        and rev["status"] in ("approved", "modified")
        and rev.get("consumed_at") is None
    ]

    if blocking_rejected:
        msg = f"Found {len(blocking_rejected)} rejected/expired/invalidated review item(s) on task."
        checks.append(VerifierCheckItem(name="task_reviews", passed=False, detail=msg))
        blockers.append(msg)
    elif open_reviews or open_info_requests > 0:
        msg = (
            f"{len(open_reviews)} review item(s) and {open_info_requests} open info request(s) "
            "still await resolution."
        )
        checks.append(VerifierCheckItem(name="task_reviews", passed=False, detail=msg))
        blockers.append(msg)
        needs_review = True
    elif unconsumed_consequential:
        msg = (
            f"{len(unconsumed_consequential)} approved consequential review(s) were never consumed."
        )
        checks.append(VerifierCheckItem(name="task_reviews", passed=False, detail=msg))
        blockers.append(msg)
    else:
        checks.append(
            VerifierCheckItem(
                name="task_reviews",
                passed=True,
                detail=f"Verified {len(task_reviews)} task review item(s) and consumption state.",
            )
        )

    # Also verify no pending bookkeeping_review_items exist for this task
    bk_pending_cnt = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bookkeeping_review_items_table)
                .where(
                    bookkeeping_review_items_table.c.organization_id == organization_id,
                    bookkeeping_review_items_table.c.task_id == task_id,
                    bookkeeping_review_items_table.c.status == "pending",
                )
            )
        ).scalar_one()
    )
    if bk_pending_cnt > 0:
        msg = f"{bk_pending_cnt} bookkeeping review item(s) remain pending for task."
        checks.append(VerifierCheckItem(name="bookkeeping_reviews", passed=False, detail=msg))
        blockers.append(msg)
        needs_review = True
    else:
        checks.append(
            VerifierCheckItem(
                name="bookkeeping_reviews",
                passed=True,
                detail="Zero pending bookkeeping reviews attached to task.",
            )
        )

    # 3. Double-entry trial balance & posted journal arithmetic verification
    currencies = (
        (
            await session.execute(
                sa.select(journal_entries_table.c.currency)
                .where(
                    journal_entries_table.c.organization_id == organization_id,
                    journal_entries_table.c.status.in_(("posted", "reversed")),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    unbalanced_journals: list[str] = []
    posted_j_rows = (
        (
            await session.execute(
                sa.select(journal_entries_table.c.id, journal_entries_table.c.entry_number).where(
                    journal_entries_table.c.organization_id == organization_id,
                    journal_entries_table.c.status.in_(("posted", "reversed")),
                )
            )
        )
        .mappings()
        .all()
    )
    for j_row in posted_j_rows:
        line_rows = (
            (
                await session.execute(
                    sa.select(ledger_entries_table.c.debit, ledger_entries_table.c.credit).where(
                        ledger_entries_table.c.organization_id == organization_id,
                        ledger_entries_table.c.journal_id == j_row["id"],
                    )
                )
            )
            .mappings()
            .all()
        )
        dr = quantize_money(sum((as_decimal(r["debit"]) for r in line_rows), Decimal("0.00")))
        cr = quantize_money(sum((as_decimal(r["credit"]) for r in line_rows), Decimal("0.00")))
        if not line_rows or dr != cr or dr <= Decimal("0.00"):
            unbalanced_journals.append(str(j_row["entry_number"]))

    tb_ok = True
    for cur in currencies or ["INR"]:
        tb = await get_trial_balance(
            session, organization_id=organization_id, period=target_period, currency=cur
        )
        if not tb.is_balanced:
            tb_ok = False
            blockers.append(
                f"Trial balance for {cur} ({target_period or 'all'}) is unbalanced: "
                f"dr={tb.total_debits} cr={tb.total_credits}."
            )
    if unbalanced_journals:
        tb_ok = False
        blockers.append(f"Unbalanced posted journal(s): {', '.join(unbalanced_journals)}.")

    checks.append(
        VerifierCheckItem(
            name="double_entry_balance",
            passed=tb_ok,
            detail=(
                f"Checked {len(posted_j_rows)} posted/reversed journal(s) across "
                f"{currencies or ['INR']}."
            ),
        )
    )

    # 4. Invoice & Expense arithmetic + posted journal linkage
    inv_clauses: list[Any] = [accounting_invoices_table.c.organization_id == organization_id]
    exp_clauses: list[Any] = [accounting_expenses_table.c.organization_id == organization_id]
    if document_ids:
        inv_clauses.append(accounting_invoices_table.c.document_id.in_(document_ids))
        exp_clauses.append(accounting_expenses_table.c.document_id.in_(document_ids))
    elif target_period is not None:
        inv_clauses.append(accounting_invoices_table.c.period == target_period)
        exp_clauses.append(accounting_expenses_table.c.period == target_period)

    inv_rows = (
        (await session.execute(sa.select(accounting_invoices_table).where(*inv_clauses)))
        .mappings()
        .all()
    )
    inv_errors: list[str] = []
    posted_journal_ids = {r["id"] for r in posted_j_rows}
    for inv in inv_rows:
        if inv["workflow_status"] == "voided":
            continue
        expected_total = quantize_money(
            as_decimal(inv["taxable_total"])
            + as_decimal(inv["cgst_total"])
            + as_decimal(inv["sgst_total"])
            + as_decimal(inv["igst_total"])
            + as_decimal(inv["cess_total"])
            + as_decimal(inv["tcs_amount"])
            + as_decimal(inv["round_off"])
        )
        actual_total = quantize_money(as_decimal(inv["grand_total"]))
        if expected_total != actual_total:
            inv_errors.append(
                f"Invoice {inv['invoice_number']} total mismatch "
                f"({expected_total} != {actual_total})."
            )
        if (
            inv["workflow_status"] in ("posted", "partially_paid", "paid")
            and inv["posted_journal_id"] not in posted_journal_ids
        ):
            inv_errors.append(f"Posted invoice {inv['invoice_number']} lacks valid posted journal.")

    exp_rows = (
        (await session.execute(sa.select(accounting_expenses_table).where(*exp_clauses)))
        .mappings()
        .all()
    )
    for exp in exp_rows:
        if exp["workflow_status"] == "rejected":
            continue
        expected_exp = quantize_money(
            as_decimal(exp["taxable_amount"])
            + as_decimal(exp["cgst_amount"])
            + as_decimal(exp["sgst_amount"])
            + as_decimal(exp["igst_amount"])
        )
        actual_exp = quantize_money(as_decimal(exp["total_amount"]))
        if expected_exp != actual_exp:
            inv_errors.append(
                f"Expense {exp['vendor_name']} total mismatch ({expected_exp} != {actual_exp})."
            )
        if (
            exp["workflow_status"] == "posted"
            and exp["posted_journal_id"] not in posted_journal_ids
        ):
            inv_errors.append(f"Posted expense {exp['vendor_name']} lacks valid posted journal.")

    if inv_errors:
        checks.append(
            VerifierCheckItem(
                name="document_accounting_consistency",
                passed=False,
                detail="; ".join(inv_errors),
            )
        )
        blockers.extend(inv_errors)
    else:
        checks.append(
            VerifierCheckItem(
                name="document_accounting_consistency",
                passed=True,
                detail=f"Verified {len(inv_rows)} invoice(s) and {len(exp_rows)} expense(s).",
            )
        )

    # 5. Bank match integrity & settlement journal agreement
    active_links = (
        (
            await session.execute(
                sa.select(bank_match_links_table).where(
                    bank_match_links_table.c.organization_id == organization_id,
                    bank_match_links_table.c.status == "active",
                )
            )
        )
        .mappings()
        .all()
    )
    allocated_by_txn: dict[UUID, Decimal] = {}
    bank_errors: list[str] = []
    for lnk in active_links:
        tid = lnk["bank_transaction_id"]
        allocated_by_txn[tid] = allocated_by_txn.get(tid, Decimal("0.00")) + as_decimal(
            lnk["allocated_amount"]
        )
        if (
            lnk.get("settlement_journal_id") is not None
            and lnk["settlement_journal_id"] not in posted_journal_ids
        ):
            bank_errors.append(f"Bank match link {lnk['id']} references missing journal.")

    if allocated_by_txn:
        txn_rows = (
            (
                await session.execute(
                    sa.select(bank_transactions_table.c.id, bank_transactions_table.c.amount).where(
                        bank_transactions_table.c.organization_id == organization_id,
                        bank_transactions_table.c.id.in_(list(allocated_by_txn)),
                    )
                )
            )
            .mappings()
            .all()
        )
        amt_map = {r["id"]: as_decimal(r["amount"]) for r in txn_rows}
        for tid, total_alloc in allocated_by_txn.items():
            if tid not in amt_map:
                bank_errors.append(f"Bank match links orphaned bank_transaction {tid}.")
            elif total_alloc > amt_map[tid]:
                bank_errors.append(
                    f"Duplicate/over-allocated bank match on {tid}: {total_alloc} > {amt_map[tid]}."
                )

    if bank_errors:
        checks.append(
            VerifierCheckItem(
                name="bank_reconciliation_integrity",
                passed=False,
                detail="; ".join(bank_errors),
            )
        )
        blockers.extend(bank_errors)
    else:
        checks.append(
            VerifierCheckItem(
                name="bank_reconciliation_integrity",
                passed=True,
                detail=(
                    f"Verified {len(active_links)} active bank match link(s) without duplicates."
                ),
            )
        )

    # 6. Period close claim integrity
    if claimed_period_closed:
        if target_period is None:
            msg = "Outcome claimed period closed without specifying target_period."
            checks.append(
                VerifierCheckItem(name="period_close_truthfulness", passed=False, detail=msg)
            )
            blockers.append(msg)
        else:
            fp = await get_financial_period_by_code(
                session, organization_id=organization_id, period_code=target_period
            )
            if fp is None or fp.status != FinancialPeriodStatus.closed:
                msg = f"Outcome claimed period {target_period} closed, but DB status is not closed."
                checks.append(
                    VerifierCheckItem(name="period_close_truthfulness", passed=False, detail=msg)
                )
                blockers.append(msg)
            else:
                checks.append(
                    VerifierCheckItem(
                        name="period_close_truthfulness",
                        passed=True,
                        detail=f"Confirmed DB status 'closed' for {target_period}.",
                    )
                )

    passed = len(blockers) == 0
    summary = (
        f"Verification passed ({len(checks)} check(s))."
        if passed
        else f"Verification failed with {len(blockers)} blocker(s): " + "; ".join(blockers[:3])
    )
    return VerifierVerdict(
        passed=passed,
        needs_review=needs_review,
        checks=checks,
        blockers=blockers,
        summary=summary,
    )
