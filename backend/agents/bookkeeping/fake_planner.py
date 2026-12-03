"""Deterministic LLM_MODE=fake multi-turn planner driving real registered Bookkeeping tools."""

from __future__ import annotations

import json
from typing import Any

from backend.agents.framework.models import AgentFinalDecision
from backend.core.llm import AgentModelClient, LLMGenerationResult, LLMMessage, LLMToolCall
from backend.schemas.shared.enums import Role
from backend.tools.framework.models import ExecutionContext


def _parse_last_tool_outputs(messages: list[LLMMessage]) -> list[tuple[str, dict[str, Any]]]:
    for msg in reversed(messages):
        if msg.role == "tool" and msg.tool_responses:
            return [(tr.name, tr.response) for tr in msg.tool_responses]
    return []


def build_bookkeeping_fake_model_client(
    task_input: dict[str, Any],
    context: ExecutionContext,
) -> AgentModelClient:
    """Create a deterministic turn planner that executes real tools via AgentToolAdapter."""
    doc_ids = [str(d) for d in task_input.get("document_ids") or ()]
    period = task_input.get("period")
    bank_account_id = task_input.get("bank_account_id")
    currency = str(task_input.get("currency") or "INR")
    raw_msg = str(task_input.get("message") or "").lower()
    mode = str(task_input.get("mode") or "auto")
    is_staff = context.role in (Role.reviewer, Role.admin)

    staged_entities: list[dict[str, Any]] = []
    extraction_notes: list[str] = []

    from backend.core.llm import LLMToolDeclaration, ScriptedFakeModelClient

    def _plan_turn(
        step_idx: int,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
    ) -> LLMGenerationResult:
        permitted = {t.name for t in tools}
        last_outputs = _parse_last_tool_outputs(messages)

        # Evaluate tool results from prior turn
        for tool_name, resp in last_outputs:
            status = resp.get("status")
            out = resp.get("output") or {}
            if status in ("denied", "failed"):
                err_msg = resp.get("error_message") or "Bookkeeping tool execution failed."
                return _json_result(
                    AgentFinalDecision(
                        status="needs_review" if status == "denied" else "failed",
                        summary=f"Tool '{tool_name}' stopped: {err_msg}",
                        confidence=0.3 if status == "denied" else 0.0,
                        review_reason=err_msg if status == "denied" else None,
                        errors=[] if status == "denied" else [err_msg],
                    )
                )

            if tool_name == "bookkeeping.extract_document":
                ext = out.get("extraction") or {}
                ext_id = ext.get("id")
                doc_type = ext.get("doc_type")
                val_status = ext.get("validation_status")
                val_errors = ext.get("validation_errors") or []
                if val_status == "invalid" or val_errors:
                    reasons = [f"{e.get('code')}: {e.get('message')}" for e in val_errors]
                    extraction_notes.extend(reasons)
                    return _json_result(
                        AgentFinalDecision(
                            status="needs_review",
                            summary=(
                                "Document extraction completed with deterministic validation "
                                "errors."
                            ),
                            confidence=0.6,
                            data={
                                "extraction_id": ext_id,
                                "doc_type": doc_type,
                                "validation_errors": reasons,
                            },
                            review_reason="; ".join(reasons[:3]) or "Document validation failed.",
                        )
                    )
                if (
                    doc_type in ("sales_invoice", "purchase_invoice")
                    and ext_id
                    and "bookkeeping.prepare_invoice_from_extraction" in permitted
                ):
                    return _call_result(
                        step_idx,
                        "bookkeeping.prepare_invoice_from_extraction",
                        {"extraction_id": ext_id},
                    )
                if (
                    doc_type == "expense_receipt"
                    and ext_id
                    and "bookkeeping.prepare_expense_from_extraction" in permitted
                ):
                    return _call_result(
                        step_idx,
                        "bookkeeping.prepare_expense_from_extraction",
                        {"extraction_id": ext_id},
                    )
                if ext_id:
                    return _json_result(
                        AgentFinalDecision(
                            status="needs_review",
                            summary=(
                                f"Extracted document classified as '{doc_type}' requiring "
                                "human handling."
                            ),
                            confidence=0.7,
                            data={"extraction_id": ext_id, "doc_type": doc_type},
                            review_reason=(
                                f"Document type '{doc_type}' requires manual review or "
                                "import target."
                            ),
                        )
                    )

            if tool_name == "bookkeeping.prepare_invoice_from_extraction":
                inv = out.get("invoice") or {}
                inv_id = inv.get("id")
                staged_entities.append(
                    {
                        "type": "accounting_invoice",
                        "id": inv_id,
                        "status": inv.get("workflow_status"),
                    }
                )
                if (
                    (
                        "auto_post" in raw_msg
                        or "post approved" in raw_msg
                        or "post invoice" in raw_msg
                    )
                    and inv_id
                    and "bookkeeping.post_approved_invoice" in permitted
                ):
                    return _call_result(
                        step_idx, "bookkeeping.post_approved_invoice", {"invoice_id": inv_id}
                    )
                return _call_result(
                    step_idx, "bookkeeping.get_invoice_validation_status", {"entity_id": inv_id}
                )

            if tool_name == "bookkeeping.prepare_expense_from_extraction":
                exp = out.get("expense") or {}
                exp_id = exp.get("id")
                staged_entities.append(
                    {
                        "type": "accounting_expense",
                        "id": exp_id,
                        "status": exp.get("workflow_status"),
                    }
                )
                if (
                    "post" in raw_msg
                    and exp_id
                    and "bookkeeping.post_approved_expense" in permitted
                ):
                    return _call_result(
                        step_idx, "bookkeeping.post_approved_expense", {"expense_id": exp_id}
                    )
                return _call_result(
                    step_idx, "bookkeeping.get_expense_validation_status", {"entity_id": exp_id}
                )

            if tool_name in (
                "bookkeeping.get_invoice_validation_status",
                "bookkeeping.get_expense_validation_status",
            ):
                eligible = bool(out.get("eligible_to_post"))
                blockers = out.get("blocking_reasons") or []
                return _json_result(
                    AgentFinalDecision(
                        status="completed" if eligible else "needs_review",
                        summary=(
                            "Staged accounting draft evaluated against deterministic "
                            "validation rules."
                        ),
                        confidence=0.92 if eligible else 0.75,
                        data={"validation": out, "staged_entities": staged_entities},
                        review_reason="; ".join(blockers[:3]) if blockers else None,
                    )
                )

            if tool_name in (
                "bookkeeping.post_approved_invoice",
                "bookkeeping.post_approved_expense",
            ):
                return _json_result(
                    AgentFinalDecision(
                        status="completed",
                        summary=(
                            "Posted approved accounting record through the double-entry "
                            "journal engine."
                        ),
                        confidence=0.98,
                        data=out,
                    )
                )

            if tool_name == "bookkeeping.run_monthly_close":
                outcome = str(out.get("outcome_status") or "needs_review")
                ready = bool(out.get("ready_for_period_close"))
                blockers = out.get("blocking_reasons") or []
                return _json_result(
                    AgentFinalDecision(
                        status="completed" if ready else "needs_review",
                        summary=(
                            f"Monthly close for period {out.get('period')} evaluated: "
                            f"outcome={outcome}."
                        ),
                        confidence=0.95 if ready else 0.7,
                        data=out,
                        review_reason="; ".join(blockers[:3]) if not ready else None,
                    )
                )

            if tool_name == "bookkeeping.get_period_close_status":
                pending_reviews = int(out.get("pending_review_count") or 0)
                return _json_result(
                    AgentFinalDecision(
                        status="needs_review" if pending_reviews > 0 else "completed",
                        summary=(
                            f"Period {out.get('period')} close status retrieved deterministically."
                        ),
                        confidence=0.9,
                        data=out,
                        review_reason=(
                            f"{pending_reviews} pending review item(s) remain for this period."
                            if pending_reviews > 0
                            else None
                        ),
                    )
                )

            if tool_name == "bookkeeping.suggest_bank_matches":
                return _json_result(
                    AgentFinalDecision(
                        status="completed",
                        summary=(
                            "Generated deterministic bank reconciliation match suggestions "
                            "(no unapproved settlements posted)."
                        ),
                        confidence=0.9,
                        data=out,
                    )
                )

            if tool_name == "bookkeeping.list_bank_reconciliation_state":
                if bank_account_id and is_staff and "bookkeeping.suggest_bank_matches" in permitted:
                    return _call_result(
                        step_idx,
                        "bookkeeping.suggest_bank_matches",
                        {
                            "bank_account_id": str(bank_account_id),
                            **({"period": period} if period else {}),
                        },
                    )
                return _json_result(
                    AgentFinalDecision(
                        status="completed",
                        summary=(
                            "Retrieved bank accounts, transactions, and reconciliation sessions."
                        ),
                        confidence=0.9,
                        data=out,
                    )
                )

        # Turn 0 dispatch selection
        if mode == "monthly_close" or ("close" in raw_msg and period is not None):
            if period is None:
                return _json_result(
                    AgentFinalDecision(
                        status="needs_information",
                        summary="Monthly close requires target YYYY-MM period.",
                        confidence=0.5,
                        missing_information=["period"],
                    )
                )
            if is_staff and "bookkeeping.run_monthly_close" in permitted:
                return _call_result(
                    step_idx,
                    "bookkeeping.run_monthly_close",
                    {
                        "period": period,
                        "document_ids": doc_ids,
                        **({"bank_account_id": str(bank_account_id)} if bank_account_id else {}),
                        "currency": currency,
                    },
                )
            if "bookkeeping.get_period_close_status" in permitted:
                return _call_result(
                    step_idx,
                    "bookkeeping.get_period_close_status",
                    {"period": period, "currency": currency},
                )

        if doc_ids and "bookkeeping.extract_document" in permitted:
            return _call_result(
                step_idx, "bookkeeping.extract_document", {"document_id": doc_ids[0]}
            )

        if ("extract" in raw_msg or "invoice" in raw_msg or "receipt" in raw_msg) and not doc_ids:
            return _json_result(
                AgentFinalDecision(
                    status="needs_information",
                    summary="Document processing requested but no document_ids were provided.",
                    confidence=0.5,
                    missing_information=["document_ids"],
                )
            )

        if mode == "reconcile" or "reconcil" in raw_msg or bank_account_id:
            if bank_account_id and is_staff and "bookkeeping.suggest_bank_matches" in permitted:
                return _call_result(
                    step_idx,
                    "bookkeeping.suggest_bank_matches",
                    {
                        "bank_account_id": str(bank_account_id),
                        **({"period": period} if period else {}),
                    },
                )
            if "bookkeeping.list_bank_reconciliation_state" in permitted:
                return _call_result(
                    step_idx,
                    "bookkeeping.list_bank_reconciliation_state",
                    {**({"period": period} if period else {})},
                )

        if period and "bookkeeping.get_period_close_status" in permitted:
            return _call_result(
                step_idx,
                "bookkeeping.get_period_close_status",
                {"period": period, "currency": currency},
            )

        if "bookkeeping.get_trial_balance" in permitted:
            return _call_result(
                step_idx,
                "bookkeeping.get_trial_balance",
                {"currency": currency, **({"period": period} if period else {})},
            )

        return _json_result(
            AgentFinalDecision(
                status="needs_information",
                summary="Insufficient task parameters to run bookkeeping workflow.",
                confidence=0.4,
                missing_information=["period or document_ids"],
            )
        )

    return ScriptedFakeModelClient(handler=_plan_turn, model_id="fake-bookkeeping-agent")


def _call_result(step_idx: int, tool_name: str, args: dict[str, Any]) -> LLMGenerationResult:
    return LLMGenerationResult(
        tool_calls=[LLMToolCall(id=f"bk_call_{step_idx + 1}", name=tool_name, arguments=args)],
        llm_mode="fake",
        model_id="fake-bookkeeping-agent",
    )


def _json_result(decision: AgentFinalDecision) -> LLMGenerationResult:
    dumped = decision.model_dump(mode="json")
    return LLMGenerationResult(
        text=json.dumps(dumped),
        structured_data=dumped,
        llm_mode="fake",
        model_id="fake-bookkeeping-agent",
    )
