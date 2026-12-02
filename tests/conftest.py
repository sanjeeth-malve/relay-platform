"""Shared pytest fixtures ensuring offline dev/fake test isolation."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from backend.api.stubs.fixtures import reset_stub_store
from backend.core.config import Settings, get_settings
from backend.main import create_app


@pytest.fixture(autouse=True)
def _reset_stubs_and_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    reset_stub_store()
    yield
    reset_stub_store()
    get_settings.cache_clear()


@pytest.fixture
def client() -> TestClient:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake")
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)
