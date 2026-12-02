"""Auto-discovery for FastAPI domain routers under backend/api/routes/."""

from __future__ import annotations

import importlib
import pkgutil

from fastapi import APIRouter


def discover_routers(package_name: str = "backend.api.routes") -> list[APIRouter]:
    """Import every public module under `package_name` and collect its `router`."""
    package = importlib.import_module(package_name)
    package_paths = getattr(package, "__path__", None)
    if package_paths is None:
        return []

    routers: list[APIRouter] = []
    module_names = sorted(
        info.name for info in pkgutil.iter_modules(package_paths) if not info.name.startswith("_")
    )
    for mod_name in module_names:
        module = importlib.import_module(f"{package_name}.{mod_name}")
        router = getattr(module, "router", None)
        if isinstance(router, APIRouter):
            routers.append(router)
    return routers
