"""Auto-discovered independent Verifier AgentSpec."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from backend.agents.framework.models import AgentFinalDecision, AgentSpec
from backend.core.llm import LLMGenerationResult, ScriptedFakeModelClient


class VerifierTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    period: str | None = None
    claimed_period_closed: bool = False
    document_ids: list[str] = Field(default_factory=list)


def _verifier_fake_planner(task_input: dict, _ctx: object) -> ScriptedFakeModelClient:
    inp = VerifierTaskInput.model_validate(task_input)
    decision = AgentFinalDecision(
        status="completed",
        summary=f"Verifier ready to check task {inp.task_id}.",
        confidence=1.0,
        data={"task_id": inp.task_id, "period": inp.period},
    )
    return ScriptedFakeModelClient(turns=[LLMGenerationResult(structured_data=decision)])


VERIFIER_AGENT = AgentSpec(
    name="verifier",
    version="1.0.0",
    domain="verifier",
    description="Independent fail-closed Verifier inspecting DB accounting & approval invariants.",
    system_prompt=(
        "You are RELAY's independent Verifier. Inspect persisted DB state with read-only tools "
        "and fail closed whenever arithmetic, approvals, or period invariants are violated."
    ),
    allowed_tool_names=frozenset(
        {
            "bookkeeping.get_trial_balance",
            "bookkeeping.get_period_close_status",
            "bookkeeping.list_invoices",
            "bookkeeping.list_expenses",
            "bookkeeping.list_reviews",
            "bookkeeping.list_bank_reconciliation_state",
        }
    ),
    input_schema=VerifierTaskInput,
    max_steps=4,
    default_fake_planner=_verifier_fake_planner,
)

AGENT = VERIFIER_AGENT
