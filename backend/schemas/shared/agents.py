"""Shared agent result and simulated action schemas."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from backend.schemas.shared.enums import AgentResultStatus
from backend.schemas.shared.primitives import UtcDatetime


class AgentResult(BaseModel):
    agent_name: str
    status: AgentResultStatus
    data: dict[str, Any] = Field(default_factory=dict)
    evidence: list[Any] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    needs_review: bool = False
    review_reason: str | None = None


class SimulatedAction(BaseModel):
    id: UUID
    organization_id: UUID
    task_id: UUID
    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)
    status: str
    created_at: UtcDatetime
