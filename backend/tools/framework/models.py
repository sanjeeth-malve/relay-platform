"""Shared Tool Executor contracts: ToolSpec, ExecutionContext, ApprovalRequirement, ToolResult."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import AuthContext
from backend.core.config import Settings, get_settings
from backend.core.errors import BadRequestError, ForbiddenError
from backend.schemas.shared.enums import Role
from backend.schemas.shared.primitives import UtcDatetime


class ToolRisk(StrEnum):
    """Canonical tool risk levels matching AGENTS.md and API contracts."""

    read = "read"
    write = "write"
    consequential = "consequential"


class ToolExecutionStatus(StrEnum):
    succeeded = "succeeded"
    replayed = "replayed"
    denied = "denied"
    approval_required = "approval_required"
    failed = "failed"


class ExecutionContext(BaseModel):
    """Server-constructed trusted execution boundary passed to agents and Tool Executor.

    Agents and LLMs cannot construct, mutate, or override any field on this object.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_id: UUID
    user_id: UUID
    role: Role
    task_id: UUID | None = None
    agent_run_id: UUID | None = None
    tool_execution_id: UUID | None = None
    agent_name: str = Field(min_length=1, max_length=64)
    allowed_tools: frozenset[str] = Field(default_factory=frozenset)
    auth_mode: Literal["dev", "prod"] = "dev"
    system_execution: bool = False

    @classmethod
    def from_auth_context(
        cls,
        auth: AuthContext,
        *,
        agent_name: str,
        allowed_tools: Iterable[str],
        organization_id: UUID | None = None,
        task_id: UUID | None = None,
        agent_run_id: UUID | None = None,
        settings: Settings | None = None,
    ) -> ExecutionContext:
        """Build a trusted ExecutionContext strictly from an authenticated AuthContext."""
        cfg = settings or get_settings()
        if not auth.is_active:
            raise ForbiddenError("Inactive users cannot construct an ExecutionContext.")

        if organization_id is not None and organization_id != auth.organization_id:
            if auth.role == Role.client:
                raise ForbiddenError(
                    "Client callers cannot bind ExecutionContext to another organization."
                )
            if cfg.AUTH_MODE == "prod" and auth.organization_id is not None:
                raise ForbiddenError(
                    "ExecutionContext cannot override verified AuthContext organization_id."
                )
            resolved_org: UUID | None = organization_id
        else:
            resolved_org = auth.organization_id

        if resolved_org is None:
            raise BadRequestError("Target organization_id is required for ExecutionContext.")

        return cls(
            organization_id=resolved_org,
            user_id=auth.user_id,
            role=auth.role,
            task_id=task_id,
            agent_run_id=agent_run_id,
            agent_name=agent_name,
            allowed_tools=frozenset(allowed_tools),
            auth_mode=cfg.AUTH_MODE,
            system_execution=False,
        )

    @classmethod
    def for_system(
        cls,
        *,
        organization_id: UUID,
        user_id: UUID,
        agent_name: str,
        allowed_tools: Iterable[str],
        task_id: UUID | None = None,
        agent_run_id: UUID | None = None,
        settings: Settings | None = None,
    ) -> ExecutionContext:
        """Construct explicitly task-scoped non-consequential server execution context."""
        cfg = settings or get_settings()
        if cfg.AUTH_MODE == "prod" and task_id is None:
            raise ForbiddenError(
                "System ExecutionContext in AUTH_MODE=prod requires an originating task_id."
            )
        return cls(
            organization_id=organization_id,
            user_id=user_id,
            role=Role.reviewer,
            task_id=task_id,
            agent_run_id=agent_run_id,
            agent_name=agent_name,
            allowed_tools=frozenset(allowed_tools),
            auth_mode=cfg.AUTH_MODE,
            system_execution=True,
        )


class ApprovalCheckResult(BaseModel):
    """Outcome from verifying persisted trusted human approval before consequential runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    approved: bool
    reason: str
    review_item_id: UUID | None = None
    approved_by: UUID | None = None
    approved_at: datetime | None = None


ToolHandler = Callable[
    [AsyncSession, BaseModel, ExecutionContext],
    Awaitable[BaseModel | dict[str, Any]],
]
ApprovalVerifier = Callable[
    [AsyncSession, BaseModel, ExecutionContext],
    Awaitable[ApprovalCheckResult],
]
ActorVerifier = Callable[
    [AsyncSession, UUID, ExecutionContext, bool],
    Awaitable[None],
]


class ToolSpec(BaseModel):
    """Declarative metadata + validated schemas + permission policy for a registered tool."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    name: str = Field(min_length=3, max_length=128)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    domain: str = Field(min_length=2, max_length=64)
    description: str = Field(min_length=1, max_length=1000)
    risk_level: ToolRisk
    read_only: bool = False
    requires_human_approval: bool = False
    allowed_roles: frozenset[Role]
    allow_system_execution: bool = False
    supports_idempotency: bool = False
    manages_own_transactions: bool = False
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    handler: ToolHandler
    approval_verifier: ApprovalVerifier | None = None


class ToolResult(BaseModel):
    """Normalized sanitized result returned by execute_tool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: UUID
    tool_name: str
    tool_version: str
    status: ToolExecutionStatus
    risk_level: ToolRisk
    output: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    needs_review: bool = False
    review_item_id: UUID | None = None
    idempotent_replay: bool = False
    duration_ms: int = Field(ge=0)


class ToolExecutionAuditRecord(BaseModel):
    """Structured tenant-scoped audit trail entry emitted for every tool invocation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: UUID
    organization_id: UUID
    task_id: UUID | None = None
    agent_run_id: UUID | None = None
    agent_name: str
    actor_user_id: UUID
    actor_role: str
    tool_name: str
    tool_version: str
    risk_level: ToolRisk
    status: ToolExecutionStatus
    idempotency_key: str | None = None
    review_item_id: UUID | None = None
    error_code: str | None = None
    error_message: str | None = None
    duration_ms: int = Field(ge=0)
    created_at: UtcDatetime
