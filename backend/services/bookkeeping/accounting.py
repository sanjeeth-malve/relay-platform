"""Service orchestration layer for Bookkeeping Phase 3 Accounting Engine.

Global Lock Order (deadlock prevention on PostgreSQL):
  1. Domain coordination locks (`extraction_stage`, `parties`, etc.)
  2a. `journal_write` (all posting/reversal operations)
  2b. `review_items` (before locking `accounting_invoices` or `accounting_expenses`)
  3. Row locks (`accounting_invoices` / `accounting_expenses` `FOR UPDATE`)
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.db.bookkeeping.accounting import (
    count_duplicate_invoices,
    create_journal_entry,
    get_accounting_expense,
    get_accounting_expense_by_extraction,
    get_accounting_invoice,
    get_accounting_invoice_by_extraction,
    insert_accounting_expense,
    insert_accounting_invoice,
    reverse_journal_entry,
    transition_journal_status,
    update_accounting_expense_fields,
    update_accounting_invoice_fields,
)
from backend.db.bookkeeping.masters import (
    count_pending_reviews_for_entity,
    create_party,
    decide_review_item,
    get_account,
    get_account_by_code,
    get_party,
    get_party_by_gstin,
    link_party_opening_balance_journal,
    resolve_pending_reviews_for_entity,
    seed_default_chart_of_accounts,
    verify_active_actor_profile,
)
from backend.db.bookkeeping.tables import (
    acquire_org_advisory_lock,
    ensure_active_client_exists,
    utcnow,
)
from backend.db.document_extractions import get_client_identity, get_document_extraction_by_id
from backend.db.runtime.reviews import (
    invalidate_unconsumed_reviews_for_entity,
    sync_approved_posting_review,
)
from backend.db.runtime.tables import acquire_runtime_advisory_lock
from backend.rules.bookkeeping.accounting_rules import (
    build_expense_posting_lines,
    build_invoice_create_from_extraction,
    build_invoice_posting_lines,
    classify_expense_workflow_status,
    derive_period_from_date,
    extract_receipt_defaults,
    normalize_invoice_number,
    normalize_invoice_payload_and_validate,
    quantize_money,
    validate_party_gstin_and_state,
)
from backend.rules.gst.india_gst import normalize_gstin, normalize_state_code
from backend.schemas.accounting import (
    AccountingInvoiceCorrectionRequest,
    AccountingInvoiceCreate,
    AccountingInvoiceFromExtractionRequest,
    AccountingInvoiceOut,
    AccountingInvoicePostRequest,
    AccountingInvoiceWorkflowStatus,
    AccountingPartyCreate,
    BookkeepingReviewDecisionRequest,
    BookkeepingReviewItemOut,
    ExpenseClassification,
    ExpenseCreate,
    ExpenseFromExtractionRequest,
    ExpenseOut,
    ExpenseWorkflowStatus,
    JournalEntryCreate,
    JournalEntryOut,
    JournalLineInput,
    JournalReversalRequest,
    JournalSourceType,
    OpeningBalanceSide,
    PartyType,
)
from backend.schemas.bookkeeping import Client, PartyInfo


async def _resolve_client_model(session: AsyncSession, organization_id: UUID) -> Client:
    client_model = await get_client_identity(session, organization_id=organization_id)
    if client_model is None:
        raise NotFoundError(f"Client organization {organization_id} was not found.")
    return client_model


async def _resolve_or_create_party_for_invoice(
    session: AsyncSession,
    *,
    organization_id: UUID,
    direction: str,
    explicit_party_id: UUID | None,
    party_info: PartyInfo | None,
    actor_user_id: UUID | None,
    actor_role: str | None,
    allow_invalid_gstin_for_review: bool = False,
) -> tuple[UUID | None, str, str | None, str | None]:
    expected_party_type = PartyType.customer if direction == "sales" else PartyType.supplier
    if explicit_party_id is not None:
        party = await get_party(
            session, organization_id=organization_id, party_id=explicit_party_id
        )
        if party is None:
            raise NotFoundError(f"Party {explicit_party_id} was not found.")
        if not party.is_active:
            raise ConflictError(f"Party '{party.name}' is inactive.")
        if party.party_type not in (expected_party_type, PartyType.both):
            raise ConflictError(
                f"Party '{party.name}' has type '{party.party_type.value}', "
                f"incompatible with '{direction}' invoice."
            )
        return party.id, party.name, party.gstin, party.state_code

    if party_info is None:
        raise BadRequestError("Either party_id or party details must be provided.")

    try:
        norm_gstin, norm_state = validate_party_gstin_and_state(
            gstin=party_info.gstin, state_code=party_info.state_code
        )
    except ValueError as exc:
        if allow_invalid_gstin_for_review:
            return (
                None,
                party_info.name,
                normalize_gstin(party_info.gstin),
                normalize_state_code(party_info.state_code),
            )
        raise BadRequestError(str(exc)) from exc

    if norm_gstin is not None:
        existing = await get_party_by_gstin(
            session, organization_id=organization_id, gstin=norm_gstin
        )
        if existing is not None:
            return existing.id, existing.name, existing.gstin, existing.state_code

    created = await create_party(
        session,
        organization_id=organization_id,
        payload=AccountingPartyCreate(
            party_type=expected_party_type,
            name=party_info.name,
            gstin=norm_gstin,
            state_code=norm_state,
            allow_potential_duplicate=True,
        ),
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    return created.id, created.name, created.gstin, created.state_code


async def create_accounting_invoice(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: AccountingInvoiceCreate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> AccountingInvoiceOut:
    """Validate, check duplicates/GST rules, and persist a draft/review accounting invoice."""
    if actor_user_id is not None or actor_role is not None:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="create accounting invoices",
            require_staff=False,
        )
    client = await _resolve_client_model(session, organization_id)

    if payload.related_invoice_id is not None:
        related = await get_accounting_invoice(
            session, organization_id=organization_id, invoice_id=payload.related_invoice_id
        )
        if related is None:
            raise NotFoundError(f"Related invoice {payload.related_invoice_id} was not found.")
        if related.direction != payload.direction:
            raise BadRequestError(
                "Credit/debit note direction must match related invoice direction."
            )

    (
        party_id,
        party_name,
        party_gstin,
        party_state_code,
    ) = await _resolve_or_create_party_for_invoice(
        session,
        organization_id=organization_id,
        direction=payload.direction,
        explicit_party_id=payload.party_id,
        party_info=payload.party,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )

    dup_count = await count_duplicate_invoices(
        session,
        organization_id=organization_id,
        direction=payload.direction,
        document_kind=payload.document_kind,
        normalized_invoice_number=normalize_invoice_number(payload.invoice_number),
        party_gstin=party_gstin,
        party_name=party_name,
    )
    if dup_count > 0 and not payload.allow_duplicate_for_review:
        raise ConflictError(
            f"Duplicate {payload.direction} {payload.document_kind.value} number "
            f"'{payload.invoice_number}' for '{party_name}'."
        )

    validation_status, issues, normalized_lines = normalize_invoice_payload_and_validate(
        client=client,
        payload=payload,
        field_confidence=1.0,
        duplicate_matches_found=dup_count,
    )
    workflow_status = (
        AccountingInvoiceWorkflowStatus.draft
        if validation_status == "valid"
        else AccountingInvoiceWorkflowStatus.needs_review
    )
    return await insert_accounting_invoice(
        session,
        organization_id=organization_id,
        payload=payload,
        party_id=party_id,
        party_name=party_name,
        party_gstin=party_gstin,
        party_state_code=party_state_code,
        extraction_id=None,
        extracted_snapshot=None,
        normalized_lines=normalized_lines,
        field_confidence=1.0,
        validation_status=validation_status,
        validation_issues=issues,
        workflow_status=workflow_status,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def create_invoice_from_extraction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    request: AccountingInvoiceFromExtractionRequest,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> AccountingInvoiceOut:
    """Create a normalized accounting invoice from a persisted Phase 2 extraction idempotently."""
    if actor_user_id is not None or actor_role is not None:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="prepare accounting invoice from extraction",
            require_staff=False,
        )
    await acquire_org_advisory_lock(
        session, namespace="extraction_stage", organization_id=organization_id
    )
    existing = await get_accounting_invoice_by_extraction(
        session, organization_id=organization_id, extraction_id=request.extraction_id
    )
    if existing is not None:
        return existing

    extraction = await get_document_extraction_by_id(
        session, organization_id=organization_id, extraction_id=request.extraction_id
    )
    if extraction is None:
        raise NotFoundError(f"Document extraction {request.extraction_id} was not found.")

    client = await _resolve_client_model(session, organization_id)
    try:
        create_payload, base_issues, confidence, snapshot = build_invoice_create_from_extraction(
            extraction=extraction,
            client=client,
            party_id=request.party_id,
            document_kind=request.document_kind,
            related_invoice_id=request.related_invoice_id,
            due_date=request.due_date,
            allow_duplicate_for_review=request.allow_duplicate_for_review,
        )
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    (
        party_id,
        party_name,
        party_gstin,
        party_state_code,
    ) = await _resolve_or_create_party_for_invoice(
        session,
        organization_id=organization_id,
        direction=create_payload.direction,
        explicit_party_id=request.party_id,
        party_info=create_payload.party,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        allow_invalid_gstin_for_review=True,
    )

    dup_count = await count_duplicate_invoices(
        session,
        organization_id=organization_id,
        direction=create_payload.direction,
        document_kind=create_payload.document_kind,
        normalized_invoice_number=normalize_invoice_number(create_payload.invoice_number),
        party_gstin=party_gstin,
        party_name=party_name,
    )
    if dup_count > 0 and not request.allow_duplicate_for_review:
        raise ConflictError(
            f"Duplicate invoice '{create_payload.invoice_number}' for '{party_name}'."
        )

    validation_status, issues, normalized_lines = normalize_invoice_payload_and_validate(
        client=client,
        payload=create_payload,
        field_confidence=confidence,
        duplicate_matches_found=dup_count,
        existing_validation_issues=base_issues,
    )
    workflow_status = (
        AccountingInvoiceWorkflowStatus.draft
        if validation_status == "valid"
        else AccountingInvoiceWorkflowStatus.needs_review
    )
    try:
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                return await insert_accounting_invoice(
                    session,
                    organization_id=organization_id,
                    payload=create_payload,
                    party_id=party_id,
                    party_name=party_name,
                    party_gstin=party_gstin,
                    party_state_code=party_state_code,
                    extraction_id=extraction.id,
                    extracted_snapshot=snapshot,
                    normalized_lines=normalized_lines,
                    field_confidence=confidence,
                    validation_status=validation_status,
                    validation_issues=issues,
                    workflow_status=workflow_status,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                )
        return await insert_accounting_invoice(
            session,
            organization_id=organization_id,
            payload=create_payload,
            party_id=party_id,
            party_name=party_name,
            party_gstin=party_gstin,
            party_state_code=party_state_code,
            extraction_id=extraction.id,
            extracted_snapshot=snapshot,
            normalized_lines=normalized_lines,
            field_confidence=confidence,
            validation_status=validation_status,
            validation_issues=issues,
            workflow_status=workflow_status,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )
    except IntegrityError:
        winner = await get_accounting_invoice_by_extraction(
            session, organization_id=organization_id, extraction_id=request.extraction_id
        )
        if winner is not None:
            return winner
        raise


async def correct_and_revalidate_invoice(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invoice_id: UUID,
    payload: AccountingInvoiceCorrectionRequest,
    actor_user_id: UUID,
    actor_role: str,
    sync_shared_review: bool = True,
    allow_auto_approve: bool = True,
) -> AccountingInvoiceOut:
    """Apply pre-posting corrections preserving extracted_snapshot and audit trail."""
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="correct and revalidate invoices",
        require_staff=True,
    )
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    inv = await get_accounting_invoice(
        session, organization_id=organization_id, invoice_id=invoice_id, for_update=True
    )
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} was not found.")
    if inv.posted_journal_id is not None or inv.workflow_status in (
        AccountingInvoiceWorkflowStatus.posted,
        AccountingInvoiceWorkflowStatus.partially_paid,
        AccountingInvoiceWorkflowStatus.paid,
        AccountingInvoiceWorkflowStatus.voided,
    ):
        raise ConflictError(
            f"Posted or voided invoice '{inv.invoice_number}' cannot be directly edited; "
            "reverse its journal or issue a credit/debit note."
        )

    client = await _resolve_client_model(session, organization_id)
    target_party_name = payload.party_name or inv.party_name
    target_party_gstin = payload.party_gstin if payload.party_gstin is not None else inv.party_gstin
    target_party_state = (
        payload.party_state_code if payload.party_state_code is not None else inv.party_state_code
    )
    if payload.party_gstin is not None or payload.party_state_code is not None:
        try:
            target_party_gstin, target_party_state = validate_party_gstin_and_state(
                gstin=target_party_gstin, state_code=target_party_state
            )
        except ValueError as exc:
            raise BadRequestError(str(exc)) from exc

    target_date = payload.invoice_date or inv.invoice_date
    target_period = payload.period or derive_period_from_date(target_date)
    target_number = payload.invoice_number or inv.invoice_number

    create_equiv = AccountingInvoiceCreate(
        direction=inv.direction,
        document_kind=inv.document_kind,
        related_invoice_id=inv.related_invoice_id,
        document_id=inv.document_id,
        party_id=payload.party_id if payload.party_id is not None else inv.party_id,
        party=PartyInfo(
            name=target_party_name, gstin=target_party_gstin, state_code=target_party_state
        ),
        place_of_supply=payload.place_of_supply
        if payload.place_of_supply is not None
        else inv.place_of_supply,
        invoice_number=target_number,
        invoice_date=target_date,
        due_date=payload.due_date if payload.due_date is not None else inv.due_date,
        period=target_period,
        currency=payload.currency or inv.currency,
        is_reverse_charge=payload.is_reverse_charge
        if payload.is_reverse_charge is not None
        else inv.is_reverse_charge,
        lines=[],
        taxable_total=payload.taxable_total
        if payload.taxable_total is not None
        else inv.taxable_total,
        cgst_total=payload.cgst_total if payload.cgst_total is not None else inv.cgst_total,
        sgst_total=payload.sgst_total if payload.sgst_total is not None else inv.sgst_total,
        igst_total=payload.igst_total if payload.igst_total is not None else inv.igst_total,
        cess_total=payload.cess_total if payload.cess_total is not None else inv.cess_total,
        tcs_amount=payload.tcs_amount if payload.tcs_amount is not None else inv.tcs_amount,
        round_off=payload.round_off if payload.round_off is not None else inv.round_off,
        grand_total=payload.grand_total if payload.grand_total is not None else inv.grand_total,
        allow_duplicate_for_review=True,
    )
    if payload.lines is not None:
        create_equiv.lines = payload.lines
    else:
        from backend.schemas.accounting import AccountingInvoiceLineInput

        create_equiv.lines = [
            AccountingInvoiceLineInput(
                description=line.description,
                hsn_code=line.hsn_code,
                quantity=line.quantity,
                unit_price=line.unit_price,
                taxable_value=line.taxable_value,
                gst_rate=line.gst_rate,
                cgst=line.cgst,
                sgst=line.sgst,
                igst=line.igst,
            )
            for line in inv.lines
        ]

    if create_equiv.party_id is None and target_party_gstin is not None:
        (
            resolved_party_id,
            target_party_name,
            target_party_gstin,
            target_party_state,
        ) = await _resolve_or_create_party_for_invoice(
            session,
            organization_id=organization_id,
            direction=create_equiv.direction,
            explicit_party_id=None,
            party_info=PartyInfo(
                name=target_party_name,
                gstin=target_party_gstin,
                state_code=target_party_state,
            ),
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            allow_invalid_gstin_for_review=False,
        )
        create_equiv.party_id = resolved_party_id

    dup_count = await count_duplicate_invoices(
        session,
        organization_id=organization_id,
        direction=create_equiv.direction,
        document_kind=create_equiv.document_kind,
        normalized_invoice_number=normalize_invoice_number(target_number),
        party_gstin=target_party_gstin,
        party_name=target_party_name,
        exclude_invoice_id=inv.id,
    )
    validation_status, issues, normalized_lines = normalize_invoice_payload_and_validate(
        client=client,
        payload=create_equiv,
        # Human-verified correction resolves extraction confidence once reviewed.
        field_confidence=1.0,
        duplicate_matches_found=dup_count,
    )
    new_workflow = (
        (
            AccountingInvoiceWorkflowStatus.approved
            if allow_auto_approve
            else AccountingInvoiceWorkflowStatus.draft
        )
        if validation_status == "valid"
        else AccountingInvoiceWorkflowStatus.needs_review
    )
    updates = {
        "party_id": create_equiv.party_id,
        "party_name": target_party_name.strip(),
        "party_gstin": target_party_gstin,
        "party_state_code": target_party_state,
        "place_of_supply": create_equiv.place_of_supply,
        "invoice_number": target_number.strip(),
        "normalized_invoice_number": normalize_invoice_number(target_number),
        "invoice_date": target_date,
        "due_date": create_equiv.due_date,
        "period": target_period,
        "currency": create_equiv.currency,
        "is_reverse_charge": create_equiv.is_reverse_charge,
        "lines": [line.model_dump(mode="json") for line in normalized_lines],
        "taxable_total": quantize_money(create_equiv.taxable_total),
        "cgst_total": quantize_money(create_equiv.cgst_total),
        "sgst_total": quantize_money(create_equiv.sgst_total),
        "igst_total": quantize_money(create_equiv.igst_total),
        "cess_total": quantize_money(create_equiv.cess_total),
        "tcs_amount": quantize_money(create_equiv.tcs_amount),
        "round_off": quantize_money(create_equiv.round_off),
        "grand_total": quantize_money(create_equiv.grand_total),
        "validation_status": validation_status,
        "validation_issues": issues,
        "workflow_status": new_workflow.value,
        "reviewed_by": actor_user_id,
        "reviewed_at": utcnow(),
    }
    updated = await update_accounting_invoice_fields(
        session,
        organization_id=organization_id,
        invoice_id=invoice_id,
        updates=updates,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="invoice.corrected",
        audit_details={"reason": payload.reason, "validation_status": validation_status},
    )
    if new_workflow == AccountingInvoiceWorkflowStatus.approved:
        await resolve_pending_reviews_for_entity(
            session,
            organization_id=organization_id,
            entity_type="accounting_invoice",
            entity_id=invoice_id,
            decided_by=actor_user_id,
            resolution_notes=f"Resolved via reviewer correction: {payload.reason}",
        )
        if sync_shared_review:
            from backend.tools.bookkeeping.approval import _invoice_payload_snapshot

            await sync_approved_posting_review(
                session,
                organization_id=organization_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=invoice_id,
                summary=f"Approve GL posting for invoice {updated.invoice_number}",
                evidence={
                    "invoice_id": str(invoice_id),
                    "invoice_number": updated.invoice_number,
                    "source": "staff_correction_revalidation",
                },
                proposed_payload=_invoice_payload_snapshot(updated),
                decided_by=actor_user_id,
                actor_role=actor_role,
                notes=f"Corrected & revalidated: {payload.reason}",
            )
    elif sync_shared_review:
        await invalidate_unconsumed_reviews_for_entity(
            session,
            organization_id=organization_id,
            entity_type="accounting_invoice",
            entity_id=invoice_id,
            action_type="bookkeeping.post_invoice",
            reason="invoice_corrected_requires_review",
            actor_user_id=actor_user_id,
        )
    return updated


async def revalidate_accounting_invoice(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invoice_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> AccountingInvoiceOut:
    """Re-run deterministic validation on an unposted invoice without auto-approving."""
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="revalidate invoices",
        require_staff=True,
    )
    inv = await get_accounting_invoice(
        session, organization_id=organization_id, invoice_id=invoice_id, for_update=True
    )
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} was not found.")
    if inv.posted_journal_id is not None or inv.workflow_status in (
        AccountingInvoiceWorkflowStatus.posted,
        AccountingInvoiceWorkflowStatus.partially_paid,
        AccountingInvoiceWorkflowStatus.paid,
        AccountingInvoiceWorkflowStatus.voided,
    ):
        raise ConflictError(
            f"Posted or voided invoice '{inv.invoice_number}' cannot be revalidated."
        )

    from backend.schemas.accounting import AccountingInvoiceLineInput
    from backend.schemas.bookkeeping import PartyInfo

    client = await _resolve_client_model(session, organization_id)
    create_equiv = AccountingInvoiceCreate(
        direction=inv.direction,
        document_kind=inv.document_kind,
        related_invoice_id=inv.related_invoice_id,
        document_id=inv.document_id,
        party_id=inv.party_id,
        party=PartyInfo(
            name=inv.party_name,
            gstin=inv.party_gstin,
            state_code=inv.party_state_code,
        )
        if inv.party_name
        else None,
        place_of_supply=inv.place_of_supply,
        invoice_number=inv.invoice_number,
        invoice_date=inv.invoice_date,
        due_date=inv.due_date,
        period=inv.period,
        currency=inv.currency,
        is_reverse_charge=inv.is_reverse_charge,
        taxable_total=inv.taxable_total,
        cgst_total=inv.cgst_total,
        sgst_total=inv.sgst_total,
        igst_total=inv.igst_total,
        cess_total=inv.cess_total,
        tcs_amount=inv.tcs_amount,
        round_off=inv.round_off,
        grand_total=inv.grand_total,
        lines=[
            AccountingInvoiceLineInput(
                description=line.description,
                hsn_code=line.hsn_code,
                quantity=line.quantity,
                unit_price=line.unit_price,
                taxable_value=line.taxable_value,
                gst_rate=line.gst_rate,
                cgst=line.cgst,
                sgst=line.sgst,
                igst=line.igst,
            )
            for line in inv.lines
        ],
    )
    dup_count = await count_duplicate_invoices(
        session,
        organization_id=organization_id,
        direction=inv.direction,
        document_kind=inv.document_kind,
        normalized_invoice_number=inv.normalized_invoice_number,
        party_gstin=inv.party_gstin,
        party_name=inv.party_name,
        exclude_invoice_id=inv.id,
    )
    validation_status, issues, _ = normalize_invoice_payload_and_validate(
        client=client,
        payload=create_equiv,
        field_confidence=1.0,
        duplicate_matches_found=dup_count,
    )
    new_workflow = (
        inv.workflow_status
        if inv.workflow_status == AccountingInvoiceWorkflowStatus.approved
        and validation_status == "valid"
        else (
            AccountingInvoiceWorkflowStatus.draft
            if validation_status == "valid"
            else AccountingInvoiceWorkflowStatus.needs_review
        )
    )
    updated = await update_accounting_invoice_fields(
        session,
        organization_id=organization_id,
        invoice_id=invoice_id,
        updates={
            "validation_status": validation_status,
            "validation_issues": issues,
            "workflow_status": new_workflow.value,
            "reviewed_by": actor_user_id,
            "reviewed_at": utcnow(),
        },
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="invoice.revalidated",
        audit_details={"validation_status": validation_status},
    )
    if new_workflow != AccountingInvoiceWorkflowStatus.approved:
        await invalidate_unconsumed_reviews_for_entity(
            session,
            organization_id=organization_id,
            entity_type="accounting_invoice",
            entity_id=invoice_id,
            action_type="bookkeeping.post_invoice",
            reason="invoice_revalidated_requires_review",
            actor_user_id=actor_user_id,
        )
    return updated


async def approve_accounting_invoice(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invoice_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    sync_shared_review: bool = True,
) -> AccountingInvoiceOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="approve invoices for posting",
        require_staff=True,
    )

    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    inv = await get_accounting_invoice(
        session, organization_id=organization_id, invoice_id=invoice_id, for_update=True
    )
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} was not found.")
    if inv.workflow_status == AccountingInvoiceWorkflowStatus.approved:
        if sync_shared_review:
            from backend.tools.bookkeeping.approval import _invoice_payload_snapshot

            await sync_approved_posting_review(
                session,
                organization_id=organization_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=invoice_id,
                summary=f"Approve GL posting for invoice {inv.invoice_number}",
                evidence={
                    "invoice_id": str(invoice_id),
                    "invoice_number": inv.invoice_number,
                    "source": "staff_approval",
                },
                proposed_payload=_invoice_payload_snapshot(inv),
                decided_by=actor_user_id,
                actor_role=actor_role,
                notes="Approved via active staff invoice sign-off.",
            )
        return inv
    if inv.workflow_status in (
        AccountingInvoiceWorkflowStatus.posted,
        AccountingInvoiceWorkflowStatus.partially_paid,
        AccountingInvoiceWorkflowStatus.paid,
        AccountingInvoiceWorkflowStatus.voided,
    ):
        raise ConflictError(
            f"Invoice '{inv.invoice_number}' is already '{inv.workflow_status.value}'."
        )
    if inv.validation_status == "invalid":
        raise ConflictError(
            f"Cannot approve invalid invoice '{inv.invoice_number}': {inv.validation_issues}."
        )
    if "SUSPECTED_DUPLICATE_INVOICE_NUMBER" in inv.validation_issues:
        dup_now = await count_duplicate_invoices(
            session,
            organization_id=organization_id,
            direction=inv.direction,
            document_kind=inv.document_kind,
            normalized_invoice_number=inv.normalized_invoice_number,
            party_gstin=inv.party_gstin,
            party_name=inv.party_name,
            exclude_invoice_id=inv.id,
        )
        if dup_now > 0:
            raise ConflictError(
                f"Cannot approve invoice '{inv.invoice_number}' while an active duplicate remains."
            )

    approved_inv = await update_accounting_invoice_fields(
        session,
        organization_id=organization_id,
        invoice_id=invoice_id,
        updates={
            "workflow_status": AccountingInvoiceWorkflowStatus.approved.value,
            "reviewed_by": actor_user_id,
            "reviewed_at": utcnow(),
        },
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="invoice.approved",
        audit_details={"invoice_number": inv.invoice_number},
    )
    await resolve_pending_reviews_for_entity(
        session,
        organization_id=organization_id,
        entity_type="accounting_invoice",
        entity_id=invoice_id,
        decided_by=actor_user_id,
        resolution_notes="Resolved via reviewer invoice approval.",
    )
    if sync_shared_review:
        from backend.tools.bookkeeping.approval import _invoice_payload_snapshot

        await sync_approved_posting_review(
            session,
            organization_id=organization_id,
            action_type="bookkeeping.post_invoice",
            entity_type="accounting_invoice",
            entity_id=invoice_id,
            summary=f"Approve GL posting for invoice {approved_inv.invoice_number}",
            evidence={
                "invoice_id": str(invoice_id),
                "invoice_number": approved_inv.invoice_number,
                "source": "staff_approval",
            },
            proposed_payload=_invoice_payload_snapshot(approved_inv),
            decided_by=actor_user_id,
            actor_role=actor_role,
            notes="Approved via active staff invoice sign-off.",
        )
    return approved_inv


async def _resolve_default_account_id(
    session: AsyncSession, *, organization_id: UUID, explicit_id: UUID | None, default_code: str
) -> UUID:
    if explicit_id is not None:
        acct = await get_account(session, organization_id=organization_id, account_id=explicit_id)
        if acct is None or not acct.is_active:
            raise ConflictError(f"Account {explicit_id} was not found or is inactive.")
        return acct.id
    acct = await get_account_by_code(session, organization_id=organization_id, code=default_code)
    if acct is None or not acct.is_active:
        raise ConflictError(
            f"Default account '{default_code}' is missing or inactive; "
            "seed Chart of Accounts or supply explicit account ID."
        )
    return acct.id


async def post_accounting_invoice(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invoice_id: UUID,
    post_request: AccountingInvoicePostRequest | None = None,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> tuple[AccountingInvoiceOut, JournalEntryOut]:
    """Post an approved (or clean valid draft) invoice strictly via double-entry journal engine."""
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="post accounting invoices to the General Ledger",
        require_staff=True,
    )
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    req = post_request or AccountingInvoicePostRequest()
    inv = await get_accounting_invoice(
        session, organization_id=organization_id, invoice_id=invoice_id, for_update=True
    )
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} was not found.")
    pending_reviews = await count_pending_reviews_for_entity(
        session,
        organization_id=organization_id,
        entity_type="accounting_invoice",
        entity_id=inv.id,
    )
    if pending_reviews > 0:
        raise ConflictError(
            f"Invoice '{inv.invoice_number}' has {pending_reviews} pending review item(s) "
            "and cannot be posted until resolved."
        )
    if inv.posted_journal_id is not None:
        raise ConflictError(f"Invoice '{inv.invoice_number}' has already been posted.")
    if inv.workflow_status == AccountingInvoiceWorkflowStatus.needs_review:
        raise ConflictError(
            f"Invoice '{inv.invoice_number}' requires human review/approval before posting."
        )
    if inv.workflow_status == AccountingInvoiceWorkflowStatus.voided:
        raise ConflictError(f"Voided invoice '{inv.invoice_number}' cannot be posted.")
    if inv.validation_status == "invalid":
        raise ConflictError(f"Invalid invoice '{inv.invoice_number}' cannot be posted.")
    dup_now = await count_duplicate_invoices(
        session,
        organization_id=organization_id,
        direction=inv.direction,
        document_kind=inv.document_kind,
        normalized_invoice_number=inv.normalized_invoice_number,
        party_gstin=inv.party_gstin,
        party_name=inv.party_name,
        exclude_invoice_id=inv.id,
    )
    if dup_now > 0:
        raise ConflictError(
            f"Cannot post invoice '{inv.invoice_number}' while an active duplicate exists."
        )

    ar_ap_default = "1100" if inv.direction == "sales" else "2010"
    rev_exp_default = "4010" if inv.direction == "sales" else "5010"
    gst_default = "2100" if inv.direction == "sales" else "1200"

    ar_ap_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=req.receivable_or_payable_account_id,
        default_code=ar_ap_default,
    )
    rev_exp_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=req.revenue_or_expense_account_id,
        default_code=rev_exp_default,
    )
    gst_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=req.gst_account_id,
        default_code=gst_default,
    )
    rcm_out_gst_id: UUID | None = None
    if inv.direction == "purchase" and inv.is_reverse_charge:
        rcm_out_gst_id = await _resolve_default_account_id(
            session,
            organization_id=organization_id,
            explicit_id=None,
            default_code="2100",
        )
    round_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=req.rounding_account_id,
        default_code="5910",
    )

    memo = req.memo or (
        f"{inv.direction.title()} {inv.document_kind.value} {inv.invoice_number} ({inv.party_name})"
    )
    lines = build_invoice_posting_lines(
        direction=inv.direction,
        document_kind=inv.document_kind,
        taxable_total=inv.taxable_total,
        cgst_total=inv.cgst_total,
        sgst_total=inv.sgst_total,
        igst_total=inv.igst_total,
        cess_total=inv.cess_total,
        tcs_amount=inv.tcs_amount,
        round_off=inv.round_off,
        grand_total=inv.grand_total,
        is_reverse_charge=inv.is_reverse_charge,
        party_id=inv.party_id,
        ar_or_ap_account_id=ar_ap_id,
        rev_or_exp_account_id=rev_exp_id,
        input_or_output_gst_account_id=gst_id,
        rcm_output_gst_account_id=rcm_out_gst_id,
        rounding_account_id=round_id,
        memo_prefix=inv.invoice_number,
    )

    journal = await create_journal_entry(
        session,
        organization_id=organization_id,
        payload=JournalEntryCreate(
            entry_date=inv.invoice_date,
            period=inv.period,
            currency=inv.currency,
            source_type=JournalSourceType.invoice,
            source_id=inv.id,
            memo=memo,
            idempotency_key=(
                f"invoice-post:{inv.id}"
                if inv.reversal_count == 0
                else f"invoice-post:{inv.id}:v{inv.reversal_count + 1}"
            ),
            lines=lines,
            auto_post=True,
        ),
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    updated_inv = await update_accounting_invoice_fields(
        session,
        organization_id=organization_id,
        invoice_id=inv.id,
        updates={
            "workflow_status": AccountingInvoiceWorkflowStatus.posted.value,
            "posted_journal_id": journal.id,
        },
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="invoice.posted",
        audit_details={"journal_id": str(journal.id), "entry_number": journal.entry_number},
    )
    return updated_inv, journal


# ---------------------------------------------------------------------------
# Expenses Workflow
# ---------------------------------------------------------------------------


async def create_accounting_expense(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: ExpenseCreate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> ExpenseOut:
    if actor_user_id is not None or actor_role is not None:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="create accounting expenses",
            require_staff=False,
        )
    await ensure_active_client_exists(session, organization_id)
    for acct_id in (payload.expense_account_id, payload.payment_account_id):
        if acct_id is not None:
            acct = await get_account(session, organization_id=organization_id, account_id=acct_id)
            if acct is None or not acct.is_active:
                raise ConflictError("Specified account does not exist or is inactive.")
            if acct.currency != payload.currency:
                raise BadRequestError("Expense account currency mismatch.")

    status_str, reasons = classify_expense_workflow_status(
        classification=payload.expense_classification,
        is_business_expense=payload.is_business_expense,
        category_confidence=payload.category_confidence,
    )
    return await insert_accounting_expense(
        session,
        organization_id=organization_id,
        payload=payload,
        extraction_id=None,
        workflow_status=ExpenseWorkflowStatus(status_str),
        review_reasons=reasons,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def create_expense_from_extraction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    request: ExpenseFromExtractionRequest,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> ExpenseOut:
    """Create an accounting expense from a Phase 2 extraction idempotently under org lock."""
    if actor_user_id is not None or actor_role is not None:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="prepare accounting expense from extraction",
            require_staff=False,
        )
    await acquire_org_advisory_lock(
        session, namespace="extraction_stage", organization_id=organization_id
    )
    existing = await get_accounting_expense_by_extraction(
        session, organization_id=organization_id, extraction_id=request.extraction_id
    )
    if existing is not None:
        return existing

    extraction = await get_document_extraction_by_id(
        session, organization_id=organization_id, extraction_id=request.extraction_id
    )
    if extraction is None:
        raise NotFoundError(f"Extraction {request.extraction_id} was not found.")
    try:
        (
            vendor_name,
            receipt_date,
            taxable,
            cgst,
            sgst,
            igst,
            cess,
            round_off,
            total,
            currency,
            is_ambiguous,
            receipt_cat_conf,
        ) = extract_receipt_defaults(extraction)
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    classification = request.expense_classification or (
        ExpenseClassification.ambiguous if is_ambiguous else ExpenseClassification.business
    )
    confidence = (
        request.category_confidence
        if request.category_confidence is not None
        else (
            receipt_cat_conf
            if receipt_cat_conf is not None
            else (extraction.overall_confidence or 0.0)
        )
    )
    is_business = classification == ExpenseClassification.business
    payload = ExpenseCreate(
        document_id=extraction.document_id,
        vendor_name=vendor_name,
        expense_date=receipt_date,
        period=derive_period_from_date(receipt_date),
        currency=currency,
        expense_account_id=request.expense_account_id,
        payment_account_id=request.payment_account_id,
        taxable_amount=taxable,
        cgst_amount=cgst,
        sgst_amount=sgst,
        igst_amount=igst,
        cess_amount=cess,
        round_off=round_off,
        total_amount=total,
        expense_classification=classification,
        is_business_expense=is_business,
        category_confidence=confidence,
        notes=request.notes,
    )
    status_str, reasons = classify_expense_workflow_status(
        classification=classification,
        is_business_expense=is_business,
        category_confidence=confidence,
    )
    try:
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                return await insert_accounting_expense(
                    session,
                    organization_id=organization_id,
                    payload=payload,
                    extraction_id=extraction.id,
                    workflow_status=ExpenseWorkflowStatus(status_str),
                    review_reasons=reasons,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                )
        return await insert_accounting_expense(
            session,
            organization_id=organization_id,
            payload=payload,
            extraction_id=extraction.id,
            workflow_status=ExpenseWorkflowStatus(status_str),
            review_reasons=reasons,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )
    except IntegrityError:
        winner = await get_accounting_expense_by_extraction(
            session, organization_id=organization_id, extraction_id=request.extraction_id
        )
        if winner is not None:
            return winner
        raise


async def approve_accounting_expense(
    session: AsyncSession,
    *,
    organization_id: UUID,
    expense_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    classification: ExpenseClassification | None = None,
    expense_account_id: UUID | None = None,
    sync_shared_review: bool = True,
) -> ExpenseOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="approve expenses",
        require_staff=True,
    )
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    exp = await get_accounting_expense(
        session, organization_id=organization_id, expense_id=expense_id, for_update=True
    )
    if exp is None:
        raise NotFoundError(f"Expense {expense_id} was not found.")
    if exp.posted_journal_id is not None or exp.workflow_status == ExpenseWorkflowStatus.posted:
        raise ConflictError("Expense is already posted.")
    if exp.workflow_status == ExpenseWorkflowStatus.rejected:
        raise ConflictError(f"Rejected expense '{exp.vendor_name}' cannot be approved.")

    target_class = classification or exp.expense_classification
    if target_class == ExpenseClassification.ambiguous:
        raise BadRequestError(
            "Cannot approve expense with 'ambiguous' classification; "
            "resolve to 'business' or 'personal'."
        )
    target_is_business = target_class == ExpenseClassification.business
    target_exp_acct = (
        expense_account_id if expense_account_id is not None else exp.expense_account_id
    )
    if target_exp_acct is not None:
        acct = await get_account(
            session, organization_id=organization_id, account_id=target_exp_acct
        )
        if acct is None or not acct.is_active:
            raise ConflictError("Expense account does not exist or is inactive.")

    approved_exp = await update_accounting_expense_fields(
        session,
        organization_id=organization_id,
        expense_id=expense_id,
        updates={
            "expense_classification": target_class.value,
            "is_business_expense": target_is_business,
            "expense_account_id": target_exp_acct,
            "workflow_status": ExpenseWorkflowStatus.approved.value,
        },
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="expense.approved",
        audit_details={"classification": target_class.value},
    )
    await resolve_pending_reviews_for_entity(
        session,
        organization_id=organization_id,
        entity_type="accounting_expense",
        entity_id=expense_id,
        decided_by=actor_user_id,
        resolution_notes="Resolved via reviewer expense approval.",
    )
    if sync_shared_review:
        from backend.tools.bookkeeping.approval import _expense_payload_snapshot

        await sync_approved_posting_review(
            session,
            organization_id=organization_id,
            action_type="bookkeeping.post_expense",
            entity_type="accounting_expense",
            entity_id=expense_id,
            summary=f"Approve GL posting for expense ({approved_exp.vendor_name})",
            evidence={
                "expense_id": str(expense_id),
                "vendor_name": approved_exp.vendor_name,
                "source": "staff_approval",
            },
            proposed_payload=_expense_payload_snapshot(approved_exp),
            decided_by=actor_user_id,
            actor_role=actor_role,
            notes="Approved via active staff expense sign-off.",
        )
    return approved_exp


async def post_accounting_expense(
    session: AsyncSession,
    *,
    organization_id: UUID,
    expense_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> tuple[ExpenseOut, JournalEntryOut]:
    """Post an approved (or clean high-confidence) expense via Double-Entry Journal Engine."""
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="post accounting expenses to the General Ledger",
        require_staff=True,
    )
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    exp = await get_accounting_expense(
        session, organization_id=organization_id, expense_id=expense_id, for_update=True
    )
    if exp is None:
        raise NotFoundError(f"Expense {expense_id} was not found.")
    pending_reviews = await count_pending_reviews_for_entity(
        session,
        organization_id=organization_id,
        entity_type="accounting_expense",
        entity_id=exp.id,
    )
    if pending_reviews > 0:
        raise ConflictError(
            f"Expense '{exp.vendor_name}' has {pending_reviews} pending review item(s) "
            "and cannot be posted until resolved."
        )
    if exp.posted_journal_id is not None:
        raise ConflictError("Expense has already been posted.")
    if exp.workflow_status in (
        ExpenseWorkflowStatus.needs_review,
        ExpenseWorkflowStatus.rejected,
    ):
        raise ConflictError(f"Expense cannot be posted in status '{exp.workflow_status.value}'.")
    if exp.expense_classification == ExpenseClassification.ambiguous:
        raise ConflictError("Ambiguous expense must be reviewed before posting.")

    expense_acct_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=exp.expense_account_id,
        default_code="5900",
    )
    drawings_acct_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=None,
        default_code="3010",
    )
    input_gst_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=None,
        default_code="1200",
    )
    payment_acct_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=exp.payment_account_id,
        default_code="1010",
    )

    is_biz = (
        exp.is_business_expense and exp.expense_classification == ExpenseClassification.business
    )
    rounding_acct_id: UUID | None = None
    if is_biz and quantize_money(exp.round_off) != Decimal("0.00"):
        rounding_acct_id = await _resolve_default_account_id(
            session,
            organization_id=organization_id,
            explicit_id=None,
            default_code="5910",
        )

    gst_total = quantize_money(exp.cgst_amount + exp.sgst_amount + exp.igst_amount)
    lines = build_expense_posting_lines(
        is_business_expense=is_biz,
        taxable_amount=exp.taxable_amount,
        gst_total=gst_total,
        cess_amount=exp.cess_amount,
        round_off=exp.round_off,
        total_amount=exp.total_amount,
        party_id=exp.party_id,
        expense_account_id=expense_acct_id,
        drawings_account_id=drawings_acct_id,
        input_gst_account_id=input_gst_id,
        payment_account_id=payment_acct_id,
        rounding_account_id=rounding_acct_id,
        memo_prefix=exp.vendor_name,
    )

    journal = await create_journal_entry(
        session,
        organization_id=organization_id,
        payload=JournalEntryCreate(
            entry_date=exp.expense_date,
            period=exp.period,
            currency=exp.currency,
            source_type=JournalSourceType.expense,
            source_id=exp.id,
            memo=f"Expense ({exp.expense_classification.value}): {exp.vendor_name}",
            idempotency_key=(
                f"expense-post:{exp.id}"
                if exp.reversal_count == 0
                else f"expense-post:{exp.id}:v{exp.reversal_count + 1}"
            ),
            lines=lines,
            auto_post=True,
        ),
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    updated_exp = await update_accounting_expense_fields(
        session,
        organization_id=organization_id,
        expense_id=exp.id,
        updates={
            "workflow_status": ExpenseWorkflowStatus.posted.value,
            "posted_journal_id": journal.id,
        },
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="expense.posted",
        audit_details={
            "journal_id": str(journal.id),
            "is_business_expense": exp.is_business_expense,
        },
    )
    return updated_exp, journal


# ---------------------------------------------------------------------------
# Review Decision Dispatcher
# ---------------------------------------------------------------------------


async def resolve_bookkeeping_review(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    decision: BookkeepingReviewDecisionRequest,
) -> BookkeepingReviewItemOut:
    return await decide_review_item(
        session,
        organization_id=organization_id,
        review_id=review_id,
        decided_by=actor_user_id,
        actor_role=actor_role,
        payload=decision,
    )


async def seed_org_defaults(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
) -> None:
    """Ensure organization has Chart of Accounts seeded before automated flows."""
    await seed_default_chart_of_accounts(
        session, organization_id=organization_id, currency=currency
    )


async def reverse_posted_journal(
    session: AsyncSession,
    *,
    organization_id: UUID,
    journal_id: UUID,
    payload: JournalReversalRequest,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> JournalEntryOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="reverse posted journal entries",
        require_staff=True,
    )
    return await reverse_journal_entry(
        session,
        organization_id=organization_id,
        journal_id=journal_id,
        reversal_date=payload.reversal_date,
        reason=payload.reason,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def post_draft_journal(
    session: AsyncSession,
    *,
    organization_id: UUID,
    journal_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> JournalEntryOut:
    from backend.schemas.accounting import JournalStatus

    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="post draft journal entries",
        require_staff=True,
    )
    return await transition_journal_status(
        session,
        organization_id=organization_id,
        journal_id=journal_id,
        target_status=JournalStatus.posted,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def void_unposted_invoice(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invoice_id: UUID,
    reason: str,
    actor_user_id: UUID,
    actor_role: str,
) -> AccountingInvoiceOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="void unposted invoices",
        require_staff=True,
    )
    if not reason or len(reason.strip()) < 3:
        raise BadRequestError("A non-empty reason is required to void an invoice.")
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    inv = await get_accounting_invoice(
        session, organization_id=organization_id, invoice_id=invoice_id, for_update=True
    )
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} was not found.")
    if inv.posted_journal_id is not None or inv.workflow_status in (
        AccountingInvoiceWorkflowStatus.posted,
        AccountingInvoiceWorkflowStatus.partially_paid,
        AccountingInvoiceWorkflowStatus.paid,
    ):
        raise ConflictError(
            "Posted invoices cannot be voided directly; "
            "reverse the posted journal or issue a credit/debit note."
        )
    if inv.workflow_status == AccountingInvoiceWorkflowStatus.voided:
        return inv
    await invalidate_unconsumed_reviews_for_entity(
        session,
        organization_id=organization_id,
        entity_type="accounting_invoice",
        entity_id=invoice_id,
        action_type="bookkeeping.post_invoice",
        reason="invoice_voided",
        actor_user_id=actor_user_id,
    )
    return await update_accounting_invoice_fields(
        session,
        organization_id=organization_id,
        invoice_id=invoice_id,
        updates={"workflow_status": AccountingInvoiceWorkflowStatus.voided.value},
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="invoice.voided",
        audit_details={"reason": reason.strip()},
    )


async def post_party_opening_balance(
    session: AsyncSession,
    *,
    organization_id: UUID,
    party_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> JournalEntryOut:
    """Explicitly post a party's opening balance against Owner Capital (never revenue/expense)."""
    from decimal import Decimal

    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="post party opening balance journals",
        require_staff=True,
    )
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )
    party = await get_party(session, organization_id=organization_id, party_id=party_id)
    if party is None:
        raise NotFoundError(f"Party {party_id} was not found.")
    if party.opening_balance_journal_id is not None:
        raise ConflictError(f"Party '{party.name}' opening balance is already posted.")
    if (
        party.opening_balance <= Decimal("0.00")
        or party.opening_balance_side == OpeningBalanceSide.none
    ):
        raise BadRequestError(f"Party '{party.name}' has no non-zero opening balance to post.")
    if party.opening_balance_date is None:
        raise BadRequestError("opening_balance_date is required before posting an opening balance.")

    default_control_code = "1100" if party.party_type == PartyType.customer else "2010"
    party_acct_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=party.default_account_id,
        default_code=default_control_code,
    )
    equity_acct_id = await _resolve_default_account_id(
        session,
        organization_id=organization_id,
        explicit_id=None,
        default_code="3000",
    )

    amt = quantize_money(party.opening_balance)
    is_debit = party.opening_balance_side == OpeningBalanceSide.debit
    lines = [
        JournalLineInput(
            account_id=party_acct_id,
            party_id=party.id,
            debit=amt if is_debit else Decimal("0.00"),
            credit=Decimal("0.00") if is_debit else amt,
            memo=f"Opening balance for {party.name}",
        ),
        JournalLineInput(
            account_id=equity_acct_id,
            party_id=party.id,
            debit=Decimal("0.00") if is_debit else amt,
            credit=amt if is_debit else Decimal("0.00"),
            memo=f"Opening balance equity offset for {party.name}",
        ),
    ]
    journal = await create_journal_entry(
        session,
        organization_id=organization_id,
        payload=JournalEntryCreate(
            entry_date=party.opening_balance_date,
            period=derive_period_from_date(party.opening_balance_date),
            currency=party.opening_balance_currency,
            source_type=JournalSourceType.opening_balance,
            source_id=party.id,
            memo=f"Opening balance for {party.name}",
            idempotency_key=f"party-opening-balance:{party.id}",
            lines=lines,
            auto_post=True,
        ),
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    await link_party_opening_balance_journal(
        session, organization_id=organization_id, party_id=party.id, journal_id=journal.id
    )
    return journal
