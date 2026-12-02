"""Shared human-in-the-loop review queue schemas."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from backend.schemas.shared.enums import ReviewStatus


class ReviewItem(BaseModel):
    id: UUID
    task_id: UUID
    kind: str
    summary: str
    evidence: dict[str, Any] | list[Any] = Field(default_factory=dict)
    suggested_action: str
    status: ReviewStatus
    decision: dict[str, Any] | None = None
    decided_by: UUID | None = None


class ReviewDecision(BaseModel):
    """Decision payload: optional `decision` object may carry `notes` and `edits`."""

    status: Literal[ReviewStatus.approved, ReviewStatus.rejected, ReviewStatus.modified]
    decision: dict[str, Any] | None = None
