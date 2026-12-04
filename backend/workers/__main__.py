"""Production CLI entrypoint for the RELAY PostgreSQL polling worker."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys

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
    validate_production_database_config,
)
from backend.db.session import create_session_factory
from backend.integrations.supabase_storage import (
    SupabaseStorageClient,
    validate_production_storage_config,
)
from backend.services.document_extractors import resolve_document_extractor
from backend.workers.polling_worker import WorkerConfig, run_worker_loop

logger = logging.getLogger(__name__)


def validate_worker_startup_settings(settings: Settings) -> list[str]:
    """Validate required worker configuration before opening DB or provider pools."""
    issues = validate_production_database_config(settings)
    if settings.AUTH_MODE == "prod":
        try:
            resolve_supabase_jwks_config(settings)
        except Exception as exc:
            issues.append(str(exc))
    issues.extend(validate_production_storage_config(settings))
    issues.extend(validate_llm_startup_settings(settings))
    return issues


async def run_worker_process(settings: Settings | None = None) -> int:
    """Initialize DB pool and shared clients, poll until signal, and shut down cleanly."""
    cfg = settings or get_settings()
    secrets = collect_redaction_secrets(cfg)
    configure_logging(level=cfg.LOG_LEVEL, extra_secrets=secrets)

    issues = validate_worker_startup_settings(cfg)
    if issues:
        for issue in issues:
            logger.error("Worker startup config error: %s", redact_secrets(issue, secrets))
        return 1

    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    worker_cfg = WorkerConfig()
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    try:
        async with contextlib.AsyncExitStack() as stack:
            storage_client = None
            has_storage = bool(
                cfg.SUPABASE_URL.strip()
                and cfg.SUPABASE_SECRET_KEY
                and cfg.SUPABASE_SECRET_KEY.get_secret_value().strip()
            )
            if has_storage:
                storage_client = await stack.enter_async_context(SupabaseStorageClient(cfg))

            model_client = None
            extractor = None
            active_provider = resolve_llm_provider(cfg)
            if active_provider != "fake":
                resolved_client = resolve_agent_model_client(cfg)
                if hasattr(resolved_client, "__aenter__") and hasattr(resolved_client, "__aexit__"):
                    model_client = await stack.enter_async_context(resolved_client)  # type: ignore[arg-type]
                else:
                    model_client = resolved_client
                resolved_ext, _mode, _mid, _pv = resolve_document_extractor(cfg)
                if hasattr(resolved_ext, "__aenter__") and hasattr(resolved_ext, "__aexit__"):
                    extractor = await stack.enter_async_context(resolved_ext)  # type: ignore[arg-type]
                else:
                    extractor = resolved_ext

            logger.info(
                "RELAY worker started "
                "(worker_id=%s schema=%s auth_mode=%s llm_mode=%s provider=%s)",
                worker_cfg.worker_id,
                cfg.DB_SCHEMA,
                cfg.AUTH_MODE,
                cfg.LLM_MODE,
                active_provider,
            )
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
        await dispose_db_engine(engine)
        logger.info("RELAY worker stopped cleanly (worker_id=%s)", worker_cfg.worker_id)
    return 0


def main() -> None:
    try:
        code = asyncio.run(run_worker_process())
    except KeyboardInterrupt:
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
