"""Auto-discovered Email Agent registration."""

from __future__ import annotations

from backend.agents.email.fake_planner import build_email_fake_model_client
from backend.agents.email.prompts import EMAIL_SYSTEM_PROMPT, EmailAgentTaskInput
from backend.agents.framework.models import AgentSpec
from backend.tools.email.tools import EMAIL_ALLOWED_TOOL_NAMES

AGENT = AgentSpec(
    name="email",
    version="1.0.0",
    domain="email",
    description=(
        "Prepares and enqueues approved transactional emails via registered templates and the "
        "durable email outbox, and reports organization-scoped delivery status."
    ),
    system_prompt=EMAIL_SYSTEM_PROMPT,
    allowed_tool_names=EMAIL_ALLOWED_TOOL_NAMES,
    max_steps=6,
    max_retries=2,
    input_schema=EmailAgentTaskInput,
    default_fake_planner=build_email_fake_model_client,
)

__all__ = ["AGENT", "EMAIL_ALLOWED_TOOL_NAMES"]
