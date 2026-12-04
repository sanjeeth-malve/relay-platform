"""Tax tools routed exclusively through the centralized RELAY Tool Executor."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, ForbiddenError, NotFoundError, RelayError
from backend.db.runtime.reviews import verify_and_consume_review_approval
from backend.db.runtime.tables import review_items_table
from backend.db.tax.gst_returns import get_tax_return_draft_by_id
from backend.schemas.reviews import ReviewCategory
from backend.schemas.shared.enums import Role
from backend.schemas.tax import ExternalGstr2bRecord, FilingAttemptStatus, GstReturnType
from backend.services.tax.gst_service import (
    TAX_RETURN_ACTION_TYPE,
    TAX_RETURN_ENTITY_TYPE,
    build_tax_review_payload,
    get_gst_readiness,
    prepare_gstr1_return,
    prepare_gstr3b_return,
    run_gst_reconciliation,
    submit_gst_return_filing,
)
from backend.tools.framework.executor import ToolPersistedFailureError
from backend.tools.framework.models import (
    ApprovalCheckResult,
    ExecutionContext,
    ToolRisk,
    ToolSpec,
)


class TaxPeriodInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


class TaxReadinessOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: str
    ready_to_prepare: bool
    ready_to_approve: bool
    organization_gstin: str | None = None
    posted_sales_count: int
    posted_purchase_count: int
    posted_expense_count: int
    unposted_invoice_count: int
    unposted_expense_count: int
    open_critical_discrepancies: int
    blocking_error_count: int
    warning_count: int


class TaxReconcileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    gstr2b_records: list[ExternalGstr2bRecord] = Field(default_factory=list)


class TaxReconcileOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reconciliation_id: str
    period: str
    source_type: str
    discrepancy_count: int
    critical_discrepancy_count: int
    summary: dict[str, Any] = Field(default_factory=dict)


class TaxPrepareReturnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    change_reason: str = Field(
        default="Tax agent deterministic preparation",
        min_length=3,
        max_length=240,
    )


class TaxPreparedReturnOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: str
    period: str
    return_type: str
    status: str
    version: int
    payload_hash: str
    rule_version: str
    valid: bool
    error_count: int
    warning_count: int


class TaxSubmitReturnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: UUID
    idempotency_key: str = Field(min_length=4, max_length=128)
    review_id: UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)
    provider_mode: str | None = None
    simulated_provider_mode: Literal[
        "success",
        "validation_error",
        "timeout_uncertain",
        "delayed_ack",
        "provider_rejected",
    ] = "success"


class TaxSubmitReturnOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: str
    draft_id: str
    status: str
    draft_status: str
    provider_name: str
    is_live_statutory_filing: bool = False
    provider_reference_id: str | None = None
    acknowledgement_number: str | None = None
    version_number: int


async def _handle_get_gst_readiness(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> TaxReadinessOutput:
    args = TaxPeriodInput.model_validate(validated_input)
    res = await get_gst_readiness(
        session,
        organization_id=ctx.organization_id,
        period=args.period,
        persist_period=False,
    )
    return TaxReadinessOutput(
        period=res.period,
        ready_to_prepare=res.is_ready_for_preparation,
        ready_to_approve=res.ready_to_approve,
        organization_gstin=res.organization_gstin,
        posted_sales_count=res.posted_sales_count,
        posted_purchase_count=res.posted_purchase_count,
        posted_expense_count=res.posted_expense_count,
        unposted_invoice_count=res.draft_or_unposted_invoice_count,
        unposted_expense_count=res.draft_or_unposted_expense_count,
        open_critical_discrepancies=res.open_critical_discrepancies,
        blocking_error_count=len(res.blockers),
        warning_count=len(res.warnings),
    )


async def _handle_reconcile_gst_period(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> TaxReconcileOutput:
    args = TaxReconcileInput.model_validate(validated_input)
    recon = await run_gst_reconciliation(
        session,
        organization_id=ctx.organization_id,
        period=args.period,
        gstr2b_records=args.gstr2b_records,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return TaxReconcileOutput(
        reconciliation_id=str(recon.id),
        period=recon.period,
        source_type=recon.source_type,
        discrepancy_count=recon.discrepancy_count,
        critical_discrepancy_count=recon.critical_discrepancy_count,
        summary=recon.summary,
    )


async def _handle_prepare_return(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
    *,
    return_type: GstReturnType,
) -> TaxPreparedReturnOutput:
    args = TaxPrepareReturnInput.model_validate(validated_input)
    fn = prepare_gstr1_return if return_type == GstReturnType.gstr_1 else prepare_gstr3b_return
    draft = await fn(
        session,
        organization_id=ctx.organization_id,
        period=args.period,
        change_reason=args.change_reason,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return TaxPreparedReturnOutput(
        draft_id=str(draft.id),
        period=draft.period,
        return_type=draft.return_type.value,
        status=draft.status.value,
        version=draft.current_version,
        payload_hash=draft.payload_hash,
        rule_version=draft.rule_version,
        valid=draft.validation_report.is_ready_for_filing,
        error_count=draft.validation_report.blocking_error_count,
        warning_count=draft.validation_report.warning_count,
    )


async def _handle_prepare_gstr1(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> TaxPreparedReturnOutput:
    return await _handle_prepare_return(
        session, validated_input, ctx, return_type=GstReturnType.gstr_1
    )


async def _handle_prepare_gstr3b(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> TaxPreparedReturnOutput:
    return await _handle_prepare_return(
        session, validated_input, ctx, return_type=GstReturnType.gstr_3b
    )


async def _verify_gst_submission_approval(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> ApprovalCheckResult:
    args = TaxSubmitReturnInput.model_validate(validated_input)
    try:
        draft = await get_tax_return_draft_by_id(
            session,
            organization_id=ctx.organization_id,
            draft_id=args.draft_id,
        )
    except NotFoundError as exc:
        return ApprovalCheckResult(approved=False, reason=exc.message)

    target_review_id = args.review_id or draft.review_item_id
    if target_review_id is None:
        latest_rev = (
            (
                await session.execute(
                    sa.select(review_items_table)
                    .where(
                        review_items_table.c.organization_id == ctx.organization_id,
                        review_items_table.c.action_type == TAX_RETURN_ACTION_TYPE,
                        review_items_table.c.entity_type == TAX_RETURN_ENTITY_TYPE,
                        review_items_table.c.entity_id == draft.id,
                    )
                    .order_by(review_items_table.c.created_at.desc())
                    .limit(1)
                )
            )
            .mappings()
            .first()
        )
        if latest_rev is not None:
            target_review_id = latest_rev["id"]

    if target_review_id is None:
        return ApprovalCheckResult(
            approved=False,
            reason="GST return submission requires an approved HITL review item.",
        )

    try:
        verified = await verify_and_consume_review_approval(
            session,
            organization_id=ctx.organization_id,
            review_id=target_review_id,
            expected_action_type=TAX_RETURN_ACTION_TYPE,
            expected_entity_type=TAX_RETURN_ENTITY_TYPE,
            expected_entity_id=draft.id,
            live_payload=build_tax_review_payload(draft),
            executing_actor_id=ctx.user_id,
            consume=False,
            expected_category=ReviewCategory.gst_return_approval,
            expected_version=args.expected_version or draft.current_version,
        )
    except (ConflictError, ForbiddenError, RelayError) as exc:
        return ApprovalCheckResult(
            approved=False,
            reason=exc.message,
            review_item_id=target_review_id,
        )

    return ApprovalCheckResult(
        approved=True,
        reason="Verified cryptographically bound single-use GST return approval.",
        review_item_id=verified["id"],
        approved_by=verified["decided_by"],
        approved_at=verified["decided_at"],
    )


async def _handle_submit_gst_return(
    session: AsyncSession,
    validated_input: BaseModel,
    ctx: ExecutionContext,
) -> TaxSubmitReturnOutput:
    args = TaxSubmitReturnInput.model_validate(validated_input)
    attempt, updated_draft = await submit_gst_return_filing(
        session,
        organization_id=ctx.organization_id,
        draft_id=args.draft_id,
        idempotency_key=args.idempotency_key,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        review_id=args.review_id,
        expected_version=args.expected_version,
        provider_mode=args.provider_mode,
        simulated_provider_mode=args.simulated_provider_mode,
        task_id=ctx.task_id,
        tool_execution_id=ctx.tool_execution_id,
        consume_review=True,
    )
    out = TaxSubmitReturnOutput(
        attempt_id=str(attempt.id),
        draft_id=str(updated_draft.id),
        status=attempt.status.value,
        draft_status=updated_draft.status.value,
        provider_name=attempt.provider_name,
        is_live_statutory_filing=attempt.is_live_statutory_filing,
        provider_reference_id=attempt.provider_reference_id,
        acknowledgement_number=attempt.acknowledgement_number,
        version_number=attempt.version_number,
    )
    if attempt.status == FilingAttemptStatus.failed:
        raise ToolPersistedFailureError(
            code=attempt.error_code or "TAX_FILING_FAILED",
            message=attempt.error_message or "GST return filing failed at provider.",
            output=out,
        )
    return out


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="tax.get_gst_readiness",
        version="1.0.0",
        domain="tax",
        description="Read verified bookkeeping & GL data to check GST compliance readiness.",
        risk_level=ToolRisk.read,
        read_only=True,
        requires_human_approval=False,
        allowed_roles=frozenset({Role.client, Role.reviewer, Role.admin}),
        allow_system_execution=True,
        input_schema=TaxPeriodInput,
        output_schema=TaxReadinessOutput,
        handler=_handle_get_gst_readiness,
    ),
    ToolSpec(
        name="tax.reconcile_gst_period",
        version="1.0.0",
        domain="tax",
        description="Run deterministic books vs GL vs GSTR-2B reconciliation for a GST period.",
        risk_level=ToolRisk.write,
        read_only=False,
        requires_human_approval=False,
        allowed_roles=frozenset({Role.reviewer, Role.admin}),
        allow_system_execution=True,
        input_schema=TaxReconcileInput,
        output_schema=TaxReconcileOutput,
        handler=_handle_reconcile_gst_period,
    ),
    ToolSpec(
        name="tax.prepare_gstr1",
        version="1.0.0",
        domain="tax",
        description="Prepare a versioned deterministic GSTR-1 return draft from posted sales.",
        risk_level=ToolRisk.write,
        read_only=False,
        requires_human_approval=False,
        allowed_roles=frozenset({Role.reviewer, Role.admin}),
        allow_system_execution=True,
        input_schema=TaxPrepareReturnInput,
        output_schema=TaxPreparedReturnOutput,
        handler=_handle_prepare_gstr1,
    ),
    ToolSpec(
        name="tax.prepare_gstr3b",
        version="1.0.0",
        domain="tax",
        description="Prepare a versioned deterministic GSTR-3B draft with Rule 88A offset math.",
        risk_level=ToolRisk.write,
        read_only=False,
        requires_human_approval=False,
        allowed_roles=frozenset({Role.reviewer, Role.admin}),
        allow_system_execution=True,
        input_schema=TaxPrepareReturnInput,
        output_schema=TaxPreparedReturnOutput,
        handler=_handle_prepare_gstr3b,
    ),
    ToolSpec(
        name="tax.submit_gst_return",
        version="1.0.0",
        domain="tax",
        description="Submit an approved GST return draft via configured GST filing provider.",
        risk_level=ToolRisk.consequential,
        read_only=False,
        requires_human_approval=True,
        allowed_roles=frozenset({Role.reviewer, Role.admin}),
        allow_system_execution=False,
        supports_idempotency=True,
        manages_own_transactions=True,
        input_schema=TaxSubmitReturnInput,
        output_schema=TaxSubmitReturnOutput,
        handler=_handle_submit_gst_return,
        approval_verifier=_verify_gst_submission_approval,
    ),
)

TAX_ALLOWED_TOOL_NAMES: frozenset[str] = frozenset(spec.name for spec in TOOLS)
