"""Agent auto-discovery registry (CR-010)."""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Iterable

from backend.agents.framework.models import AgentSpec
from backend.core.errors import NotFoundError


class AgentNotFoundError(NotFoundError):
    """Raised when an agent name is not registered in AgentRegistry."""


class AgentRegistry:
    """In-memory registry holding uniquely named AgentSpec definitions."""

    def __init__(self) -> None:
        self._agents: dict[str, AgentSpec] = {}

    def register(self, spec: AgentSpec) -> None:
        if spec.name in self._agents:
            raise ValueError(f"Duplicate agent registration attempted for '{spec.name}'.")
        if not spec.allowed_tool_names:
            raise ValueError(f"Agent '{spec.name}' must declare allowed_tool_names.")
        self._agents[spec.name] = spec

    def register_many(self, specs: Iterable[AgentSpec]) -> None:
        for spec in specs:
            self.register(spec)

    def get(self, agent_name: str) -> AgentSpec:
        spec = self._agents.get(agent_name)
        if spec is None:
            raise AgentNotFoundError(f"Agent '{agent_name}' is not registered.")
        return spec

    def list_agents(self) -> list[AgentSpec]:
        return [self._agents[name] for name in sorted(self._agents)]


def discover_agents(
    package_name: str = "backend.agents",
    *,
    registry: AgentRegistry | None = None,
) -> AgentRegistry:
    """Auto-discover domain modules exporting `AGENT: AgentSpec` under backend/agents/."""
    target = registry or AgentRegistry()
    root_pkg = importlib.import_module(package_name)
    paths = getattr(root_pkg, "__path__", None)
    if paths is None:
        return target

    subpackages = sorted(
        info.name
        for info in pkgutil.iter_modules(paths)
        if not info.name.startswith("_") and info.name != "framework"
    )
    for mod_name in subpackages:
        agent_mod = importlib.import_module(f"{package_name}.{mod_name}.agent")
        spec = getattr(agent_mod, "AGENT", None)
        if isinstance(spec, AgentSpec):
            target.register(spec)
    return target
