"""Shared sanitized runtime event contracts and sink adapters (CR-010)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.core.config import Settings
from backend.core.logging import redact_secrets
from backend.schemas.shared.enums import EventType
from backend.schemas.shared.primitives import UtcDatetime
from backend.schemas.shared.tasks import TaskEvent

_UUID_OR_ACCOUNT_RE = re.compile(
    r"(?<![0-9a-fA-F-])"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"(?![0-9a-fA-F-])"
    r"|\b(\d{7,18})\b"
)
_SENSITIVE_KEY_FRAGMENTS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "secret",
    "token",
    "password",
    "passwd",
    "authorization",
    "account_number",
    "raw_text",
    "extracted_text",
    "document_content",
    "file_bytes",
    "signed_url",
)
_ALLOWED_PLAIN_KEYS: frozenset[str] = frozenset({"account_number_last4", "last4"})
_MAX_STRING_LEN = 400


def collect_settings_secrets(settings: Settings | None = None) -> list[str]:
    """Collect configured secrets and parsed database password without importing db layer."""
    if settings is None:
        return []
    values: list[str] = []
    seen: set[str] = set()

    def _add(item: str | None) -> None:
        if item and item not in seen:
            seen.add(item)
            values.append(item)

    for s in settings.secret_values():
        _add(s)
    if settings.DATABASE_URL is not None:
        raw_url = settings.DATABASE_URL.get_secret_value().strip()
        _add(raw_url)
        parsed = urlsplit(raw_url)
        if parsed.password:
            _add(parsed.password)
            _add(unquote(parsed.password))
    return values


def _mask_account_numbers(text: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        if match.group(1) is not None:
            return match.group(1)
        digits = match.group(2)
        return "*" * (len(digits) - 4) + digits[-4:]

    return _UUID_OR_ACCOUNT_RE.sub(_repl, text)


def sanitize_text(
    text: str,
    *,
    settings: Settings | None = None,
    extra_secrets: Sequence[str] = (),
    max_len: int = _MAX_STRING_LEN,
) -> str:
    """Scrub secrets, bearer tokens, and full account numbers from strings."""
    secrets_pool = [*collect_settings_secrets(settings), *extra_secrets]
    cleaned = redact_secrets(text, secrets_pool)
    cleaned = _mask_account_numbers(cleaned)
    if len(cleaned) > max_len:
        return f"{cleaned[: max_len - 3]}..."
    return cleaned


def _sanitize_value(
    value: Any,
    *,
    key_hint: str | None = None,
    settings: Settings | None = None,
    extra_secrets: Sequence[str] = (),
    depth: int = 0,
) -> Any:
    if key_hint:
        norm = key_hint.strip().lower()
        if norm not in _ALLOWED_PLAIN_KEYS and any(
            frag in norm for frag in _SENSITIVE_KEY_FRAGMENTS
        ):
            return "[REDACTED]"

    if depth > 5:
        return "[TRUNCATED]"

    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, str):
        return sanitize_text(value, settings=settings, extra_secrets=extra_secrets)
    if isinstance(value, dict):
        return {
            str(k): _sanitize_value(
                v,
                key_hint=str(k),
                settings=settings,
                extra_secrets=extra_secrets,
                depth=depth + 1,
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [
            _sanitize_value(
                item,
                settings=settings,
                extra_secrets=extra_secrets,
                depth=depth + 1,
            )
            for item in list(value)[:50]
        ]
    return sanitize_text(str(value), settings=settings, extra_secrets=extra_secrets)


def sanitize_event_data(
    data: dict[str, Any],
    *,
    settings: Settings | None = None,
    extra_secrets: Sequence[str] = (),
) -> dict[str, Any]:
    """Return a JSON-safe, secret-free copy of runtime event metadata."""
    return {
        str(k): _sanitize_value(
            v,
            key_hint=str(k),
            settings=settings,
            extra_secrets=extra_secrets,
            depth=0,
        )
        for k, v in data.items()
    }


class RuntimeEvent(BaseModel):
    """Tenant-scoped structured event correlated to task and agent run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence_id: int = Field(ge=1)
    event_type: EventType
    organization_id: UUID
    task_id: UUID | None = None
    agent_run_id: UUID | None = None
    agent_name: str | None = None
    tool_name: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    created_at: UtcDatetime

    def to_task_event(self, *, task_id: UUID | None = None) -> TaskEvent:
        """Project runtime event onto frozen TaskEvent when correlated to a shared task."""
        resolved_task_id = task_id or self.task_id
        if resolved_task_id is None:
            raise ValueError("RuntimeEvent cannot project to TaskEvent without task_id.")
        payload = {
            "organization_id": str(self.organization_id),
            **({"agent_run_id": str(self.agent_run_id)} if self.agent_run_id else {}),
            **({"agent_name": self.agent_name} if self.agent_name else {}),
            **({"tool_name": self.tool_name} if self.tool_name else {}),
            **self.data,
        }
        return TaskEvent(
            id=self.sequence_id,
            task_id=resolved_task_id,
            type=self.event_type,
            data=payload,
            created_at=self.created_at,
        )


class RuntimeEventSink(Protocol):
    """Typed sink contract implemented by in-memory test sinks and Lead SSE emitters."""

    async def emit(self, event: RuntimeEvent) -> None: ...


class NullRuntimeEventSink:
    """No-op event sink used when no runtime event collector is attached."""

    async def emit(self, event: RuntimeEvent) -> None:
        del event


class InMemoryRuntimeEventSink:
    """Thread/async-safe in-memory sanitized runtime event collector."""

    def __init__(self, *, settings: Settings | None = None) -> None:
        self._settings = settings
        self._lock = asyncio.Lock()
        self._seq = 0
        self._events: list[RuntimeEvent] = []

    async def next_sequence_id(self) -> int:
        async with self._lock:
            self._seq += 1
            return self._seq

    async def emit(self, event: RuntimeEvent) -> None:
        sanitized = RuntimeEvent(
            sequence_id=event.sequence_id,
            event_type=event.event_type,
            organization_id=event.organization_id,
            task_id=event.task_id,
            agent_run_id=event.agent_run_id,
            agent_name=event.agent_name,
            tool_name=event.tool_name,
            data=sanitize_event_data(event.data, settings=self._settings),
            created_at=event.created_at,
        )
        async with self._lock:
            self._events.append(sanitized)

    @property
    def events(self) -> list[RuntimeEvent]:
        return list(self._events)

    def events_for_org(self, organization_id: UUID) -> list[RuntimeEvent]:
        return [ev for ev in self._events if ev.organization_id == organization_id]

    def events_for_task(self, task_id: UUID, *, organization_id: UUID) -> list[RuntimeEvent]:
        return [
            ev
            for ev in self._events
            if ev.task_id == task_id and ev.organization_id == organization_id
        ]


async def emit_runtime_event(
    sink: RuntimeEventSink | None,
    *,
    event_type: EventType,
    organization_id: UUID,
    sequence_id: int,
    task_id: UUID | None = None,
    agent_run_id: UUID | None = None,
    agent_name: str | None = None,
    tool_name: str | None = None,
    data: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> RuntimeEvent:
    """Build, sanitize, and emit a RuntimeEvent cleanly."""
    clean_data = sanitize_event_data(data or {}, settings=settings)
    if isinstance(sink, InMemoryRuntimeEventSink):
        resolved_seq = await sink.next_sequence_id()
    else:
        resolved_seq = max(1, sequence_id)
    ev = RuntimeEvent(
        sequence_id=resolved_seq,
        event_type=event_type,
        organization_id=organization_id,
        task_id=task_id,
        agent_run_id=agent_run_id,
        agent_name=agent_name,
        tool_name=tool_name,
        data=clean_data,
        created_at=datetime.now(UTC),
    )
    if sink is not None:
        await sink.emit(ev)
    return ev
