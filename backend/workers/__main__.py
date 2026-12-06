"""Production CLI entrypoint for the RELAY PostgreSQL polling worker."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import math
import signal
import sys
from uuid import UUID

from backend.auth.dependencies import resolve_supabase_jwks_config
from backend.core.config import Settings, get_settings
from backend.core.llm import (
    resolve_agent_model_client,
    resolve_llm_provider,
    validate_llm_startup_settings,
)
from backend.core.logging import configure_logging, redact_secrets
from backend.db.connection import (
    collect_redaction_secrets,
    create_db_engine,
    dispose_db_engine,
    validate_development_database_config,
    validate_production_database_config,
)
from backend.db.session import create_session_factory
from backend.integrations.supabase_storage import (
    SupabaseStorageClient,
    validate_production_storage_config,
)
from backend.services.document_extractors import resolve_document_extractor
from backend.workers.polling_worker import (
    VALID_WORKER_MODES,
    WorkerConfig,
    WorkerMode,
    run_worker_loop,
    run_worker_once,
)

logger = logging.getLogger(__name__)


def validate_worker_startup_settings(
    settings: Settings,
    *,
    mode: WorkerMode = "all",
) -> list[str]:
    """Validate required worker configuration before opening DB or provider pools."""
    if mode not in VALID_WORKER_MODES:
        return [f"Unsupported worker mode '{mode}'."]
    if settings.AUTH_MODE == "prod":
        issues = validate_production_database_config(settings)
        if mode in ("all", "tasks"):
            try:
                resolve_supabase_jwks_config(settings)
            except Exception as exc:
                issues.append(str(exc))
            issues.extend(validate_production_storage_config(settings))
    else:
        issues = validate_development_database_config(settings)
    if mode in ("all", "tasks"):
        issues.extend(validate_llm_startup_settings(settings))
    return issues


async def run_worker_process(
    settings: Settings | None = None,
    *,
    organization_id: UUID | None = None,
    once: bool = False,
    mode: WorkerMode = "all",
    max_runtime_seconds: float | None = None,
) -> int:
    """Initialize DB pool and shared clients, poll until signal, and shut down cleanly."""
    cfg = settings or get_settings()
    secrets = collect_redaction_secrets(cfg)
    configure_logging(level=cfg.LOG_LEVEL, extra_secrets=secrets)

    if max_runtime_seconds is not None and (
        isinstance(max_runtime_seconds, bool)
        or not math.isfinite(max_runtime_seconds)
        or max_runtime_seconds <= 0
    ):
        logger.error("Worker startup config error: max_runtime_seconds must be > 0.")
        return 1

    issues = validate_worker_startup_settings(cfg, mode=mode)
    if issues:
        for issue in issues:
            logger.error("Worker startup config error: %s", redact_secrets(issue, secrets))
        return 1

    if (
        organization_id is not None
        and cfg.WORKER_ORGANIZATION_ID is not None
        and organization_id != cfg.WORKER_ORGANIZATION_ID
    ):
        logger.error(
            "Worker startup config error: CLI --organization-id (%s) conflicts with "
            "WORKER_ORGANIZATION_ID (%s).",
            organization_id,
            cfg.WORKER_ORGANIZATION_ID,
        )
        return 1

    scoped_org = organization_id or cfg.WORKER_ORGANIZATION_ID
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    worker_cfg = WorkerConfig(organization_id=scoped_org, mode=mode)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    runtime_timer: asyncio.TimerHandle | None = None
    if max_runtime_seconds is not None:
        runtime_timer = loop.call_later(max_runtime_seconds, stop_event.set)
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    try:
        async with contextlib.AsyncExitStack() as stack:
            storage_client = None
            model_client = None
            extractor = None
            active_provider = "disabled"
            if mode in ("all", "tasks"):
                has_storage = bool(
                    cfg.SUPABASE_URL.strip()
                    and cfg.SUPABASE_SECRET_KEY
                    and cfg.SUPABASE_SECRET_KEY.get_secret_value().strip()
                )
                if has_storage:
                    storage_client = await stack.enter_async_context(SupabaseStorageClient(cfg))

                active_provider = resolve_llm_provider(cfg)
                if active_provider != "fake":
                    resolved_client = resolve_agent_model_client(cfg)
                    if hasattr(resolved_client, "__aenter__") and hasattr(
                        resolved_client, "__aexit__"
                    ):
                        model_client = await stack.enter_async_context(resolved_client)  # type: ignore[arg-type]
                    else:
                        model_client = resolved_client
                    resolved_ext, _mode, _mid, _pv = resolve_document_extractor(cfg)
                    if hasattr(resolved_ext, "__aenter__") and hasattr(resolved_ext, "__aexit__"):
                        extractor = await stack.enter_async_context(resolved_ext)  # type: ignore[arg-type]
                    else:
                        extractor = resolved_ext

            logger.info(
                "RELAY worker started (worker_id=%s mode=%s run_mode=%s schema=%s "
                "organization_scope=%s auth_mode=%s llm_mode=%s provider=%s)",
                worker_cfg.worker_id,
                "once" if once else "loop",
                mode,
                cfg.DB_SCHEMA,
                str(scoped_org) if scoped_org is not None else "ALL",
                cfg.AUTH_MODE,
                cfg.LLM_MODE,
                active_provider,
            )
            if once:
                try:
                    did_work = await run_worker_once(
                        session_factory,
                        config=worker_cfg,
                        settings=cfg,
                        storage_client=storage_client,
                        model_client=model_client,
                        extractor=extractor,
                        stop_event=stop_event,
                    )
                except Exception as exc:
                    logger.error(
                        "RELAY one-shot worker failed (worker_id=%s): %s",
                        worker_cfg.worker_id,
                        redact_secrets(f"{exc.__class__.__name__}: {exc}", secrets),
                    )
                    return 1
                logger.info(
                    "RELAY one-shot worker completed (worker_id=%s did_work=%s)",
                    worker_cfg.worker_id,
                    did_work,
                )
            else:
                await run_worker_loop(
                    session_factory,
                    stop_event=stop_event,
                    config=worker_cfg,
                    settings=cfg,
                    storage_client=storage_client,
                    model_client=model_client,
                    extractor=extractor,
                )
    finally:
        if runtime_timer is not None:
            runtime_timer.cancel()
        await dispose_db_engine(engine)
        logger.info("RELAY worker stopped cleanly (worker_id=%s)", worker_cfg.worker_id)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="RELAY PostgreSQL polling worker")
    parser.add_argument(
        "--organization-id",
        default=None,
        help="Optional UUID to restrict task claiming and maintenance to one organization.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single maintenance and task-claim cycle via run_worker_once() and exit.",
    )
    parser.add_argument(
        "--mode",
        choices=("all", "email", "tasks"),
        default="all",
        help="Worker execution mode: all (default), email-only, or tasks-only.",
    )
    parser.add_argument(
        "--max-runtime-seconds",
        type=float,
        default=None,
        help="Optional soft runtime budget in seconds before triggering graceful shutdown.",
    )
    args = parser.parse_args()
    parsed_org_id: UUID | None = None
    if args.organization_id is not None:
        cleaned_org_id = args.organization_id.strip()
        if not cleaned_org_id:
            print("FAIL: --organization-id cannot be blank.", file=sys.stderr)
            raise SystemExit(1)
        try:
            parsed_org_id = UUID(cleaned_org_id)
        except ValueError as exc:
            print(f"FAIL: Invalid --organization-id '{args.organization_id}'.", file=sys.stderr)
            raise SystemExit(1) from exc

    try:
        kwargs: dict[str, object] = {
            "organization_id": parsed_org_id,
            "once": bool(args.once),
        }
        if args.mode != "all":
            kwargs["mode"] = args.mode
        if args.max_runtime_seconds is not None:
            kwargs["max_runtime_seconds"] = args.max_runtime_seconds
        code = asyncio.run(run_worker_process(**kwargs))  # type: ignore[arg-type]
    except KeyboardInterrupt:
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
