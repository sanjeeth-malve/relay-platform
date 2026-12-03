"""Shared Agent framework models: AgentSpec, AgentState, AgentFinalDecision (CR-010)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.core.llm import AgentModelClient, LLMMessage
from backend.tools.framework.models import ExecutionContext, ToolExecutionStatus

FakeAgentPlanner = Callable[[dict[str, Any], ExecutionContext], AgentModelClient]


class AgentFinalDecision(BaseModel):
    """Structured final response produced when the agent finishes its tool loop."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "needs_review", "needs_information", "failed"] = "completed"
    summary: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    data: dict[str, Any] = Field(default_factory=dict)
    evidence: list[Any] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    review_reason: str | None = None
    errors: list[str] = Field(default_factory=list)


class AgentToolInvocationRecord(BaseModel):
    """Trace record of a single central Tool Executor call inside an agent run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str
    tool_name: str
    status: ToolExecutionStatus
    error_code: str | None = None
    needs_review: bool = False
    review_item_id: UUID | None = None
    idempotent_replay: bool = False
    duration_ms: int = Field(ge=0)


class AgentState(BaseModel):
    """Structured execution state tracked across multi-turn agent iterations."""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID | None = None
    agent_run_id: UUID
    agent_name: str
    organization_id: UUID
    step_count: int = Field(default=0, ge=0)
    tool_invocations: list[AgentToolInvocationRecord] = Field(default_factory=list)
    messages: list[LLMMessage] = Field(default_factory=list)
    stopped_reason: str | None = None


class AgentSpec(BaseModel):
    """Declarative specification for an auto-discovered RELAY domain agent."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    name: str = Field(min_length=2, max_length=64)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    domain: str = Field(min_length=2, max_length=64)
    description: str = Field(min_length=1, max_length=1000)
    system_prompt: str = Field(min_length=1)
    allowed_tool_names: frozenset[str] = Field(default_factory=frozenset)
    max_steps: int = Field(default=10, ge=1, le=25)
    max_retries: int = Field(default=2, ge=0, le=5)
    retry_backoff_seconds: float = Field(default=0.1, ge=0.0, le=5.0)
    input_schema: type[BaseModel]
    default_fake_planner: FakeAgentPlanner | None = None
