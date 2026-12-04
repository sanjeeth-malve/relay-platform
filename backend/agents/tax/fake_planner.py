"""Deterministic LLM_MODE=fake multi-turn planner driving real Tax tools."""

from __future__ import annotations

import json
from typing import Any

from backend.agents.framework.models import AgentFinalDecision
from backend.core.llm import (
    AgentModelClient,
    LLMGenerationResult,
    LLMMessage,
    LLMToolCall,
    LLMToolDeclaration,
    ScriptedFakeModelClient,
)
from backend.schemas.shared.enums import Role
from backend.tools.framework.models import ExecutionContext


def _parse_last_tool_outputs(messages: list[LLMMessage]) -> list[tuple[str, dict[str, Any]]]:
    for msg in reversed(messages):
        if msg.role == "tool" and msg.tool_responses:
            return [(tr.name, tr.response) for tr in msg.tool_responses]
    return []


def build_tax_fake_model_client(
    task_input: dict[str, Any],
    context: ExecutionContext,
) -> AgentModelClient:
    """Create a deterministic turn planner that executes real Tax tools via AgentToolAdapter."""
    period = task_input.get("period")
    gstr2b_records = list(task_input.get("gstr2b_records") or ())
    submit_draft_id = task_input.get("submit_draft_id")
    review_id = task_input.get("review_id")
    idempotency_key = task_input.get("idempotency_key")
    is_staff = context.role in (Role.reviewer, Role.admin)

    state: dict[str, Any] = {
        "readiness": None,
        "reconciliation": None,
        "gstr1": None,
        "gstr3b": None,
        "submission": None,
    }

    def _plan_turn(
        step_idx: int,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
    ) -> LLMGenerationResult:
        permitted = {t.name for t in tools}
        last_outputs = _parse_last_tool_outputs(messages)

        for tool_name, resp in last_outputs:
            status = resp.get("status")
            out = resp.get("output") or {}
            if status in ("denied", "failed", "approval_required"):
                err_msg = resp.get("error_message") or f"Tax tool '{tool_name}' stopped ({status})."
                if status == "approval_required":
                    return _json_result(
                        AgentFinalDecision(
                            status="needs_review",
                            summary=f"Tax filing paused for human approval: {err_msg}",
                            confidence=0.85,
                            data={**state, "review_item_id": resp.get("review_item_id")},
                            review_reason=err_msg,
                        )
                    )
                return _json_result(
                    AgentFinalDecision(
                        status="needs_review" if status == "denied" else "failed",
                        summary=f"Tool '{tool_name}' stopped: {err_msg}",
                        confidence=0.3 if status == "denied" else 0.0,
                        data=state,
                        review_reason=err_msg if status == "denied" else None,
                        errors=[] if status == "denied" else [err_msg],
                    )
                )

            if tool_name == "tax.get_gst_readiness":
                state["readiness"] = out
            elif tool_name == "tax.reconcile_gst_period":
                state["reconciliation"] = out
            elif tool_name == "tax.prepare_gstr1":
                state["gstr1"] = out
            elif tool_name == "tax.prepare_gstr3b":
                state["gstr3b"] = out
            elif tool_name == "tax.submit_gst_return":
                state["submission"] = out

        if submit_draft_id and idempotency_key and "tax.submit_gst_return" in permitted:
            if state["submission"] is None:
                args: dict[str, Any] = {
                    "draft_id": str(submit_draft_id),
                    "idempotency_key": str(idempotency_key),
                }
                if review_id:
                    args["review_id"] = str(review_id)
                return _call_result(step_idx, "tax.submit_gst_return", args)
            return _json_result(
                AgentFinalDecision(
                    status="completed",
                    summary=f"Submitted GST return draft {submit_draft_id} via Tool Executor.",
                    confidence=1.0,
                    data=state,
                )
            )

        if not period:
            return _json_result(
                AgentFinalDecision(
                    status="needs_information",
                    summary="A valid YYYY-MM GST tax period is required before preparing returns.",
                    confidence=0.4,
                    missing_information=["period (YYYY-MM)"],
                )
            )

        if state["readiness"] is None and "tax.get_gst_readiness" in permitted:
            return _call_result(step_idx, "tax.get_gst_readiness", {"period": period})

        if not is_staff:
            readiness = state["readiness"] or {}
            return _json_result(
                AgentFinalDecision(
                    status="needs_review",
                    summary=(
                        f"Completed read-only GST readiness check for {period}; staff reviewer "
                        "required to reconcile, prepare, and approve statutory returns."
                    ),
                    confidence=0.9,
                    data=state,
                    review_reason="Readiness assessed; awaiting reviewer execution.",
                    missing_information=(
                        ["Organization GSTIN"] if not readiness.get("organization_gstin") else []
                    ),
                )
            )

        if state["reconciliation"] is None and "tax.reconcile_gst_period" in permitted:
            return _call_result(
                step_idx,
                "tax.reconcile_gst_period",
                {"period": period, "gstr2b_records": gstr2b_records},
            )

        if state["gstr1"] is None and "tax.prepare_gstr1" in permitted:
            return _call_result(
                step_idx,
                "tax.prepare_gstr1",
                {
                    "period": period,
                    "change_reason": f"TaxFilingAgent preparation for {period}",
                },
            )

        if state["gstr3b"] is None and "tax.prepare_gstr3b" in permitted:
            return _call_result(
                step_idx,
                "tax.prepare_gstr3b",
                {
                    "period": period,
                    "change_reason": f"TaxFilingAgent preparation for {period}",
                },
            )

        readiness = state["readiness"] or {}
        recon = state["reconciliation"] or {}
        crit_disc = int(recon.get("critical_discrepancy_count") or 0)
        block_errs = int(readiness.get("blocking_error_count") or 0)
        if block_errs > 0 or crit_disc > 0:
            return _json_result(
                AgentFinalDecision(
                    status="needs_review",
                    summary=(
                        f"Prepared GSTR-1 and GSTR-3B drafts for {period}, but {block_errs} "
                        f"blocking error(s) and {crit_disc} critical discrepancy(ies) "
                        "require human action."
                    ),
                    confidence=0.85,
                    data=state,
                    review_reason=(
                        "Blocking GST validation issues or critical discrepancies detected."
                    ),
                )
            )

        return _json_result(
            AgentFinalDecision(
                status="completed",
                summary=(
                    f"Reconciled GST data and prepared versioned GSTR-1 & GSTR-3B "
                    f"drafts for {period}."
                ),
                confidence=0.98,
                data=state,
            )
        )

    return ScriptedFakeModelClient(handler=_plan_turn, model_id="fake-tax-agent")


def _call_result(step_idx: int, tool_name: str, args: dict[str, Any]) -> LLMGenerationResult:
    return LLMGenerationResult(
        tool_calls=[LLMToolCall(id=f"tax_call_{step_idx + 1}", name=tool_name, arguments=args)],
        llm_mode="fake",
        model_id="fake-tax-agent",
    )


def _json_result(decision: AgentFinalDecision) -> LLMGenerationResult:
    dumped = decision.model_dump(mode="json")
    return LLMGenerationResult(
        text=json.dumps(dumped),
        structured_data=dumped,
        llm_mode="fake",
        model_id="fake-tax-agent",
    )
