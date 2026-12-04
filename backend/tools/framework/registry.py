"""Tool auto-discovery registry (CR-010)."""

from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import Iterable
from collections.abc import Set as AbstractSet

from backend.core.errors import NotFoundError
from backend.core.llm import LLMToolDeclaration
from backend.schemas.shared.enums import Role
from backend.tools.framework.models import ToolRisk, ToolSpec

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[A-Za-z0-9_.-]+)?$")
_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")


class ToolNotFoundError(NotFoundError):
    """Raised when attempting to resolve an unregistered tool."""


class ToolRegistry:
    """In-memory registry holding validated, uniquely named ToolSpec definitions."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        """Validate invariants and register a unique ToolSpec."""
        if not _TOOL_NAME_RE.match(spec.name):
            raise ValueError(
                f"Invalid tool name '{spec.name}': expected '<domain>.<action>' snake_case."
            )
        if not _SEMVER_RE.match(spec.version):
            raise ValueError(f"Invalid tool version '{spec.version}': expected semantic version.")
        if spec.name in self._specs:
            raise ValueError(f"Duplicate tool registration attempted for '{spec.name}'.")
        if spec.risk_level == ToolRisk.read and not spec.read_only:
            raise ValueError(f"Read tool '{spec.name}' must set read_only=True.")
        if spec.risk_level != ToolRisk.read and spec.read_only:
            raise ValueError(f"Mutating tool '{spec.name}' cannot set read_only=True.")
        if spec.risk_level == ToolRisk.consequential:
            if not spec.requires_human_approval or spec.approval_verifier is None:
                raise ValueError(
                    f"Consequential tool '{spec.name}' must declare requires_human_approval=True "
                    "and an approval_verifier."
                )
            if spec.allow_system_execution:
                raise ValueError(
                    f"Consequential tool '{spec.name}' cannot allow unverified system execution."
                )
        if not spec.allowed_roles:
            raise ValueError(f"Tool '{spec.name}' must declare at least one allowed role.")
        self._specs[spec.name] = spec

    def register_many(self, specs: Iterable[ToolSpec]) -> None:
        for spec in specs:
            self.register(spec)

    def get(self, tool_name: str) -> ToolSpec:
        spec = self._specs.get(tool_name)
        if spec is None:
            raise ToolNotFoundError(f"Tool '{tool_name}' is not registered.")
        return spec

    def list_tools(
        self,
        *,
        domain: str | None = None,
        allowed_tools: AbstractSet[str] | None = None,
        role: Role | None = None,
    ) -> list[ToolSpec]:
        results: list[ToolSpec] = []
        for name in sorted(self._specs):
            spec = self._specs[name]
            if domain is not None and spec.domain != domain:
                continue
            if allowed_tools is not None and spec.name not in allowed_tools:
                continue
            if role is not None and role not in spec.allowed_roles:
                continue
            results.append(spec)
        return results

    @staticmethod
    def to_llm_declarations(specs: Iterable[ToolSpec]) -> list[LLMToolDeclaration]:
        return [
            LLMToolDeclaration(
                name=spec.name,
                description=spec.description,
                parameters_json_schema=spec.input_schema.model_json_schema(),
            )
            for spec in specs
        ]


def discover_tools(
    package_name: str = "backend.tools",
    *,
    registry: ToolRegistry | None = None,
) -> ToolRegistry:
    """Auto-discover domain tool modules under `backend.tools.<domain>` cleanly."""
    target = registry or ToolRegistry()
    root_pkg = importlib.import_module(package_name)
    paths = getattr(root_pkg, "__path__", None)
    if paths is None:
        return target

    domain_pkgs = sorted(
        info.name
        for info in pkgutil.iter_modules(paths)
        if not info.name.startswith("_") and info.name != "framework"
    )
    for mod_name in domain_pkgs:
        module = importlib.import_module(f"{package_name}.{mod_name}")
        register_fn = getattr(module, "register_tools", None)
        if callable(register_fn):
            register_fn(target)
            continue
        tools = getattr(module, "TOOLS", None)
        if tools is not None:
            target.register_many(tools)
    return target
