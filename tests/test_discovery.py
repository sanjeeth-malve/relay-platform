"""Tests for auto-discovery of FastAPI route modules without editing shared files."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.main import create_app


def test_new_route_module_is_auto_discovered(tmp_path: Path, monkeypatch) -> None:
    pkg_dir = tmp_path / "dynamic_routes_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "hello_auto.py").write_text(
        """
from fastapi import APIRouter

router = APIRouter(prefix="/hello-auto", tags=["hello-auto"])

@router.get("")
async def hello() -> dict[str, str]:
    return {"message": "auto-discovered"}
""".lstrip(),
        encoding="utf-8",
    )

    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        app = create_app(
            settings=Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None),
            routes_package="dynamic_routes_pkg",
        )
        client = TestClient(app)
        resp = client.get("/api/v1/hello-auto")
        assert resp.status_code == 200
        assert resp.json() == {"message": "auto-discovered"}
    finally:
        sys.modules.pop("dynamic_routes_pkg.hello_auto", None)
        sys.modules.pop("dynamic_routes_pkg", None)
