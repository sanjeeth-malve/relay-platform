"""Auto-discovered Bookkeeping Agent registration (CR-010)."""

from __future__ import annotations

from backend.agents.bookkeeping.fake_planner import build_bookkeeping_fake_model_client
from backend.agents.bookkeeping.prompts import (
    BOOKKEEPING_SYSTEM_PROMPT,
    BookkeepingAgentTaskInput,
)
from backend.agents.framework.models import AgentSpec
from backend.tools.bookkeeping.tools import TOOLS as BOOKKEEPING_TOOLS

BOOKKEEPING_ALLOWED_TOOL_NAMES: frozenset[str] = frozenset(spec.name for spec in BOOKKEEPING_TOOLS)

AGENT = AgentSpec(
    name="bookkeeping",
    version="1.0.0",
    domain="bookkeeping",
    description=(
        "Handles uploaded invoices, expense receipts, bank statements, double-entry draft "
        "preparation, approved posting, reconciliation suggestions, and monthly close readiness."
    ),
    system_prompt=BOOKKEEPING_SYSTEM_PROMPT,
    allowed_tool_names=BOOKKEEPING_ALLOWED_TOOL_NAMES,
    max_steps=10,
    max_retries=2,
    input_schema=BookkeepingAgentTaskInput,
    default_fake_planner=build_bookkeeping_fake_model_client,
)

__all__ = ["AGENT", "BOOKKEEPING_ALLOWED_TOOL_NAMES"]
