"""Auto-discovered Supervisor AgentSpec entry point."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.agents.framework.models import AgentFinalDecision, AgentSpec
from backend.agents.supervisor.planner import build_execution_plan
from backend.core.llm import LLMGenerationResult, ScriptedFakeModelClient
from backend.schemas.shared.enums import TaskType


class SupervisorTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: TaskType = TaskType.monthly_close
    message: str | None = None
    document_ids: list[UUID] = Field(default_factory=list)
    period: str | None = None


def _supervisor_fake_planner(task_input: dict, _ctx: object) -> ScriptedFakeModelClient:
    inp = SupervisorTaskInput.model_validate(task_input)
    plan = build_execution_plan(
        task_type=inp.task_type,
        message=inp.message,
        document_ids=inp.document_ids,
        documents_meta=[],
        target_period=inp.period,
    )
    decision = AgentFinalDecision(
        status="completed" if plan.supported else "failed",
        summary=(
            f"Planned {len(plan.steps)} workflow step(s) for {plan.target_domain}."
            if plan.supported
            else (plan.rejection_reason or "Unsupported workflow type.")
        ),
        confidence=1.0 if plan.supported else 0.0,
        data=plan.model_dump(mode="json"),
        errors=[] if plan.supported else [plan.rejection_reason or "Unsupported workflow."],
    )
    return ScriptedFakeModelClient(turns=[LLMGenerationResult(structured_data=decision)])


SUPERVISOR_AGENT = AgentSpec(
    name="supervisor",
    version="1.0.0",
    domain="supervisor",
    description="Deterministic multi-agent planner and task router for RELAY.",
    system_prompt=(
        "You are RELAY's Supervisor planner. Never execute domain mutations directly; "
        "route supported workflows deterministically through verified worker stages."
    ),
    allowed_tool_names=frozenset({"bookkeeping.list_financial_periods"}),
    input_schema=SupervisorTaskInput,
    max_steps=3,
    default_fake_planner=_supervisor_fake_planner,
)

AGENT = SUPERVISOR_AGENT
