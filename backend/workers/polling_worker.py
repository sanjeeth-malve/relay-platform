"""Distributed polling worker using PostgreSQL FOR UPDATE SKIP LOCKED & leases."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import socket
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from asyncpg import PostgresError
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from backend.core.config import Settings, get_settings
from backend.core.errors import BadGatewayError
from backend.core.events import sanitize_text
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets
from backend.db.email_outbox import reconcile_expired_email_outbox_leases
from backend.db.runtime.reviews import expire_overdue_reviews
from backend.db.runtime.tables import utcnow
from backend.db.runtime.tasks import (
    StaleTaskLeaseError,
    claim_next_task,
    heartbeat_task_lease,
    reconcile_expired_task_leases,
    record_task_event,
    release_task_lease_on_shutdown,
    update_task_progress,
)
from backend.db.runtime.tools import record_runtime_audit_event
from backend.schemas.shared.enums import (
    EventType,
    TaskStatus,
    TaskType,
    format_unsupported_task_type_message,
    is_supported_task_type,
)
from backend.services.email.delivery import process_email_outbox_batch
from backend.workflows.execute_task import execute_task

logger = logging.getLogger(__name__)

DEFAULT_WORKER_POLL_INTERVAL_SECONDS = 3.0
DEFAULT_WORKER_MAINTENANCE_INTERVAL_SECONDS = 30.0
_MAX_POLL_INTERVAL_SECONDS = 3600.0
_MAX_MAINTENANCE_INTERVAL_SECONDS = 86400.0


def _validate_interval(value: float, *, name: str, max_seconds: float | None = None) -> float:
    """Validate that an interval is a finite positive number within sensible bounds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive number of seconds.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} must be greater than 0 seconds.")
    if max_seconds is not None and numeric > max_seconds:
        raise ValueError(f"{name} must not exceed {max_seconds:g} seconds.")
    return numeric


WorkerMode = Literal["all", "email", "tasks"]
VALID_WORKER_MODES: frozenset[str] = frozenset({"all", "email", "tasks"})


@dataclass(frozen=True)
class WorkerConfig:
    worker_id: str = field(
        default_factory=lambda: f"worker-{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}"
    )
    poll_interval_seconds: float = DEFAULT_WORKER_POLL_INTERVAL_SECONDS
    maintenance_interval_seconds: float = DEFAULT_WORKER_MAINTENANCE_INTERVAL_SECONDS
    lease_seconds: float = 120.0
    heartbeat_interval_seconds: float = 15.0
    retry_base_seconds: float = 1.0
    retry_max_seconds: float = 60.0
    organization_id: UUID | None = None
    mode: WorkerMode = "all"

    def __post_init__(self) -> None:
        _validate_interval(
            self.poll_interval_seconds,
            name="poll_interval_seconds",
            max_seconds=_MAX_POLL_INTERVAL_SECONDS,
        )
        _validate_interval(
            self.maintenance_interval_seconds,
            name="maintenance_interval_seconds",
            max_seconds=_MAX_MAINTENANCE_INTERVAL_SECONDS,
        )
        _validate_interval(self.lease_seconds, name="lease_seconds")
        _validate_interval(self.heartbeat_interval_seconds, name="heartbeat_interval_seconds")
        _validate_interval(self.retry_base_seconds, name="retry_base_seconds")
        _validate_interval(self.retry_max_seconds, name="retry_max_seconds")
        if self.retry_max_seconds < self.retry_base_seconds:
            raise ValueError(
                "retry_max_seconds must be greater than or equal to retry_base_seconds."
            )
        if self.organization_id is not None and not isinstance(self.organization_id, UUID):
            raise ValueError("organization_id must be a valid UUID when provided.")
        if self.mode not in VALID_WORKER_MODES:
            raise ValueError(f"mode must be one of {sorted(VALID_WORKER_MODES)}.")


def resolve_worker_organization_scope(
    config: WorkerConfig,
    settings: Settings,
) -> UUID | None:
    """Resolve explicit organization scope, refusing conflicting worker/settings scopes."""
    cfg_org = config.organization_id
    env_org = getattr(settings, "WORKER_ORGANIZATION_ID", None)
    if cfg_org is not None and env_org is not None and cfg_org != env_org:
        raise ValueError(
            "Ambiguous worker organization scope: WorkerConfig.organization_id "
            f"({cfg_org}) conflicts with WORKER_ORGANIZATION_ID ({env_org})."
        )
    return cfg_org or env_org


async def run_worker_once(
    session_factory: Callable[[], Any],
    *,
    config: WorkerConfig | None = None,
    settings: Settings | None = None,
    storage_client: Any = None,
    model_client: Any = None,
    extractor: Any = None,
    email_provider: Any = None,
    email_batch_size: int = 10,
    stop_event: asyncio.Event | None = None,
    fault_injector: Callable[[str], None] | None = None,
    run_maintenance: bool = True,
) -> bool:
    """Claim at most one runnable/expired-lease task and execute with lease heartbeats."""
    cfg_worker = config or WorkerConfig()
    cfg_app = settings or get_settings()
    scoped_org_id = resolve_worker_organization_scope(cfg_worker, cfg_app)
    run_email = cfg_worker.mode in ("all", "email")
    run_tasks = cfg_worker.mode in ("all", "tasks")
    email_enabled = run_email and (
        email_provider is not None or cfg_app.EMAIL_PROVIDER != "disabled"
    )

    if run_maintenance:
        async with session_factory() as sweep_session, sweep_session.begin():
            if scoped_org_id is not None:
                if run_tasks:
                    await expire_overdue_reviews(sweep_session, organization_id=scoped_org_id)
                    await reconcile_expired_task_leases(
                        sweep_session, organization_id=scoped_org_id
                    )
                if email_enabled:
                    await reconcile_expired_email_outbox_leases(
                        sweep_session, organization_id=scoped_org_id
                    )
            else:
                if run_tasks:
                    await expire_overdue_reviews(sweep_session)
                    await reconcile_expired_task_leases(sweep_session)
                if email_enabled:
                    await reconcile_expired_email_outbox_leases(sweep_session)

    email_did_work = False
    if email_enabled and (stop_event is None or not stop_event.is_set()):
        email_outcome = await process_email_outbox_batch(
            session_factory,
            worker_id=cfg_worker.worker_id,
            settings=cfg_app,
            email_provider=email_provider,
            batch_size=email_batch_size,
            lease_seconds=cfg_worker.lease_seconds,
            retry_base_seconds=cfg_worker.retry_base_seconds,
            retry_max_seconds=cfg_worker.retry_max_seconds,
            organization_id=scoped_org_id,
            stop_event=stop_event,
            run_maintenance=False,
        )
        email_did_work = email_outcome.claimed > 0

    if not run_tasks or (stop_event is not None and stop_event.is_set()):
        return email_did_work

    async with session_factory() as claim_session, claim_session.begin():
        if scoped_org_id is not None:
            claimed = await claim_next_task(
                claim_session,
                worker_id=cfg_worker.worker_id,
                lease_seconds=cfg_worker.lease_seconds,
                organization_id=scoped_org_id,
            )
        else:
            claimed = await claim_next_task(
                claim_session,
                worker_id=cfg_worker.worker_id,
                lease_seconds=cfg_worker.lease_seconds,
            )
        claimed_dict = dict(claimed) if claimed is not None else None
        if claimed_dict is None:
            return email_did_work

        task_id = claimed_dict["id"]
        org_id = claimed_dict["organization_id"]
        if scoped_org_id is not None and UUID(str(org_id)) != scoped_org_id:
            raise RuntimeError(
                f"Worker scope violation: claimed task {task_id} org {org_id} "
                f"does not match scoped organization {scoped_org_id}."
            )
    created_by = claimed_dict["created_by"]
    raw_task_type = str(claimed_dict.get("type") or "")
    attempt = int(claimed_dict.get("attempt_count", 1))
    max_attempts = int(claimed_dict.get("max_attempts", 3))
    fencing_token = int(claimed_dict.get("lease_fencing_token", 0))

    if not is_supported_task_type(raw_task_type):
        rejection_msg = sanitize_text(
            format_unsupported_task_type_message(raw_task_type),
            settings=cfg_app,
        )
        with suppress(StaleTaskLeaseError):
            async with session_factory() as rej_session, rej_session.begin():
                await update_task_progress(
                    rej_session,
                    organization_id=org_id,
                    task_id=task_id,
                    status=TaskStatus.failed,
                    expected_worker_id=cfg_worker.worker_id,
                    expected_fencing_token=fencing_token,
                    error_code="UNSUPPORTED_WORKFLOW_DOMAIN",
                    error_message=rejection_msg,
                    clear_lock=True,
                )
                await record_task_event(
                    rej_session,
                    organization_id=org_id,
                    task_id=task_id,
                    event_type=EventType.task_failed,
                    event_subtype="task.failed",
                    data={
                        "error_code": "UNSUPPORTED_WORKFLOW_DOMAIN",
                        "error_message": rejection_msg,
                        "task_type": raw_task_type,
                    },
                )
                await record_runtime_audit_event(
                    rej_session,
                    organization_id=org_id,
                    task_id=task_id,
                    actor_user_id=None,
                    actor_role="system",
                    event_type="worker.unsupported_task_rejected",
                    entity_type="task",
                    entity_id=task_id,
                    details={
                        "worker_id": cfg_worker.worker_id,
                        "task_type": raw_task_type,
                        "error_code": "UNSUPPORTED_WORKFLOW_DOMAIN",
                    },
                )
        return True

    task_type = TaskType(raw_task_type)
    message = claimed_dict.get("message")
    doc_ids = [d if hasattr(d, "hex") else d for d in (claimed_dict.get("document_ids") or [])]

    parsed_doc_ids = [d if isinstance(d, UUID) else UUID(str(d)) for d in doc_ids]

    stop_heartbeat = asyncio.Event()
    cancel_reason: str | None = None
    exec_task_coro = asyncio.create_task(
        execute_task(
            task_id=task_id,
            organization_id=org_id,
            user_id=created_by,
            task_type=task_type,
            message=message,
            document_ids=parsed_doc_ids,
            worker_id=cfg_worker.worker_id,
            lease_fencing_token=fencing_token,
            session_factory=session_factory,
            settings=cfg_app,
            storage_client=storage_client,
            model_client=model_client,
            extractor=extractor,
            fault_injector=fault_injector,
            stop_event=stop_event,
        )
    )

    async def _heartbeat_loop() -> None:
        nonlocal cancel_reason
        last_healthy_at = time.monotonic()
        sleep_seconds = cfg_worker.heartbeat_interval_seconds
        while not stop_heartbeat.is_set():
            if stop_event is not None and stop_event.is_set():
                cancel_reason = "worker_shutdown"
                exec_task_coro.cancel()
                break
            wait_tasks = [asyncio.create_task(stop_heartbeat.wait())]
            if stop_event is not None:
                wait_tasks.append(asyncio.create_task(stop_event.wait()))
            done, pending = await asyncio.wait(
                wait_tasks,
                timeout=sleep_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if stop_heartbeat.is_set():
                break
            if stop_event is not None and stop_event.is_set():
                cancel_reason = "worker_shutdown"
                exec_task_coro.cancel()
                break
            if exec_task_coro.done():
                break
            try:
                async with session_factory() as hb_session, hb_session.begin():
                    held, cancel_req = await heartbeat_task_lease(
                        hb_session,
                        organization_id=org_id,
                        task_id=task_id,
                        worker_id=cfg_worker.worker_id,
                        fencing_token=fencing_token,
                        lease_seconds=cfg_worker.lease_seconds,
                    )
            except (
                BadGatewayError,
                TimeoutError,
                OperationalError,
                PostgresError,
                OSError,
            ) as hb_exc:
                elapsed_without_hb = time.monotonic() - last_healthy_at
                safe_hb_err = sanitize_text(
                    redact_secrets(str(hb_exc), collect_redaction_secrets(cfg_app)),
                    settings=cfg_app,
                )
                logger.warning(
                    "Heartbeat renewal transient failure for task %s (elapsed=%.2fs/%.2fs): %s",
                    task_id,
                    elapsed_without_hb,
                    cfg_worker.lease_seconds,
                    safe_hb_err,
                )
                if elapsed_without_hb >= cfg_worker.lease_seconds * 0.9:
                    cancel_reason = "lease_lost"
                    exec_task_coro.cancel()
                    break
                sleep_seconds = min(
                    cfg_worker.heartbeat_interval_seconds,
                    max(0.05, cfg_worker.lease_seconds / 4.0),
                )
                continue
            except Exception as hb_exc:
                safe_hb_err = sanitize_text(
                    redact_secrets(str(hb_exc), collect_redaction_secrets(cfg_app)),
                    settings=cfg_app,
                )
                logger.error(
                    "Heartbeat loop aborted for task %s due to unexpected error: %s",
                    task_id,
                    safe_hb_err,
                )
                cancel_reason = "lease_lost"
                exec_task_coro.cancel()
                break
            last_healthy_at = time.monotonic()
            sleep_seconds = cfg_worker.heartbeat_interval_seconds
            if not held:
                cancel_reason = "lease_lost"
                exec_task_coro.cancel()
                break
            if cancel_req:
                cancel_reason = "task_cancelled"
                exec_task_coro.cancel()
                break

    hb_task = asyncio.create_task(_heartbeat_loop())
    try:
        await exec_task_coro
    except StaleTaskLeaseError:
        return True
    except asyncio.CancelledError:
        if cancel_reason == "lease_lost":
            return True
        if cancel_reason == "worker_shutdown" or (
            stop_event is not None and stop_event.is_set() and cancel_reason is None
        ):
            with suppress(StaleTaskLeaseError):
                async with session_factory() as ss, ss.begin():
                    await release_task_lease_on_shutdown(
                        ss,
                        organization_id=org_id,
                        task_id=task_id,
                        expected_worker_id=cfg_worker.worker_id,
                        expected_fencing_token=fencing_token,
                    )
            return True
        with suppress(StaleTaskLeaseError):
            async with session_factory() as cs, cs.begin():
                await update_task_progress(
                    cs,
                    organization_id=org_id,
                    task_id=task_id,
                    status=TaskStatus.cancelled,
                    expected_worker_id=cfg_worker.worker_id,
                    expected_fencing_token=fencing_token,
                    clear_lock=True,
                )
                await record_task_event(
                    cs,
                    organization_id=org_id,
                    task_id=task_id,
                    event_type=EventType.task_status,
                    event_subtype="task.cancelled",
                    data={"task_id": str(task_id), "status": TaskStatus.cancelled.value},
                )
    except (BadGatewayError, TimeoutError, OperationalError) as exc:
        safe_msg = sanitize_text(str(exc), settings=cfg_app)
        with suppress(StaleTaskLeaseError):
            async with session_factory() as rs, rs.begin():
                if attempt < max_attempts:
                    delay = min(
                        cfg_worker.retry_max_seconds,
                        cfg_worker.retry_base_seconds * (2 ** max(0, attempt - 1)),
                    )
                    next_at = utcnow() + timedelta(seconds=delay)
                    await update_task_progress(
                        rs,
                        organization_id=org_id,
                        task_id=task_id,
                        status=TaskStatus.queued,
                        expected_worker_id=cfg_worker.worker_id,
                        expected_fencing_token=fencing_token,
                        error_code="TRANSIENT_RETRY",
                        error_message=safe_msg,
                        clear_lock=True,
                        next_run_at=next_at,
                    )
                    await record_task_event(
                        rs,
                        organization_id=org_id,
                        task_id=task_id,
                        event_type=EventType.task_status,
                        event_subtype="task.retrying",
                        data={
                            "task_id": str(task_id),
                            "attempt": attempt,
                            "retry_in_seconds": delay,
                            "error_message": safe_msg,
                        },
                    )
                else:
                    await update_task_progress(
                        rs,
                        organization_id=org_id,
                        task_id=task_id,
                        status=TaskStatus.failed,
                        expected_worker_id=cfg_worker.worker_id,
                        expected_fencing_token=fencing_token,
                        error_code="WORKER_RETRIES_EXHAUSTED",
                        error_message=safe_msg,
                        clear_lock=True,
                    )
                    await record_task_event(
                        rs,
                        organization_id=org_id,
                        task_id=task_id,
                        event_type=EventType.task_failed,
                        event_subtype="task.failed",
                        data={
                            "error_code": "WORKER_RETRIES_EXHAUSTED",
                            "error_message": safe_msg,
                        },
                    )
    except Exception as exc:
        safe_msg = sanitize_text(f"{exc.__class__.__name__}: {exc}", settings=cfg_app)
        with suppress(StaleTaskLeaseError):
            async with session_factory() as fs, fs.begin():
                await update_task_progress(
                    fs,
                    organization_id=org_id,
                    task_id=task_id,
                    status=TaskStatus.failed,
                    expected_worker_id=cfg_worker.worker_id,
                    expected_fencing_token=fencing_token,
                    error_code="WORKER_EXECUTION_ERROR",
                    error_message=safe_msg,
                    clear_lock=True,
                )
                await record_task_event(
                    fs,
                    organization_id=org_id,
                    task_id=task_id,
                    event_type=EventType.task_failed,
                    event_subtype="task.failed",
                    data={"error_code": "WORKER_EXECUTION_ERROR", "error_message": safe_msg},
                )
                await record_runtime_audit_event(
                    fs,
                    organization_id=org_id,
                    task_id=task_id,
                    actor_user_id=None,
                    actor_role="system",
                    event_type="worker.task_failed",
                    entity_type="task",
                    entity_id=task_id,
                    details={"worker_id": cfg_worker.worker_id, "error": safe_msg},
                )
    finally:
        stop_heartbeat.set()
        hb_task.cancel()
        await asyncio.gather(hb_task, return_exceptions=True)
    return True


async def _wait_for_stop(stop_event: asyncio.Event, timeout: float) -> None:
    """Sleep up to timeout seconds unless stop_event is signaled."""
    with suppress(TimeoutError):
        await asyncio.wait_for(stop_event.wait(), timeout=timeout)


async def run_worker_loop(
    session_factory: Callable[[], Any],
    *,
    stop_event: asyncio.Event,
    config: WorkerConfig | None = None,
    settings: Settings | None = None,
    storage_client: Any = None,
    model_client: Any = None,
    extractor: Any = None,
    email_provider: Any = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Continuously poll for queued/stale-lease tasks until stop_event is set."""
    cfg_worker = config or WorkerConfig()
    cfg_app = settings or get_settings()
    resolve_worker_organization_scope(cfg_worker, cfg_app)
    consecutive_errors = 0
    last_maintenance_at: float | None = None

    while not stop_event.is_set():
        iter_started_at = clock()
        should_run_maintenance = (
            last_maintenance_at is None
            or (iter_started_at - last_maintenance_at) >= cfg_worker.maintenance_interval_seconds
        )
        try:
            did_work = await run_worker_once(
                session_factory,
                config=cfg_worker,
                settings=cfg_app,
                storage_client=storage_client,
                model_client=model_client,
                extractor=extractor,
                email_provider=email_provider,
                stop_event=stop_event,
                run_maintenance=should_run_maintenance,
            )
            if should_run_maintenance:
                last_maintenance_at = iter_started_at
            consecutive_errors = 0
        except asyncio.CancelledError:
            raise
        except (OperationalError, SQLAlchemyError, PostgresError, TimeoutError, OSError) as exc:
            consecutive_errors += 1
            safe_detail = redact_secrets(
                f"{exc.__class__.__name__}: {exc}",
                collect_redaction_secrets(cfg_app),
            )[:300]
            logger.warning(
                "Worker polling iteration encountered transient DB/IO failure "
                "(worker_id=%s consecutive_errors=%d): %s",
                cfg_worker.worker_id,
                consecutive_errors,
                safe_detail,
            )
            backoff = min(
                cfg_worker.retry_max_seconds,
                cfg_worker.retry_base_seconds * (2 ** min(6, consecutive_errors - 1)),
            )
            await _wait_for_stop(stop_event, backoff)
            continue

        if not did_work:
            await _wait_for_stop(stop_event, cfg_worker.poll_interval_seconds)
