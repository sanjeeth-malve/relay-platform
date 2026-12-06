"""Registered Email domain tools executed exclusively through central Tool Executor."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from backend.db.documents import user_profiles_table
from backend.db.email_outbox import (
    email_outbox_table,
    enqueue_email_outbox,
    get_email_outbox_entry,
    list_email_outbox_entries,
    resolve_uncertain_email_outbox_entry,
    retry_email_outbox_entry,
    row_to_email_outbox_out,
)
from backend.db.invitations import organization_invitations_table
from backend.db.memberships import organization_memberships_table
from backend.db.runtime.tables import is_postgresql_session, utcnow
from backend.db.runtime.tools import record_runtime_audit_event
from backend.db.tenancy import staff_organization_memberships_table
from backend.schemas.email import EmailOutboxCreate, EmailOutboxOut, EmailOutboxStatus
from backend.schemas.membership import MembershipStatus
from backend.schemas.shared.enums import Role
from backend.services.email.templates import render_email_template, validate_template_variables
from backend.tools.framework.models import ExecutionContext, ToolRisk, ToolSpec


class EmailTemplateVarsInput(BaseModel):
    """Explicit typed template variables for strict LLM tool-schema compatibility."""

    model_config = ConfigDict(extra="forbid")

    organization_name: str | None = Field(default=None, min_length=1, max_length=200)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    message: str | None = Field(default=None, min_length=1, max_length=4000)
    action_label: str | None = Field(default=None, max_length=100)
    recipient_name: str | None = Field(default=None, min_length=1, max_length=200)
    period: str | None = Field(default=None, min_length=7, max_length=7)
    summary: str | None = Field(default=None, min_length=1, max_length=4000)
    status_label: str | None = Field(default=None, min_length=1, max_length=64)


class PrepareTransactionalEmailInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email_type: str = Field(min_length=1, max_length=64)
    recipient_email: str = Field(min_length=5, max_length=254)
    template_id: str = Field(min_length=1, max_length=64)
    template_version: str = Field(default="v1", min_length=1, max_length=16)
    template_vars: EmailTemplateVarsInput = Field(default_factory=EmailTemplateVarsInput)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)


class PrepareTransactionalEmailOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: UUID
    recipient_email: str
    template_id: str
    template_version: str
    subject_preview: str
    idempotency_key: str


class EnqueueTransactionalEmailInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email_type: str = Field(min_length=1, max_length=64)
    recipient_email: str = Field(min_length=5, max_length=254)
    template_id: str = Field(min_length=1, max_length=64)
    template_version: str = Field(default="v1", min_length=1, max_length=16)
    template_vars: EmailTemplateVarsInput = Field(default_factory=EmailTemplateVarsInput)
    idempotency_key: str = Field(min_length=1, max_length=200)
    correlation_type: str | None = Field(default=None, min_length=1, max_length=64)
    correlation_id: UUID | None = None


class EnqueueTransactionalEmailOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created: bool
    outbox: EmailOutboxOut


class GetEmailDeliveryStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outbox_id: UUID | None = None
    correlation_type: str | None = Field(default=None, min_length=1, max_length=64)
    correlation_id: UUID | None = None
    limit: int = Field(default=20, ge=1, le=100)


class GetEmailDeliveryStatusOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: UUID
    deliveries: list[EmailOutboxOut] = Field(default_factory=list)


class RetryFailedEmailInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outbox_id: UUID
    confirm_uncertain_retry: bool = False


class ResolveUncertainEmailInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outbox_id: UUID
    resolution: Literal["sent", "dead_letter"]
    rationale: str = Field(min_length=5, max_length=500)

    @field_validator("rationale")
    @classmethod
    def _non_blank_rationale(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 5:
            raise ValueError("Resolution rationale must be at least 5 non-whitespace characters.")
        return cleaned


class CancelPendingEmailInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outbox_id: UUID
    reason: str = Field(default="Cancelled via authorized request.", min_length=3, max_length=500)


class EmailMutationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outbox: EmailOutboxOut


def _actor_identity(ctx: ExecutionContext) -> tuple[Literal["user", "system"], UUID | None, str]:
    """Derive actor identity strictly from trusted ExecutionContext."""
    if ctx.system_execution:
        return "system", None, "system"
    return "user", ctx.user_id, ctx.role.value


async def _verify_org_recipient_eligible(
    session: AsyncSession,
    *,
    organization_id: UUID,
    recipient_email: str,
) -> str:
    """Deterministically verify recipient belongs to an authorized org-scoped record."""
    normalized = recipient_email.strip().lower()
    if not normalized:
        raise BadRequestError("Recipient email is required.")

    # 1. Active user_profiles bound to this organization
    prof = (
        await session.execute(
            sa.select(user_profiles_table.c.id).where(
                user_profiles_table.c.organization_id == organization_id,
                sa.func.lower(user_profiles_table.c.email) == normalized,
                user_profiles_table.c.is_active.is_(True),
            )
        )
    ).first()
    if prof is not None:
        return normalized

    # 2. Active organization_memberships (client or reviewer) for this organization
    mem = (
        await session.execute(
            sa.select(organization_memberships_table.c.id)
            .select_from(
                organization_memberships_table.join(
                    user_profiles_table,
                    user_profiles_table.c.id == organization_memberships_table.c.user_id,
                )
            )
            .where(
                organization_memberships_table.c.organization_id == organization_id,
                organization_memberships_table.c.status == MembershipStatus.active.value,
                user_profiles_table.c.is_active.is_(True),
                sa.func.lower(user_profiles_table.c.email) == normalized,
            )
        )
    ).first()
    if mem is not None:
        return normalized

    # 3. Active staff_organization_memberships for this organization
    staff_mem = (
        await session.execute(
            sa.select(staff_organization_memberships_table.c.id)
            .select_from(
                staff_organization_memberships_table.join(
                    user_profiles_table,
                    user_profiles_table.c.id == staff_organization_memberships_table.c.user_id,
                )
            )
            .where(
                staff_organization_memberships_table.c.organization_id == organization_id,
                staff_organization_memberships_table.c.is_active.is_(True),
                user_profiles_table.c.is_active.is_(True),
                sa.func.lower(user_profiles_table.c.email) == normalized,
            )
        )
    ).first()
    if staff_mem is not None:
        return normalized

    # 4. Pending reviewer invitation in this organization
    inv = (
        await session.execute(
            sa.select(organization_invitations_table.c.id).where(
                organization_invitations_table.c.organization_id == organization_id,
                organization_invitations_table.c.invited_email == normalized,
                organization_invitations_table.c.status == "pending",
            )
        )
    ).first()
    if inv is not None:
        return normalized

    raise ForbiddenError(
        "Recipient email is not an authorized member or pending invitee of this organization."
    )


async def _prepare_transactional_email_handler(
    session: AsyncSession,
    args: BaseModel,
    ctx: ExecutionContext,
) -> PrepareTransactionalEmailOutput:
    inp = PrepareTransactionalEmailInput.model_validate(args)
    if inp.template_id == "reviewer_invitation":
        raise BadRequestError(
            "Reviewer invitations must be prepared through the secure /api/v1/invitations flow."
        )
    recipient = await _verify_org_recipient_eligible(
        session, organization_id=ctx.organization_id, recipient_email=inp.recipient_email
    )
    vars_dict = inp.template_vars.model_dump(exclude_none=True)
    rendered = render_email_template(
        inp.template_id,
        vars_dict,
        template_version=inp.template_version,
    )
    idem = inp.idempotency_key or (
        f"agent:{ctx.organization_id}:{inp.template_id}:{inp.template_version}:{recipient}"
    )
    return PrepareTransactionalEmailOutput(
        organization_id=ctx.organization_id,
        recipient_email=recipient,
        template_id=rendered.template_id,
        template_version=rendered.template_version,
        subject_preview=rendered.subject,
        idempotency_key=idem[:200],
    )


async def _enqueue_transactional_email_handler(
    session: AsyncSession,
    args: BaseModel,
    ctx: ExecutionContext,
) -> EnqueueTransactionalEmailOutput:
    inp = EnqueueTransactionalEmailInput.model_validate(args)
    if inp.template_id == "reviewer_invitation":
        raise BadRequestError(
            "Reviewer invitations must be enqueued through the secure /api/v1/invitations flow."
        )
    recipient = await _verify_org_recipient_eligible(
        session, organization_id=ctx.organization_id, recipient_email=inp.recipient_email
    )
    vars_dict = inp.template_vars.model_dump(exclude_none=True)
    validate_template_variables(
        inp.template_id, vars_dict, template_version=inp.template_version
    )
    _actor_kind, actor_uid, actor_role = _actor_identity(ctx)

    outbox_row, created = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=ctx.organization_id,
            email_type=inp.email_type,
            recipient_email=recipient,
            template_id=inp.template_id,
            template_version=inp.template_version,
            template_vars=vars_dict,
            idempotency_key=inp.idempotency_key,
            correlation_type=inp.correlation_type,
            correlation_id=inp.correlation_id,
        ),
        created_by=actor_uid,
    )
    await record_runtime_audit_event(
        session,
        organization_id=ctx.organization_id,
        task_id=ctx.task_id,
        actor_user_id=actor_uid,
        actor_role=actor_role,
        event_type="email.outbox.enqueued",
        entity_type="email_outbox",
        entity_id=outbox_row.id,
        details={
            "template_id": outbox_row.template_id,
            "template_version": outbox_row.template_version,
            "created": created,
        },
    )
    return EnqueueTransactionalEmailOutput(created=created, outbox=outbox_row)


async def _get_email_delivery_status_handler(
    session: AsyncSession,
    args: BaseModel,
    ctx: ExecutionContext,
) -> GetEmailDeliveryStatusOutput:
    inp = GetEmailDeliveryStatusInput.model_validate(args)
    if inp.outbox_id is not None:
        item = await get_email_outbox_entry(
            session, organization_id=ctx.organization_id, outbox_id=inp.outbox_id
        )
        return GetEmailDeliveryStatusOutput(organization_id=ctx.organization_id, deliveries=[item])
    items = await list_email_outbox_entries(
        session,
        organization_id=ctx.organization_id,
        correlation_type=inp.correlation_type,
        correlation_id=inp.correlation_id,
        limit=inp.limit,
    )
    return GetEmailDeliveryStatusOutput(organization_id=ctx.organization_id, deliveries=items)


async def _retry_failed_email_handler(
    session: AsyncSession,
    args: BaseModel,
    ctx: ExecutionContext,
) -> EmailMutationOutput:
    inp = RetryFailedEmailInput.model_validate(args)
    actor_kind, actor_uid, actor_role = _actor_identity(ctx)
    updated = await retry_email_outbox_entry(
        session,
        organization_id=ctx.organization_id,
        outbox_id=inp.outbox_id,
        actor_kind=actor_kind,
        actor_user_id=actor_uid,
        confirm_uncertain_retry=inp.confirm_uncertain_retry,
    )
    await record_runtime_audit_event(
        session,
        organization_id=ctx.organization_id,
        task_id=ctx.task_id,
        actor_user_id=actor_uid,
        actor_role=actor_role,
        event_type="email.outbox.retried",
        entity_type="email_outbox",
        entity_id=updated.id,
        details={"confirm_uncertain_retry": inp.confirm_uncertain_retry},
    )
    return EmailMutationOutput(outbox=updated)


async def _resolve_uncertain_email_handler(
    session: AsyncSession,
    args: BaseModel,
    ctx: ExecutionContext,
) -> EmailMutationOutput:
    inp = ResolveUncertainEmailInput.model_validate(args)
    actor_kind, actor_uid, actor_role = _actor_identity(ctx)
    updated = await resolve_uncertain_email_outbox_entry(
        session,
        organization_id=ctx.organization_id,
        outbox_id=inp.outbox_id,
        resolution=inp.resolution,
        actor_kind=actor_kind,
        actor_user_id=actor_uid,
        reason=inp.rationale,
    )
    await record_runtime_audit_event(
        session,
        organization_id=ctx.organization_id,
        task_id=ctx.task_id,
        actor_user_id=actor_uid,
        actor_role=actor_role,
        event_type="email.outbox.uncertain_resolved",
        entity_type="email_outbox",
        entity_id=updated.id,
        details={"resolution": inp.resolution, "rationale": inp.rationale},
    )
    return EmailMutationOutput(outbox=updated)


async def cancel_single_pending_email(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
    reason: str,
    now: datetime | None = None,
) -> EmailOutboxOut:
    """Cancel a single pending or retry_scheduled outbox row; reject processing/sent/uncertain."""
    ts = now or utcnow()
    stmt = sa.select(email_outbox_table).where(
        email_outbox_table.c.id == outbox_id,
        email_outbox_table.c.organization_id == organization_id,
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError(f"Email outbox entry {outbox_id} was not found.")
    cur_status = EmailOutboxStatus(str(row["status"]))
    if cur_status not in (EmailOutboxStatus.pending, EmailOutboxStatus.retry_scheduled):
        raise ConflictError(
            f"Cannot cancel email outbox entry in status '{cur_status.value}'; "
            "only pending or retry_scheduled deliveries can be cancelled."
        )
    updated = (
        (
            await session.execute(
                sa.update(email_outbox_table)
                .where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                    email_outbox_table.c.status.in_(
                        (EmailOutboxStatus.pending.value, EmailOutboxStatus.retry_scheduled.value)
                    ),
                )
                .values(
                    status=EmailOutboxStatus.cancelled.value,
                    last_error_code="OUTBOX_CANCELLED",
                    last_error_message=reason[:1000],
                    encrypted_context=None,
                    encryption_key_id=None,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    updated_at=ts,
                )
                .returning(email_outbox_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_email_outbox_out(updated)


async def _cancel_pending_email_handler(
    session: AsyncSession,
    args: BaseModel,
    ctx: ExecutionContext,
) -> EmailMutationOutput:
    inp = CancelPendingEmailInput.model_validate(args)
    _actor_kind, actor_uid, actor_role = _actor_identity(ctx)
    updated = await cancel_single_pending_email(
        session,
        organization_id=ctx.organization_id,
        outbox_id=inp.outbox_id,
        reason=inp.reason,
    )
    await record_runtime_audit_event(
        session,
        organization_id=ctx.organization_id,
        task_id=ctx.task_id,
        actor_user_id=actor_uid,
        actor_role=actor_role,
        event_type="email.outbox.cancelled",
        entity_type="email_outbox",
        entity_id=updated.id,
        details={"reason": inp.reason},
    )
    return EmailMutationOutput(outbox=updated)


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="email.prepare_transactional_email",
        version="1.0.0",
        domain="email",
        description="Validate registered email template, variables, and org-scoped recipient.",
        input_schema=PrepareTransactionalEmailInput,
        output_schema=PrepareTransactionalEmailOutput,
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=frozenset({Role.client, Role.reviewer}),
        allow_system_execution=False,
        handler=_prepare_transactional_email_handler,
    ),
    ToolSpec(
        name="email.enqueue_transactional_email",
        version="1.0.0",
        domain="email",
        description="Enqueue a validated transactional email into the durable email_outbox.",
        input_schema=EnqueueTransactionalEmailInput,
        output_schema=EnqueueTransactionalEmailOutput,
        risk_level=ToolRisk.write,
        read_only=False,
        supports_idempotency=True,
        allowed_roles=frozenset({Role.client, Role.reviewer}),
        allow_system_execution=True,
        handler=_enqueue_transactional_email_handler,
    ),
    ToolSpec(
        name="email.get_email_delivery_status",
        version="1.0.0",
        domain="email",
        description="Read sanitized email outbox delivery status scoped to the organization.",
        input_schema=GetEmailDeliveryStatusInput,
        output_schema=GetEmailDeliveryStatusOutput,
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=frozenset({Role.client, Role.reviewer}),
        allow_system_execution=False,
        handler=_get_email_delivery_status_handler,
    ),
    ToolSpec(
        name="email.retry_failed_email",
        version="1.0.0",
        domain="email",
        description="Retry an eligible non-invitation failed/dead_letter email delivery.",
        input_schema=RetryFailedEmailInput,
        output_schema=EmailMutationOutput,
        risk_level=ToolRisk.write,
        read_only=False,
        allowed_roles=frozenset({Role.reviewer}),
        allow_system_execution=True,
        handler=_retry_failed_email_handler,
    ),
    ToolSpec(
        name="email.resolve_uncertain_email",
        version="1.0.0",
        domain="email",
        description="Explicitly resolve an uncertain email delivery with required rationale.",
        input_schema=ResolveUncertainEmailInput,
        output_schema=EmailMutationOutput,
        risk_level=ToolRisk.write,
        read_only=False,
        allowed_roles=frozenset({Role.reviewer}),
        allow_system_execution=False,
        handler=_resolve_uncertain_email_handler,
    ),
    ToolSpec(
        name="email.cancel_pending_email",
        version="1.0.0",
        domain="email",
        description="Cancel a pending or retry_scheduled email outbox delivery.",
        input_schema=CancelPendingEmailInput,
        output_schema=EmailMutationOutput,
        risk_level=ToolRisk.write,
        read_only=False,
        allowed_roles=frozenset({Role.client, Role.reviewer}),
        allow_system_execution=True,
        handler=_cancel_pending_email_handler,
    ),
)

EMAIL_ALLOWED_TOOL_NAMES: frozenset[str] = frozenset(spec.name for spec in TOOLS)
