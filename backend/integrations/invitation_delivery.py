"""Invitation email delivery adapters (Phase 3 seam + Phase 4 transactional outbox)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.db.email_outbox import (
    cancel_email_outbox_rows_for_correlation,
    enqueue_email_outbox,
)
from backend.schemas.email import EmailOutboxCreate
from backend.schemas.invitation import InvitationDeliveryStatus
from backend.services.email.crypto import encrypt_email_context
from backend.services.email.templates import validate_template_variables


@dataclass(frozen=True, slots=True)
class InvitationDeliveryContext:
    """Transient delivery payload; raw_token/invitation_url must never be logged or persisted."""

    invitation_id: UUID
    organization_id: UUID
    organization_name: str
    recipient_email: str
    inviter_display_name: str
    invited_role: str
    expires_at: datetime
    invitation_url: str
    raw_token: str
    actor_user_id: UUID | None = None
    is_resend: bool = False


@dataclass(frozen=True, slots=True)
class InvitationDeliveryResult:
    """Outcome of attempting to hand off an invitation for email delivery."""

    status: InvitationDeliveryStatus
    error: str | None = None
    sent_at: datetime | None = None
    outbox_id: UUID | None = None


class InvitationDeliveryAdapter(Protocol):
    """Delivery seam implemented by tests (fake) and Phase 4 transactional outbox."""

    async def send_reviewer_invitation(
        self, context: InvitationDeliveryContext
    ) -> InvitationDeliveryResult: ...


class OutboxInvitationDeliveryAdapter:
    """Phase 4 transactional outbox delivery adapter (AES-256-GCM + durable enqueue)."""

    def __init__(self, *, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def send_reviewer_invitation(
        self, context: InvitationDeliveryContext
    ) -> InvitationDeliveryResult:
        if context.is_resend:
            await cancel_email_outbox_rows_for_correlation(
                self._session,
                organization_id=context.organization_id,
                correlation_type="invitation",
                correlation_id=context.invitation_id,
                reason="Invitation token rotated on resend.",
                include_uncertain=True,
            )

        template_vars = {
            "organization_name": context.organization_name,
            "inviter_display_name": context.inviter_display_name,
            "invited_role": context.invited_role,
            "expires_at_iso": context.expires_at.isoformat(),
        }
        validate_template_variables("reviewer_invitation", template_vars, template_version="v1")

        token_digest_prefix = hashlib.sha256(context.raw_token.encode("utf-8")).hexdigest()[:16]
        idempotency_key = f"inv:{context.invitation_id}:{token_digest_prefix}"

        outbox_row, _created = await enqueue_email_outbox(
            self._session,
            EmailOutboxCreate(
                organization_id=context.organization_id,
                email_type="reviewer_invitation",
                recipient_email=context.recipient_email,
                template_id="reviewer_invitation",
                template_version="v1",
                template_vars=template_vars,
                idempotency_key=idempotency_key,
                correlation_type="invitation",
                correlation_id=context.invitation_id,
            ),
            created_by=context.actor_user_id,
            encrypted_context_builder=lambda oid: encrypt_email_context(
                {"invitation_url": context.invitation_url},
                outbox_id=oid,
                organization_id=context.organization_id,
                correlation_type="invitation",
                correlation_id=context.invitation_id,
                settings=self._settings,
            ),
        )
        return InvitationDeliveryResult(
            status=InvitationDeliveryStatus.queued,
            error=None,
            sent_at=None,
            outbox_id=outbox_row.id,
        )


class FakeInvitationDeliveryAdapter:
    """Deterministic test double that records delivery metadata without network or token logs."""

    def __init__(self, *, fail_with: str | None = None) -> None:
        self.fail_with = fail_with
        self.deliveries: list[InvitationDeliveryContext] = []

    async def send_reviewer_invitation(
        self, context: InvitationDeliveryContext
    ) -> InvitationDeliveryResult:
        self.deliveries.append(context)
        if self.fail_with:
            return InvitationDeliveryResult(
                status=InvitationDeliveryStatus.failed,
                error=self.fail_with,
                sent_at=None,
            )
        from backend.db.runtime.tables import utcnow

        return InvitationDeliveryResult(
            status=InvitationDeliveryStatus.sent,
            error=None,
            sent_at=utcnow(),
        )


class NotConfiguredInvitationDeliveryAdapter:
    """Explicit placeholder when no outbox session or email provider is configured."""

    async def send_reviewer_invitation(
        self, context: InvitationDeliveryContext
    ) -> InvitationDeliveryResult:
        _ = context
        return InvitationDeliveryResult(
            status=InvitationDeliveryStatus.not_configured,
            error="Email delivery provider is not configured.",
            sent_at=None,
        )


_OVERRIDE_DELIVERY_ADAPTER: InvitationDeliveryAdapter | None = None


def set_invitation_delivery_adapter(adapter: InvitationDeliveryAdapter | None) -> None:
    """Inject or reset a test invitation delivery adapter."""
    global _OVERRIDE_DELIVERY_ADAPTER
    _OVERRIDE_DELIVERY_ADAPTER = adapter


def get_invitation_delivery_adapter(
    settings: Settings,
    *,
    session: AsyncSession | None = None,
) -> InvitationDeliveryAdapter:
    """Return active delivery adapter (override > transactional outbox > not_configured)."""
    if _OVERRIDE_DELIVERY_ADAPTER is not None:
        return _OVERRIDE_DELIVERY_ADAPTER
    if session is not None:
        return OutboxInvitationDeliveryAdapter(session=session, settings=settings)
    return NotConfiguredInvitationDeliveryAdapter()
