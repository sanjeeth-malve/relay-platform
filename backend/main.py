"""RELAY FastAPI modular monolith entrypoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend.api.discovery import discover_routers
from backend.core.config import Settings, get_settings
from backend.core.errors import register_error_handlers
from backend.core.logging import configure_logging
from backend.db.connection import collect_redaction_secrets
from backend.db.session import get_db_manager


class HealthResponse(BaseModel):
    status: str
    auth_mode: str
    llm_mode: str


def create_app(
    settings: Settings | None = None,
    *,
    routes_package: str = "backend.api.routes",
) -> FastAPI:
    """Build and configure the FastAPI application with auto-discovered routes."""
    cfg = settings or get_settings()
    configure_logging(level=cfg.LOG_LEVEL, extra_secrets=collect_redaction_secrets(cfg))

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        db_manager = get_db_manager(fastapi_app)
        db_manager.init_if_configured(cfg)
        try:
            yield
        finally:
            await db_manager.dispose()

    app = FastAPI(
        title="RELAY API",
        version="0.1.0",
        description="RELAY — the full-stack AI firm backend API",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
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
