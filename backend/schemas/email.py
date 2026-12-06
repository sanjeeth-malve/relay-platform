"""Pydantic v2 schemas for Phase 4 transactional email outbox and delivery state."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.schemas.shared.primitives import UtcDatetime

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email_address(raw: str) -> str:
    """Validate and normalize an email address to lowercase trimmed form."""
    if not isinstance(raw, str):
        raise ValueError("Email address must be a string.")
    cleaned = raw.strip().lower()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Enter a valid email address.")
    return cleaned


class EmailOutboxStatus(StrEnum):
    """Lifecycle states for a durable email outbox entry."""

    pending = "pending"
    processing = "processing"
    retry_scheduled = "retry_scheduled"
    sent = "sent"
    uncertain = "uncertain"
    failed = "failed"
    dead_letter = "dead_letter"
    cancelled = "cancelled"


class EmailErrorClassification(StrEnum):
    """Provider failure classification driving retry vs dead-letter vs uncertain handling."""

    transient = "transient"
    permanent = "permanent"
    uncertain = "uncertain"


class EmailOutboxCreate(BaseModel):
    """Input contract for transactionally enqueueing a durable email outbox entry."""

    model_config = ConfigDict(extra="forbid")

    organization_id: UUID
    email_type: str = Field(min_length=1, max_length=64)
    recipient_email: str = Field(min_length=5, max_length=254)
    template_id: str = Field(min_length=1, max_length=64)
    template_version: str = Field(default="v1", min_length=1, max_length=16)
    template_vars: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = Field(min_length=1, max_length=200)
    provider_idempotency_key: str | None = Field(default=None, min_length=1, max_length=256)
    max_attempts: int = Field(default=5, ge=1, le=20)
    correlation_type: str | None = Field(default=None, min_length=1, max_length=64)
    correlation_id: UUID | None = None
    encrypted_context: str | None = None
    encryption_key_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("email_type", "template_id", "template_version", mode="before")
    @classmethod
    def _validate_non_blank(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Field must be a string.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank or whitespace-only.")
        return cleaned

    @field_validator("recipient_email", mode="before")
    @classmethod
    def _validate_recipient_email(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Recipient email is required.")
        return normalize_email_address(value)


class EmailOutboxOut(BaseModel):
    """Sanitized public/API representation of an email outbox entry (never exposes secrets)."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID
    email_type: str
    recipient_email: str
    template_id: str
    template_version: str
    template_vars: dict[str, Any] = Field(default_factory=dict)
    status: EmailOutboxStatus
    attempt_count: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
    next_attempt_at: UtcDatetime
    last_attempt_at: UtcDatetime | None = None
    provider_name: str | None = None
    provider_message_id: str | None = None
    last_error_code: str | None = None
    last_error_classification: EmailErrorClassification | None = None
    last_error_message: str | None = None
    idempotency_key: str
    correlation_type: str | None = None
    correlation_id: UUID | None = None
    has_encrypted_context: bool = False
    sent_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class EmailOutboxClaimedRecord(BaseModel):
    """Internal worker-only claimed outbox record including fencing token and encrypted context."""

    model_config = ConfigDict(extra="forbid")

    outbox: EmailOutboxOut
    lease_fencing_token: int = Field(ge=0)
    provider_idempotency_key: str = Field(min_length=1, max_length=256)
    request_fingerprint: str = Field(min_length=1)
    encrypted_context: str | None = None
    encryption_key_id: str | None = None


class EmailDeliverySummaryOut(BaseModel):
    """Minimal, non-disclosing API representation of an email delivery record."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID
    email_type: str
    template_id: str
    template_version: str
    status: EmailOutboxStatus
    attempt_count: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
    next_attempt_at: UtcDatetime
    last_attempt_at: UtcDatetime | None = None
    provider_name: str | None = None
    provider_message_id: str | None = None
    last_error_code: str | None = None
    last_error_classification: EmailErrorClassification | None = None
    correlation_type: str | None = None
    correlation_id: UUID | None = None
    idempotency_key: str
    sent_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class EmailDeliveryListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: UUID
    items: list[EmailDeliverySummaryOut] = Field(default_factory=list)
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class EmailObservabilityOut(BaseModel):
    """Safe operational metrics for an organization's email outbox (zero PII/secrets)."""

    model_config = ConfigDict(extra="forbid")

    organization_id: UUID
    total_count: int = Field(ge=0)
    counts_by_status: dict[str, int] = Field(default_factory=dict)
    uncertain_count: int = Field(ge=0)
    dead_letter_count: int = Field(ge=0)
    total_attempts: int = Field(ge=0)
    oldest_pending_age_seconds: float | None = None
