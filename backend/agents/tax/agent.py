"""Auto-discovered Indian GST Tax Filing Agent registration (Phase 10)."""

from __future__ import annotations

from backend.agents.framework.models import AgentSpec
from backend.agents.tax.fake_planner import build_tax_fake_model_client
from backend.agents.tax.prompts import TAX_SYSTEM_PROMPT, TaxAgentTaskInput
from backend.tools.tax.tools import TAX_ALLOWED_TOOL_NAMES

AGENT = AgentSpec(
    name="tax",
    version="1.0.0",
    domain="tax",
    description=(
        "Reads verified Bookkeeping & GL records via BookkeepingLedgerReader, validates "
        "GST readiness, reconciles books vs GL/GSTR-2B, prepares versioned GSTR-1 & GSTR-3B "
        "drafts deterministically, and executes HITL-approved return submissions."
    ),
    system_prompt=TAX_SYSTEM_PROMPT,
    allowed_tool_names=TAX_ALLOWED_TOOL_NAMES,
    max_steps=8,
    max_retries=2,
    input_schema=TaxAgentTaskInput,
    default_fake_planner=build_tax_fake_model_client,
)

__all__ = ["AGENT", "TAX_ALLOWED_TOOL_NAMES"]
