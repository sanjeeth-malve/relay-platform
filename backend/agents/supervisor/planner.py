"""Supervisor planning, routing, and auto-discovered AgentSpec."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.core.events import RuntimeEventSink, emit_runtime_event, sanitize_text
from backend.schemas.shared.enums import (
    EventType,
    TaskType,
    format_unsupported_task_type_message,
    is_supported_task_type,
)


class SupervisorStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_index: int
    node_name: str
    agent_name: str
    description: str


class SupervisorPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: str
    supported: bool
    target_domain: str
    target_period: str | None = None
    document_ids: list[str] = Field(default_factory=list)
    steps: list[SupervisorStep] = Field(default_factory=list)
    rejection_reason: str | None = None


def build_execution_plan(
    *,
    task_type: TaskType | str,
    message: str | None,
    document_ids: list[UUID],
    documents_meta: list[Mapping[str, Any]],
    target_period: str | None,
) -> SupervisorPlan:
    """Create a deterministic execution plan routed strictly to implemented domains."""
    del message
    doc_strs = [str(d) for d in document_ids]
    raw_type = str(getattr(task_type, "value", task_type))
    if not is_supported_task_type(raw_type):
        return SupervisorPlan(
            task_type=raw_type,
            supported=False,
            target_domain=raw_type,
            target_period=target_period,
            document_ids=doc_strs,
            steps=[],
            rejection_reason=format_unsupported_task_type_message(raw_type),
        )

    if raw_type == TaskType.gst_return_prep.value:
        steps = [
            SupervisorStep(
                step_index=0,
                node_name="tax_readiness_and_reconcile",
                agent_name="tax",
                description=(
                    f"Assess GST compliance readiness and reconcile books vs GL for "
                    f"{target_period or 'target period'}."
                ),
            ),
            SupervisorStep(
                step_index=1,
                node_name="tax_prepare_returns",
                agent_name="tax",
                description=(
                    "Deterministically prepare versioned GSTR-1 and GSTR-3B drafts via rules."
                ),
            ),
            SupervisorStep(
                step_index=2,
                node_name="review_gate",
                agent_name="human_reviewer",
                description="Require explicit staff HITL approval on bound return hashes.",
            ),
            SupervisorStep(
                step_index=3,
                node_name="tax_execute_filing",
                agent_name="tax",
                description="Execute approved GST return submission idempotently.",
            ),
            SupervisorStep(
                step_index=4,
                node_name="verifier_verify",
                agent_name="verifier",
                description="Independently verify return math, hash integrity & approval.",
            ),
        ]
        return SupervisorPlan(
            task_type=raw_type,
            supported=True,
            target_domain="tax",
            target_period=target_period,
            document_ids=doc_strs,
            steps=steps,
            rejection_reason=None,
        )

    if raw_type != TaskType.monthly_close.value:
        return SupervisorPlan(
            task_type=raw_type,
            supported=False,
            target_domain=raw_type,
            target_period=target_period,
            document_ids=doc_strs,
            steps=[],
            rejection_reason=format_unsupported_task_type_message(raw_type),
        )

    kinds = sorted({str(row.get("kind") or "other") for row in documents_meta})
    steps = [
        SupervisorStep(
            step_index=1,
            node_name="intake_and_extract",
            agent_name="intake",
            description=(
                f"Validate tenant document ownership ({len(doc_strs)} doc(s), "
                f"kinds={kinds or ['none']}) and run document intelligence extraction."
            ),
        ),
        SupervisorStep(
            step_index=2,
            node_name="bookkeeping_prepare",
            agent_name="bookkeeping",
            description=(
                "Stage accounting invoices/expenses, compute deterministic GST/ledger checks, "
                "and raise bound review items for low-confidence or consequential items."
            ),
        ),
        SupervisorStep(
            step_index=3,
            node_name="review_gate",
            agent_name="supervisor",
            description=(
                "Pause task in waiting_approval while human review decisions are pending or "
                "required for consequential ledger/reconciliation execution."
            ),
        ),
        SupervisorStep(
            step_index=4,
            node_name="bookkeeping_execute",
            agent_name="bookkeeping",
            description=(
                "Execute approved GL postings, bank reconciliation settlement matches, "
                "and period monthly close evaluation through Tool Executor."
            ),
        ),
        SupervisorStep(
            step_index=5,
            node_name="verify",
            agent_name="verifier",
            description=(
                "Run independent fail-closed verification of double-entry balance, "
                "document arithmetic, approvals, bank matches, and period close status."
            ),
        ),
        SupervisorStep(
            step_index=6,
            node_name="finalize",
            agent_name="supervisor",
            description=(
                "Record simulated external notifications in simulated_actions "
                "and emit output.ready."
            ),
        ),
    ]
    return SupervisorPlan(
        task_type=raw_type,
        supported=True,
        target_domain="bookkeeping",
        target_period=target_period,
        document_ids=doc_strs,
        steps=steps,
    )


async def emit_supervisor_plan_event(
    event_sink: RuntimeEventSink | None,
    *,
    organization_id: UUID,
    task_id: UUID,
    plan: SupervisorPlan,
) -> None:
    await emit_runtime_event(
        event_sink,
        event_type=EventType.plan_created,
        organization_id=organization_id,
        sequence_id=1,
        task_id=task_id,
        agent_name="supervisor",
        data={
            "event_subtype": "plan.created",
            "supported": plan.supported,
            "target_domain": plan.target_domain,
            "target_period": plan.target_period,
            "steps": [s.model_dump(mode="json") for s in plan.steps],
            **(
                {"rejection_reason": sanitize_text(plan.rejection_reason)}
                if plan.rejection_reason
                else {}
            ),
        },
    )
