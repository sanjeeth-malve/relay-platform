"""Authenticated, organization-scoped Email outbox status, retry, cancel & observability API."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    AuthContext,
    RequestScopeInput,
    get_current_user,
    get_request_scope_input,
    resolve_scoped_organization_id,
    revalidate_actor_membership_in_tx,
)
from backend.core.errors import ForbiddenError
from backend.db.email_outbox import (
    get_email_outbox_entry,
    get_email_outbox_observability,
    list_email_outbox_entries_paginated,
    resolve_uncertain_email_outbox_entry,
    retry_email_outbox_entry,
)
from backend.db.runtime.tools import record_runtime_audit_event
from backend.db.session import get_db_session
from backend.schemas.email import (
    EmailDeliveryListOut,
    EmailDeliverySummaryOut,
    EmailObservabilityOut,
    EmailOutboxOut,
    EmailOutboxStatus,
)
from backend.schemas.shared.enums import Role
from backend.tools.email.tools import cancel_single_pending_email

router = APIRouter(prefix="/email", tags=["email"])


class EmailRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_uncertain_retry: bool = False


class EmailResolveUncertainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: Literal["sent", "dead_letter"]
    rationale: str = Field(min_length=5, max_length=500)

    @field_validator("rationale")
    @classmethod
    def _non_blank_rationale(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 5:
            raise ValueError("Resolution rationale must be at least 5 non-whitespace characters.")
        return cleaned


class EmailCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        default="Cancelled via authorized API request.", min_length=3, max_length=500
    )


def _to_summary(row: EmailOutboxOut) -> EmailDeliverySummaryOut:
    return EmailDeliverySummaryOut(
        id=row.id,
        organization_id=row.organization_id,
        email_type=row.email_type,
        template_id=row.template_id,
        template_version=row.template_version,
        status=row.status,
        attempt_count=row.attempt_count,
        max_attempts=row.max_attempts,
        next_attempt_at=row.next_attempt_at,
        last_attempt_at=row.last_attempt_at,
        provider_name=row.provider_name,
        provider_message_id=row.provider_message_id,
        last_error_code=row.last_error_code,
        last_error_classification=row.last_error_classification,
        correlation_type=row.correlation_type,
        correlation_id=row.correlation_id,
        idempotency_key=row.idempotency_key,
        sent_at=row.sent_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _require_business_role(current_user: AuthContext, *, require_reviewer: bool = False) -> None:
    if current_user.role not in (Role.client, Role.reviewer):
        raise ForbiddenError("Only client and reviewer business roles may access email endpoints.")
    if require_reviewer and current_user.role != Role.reviewer:
        raise ForbiddenError("Only an authorized reviewer may perform this email operation.")


async def _resolve_org_id(
    session: AsyncSession,
    *,
    current_user: AuthContext,
    scope: RequestScopeInput,
    action: str,
    require_reviewer: bool = False,
) -> UUID:
    _require_business_role(current_user, require_reviewer=require_reviewer)
    org_id = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        action=action,
        require_staff=require_reviewer,
        allow_unscoped_staff_in_dev=False,
    )
    if org_id is None:
        raise ForbiddenError("Organization context is required.")
    return org_id


@router.get(
    "/deliveries",
    response_model=EmailDeliveryListOut,
    summary="List email outbox deliveries for the authorized organization",
)
async def list_email_deliveries_route(
    status: EmailOutboxStatus | None = Query(default=None),
    correlation_type: str | None = Query(default=None, min_length=1, max_length=64),
    correlation_id: UUID | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> EmailDeliveryListOut:
    entered_in_tx = session.in_transaction()
    try:
        org_id = await _resolve_org_id(
            session, current_user=current_user, scope=scope, action="list email deliveries"
        )
        items, total = await list_email_outbox_entries_paginated(
            session,
            organization_id=org_id,
            status=status,
            correlation_type=correlation_type,
            correlation_id=correlation_id,
            limit=limit,
            offset=offset,
        )
        return EmailDeliveryListOut(
            organization_id=org_id,
            items=[_to_summary(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


@router.get(
    "/deliveries/{outbox_id}",
    response_model=EmailDeliverySummaryOut,
    summary="Get sanitized email delivery status by outbox ID",
)
async def get_email_delivery_route(
    outbox_id: UUID,
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> EmailDeliverySummaryOut:
    entered_in_tx = session.in_transaction()
    try:
        org_id = await _resolve_org_id(
            session, current_user=current_user, scope=scope, action="inspect email delivery"
        )
        item = await get_email_outbox_entry(session, organization_id=org_id, outbox_id=outbox_id)
        return _to_summary(item)
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


@router.get(
    "/observability",
    response_model=EmailObservabilityOut,
    summary="Get safe operational metrics for the organization email outbox",
)
async def get_email_observability_route(
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> EmailObservabilityOut:
    entered_in_tx = session.in_transaction()
    try:
        org_id = await _resolve_org_id(
            session, current_user=current_user, scope=scope, action="view email observability"
        )
        metrics = await get_email_outbox_observability(session, organization_id=org_id)
        return EmailObservabilityOut(**metrics)
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


@router.post(
    "/deliveries/{outbox_id}/retry",
    response_model=EmailDeliverySummaryOut,
    summary="Retry an eligible failed/dead-letter email delivery",
)
async def retry_email_delivery_route(
    outbox_id: UUID,
    payload: EmailRetryRequest,
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> EmailDeliverySummaryOut:
    async def _run(s: AsyncSession) -> EmailDeliverySummaryOut:
        org_id = await _resolve_org_id(
            s,
            current_user=current_user,
            scope=scope,
            action="retry email delivery",
            require_reviewer=True,
        )
        await revalidate_actor_membership_in_tx(
            s,
            current_user=current_user,
            organization_id=org_id,
            settings=scope.settings,
            action="modify email delivery",
        )
        updated = await retry_email_outbox_entry(
            s,
            organization_id=org_id,
            outbox_id=outbox_id,
            actor_kind="user",
            actor_user_id=current_user.user_id,
            confirm_uncertain_retry=payload.confirm_uncertain_retry,
        )
        await record_runtime_audit_event(
            s,
            organization_id=org_id,
            task_id=None,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            event_type="email.outbox.retried",
            entity_type="email_outbox",
            entity_id=updated.id,
            details={"confirm_uncertain_retry": payload.confirm_uncertain_retry},
        )
        return _to_summary(updated)

    if session.in_transaction():
        return await _run(session)
    async with session.begin():
        return await _run(session)


@router.post(
    "/deliveries/{outbox_id}/resolve-uncertain",
    response_model=EmailDeliverySummaryOut,
    summary="Explicitly resolve an uncertain email delivery with rationale",
)
async def resolve_uncertain_email_route(
    outbox_id: UUID,
    payload: EmailResolveUncertainRequest,
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> EmailDeliverySummaryOut:
    async def _run(s: AsyncSession) -> EmailDeliverySummaryOut:
        org_id = await _resolve_org_id(
            s,
            current_user=current_user,
            scope=scope,
            action="resolve uncertain email delivery",
            require_reviewer=True,
        )
        await revalidate_actor_membership_in_tx(
            s,
            current_user=current_user,
            organization_id=org_id,
            settings=scope.settings,
            action="modify email delivery",
        )
        updated = await resolve_uncertain_email_outbox_entry(
            s,
            organization_id=org_id,
            outbox_id=outbox_id,
            resolution=payload.resolution,
            actor_kind="user",
            actor_user_id=current_user.user_id,
            reason=payload.rationale,
        )
        await record_runtime_audit_event(
            s,
            organization_id=org_id,
            task_id=None,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            event_type="email.outbox.uncertain_resolved",
            entity_type="email_outbox",
            entity_id=updated.id,
            details={"resolution": payload.resolution, "rationale": payload.rationale},
        )
        return _to_summary(updated)

    if session.in_transaction():
        return await _run(session)
    async with session.begin():
        return await _run(session)


@router.post(
    "/deliveries/{outbox_id}/cancel",
    response_model=EmailDeliverySummaryOut,
    summary="Cancel an eligible pending or retry-scheduled email delivery",
)
async def cancel_email_delivery_route(
    outbox_id: UUID,
    payload: EmailCancelRequest,
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> EmailDeliverySummaryOut:
    async def _run(s: AsyncSession) -> EmailDeliverySummaryOut:
        org_id = await _resolve_org_id(
            s,
            current_user=current_user,
            scope=scope,
            action="cancel email delivery",
            require_reviewer=False,
        )
        await revalidate_actor_membership_in_tx(
            s,
            current_user=current_user,
            organization_id=org_id,
            settings=scope.settings,
            action="modify email delivery",
        )
        updated = await cancel_single_pending_email(
            s,
            organization_id=org_id,
            outbox_id=outbox_id,
            reason=payload.reason,
        )
        await record_runtime_audit_event(
            s,
            organization_id=org_id,
            task_id=None,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            event_type="email.outbox.cancelled",
            entity_type="email_outbox",
            entity_id=updated.id,
            details={"reason": payload.reason},
        )
        return _to_summary(updated)

    if session.in_transaction():
        return await _run(session)
    async with session.begin():
        return await _run(session)
