"""Shared task and SSE event schemas."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from backend.schemas.shared.enums import EventType, SupportedTaskType, TaskStatus, TaskType
from backend.schemas.shared.primitives import UtcDatetime


class TaskCreate(BaseModel):
    type: SupportedTaskType
    message: str | None = None
    document_ids: list[UUID] = Field(default_factory=list)
    idempotency_key: str = Field(min_length=1, max_length=255)


class TaskOut(BaseModel):
    id: UUID
    organization_id: UUID
    type: TaskType
    status: TaskStatus
    message: str | None = None
    document_ids: list[UUID] = Field(default_factory=list)
    idempotency_key: str
    created_at: UtcDatetime
    updated_at: UtcDatetime | None = None


class TaskEvent(BaseModel):
    id: int = Field(ge=1)
    task_id: UUID
    type: EventType
    data: dict[str, Any] = Field(default_factory=dict)
    created_at: UtcDatetime
