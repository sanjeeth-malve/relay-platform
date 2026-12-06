"""PostgreSQL and SQLite repositories for tasks, task_events, and workflow checkpoints."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.core.events import sanitize_event_data, sanitize_text
from backend.db.documents import documents_table, verify_active_client_and_uploader
from backend.db.runtime.tables import (
    acquire_runtime_advisory_lock,
    compute_payload_sha256,
    ensure_utc,
    is_postgresql_session,
    task_documents_table,
    task_events_table,
    tasks_table,
    utcnow,
    workflow_checkpoints_table,
)
from backend.db.runtime.tools import record_runtime_audit_event
from backend.schemas.shared.enums import (
    EventType,
    Role,
    TaskStatus,
    TaskType,
    format_unsupported_task_type_message,
    is_supported_task_type,
)
from backend.schemas.shared.tasks import TaskCreate, TaskEvent, TaskOut


class StaleTaskLeaseError(ConflictError):
    """Raised when a stale or evicted worker attempts to mutate a leased or terminal task."""


_ALLOWED_TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.queued: frozenset(
        {
            TaskStatus.queued,
            TaskStatus.planning,
            TaskStatus.running,
            TaskStatus.waiting_approval,
            TaskStatus.waiting_input,
            TaskStatus.failed,
            TaskStatus.cancelled,
        }
    ),
    TaskStatus.planning: frozenset(
        {
            TaskStatus.planning,
            TaskStatus.running,
            TaskStatus.queued,
            TaskStatus.waiting_approval,
            TaskStatus.waiting_input,
            TaskStatus.verifying,
            TaskStatus.failed,
            TaskStatus.cancelled,
        }
    ),
    TaskStatus.running: frozenset(
        {
            TaskStatus.running,
            TaskStatus.queued,
            TaskStatus.waiting_approval,
            TaskStatus.waiting_input,
            TaskStatus.verifying,
            TaskStatus.completed,
            TaskStatus.failed,
            TaskStatus.cancelled,
        }
    ),
    TaskStatus.waiting_input: frozenset(
        {
            TaskStatus.waiting_input,
            TaskStatus.queued,
            TaskStatus.failed,
            TaskStatus.cancelled,
        }
    ),
    TaskStatus.waiting_approval: frozenset(
        {
            TaskStatus.waiting_approval,
            TaskStatus.queued,
            TaskStatus.failed,
            TaskStatus.cancelled,
        }
    ),
    TaskStatus.verifying: frozenset(
        {
            TaskStatus.verifying,
            TaskStatus.queued,
            TaskStatus.waiting_approval,
            TaskStatus.completed,
            TaskStatus.failed,
            TaskStatus.cancelled,
        }
    ),
    TaskStatus.completed: frozenset(),
    TaskStatus.failed: frozenset(),
    TaskStatus.cancelled: frozenset(),
}

TERMINAL_TASK_STATUSES: frozenset[str] = frozenset(
    {
        TaskStatus.completed.value,
        TaskStatus.failed.value,
        TaskStatus.cancelled.value,
    }
)
ACTIVE_WORKER_STATUSES: frozenset[str] = frozenset(
    {
        TaskStatus.planning.value,
        TaskStatus.running.value,
        TaskStatus.verifying.value,
    }
)
_PERIOD_IN_MSG_RE = re.compile(r"\b(20\d{2}-(?:0[1-9]|1[0-2]))\b")


def extract_target_period_from_message(message: str | None) -> str | None:
    if not message:
        return None
    m = _PERIOD_IN_MSG_RE.search(message)
    return m.group(1) if m else None


def compute_task_request_fingerprint(payload: TaskCreate) -> str:
    return compute_payload_sha256(
        {
            "type": payload.type.value,
            "message": payload.message,
            "document_ids": [str(doc_id) for doc_id in payload.document_ids],
        }
    )


def row_to_task_out(row: Mapping[str, Any]) -> TaskOut:
    raw_doc_ids = row.get("document_ids") or []
    return TaskOut(
        id=row["id"],
        organization_id=row["organization_id"],
        type=TaskType(row["type"]),
        status=TaskStatus(row["status"]),
        message=row.get("message"),
        document_ids=[UUID(str(d)) for d in raw_doc_ids],
        idempotency_key=row["idempotency_key"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def row_to_task_detail(row: Mapping[str, Any]) -> dict[str, Any]:
    out = row_to_task_out(row).model_dump(mode="json")
    out.update(
        {
            "created_by": str(row["created_by"]) if row.get("created_by") else None,
            "target_period": row.get("target_period"),
            "plan": row.get("plan"),
            "summary_output": row.get("summary_output"),
            "error_code": row.get("error_code"),
            "error_message": row.get("error_message"),
            "attempt_count": int(row.get("attempt_count", 0)),
            "lease_fencing_token": int(row.get("lease_fencing_token", 0)),
            "max_attempts": int(row.get("max_attempts", 3)),
            "cancel_requested": bool(row.get("cancel_requested", False)),
            "started_at": ensure_utc(row.get("started_at")),
            "completed_at": ensure_utc(row.get("completed_at")),
        }
    )
    return out


def row_to_task_event(row: Mapping[str, Any]) -> TaskEvent:
    data = dict(row.get("data") or {})
    if "event_subtype" not in data and row.get("event_subtype"):
        data["event_subtype"] = row["event_subtype"]
    return TaskEvent(
        id=int(row["id"]),
        task_id=row["task_id"],
        type=EventType(row["type"]),
        data=data,
        created_at=ensure_utc(row["created_at"]) or utcnow(),
    )


async def record_task_event(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    event_type: EventType,
    event_subtype: str,
    data: dict[str, Any] | None = None,
    secrets: list[str] | None = None,
) -> TaskEvent:
    """Append a strictly ordered, sanitized TaskEvent for SSE replay and audit."""
    await acquire_runtime_advisory_lock(
        session,
        namespace="task_events",
        scope_key=str(task_id),
    )
    next_seq = int(
        (
            await session.execute(
                sa.select(sa.func.coalesce(sa.func.max(task_events_table.c.task_seq), 0) + 1).where(
                    task_events_table.c.task_id == task_id
                )
            )
        ).scalar_one()
    )
    raw_payload = dict(data or {})
    raw_payload.setdefault("event_subtype", event_subtype)
    cleaned_data = sanitize_event_data(raw_payload, extra_secrets=secrets or ())
    now = utcnow()
    row = (
        (
            await session.execute(
                sa.insert(task_events_table)
                .values(
                    organization_id=organization_id,
                    task_id=task_id,
                    task_seq=next_seq,
                    type=event_type.value,
                    event_subtype=event_subtype,
                    data=cleaned_data,
                    created_at=now,
                )
                .returning(task_events_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_task_event(row)


async def list_task_events(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    after_event_id: int = 0,
    limit: int = 500,
) -> list[TaskEvent]:
    rows = (
        (
            await session.execute(
                sa.select(task_events_table)
                .where(
                    task_events_table.c.organization_id == organization_id,
                    task_events_table.c.task_id == task_id,
                    task_events_table.c.id > max(0, after_event_id),
                )
                .order_by(task_events_table.c.id.asc())
                .limit(min(max(limit, 1), 1000))
            )
        )
        .mappings()
        .all()
    )
    return [row_to_task_event(r) for r in rows]


async def create_or_get_task(
    session: AsyncSession,
    *,
    organization_id: UUID,
    created_by: UUID,
    actor_role: Role,
    payload: TaskCreate,
    secrets: list[str] | None = None,
) -> tuple[TaskOut, bool]:
    """Create a queued task idempotently with strict org/document validation."""
    raw_type = str(getattr(payload.type, "value", payload.type))
    if not is_supported_task_type(raw_type):
        raise BadRequestError(format_unsupported_task_type_message(raw_type))

    await verify_active_client_and_uploader(
        session,
        organization_id=organization_id,
        uploader_user_id=created_by,
        uploader_role=actor_role,
    )

    unique_doc_ids = list(dict.fromkeys(payload.document_ids))
    if unique_doc_ids:
        found_docs = (
            (
                await session.execute(
                    sa.select(documents_table.c.id).where(
                        documents_table.c.organization_id == organization_id,
                        documents_table.c.id.in_(unique_doc_ids),
                    )
                )
            )
            .scalars()
            .all()
        )
        found_set = set(found_docs)
        missing = [str(d) for d in unique_doc_ids if d not in found_set]
        if missing:
            raise NotFoundError(
                f"One or more document_ids were not found in organization {organization_id}."
            )

    fingerprint = compute_task_request_fingerprint(payload)
    await acquire_runtime_advisory_lock(
        session,
        namespace="task_create",
        scope_key=f"{organization_id}:{payload.idempotency_key}",
    )

    existing = (
        (
            await session.execute(
                sa.select(tasks_table).where(
                    tasks_table.c.organization_id == organization_id,
                    tasks_table.c.idempotency_key == payload.idempotency_key,
                )
            )
        )
        .mappings()
        .first()
    )
    if existing is not None:
        if existing["request_fingerprint"] != fingerprint:
            raise ConflictError(
                f"idempotency_key '{payload.idempotency_key}' was already used with a "
                "different task payload."
            )
        return row_to_task_out(existing), False

    now = utcnow()
    task_id = uuid4()
    target_period = extract_target_period_from_message(payload.message)
    cleaned_msg = (
        sanitize_text(payload.message, extra_secrets=secrets or ()) if payload.message else None
    )
    try:
        row = (
            (
                await session.execute(
                    sa.insert(tasks_table)
                    .values(
                        id=task_id,
                        organization_id=organization_id,
                        created_by=created_by,
                        type=payload.type.value,
                        status=TaskStatus.queued.value,
                        message=cleaned_msg,
                        document_ids=[str(d) for d in payload.document_ids],
                        idempotency_key=payload.idempotency_key,
                        request_fingerprint=fingerprint,
                        target_period=target_period,
                        plan=None,
                        summary_output=None,
                        error_code=None,
                        error_message=None,
                        attempt_count=0,
                        max_attempts=3,
                        interruption_count=0,
                        max_interruptions=5,
                        next_run_at=now,
                        locked_by=None,
                        locked_at=None,
                        lease_expires_at=None,
                        lease_fencing_token=0,
                        cancel_requested=False,
                        cancelled_by=None,
                        cancelled_at=None,
                        started_at=None,
                        completed_at=None,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(tasks_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        existing_race = (
            (
                await session.execute(
                    sa.select(tasks_table).where(
                        tasks_table.c.organization_id == organization_id,
                        tasks_table.c.idempotency_key == payload.idempotency_key,
                    )
                )
            )
            .mappings()
            .first()
        )
        if existing_race is not None:
            if existing_race["request_fingerprint"] != fingerprint:
                raise ConflictError(
                    f"idempotency_key '{payload.idempotency_key}' was already used with a "
                    "different task payload."
                ) from exc
            return row_to_task_out(existing_race), False
        raise

    if unique_doc_ids:
        await session.execute(
            sa.insert(task_documents_table).values(
                [
                    {
                        "id": uuid4(),
                        "organization_id": organization_id,
                        "task_id": task_id,
                        "document_id": doc_id,
                        "position": idx,
                        "created_at": now,
                    }
                    for idx, doc_id in enumerate(unique_doc_ids)
                ]
            )
        )

    await record_task_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        event_type=EventType.task_status,
        event_subtype="task.created",
        data={
            "task_id": str(task_id),
            "status": TaskStatus.queued.value,
            "type": payload.type.value,
        },
        secrets=secrets,
    )
    await record_task_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        event_type=EventType.task_status,
        event_subtype="task.queued",
        data={"task_id": str(task_id), "status": TaskStatus.queued.value},
        secrets=secrets,
    )
    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        actor_user_id=created_by,
        actor_role=actor_role.value,
        event_type="task.created",
        entity_type="task",
        entity_id=task_id,
        details={"type": payload.type.value, "document_count": len(unique_doc_ids)},
        secrets=secrets,
    )
    return row_to_task_out(row), True


async def get_task_row(
    session: AsyncSession,
    *,
    task_id: UUID,
    organization_id: UUID | None = None,
) -> Mapping[str, Any] | None:
    clauses = [tasks_table.c.id == task_id]
    if organization_id is not None:
        clauses.append(tasks_table.c.organization_id == organization_id)
    return (await session.execute(sa.select(tasks_table).where(*clauses))).mappings().first()


async def list_tasks(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_type: TaskType | None = None,
    status: TaskStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[TaskOut], int]:
    clauses: list[Any] = [tasks_table.c.organization_id == organization_id]
    if task_type is not None:
        clauses.append(tasks_table.c.type == task_type.value)
    if status is not None:
        clauses.append(tasks_table.c.status == status.value)

    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(tasks_table).where(*clauses)
            )
        ).scalar_one()
    )
    rows = (
        (
            await session.execute(
                sa.select(tasks_table)
                .where(*clauses)
                .order_by(tasks_table.c.created_at.desc(), tasks_table.c.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .mappings()
        .all()
    )
    return [row_to_task_out(r) for r in rows], total


async def cancel_task(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    task_id: UUID,
    actor_user_id: UUID,
    actor_role: Role,
) -> TaskOut:
    """Cancel a queued/paused task immediately or signal cooperative cancel on an active lease."""
    from backend.db.runtime.reviews import cancel_reviews_for_task

    now = utcnow()
    scope_clauses: list[Any] = [tasks_table.c.id == task_id]
    if organization_id is not None:
        scope_clauses.append(tasks_table.c.organization_id == organization_id)
    scope_row = (
        (await session.execute(sa.select(tasks_table.c.organization_id).where(*scope_clauses)))
        .mappings()
        .first()
    )
    if scope_row is None:
        raise NotFoundError(f"Task {task_id} was not found.")
    target_org_id: UUID = scope_row["organization_id"]

    # Acquire review_items org lock BEFORE locking tasks(id) so cancel_task cannot ABBA-deadlock
    # with review approval/claim/reject/change paths that lock review_items -> tasks.
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(target_org_id)
    )

    row = (
        (
            await session.execute(
                sa.select(tasks_table)
                .where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == target_org_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Task {task_id} was not found.")
    if row["status"] in TERMINAL_TASK_STATUSES or bool(row["cancel_requested"]):
        raise ConflictError(
            f"Task {task_id} is already in terminal or cancelling state ({row['status']})."
        )

    lease_exp = ensure_utc(row.get("lease_expires_at"))
    actively_locked = (
        row["status"] in ACTIVE_WORKER_STATUSES
        and row.get("locked_by") is not None
        and lease_exp is not None
        and lease_exp > now
    )

    if actively_locked:
        updated = (
            (
                await session.execute(
                    sa.update(tasks_table)
                    .where(
                        tasks_table.c.id == task_id,
                        tasks_table.c.organization_id == target_org_id,
                    )
                    .values(
                        cancel_requested=True,
                        cancelled_by=actor_user_id,
                        cancelled_at=now,
                        updated_at=now,
                    )
                    .returning(tasks_table)
                )
            )
            .mappings()
            .one()
        )
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=task_id,
            event_type=EventType.task_status,
            event_subtype="task.cancel_requested",
            data={"task_id": str(task_id), "status": updated["status"], "cancel_requested": True},
        )
    else:
        updated = (
            (
                await session.execute(
                    sa.update(tasks_table)
                    .where(
                        tasks_table.c.id == task_id,
                        tasks_table.c.organization_id == target_org_id,
                    )
                    .values(
                        status=TaskStatus.cancelled.value,
                        cancel_requested=True,
                        cancelled_by=actor_user_id,
                        cancelled_at=now,
                        completed_at=now,
                        locked_by=None,
                        locked_at=None,
                        lease_expires_at=None,
                        lease_fencing_token=int(row.get("lease_fencing_token", 0)) + 1,
                        updated_at=now,
                    )
                    .returning(tasks_table)
                )
            )
            .mappings()
            .one()
        )
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=task_id,
            event_type=EventType.task_status,
            event_subtype="task.cancelled",
            data={"task_id": str(task_id), "status": TaskStatus.cancelled.value},
        )

    await cancel_reviews_for_task(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role.value,
    )

    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role.value,
        event_type="task.cancelled" if not actively_locked else "task.cancel_requested",
        entity_type="task",
        entity_id=task_id,
        details={"previous_status": row["status"], "actively_locked": actively_locked},
    )
    return row_to_task_out(updated)


async def claim_next_task(
    session: AsyncSession,
    *,
    worker_id: str,
    lease_seconds: float = 120.0,
    now: datetime | None = None,
    organization_id: UUID | None = None,
) -> Mapping[str, Any] | None:
    """Claim one runnable or lease-expired task safely via FOR UPDATE SKIP LOCKED."""
    ts = ensure_utc(now) or utcnow()
    lease_until = ts + timedelta(seconds=lease_seconds)

    eligible_clause = sa.or_(
        sa.and_(
            tasks_table.c.status == TaskStatus.queued.value,
            tasks_table.c.next_run_at <= ts,
            sa.or_(
                tasks_table.c.locked_by.is_(None),
                tasks_table.c.lease_expires_at.is_(None),
                tasks_table.c.lease_expires_at <= ts,
            ),
        ),
        sa.and_(
            tasks_table.c.status.in_(tuple(ACTIVE_WORKER_STATUSES)),
            tasks_table.c.lease_expires_at.is_not(None),
            tasks_table.c.lease_expires_at <= ts,
        ),
    )

    where_clauses: list[Any] = [
        eligible_clause,
        tasks_table.c.cancel_requested.is_(False),
        tasks_table.c.attempt_count < tasks_table.c.max_attempts,
        tasks_table.c.interruption_count < tasks_table.c.max_interruptions,
    ]
    if organization_id is not None:
        where_clauses.append(tasks_table.c.organization_id == organization_id)

    stmt = (
        sa.select(tasks_table)
        .where(*where_clauses)
        .order_by(tasks_table.c.created_at.asc(), tasks_table.c.id.asc())
        .limit(1)
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update(skip_locked=True)

    candidate = (await session.execute(stmt)).mappings().first()
    if candidate is None:
        return None

    current_token = int(candidate.get("lease_fencing_token", 0))
    next_token = current_token + 1
    is_queued_claim = candidate["status"] == TaskStatus.queued.value
    new_status = TaskStatus.planning.value if is_queued_claim else candidate["status"]
    next_attempt_count = (
        int(candidate["attempt_count"]) + 1 if is_queued_claim else int(candidate["attempt_count"])
    )
    next_interruption_count = (
        int(candidate.get("interruption_count", 0))
        if is_queued_claim
        else int(candidate.get("interruption_count", 0)) + 1
    )
    update_clauses: list[Any] = [
        tasks_table.c.id == candidate["id"],
        tasks_table.c.status == candidate["status"],
        tasks_table.c.lease_fencing_token == current_token,
        tasks_table.c.cancel_requested.is_(False),
    ]
    if organization_id is not None:
        update_clauses.append(tasks_table.c.organization_id == organization_id)

    updated = (
        (
            await session.execute(
                sa.update(tasks_table)
                .where(*update_clauses)
                .values(
                    status=new_status,
                    attempt_count=next_attempt_count,
                    interruption_count=next_interruption_count,
                    locked_by=worker_id,
                    locked_at=ts,
                    lease_expires_at=lease_until,
                    lease_fencing_token=next_token,
                    started_at=candidate.get("started_at") or ts,
                    updated_at=ts,
                )
                .returning(tasks_table)
            )
        )
        .mappings()
        .first()
    )
    if updated is None:
        return None

    await record_task_event(
        session,
        organization_id=updated["organization_id"],
        task_id=updated["id"],
        event_type=EventType.task_status,
        event_subtype="task.started",
        data={
            "task_id": str(updated["id"]),
            "status": updated["status"],
            "worker_id": worker_id,
            "attempt": int(updated["attempt_count"]),
            "fencing_token": int(updated["lease_fencing_token"]),
        },
    )
    return updated


async def reconcile_expired_task_leases(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    limit: int = 20,
    organization_id: UUID | None = None,
) -> int:
    """Resolve lease-expired active tasks that cannot be reclaimed by claim_next_task."""
    ts = ensure_utc(now) or utcnow()
    orphaned_clause = sa.and_(
        tasks_table.c.status.in_(tuple(ACTIVE_WORKER_STATUSES)),
        tasks_table.c.lease_expires_at.is_not(None),
        tasks_table.c.lease_expires_at <= ts,
        sa.or_(
            tasks_table.c.cancel_requested.is_(True),
            tasks_table.c.attempt_count >= tasks_table.c.max_attempts,
            tasks_table.c.interruption_count >= tasks_table.c.max_interruptions,
        ),
    )
    where_clauses: list[Any] = [orphaned_clause]
    if organization_id is not None:
        where_clauses.append(tasks_table.c.organization_id == organization_id)

    stmt = (
        sa.select(tasks_table)
        .where(*where_clauses)
        .order_by(tasks_table.c.lease_expires_at.asc(), tasks_table.c.id.asc())
        .limit(limit)
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update(skip_locked=True)

    candidates = (await session.execute(stmt)).mappings().all()
    resolved = 0
    for row in candidates:
        cur_token = int(row.get("lease_fencing_token", 0))
        is_cancel = bool(row.get("cancel_requested", False))
        interruption_exhausted = int(row.get("interruption_count", 0)) >= int(
            row.get("max_interruptions", 5)
        )
        target_status = TaskStatus.cancelled if is_cancel else TaskStatus.failed
        err_code = (
            None
            if is_cancel
            else (
                "WORKER_INTERRUPTION_LIMIT_EXCEEDED"
                if interruption_exhausted
                else "WORKER_LEASE_EXPIRED_MAX_ATTEMPTS"
            )
        )
        err_msg = (
            None
            if is_cancel
            else (
                "Worker interruption limit exceeded after repeated lease expirations."
                if interruption_exhausted
                else "Worker lease expired after reaching maximum retry attempts."
            )
        )
        update_clauses: list[Any] = [
            tasks_table.c.id == row["id"],
            tasks_table.c.status == row["status"],
            tasks_table.c.lease_fencing_token == cur_token,
        ]
        if organization_id is not None:
            update_clauses.append(tasks_table.c.organization_id == organization_id)
        updated = (
            (
                await session.execute(
                    sa.update(tasks_table)
                    .where(*update_clauses)
                    .values(
                        status=target_status.value,
                        error_code=err_code,
                        error_message=err_msg,
                        locked_by=None,
                        locked_at=None,
                        lease_expires_at=None,
                        lease_fencing_token=cur_token + 1,
                        completed_at=ts,
                        cancelled_at=ts if is_cancel else row.get("cancelled_at"),
                        updated_at=ts,
                    )
                    .returning(tasks_table)
                )
            )
            .mappings()
            .first()
        )
        if updated is None:
            continue
        resolved += 1
        await record_task_event(
            session,
            organization_id=updated["organization_id"],
            task_id=updated["id"],
            event_type=EventType.task_status if is_cancel else EventType.task_failed,
            event_subtype="task.cancelled" if is_cancel else "task.failed",
            data={
                "task_id": str(updated["id"]),
                "status": target_status.value,
                "reason": (
                    "lease_expired_cancel"
                    if is_cancel
                    else (
                        "lease_expired_max_interruptions"
                        if interruption_exhausted
                        else "lease_expired_max_attempts"
                    )
                ),
            },
        )
        await record_runtime_audit_event(
            session,
            organization_id=updated["organization_id"],
            task_id=updated["id"],
            actor_user_id=None,
            actor_role="system",
            event_type="worker.expired_lease_reconciled",
            entity_type="task",
            entity_id=updated["id"],
            details={"resolved_status": target_status.value},
        )
    return resolved


async def heartbeat_task_lease(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    worker_id: str,
    fencing_token: int | None = None,
    lease_seconds: float = 120.0,
) -> tuple[bool, bool]:
    """Extend worker lease in a short tx. Returns (lease_held, cancel_requested)."""
    now = utcnow()
    clauses: list[Any] = [
        tasks_table.c.id == task_id,
        tasks_table.c.organization_id == organization_id,
        tasks_table.c.locked_by == worker_id,
        tasks_table.c.status.in_(tuple(ACTIVE_WORKER_STATUSES)),
    ]
    if fencing_token is not None:
        clauses.append(tasks_table.c.lease_fencing_token == fencing_token)
    row = (
        (
            await session.execute(
                sa.update(tasks_table)
                .where(*clauses)
                .values(
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    updated_at=now,
                )
                .returning(tasks_table.c.cancel_requested)
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return False, True
    return True, bool(row["cancel_requested"])


async def release_task_lease_on_shutdown(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    expected_worker_id: str,
    expected_fencing_token: int,
    now: datetime | None = None,
) -> str:
    """Atomically release a task lease on worker shutdown without erasing cancel_requested."""
    ts = ensure_utc(now) or utcnow()
    sel = sa.select(tasks_table).where(
        tasks_table.c.id == task_id,
        tasks_table.c.organization_id == organization_id,
    )
    if is_postgresql_session(session):
        sel = sel.with_for_update()
    row = (await session.execute(sel)).mappings().first()
    if row is None:
        raise NotFoundError(f"Task {task_id} was not found in organization {organization_id}.")
    if (
        row["status"] not in ACTIVE_WORKER_STATUSES
        or row.get("locked_by") != expected_worker_id
        or int(row.get("lease_fencing_token", 0)) != expected_fencing_token
    ):
        raise StaleTaskLeaseError(
            f"Stale lease for task {task_id} (worker={expected_worker_id}, "
            f"token={expected_fencing_token})."
        )

    next_token = expected_fencing_token + 1
    if bool(row.get("cancel_requested", False)):
        updated = (
            (
                await session.execute(
                    sa.update(tasks_table)
                    .where(
                        tasks_table.c.id == task_id,
                        tasks_table.c.organization_id == organization_id,
                        tasks_table.c.locked_by == expected_worker_id,
                        tasks_table.c.lease_fencing_token == expected_fencing_token,
                        tasks_table.c.cancel_requested.is_(True),
                    )
                    .values(
                        status=TaskStatus.cancelled.value,
                        locked_by=None,
                        locked_at=None,
                        lease_expires_at=None,
                        lease_fencing_token=next_token,
                        cancelled_at=row.get("cancelled_at") or ts,
                        completed_at=ts,
                        updated_at=ts,
                    )
                    .returning(tasks_table)
                )
            )
            .mappings()
            .first()
        )
        if updated is None:
            raise StaleTaskLeaseError(f"Task {task_id} lease changed during shutdown cancellation.")
        await record_task_event(
            session,
            organization_id=organization_id,
            task_id=task_id,
            event_type=EventType.task_status,
            event_subtype="task.cancelled",
            data={"task_id": str(task_id), "status": TaskStatus.cancelled.value},
        )
        return "cancelled"

    next_interruption = int(row.get("interruption_count", 0)) + 1
    max_interr = int(row.get("max_interruptions", 5))
    if next_interruption >= max_interr:
        updated = (
            (
                await session.execute(
                    sa.update(tasks_table)
                    .where(
                        tasks_table.c.id == task_id,
                        tasks_table.c.organization_id == organization_id,
                        tasks_table.c.locked_by == expected_worker_id,
                        tasks_table.c.lease_fencing_token == expected_fencing_token,
                        tasks_table.c.cancel_requested.is_(False),
                    )
                    .values(
                        status=TaskStatus.failed.value,
                        interruption_count=next_interruption,
                        error_code="WORKER_INTERRUPTION_LIMIT_EXCEEDED",
                        error_message=(
                            "Worker interruption limit exceeded during graceful shutdown."
                        ),
                        locked_by=None,
                        locked_at=None,
                        lease_expires_at=None,
                        lease_fencing_token=next_token,
                        completed_at=ts,
                        updated_at=ts,
                    )
                    .returning(tasks_table)
                )
            )
            .mappings()
            .first()
        )
        if updated is None:
            raise StaleTaskLeaseError(f"Task {task_id} lease changed during shutdown release.")
        await record_task_event(
            session,
            organization_id=organization_id,
            task_id=task_id,
            event_type=EventType.task_failed,
            event_subtype="task.failed",
            data={
                "error_code": "WORKER_INTERRUPTION_LIMIT_EXCEEDED",
                "interruption_count": next_interruption,
            },
        )
        return "failed"

    restored_attempt = max(0, int(row.get("attempt_count", 1)) - 1)
    updated = (
        (
            await session.execute(
                sa.update(tasks_table)
                .where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == organization_id,
                    tasks_table.c.locked_by == expected_worker_id,
                    tasks_table.c.lease_fencing_token == expected_fencing_token,
                    tasks_table.c.cancel_requested.is_(False),
                )
                .values(
                    status=TaskStatus.queued.value,
                    attempt_count=restored_attempt,
                    interruption_count=next_interruption,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    next_run_at=ts,
                    lease_fencing_token=next_token,
                    updated_at=ts,
                )
                .returning(tasks_table)
            )
        )
        .mappings()
        .first()
    )
    if updated is None:
        raise StaleTaskLeaseError(f"Task {task_id} lease changed during shutdown release.")
    await record_task_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        event_type=EventType.task_status,
        event_subtype="task.interrupted",
        data={
            "task_id": str(task_id),
            "status": TaskStatus.queued.value,
            "interruption_count": next_interruption,
            "reason": "worker_shutdown",
        },
    )
    return "requeued"


async def claim_direct_task_lease(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    worker_id: str,
    lease_seconds: float = 120.0,
) -> int:
    """Bind a lease fencing token for direct/in-process unlocked queued execution."""
    now = utcnow()
    row = (
        (
            await session.execute(
                sa.select(tasks_table)
                .where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Task {task_id} was not found in organization {organization_id}.")
    if row["status"] in TERMINAL_TASK_STATUSES:
        raise StaleTaskLeaseError(f"Task {task_id} is already terminal ({row['status']}).")
    if row.get("locked_by") is not None:
        raise StaleTaskLeaseError(f"Task {task_id} is already leased by '{row['locked_by']}'.")
    cur_token = int(row.get("lease_fencing_token", 0))
    next_token = cur_token + 1
    next_status = (
        TaskStatus.planning.value if row["status"] == TaskStatus.queued.value else row["status"]
    )
    updated = (
        (
            await session.execute(
                sa.update(tasks_table)
                .where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == organization_id,
                    tasks_table.c.locked_by.is_(None),
                    tasks_table.c.lease_fencing_token == cur_token,
                )
                .values(
                    status=next_status,
                    locked_by=worker_id,
                    locked_at=now,
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    lease_fencing_token=next_token,
                    started_at=row.get("started_at") or now,
                    updated_at=now,
                )
                .returning(tasks_table.c.lease_fencing_token)
            )
        )
        .mappings()
        .first()
    )
    if updated is None:
        raise StaleTaskLeaseError(f"Lost claim race acquiring direct lease for task {task_id}.")
    return int(updated["lease_fencing_token"])


async def update_task_progress(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    status: TaskStatus,
    expected_worker_id: str | None = None,
    expected_fencing_token: int | None = None,
    plan: dict[str, Any] | None = None,
    summary_output: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    clear_lock: bool = False,
    next_run_at: datetime | None = None,
    secrets: list[str] | None = None,
) -> Mapping[str, Any]:
    """Enforce legal state transitions and monotonic worker lease fencing atomically."""
    current = (
        (
            await session.execute(
                sa.select(tasks_table)
                .where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if current is None:
        raise NotFoundError(f"Task {task_id} was not found.")

    current_status = TaskStatus(current["status"])
    if current_status.value in TERMINAL_TASK_STATUSES:
        raise StaleTaskLeaseError(
            f"Cannot update task {task_id} from terminal status '{current_status.value}' "
            f"to '{status.value}'."
        )
    if bool(current.get("cancel_requested")) and status != TaskStatus.cancelled:
        raise StaleTaskLeaseError(
            f"Cannot update task {task_id} to '{status.value}' after cancellation was requested."
        )

    cur_locked_by = current.get("locked_by")
    cur_token = int(current.get("lease_fencing_token", 0))

    if expected_worker_id is not None or expected_fencing_token is not None:
        if expected_worker_id is not None and cur_locked_by != expected_worker_id:
            raise StaleTaskLeaseError(
                f"Worker '{expected_worker_id}' lost lease on task {task_id} "
                f"(current owner: '{cur_locked_by}')."
            )
        if expected_fencing_token is not None and cur_token != expected_fencing_token:
            raise StaleTaskLeaseError(
                f"Stale fencing token {expected_fencing_token} for task {task_id} "
                f"(current token: {cur_token})."
            )
    elif cur_locked_by is not None:
        raise StaleTaskLeaseError(
            f"Task {task_id} is currently leased by '{cur_locked_by}'; "
            "expected_worker_id and expected_fencing_token are required."
        )

    if not is_valid_task_status_transition(current_status, status):
        raise ConflictError(
            f"Illegal task state transition from '{current_status.value}' to '{status.value}'."
        )

    now = utcnow()
    values: dict[str, Any] = {
        "status": status.value,
        "updated_at": now,
    }
    if plan is not None:
        values["plan"] = sanitize_event_data(plan, extra_secrets=secrets or ())
    if summary_output is not None:
        values["summary_output"] = sanitize_event_data(summary_output, extra_secrets=secrets or ())
    if error_code is not None:
        values["error_code"] = error_code
    if error_message is not None:
        values["error_message"] = sanitize_text(error_message, extra_secrets=secrets or ())[:500]
    if clear_lock or status in (
        TaskStatus.waiting_approval,
        TaskStatus.waiting_input,
        TaskStatus.completed,
        TaskStatus.failed,
        TaskStatus.cancelled,
        TaskStatus.queued,
    ):
        values["locked_by"] = None
        values["locked_at"] = None
        values["lease_expires_at"] = None
    if status in TERMINAL_TASK_STATUSES:
        values["completed_at"] = now
    if next_run_at is not None:
        values["next_run_at"] = ensure_utc(next_run_at)

    where_clauses: list[Any] = [
        tasks_table.c.id == task_id,
        tasks_table.c.organization_id == organization_id,
        tasks_table.c.status == current_status.value,
        tasks_table.c.lease_fencing_token == cur_token,
    ]
    if expected_worker_id is not None:
        where_clauses.append(tasks_table.c.locked_by == expected_worker_id)
    elif cur_locked_by is None:
        where_clauses.append(tasks_table.c.locked_by.is_(None))

    updated = (
        (
            await session.execute(
                sa.update(tasks_table).where(*where_clauses).values(**values).returning(tasks_table)
            )
        )
        .mappings()
        .first()
    )
    if updated is None:
        raise StaleTaskLeaseError(
            f"Concurrent update/reclaim prevented stale progress update on task {task_id}."
        )
    return updated


async def is_task_cancel_requested(
    session: AsyncSession, *, organization_id: UUID, task_id: UUID
) -> bool:
    row = (
        (
            await session.execute(
                sa.select(tasks_table.c.cancel_requested, tasks_table.c.status).where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return True
    return bool(row["cancel_requested"]) or row["status"] == TaskStatus.cancelled.value


async def save_workflow_checkpoint(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    workflow_name: str,
    step_index: int,
    node_name: str,
    state: dict[str, Any],
    status: str = "active",
    secrets: list[str] | None = None,
) -> UUID:
    """Persist an immutable step checkpoint for crash/restart resume."""
    now = utcnow()
    cleaned_state = sanitize_event_data(state, extra_secrets=secrets or ())
    state_hash = compute_payload_sha256(cleaned_state)
    existing = (
        (
            await session.execute(
                sa.select(workflow_checkpoints_table.c.id).where(
                    workflow_checkpoints_table.c.task_id == task_id,
                    workflow_checkpoints_table.c.step_index == step_index,
                )
            )
        )
        .mappings()
        .first()
    )
    if existing is not None:
        await session.execute(
            sa.update(workflow_checkpoints_table)
            .where(workflow_checkpoints_table.c.id == existing["id"])
            .values(
                node_name=node_name,
                state_json=cleaned_state,
                state_hash=state_hash,
                status=status,
                updated_at=now,
            )
        )
        return existing["id"]

    cp_id = uuid4()
    await session.execute(
        sa.insert(workflow_checkpoints_table).values(
            id=cp_id,
            organization_id=organization_id,
            task_id=task_id,
            workflow_name=workflow_name,
            step_index=step_index,
            node_name=node_name,
            state_json=cleaned_state,
            state_hash=state_hash,
            status=status,
            created_at=now,
            updated_at=now,
        )
    )
    return cp_id


async def get_latest_workflow_checkpoint(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
) -> Mapping[str, Any] | None:
    return (
        (
            await session.execute(
                sa.select(workflow_checkpoints_table)
                .where(
                    workflow_checkpoints_table.c.organization_id == organization_id,
                    workflow_checkpoints_table.c.task_id == task_id,
                )
                .order_by(workflow_checkpoints_table.c.step_index.desc())
                .limit(1)
            )
        )
        .mappings()
        .first()
    )


async def list_workflow_checkpoints(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                sa.select(workflow_checkpoints_table)
                .where(
                    workflow_checkpoints_table.c.organization_id == organization_id,
                    workflow_checkpoints_table.c.task_id == task_id,
                )
                .order_by(workflow_checkpoints_table.c.step_index.asc())
            )
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def is_valid_task_status_transition(current: TaskStatus, target: TaskStatus) -> bool:
    if current.value in TERMINAL_TASK_STATUSES:
        return False
    return target in _ALLOWED_TASK_TRANSITIONS[current]
