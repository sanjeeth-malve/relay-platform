"""Service layer orchestrating Indian GST readiness, return prep, reconciliation & HITL filing.

All tax calculations and GST validations are performed deterministically in
`backend.rules.gst.gst_compliance_rules` using verified accounting data fetched through
`BookkeepingLedgerReader`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    ValidationError,
)
from backend.db.bookkeeping.tables import (
    acquire_org_advisory_lock,
    ensure_active_client_exists,
    ensure_utc,
    utcnow,
)
from backend.db.runtime.reviews import (
    ReviewGoneError,
    create_or_get_review_item,
    invalidate_unconsumed_reviews_for_entity,
    verify_and_consume_review_approval,
)
from backend.db.runtime.tables import (
    acquire_runtime_advisory_lock,
    is_postgresql_session,
    review_items_table,
)
from backend.db.runtime.tools import (
    list_simulated_actions_for_task,
    record_runtime_audit_event,
    record_simulated_action,
    record_tool_execution_row,
)
from backend.db.tax.gst_returns import (
    create_filing_attempt_record,
    create_tax_reconciliation_with_discrepancies,
    get_filing_attempt_by_id,
    get_filing_attempt_by_idempotency,
    get_latest_tax_reconciliation,
    get_tax_period,
    get_tax_return_draft_by_id,
    list_filing_attempts_for_draft,
    list_tax_discrepancies,
    list_tax_return_drafts,
    save_versioned_tax_return_draft,
    update_filing_attempt_record,
    update_tax_discrepancy_resolution,
    update_tax_return_draft_state,
    upsert_tax_period,
)
from backend.db.tenancy import verify_staff_org_membership
from backend.integrations.gst_provider import (
    GSTFilingProvider,
    GSTProviderSubmissionResult,
    get_gst_filing_provider,
    resolve_trusted_live_provenance,
)
from backend.rules.gst.gst_compliance_rules import (
    GST_RULE_VERSION,
    assert_regular_gst_filing_scheme,
    build_gstr1_return_payload,
    build_gstr3b_return_payload,
    compute_canonical_tax_hash,
    reconcile_gst_period_data,
    resolve_tax_period_filing_frequency,
    validate_tax_period_data,
)
from backend.schemas.reviews import ReviewCategory, ReviewRiskLevel
from backend.schemas.shared.enums import Role
from backend.schemas.tax import (
    DiscrepancyResolutionStatus,
    DiscrepancySeverity,
    ExternalGstr2bRecord,
    FilingAttemptStatus,
    FilingDispatchState,
    GstPeriodSummaryResponse,
    Gstr1PayloadOut,
    Gstr3bPayloadOut,
    GstReadinessOut,
    GstReturnType,
    GstValidationReport,
    TaxAcknowledgementOut,
    TaxDiscrepancyOut,
    TaxFilingAttemptOut,
    TaxFilingWorkflowStatus,
    TaxReconciliationOut,
    TaxReturnDraftOut,
)
from backend.services.bookkeeping.ledger_reader import BookkeepingLedgerReader

TAX_RETURN_ACTION_TYPE = "tax.submit_gst_return"
TAX_RETURN_ENTITY_TYPE = "tax_return_draft"
_LOCKED_RETURN_STATUSES = frozenset(
    {
        TaxFilingWorkflowStatus.submitted.value,
        TaxFilingWorkflowStatus.submission_pending.value,
        TaxFilingWorkflowStatus.filed_and_acknowledged.value,
    }
)
_APPROVAL_REQUEST_BLOCKED_STATUSES = _LOCKED_RETURN_STATUSES | frozenset(
    {
        TaxFilingWorkflowStatus.validating.value,
        TaxFilingWorkflowStatus.awaiting_approval.value,
        TaxFilingWorkflowStatus.approved.value,
    }
)


async def _acquire_canonical_tax_review_locks(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID | None = None,
    with_review_lock: bool = True,
    with_filing_lock: bool = False,
    with_draft_lock: bool = True,
    with_period_lock: bool = True,
) -> None:
    """Enforce global deadlock-free PostgreSQL advisory lock order for tax & HITL paths.

    Canonical lock hierarchy (VER-NEW-02):
    1. Runtime advisory lock `review_items:<organization_id>`
    2. Runtime advisory lock `review_consume:<review_id>` (when review_id provided)
    3. Row locks on `review_items` (`FOR UPDATE`) — acquired by caller / `reviews.py`
    4. Org advisory lock `tax_filing:<organization_id>`
    5. Org advisory lock `tax_draft:<organization_id>`
    6. Org advisory lock `tax_period:<organization_id>`
    7. Row locks on `tax_return_drafts` -> `tax_filing_attempts` -> `tax_periods`
    """
    if with_review_lock:
        await acquire_runtime_advisory_lock(
            session, namespace="review_items", scope_key=str(organization_id)
        )
        if review_id is not None:
            await acquire_runtime_advisory_lock(
                session, namespace="review_consume", scope_key=str(review_id)
            )
    if with_filing_lock:
        await acquire_org_advisory_lock(
            session, namespace="tax_filing", organization_id=organization_id
        )
    if with_draft_lock:
        await acquire_org_advisory_lock(
            session, namespace="tax_draft", organization_id=organization_id
        )
    if with_period_lock:
        await acquire_org_advisory_lock(
            session, namespace="tax_period", organization_id=organization_id
        )


async def _run_scoped_tx(
    session: AsyncSession,
    fn: Callable[[], Awaitable[Any]],
    *,
    require_independent_tx: bool = False,
) -> Any:
    if session.in_transaction():
        if require_independent_tx and is_postgresql_session(session):
            raise ConflictError(
                "Operation requires an independent PostgreSQL transaction boundary "
                "(no active caller transaction before external provider dispatch)."
            )
        return await fn()
    async with session.begin():
        return await fn()


def build_tax_review_payload(draft: TaxReturnDraftOut) -> dict[str, Any]:
    """Build the canonical payload hashed & bound to `review_items` for HITL approval."""
    return {
        "tax_return_draft_id": str(draft.id),
        "organization_id": str(draft.organization_id),
        "period": draft.period,
        "return_type": draft.return_type.value,
        "version": int(draft.current_version),
        "payload_hash": draft.payload_hash,
        "rule_version": draft.rule_version,
        "payload": dict(draft.payload),
    }


def _assert_staff_actor(actor_role: str, *, action: str) -> None:
    if actor_role not in ("reviewer", "admin"):
        raise ForbiddenError(f"Only reviewer or admin staff may {action}.")


def _derive_draft_status(
    *,
    validation: GstValidationReport,
    open_critical_discrepancies: int,
    unposted_total: int,
) -> TaxFilingWorkflowStatus:
    if not validation.is_ready_for_filing or open_critical_discrepancies > 0:
        return TaxFilingWorkflowStatus.discrepancies_found
    if unposted_total > 0:
        return TaxFilingWorkflowStatus.awaiting_information
    return TaxFilingWorkflowStatus.draft


def _derive_period_status(
    *,
    existing_status: TaxFilingWorkflowStatus | None,
    drafts: list[TaxReturnDraftOut],
    readiness: GstReadinessOut,
) -> TaxFilingWorkflowStatus:
    if not drafts:
        if readiness.blockers or readiness.open_critical_discrepancies > 0:
            return TaxFilingWorkflowStatus.discrepancies_found
        if (
            readiness.draft_or_unposted_invoice_count > 0
            or readiness.draft_or_unposted_expense_count > 0
        ):
            return TaxFilingWorkflowStatus.awaiting_information
        return existing_status or TaxFilingWorkflowStatus.draft

    statuses = {d.status for d in drafts}
    if all(s == TaxFilingWorkflowStatus.filed_and_acknowledged for s in statuses):
        return TaxFilingWorkflowStatus.filed_and_acknowledged
    if TaxFilingWorkflowStatus.filing_failed in statuses:
        return TaxFilingWorkflowStatus.filing_failed
    if TaxFilingWorkflowStatus.submission_pending in statuses:
        return TaxFilingWorkflowStatus.submission_pending
    if TaxFilingWorkflowStatus.submitted in statuses:
        return TaxFilingWorkflowStatus.submitted
    if TaxFilingWorkflowStatus.discrepancies_found in statuses:
        return TaxFilingWorkflowStatus.discrepancies_found
    if TaxFilingWorkflowStatus.awaiting_information in statuses:
        return TaxFilingWorkflowStatus.awaiting_information
    if TaxFilingWorkflowStatus.awaiting_approval in statuses:
        return TaxFilingWorkflowStatus.awaiting_approval
    if TaxFilingWorkflowStatus.approved in statuses:
        return TaxFilingWorkflowStatus.approved
    return TaxFilingWorkflowStatus.draft


async def _load_period_inputs(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
) -> dict[str, Any]:
    await ensure_active_client_exists(session, organization_id)
    reader = BookkeepingLedgerReader(session)
    org_profile = await reader.get_organization_identity(organization_id)
    invoices = await reader.list_posted_invoices_for_tax(organization_id, period)
    expenses = await reader.list_posted_expenses_for_tax(organization_id, period)
    unposted_inv, unposted_exp = await reader.get_unposted_document_counts(organization_id, period)
    period_status = await reader.get_period_status(organization_id, period)
    fin_period_id = await reader.get_financial_period_id(organization_id, period)
    recon_count = await reader.get_period_reconciliation_count(organization_id, period)
    gl_totals = await reader.get_gst_tax_ledger_totals(organization_id, period)
    gl_out_tax = Decimal(gl_totals["gl_net_output_gst"])
    gl_in_tax = Decimal(gl_totals["gl_net_input_gst"])

    if org_profile is None:
        from backend.schemas.tax import OrganizationTaxProfile

        org_profile = OrganizationTaxProfile(
            organization_id=organization_id,
            name="Unknown Organization",
            gstin=None,
            state_code="29",
        )
    bookkeeping_period_status = (
        "closed"
        if period_status.is_closed
        else ("open" if period_status.has_period_record else "not_initialized")
    )

    validation = validate_tax_period_data(
        period=period,
        org_profile=org_profile,
        invoices=invoices,
        expenses=expenses,
        period_status=period_status,
        unposted_invoice_count=unposted_inv,
        unposted_expense_count=unposted_exp,
    )
    discrepancies = await list_tax_discrepancies(
        session,
        organization_id=organization_id,
        period=period,
        only_latest_reconciliation=True,
    )
    open_crit_disc = sum(
        1
        for d in discrepancies
        if d.severity == DiscrepancySeverity.critical
        and d.resolution_status == DiscrepancyResolutionStatus.open
    )
    blocking = [i for i in validation.issues if i.severity == DiscrepancySeverity.critical]
    warnings = [i for i in validation.issues if i.severity != DiscrepancySeverity.critical]
    sales_count = sum(1 for inv in invoices if inv.direction == "sales")
    purchase_count = sum(1 for inv in invoices if inv.direction == "purchase")

    readiness = GstReadinessOut(
        organization_id=organization_id,
        period=period,
        organization_gstin=org_profile.gstin,
        state_code=org_profile.state_code,
        filing_frequency=org_profile.filing_frequency,
        bookkeeping_period_status=bookkeeping_period_status,
        reconciliation_completed_count=recon_count,
        posted_sales_count=sales_count,
        posted_purchase_count=purchase_count,
        posted_expense_count=len(expenses),
        draft_or_unposted_invoice_count=unposted_inv,
        draft_or_unposted_expense_count=unposted_exp,
        open_critical_discrepancies=open_crit_disc,
        is_ready_for_preparation=len(blocking) == 0,
        ready_to_approve=len(blocking) == 0 and open_crit_disc == 0,
        blockers=[i.message for i in blocking],
        warnings=[i.message for i in warnings],
    )
    return {
        "org_profile": org_profile,
        "invoices": invoices,
        "expenses": expenses,
        "period_status": period_status,
        "fin_period_id": fin_period_id,
        "gl_out_tax": gl_out_tax,
        "gl_in_tax": gl_in_tax,
        "validation": validation,
        "readiness": readiness,
        "open_critical_discrepancies": open_crit_disc,
        "unposted_total": unposted_inv + unposted_exp,
    }


async def get_gst_readiness(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    persist_period: bool = False,
) -> GstReadinessOut:
    """Assess deterministic GST filing readiness for a tenant & period."""
    data = await _load_period_inputs(session, organization_id=organization_id, period=period)
    readiness: GstReadinessOut = data["readiness"]
    fin_period_id: UUID | None = data["fin_period_id"]
    org_profile = data["org_profile"]

    if persist_period:
        tax_period_freq = resolve_tax_period_filing_frequency(org_profile.filing_frequency)
        if tax_period_freq is not None:
            existing_drafts = await list_tax_return_drafts(
                session, organization_id=organization_id, period=period
            )
            derived_status = _derive_period_status(
                existing_status=None, drafts=existing_drafts, readiness=readiness
            )
            await upsert_tax_period(
                session,
                organization_id=organization_id,
                period=period,
                financial_period_id=fin_period_id,
                filing_frequency=tax_period_freq,
                status=derived_status,
                gstin_snapshot=org_profile.gstin,
                readiness_snapshot=readiness.model_dump(mode="json"),
            )
    return readiness


async def run_gst_reconciliation(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    gstr2b_records: list[ExternalGstr2bRecord] | None = None,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> TaxReconciliationOut:
    """Reconcile books vs GL tax accounts (and optional GSTR-2B import) deterministically."""
    del actor_role
    data = await _load_period_inputs(session, organization_id=organization_id, period=period)
    org_profile = data["org_profile"]
    try:
        assert_regular_gst_filing_scheme(org_profile.filing_frequency)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    invoices = data["invoices"]
    expenses = data["expenses"]
    gl_out_tax: Decimal = data["gl_out_tax"]
    gl_in_tax: Decimal = data["gl_in_tax"]
    imported = list(gstr2b_records or [])

    gstr1_payload, _ = build_gstr1_return_payload(
        period=period,
        org_profile=org_profile,
        invoices=invoices,
    )
    gstr3b_payload, _ = build_gstr3b_return_payload(
        period=period,
        org_profile=org_profile,
        invoices=invoices,
        expenses=expenses,
        gstr1_payload=gstr1_payload,
        gl_net_output_gst=gl_out_tax,
        gl_net_input_gst=gl_in_tax,
    )
    raw_discrepancies, summary = reconcile_gst_period_data(
        org_profile=org_profile,
        period=period,
        invoices=invoices,
        expenses=expenses,
        gl_net_output_gst=gl_out_tax,
        gl_net_input_gst=gl_in_tax,
        gstr2b_records=imported,
    )

    disc_dicts = [
        {
            "source_record_type": item.source_record_type,
            "source_record_id": item.source_record_id,
            "category": item.category,
            "expected_value": item.expected_value,
            "actual_value": item.actual_value,
            "difference_amount": item.difference_amount,
            "severity": item.severity.value,
            "explanation": item.explanation,
            "suggested_resolution": item.suggested_resolution,
        }
        for item in raw_discrepancies
    ]
    source_type = "gstr2b_import" if imported else "bookkeeping_only"
    portal_snapshot = (
        {"gstr2b_records": [r.model_dump(mode="json") for r in imported]} if imported else None
    )

    recon = await create_tax_reconciliation_with_discrepancies(
        session,
        organization_id=organization_id,
        period=period,
        source_type=source_type,
        rule_version=GST_RULE_VERSION,
        summary=summary,
        portal_snapshot=portal_snapshot,
        discrepancy_rows=disc_dicts,
        actor_user_id=actor_user_id,
    )
    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=None,
        actor_user_id=actor_user_id,
        actor_role=None,
        event_type="tax.reconciliation_completed",
        entity_type="tax_reconciliation",
        entity_id=recon.id,
        details={
            "period": period,
            "source_type": source_type,
            "discrepancy_count": recon.discrepancy_count,
            "critical_discrepancy_count": recon.critical_discrepancy_count,
        },
    )
    return recon


async def resolve_gst_discrepancy(
    session: AsyncSession,
    *,
    organization_id: UUID,
    discrepancy_id: UUID,
    resolution_status: DiscrepancyResolutionStatus,
    resolution_notes: str | None,
    actor_user_id: UUID,
    actor_role: str,
) -> TaxDiscrepancyOut:
    """Resolve, acknowledge, or ignore a GST reconciliation discrepancy with audit trail."""
    _assert_staff_actor(actor_role, action="resolve GST discrepancies")
    if resolution_status != DiscrepancyResolutionStatus.open and not (
        resolution_notes and resolution_notes.strip()
    ):
        raise BadRequestError("Resolution notes are required when updating discrepancy status.")

    updated = await update_tax_discrepancy_resolution(
        session,
        organization_id=organization_id,
        discrepancy_id=discrepancy_id,
        resolution_status=resolution_status,
        resolution_notes=resolution_notes.strip() if resolution_notes else None,
        resolved_by=actor_user_id,
    )
    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=None,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="tax.discrepancy_resolved",
        entity_type="tax_discrepancy",
        entity_id=updated.id,
        details={
            "period": updated.period,
            "resolution_status": updated.resolution_status.value,
            "category": updated.category,
        },
    )
    return updated


async def prepare_gstr1_return(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    change_reason: str = "Deterministic GSTR-1 return generation",
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> TaxReturnDraftOut:
    """Prepare and persist a versioned GSTR-1 return draft from verified books."""
    return await _prepare_return_draft(
        session,
        organization_id=organization_id,
        period=period,
        return_type=GstReturnType.gstr_1,
        change_reason=change_reason,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def prepare_gstr3b_return(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    change_reason: str = "Deterministic GSTR-3B return generation",
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> TaxReturnDraftOut:
    """Prepare and persist a versioned GSTR-3B return draft from verified books & GL."""
    return await _prepare_return_draft(
        session,
        organization_id=organization_id,
        period=period,
        return_type=GstReturnType.gstr_3b,
        change_reason=change_reason,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def _prepare_return_draft(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    return_type: GstReturnType,
    change_reason: str,
    actor_user_id: UUID | None,
    actor_role: str | None,
) -> TaxReturnDraftOut:
    data = await _load_period_inputs(session, organization_id=organization_id, period=period)
    org_profile = data["org_profile"]
    try:
        tax_period_freq = assert_regular_gst_filing_scheme(org_profile.filing_frequency)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    invoices = data["invoices"]
    expenses = data["expenses"]
    fin_period_id: UUID | None = data["fin_period_id"]
    readiness: GstReadinessOut = data["readiness"]
    validation: GstValidationReport = data["validation"]

    gstr1_payload, gstr1_trace = build_gstr1_return_payload(
        period=period,
        org_profile=org_profile,
        invoices=invoices,
    )
    if return_type == GstReturnType.gstr_1:
        payload_dict = gstr1_payload.model_dump(mode="json")
        trace = gstr1_trace
    else:
        gstr3b_payload, gstr3b_trace = build_gstr3b_return_payload(
            period=period,
            org_profile=org_profile,
            invoices=invoices,
            expenses=expenses,
            gstr1_payload=gstr1_payload,
            gl_net_output_gst=data["gl_out_tax"],
            gl_net_input_gst=data["gl_in_tax"],
        )
        payload_dict = gstr3b_payload.model_dump(mode="json")
        trace = gstr3b_trace

    payload_hash = compute_canonical_tax_hash(payload_dict)
    target_status = _derive_draft_status(
        validation=validation,
        open_critical_discrepancies=data["open_critical_discrepancies"],
        unposted_total=data["unposted_total"],
    )

    await _acquire_canonical_tax_review_locks(
        session,
        organization_id=organization_id,
        with_review_lock=True,
        with_filing_lock=False,
        with_draft_lock=True,
        with_period_lock=True,
    )
    tax_period = await upsert_tax_period(
        session,
        organization_id=organization_id,
        period=period,
        financial_period_id=fin_period_id,
        filing_frequency=tax_period_freq,
        gstin_snapshot=org_profile.gstin,
        readiness_snapshot=readiness.model_dump(mode="json"),
        last_prepared_at=utcnow(),
    )

    draft, version_bumped = await save_versioned_tax_return_draft(
        session,
        organization_id=organization_id,
        tax_period_id=tax_period.id,
        period=period,
        return_type=return_type,
        status=target_status,
        payload_hash=payload_hash,
        rule_version=GST_RULE_VERSION,
        payload=payload_dict,
        validation_report=validation.model_dump(mode="json"),
        calculation_trace=trace,
        change_reason=change_reason,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )

    if version_bumped:
        await invalidate_unconsumed_reviews_for_entity(
            session,
            organization_id=organization_id,
            entity_type=TAX_RETURN_ENTITY_TYPE,
            entity_id=draft.id,
            action_type=TAX_RETURN_ACTION_TYPE,
            reason="gst_return_draft_regenerated",
            actor_user_id=actor_user_id,
        )

    all_drafts = await list_tax_return_drafts(
        session, organization_id=organization_id, period=period
    )
    await upsert_tax_period(
        session,
        organization_id=organization_id,
        period=period,
        status=_derive_period_status(
            existing_status=tax_period.status, drafts=all_drafts, readiness=readiness
        ),
        readiness_snapshot=readiness.model_dump(mode="json"),
    )
    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=None,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type=f"tax.{return_type.value}_prepared",
        entity_type=TAX_RETURN_ENTITY_TYPE,
        entity_id=draft.id,
        details={
            "period": period,
            "version": draft.current_version,
            "payload_hash": draft.payload_hash,
            "status": draft.status.value,
            "version_bumped": version_bumped,
        },
    )
    return draft


async def validate_tax_return_draft(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> TaxReturnDraftOut:
    """Re-run deterministic validation checks for an existing draft without inventing edits."""
    del actor_user_id, actor_role
    await _acquire_canonical_tax_review_locks(
        session,
        organization_id=organization_id,
        with_review_lock=False,
        with_filing_lock=False,
        with_draft_lock=True,
        with_period_lock=True,
    )
    draft = await get_tax_return_draft_by_id(
        session, organization_id=organization_id, draft_id=draft_id, for_update=True
    )
    if draft.status.value in _APPROVAL_REQUEST_BLOCKED_STATUSES:
        return draft

    data = await _load_period_inputs(session, organization_id=organization_id, period=draft.period)
    validation: GstValidationReport = data["validation"]
    new_status = _derive_draft_status(
        validation=validation,
        open_critical_discrepancies=data["open_critical_discrepancies"],
        unposted_total=data["unposted_total"],
    )
    return await update_tax_return_draft_state(
        session,
        organization_id=organization_id,
        draft_id=draft.id,
        status=new_status,
        validation_report=validation.model_dump(mode="json"),
    )


async def request_gst_return_approval(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    task_id: UUID | None = None,
    summary: str | None = None,
) -> tuple[TaxReturnDraftOut, dict[str, Any]]:
    """Create canonical HITL review item bound to the return draft's version and payload hash."""
    del actor_role
    # Read non-locked review link only to determine canonical lock scope, then acquire locks
    # in canonical order (`review_items` -> `tax_filing` -> `tax_draft` -> `tax_period` -> row).
    prelim_draft = await get_tax_return_draft_by_id(
        session, organization_id=organization_id, draft_id=draft_id, for_update=False
    )
    await _acquire_canonical_tax_review_locks(
        session,
        organization_id=organization_id,
        review_id=prelim_draft.review_item_id,
        with_review_lock=True,
        with_filing_lock=True,
        with_draft_lock=True,
        with_period_lock=True,
    )
    # Lock existing review_items row BEFORE tax_return_drafts FOR UPDATE (VER-NEW-02).
    if prelim_draft.review_item_id is not None:
        await session.execute(
            sa.select(review_items_table.c.id)
            .where(
                review_items_table.c.organization_id == organization_id,
                review_items_table.c.id == prelim_draft.review_item_id,
            )
            .with_for_update()
        )

    draft = await get_tax_return_draft_by_id(
        session, organization_id=organization_id, draft_id=draft_id, for_update=True
    )
    if draft.status.value in _APPROVAL_REQUEST_BLOCKED_STATUSES:
        raise ConflictError(
            f"Draft {draft_id} is already in status '{draft.status.value}' "
            "and cannot request approval."
        )
    if draft.status == TaxFilingWorkflowStatus.filing_failed and draft.review_item_id is not None:
        existing_rev = (
            (
                await session.execute(
                    sa.select(review_items_table).where(
                        review_items_table.c.organization_id == organization_id,
                        review_items_table.c.id == draft.review_item_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if existing_rev is not None:
            exp_at = ensure_utc(existing_rev.get("expires_at"))
            now_chk = utcnow()
            is_unexpired = exp_at is None or exp_at > now_chk
            if (
                existing_rev.get("consumed_at") is None
                and str(existing_rev.get("status")) in ("approved", "modified")
                and int(existing_rev.get("proposed_version") or 0) == draft.current_version
                and is_unexpired
            ):
                raise ConflictError(
                    f"Draft {draft_id} already has an active approved HITL review item; "
                    "retry submission with a fresh idempotency_key instead."
                )

    prior_attempts = await list_filing_attempts_for_draft(
        session, organization_id=organization_id, draft_id=draft.id
    )
    for prev in prior_attempts:
        if prev.version_number == draft.current_version and prev.status in (
            FilingAttemptStatus.pending,
            FilingAttemptStatus.uncertain,
            FilingAttemptStatus.submitted,
            FilingAttemptStatus.acknowledged,
        ):
            raise ConflictError(
                f"Draft {draft_id} v{draft.current_version} has an active or completed "
                f"filing attempt ({prev.status.value}) and cannot request approval."
            )

    data = await _load_period_inputs(session, organization_id=organization_id, period=draft.period)
    validation: GstValidationReport = data["validation"]
    blocking: list[str] = data["readiness"].blockers
    open_crit: int = data["open_critical_discrepancies"]
    if blocking or open_crit > 0:
        raise ValidationError(
            "Cannot submit GST return draft for approval while blocking validation errors "
            "or open critical reconciliation discrepancies remain.",
            details={
                "blocking_error_count": len(blocking),
                "open_critical_discrepancies": open_crit,
                "first_error": blocking[0] if blocking else None,
            },
        )

    # Confirm payload matches latest deterministic computation before locking review hash.
    if draft.return_type == GstReturnType.gstr_1:
        fresh_g1, _ = build_gstr1_return_payload(
            period=draft.period, org_profile=data["org_profile"], invoices=data["invoices"]
        )
        fresh_hash = compute_canonical_tax_hash(fresh_g1.model_dump(mode="json"))
    else:
        fresh_g1, _ = build_gstr1_return_payload(
            period=draft.period, org_profile=data["org_profile"], invoices=data["invoices"]
        )
        fresh_g3b, _ = build_gstr3b_return_payload(
            period=draft.period,
            org_profile=data["org_profile"],
            invoices=data["invoices"],
            expenses=data["expenses"],
            gstr1_payload=fresh_g1,
            gl_net_output_gst=data["gl_out_tax"],
            gl_net_input_gst=data["gl_in_tax"],
        )
        fresh_hash = compute_canonical_tax_hash(fresh_g3b.model_dump(mode="json"))

    if fresh_hash != draft.payload_hash:
        raise ConflictError(
            f"{draft.return_type.value.upper()} draft v{draft.current_version} is stale relative "
            "to verified bookkeeping records; regenerate the draft before requesting approval."
        )

    review_payload = build_tax_review_payload(draft)
    review_summary = summary or (
        f"Approve {draft.return_type.value.upper()} return for {draft.period} "
        f"(v{draft.current_version})"
    )
    evidence = {
        "period": draft.period,
        "return_type": draft.return_type.value,
        "version": draft.current_version,
        "payload_hash": draft.payload_hash,
        "rule_version": draft.rule_version,
        "calculation_trace": draft.calculation_trace,
        "validation_summary": {
            "is_ready_for_filing": validation.is_ready_for_filing,
            "blocking_error_count": validation.blocking_error_count,
            "warning_count": validation.warning_count,
        },
    }
    review_row, _ = await create_or_get_review_item(
        session,
        organization_id=organization_id,
        action_type=TAX_RETURN_ACTION_TYPE,
        entity_type=TAX_RETURN_ENTITY_TYPE,
        entity_id=draft.id,
        kind="tax_return_approval",
        review_category=ReviewCategory.gst_return_approval,
        risk_level=ReviewRiskLevel.consequential,
        title=review_summary,
        summary=review_summary,
        explanation=(
            f"Statutory Indian GST return filing action for {draft.return_type.value.upper()} "
            f"period {draft.period}. Requires independent staff approval before dispatch."
        ),
        evidence=evidence,
        suggested_action=f"Verify figures and approve {TAX_RETURN_ACTION_TYPE} for {draft.period}.",
        proposed_payload=review_payload,
        requested_by=actor_user_id,
        task_id=task_id,
        validation_result=validation.model_dump(mode="json"),
        change_reason=(
            f"Approval requested for {draft.return_type.value.upper()} v{draft.current_version}"
        ),
    )

    updated_draft = await update_tax_return_draft_state(
        session,
        organization_id=organization_id,
        draft_id=draft.id,
        status=TaxFilingWorkflowStatus.awaiting_approval,
        review_item_id=review_row["id"],
        keep_existing_review_item=False,
        validation_report=validation.model_dump(mode="json"),
    )
    await upsert_tax_period(
        session,
        organization_id=organization_id,
        period=draft.period,
        status=TaxFilingWorkflowStatus.awaiting_approval,
    )
    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        actor_user_id=actor_user_id,
        actor_role=None,
        event_type="tax.approval_requested",
        entity_type=TAX_RETURN_ENTITY_TYPE,
        entity_id=draft.id,
        details={
            "period": draft.period,
            "return_type": draft.return_type.value,
            "version": draft.current_version,
            "review_item_id": str(review_row["id"]),
        },
    )
    return updated_draft, dict(review_row)


async def sync_tax_return_draft_on_review_approved(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
    review_item_id: UUID,
) -> None:
    """Sync draft status cleanly when canonical `approve_review_item` approves a GST return.

    Caller (`reviews.py`) already holds `review_items` advisory + row lock; acquire tax
    advisory locks in canonical order before locking `tax_return_drafts` / `tax_periods`.
    """
    await _acquire_canonical_tax_review_locks(
        session,
        organization_id=organization_id,
        with_review_lock=False,
        with_filing_lock=True,
        with_draft_lock=True,
        with_period_lock=True,
    )
    draft = await get_tax_return_draft_by_id(
        session, organization_id=organization_id, draft_id=draft_id, for_update=True
    )
    if draft.status in (
        TaxFilingWorkflowStatus.draft,
        TaxFilingWorkflowStatus.awaiting_approval,
    ):
        await update_tax_return_draft_state(
            session,
            organization_id=organization_id,
            draft_id=draft.id,
            status=TaxFilingWorkflowStatus.approved,
            review_item_id=review_item_id,
            keep_existing_review_item=False,
        )
        await upsert_tax_period(
            session,
            organization_id=organization_id,
            period=draft.period,
            status=TaxFilingWorkflowStatus.approved,
        )


async def sync_tax_return_draft_on_review_rejected(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
) -> None:
    """Revert draft cleanly to blocked/discrepancies state on HITL rejection."""
    await _acquire_canonical_tax_review_locks(
        session,
        organization_id=organization_id,
        with_review_lock=False,
        with_filing_lock=True,
        with_draft_lock=True,
        with_period_lock=True,
    )
    draft = await get_tax_return_draft_by_id(
        session, organization_id=organization_id, draft_id=draft_id, for_update=True
    )
    if draft.status.value not in _LOCKED_RETURN_STATUSES:
        await update_tax_return_draft_state(
            session,
            organization_id=organization_id,
            draft_id=draft.id,
            status=TaxFilingWorkflowStatus.discrepancies_found,
        )
        all_drafts = await list_tax_return_drafts(
            session, organization_id=organization_id, period=draft.period
        )
        await upsert_tax_period(
            session,
            organization_id=organization_id,
            period=draft.period,
            status=TaxFilingWorkflowStatus.discrepancies_found
            if any(d.status == TaxFilingWorkflowStatus.discrepancies_found for d in all_drafts)
            else draft.status,
        )


def _derive_dispatch_state_for_attempt_status(status: str) -> FilingDispatchState:
    return {
        "acknowledged": FilingDispatchState.acknowledged,
        "submitted": FilingDispatchState.provider_accepted,
        "uncertain": FilingDispatchState.uncertain_reconcile_required,
        "failed": FilingDispatchState.provider_rejected,
    }.get(status, FilingDispatchState.uncertain_reconcile_required)


async def _ensure_task_simulated_action(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID | None,
    attempt_id: UUID,
    draft: TaxReturnDraftOut,
    is_live: bool,
    provider_name: str,
    status_str: str,
    provider_reference_id: str | None,
    acknowledgement_number: str | None,
    actor_user_id: UUID,
) -> None:
    """Record `simulated_actions` only when task_id is present and provenance is non-live.

    `SimulatedAction` wire model requires a non-null `task_id`; direct UI/API calls
    without a task persist durable `tax_filing_attempts` + `audit_events` instead.
    Idempotent by `attempt_id` across crash recovery/polling retries.
    """
    if is_live or task_id is None:
        return
    existing = await list_simulated_actions_for_task(
        session, organization_id=organization_id, task_id=task_id
    )
    if any((item.payload or {}).get("attempt_id") == str(attempt_id) for item in existing):
        return
    await record_simulated_action(
        session,
        organization_id=organization_id,
        task_id=task_id,
        kind="tax.gst_return_submission_mock",
        payload={
            "draft_id": str(draft.id),
            "attempt_id": str(attempt_id),
            "period": draft.period,
            "return_type": draft.return_type.value,
            "version": draft.current_version,
            "payload_hash": draft.payload_hash,
            "provider_name": provider_name,
            "is_live_statutory_filing": False,
            "status": status_str,
            "provider_reference_id": provider_reference_id,
            "acknowledgement_number": acknowledgement_number,
        },
        created_by=actor_user_id,
    )


async def submit_gst_return_filing(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
    idempotency_key: str,
    actor_user_id: UUID,
    actor_role: str,
    review_id: UUID | None = None,
    expected_version: int | None = None,
    expected_payload_hash: str | None = None,
    provider_mode: str | None = None,
    simulated_provider_mode: str = "success",
    provider: GSTFilingProvider | None = None,
    task_id: UUID | None = None,
    tool_execution_id: UUID | None = None,
    consume_review: bool = True,
    fault_injector: Callable[[str], None] | None = None,
    auth_mode: Literal["dev", "prod"] | None = None,
) -> tuple[TaxFilingAttemptOut, TaxReturnDraftOut]:
    """Two-transaction durable GST filing dispatch with canonical locking and HITL consumption.

    Protocol (VER-NEW-01 & VER-NEW-02):
    - Transaction A (Prepare & Reserve): acquires locks in canonical order
      (`review_items` -> `review_consume` -> `review_items` row -> `tax_filing` ->
      `tax_draft` -> `tax_period` -> `tax_return_drafts` row), validates draft/hash/
      idempotency/readiness/approval (`consume=False`), persists `tax_filing_attempts`
      in `status='pending'` / `dispatch_state='intent_reserved'` with durable request
      metadata, moves draft/period to `'submission_pending'`, and COMMITS before external I/O.
    - External Precheck (`authenticate`, `validate_return`): unlocked. Definite precheck
      rejection runs Transaction B failure persistence preserving HITL approval.
    - Micro-Transaction A2: transitions attempt to `dispatch_state='dispatching'` before HTTP
      submit so pre-dispatch crash vs active-dispatch crash is durably distinguishable.
    - External Dispatch (`submit_return`): unlocked, using durable `idempotency_key`.
    - Transaction B (Reconcile): acquires canonical locks, persists attempt/draft/period
      outcome and trusted `is_live_statutory_filing` provenance, consumes HITL approval ONLY
      when dispatched (`submitted` / `uncertain` / `acknowledged`), and writes audit records.
    """
    _assert_staff_actor(actor_role, action="submit GST returns for filing")
    clean_idem = idempotency_key.strip()
    if len(clean_idem) < 4:
        raise BadRequestError("idempotency_key must be at least 4 characters.")

    # Fail-closed provider resolution BEFORE acquiring or modifying persistent state
    active_provider = provider or get_gst_filing_provider(
        mode=provider_mode,
        mock_scenario=simulated_provider_mode,  # type: ignore[arg-type]
    )
    trusted_is_live = resolve_trusted_live_provenance(active_provider)

    tx_holder: dict[str, Any] = {}

    async def _tx_a_prepare_and_reserve() -> tuple[TaxFilingAttemptOut, TaxReturnDraftOut] | None:
        if auth_mode == "prod":
            await verify_staff_org_membership(
                session,
                user_id=actor_user_id,
                expected_role=Role(actor_role),
                organization_id=organization_id,
                for_share=True,
            )
        # Resolve target review ID non-lockingly first, then enforce strict canonical lock order
        prelim_draft = await get_tax_return_draft_by_id(
            session, organization_id=organization_id, draft_id=draft_id, for_update=False
        )
        prelim_review_id = review_id or prelim_draft.review_item_id
        await _acquire_canonical_tax_review_locks(
            session,
            organization_id=organization_id,
            review_id=prelim_review_id,
            with_review_lock=True,
            with_filing_lock=True,
            with_draft_lock=True,
            with_period_lock=True,
        )

        # Idempotency check BEFORE locking/touching review consumption or failing on version!
        existing_idem = await get_filing_attempt_by_idempotency(
            session, organization_id=organization_id, idempotency_key=clean_idem
        )
        if existing_idem is not None:
            if existing_idem.tax_return_draft_id != prelim_draft.id:
                raise ConflictError("idempotency_key is already bound to a different return draft.")
            if existing_idem.request_payload_hash != prelim_draft.payload_hash:
                raise ConflictError("idempotency_key was reused with a modified return payload.")
            if existing_idem.status == FilingAttemptStatus.uncertain:
                raise ConflictError(
                    "Previous filing attempt is in 'uncertain' state after upstream timeout. "
                    "Do not auto-retry blind submission; call filing status poll first."
                )
            if existing_idem.status == FilingAttemptStatus.pending:
                raise ConflictError(
                    f"Filing attempt {existing_idem.id} for idempotency_key '{clean_idem}' "
                    f"is already pending ({existing_idem.dispatch_state.value}); reconcile via "
                    "filing status poll before any retry."
                )
            if existing_idem.status == FilingAttemptStatus.failed:
                raise ConflictError(
                    f"Previous filing attempt {existing_idem.id} with idempotency_key "
                    f"'{clean_idem}' failed ({existing_idem.error_code or 'PROVIDER_ERROR'}); "
                    "supply a fresh idempotency_key to retry submission."
                )
            return existing_idem, prelim_draft

        # Lock review item row FIRST if we have one (strict VER-NEW-02: review row -> draft row)
        if prelim_review_id is not None:
            await session.execute(
                sa.select(review_items_table.c.id)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.id == prelim_review_id,
                )
                .with_for_update()
            )

        draft = await get_tax_return_draft_by_id(
            session, organization_id=organization_id, draft_id=draft_id, for_update=True
        )
        target_version = expected_version if expected_version is not None else draft.current_version
        if target_version != draft.current_version:
            raise ConflictError(
                f"Requested filing version {target_version} does not match current draft version "
                f"{draft.current_version}."
            )
        if expected_payload_hash is not None and expected_payload_hash != draft.payload_hash:
            raise ConflictError(
                "Requested filing payload hash does not match current persisted draft payload hash."
            )

        prior_attempts = await list_filing_attempts_for_draft(
            session, organization_id=organization_id, draft_id=draft.id
        )
        for prev in prior_attempts:
            if prev.version_number != draft.current_version:
                continue
            if prev.status == FilingAttemptStatus.uncertain:
                raise ConflictError(
                    f"Filing attempt {prev.id} for draft v{draft.current_version} is in "
                    "'uncertain' state; poll its status before initiating any new filing attempt."
                )
            if prev.status in (
                FilingAttemptStatus.pending,
                FilingAttemptStatus.submitted,
                FilingAttemptStatus.acknowledged,
            ):
                raise ConflictError(
                    f"Draft v{draft.current_version} already has an active or completed "
                    f"attempt ({prev.status.value})."
                )

        if draft.status.value in _LOCKED_RETURN_STATUSES:
            raise ConflictError(f"Draft {draft.id} is already in status '{draft.status.value}'.")

        # Validate blocking errors & open critical discrepancies fail-closed
        data = await _load_period_inputs(
            session, organization_id=organization_id, period=draft.period
        )
        if data["readiness"].blockers or data["open_critical_discrepancies"] > 0:
            raise ValidationError(
                "Filing blocked: unresolved critical validation errors or discrepancies remain."
            )

        target_review_id = review_id or draft.review_item_id
        if target_review_id is None:
            raise ForbiddenError(
                "An approved HITL review item is required before GST return filing."
            )

        # Non-destructive verification BEFORE dispatch intent commit; consumption occurs only in
        # Transaction B once dispatch leaves process!
        await verify_and_consume_review_approval(
            session,
            organization_id=organization_id,
            review_id=target_review_id,
            expected_action_type=TAX_RETURN_ACTION_TYPE,
            expected_entity_type=TAX_RETURN_ENTITY_TYPE,
            expected_entity_id=draft.id,
            live_payload=build_tax_review_payload(draft),
            executing_actor_id=actor_user_id,
            consume=False,
            expected_category=ReviewCategory.gst_return_approval,
        )

        org_gstin = str(draft.payload.get("gstin") or data["org_profile"].gstin or "")
        intent_time = utcnow()
        request_metadata = {
            "gstin": org_gstin,
            "period": draft.period,
            "return_type": draft.return_type.value,
            "version_number": draft.current_version,
            "payload_hash": draft.payload_hash,
            "provider_name": active_provider.provider_name,
            "is_live_statutory_filing": trusted_is_live,
            "review_item_id": str(target_review_id),
            "task_id": str(task_id) if task_id is not None else None,
        }
        attempt = await create_filing_attempt_record(
            session,
            organization_id=organization_id,
            draft_id=draft.id,
            version_number=draft.current_version,
            idempotency_key=clean_idem,
            provider_name=active_provider.provider_name,
            request_payload_hash=draft.payload_hash,
            review_item_id=target_review_id,
            initiated_by=actor_user_id,
            is_live_statutory_filing=trusted_is_live,
            dispatch_state=FilingDispatchState.intent_reserved,
            dispatch_intent_at=intent_time,
            request_metadata=request_metadata,
        )
        reserved_draft = await update_tax_return_draft_state(
            session,
            organization_id=organization_id,
            draft_id=draft.id,
            status=TaxFilingWorkflowStatus.submission_pending,
            provider_name=active_provider.provider_name,
            is_live_statutory_filing=trusted_is_live,
        )
        all_drafts = await list_tax_return_drafts(
            session, organization_id=organization_id, period=draft.period
        )
        await upsert_tax_period(
            session,
            organization_id=organization_id,
            period=draft.period,
            status=_derive_period_status(
                existing_status=None, drafts=all_drafts, readiness=data["readiness"]
            ),
        )
        await record_runtime_audit_event(
            session,
            organization_id=organization_id,
            task_id=task_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            event_type="tax.filing_dispatch_reserved",
            entity_type=TAX_RETURN_ENTITY_TYPE,
            entity_id=draft.id,
            details={
                "attempt_id": str(attempt.id),
                "period": draft.period,
                "return_type": draft.return_type.value,
                "version": draft.current_version,
                "dispatch_state": FilingDispatchState.intent_reserved.value,
                "is_live_statutory_filing": trusted_is_live,
                "idempotency_key": clean_idem,
            },
        )

        if fault_injector is not None:
            fault_injector("before_intent_commit")

        tx_holder["draft"] = reserved_draft
        tx_holder["attempt"] = attempt
        tx_holder["readiness"] = data["readiness"]
        tx_holder["review_id"] = target_review_id
        tx_holder["org_gstin"] = org_gstin
        return None

    short_circuit = await _run_scoped_tx(
        session, _tx_a_prepare_and_reserve, require_independent_tx=True
    )
    if short_circuit is not None:
        return short_circuit

    reserved_draft: TaxReturnDraftOut = tx_holder["draft"]
    attempt: TaxFilingAttemptOut = tx_holder["attempt"]
    readiness: GstReadinessOut = tx_holder["readiness"]
    target_review_id: UUID = tx_holder["review_id"]
    org_gstin: str = tx_holder["org_gstin"]

    if fault_injector is not None:
        fault_injector("after_intent_commit_before_dispatch")

    # ------------------------------------------------------------------
    # External Precheck (outside any DB transaction & lock!)
    # ------------------------------------------------------------------
    precheck_valid = True
    precheck_errors: list[str] = []
    precheck_warnings: list[str] = []
    precheck_error_code = "PROVIDER_SCHEMA_VALIDATION_FAILED"
    try:
        await active_provider.authenticate(organization_id=organization_id, gstin=org_gstin)
        precheck = await active_provider.validate_return(
            gstin=org_gstin,
            return_type=reserved_draft.return_type,
            period=reserved_draft.period,
            payload=reserved_draft.payload,
        )
        precheck_valid = bool(precheck.valid)
        precheck_errors = list(precheck.errors)
        precheck_warnings = list(precheck.warnings)
    except Exception as exc:
        precheck_valid = False
        precheck_error_code = "PROVIDER_PRECHECK_ERROR"
        precheck_errors = [str(exc) or "Provider precheck failed before dispatch."]

    if not precheck_valid:

        async def _tx_b_precheck_failed() -> tuple[TaxFilingAttemptOut, TaxReturnDraftOut]:
            await _acquire_canonical_tax_review_locks(
                session,
                organization_id=organization_id,
                review_id=target_review_id,
                with_review_lock=True,
                with_filing_lock=True,
                with_draft_lock=True,
                with_period_lock=True,
            )
            await get_tax_return_draft_by_id(
                session,
                organization_id=organization_id,
                draft_id=reserved_draft.id,
                for_update=True,
            )
            await get_filing_attempt_by_id(
                session, organization_id=organization_id, attempt_id=attempt.id, for_update=True
            )
            failed_attempt = await update_filing_attempt_record(
                session,
                organization_id=organization_id,
                attempt_id=attempt.id,
                status=FilingAttemptStatus.failed,
                dispatch_state=FilingDispatchState.provider_rejected,
                is_live_statutory_filing=trusted_is_live,
                provider_response={"errors": precheck_errors, "warnings": precheck_warnings},
                error_code=precheck_error_code,
                error_message="; ".join(precheck_errors) or "Provider schema validation failed.",
            )
            updated_draft = await update_tax_return_draft_state(
                session,
                organization_id=organization_id,
                draft_id=reserved_draft.id,
                status=TaxFilingWorkflowStatus.filing_failed,
                provider_name=active_provider.provider_name,
                is_live_statutory_filing=trusted_is_live,
            )
            all_drafts = await list_tax_return_drafts(
                session, organization_id=organization_id, period=reserved_draft.period
            )
            await upsert_tax_period(
                session,
                organization_id=organization_id,
                period=reserved_draft.period,
                status=_derive_period_status(
                    existing_status=None, drafts=all_drafts, readiness=readiness
                ),
            )
            await record_runtime_audit_event(
                session,
                organization_id=organization_id,
                task_id=task_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                event_type="tax.filing_failed",
                entity_type=TAX_RETURN_ENTITY_TYPE,
                entity_id=reserved_draft.id,
                details={
                    "attempt_id": str(failed_attempt.id),
                    "period": reserved_draft.period,
                    "return_type": reserved_draft.return_type.value,
                    "provider_name": active_provider.provider_name,
                    "is_live_statutory_filing": trusted_is_live,
                    "dispatch_state": FilingDispatchState.provider_rejected.value,
                    "error_code": failed_attempt.error_code,
                    "review_consumed": False,
                },
            )
            return failed_attempt, updated_draft

        return await _run_scoped_tx(session, _tx_b_precheck_failed)

    # ------------------------------------------------------------------
    # Micro-Transaction A2: Commit `dispatching` marker BEFORE HTTP submit
    # ------------------------------------------------------------------
    async def _tx_a2_mark_dispatching() -> TaxFilingAttemptOut:
        await acquire_org_advisory_lock(
            session, namespace="tax_filing", organization_id=organization_id
        )
        await get_filing_attempt_by_id(
            session, organization_id=organization_id, attempt_id=attempt.id, for_update=True
        )
        marked = await update_filing_attempt_record(
            session,
            organization_id=organization_id,
            attempt_id=attempt.id,
            status=FilingAttemptStatus.pending,
            dispatch_state=FilingDispatchState.dispatching,
            dispatched_at=utcnow(),
        )
        if fault_injector is not None:
            fault_injector("before_dispatch_state_commit")
        return marked

    attempt = await _run_scoped_tx(session, _tx_a2_mark_dispatching)
    if fault_injector is not None:
        fault_injector("after_dispatch_state_before_provider")

    # ------------------------------------------------------------------
    # External Dispatch (completely outside DB transactions/locks!)
    # ------------------------------------------------------------------
    try:
        sub_result = await active_provider.submit_return(
            gstin=org_gstin,
            return_type=reserved_draft.return_type,
            period=reserved_draft.period,
            payload=reserved_draft.payload,
            payload_hash=reserved_draft.payload_hash,
            idempotency_key=clean_idem,
        )
    except Exception as disp_exc:
        # Transport timeout or unknown failure AFTER `'dispatching'`: never assume non-receipt!
        sub_result = GSTProviderSubmissionResult(
            provider_name=active_provider.provider_name,
            is_live_statutory_filing=trusted_is_live,
            status="uncertain",
            provider_reference_id=None,
            error_code="PROVIDER_DISPATCH_EXCEPTION",
            error_message=(f"Upstream dispatch interrupted after request initiation: {disp_exc}")[
                :300
            ],
            raw_response={"exception_type": disp_exc.__class__.__name__},
        )

    if fault_injector is not None:
        fault_injector("after_provider_response_before_reconcile")

    final_is_live = resolve_trusted_live_provenance(
        active_provider, getattr(sub_result, "is_live_statutory_filing", None)
    )

    # ------------------------------------------------------------------
    # Transaction B: Reconcile Provider Response & Consume Approval iff Dispatched
    # ------------------------------------------------------------------
    async def _tx_b_reconcile() -> tuple[TaxFilingAttemptOut, TaxReturnDraftOut]:
        status_map = {
            "acknowledged": FilingAttemptStatus.acknowledged,
            "submitted": FilingAttemptStatus.submitted,
            "uncertain": FilingAttemptStatus.uncertain,
            "failed": FilingAttemptStatus.failed,
        }
        draft_status_map = {
            "acknowledged": TaxFilingWorkflowStatus.filed_and_acknowledged,
            "submitted": TaxFilingWorkflowStatus.submitted,
            "uncertain": TaxFilingWorkflowStatus.submission_pending,
            "failed": TaxFilingWorkflowStatus.filing_failed,
        }
        dispatched = sub_result.status in ("submitted", "uncertain", "acknowledged")
        dispatch_state_val = _derive_dispatch_state_for_attempt_status(sub_result.status)

        await _acquire_canonical_tax_review_locks(
            session,
            organization_id=organization_id,
            review_id=target_review_id,
            with_review_lock=True,
            with_filing_lock=True,
            with_draft_lock=True,
            with_period_lock=True,
        )

        # Lock review item FIRST if we will consume it (canonical lock order VER-NEW-02),
        # then lock draft & attempt.
        if consume_review and dispatched:
            resolved_exec_id = tool_execution_id
            if resolved_exec_id is None:
                resolved_exec_id = await record_tool_execution_row(
                    session,
                    organization_id=organization_id,
                    task_id=task_id,
                    agent_run_id=None,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    agent_name="tax_api",
                    tool_name=TAX_RETURN_ACTION_TYPE,
                    risk_level="consequential",
                    idempotency_key=f"api-submit:{clean_idem}",
                    args_sanitized={
                        "draft_id": str(reserved_draft.id),
                        "version": reserved_draft.current_version,
                        "idempotency_key": clean_idem,
                    },
                    status="succeeded",
                    review_item_id=target_review_id,
                )
            await verify_and_consume_review_approval(
                session,
                organization_id=organization_id,
                review_id=target_review_id,
                expected_action_type=TAX_RETURN_ACTION_TYPE,
                expected_entity_type=TAX_RETURN_ENTITY_TYPE,
                expected_entity_id=reserved_draft.id,
                live_payload=build_tax_review_payload(reserved_draft),
                executing_actor_id=actor_user_id,
                consume=True,
                tool_execution_id=resolved_exec_id,
                expected_category=ReviewCategory.gst_return_approval,
            )

        locked_draft = await get_tax_return_draft_by_id(
            session, organization_id=organization_id, draft_id=reserved_draft.id, for_update=True
        )
        await get_filing_attempt_by_id(
            session, organization_id=organization_id, attempt_id=attempt.id, for_update=True
        )
        updated_attempt = await update_filing_attempt_record(
            session,
            organization_id=organization_id,
            attempt_id=attempt.id,
            status=status_map[sub_result.status],
            dispatch_state=dispatch_state_val,
            is_live_statutory_filing=final_is_live,
            provider_reference_id=sub_result.provider_reference_id,
            provider_response=sub_result.raw_response,
            acknowledgement_number=sub_result.acknowledgement_number,
            acknowledged_at=sub_result.acknowledged_at,
            error_code=sub_result.error_code,
            error_message=sub_result.error_message,
        )
        updated_draft = await update_tax_return_draft_state(
            session,
            organization_id=organization_id,
            draft_id=locked_draft.id,
            status=draft_status_map[sub_result.status],
            filed_acknowledgement_number=sub_result.acknowledgement_number,
            filed_at=sub_result.acknowledged_at,
            provider_name=sub_result.provider_name,
            is_live_statutory_filing=final_is_live,
        )
        all_drafts = await list_tax_return_drafts(
            session, organization_id=organization_id, period=locked_draft.period
        )
        await upsert_tax_period(
            session,
            organization_id=organization_id,
            period=locked_draft.period,
            status=_derive_period_status(
                existing_status=None, drafts=all_drafts, readiness=readiness
            ),
        )

        if dispatched:
            await _ensure_task_simulated_action(
                session,
                organization_id=organization_id,
                task_id=task_id,
                attempt_id=updated_attempt.id,
                draft=updated_draft,
                is_live=final_is_live,
                provider_name=sub_result.provider_name,
                status_str=sub_result.status,
                provider_reference_id=sub_result.provider_reference_id,
                acknowledgement_number=sub_result.acknowledgement_number,
                actor_user_id=actor_user_id,
            )

        await record_runtime_audit_event(
            session,
            organization_id=organization_id,
            task_id=task_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            event_type=f"tax.filing_{sub_result.status}",
            entity_type=TAX_RETURN_ENTITY_TYPE,
            entity_id=updated_draft.id,
            details={
                "attempt_id": str(updated_attempt.id),
                "period": updated_draft.period,
                "return_type": updated_draft.return_type.value,
                "provider_name": sub_result.provider_name,
                "is_live_statutory_filing": final_is_live,
                "dispatch_state": dispatch_state_val.value,
                "acknowledgement_number": sub_result.acknowledgement_number,
                "review_consumed": bool(consume_review and dispatched),
            },
        )
        if fault_injector is not None:
            fault_injector("before_reconcile_commit")
        return updated_attempt, updated_draft

    return await _run_scoped_tx(session, _tx_b_reconcile)


async def poll_gst_filing_status(
    session: AsyncSession,
    *,
    organization_id: UUID,
    attempt_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    provider_mode: str | None = None,
    provider: GSTFilingProvider | None = None,
    fault_injector: Callable[[str], None] | None = None,
    auth_mode: Literal["dev", "prod"] | None = None,
) -> tuple[TaxFilingAttemptOut, TaxReturnDraftOut]:
    """Safely reconcile pending/submitted/uncertain filing attempts outside open DB locks.

    Handles both normal upstream status polling (with `provider_reference_id`) and
    crash-recovery reconciliation (VER-NEW-01) when a worker crashed with an attempt in
    `pending` (`intent_reserved` or `dispatching`) before persisting Transaction B.
    """
    _assert_staff_actor(actor_role, action="poll GST filing status")

    active_provider = provider or get_gst_filing_provider(mode=provider_mode)

    poll_ctx: dict[str, Any] = {}

    async def _tx_p1_read() -> tuple[TaxFilingAttemptOut, TaxReturnDraftOut] | None:
        if auth_mode == "prod":
            await verify_staff_org_membership(
                session,
                user_id=actor_user_id,
                expected_role=Role(actor_role),
                organization_id=organization_id,
                for_share=True,
            )
        attempt = await get_filing_attempt_by_id(
            session, organization_id=organization_id, attempt_id=attempt_id
        )
        draft = await get_tax_return_draft_by_id(
            session, organization_id=organization_id, draft_id=attempt.tax_return_draft_id
        )
        if attempt.status in (FilingAttemptStatus.acknowledged, FilingAttemptStatus.failed):
            return attempt, draft
        if not attempt.provider_reference_id and attempt.dispatch_state not in (
            FilingDispatchState.intent_reserved,
            FilingDispatchState.dispatching,
            FilingDispatchState.uncertain_reconcile_required,
        ):
            raise ConflictError(
                "Filing attempt lacks a provider_reference_id to query upstream status."
            )
        poll_ctx["attempt"] = attempt
        poll_ctx["draft"] = draft
        return None

    already_done = await _run_scoped_tx(session, _tx_p1_read, require_independent_tx=True)
    if already_done is not None:
        return already_done

    attempt: TaxFilingAttemptOut = poll_ctx["attempt"]
    draft: TaxReturnDraftOut = poll_ctx["draft"]
    if fault_injector is not None:
        fault_injector("before_poll_provider")

    org_gstin = str(
        draft.payload.get("gstin") or (attempt.request_metadata or {}).get("gstin") or ""
    )

    # Crash 2 recovery: Transaction A committed `intent_reserved`, crashed BEFORE external dispatch
    # ever moved to `dispatching` -> confirm provider has no record, safely transition to failed
    # (`filing_failed`) with unconsumed approval so an authorized retry is safe cleanly.
    status_res = await active_provider.get_filing_status(
        gstin=org_gstin,
        return_type=draft.return_type,
        period=draft.period,
        provider_reference_id=attempt.provider_reference_id,
        idempotency_key=attempt.idempotency_key,
    )
    if fault_injector is not None:
        fault_injector("after_poll_provider_before_commit")

    pre_dispatch_interrupted = (
        attempt.status == FilingAttemptStatus.pending
        and attempt.dispatch_state == FilingDispatchState.intent_reserved
        and attempt.provider_reference_id is None
        and status_res.status == "uncertain"
        and not status_res.provider_reference_id
    )
    manual_reconcile_needed = (
        not pre_dispatch_interrupted
        and attempt.provider_reference_id is None
        and status_res.status == "uncertain"
        and not status_res.provider_reference_id
    )
    resolved_status_str = "failed" if pre_dispatch_interrupted else status_res.status
    resolved_err_code = (
        "PRE_DISPATCH_INTERRUPTED"
        if pre_dispatch_interrupted
        else (
            "MANUAL_RECONCILIATION_REQUIRED" if manual_reconcile_needed else status_res.error_code
        )
    )
    resolved_err_msg = (
        "Filing intent was interrupted prior to external dispatch; approval preserved cleanly."
        if pre_dispatch_interrupted
        else (
            "Dispatch was initiated prior to crash without provider_reference_id and upstream "
            "status could not be confirmed automatically; manual GST portal reconciliation "
            "required."
            if manual_reconcile_needed
            else status_res.error_message
        )
    )
    poll_is_live = resolve_trusted_live_provenance(
        active_provider, getattr(status_res, "is_live_statutory_filing", None)
    )

    async def _tx_p2_reconcile() -> tuple[TaxFilingAttemptOut, TaxReturnDraftOut]:
        if auth_mode == "prod":
            await verify_staff_org_membership(
                session,
                user_id=actor_user_id,
                expected_role=Role(actor_role),
                organization_id=organization_id,
                for_share=True,
            )
        attempt_status_map = {
            "pending": FilingAttemptStatus.pending,
            "submitted": FilingAttemptStatus.submitted,
            "uncertain": FilingAttemptStatus.uncertain,
            "failed": FilingAttemptStatus.failed,
            "acknowledged": FilingAttemptStatus.acknowledged,
        }
        draft_status_map = {
            "pending": TaxFilingWorkflowStatus.submission_pending,
            "submitted": TaxFilingWorkflowStatus.submitted,
            "uncertain": TaxFilingWorkflowStatus.submission_pending,
            "failed": TaxFilingWorkflowStatus.filing_failed,
            "acknowledged": TaxFilingWorkflowStatus.filed_and_acknowledged,
        }
        target_review_id = attempt.review_item_id or draft.review_item_id
        await _acquire_canonical_tax_review_locks(
            session,
            organization_id=organization_id,
            review_id=target_review_id,
            with_review_lock=True,
            with_filing_lock=True,
            with_draft_lock=True,
            with_period_lock=True,
        )
        if target_review_id is not None:
            await session.execute(
                sa.select(review_items_table.c.id)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.id == target_review_id,
                )
                .with_for_update()
            )
        locked_draft = await get_tax_return_draft_by_id(
            session, organization_id=organization_id, draft_id=draft.id, for_update=True
        )
        locked_attempt = await get_filing_attempt_by_id(
            session, organization_id=organization_id, attempt_id=attempt.id, for_update=True
        )
        if locked_attempt.status in (
            FilingAttemptStatus.acknowledged,
            FilingAttemptStatus.failed,
        ):
            return locked_attempt, locked_draft

        next_dispatch_state = (
            FilingDispatchState.dispatching
            if resolved_status_str == "pending"
            else _derive_dispatch_state_for_attempt_status(resolved_status_str)
        )
        dispatched_outcome = resolved_status_str in ("submitted", "uncertain", "acknowledged")

        # Consume bound HITL approval if upstream dispatch succeeded/uncertain and not yet consumed.
        # If interrupted strictly BEFORE dispatch (`intent_reserved` + no provider record), preserve
        # the unconsumed approval and restore draft -> `approved` so safe retry is immediate.
        review_note: str | None = None
        restore_approved_on_pre_dispatch = False
        if target_review_id is not None:
            rev_row = (
                (
                    await session.execute(
                        sa.select(review_items_table).where(
                            review_items_table.c.organization_id == organization_id,
                            review_items_table.c.id == target_review_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if (
                pre_dispatch_interrupted
                and rev_row is not None
                and str(rev_row.get("status")) in ("approved", "modified")
                and rev_row.get("consumed_at") is None
            ):
                restore_approved_on_pre_dispatch = True
            elif dispatched_outcome and rev_row is not None and rev_row.get("consumed_at") is None:
                try:
                    exec_id = await record_tool_execution_row(
                        session,
                        organization_id=organization_id,
                        task_id=None,
                        agent_run_id=None,
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                        agent_name="tax_poll_recovery",
                        tool_name=TAX_RETURN_ACTION_TYPE,
                        risk_level="consequential",
                        idempotency_key=f"poll-consume:{locked_attempt.idempotency_key}",
                        args_sanitized={
                            "draft_id": str(locked_draft.id),
                            "attempt_id": str(locked_attempt.id),
                            "idempotency_key": locked_attempt.idempotency_key,
                        },
                        status="succeeded",
                        review_item_id=target_review_id,
                    )
                    await verify_and_consume_review_approval(
                        session,
                        organization_id=organization_id,
                        review_id=target_review_id,
                        expected_action_type=TAX_RETURN_ACTION_TYPE,
                        expected_entity_type=TAX_RETURN_ENTITY_TYPE,
                        expected_entity_id=locked_draft.id,
                        live_payload=build_tax_review_payload(locked_draft),
                        executing_actor_id=actor_user_id,
                        consume=True,
                        tool_execution_id=exec_id,
                        expected_category=ReviewCategory.gst_return_approval,
                    )
                except (ConflictError, ForbiddenError, ReviewGoneError) as exc:
                    review_note = exc.message

        updated_attempt = await update_filing_attempt_record(
            session,
            organization_id=organization_id,
            attempt_id=locked_attempt.id,
            status=attempt_status_map[resolved_status_str],
            dispatch_state=next_dispatch_state,
            is_live_statutory_filing=poll_is_live,
            provider_reference_id=status_res.provider_reference_id or None,
            provider_response=status_res.raw_response,
            acknowledgement_number=status_res.acknowledgement_number,
            acknowledged_at=status_res.acknowledged_at,
            error_code=resolved_err_code,
            error_message=resolved_err_msg,
        )
        next_draft_status = (
            TaxFilingWorkflowStatus.approved
            if restore_approved_on_pre_dispatch
            else draft_status_map[resolved_status_str]
        )
        updated_draft = await update_tax_return_draft_state(
            session,
            organization_id=organization_id,
            draft_id=locked_draft.id,
            status=next_draft_status,
            filed_acknowledgement_number=status_res.acknowledgement_number,
            filed_at=status_res.acknowledged_at,
            provider_name=status_res.provider_name,
            is_live_statutory_filing=poll_is_live,
        )
        all_drafts = await list_tax_return_drafts(
            session, organization_id=organization_id, period=locked_draft.period
        )
        data = await _load_period_inputs(
            session, organization_id=organization_id, period=locked_draft.period
        )
        await upsert_tax_period(
            session,
            organization_id=organization_id,
            period=locked_draft.period,
            status=_derive_period_status(
                existing_status=None, drafts=all_drafts, readiness=data["readiness"]
            ),
        )

        raw_task_id = (locked_attempt.request_metadata or {}).get("task_id")
        meta_task_id = UUID(str(raw_task_id)) if raw_task_id else None
        if dispatched_outcome:
            await _ensure_task_simulated_action(
                session,
                organization_id=organization_id,
                task_id=meta_task_id,
                attempt_id=updated_attempt.id,
                draft=updated_draft,
                is_live=poll_is_live,
                provider_name=status_res.provider_name,
                status_str=resolved_status_str,
                provider_reference_id=status_res.provider_reference_id or None,
                acknowledgement_number=status_res.acknowledgement_number,
                actor_user_id=actor_user_id,
            )

        await record_runtime_audit_event(
            session,
            organization_id=organization_id,
            task_id=meta_task_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            event_type="tax.filing_status_polled",
            entity_type="tax_filing_attempt",
            entity_id=updated_attempt.id,
            details={
                "status": updated_attempt.status.value,
                "dispatch_state": updated_attempt.dispatch_state.value,
                "is_live_statutory_filing": poll_is_live,
                "arn": updated_attempt.acknowledgement_number,
                "pre_dispatch_interrupted": pre_dispatch_interrupted,
                "manual_reconcile_needed": manual_reconcile_needed,
                **({"review_note": review_note} if review_note else {}),
            },
        )
        if fault_injector is not None:
            fault_injector("before_poll_commit")
        return updated_attempt, updated_draft

    return await _run_scoped_tx(session, _tx_p2_reconcile, require_independent_tx=True)


async def get_gst_acknowledgement(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
) -> TaxAcknowledgementOut:
    """Return recorded filing acknowledgement receipt using trusted persisted provenance."""
    draft = await get_tax_return_draft_by_id(
        session, organization_id=organization_id, draft_id=draft_id
    )
    if not draft.filed_acknowledgement_number or draft.filed_at is None:
        raise ConflictError(f"No filing acknowledgement has been recorded for draft {draft_id}.")
    attempts = await list_filing_attempts_for_draft(
        session, organization_id=organization_id, draft_id=draft.id
    )
    ack_attempt = next((a for a in attempts if a.status == FilingAttemptStatus.acknowledged), None)
    provider_name = draft.provider_name or (
        ack_attempt.provider_name if ack_attempt else "deterministic_mock_gsp"
    )
    # Fail-closed trusted provenance (AUD10-07): never infer live status from provider_name!
    is_live = bool(
        draft.is_live_statutory_filing is True
        and (ack_attempt is None or ack_attempt.is_live_statutory_filing is True)
    )
    return TaxAcknowledgementOut(
        tax_return_draft_id=draft.id,
        organization_id=organization_id,
        period=draft.period,
        return_type=draft.return_type,
        status=draft.status,
        provider_name=provider_name,
        is_live_statutory_filing=is_live,
        acknowledgement_number=draft.filed_acknowledgement_number,
        provider_reference_id=ack_attempt.provider_reference_id if ack_attempt else None,
        acknowledged_at=draft.filed_at,
        attempts=attempts,
        disclosure=(
            "Live statutory GSTN acknowledgement."
            if is_live
            else (
                "Simulated sandbox/mock GST filing acknowledgement only — "
                "not submitted to live GSTN."
            )
        ),
    )


async def get_gst_export_document(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
) -> tuple[str, dict[str, Any]]:
    """Build deterministic GSTN-structured JSON export package for a return draft."""
    draft = await get_tax_return_draft_by_id(
        session, organization_id=organization_id, draft_id=draft_id
    )
    filename = f"{draft.return_type.value}_{draft.period}_v{draft.current_version}.json"
    export_obj = {
        "schema": f"relay-in-gst-{draft.return_type.value}",
        "rule_version": draft.rule_version,
        "organization_id": str(draft.organization_id),
        "tax_return_draft_id": str(draft.id),
        "period": draft.period,
        "return_type": draft.return_type.value,
        "version_number": draft.current_version,
        "payload_hash": draft.payload_hash,
        "status": draft.status.value,
        "filed_acknowledgement_number": draft.filed_acknowledgement_number,
        "data": draft.payload,
        "validation_report": draft.validation_report.model_dump(mode="json"),
        "calculation_trace": draft.calculation_trace,
    }
    return filename, export_obj


async def compute_gst_period_summary(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
) -> GstPeriodSummaryResponse:
    """Return full composite GST compliance workspace state for a tenant & period."""
    readiness = await get_gst_readiness(
        session, organization_id=organization_id, period=period, persist_period=False
    )
    drafts = await list_tax_return_drafts(session, organization_id=organization_id, period=period)
    recon = await get_latest_tax_reconciliation(
        session, organization_id=organization_id, period=period
    )
    attempts: list[TaxFilingAttemptOut] = []
    for d in drafts:
        attempts.extend(
            await list_filing_attempts_for_draft(
                session, organization_id=organization_id, draft_id=d.id
            )
        )
    attempts.sort(key=lambda a: a.created_at, reverse=True)

    g1_draft = next((d for d in drafts if d.return_type == GstReturnType.gstr_1), None)
    g3b_draft = next((d for d in drafts if d.return_type == GstReturnType.gstr_3b), None)
    g1_payload = Gstr1PayloadOut.model_validate(g1_draft.payload) if g1_draft else None
    g3b_payload = Gstr3bPayloadOut.model_validate(g3b_draft.payload) if g3b_draft else None

    tax_period = await get_tax_period(session, organization_id=organization_id, period=period)
    return GstPeriodSummaryResponse(
        period=period,
        tax_period=tax_period,
        readiness=readiness,
        gstr1_draft=g1_draft,
        gstr3b_draft=g3b_draft,
        gstr1_payload=g1_payload,
        gstr3b_payload=g3b_payload,
        latest_reconciliation=recon,
        filing_attempts=attempts,
    )
