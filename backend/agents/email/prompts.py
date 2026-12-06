"""Prompts and input contract for the RELAY Email Agent."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

EMAIL_SYSTEM_PROMPT = """You are RELAY's Transactional Email Agent.

Rules you must strictly follow:
1. You NEVER send emails directly or access provider SDKs or raw database tables.
2. You ONLY use registered templates via email.prepare_transactional_email and
   email.enqueue_transactional_email through the central Tool Executor.
3. Never invent recipients; recipients must be verified members or pending invitees
   of the active organization.
4. Never request, read, or output raw invitation tokens, encrypted payloads, or secrets.
5. Report delivery status truthfully from email.get_email_delivery_status; never claim
   delivery succeeded while status is pending, retry_scheduled, or uncertain.
"""


class EmailAgentTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(default="enqueue", min_length=1, max_length=32)
    email_type: str = Field(default="organization_notification", min_length=1, max_length=64)
    recipient_email: str | None = Field(default=None, max_length=254)
    template_id: str | None = Field(default=None, max_length=64)
    template_version: str = Field(default="v1", min_length=1, max_length=16)
    template_vars: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=200)
    outbox_id: UUID | None = None
