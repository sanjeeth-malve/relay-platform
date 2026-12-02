"""Tests for error envelope coverage across status codes and storage header builder."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core.config import Settings, get_settings
from backend.core.errors import (
    BadGatewayError,
    BadRequestError,
    ConflictError,
    ForbiddenError,
    InternalServerError,
    NotFoundError,
    RateLimitError,
    RelayError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationError,
    register_error_handlers,
)
from backend.main import create_app
from scripts.setup_storage import build_storage_headers


@pytest.mark.parametrize(
    ("exc_cls", "expected_status"),
    [
        (BadRequestError, 400),
        (UnauthorizedError, 401),
        (ForbiddenError, 403),
        (NotFoundError, 404),
        (ConflictError, 409),
        (ValidationError, 422),
        (RateLimitError, 429),
        (InternalServerError, 500),
        (BadGatewayError, 502),
        (ServiceUnavailableError, 503),
    ],
)
def test_all_relay_error_status_codes_produce_envelope(
    exc_cls: type[RelayError], expected_status: int
) -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise exc_cls("test error", details={"ctx": "unit"})

    test_client = TestClient(app)
    resp = test_client.get("/boom")
    assert resp.status_code == expected_status
    body = resp.json()
    assert body["error"]["code"] == exc_cls.code
    assert body["error"]["message"] == "test error"
    assert body["error"]["details"] == {"ctx": "unit"}


def test_dev_user_role_env_override() -> None:
    settings = Settings(AUTH_MODE="dev", DEV_USER_ROLE="reviewer", LLM_MODE="fake", _env_file=None)
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings
    test_client = TestClient(app)
    resp = test_client.get("/api/v1/auth/me")
    assert resp.status_code == 200
    assert resp.json()["role"] == "reviewer"


def test_storage_headers_for_new_secret_vs_legacy_jwt() -> None:
    sb_headers = build_storage_headers("sb_secret_abc123")
    assert sb_headers["apikey"] == "sb_secret_abc123"
    assert "Authorization" not in sb_headers

    legacy_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig"
    jwt_headers = build_storage_headers(legacy_jwt)
    assert jwt_headers["apikey"] == legacy_jwt
    assert jwt_headers["Authorization"] == f"Bearer {legacy_jwt}"
