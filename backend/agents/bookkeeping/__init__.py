"""Auto-discovered Bookkeeping agent package (CR-010)."""

from backend.agents.bookkeeping.agent import AGENT, BOOKKEEPING_ALLOWED_TOOL_NAMES
from backend.agents.bookkeeping.prompts import BookkeepingAgentTaskInput

__all__ = ["AGENT", "BOOKKEEPING_ALLOWED_TOOL_NAMES", "BookkeepingAgentTaskInput"]
