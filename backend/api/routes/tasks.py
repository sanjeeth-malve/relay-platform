"""Database-backed task creation, listing, cancellation, operational views, and SSE stream."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    AuthContext,
    RequestScopeInput,
    get_current_user,
    get_request_scope_input,
    resolve_scoped_organization_id,
    revalidate_actor_membership_in_tx,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)
from backend.db.runtime.tasks import (
    cancel_task as repo_cancel_task,
)
from backend.db.runtime.tasks import (
    create_or_get_task,
    get_task_row,
    list_task_events,
    row_to_task_out,
)
from backend.db.runtime.tasks import (
    list_tasks as repo_list_tasks,
)
from backend.db.runtime.tools import (
    list_agent_runs_for_task,
    list_simulated_actions_for_task,
    list_tool_executions_for_task,
)
from backend.db.session import get_db_manager, get_db_session
from backend.schemas.shared.enums import SupportedTaskType, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate, TaskEvent, TaskOut

router = APIRouter(prefix="/tasks", tags=["tasks"])
DEFAULT_SSE_POLL_INTERVAL_SECONDS = 0.5

_TERMINAL_OR_PAUSED_STATUSES: frozenset[str] = frozenset(
    {
        TaskStatus.waiting_input.value,
        TaskStatus.waiting_approval.value,
        TaskStatus.completed.value,
        TaskStatus.failed.value,
        TaskStatus.cancelled.value,
    }
)


class TaskDetailOut(TaskOut):
    """Backwards-compatible extension of TaskOut including plan & execution summary."""

    target_period: str | None = None
    plan: dict[str, Any] | None = None
    summary_output: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    attempt_count: int = 0
    cancel_requested: bool = False
    simulated_actions: list[dict[str, Any]] = Field(default_factory=list)


class TaskListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[TaskOut]
    total: int
    limit: int
    offset: int


class TaskAgentRunOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    organization_id: UUID
    task_id: UUID
    agent_name: str
    step_name: str | None = None
    status: str
    llm_mode: str
    model_id: str | None = None
    input_summary: dict[str, Any]
    output_result: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    confidence: float
    needs_review: bool
    started_at: datetime
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TaskToolExecutionOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    organization_id: UUID
    task_id: UUID | None = None
    agent_run_id: UUID | None = None
    actor_user_id: UUID | None = None
    actor_role: str | None = None
    agent_name: str | None = None
    tool_name: str
    risk_level: str
    idempotency_key: str | None = None
    args_hash: str | None = None
    status: str
    idempotent_replay: bool
    review_item_id: UUID | None = None
    args_sanitized: dict[str, Any]
    output_summary: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime
    completed_at: datetime | None = None
    created_at: datetime


async def _end_read_tx_cleanly(session: AsyncSession) -> None:
    if session.in_transaction():
        await session.rollback()


def _format_sse_event(event: TaskEvent) -> str:
    payload = event.model_dump_json()
    return f"id: {event.id}\nevent: {event.type.value}\ndata: {payload}\n\n"


@router.post(
    "",
    response_model=TaskOut,
    status_code=202,
    summary="Create a firm task (persisted in tasks queue, honors idempotency_key)",
)
async def create_task(
    payload: TaskCreate,
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> TaskOut:
    """Enqueue a task for the polling worker (never runs agents in BackgroundTasks)."""
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        action="create task",
        require_staff=False,
    )
    assert target_org is not None
    secrets = settings.secret_values()

    async def _do_create() -> TaskOut:
        await revalidate_actor_membership_in_tx(
            session,
            current_user=current_user,
            settings=scope.settings,
            organization_id=target_org,
            action="create task",
            require_staff=False,
        )
        task_out, _created = await create_or_get_task(
            session,
            organization_id=target_org,
            created_by=current_user.user_id,
            actor_role=current_user.role,
            payload=payload,
            secrets=secrets,
        )
        return task_out

    if session.in_transaction():
        return await _do_create()

    async with session.begin():
        return await _do_create()


@router.get(
    "",
    response_model=TaskListResponse,
    summary="List tasks for the authorized organization",
)
async def list_tasks(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    type: SupportedTaskType | None = Query(default=None),
    status: TaskStatus | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> TaskListResponse:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="list tasks",
        require_staff=False,
    )
    assert target_org is not None
    try:
        items, total = await repo_list_tasks(
            session,
            organization_id=target_org,
            task_type=TaskType(type.value) if type is not None else None,
            status=status,
            limit=limit,
            offset=offset,
        )
    finally:
        await _end_read_tx_cleanly(session)
    return TaskListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{task_id}",
    response_model=TaskDetailOut,
    summary="Get task details, current status, and summary output",
)
async def get_task(
    task_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> TaskDetailOut:
    scoped_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="get task details",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        row = await get_task_row(session, task_id=task_id, organization_id=scoped_org)
        if row is None:
            raise NotFoundError(f"Task {task_id} was not found.")
        sim_actions = await list_simulated_actions_for_task(
            session, organization_id=row["organization_id"], task_id=task_id
        )
    finally:
        await _end_read_tx_cleanly(session)

    base = row_to_task_out(row)
    return TaskDetailOut(
        **base.model_dump(),
        target_period=row.get("target_period"),
        plan=row.get("plan"),
        summary_output=row.get("summary_output"),
        error_code=row.get("error_code"),
        error_message=row.get("error_message"),
        attempt_count=int(row.get("attempt_count", 0)),
        cancel_requested=bool(row.get("cancel_requested", False)),
        simulated_actions=[a.model_dump(mode="json") for a in sim_actions],
    )


@router.post(
    "/{task_id}/cancel",
    response_model=TaskOut,
    summary="Cancel a queued/active task (409 if already terminal or cancelling)",
)
async def cancel_task(
    task_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> TaskOut:
    scoped_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="cancel task",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )

    async def _do_cancel(s: AsyncSession) -> TaskOut:
        await revalidate_actor_membership_in_tx(
            s,
            current_user=current_user,
            settings=scope.settings,
            organization_id=scoped_org,
            action="cancel task",
            require_staff=False,
        )
        return await repo_cancel_task(
            s,
            organization_id=scoped_org,
            task_id=task_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role,
        )

    if session.in_transaction():
        return await _do_cancel(session)
    async with session.begin():
        return await _do_cancel(session)


@router.get(
    "/{task_id}/runs",
    response_model=list[TaskAgentRunOut],
    summary="List persisted agent_runs for a task",
)
async def get_task_agent_runs(
    task_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> list[TaskAgentRunOut]:
    scoped_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="list task agent runs",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        row = await get_task_row(session, task_id=task_id, organization_id=scoped_org)
        if row is None:
            raise NotFoundError(f"Task {task_id} was not found.")
        runs = await list_agent_runs_for_task(
            session, organization_id=row["organization_id"], task_id=task_id
        )
    finally:
        await _end_read_tx_cleanly(session)
    return [TaskAgentRunOut(**r) for r in runs]


@router.get(
    "/{task_id}/tools",
    response_model=list[TaskToolExecutionOut],
    summary="List persisted sanitized tool_executions for a task",
)
async def get_task_tool_executions(
    task_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> list[TaskToolExecutionOut]:
    scoped_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="list task tool executions",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        row = await get_task_row(session, task_id=task_id, organization_id=scoped_org)
        if row is None:
            raise NotFoundError(f"Task {task_id} was not found.")
        execs = await list_tool_executions_for_task(
            session, organization_id=row["organization_id"], task_id=task_id
        )
    finally:
        await _end_read_tx_cleanly(session)
    return [TaskToolExecutionOut(**e) for e in execs]


@router.get(
    "/{task_id}/events",
    summary="Stream persisted task events via authenticated SSE with Last-Event-ID replay",
)
async def stream_task_events(
    task_id: UUID,
    request: Request,
    organization_id: UUID | None = Query(default=None),
    follow: bool = Query(default=False),
    max_follow_seconds: float = Query(default=10.0, ge=0.1, le=120.0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    """Replay persisted task_events after Last-Event-ID and optionally follow live updates."""
    resume_after = 0
    if last_event_id is not None and last_event_id.strip():
        try:
            resume_after = int(last_event_id)
        except ValueError as exc:
            raise BadRequestError("Last-Event-ID header must be an integer event id.") from exc
        if resume_after < 0:
            raise BadRequestError("Last-Event-ID header must be non-negative.")

    scoped_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="stream task events",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        task_row = await get_task_row(session, task_id=task_id, organization_id=scoped_org)
        if task_row is None:
            raise NotFoundError(f"Task {task_id} was not found.")
        resolved_org = task_row["organization_id"]
        initial_events = await list_task_events(
            session,
            organization_id=resolved_org,
            task_id=task_id,
            after_event_id=resume_after,
        )
        initial_status = str(task_row["status"])
    finally:
        await _end_read_tx_cleanly(session)

    db_manager = get_db_manager(request.app)

    async def _event_stream() -> AsyncIterator[str]:
        cursor = resume_after
        for ev in initial_events:
            cursor = max(cursor, ev.id)
            yield _format_sse_event(ev)

        if not follow or initial_status in _TERMINAL_OR_PAUSED_STATUSES:
            return

        if db_manager.session_factory is None:
            return

        elapsed = 0.0
        poll_interval = DEFAULT_SSE_POLL_INTERVAL_SECONDS
        heartbeat_counter = 0
        while elapsed < max_follow_seconds:
            if await request.is_disconnected():
                return
            await asyncio.sleep(poll_interval)
            elapsed += poll_interval
            heartbeat_counter += 1
            async with db_manager.session() as poll_sess:
                try:
                    await resolve_scoped_organization_id(
                        poll_sess,
                        current_user=current_user,
                        settings=scope.settings,
                        x_organization_id=scope.x_organization_id,
                        requested_organization_id=resolved_org,
                        action="continue streaming task events",
                        require_staff=False,
                        allow_unscoped_staff_in_dev=True,
                        verify_actor_in_dev=True,
                    )
                except (BadRequestError, ForbiddenError, UnauthorizedError):
                    return
                new_events = await list_task_events(
                    poll_sess,
                    organization_id=resolved_org,
                    task_id=task_id,
                    after_event_id=cursor,
                )
                row = await get_task_row(poll_sess, task_id=task_id, organization_id=resolved_org)
            for ev in new_events:
                cursor = max(cursor, ev.id)
                yield _format_sse_event(ev)
            if row is None or row["status"] in _TERMINAL_OR_PAUSED_STATUSES:
                return
            if heartbeat_counter % 4 == 0:
                yield ": keepalive\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
