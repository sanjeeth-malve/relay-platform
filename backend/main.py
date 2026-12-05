"""RELAY FastAPI modular monolith entrypoint."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.api.discovery import discover_routers
from backend.core.config import Settings, get_settings
from backend.core.errors import register_error_handlers
from backend.core.logging import configure_logging, redact_secrets
from backend.db.connection import collect_redaction_secrets
from backend.db.session import get_db_manager
from backend.integrations.supabase_storage import (
    StorageConfigurationError,
    validate_production_storage_config,
)

_MAX_HTTP_CONTENT_LENGTH_BYTES = 12 * 1024 * 1024  # 12 MiB (covers 10 MiB multipart uploads)
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class HealthResponse(BaseModel):
    status: str
    auth_mode: str
    llm_mode: str


def validate_api_startup_settings(settings: Settings) -> list[str]:
    """Validate required API configuration before accepting production traffic."""
    return validate_production_storage_config(settings)


def create_app(
    settings: Settings | None = None,
    *,
    routes_package: str = "backend.api.routes",
) -> FastAPI:
    """Build and configure the FastAPI application with auto-discovered routes."""
    cfg = settings or get_settings()
    secrets = collect_redaction_secrets(cfg)
    configure_logging(level=cfg.LOG_LEVEL, extra_secrets=secrets)

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        issues = validate_api_startup_settings(cfg)
        if issues:
            raise StorageConfigurationError(redact_secrets("; ".join(issues), secrets))
        db_manager = get_db_manager(fastapi_app)
        db_manager.init_if_configured(cfg)
        try:
            yield
        finally:
            await db_manager.dispose()

    app = FastAPI(
        title="RELAY API",
        version="0.1.0",
        description="RELAY — AI Bookkeeping & Tax Filing Platform API",
        lifespan=lifespan,
    )

    cors_origins = [origin for origin in cfg.CORS_ORIGINS if origin != "*"]
    app.state.cors_origins = tuple(cors_origins)

    @app.middleware("http")
    async def security_and_request_id_middleware(
        request: Request,
        call_next: object,
    ) -> Response:
        raw_req_id = request.headers.get("X-Request-ID", "").strip()
        request_id = raw_req_id if _SAFE_REQUEST_ID_RE.match(raw_req_id) else str(uuid4())
        request.state.request_id = request_id

        content_len = request.headers.get("Content-Length")
        if content_len is not None:
            try:
                if int(content_len) > _MAX_HTTP_CONTENT_LENGTH_BYTES:
                    resp = JSONResponse(
                        status_code=413,
                        content={
                            "error": {
                                "code": "PAYLOAD_TOO_LARGE",
                                "message": "Request payload exceeds 12 MiB limit.",
                                "details": {},
                            }
                        },
                    )
                    resp.headers["X-Request-ID"] = request_id
                    return resp
            except ValueError:
                pass

        response = await call_next(request)  # type: ignore[operator]
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        response.headers.setdefault("X-Request-ID", request_id)
        if request.url.path.startswith("/api/") and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response

    # Registered after http middleware so CORSMiddleware wraps routes and 413 responses.
    # RELAY uses Bearer JWT headers (not cookies), so allow_credentials stays disabled.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Accept",
            "X-Organization-Id",
            "X-Dev-Role",
            "Last-Event-ID",
            "X-Request-ID",
        ],
        expose_headers=["X-Request-ID", "Content-Disposition"],
    )

    register_error_handlers(app)

    @app.get(
        "/api/v1/health",
        response_model=HealthResponse,
        tags=["system"],
        summary="Health check",
    )
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            auth_mode=cfg.AUTH_MODE,
            llm_mode=cfg.LLM_MODE,
        )

    for router in discover_routers(routes_package):
        app.include_router(router, prefix="/api/v1")

    return app


app = create_app()
