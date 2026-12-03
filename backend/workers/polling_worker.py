"""Distributed polling worker using PostgreSQL FOR UPDATE SKIP LOCKED & leases."""

from __future__ import annotations

import asyncio
import os
import socket
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy.exc import OperationalError

from backend.core.config import Settings, get_settings
from backend.core.errors import BadGatewayError, ForbiddenError
from backend.core.events import sanitize_text
from backend.db.runtime.reviews import expire_overdue_reviews
from backend.db.runtime.tables import utcnow
from backend.db.runtime.tasks import (
    StaleTaskLeaseError,
    claim_next_task,
    heartbeat_task_lease,
    record_task_event,
    update_task_progress,
)
from backend.db.runtime.tools import record_runtime_audit_event
from backend.schemas.shared.enums import EventType, TaskStatus, TaskType
from backend.workflows.execute_task import execute_task


@dataclass(frozen=True)
class WorkerConfig:
    worker_id: str = field(
        default_factory=lambda: f"worker-{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}"
    )
    poll_interval_seconds: float = 0.25
    lease_seconds: float = 120.0
    heartbeat_interval_seconds: float = 15.0
    retry_base_seconds: float = 1.0
    retry_max_seconds: float = 60.0


async def run_worker_once(
    session_factory: Callable[[], Any],
    *,
    config: WorkerConfig | None = None,
    settings: Settings | None = None,
    storage_client: Any = None,
    fault_injector: Callable[[str], None] | None = None,
) -> bool:
    """Claim at most one runnable/expired-lease task and execute with lease heartbeats."""
    cfg_worker = config or WorkerConfig()
    cfg_app = settings or get_settings()
    if cfg_app.AUTH_MODE == "prod":
        raise ForbiddenError(
            "Polling worker cannot execute in AUTH_MODE=prod until verified JWT auth lands."
        )

    async with session_factory() as sweep_session, sweep_session.begin():
        await expire_overdue_reviews(sweep_session)

    async with session_factory() as claim_session, claim_session.begin():
        claimed = await claim_next_task(
            claim_session,
            worker_id=cfg_worker.worker_id,
            lease_seconds=cfg_worker.lease_seconds,
        )
        claimed_dict = dict(claimed) if claimed is not None else None

    if claimed_dict is None:
        return False

    task_id = claimed_dict["id"]
    org_id = claimed_dict["organization_id"]
    created_by = claimed_dict["created_by"]
    task_type = TaskType(claimed_dict["type"])
    message = claimed_dict.get("message")
    doc_ids = [d if hasattr(d, "hex") else d for d in (claimed_dict.get("document_ids") or [])]
    from uuid import UUID

    parsed_doc_ids = [d if isinstance(d, UUID) else UUID(str(d)) for d in doc_ids]
    attempt = int(claimed_dict.get("attempt_count", 1))
    max_attempts = int(claimed_dict.get("max_attempts", 3))
    fencing_token = int(claimed_dict.get("lease_fencing_token", 0))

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
            fault_injector=fault_injector,
        )
    )

    async def _heartbeat_loop() -> None:
        nonlocal cancel_reason
        while not stop_heartbeat.is_set():
            try:
                await asyncio.wait_for(
                    stop_heartbeat.wait(), timeout=cfg_worker.heartbeat_interval_seconds
                )
                break
            except TimeoutError:
                pass
            if exec_task_coro.done():
                break
            async with session_factory() as hb_session, hb_session.begin():
                held, cancel_req = await heartbeat_task_lease(
                    hb_session,
                    organization_id=org_id,
                    task_id=task_id,
                    worker_id=cfg_worker.worker_id,
                    fencing_token=fencing_token,
                    lease_seconds=cfg_worker.lease_seconds,
                )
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


async def run_worker_loop(
    session_factory: Callable[[], Any],
    *,
    stop_event: asyncio.Event,
    config: WorkerConfig | None = None,
    settings: Settings | None = None,
    storage_client: Any = None,
) -> None:
    """Continuously poll for queued/stale-lease tasks until stop_event is set."""
    cfg_worker = config or WorkerConfig()
    while not stop_event.is_set():
        did_work = await run_worker_once(
            session_factory,
            config=cfg_worker,
            settings=settings,
            storage_client=storage_client,
        )
        if not did_work:
            with suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=cfg_worker.poll_interval_seconds)
