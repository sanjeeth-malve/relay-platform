"""Trusted DB-backed human approval verifiers for consequential Bookkeeping tools (CR-010)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, ForbiddenError, NotFoundError
from backend.db.bookkeeping.accounting import get_accounting_expense, get_accounting_invoice
from backend.db.bookkeeping.masters import (
    count_pending_reviews_for_entity,
    get_financial_period_by_code,
    list_review_items,
)
from backend.db.bookkeeping.reconciliation import (
    get_bank_account,
    get_bank_transaction,
    get_reconciliation_session,
)
from backend.db.runtime.reviews import verify_and_consume_review_approval
from backend.db.runtime.tables import review_items_table
from backend.rules.bookkeeping.monthly_close_rules import (
    evaluate_expense_posting_eligibility,
    evaluate_invoice_posting_eligibility,
)
from backend.schemas.accounting import (
    AccountingInvoiceWorkflowStatus,
    BookkeepingReviewStatus,
    ExpenseWorkflowStatus,
    FinancialPeriodStatus,
)
from backend.schemas.reconciliation import ReconciliationSessionStatus
from backend.schemas.reviews import ReviewCategory
from backend.tools.bookkeeping.schemas import (
    BookkeepingApplyApprovedBankMatchesToolInput,
    BookkeepingApplyManualMatchToolInput,
    BookkeepingApproveAdjustmentToolInput,
    BookkeepingPostExpenseToolInput,
    BookkeepingPostInvoiceToolInput,
)
from backend.tools.framework.models import ApprovalCheckResult, ExecutionContext


async def _find_pending_review_id(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str,
    entity_id: UUID,
) -> UUID | None:
    items, _ = await list_review_items(
        session,
        organization_id=organization_id,
        status=BookkeepingReviewStatus.pending,
        entity_type=entity_type,
        entity_id=entity_id,
        limit=1,
    )
    return items[0].id if items else None


async def _find_shared_review_row(
    session: AsyncSession,
    *,
    organization_id: UUID,
    action_type: str,
    entity_type: str,
    entity_id: UUID,
    review_item_id: UUID | None = None,
):
    if review_item_id is not None:
        direct = (
            (
                await session.execute(
                    sa.select(review_items_table).where(
                        review_items_table.c.id == review_item_id,
                        review_items_table.c.organization_id == organization_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if direct is not None:
            return direct
        linked = (
            (
                await session.execute(
                    sa.select(review_items_table).where(
                        review_items_table.c.bookkeeping_review_item_id == review_item_id,
                        review_items_table.c.organization_id == organization_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if linked is not None:
            return linked
        return None

    return (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.action_type == action_type,
                    review_items_table.c.entity_type == entity_type,
                    review_items_table.c.entity_id == entity_id,
                )
                .order_by(
                    review_items_table.c.proposed_version.desc(),
                    review_items_table.c.created_at.desc(),
                )
                .limit(1)
            )
        )
        .mappings()
        .first()
    )


async def _verify_shared_review_row(
    session: AsyncSession,
    *,
    organization_id: UUID,
    shared_row,
    action_type: str,
    entity_type: str,
    entity_id: UUID,
    live_payload: dict[str, object],
    executing_actor_id: UUID,
    expected_category: ReviewCategory | None = None,
) -> ApprovalCheckResult:
    try:
        verified = await verify_and_consume_review_approval(
            session,
            organization_id=organization_id,
            review_id=shared_row["id"],
            expected_action_type=action_type,
            expected_entity_type=entity_type,
            expected_entity_id=entity_id,
            live_payload=live_payload,
            executing_actor_id=executing_actor_id,
            consume=False,
            expected_category=expected_category,
        )
    except (ConflictError, ForbiddenError) as exc:
        return ApprovalCheckResult(
            approved=False,
            reason=exc.message,
            review_item_id=shared_row["id"],
        )
    return ApprovalCheckResult(
        approved=True,
        reason="Verified cryptographically bound single-use review approval.",
        review_item_id=verified["id"],
        approved_by=verified["decided_by"],
        approved_at=verified["decided_at"],
    )


def _enum_str(val: object) -> str:
    return str(getattr(val, "value", val))


def _invoice_payload_snapshot(inv) -> dict[str, object]:
    lines_snapshot = [
        {
            "description": str(getattr(ln, "description", "")),
            "hsn_code": getattr(ln, "hsn_code", None),
            "quantity": str(getattr(ln, "quantity", "")),
            "unit_price": str(getattr(ln, "unit_price", "")),
            "taxable_value": str(getattr(ln, "taxable_value", "")),
            "gst_rate": str(getattr(ln, "gst_rate", "")),
            "cgst": str(getattr(ln, "cgst", "")),
            "sgst": str(getattr(ln, "sgst", "")),
            "igst": str(getattr(ln, "igst", "")),
        }
        for ln in (getattr(inv, "lines", None) or ())
    ]
    return {
        "id": str(inv.id),
        "direction": _enum_str(inv.direction),
        "document_kind": _enum_str(inv.document_kind),
        "invoice_number": inv.invoice_number,
        "invoice_date": inv.invoice_date.isoformat(),
        "period": inv.period,
        "currency": inv.currency,
        "is_reverse_charge": bool(inv.is_reverse_charge),
        "party_id": str(inv.party_id) if inv.party_id else None,
        "party_name": inv.party_name,
        "party_gstin": inv.party_gstin,
        "place_of_supply": inv.place_of_supply,
        "taxable_total": str(inv.taxable_total),
        "cgst_total": str(inv.cgst_total),
        "sgst_total": str(inv.sgst_total),
        "igst_total": str(inv.igst_total),
        "cess_total": str(inv.cess_total),
        "tcs_amount": str(inv.tcs_amount),
        "round_off": str(inv.round_off),
        "grand_total": str(inv.grand_total),
        "lines": lines_snapshot,
        "validation_status": _enum_str(inv.validation_status),
    }


def _expense_payload_snapshot(exp) -> dict[str, object]:
    return {
        "id": str(exp.id),
        "vendor_name": exp.vendor_name,
        "period": exp.period,
        "expense_date": exp.expense_date.isoformat(),
        "currency": exp.currency,
        "taxable_amount": str(exp.taxable_amount),
        "cgst_amount": str(exp.cgst_amount),
        "sgst_amount": str(exp.sgst_amount),
        "igst_amount": str(exp.igst_amount),
        "cess_amount": str(getattr(exp, "cess_amount", "0.00")),
        "round_off": str(getattr(exp, "round_off", "0.00")),
        "total_amount": str(exp.total_amount),
        "expense_classification": _enum_str(exp.expense_classification),
        "is_business_expense": bool(exp.is_business_expense),
        "expense_account_id": str(exp.expense_account_id) if exp.expense_account_id else None,
        "payment_account_id": str(exp.payment_account_id) if exp.payment_account_id else None,
    }


async def verify_invoice_posting_approval(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> ApprovalCheckResult:
    """Require valid human reviewer approval and zero pending reviews on target invoice."""
    inp = BookkeepingPostInvoiceToolInput.model_validate(validated_input)
    inv = await get_accounting_invoice(
        session, organization_id=ctx.organization_id, invoice_id=inp.invoice_id
    )
    if inv is None:
        raise NotFoundError(f"Invoice {inp.invoice_id} was not found.")
    if (
        inv.posted_journal_id is not None
        or inv.workflow_status == AccountingInvoiceWorkflowStatus.posted
    ):
        return ApprovalCheckResult(
            approved=True,
            reason="Invoice is already posted; idempotent read-through permitted.",
            approved_by=inv.reviewed_by,
            approved_at=inv.reviewed_at,
        )

    pending_cnt = await count_pending_reviews_for_entity(
        session,
        organization_id=ctx.organization_id,
        entity_type="accounting_invoice",
        entity_id=inv.id,
    )
    period_obj = await get_financial_period_by_code(
        session, organization_id=ctx.organization_id, period_code=inv.period
    )
    decision = evaluate_invoice_posting_eligibility(
        inv,
        pending_review_count=pending_cnt,
        period_closed=period_obj is not None and period_obj.status == FinancialPeriodStatus.closed,
        auto_post_eligible=True,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    if not decision.eligible:
        pending_id = await _find_pending_review_id(
            session,
            organization_id=ctx.organization_id,
            entity_type="accounting_invoice",
            entity_id=inv.id,
        )
        return ApprovalCheckResult(
            approved=False,
            reason="; ".join(decision.reasons),
            review_item_id=pending_id,
        )
    shared_row = await _find_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        action_type="bookkeeping.post_invoice",
        entity_type="accounting_invoice",
        entity_id=inv.id,
    )
    if shared_row is None:
        pending_id = await _find_pending_review_id(
            session,
            organization_id=ctx.organization_id,
            entity_type="accounting_invoice",
            entity_id=inv.id,
        )
        return ApprovalCheckResult(
            approved=False,
            reason="Canonical shared review_items approval is required before GL posting.",
            review_item_id=pending_id,
        )
    return await _verify_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        shared_row=shared_row,
        action_type="bookkeeping.post_invoice",
        entity_type="accounting_invoice",
        entity_id=inv.id,
        live_payload=_invoice_payload_snapshot(inv),
        executing_actor_id=ctx.user_id,
        expected_category=ReviewCategory.invoice_approval,
    )


async def verify_expense_posting_approval(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> ApprovalCheckResult:
    """Require valid approval status AND active staff audit/review attribution on expense."""
    inp = BookkeepingPostExpenseToolInput.model_validate(validated_input)
    exp = await get_accounting_expense(
        session, organization_id=ctx.organization_id, expense_id=inp.expense_id
    )
    if exp is None:
        raise NotFoundError(f"Expense {inp.expense_id} was not found.")
    if exp.posted_journal_id is not None or exp.workflow_status == ExpenseWorkflowStatus.posted:
        return ApprovalCheckResult(
            approved=True,
            reason="Expense is already posted; idempotent read-through permitted.",
        )

    pending_cnt = await count_pending_reviews_for_entity(
        session,
        organization_id=ctx.organization_id,
        entity_type="accounting_expense",
        entity_id=exp.id,
    )
    period_obj = await get_financial_period_by_code(
        session, organization_id=ctx.organization_id, period_code=exp.period
    )
    decision = evaluate_expense_posting_eligibility(
        exp,
        pending_review_count=pending_cnt,
        period_closed=period_obj is not None and period_obj.status == FinancialPeriodStatus.closed,
        auto_post_eligible=True,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    if not decision.eligible:
        pending_id = await _find_pending_review_id(
            session,
            organization_id=ctx.organization_id,
            entity_type="accounting_expense",
            entity_id=exp.id,
        )
        return ApprovalCheckResult(
            approved=False,
            reason="; ".join(decision.reasons),
            review_item_id=pending_id,
        )

    shared_row = await _find_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        action_type="bookkeeping.post_expense",
        entity_type="accounting_expense",
        entity_id=exp.id,
    )
    if shared_row is None:
        pending_id = await _find_pending_review_id(
            session,
            organization_id=ctx.organization_id,
            entity_type="accounting_expense",
            entity_id=exp.id,
        )
        return ApprovalCheckResult(
            approved=False,
            reason="Canonical shared review_items approval is required before expense GL posting.",
            review_item_id=pending_id,
        )
    return await _verify_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        shared_row=shared_row,
        action_type="bookkeeping.post_expense",
        entity_type="accounting_expense",
        entity_id=exp.id,
        live_payload=_expense_payload_snapshot(exp),
        executing_actor_id=ctx.user_id,
        expected_category=ReviewCategory.expense_approval,
    )


async def verify_manual_match_approval(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> ApprovalCheckResult:
    """Require persisted review approval on the bank transaction before manual match."""
    inp = BookkeepingApplyManualMatchToolInput.model_validate(validated_input)
    txn = await get_bank_transaction(
        session,
        organization_id=ctx.organization_id,
        bank_transaction_id=inp.bank_transaction_id,
    )
    if txn is None:
        raise NotFoundError(f"Bank transaction {inp.bank_transaction_id} was not found.")

    shared_row = await _find_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        action_type="bookkeeping.apply_manual_match",
        entity_type="bank_transaction",
        entity_id=txn.id,
        review_item_id=inp.review_item_id,
    )
    if shared_row is None:
        return ApprovalCheckResult(
            approved=False,
            reason=(
                "Canonical shared review_items approval is required before manual bank matching."
            ),
        )
    if (
        txn.is_reconciled
        or txn.unmatched_amount <= Decimal("0.00")
        or (inp.allocated_amount is not None and inp.allocated_amount > txn.unmatched_amount)
    ):
        return ApprovalCheckResult(
            approved=False,
            reason=(
                "Bank transaction has already been matched/reconciled or lacks unmatched balance."
            ),
            review_item_id=shared_row["id"],
        )
    return await _verify_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        shared_row=shared_row,
        action_type="bookkeeping.apply_manual_match",
        entity_type="bank_transaction",
        entity_id=txn.id,
        live_payload={
            "bank_transaction_id": str(inp.bank_transaction_id),
            "target_type": _enum_str(inp.target_type),
            "target_id": str(inp.target_id),
            "allocated_amount": str(inp.allocated_amount) if inp.allocated_amount else None,
            "post_settlement_journal": inp.post_settlement_journal,
        },
        executing_actor_id=ctx.user_id,
        expected_category=ReviewCategory.bank_reconciliation_approval,
    )


async def verify_batch_match_approval(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> ApprovalCheckResult:
    """Require persisted staff review approval before applying exact batch matches/settlements."""
    inp = BookkeepingApplyApprovedBankMatchesToolInput.model_validate(validated_input)
    acct = await get_bank_account(
        session, organization_id=ctx.organization_id, bank_account_id=inp.bank_account_id
    )
    if acct is None:
        raise NotFoundError(f"Bank account {inp.bank_account_id} was not found.")

    shared_row = await _find_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        action_type="bookkeeping.apply_approved_bank_matches",
        entity_type="reconciliation_session",
        entity_id=inp.bank_account_id,
        review_item_id=inp.review_item_id,
    )
    if shared_row is None:
        return ApprovalCheckResult(
            approved=False,
            reason=(
                f"Canonical shared review_items approval '{inp.review_item_id}' "
                "was not found for this organization."
            ),
        )
    if shared_row["entity_type"] not in ("reconciliation_session", "bank_transaction"):
        return ApprovalCheckResult(
            approved=False,
            reason="Review item must govern a reconciliation_session or bank_transaction.",
            review_item_id=shared_row["id"],
        )
    target_eid = (
        shared_row["entity_id"]
        if isinstance(shared_row["entity_id"], UUID)
        else UUID(str(shared_row["entity_id"]))
    )
    if shared_row["entity_type"] == "reconciliation_session":
        sess = await get_reconciliation_session(
            session, organization_id=ctx.organization_id, session_id=target_eid
        )
        if sess is None or sess.bank_account_id != inp.bank_account_id:
            return ApprovalCheckResult(
                approved=False,
                reason="Review item does not belong to the target bank_account_id.",
                review_item_id=shared_row["id"],
            )
        if sess.status == ReconciliationSessionStatus.completed:
            return ApprovalCheckResult(
                approved=False,
                reason="Target reconciliation session is already completed.",
                review_item_id=shared_row["id"],
            )
    elif shared_row["entity_type"] == "bank_transaction":
        txn = await get_bank_transaction(
            session, organization_id=ctx.organization_id, bank_transaction_id=target_eid
        )
        if txn is None or txn.bank_account_id != inp.bank_account_id:
            return ApprovalCheckResult(
                approved=False,
                reason="Review transaction does not belong to the target bank_account_id.",
                review_item_id=shared_row["id"],
            )
        if txn.is_reconciled or txn.unmatched_amount <= Decimal("0.00"):
            return ApprovalCheckResult(
                approved=False,
                reason="Target bank transaction has already been matched or reconciled.",
                review_item_id=shared_row["id"],
            )
    return await _verify_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        shared_row=shared_row,
        action_type="bookkeeping.apply_approved_bank_matches",
        entity_type=shared_row["entity_type"],
        entity_id=target_eid,
        live_payload={
            "bank_account_id": str(inp.bank_account_id),
            "period": inp.period,
            "post_settlement_journal": inp.post_settlement_journal,
        },
        executing_actor_id=ctx.user_id,
        expected_category=ReviewCategory.bank_reconciliation_approval,
    )


async def verify_adjustment_approval(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> ApprovalCheckResult:
    """Require persisted staff review approval before posting a bank-only adjustment journal."""
    inp = BookkeepingApproveAdjustmentToolInput.model_validate(validated_input)
    txn = await get_bank_transaction(
        session,
        organization_id=ctx.organization_id,
        bank_transaction_id=inp.bank_transaction_id,
    )
    if txn is None:
        raise NotFoundError(f"Bank transaction {inp.bank_transaction_id} was not found.")
    shared_row = await _find_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        action_type="bookkeeping.approve_adjustment",
        entity_type="bank_transaction",
        entity_id=txn.id,
        review_item_id=inp.review_item_id,
    )
    if shared_row is None:
        return ApprovalCheckResult(
            approved=False,
            reason=(
                "Canonical shared review_items approval is required before posting a bank "
                "adjustment."
            ),
        )
    if (
        txn.is_reconciled
        or txn.adjustment_journal_id is not None
        or txn.matched_amount > Decimal("0.00")
    ):
        return ApprovalCheckResult(
            approved=False,
            reason=(
                "Bank transaction already has active matches, an adjustment, or reconciliation "
                "lock."
            ),
            review_item_id=shared_row["id"],
        )
    return await _verify_shared_review_row(
        session,
        organization_id=ctx.organization_id,
        shared_row=shared_row,
        action_type="bookkeeping.approve_adjustment",
        entity_type="bank_transaction",
        entity_id=txn.id,
        live_payload={
            "bank_transaction_id": str(txn.id),
            "bank_account_id": str(txn.bank_account_id),
            "direction": txn.direction,
            "amount": f"{txn.amount:.2f}",
            "currency": txn.currency,
            "offset_account_id": str(inp.offset_account_id) if inp.offset_account_id else None,
        },
        executing_actor_id=ctx.user_id,
        expected_category=ReviewCategory.accounting_adjustment,
    )
