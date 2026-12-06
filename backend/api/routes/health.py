"""Operational liveness, readiness, and staff-only worker/dependency health endpoints."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    AuthContext,
    get_optional_db_session,
    require_ops_access,
    resolve_supabase_jwks_config,
)
from backend.core.config import Settings, get_settings
from backend.core.llm import LLMConfigurationError, LLMProviderName, resolve_llm_provider
from backend.core.openrouter_provider import validate_openrouter_explicit_model
from backend.db.connection import validate_production_database_config
from backend.db.runtime.tables import review_items_table, tasks_table, utcnow
from backend.db.session import get_db_session
from backend.db.tax.tables import tax_return_drafts_table
from backend.integrations.supabase_storage import (
    is_storage_configured,
    validate_production_storage_config,
)

router = APIRouter(prefix="/health", tags=["system"])


class LivenessOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    service: str = "relay-api"
    auth_mode: Literal["dev", "prod"]
    llm_mode: Literal["fake", "openai", "gemini", "openrouter", "real"]
    llm_provider: LLMProviderName = "fake"


class ReadinessOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "unready"]
    database: Literal["ok", "unconfigured", "unavailable"]
    database_latency_ms: float | None = None
    auth_config: Literal["ok", "invalid"]
    llm_provider: LLMProviderName = "fake"
    gemini_mode: Literal["fake", "openai", "gemini", "openrouter", "real"]
    blocking_issues: list[str] = []


class DependencyStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: Literal["ok", "configured", "unconfigured", "unavailable", "fake"]
    active: bool | None = None
    selection_state: Literal["active", "standby", "fake"] | None = None
    non_blocking: bool = False
    detail: str | None = None


class OpsHealthOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["healthy", "degraded"]
    database: Literal["ok", "unavailable"]
    database_latency_ms: float | None = None
    llm_mode: Literal["fake", "openai", "gemini", "openrouter", "real"] = "fake"
    llm_provider: LLMProviderName = "fake"
    queued_tasks: int
    running_tasks: int
    waiting_approval_tasks: int
    failed_tasks: int
    expired_lease_tasks: int
    pending_reviews: int
    filing_failed_drafts: int
    dependencies: list[DependencyStatusOut]


def _evaluate_llm_dependency(
    settings: Settings,
    *,
    name: Literal["openai", "gemini", "openrouter"],
    active_provider: LLMProviderName,
) -> DependencyStatusOut:
    """Inspect static provider readiness and active-vs-standby state without live calls."""
    if active_provider == "fake":
        return DependencyStatusOut(
            name=name,
            status="fake",
            active=False,
            selection_state="fake",
            non_blocking=True,
            detail="Standby (deterministic fake LLM mode active)",
        )

    is_active = name == active_provider
    selection_state: Literal["active", "standby"] = "active" if is_active else "standby"
    dep_status: Literal["configured", "unconfigured", "unavailable"]

    if name == "openai":
        has_key = bool(
            settings.OPENAI_API_KEY and settings.OPENAI_API_KEY.get_secret_value().strip()
        )
        has_model = bool(settings.OPENAI_MODEL.strip())
        dep_status = "configured" if (has_key and has_model) else "unconfigured"
    elif name == "gemini":
        has_key = bool(
            settings.GEMINI_API_KEY and settings.GEMINI_API_KEY.get_secret_value().strip()
        )
        has_model = bool(settings.GEMINI_MODEL.strip())
        dep_status = "configured" if (has_key and has_model) else "unconfigured"
    else:
        has_key = bool(
            settings.OPENROUTER_API_KEY and settings.OPENROUTER_API_KEY.get_secret_value().strip()
        )
        raw_model = settings.OPENROUTER_MODEL.strip()
        base_url = settings.OPENROUTER_BASE_URL.strip()
        if not has_key or not raw_model or not base_url:
            dep_status = "unconfigured"
        elif not base_url.startswith(("https://", "http://")):
            dep_status = "unavailable"
        else:
            try:
                validate_openrouter_explicit_model(raw_model, disallow_random_router=True)
                dep_status = "configured"
            except LLMConfigurationError:
                dep_status = "unavailable"

    if is_active:
        if dep_status == "configured":
            detail = (
                f"Active selected LLM provider ({name}); deterministic accounting/tax rules "
                "operate independently"
            )
        else:
            detail = (
                f"Active selected LLM provider ({name}) is {dep_status}; live calls fail closed "
                "while deterministic accounting/tax rules remain available"
            )
    else:
        detail = (
            f"Standby provider (not selected, {dep_status}; active={active_provider}); "
            "deterministic accounting/tax rules operate independently"
        )

    return DependencyStatusOut(
        name=name,
        status=dep_status,
        active=is_active,
        selection_state=selection_state,
        non_blocking=True,
        detail=detail,
    )


def _check_prod_config_issues(settings: Settings) -> list[str]:
    issues: list[str] = []
    if settings.AUTH_MODE == "prod":
        issues.extend(validate_production_database_config(settings))
        try:
            resolve_supabase_jwks_config(settings)
        except Exception:
            issues.append("Supabase JWKS authentication settings are incomplete or invalid.")
        issues.extend(validate_production_storage_config(settings))
        if any(origin.strip() == "*" for origin in settings.CORS_ORIGINS):
            issues.append("Wildcard CORS origin '*' is forbidden when AUTH_MODE=prod.")
    return issues


@router.get(
    "/live",
    response_model=LivenessOut,
    summary="Process liveness probe (no external dependencies)",
)
async def health_live(settings: Settings = Depends(get_settings)) -> LivenessOut:
    return LivenessOut(
        status="ok",
        auth_mode=settings.AUTH_MODE,
        llm_mode=settings.LLM_MODE,
        llm_provider=resolve_llm_provider(settings),
    )


@router.get(
    "/ready",
    response_model=ReadinessOut,
    summary="Service readiness probe checking configuration invariants and database connectivity",
)
async def health_ready(
    response: Response,
    request: Request,
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
) -> ReadinessOut:
    issues = _check_prod_config_issues(settings)
    db_state: Literal["ok", "unconfigured", "unavailable"] = "unconfigured"
    latency_ms: float | None = None

    has_db_override = get_db_session in request.app.dependency_overrides
    target_sess: AsyncSession | None = session
    entered_tx = False
    if target_sess is None and has_db_override:
        override = request.app.dependency_overrides[get_db_session]
        resolved = override()
        if hasattr(resolved, "__anext__"):
            gen: AsyncIterator[AsyncSession] = resolved
            try:
                target_sess = await anext(gen)
                started = time.perf_counter()
                await target_sess.execute(sa.text("SELECT 1"))
                latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
                db_state = "ok"
            except Exception:
                db_state = "unavailable"
                issues.append("Database connectivity check failed.")
            finally:
                await gen.aclose()
            target_sess = None
    elif target_sess is not None:
        entered_tx = target_sess.in_transaction()
        try:
            started = time.perf_counter()
            await target_sess.execute(sa.text("SELECT 1"))
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            db_state = "ok"
        except Exception:
            db_state = "unavailable"
            issues.append("Database connectivity check failed.")
        finally:
            if not entered_tx and target_sess.in_transaction():
                await target_sess.rollback()
    else:
        db_state = "unconfigured"
        issues.append("Database session is not configured.")

    ready = db_state == "ok" and len(issues) == 0
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    auth_status: Literal["ok", "invalid"] = "ok"
    if settings.AUTH_MODE == "prod":
        try:
            resolve_supabase_jwks_config(settings)
        except Exception:
            auth_status = "invalid"

    return ReadinessOut(
        status="ready" if ready else "unready",
        database=db_state,
        database_latency_ms=latency_ms,
        auth_config=auth_status,
        llm_provider=resolve_llm_provider(settings),
        gemini_mode=settings.LLM_MODE,
        blocking_issues=issues,
    )


def _count_or_zero(value: Any) -> int:
    return int(value or 0)


@router.get(
    "/ops",
    response_model=OpsHealthOut,
    summary="Staff-only operational queue, lease, review backlog, and dependency summary",
)
async def health_ops(
    _current_user: AuthContext = Depends(require_ops_access),
    settings: Settings = Depends(get_settings),
    session: AsyncSession = Depends(get_db_session),
) -> OpsHealthOut:
    entered_tx = session.in_transaction()
    now = utcnow()
    latency_ms: float | None = None
    db_ok = True
    queued = running = waiting_app = failed = expired_leases = pending_revs = filing_failed = 0
    try:
        started = time.perf_counter()
        await session.execute(sa.text("SELECT 1"))
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

        queued = _count_or_zero(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(tasks_table)
                    .where(tasks_table.c.status == "queued")
                )
            ).scalar_one()
        )
        running = _count_or_zero(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(tasks_table)
                    .where(tasks_table.c.status.in_(("planning", "running", "verifying")))
                )
            ).scalar_one()
        )
        waiting_app = _count_or_zero(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(tasks_table)
                    .where(tasks_table.c.status == "waiting_approval")
                )
            ).scalar_one()
        )
        failed = _count_or_zero(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(tasks_table)
                    .where(tasks_table.c.status == "failed")
                )
            ).scalar_one()
        )
        expired_leases = _count_or_zero(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(tasks_table)
                    .where(
                        tasks_table.c.status.in_(("queued", "planning", "running", "verifying")),
                        tasks_table.c.lease_expires_at.is_not(None),
                        tasks_table.c.lease_expires_at < now,
                    )
                )
            ).scalar_one()
        )
        pending_revs = _count_or_zero(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(review_items_table)
                    .where(review_items_table.c.status.in_(("pending", "claimed")))
                )
            ).scalar_one()
        )
        filing_failed = _count_or_zero(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(tax_return_drafts_table)
                    .where(tax_return_drafts_table.c.status == "filing_failed")
                )
            ).scalar_one()
        )
    except Exception:
        db_ok = False
    finally:
        if not entered_tx and session.in_transaction():
            await session.rollback()

    deps: list[DependencyStatusOut] = [
        DependencyStatusOut(
            name="database",
            status="ok" if db_ok else "unavailable",
            non_blocking=False,
        )
    ]

    try:
        if settings.AUTH_MODE == "prod":
            resolve_supabase_jwks_config(settings)
            deps.append(
                DependencyStatusOut(
                    name="supabase_auth_jwks", status="configured", non_blocking=False
                )
            )
        else:
            deps.append(
                DependencyStatusOut(
                    name="supabase_auth_jwks",
                    status="fake",
                    non_blocking=True,
                    detail="AUTH_MODE=dev active",
                )
            )
    except Exception:
        deps.append(
            DependencyStatusOut(
                name="supabase_auth_jwks",
                status="unconfigured",
                non_blocking=False,
            )
        )

    storage_ok = is_storage_configured(settings)
    deps.append(
        DependencyStatusOut(
            name="supabase_storage",
            status="configured" if storage_ok else "unconfigured",
            non_blocking=True,
        )
    )

    active_provider = resolve_llm_provider(settings)
    deps.extend(
        [
            _evaluate_llm_dependency(settings, name="openai", active_provider=active_provider),
            _evaluate_llm_dependency(settings, name="gemini", active_provider=active_provider),
            _evaluate_llm_dependency(settings, name="openrouter", active_provider=active_provider),
        ]
    )

    degraded = (not db_ok) or expired_leases > 0
    return OpsHealthOut(
        status="degraded" if degraded else "healthy",
        database="ok" if db_ok else "unavailable",
        database_latency_ms=latency_ms,
        llm_mode=settings.LLM_MODE,
        llm_provider=active_provider,
        queued_tasks=queued,
        running_tasks=running,
        waiting_approval_tasks=waiting_app,
        failed_tasks=failed,
        expired_lease_tasks=expired_leases,
        pending_reviews=pending_revs,
        filing_failed_drafts=filing_failed,
        dependencies=deps,
    )
