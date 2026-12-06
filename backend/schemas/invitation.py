"""Pydantic v2 schemas for Phase 3 Secure Reviewer Invitation System."""

from __future__ import annotations

import re
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.schemas.membership import BusinessRole, OrganizationMembership
from backend.schemas.shared.primitives import UtcDatetime

_INVITE_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_invitation_email(raw: str) -> str:
    """Validate and normalize an invitation email address."""
    if not isinstance(raw, str):
        raise ValueError("Email address must be a string.")
    cleaned = raw.strip().lower()
    if not cleaned or len(cleaned) > 254 or not _INVITE_EMAIL_RE.match(cleaned):
        raise ValueError("Enter a valid email address.")
    return cleaned


def mask_invitation_email(email: str) -> str:
    """Mask an email address for safe pre-authentication invitation inspection."""
    local, _, domain = email.partition("@")
    if not local or not domain:
        return "***"
    prefix = local[0]
    return f"{prefix}***@{domain}"


class InvitationStatus(StrEnum):
    pending = "pending"
    accepted = "accepted"
    cancelled = "cancelled"
    expired = "expired"


class InvitationDeliveryStatus(StrEnum):
    queued = "queued"
    sent = "sent"
    uncertain = "uncertain"
    not_configured = "not_configured"
    failed = "failed"
    skipped = "skipped"


class InvitationCreateRequest(BaseModel):
    """Owner-initiated Reviewer invitation request (never accepts role/org/inviter)."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=254)
    expires_in_hours: int = Field(default=72, ge=1, le=336)

    @field_validator("email", mode="before")
    @classmethod
    def _validate_email(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Email address is required.")
        return normalize_invitation_email(value)


class InvitationTokenRequest(BaseModel):
    """Token payload for inspecting or accepting a Reviewer invitation."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=16, max_length=256)

    @field_validator("token", mode="before")
    @classmethod
    def _clean_token(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Invitation token is required.")
        cleaned = value.strip()
        if len(cleaned) < 16:
            raise ValueError("Invitation token is malformed.")
        return cleaned


class OrganizationInvitationOut(BaseModel):
    """Safe API representation of an organization invitation (never exposes token_hash/token)."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID
    invited_email: str
    invited_by: UUID
    invited_role: BusinessRole = BusinessRole.reviewer
    status: InvitationStatus
    expires_at: UtcDatetime
    accepted_at: UtcDatetime | None = None
    accepted_by: UUID | None = None
    cancelled_at: UtcDatetime | None = None
    delivery_status: InvitationDeliveryStatus
    delivery_error: str | None = None
    last_sent_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class InvitationListOut(BaseModel):
    """List of invitations for the authenticated Client owner's organization."""

    model_config = ConfigDict(extra="forbid")

    organization_id: UUID
    invitations: list[OrganizationInvitationOut] = Field(default_factory=list)


class InvitationInspectOut(BaseModel):
    """Minimal, non-disclosing invitation preview returned by token inspection."""

    model_config = ConfigDict(extra="forbid")

    status: InvitationStatus
    organization_name: str
    invited_email_masked: str
    invited_role: BusinessRole = BusinessRole.reviewer
    expires_at: UtcDatetime
    is_expired: bool
    can_accept: bool


class InvitationAcceptOut(BaseModel):
    """Result of accepting a Reviewer invitation."""

    model_config = ConfigDict(extra="forbid")

    invitation: OrganizationInvitationOut
    membership: OrganizationMembership
    idempotent_replay: bool = False


class InvitationAcceptRequest(BaseModel):
    """Acceptance payload: either raw invitation token or redeemed accept_proof."""

    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, min_length=16, max_length=256)
    accept_proof: str | None = Field(default=None, min_length=16, max_length=256)

    @field_validator("token", "accept_proof", mode="before")
    @classmethod
    def _clean_optional_secret(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Token must be a string.")
        cleaned = value.strip()
        if len(cleaned) < 16:
            raise ValueError("Token is malformed.")
        return cleaned

    @model_validator(mode="after")
    def _require_exactly_one(self) -> InvitationAcceptRequest:
        has_token = self.token is not None
        has_proof = self.accept_proof is not None
        if has_token == has_proof:
            raise ValueError("Provide exactly one of 'token' or 'accept_proof'.")
        return self


class InvitationFlowRedeemRequest(BaseModel):
    """Opaque flow_id payload for redeeming a post-auth invitation context."""

    model_config = ConfigDict(extra="forbid")

    flow_id: str = Field(min_length=16, max_length=256)

    @field_validator("flow_id", mode="before")
    @classmethod
    def _clean_flow_id(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Flow ID is required.")
        cleaned = value.strip()
        if len(cleaned) < 16:
            raise ValueError("Flow ID is malformed.")
        return cleaned


class InvitationAuthFlowCreateOut(BaseModel):
    """Short-lived opaque flow handle returned before OAuth/email verification."""

    model_config = ConfigDict(extra="forbid")

    flow_id: str
    expires_at: UtcDatetime


class InvitationAuthFlowRedeemOut(BaseModel):
    """Safe invitation context returned after redeeming an opaque flow_id."""

    model_config = ConfigDict(extra="forbid")

    status: InvitationStatus
    organization_name: str
    invited_email_masked: str
    invited_role: BusinessRole = BusinessRole.reviewer
    expires_at: UtcDatetime
    can_accept: bool
    accept_proof: str
