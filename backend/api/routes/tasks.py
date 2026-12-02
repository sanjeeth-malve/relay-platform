"""Task creation, listing, cancellation, and SSE event stream stub routes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status
from fastapi.responses import StreamingResponse

from backend.api.stubs.fixtures import (
    build_stub_task_events,
    cancel_stub_task,
    create_or_get_stub_task,
    get_stub_task,
    list_stub_tasks,
)
from backend.auth.dependencies import AuthContext, get_current_user
from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.schemas.shared.enums import TaskStatus, TaskType
from backend.schemas.shared.pagination import PaginatedResponse
from backend.schemas.shared.tasks import TaskCreate, TaskOut

router = APIRouter(prefix="/tasks", tags=["tasks"])

_TERMINAL_STATUSES = {TaskStatus.completed, TaskStatus.failed, TaskStatus.cancelled}


@router.post(
    "",
    response_model=TaskOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Create a firm task (stub, honors idempotency_key)",
)
async def create_task(
    payload: TaskCreate,
    current_user: AuthContext = Depends(get_current_user),
) -> TaskOut:
    return create_or_get_stub_task(
        organization_id=current_user.organization_id,
        payload=payload,
    )


@router.get(
    "",
    response_model=PaginatedResponse[TaskOut],
    summary="List tasks for the caller's organization (stub)",
)
async def list_tasks(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    task_type: TaskType | None = Query(default=None, alias="type"),
    task_status: TaskStatus | None = Query(default=None, alias="status"),
    current_user: AuthContext = Depends(get_current_user),
) -> PaginatedResponse[TaskOut]:
    all_items = list_stub_tasks(
        organization_id=current_user.organization_id,
        task_type=task_type,
        status=task_status,
    )
    return PaginatedResponse[TaskOut](
        items=all_items[offset : offset + limit],
        total=len(all_items),
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{task_id}",
    response_model=TaskOut,
    summary="Get task details by ID (stub)",
)
async def get_task(
    task_id: UUID,
    current_user: AuthContext = Depends(get_current_user),
) -> TaskOut:
    task = get_stub_task(task_id, current_user.organization_id)
    if task is None:
        raise NotFoundError("The requested task could not be found.")
    return task


@router.post(
    "/{task_id}/cancel",
    response_model=TaskOut,
    summary="Cancel a task (stub)",
)
async def cancel_task(
    task_id: UUID,
    current_user: AuthContext = Depends(get_current_user),
) -> TaskOut:
    task = get_stub_task(task_id, current_user.organization_id)
    if task is None:
        raise NotFoundError("The requested task could not be found.")
    if task.status in _TERMINAL_STATUSES:
        raise ConflictError(f"Task in terminal status '{task.status}' cannot be cancelled.")
    return cancel_stub_task(task)


@router.get(
    "/{task_id}/events",
    summary="Stream task events via SSE (stub, supports Last-Event-ID replay)",
    responses={
        200: {
            "description": "Server-Sent Events stream of TaskEvent payloads",
            "content": {"text/event-stream": {}},
        }
    },
)
async def stream_task_events(
    task_id: UUID,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    current_user: AuthContext = Depends(get_current_user),
) -> StreamingResponse:
    task = get_stub_task(task_id, current_user.organization_id)
    if task is None:
        raise NotFoundError("The requested task could not be found.")

    resume_after = 0
    if last_event_id is not None and last_event_id.strip() != "":
        try:
            resume_after = int(last_event_id.strip())
        except ValueError as exc:
            raise BadRequestError("Last-Event-ID header must be an integer event id.") from exc

    events = [ev for ev in build_stub_task_events(task.id) if ev.id > resume_after]

    async def event_generator() -> AsyncIterator[str]:
        for ev in events:
            payload = ev.model_dump_json()
            yield f"id: {ev.id}\nevent: {ev.type.value}\ndata: {payload}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
