"""Deterministic HITL corrective reprocessing and review-gate evaluation helpers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import BadRequestError, ConflictError
from backend.db.bookkeeping.accounting import (
    get_accounting_expense,
    get_accounting_invoice,
    update_accounting_expense_fields,
)
from backend.db.bookkeeping.masters import acquire_org_advisory_lock
from backend.db.bookkeeping.tables import accounting_invoices_table
from backend.db.documents import user_profiles_table
from backend.db.runtime.reviews import supersede_review_with_new_proposal
from backend.db.runtime.tables import (
    acquire_runtime_advisory_lock,
    review_items_table,
    utcnow,
)
from backend.rules.bookkeeping.accounting_rules import quantize_money
from backend.schemas.accounting import (
    AccountingInvoiceCorrectionRequest,
    AccountingInvoiceWorkflowStatus,
    ExpenseClassification,
    ExpenseWorkflowStatus,
)
from backend.schemas.reviews import (
    ExtractionCorrectionRequest,
    ReviewCategory,
    ReviewLifecycleStatus,
    get_review_category_policy,
    infer_review_category,
)
from backend.schemas.shared.enums import Role
from backend.services.bookkeeping.accounting import correct_and_revalidate_invoice
from backend.services.document_intelligence import correct_document_extraction
from backend.tools.bookkeeping.approval import (
    _expense_payload_snapshot,
    _invoice_payload_snapshot,
)


@dataclass
class TaskReviewGateState:
    rejected_blockers: list[Mapping[str, Any]] = field(default_factory=list)
    discarded_entities: list[dict[str, str]] = field(default_factory=list)
    changes_requested: list[Mapping[str, Any]] = field(default_factory=list)
    info_requested: list[Mapping[str, Any]] = field(default_factory=list)
    open_pending: list[Mapping[str, Any]] = field(default_factory=list)


def evaluate_task_review_rows(reviews: list[Mapping[str, Any]]) -> TaskReviewGateState:
    """Evaluate canonical review chain state by target entity cleanly respecting policies."""
    gate = TaskReviewGateState()
    latest_by_target: dict[tuple[str, str, Any], Mapping[str, Any]] = {}
    for row in reviews:
        st = str(row["status"])
        if st == ReviewLifecycleStatus.changes_requested.value:
            gate.changes_requested.append(row)
        elif st == ReviewLifecycleStatus.information_requested.value:
            gate.info_requested.append(row)
        elif st in (ReviewLifecycleStatus.pending.value, ReviewLifecycleStatus.claimed.value):
            gate.open_pending.append(row)

        tkey = (str(row["action_type"]), str(row["entity_type"]), row["entity_id"])
        prev = latest_by_target.get(tkey)
        if prev is None or int(row["proposed_version"]) >= int(prev["proposed_version"]):
            latest_by_target[tkey] = row

    for rev in latest_by_target.values():
        st = str(rev["status"])
        if st in (
            ReviewLifecycleStatus.expired.value,
            ReviewLifecycleStatus.invalidated.value,
        ):
            gate.rejected_blockers.append(rev)
        elif st == ReviewLifecycleStatus.rejected.value:
            cat_str = str(rev.get("review_category") or ReviewCategory.general_bookkeeping.value)
            if cat_str == ReviewCategory.general_bookkeeping.value:
                cat_str = infer_review_category(
                    action_type=str(rev["action_type"]),
                    kind=str(rev["kind"]),
                    entity_type=str(rev["entity_type"]),
                ).value
            policy = get_review_category_policy(cat_str)
            dec = rev.get("decision") or {}
            disp = dec.get("disposition") if isinstance(dec, dict) else None
            if policy.rejection_behavior == "discard_if_explicit" and disp in (
                "discard",
                "exclude",
                "ignore",
            ):
                gate.discarded_entities.append(
                    {
                        "entity_type": str(rev["entity_type"]),
                        "entity_id": str(rev["entity_id"]),
                        "review_id": str(rev["id"]),
                    }
                )
            else:
                gate.rejected_blockers.append(rev)
    return gate


def _parse_change_map(decision: Mapping[str, Any] | None) -> tuple[str, dict[str, Any]]:
    dec = dict(decision or {})
    comments = str(dec.get("comments") or "Applied reviewer requested changes").strip()
    raw_changes = dec.get("changes") or []
    field_map: dict[str, Any] = {}
    for ch in raw_changes:
        if isinstance(ch, Mapping) and ch.get("field"):
            field_map[str(ch["field"]).strip()] = ch.get("requested_value")
    return comments, field_map


def _to_decimal(val: Any, *, field_name: str) -> Decimal:
    try:
        return quantize_money(Decimal(str(val)))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise BadRequestError(
            f"Invalid Decimal value for requested change '{field_name}'."
        ) from exc


async def _resolve_change_requester_staff(
    session: AsyncSession,
    *,
    decided_by: UUID | None,
) -> tuple[UUID, str]:
    if decided_by is None:
        raise ConflictError("Change-requested review lacks a deciding reviewer ID.")
    prof = (
        (
            await session.execute(
                sa.select(user_profiles_table).where(user_profiles_table.c.id == decided_by)
            )
        )
        .mappings()
        .first()
    )
    if (
        prof is None
        or not bool(prof["is_active"])
        or prof["role"] not in (Role.reviewer.value, Role.admin.value)
    ):
        raise ConflictError("Review requester staff profile is no longer active.")
    return decided_by, str(prof["role"])


async def reprocess_single_change_requested_review(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID,
    agent_run_id: UUID | None,
    settings: Settings | None = None,
) -> Mapping[str, Any]:
    """Deterministically apply requested field changes and emit an immutable v+1 review."""
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )

    row = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None or row["status"] != ReviewLifecycleStatus.changes_requested.value:
        raise ConflictError(f"Review item {review_id} is no longer in changes_requested state.")

    staff_uid, staff_role = await _resolve_change_requester_staff(
        session, decided_by=row.get("decided_by")
    )
    comments, changes = _parse_change_map(row.get("decision"))
    if not changes:
        raise BadRequestError("No structured field edits present on changes_requested review.")

    entity_type = str(row["entity_type"])
    entity_id = row["entity_id"]
    now = utcnow()
    new_payload: dict[str, Any]
    validation_result: dict[str, Any] = {}
    new_summary = str(row["summary"])

    if entity_type == "accounting_invoice":
        corr_kwargs: dict[str, Any] = {"reason": comments}
        allowed_invoice_fields = {
            "party_name",
            "party_gstin",
            "party_state_code",
            "place_of_supply",
            "invoice_number",
            "invoice_date",
            "due_date",
            "period",
            "currency",
            "is_reverse_charge",
            "taxable_total",
            "cgst_total",
            "sgst_total",
            "igst_total",
            "cess_total",
            "tcs_amount",
            "round_off",
            "grand_total",
        }
        for k, v in changes.items():
            if k in allowed_invoice_fields:
                corr_kwargs[k] = v
        corr_req = AccountingInvoiceCorrectionRequest.model_validate(corr_kwargs)
        corrected_inv = await correct_and_revalidate_invoice(
            session,
            organization_id=organization_id,
            invoice_id=entity_id,
            payload=corr_req,
            actor_user_id=staff_uid,
            actor_role=staff_role,
            sync_shared_review=False,
        )
        # Never auto-approve corrected proposal: v+1 requires explicit fresh human sign-off.
        await session.execute(
            sa.update(accounting_invoices_table)
            .where(
                accounting_invoices_table.c.id == entity_id,
                accounting_invoices_table.c.organization_id == organization_id,
            )
            .values(
                workflow_status=AccountingInvoiceWorkflowStatus.needs_review.value,
                reviewed_by=None,
                reviewed_at=None,
                updated_at=now,
            )
        )
        reloaded = await get_accounting_invoice(
            session, organization_id=organization_id, invoice_id=entity_id
        )
        target_inv = reloaded or corrected_inv
        new_payload = _invoice_payload_snapshot(target_inv)
        val_st = str(getattr(target_inv.validation_status, "value", target_inv.validation_status))
        validation_result = {
            "validation_status": val_st,
            "issues": list(target_inv.validation_issues),
        }
        new_summary = (
            f"Approve GL posting for revised invoice {target_inv.invoice_number} "
            f"(INR {target_inv.grand_total}, validation={val_st})"
        )
    elif entity_type == "accounting_expense":
        exp = await get_accounting_expense(
            session, organization_id=organization_id, expense_id=entity_id, for_update=True
        )
        if exp is None:
            raise ConflictError(f"Expense {entity_id} was not found for reprocessing.")
        updates: dict[str, Any] = {}
        if "expense_classification" in changes and changes["expense_classification"] is not None:
            cls_enum = ExpenseClassification(str(changes["expense_classification"]))
            updates["expense_classification"] = cls_enum.value
            updates["is_business_expense"] = cls_enum == ExpenseClassification.business
        if "expense_account_id" in changes and changes["expense_account_id"] is not None:
            updates["expense_account_id"] = UUID(str(changes["expense_account_id"]))
        if "vendor_name" in changes and changes["vendor_name"]:
            updates["vendor_name"] = str(changes["vendor_name"]).strip()[:200]
        if "expense_date" in changes and changes["expense_date"] is not None:
            dt = date.fromisoformat(str(changes["expense_date"]))
            updates["expense_date"] = dt
            updates["period"] = dt.strftime("%Y-%m")
        if "notes" in changes:
            updates["notes"] = str(changes["notes"])[:500] if changes["notes"] is not None else None

        taxable = _to_decimal(
            changes.get("taxable_amount", exp.taxable_amount), field_name="taxable_amount"
        )
        cgst = _to_decimal(changes.get("cgst_amount", exp.cgst_amount), field_name="cgst_amount")
        sgst = _to_decimal(changes.get("sgst_amount", exp.sgst_amount), field_name="sgst_amount")
        igst = _to_decimal(changes.get("igst_amount", exp.igst_amount), field_name="igst_amount")
        computed_total = quantize_money(taxable + cgst + sgst + igst)
        req_total = (
            _to_decimal(changes["total_amount"], field_name="total_amount")
            if "total_amount" in changes and changes["total_amount"] is not None
            else computed_total
        )
        if computed_total != req_total:
            raise BadRequestError(
                f"Expense line sum ({computed_total}) does not match total_amount ({req_total})."
            )
        updates["taxable_amount"] = taxable
        updates["cgst_amount"] = cgst
        updates["sgst_amount"] = sgst
        updates["igst_amount"] = igst
        updates["total_amount"] = req_total
        updates["workflow_status"] = ExpenseWorkflowStatus.needs_review.value

        updated_exp = await update_accounting_expense_fields(
            session,
            organization_id=organization_id,
            expense_id=entity_id,
            updates=updates,
            actor_user_id=staff_uid,
            actor_role=staff_role,
            event_type="expense.reprocessed",
            audit_details={"reason": comments, "review_id": str(review_id)},
        )
        new_payload = _expense_payload_snapshot(updated_exp)
        cls_val = str(
            getattr(
                updated_exp.expense_classification,
                "value",
                updated_exp.expense_classification,
            )
        )
        validation_result = {"expense_classification": cls_val, "total_amount": f"{req_total:.2f}"}
        new_summary = (
            f"Approve revised expense posting for {updated_exp.vendor_name} "
            f"(INR {updated_exp.total_amount})"
        )
    elif entity_type == "document_extraction":
        corr_kwargs = {"reason": comments}
        for k, v in changes.items():
            if k != "review_item_id":
                corr_kwargs[k] = v
        ext_corr = ExtractionCorrectionRequest.model_validate(corr_kwargs)
        updated_ext = await correct_document_extraction(
            session,
            organization_id=organization_id,
            extraction_id=entity_id,
            request=ext_corr,
            actor_user_id=staff_uid,
            actor_role=staff_role,
            settings=settings,
            exclude_review_id=review_id,
        )
        new_payload = dict(updated_ext.extracted_payload)
        validation_result = {
            "validation_status": updated_ext.validation_status.value,
            "errors": [e.model_dump(mode="json") for e in updated_ext.validation_errors],
            "warnings": [w.model_dump(mode="json") for w in updated_ext.validation_warnings],
        }
        new_summary = f"Review revalidated extraction ({updated_ext.doc_type.value})"
    else:
        immutable_keys = {
            "id",
            "organization_id",
            "bank_account_id",
            "bank_transaction_id",
            "amount",
            "currency",
        }
        new_payload = dict(row["proposed_payload"] or {})
        for k, v in changes.items():
            if k in immutable_keys:
                raise BadRequestError(f"Immutable review payload field '{k}' cannot be altered.")
            new_payload[k] = v
        validation_result = {"reprocessed_fields": sorted(changes.keys())}

    successor = await supersede_review_with_new_proposal(
        session,
        organization_id=organization_id,
        predecessor_review_id=review_id,
        new_proposed_payload=new_payload,
        summary=new_summary,
        validation_result=validation_result,
        change_reason=comments,
        correction_request=row.get("decision"),
        created_by=None,
        created_by_role="system",
        agent_run_id=agent_run_id,
    )
    return successor
