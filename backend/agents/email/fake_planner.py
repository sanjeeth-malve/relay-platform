"""Deterministic fake planner for Email Agent under LLM_MODE=fake."""

from __future__ import annotations

from typing import Any

from backend.agents.email.prompts import EmailAgentTaskInput
from backend.agents.framework.models import AgentFinalDecision
from backend.core.llm import LLMGenerationResult, LLMToolCall, ScriptedFakeModelClient
from backend.tools.framework.models import ExecutionContext


def _fake_turn(
    *,
    tool_calls: list[LLMToolCall] | None = None,
    structured_data: AgentFinalDecision | None = None,
) -> LLMGenerationResult:
    return LLMGenerationResult(
        llm_mode="fake",
        model_id="fake-email-planner",
        tool_calls=tool_calls or [],
        structured_data=structured_data.model_dump(mode="json")
        if structured_data is not None
        else None,
    )


def build_email_fake_model_client(
    task_input: dict[str, Any], _ctx: ExecutionContext
) -> ScriptedFakeModelClient:
    inp = EmailAgentTaskInput.model_validate(task_input)
    if inp.action == "status" or inp.outbox_id is not None:
        turns = [
            _fake_turn(
                tool_calls=[
                    LLMToolCall(
                        id="call_email_1",
                        name="email.get_email_delivery_status",
                        arguments={"outbox_id": str(inp.outbox_id)} if inp.outbox_id else {},
                    )
                ]
            ),
            _fake_turn(
                structured_data=AgentFinalDecision(
                    status="completed",
                    summary="Retrieved organization-scoped email delivery status.",
                    confidence=1.0,
                )
            ),
        ]
        return ScriptedFakeModelClient(turns=turns)

    turns = [
        _fake_turn(
            tool_calls=[
                LLMToolCall(
                    id="call_email_1",
                    name="email.prepare_transactional_email",
                    arguments={
                        "email_type": inp.email_type,
                        "recipient_email": inp.recipient_email or "",
                        "template_id": inp.template_id or "organization_notification",
                        "template_version": inp.template_version,
                        "template_vars": inp.template_vars,
                        **({"idempotency_key": inp.idempotency_key} if inp.idempotency_key else {}),
                    },
                )
            ]
        ),
        _fake_turn(
            tool_calls=[
                LLMToolCall(
                    id="call_email_2",
                    name="email.enqueue_transactional_email",
                    arguments={
                        "email_type": inp.email_type,
                        "recipient_email": inp.recipient_email or "",
                        "template_id": inp.template_id or "organization_notification",
                        "template_version": inp.template_version,
                        "template_vars": inp.template_vars,
                        "idempotency_key": inp.idempotency_key or "agent:default",
                    },
                )
            ]
        ),
        _fake_turn(
            structured_data=AgentFinalDecision(
                status="completed",
                summary="Validated template and enqueued transactional email to outbox.",
                confidence=1.0,
            )
        ),
    ]
    return ScriptedFakeModelClient(turns=turns)
