"""Persistent RuntimeEventSink storing agent/tool/workflow events into task_events."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.core.events import RuntimeEvent, RuntimeEventSink
from backend.db.runtime.tasks import record_task_event


def derive_event_subtype(event: RuntimeEvent) -> str:
    """Derive a granular lifecycle subtype while keeping frozen wire EventType values."""
    explicit = event.data.get("event_subtype") or event.data.get("lifecycle_event")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    if event.event_type.value == "tool.completed":
        status = str(event.data.get("status") or "").lower()
        if status in ("failed", "denied"):
            return "tool.failed"
        if status == "approval_required":
            return "review.required"
        return "tool.completed"
    if event.event_type.value == "task.status":
        status = str(event.data.get("status") or "").lower()
        if status:
            return f"task.{status}"
    return event.event_type.value


class PersistentRuntimeEventSink:
    """Persists RuntimeEvents to task_events using dedicated short transactions when possible."""

    def __init__(
        self,
        *,
        session: AsyncSession | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        delegate: RuntimeEventSink | None = None,
    ) -> None:
        self._session = session
        self._session_factory = session_factory
        self._delegate = delegate

    async def emit(self, event: RuntimeEvent) -> None:
        if self._delegate is not None:
            await self._delegate.emit(event)
        if event.task_id is None:
            return

        payload = {
            **event.data,
            **({"agent_run_id": str(event.agent_run_id)} if event.agent_run_id else {}),
            **({"agent_name": event.agent_name} if event.agent_name else {}),
            **({"tool_name": event.tool_name} if event.tool_name else {}),
        }
        subtype = derive_event_subtype(event)

        if self._session_factory is not None:
            async with self._session_factory() as own_session, own_session.begin():
                await record_task_event(
                    own_session,
                    organization_id=event.organization_id,
                    task_id=event.task_id,
                    event_type=event.event_type,
                    event_subtype=subtype,
                    data=payload,
                )
            return

        if self._session is not None:
            if self._session.in_transaction():
                await record_task_event(
                    self._session,
                    organization_id=event.organization_id,
                    task_id=event.task_id,
                    event_type=event.event_type,
                    event_subtype=subtype,
                    data=payload,
                )
            else:
                async with self._session.begin():
                    await record_task_event(
                        self._session,
                        organization_id=event.organization_id,
                        task_id=event.task_id,
                        event_type=event.event_type,
                        event_subtype=subtype,
                        data=payload,
                    )
