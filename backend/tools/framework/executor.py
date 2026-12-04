"""Centralized Tool Executor for auth, tenancy, permissions, approvals, and audit (CR-010)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID, uuid4

import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import TextClause

from backend.auth.dependencies import verify_runtime_org_and_actor
from backend.core.config import Settings
from backend.core.errors import ConflictError, ForbiddenError, NotFoundError, RelayError
from backend.core.events import (
    RuntimeEventSink,
    emit_runtime_event,
    sanitize_event_data,
    sanitize_text,
)
from backend.db.bookkeeping.masters import record_audit_event
from backend.db.document_extractions import get_client_identity
from backend.db.documents import user_profiles_table
from backend.db.runtime.reviews import verify_and_consume_review_approval
from backend.db.runtime.tables import review_items_table
from backend.db.runtime.tools import (
    PostgresToolIdempotencyStore,
    enforce_postgres_read_only_tx,
    finalize_tool_execution_row,
    record_runtime_audit_event,
    record_tool_execution_row,
    reserve_tool_execution_idempotency,
)
from backend.schemas.shared.enums import EventType, Role
from backend.services.documents import _end_autobegun_read_tx
from backend.tools.framework.models import (
    ActorVerifier,
    ExecutionContext,
    ToolExecutionAuditRecord,
    ToolExecutionStatus,
    ToolResult,
    ToolRisk,
    ToolSpec,
)
from backend.tools.framework.registry import ToolRegistry, discover_tools

logger = logging.getLogger(__name__)


class ToolAuditPersistenceError(Exception):
    """Raised when tool execution audit/execution row persistence fails."""


class ToolPersistedFailureError(RelayError):
    """Raised when a mutating handler persists a failure state cleanly without consuming HITL."""

    status_code = 422
    code = "TOOL_EXECUTION_FAILED"

    def __init__(
        self,
        *,
        code: str,
        message: str,
        output: Any | None = None,
    ) -> None:
        self.code = code
        self.output = output
        super().__init__(message)


_FORBIDDEN_ARGUMENT_KEYS: frozenset[str] = frozenset(
    {
        "actor_user_id",
        "actor_role",
        "user_id",
        "role",
        "human_approved",
        "approved_by",
        "bank_matching_approved_by",
        "human_approved_bank_matching",
        "is_approved",
        "system_execution",
        "execution_context",
    }
)
_MUTATING_SQL_RE = re.compile(
    r"\b(insert|update|delete|merge|alter|drop|create|truncate|grant|revoke|"
    r"pg_advisory_xact_lock|pg_advisory_lock)\b",
    re.IGNORECASE,
)


class _ReadOnlyTxContext:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def __aenter__(self) -> _ReadOnlyAsyncSessionProxy:
        return _ReadOnlyAsyncSessionProxy(self._session)

    async def __aexit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        await self._session.rollback()


class _ReadOnlyAsyncSessionProxy:
    """AsyncSession proxy rejecting any mutating SQL statement or transaction commit."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def get_bind(self) -> Any:
        return self._session.get_bind()

    def in_transaction(self) -> bool:
        return self._session.in_transaction()

    def begin(self) -> _ReadOnlyTxContext:
        raise ForbiddenError("Read-only tools cannot open mutating write transactions.")

    async def commit(self) -> None:
        raise ForbiddenError("Read-only tools cannot commit transactions.")

    async def rollback(self) -> None:
        await self._session.rollback()

    async def execute(
        self, stmt: Any, params: dict[str, Any] | list[dict[str, Any]] | None = None
    ) -> Any:
        if isinstance(stmt, TextClause):
            if _MUTATING_SQL_RE.search(str(stmt)):
                raise ForbiddenError("Read-only tools cannot execute mutating SQL statements.")
        elif hasattr(stmt, "is_insert") or hasattr(stmt, "is_update") or hasattr(stmt, "is_delete"):
            if (
                getattr(stmt, "is_insert", False)
                or getattr(stmt, "is_update", False)
                or getattr(stmt, "is_delete", False)
            ):
                raise ForbiddenError("Read-only tools cannot execute INSERT/UPDATE/DELETE queries.")
        elif isinstance(stmt, (sa.Insert, sa.Update, sa.Delete)):
            raise ForbiddenError("Read-only tools cannot execute INSERT/UPDATE/DELETE queries.")
        return await self._session.execute(stmt, params)


class ToolIdempotencyStore(Protocol):
    """Idempotency cache scoped per (organization_id, tool_name, tool_version, key)."""

    async def get(
        self,
        *,
        organization_id: UUID,
        tool_name: str,
        tool_version: str,
        idempotency_key: str,
    ) -> tuple[str, ToolResult] | None: ...

    async def put(
        self,
        *,
        organization_id: UUID,
        tool_name: str,
        tool_version: str,
        idempotency_key: str,
        request_hash: str,
        result: ToolResult,
    ) -> None: ...


class InMemoryToolIdempotencyStore:
    """Async-safe tenant-scoped in-memory idempotency store."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._entries: dict[tuple[UUID, str, str, str], tuple[str, ToolResult]] = {}

    async def get(
        self,
        *,
        organization_id: UUID,
        tool_name: str,
        tool_version: str,
        idempotency_key: str,
    ) -> tuple[str, ToolResult] | None:
        key = (organization_id, tool_name, tool_version, idempotency_key)
        async with self._lock:
            return self._entries.get(key)

    async def put(
        self,
        *,
        organization_id: UUID,
        tool_name: str,
        tool_version: str,
        idempotency_key: str,
        request_hash: str,
        result: ToolResult,
    ) -> None:
        key = (organization_id, tool_name, tool_version, idempotency_key)
        async with self._lock:
            self._entries[key] = (request_hash, result)


class ToolAuditSink(Protocol):
    """Structured sink recording every tool execution attempt."""

    async def record(self, entry: ToolExecutionAuditRecord) -> None: ...


class InMemoryToolAuditSink:
    """Thread/async-safe audit sink retaining sanitized tool execution records."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._records: list[ToolExecutionAuditRecord] = []

    async def record(self, entry: ToolExecutionAuditRecord) -> None:
        async with self._lock:
            self._records.append(entry)

    @property
    def records(self) -> list[ToolExecutionAuditRecord]:
        return list(self._records)

    def records_for_org(self, organization_id: UUID) -> list[ToolExecutionAuditRecord]:
        return [r for r in self._records if r.organization_id == organization_id]


async def _default_actor_and_org_verifier(
    session: AsyncSession,
    organization_id: UUID,
    ctx: ExecutionContext,
    require_staff: bool,
) -> None:
    if ctx.system_execution and ctx.auth_mode == "prod" and ctx.task_id is None:
        raise ForbiddenError(
            "System execution context in AUTH_MODE=prod requires an originating task_id."
        )
    await verify_runtime_org_and_actor(
        session,
        organization_id=organization_id,
        user_id=ctx.user_id,
        role=ctx.role,
        auth_mode=ctx.auth_mode,
        system_execution=ctx.system_execution,
        require_staff=require_staff,
        action=f"execute tool inside agent '{ctx.agent_name}'",
    )


def _find_forbidden_keys(payload: Any) -> list[str]:
    found: list[str] = []
    if isinstance(payload, dict):
        for k, v in payload.items():
            key_lower = str(k).strip().lower()
            if key_lower in _FORBIDDEN_ARGUMENT_KEYS:
                found.append(str(k))
            elif isinstance(v, (dict, list)):
                found.extend(_find_forbidden_keys(v))
    elif isinstance(payload, list):
        for item in payload:
            found.extend(_find_forbidden_keys(item))
    return found


def _compute_request_hash(tool_name: str, tool_version: str, payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        {"tool": tool_name, "version": tool_version, "arguments": payload},
        sort_keys=True,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def _resolve_shared_review_id(
    session: AsyncSession, *, organization_id: UUID, review_item_id: UUID | None
) -> UUID | None:
    if review_item_id is None:
        return None
    found = (
        (
            await session.execute(
                sa.select(review_items_table.c.id).where(
                    review_items_table.c.id == review_item_id,
                    review_items_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    return found["id"] if found is not None else None


async def _write_tool_persistence_in_tx(
    session: AsyncSession,
    *,
    entry: ToolExecutionAuditRecord,
    args_sanitized: dict[str, Any],
    args_hash: str,
    output_summary: dict[str, Any] | None,
    started_at: datetime,
    include_bookkeeping_audit: bool,
    write_tool_exec_row: bool = True,
    finalize_reserved_exec: bool = False,
) -> UUID | None:
    client = await get_client_identity(session, organization_id=entry.organization_id)
    if client is None:
        return None
    entity_id = entry.review_item_id or entry.task_id or entry.execution_id
    actor_row = (
        await session.execute(
            sa.select(user_profiles_table.c.id).where(
                user_profiles_table.c.id == entry.actor_user_id
            )
        )
    ).first()
    persisted_actor_id = entry.actor_user_id if actor_row is not None else None
    details_payload: dict[str, Any] = {
        "execution_id": str(entry.execution_id),
        "tool_name": entry.tool_name,
        "tool_version": entry.tool_version,
        "risk_level": entry.risk_level.value,
        "agent_name": entry.agent_name,
        "error_code": entry.error_code,
        "duration_ms": entry.duration_ms,
    }
    if persisted_actor_id is None:
        details_payload["claimed_actor_user_id"] = str(entry.actor_user_id)

    shared_review_id = await _resolve_shared_review_id(
        session,
        organization_id=entry.organization_id,
        review_item_id=entry.review_item_id,
    )
    if shared_review_id is None and entry.review_item_id is not None:
        details_payload["bookkeeping_review_item_id"] = str(entry.review_item_id)

    if finalize_reserved_exec:
        await finalize_tool_execution_row(
            session,
            execution_id=entry.execution_id,
            status=entry.status.value,
            review_item_id=shared_review_id,
            output_summary=output_summary,
            error_code=entry.error_code,
            error_message=entry.error_message,
            completed_at=entry.created_at,
        )
    elif write_tool_exec_row:
        await record_tool_execution_row(
            session,
            execution_id=entry.execution_id,
            organization_id=entry.organization_id,
            task_id=entry.task_id,
            agent_run_id=entry.agent_run_id,
            actor_user_id=persisted_actor_id,
            actor_role=entry.actor_role,
            agent_name=entry.agent_name,
            tool_name=entry.tool_name,
            risk_level=entry.risk_level.value,
            idempotency_key=entry.idempotency_key,
            args_sanitized=args_sanitized,
            args_hash=args_hash,
            status=entry.status.value,
            idempotent_replay=entry.status == ToolExecutionStatus.replayed,
            review_item_id=shared_review_id,
            output_summary=output_summary,
            error_code=entry.error_code,
            error_message=entry.error_message,
            started_at=started_at,
            completed_at=entry.created_at,
        )

    await record_runtime_audit_event(
        session,
        organization_id=entry.organization_id,
        task_id=entry.task_id,
        actor_user_id=persisted_actor_id,
        actor_role=entry.actor_role,
        event_type=f"tool.{entry.status.value}",
        entity_type="tool_execution",
        entity_id=entity_id,
        details=details_payload,
    )
    if include_bookkeeping_audit:
        await record_audit_event(
            session,
            organization_id=entry.organization_id,
            actor_user_id=persisted_actor_id,
            actor_role=entry.actor_role,
            event_type=f"tool.{entry.status.value}",
            entity_type="tool_execution",
            entity_id=entity_id,
            details=details_payload,
        )
    return shared_review_id


async def _persist_db_audit_safely(
    session: AsyncSession,
    *,
    entry: ToolExecutionAuditRecord,
    args_sanitized: dict[str, Any],
    args_hash: str,
    output_summary: dict[str, Any] | None,
    started_at: datetime,
    include_bookkeeping_audit: bool,
    write_tool_exec_row: bool = True,
    finalize_reserved_exec: bool = False,
) -> None:
    """Persist tool execution and immutable audit rows safely; never swallow DB failures."""
    if session.in_transaction():
        try:
            await _write_tool_persistence_in_tx(
                session,
                entry=entry,
                args_sanitized=args_sanitized,
                args_hash=args_hash,
                output_summary=output_summary,
                started_at=started_at,
                include_bookkeeping_audit=include_bookkeeping_audit,
                write_tool_exec_row=write_tool_exec_row,
                finalize_reserved_exec=finalize_reserved_exec,
            )
            return
        except Exception as exc:
            logger.exception(
                "Tool audit persistence failed inside active transaction "
                "(tool=%s execution_id=%s org=%s)",
                entry.tool_name,
                entry.execution_id,
                entry.organization_id,
            )
            raise ToolAuditPersistenceError(str(exc)) from exc
    try:
        async with session.begin():
            await _write_tool_persistence_in_tx(
                session,
                entry=entry,
                args_sanitized=args_sanitized,
                args_hash=args_hash,
                output_summary=output_summary,
                started_at=started_at,
                include_bookkeeping_audit=include_bookkeeping_audit,
                write_tool_exec_row=write_tool_exec_row,
                finalize_reserved_exec=finalize_reserved_exec,
            )
    except Exception as exc:
        if session.in_transaction():
            await session.rollback()
        logger.exception(
            "Tool audit persistence failed (tool=%s execution_id=%s org=%s)",
            entry.tool_name,
            entry.execution_id,
            entry.organization_id,
        )
        raise ToolAuditPersistenceError(str(exc)) from exc


async def execute_tool(
    tool_name: str,
    arguments: dict[str, Any],
    execution_context: ExecutionContext,
    *,
    session: AsyncSession | None = None,
    registry: ToolRegistry | None = None,
    event_sink: RuntimeEventSink | None = None,
    idempotency_store: ToolIdempotencyStore | None = None,
    audit_sink: ToolAuditSink | None = None,
    actor_verifier: ActorVerifier | None = None,
    idempotency_key: str | None = None,
    persist_db_audit: bool = True,
    settings: Settings | None = None,
) -> ToolResult:
    """Validate context, permissions, input schema, approvals, and execute a registered tool."""
    started_monotonic = time.monotonic()
    started_at_dt = datetime.now(UTC)
    execution_id = uuid4()
    active_registry = registry or discover_tools()
    spec: ToolSpec | None = None
    sanitized_args_cache: dict[str, Any] = sanitize_event_data(
        arguments if isinstance(arguments, dict) else {}, settings=settings
    )
    request_hash = _compute_request_hash(tool_name, "0.0.0", sanitized_args_cache)
    persisted_in_handler_tx = False
    reserved_exec_id: UUID | None = None

    async def _release_reserved_on_error(err_code: str, err_msg: str | None) -> None:
        if reserved_exec_id is None or session is None:
            return
        try:
            if session.in_transaction():
                await session.rollback()
            async with session.begin():
                await finalize_tool_execution_row(
                    session,
                    execution_id=reserved_exec_id,
                    status=ToolExecutionStatus.failed.value,
                    error_code=err_code,
                    error_message=err_msg,
                )
        except Exception:
            if session.in_transaction():
                await session.rollback()
            logger.exception(
                "Failed to release reserved tool execution row %s after error",
                reserved_exec_id,
            )

    async def _finalize_result(
        *,
        status: ToolExecutionStatus,
        resolved_risk: ToolRisk,
        resolved_version: str,
        output: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        needs_review: bool = False,
        review_item_id: UUID | None = None,
        idempotent_replay: bool = False,
        resolved_idem_key: str | None = None,
        emit_completed_event: bool = True,
    ) -> ToolResult:
        nonlocal reserved_exec_id
        duration_ms = max(0, int((time.monotonic() - started_monotonic) * 1000))
        safe_err = (
            sanitize_text(error_message, settings=settings, max_len=300)
            if error_message is not None
            else None
        )
        final_status = status
        final_output = output
        final_err_code = error_code
        final_err_msg = safe_err
        final_replay = idempotent_replay

        audit_entry = ToolExecutionAuditRecord(
            execution_id=execution_id,
            organization_id=execution_context.organization_id,
            task_id=execution_context.task_id,
            agent_run_id=execution_context.agent_run_id,
            agent_name=execution_context.agent_name,
            actor_user_id=execution_context.user_id,
            actor_role=execution_context.role.value,
            tool_name=tool_name,
            tool_version=resolved_version,
            risk_level=resolved_risk,
            status=final_status,
            idempotency_key=resolved_idem_key,
            review_item_id=review_item_id,
            error_code=final_err_code,
            error_message=final_err_msg,
            duration_ms=duration_ms,
            created_at=datetime.now(UTC),
        )
        try:
            if audit_sink is not None:
                await audit_sink.record(audit_entry)
            if persist_db_audit and session is not None and not persisted_in_handler_tx:
                finalize_reserved = (
                    reserved_exec_id is not None and reserved_exec_id == execution_id
                )
                await _persist_db_audit_safely(
                    session,
                    entry=audit_entry,
                    args_sanitized=sanitized_args_cache,
                    args_hash=request_hash,
                    output_summary=output,
                    started_at=started_at_dt,
                    include_bookkeeping_audit=spec is None or not spec.read_only,
                    write_tool_exec_row=not finalize_reserved,
                    finalize_reserved_exec=finalize_reserved,
                )
                if finalize_reserved:
                    reserved_exec_id = None
        except Exception as audit_exc:
            logger.exception(
                "Audit persistence failure during tool finalization (tool=%s execution_id=%s)",
                tool_name,
                execution_id,
            )
            audit_detail = sanitize_text(str(audit_exc), settings=settings, max_len=200)
            await _release_reserved_on_error(
                "AUDIT_PERSISTENCE_FAILED",
                f"Audit persistence failed: {audit_detail}",
            )
            reserved_exec_id = None
            if final_status in (ToolExecutionStatus.succeeded, ToolExecutionStatus.replayed):
                final_status = ToolExecutionStatus.failed
                final_output = None
                final_replay = False
                final_err_code = "AUDIT_PERSISTENCE_FAILED"
                final_err_msg = (
                    f"Tool audit persistence failed: {audit_detail}"
                    if audit_detail
                    else "Tool audit persistence failed."
                )
            else:
                final_err_code = final_err_code or "AUDIT_PERSISTENCE_FAILED"
                final_err_msg = (
                    f"{final_err_msg} (audit persistence also failed)"
                    if final_err_msg
                    else "Tool execution failed and audit persistence failed."
                )

        res = ToolResult(
            execution_id=execution_id,
            tool_name=tool_name,
            tool_version=resolved_version,
            status=final_status,
            risk_level=resolved_risk,
            output=final_output,
            error_code=final_err_code,
            error_message=final_err_msg,
            needs_review=needs_review,
            review_item_id=review_item_id,
            idempotent_replay=final_replay,
            duration_ms=duration_ms,
        )

        if emit_completed_event:
            await emit_runtime_event(
                event_sink,
                event_type=EventType.tool_completed,
                organization_id=execution_context.organization_id,
                sequence_id=1,
                task_id=execution_context.task_id,
                agent_run_id=execution_context.agent_run_id,
                agent_name=execution_context.agent_name,
                tool_name=tool_name,
                data={
                    "execution_id": str(execution_id),
                    "tool_version": resolved_version,
                    "risk_level": resolved_risk.value,
                    "status": final_status.value,
                    "idempotent_replay": final_replay,
                    "needs_review": needs_review,
                    **({"review_item_id": str(review_item_id)} if review_item_id else {}),
                    **({"error_code": final_err_code} if final_err_code else {}),
                    "duration_ms": duration_ms,
                },
                settings=settings,
            )
        return res

    try:
        spec = active_registry.get(tool_name)
    except NotFoundError:
        return await _finalize_result(
            status=ToolExecutionStatus.denied,
            resolved_risk=ToolRisk.read,
            resolved_version="0.0.0",
            error_code="TOOL_NOT_REGISTERED",
            error_message=f"Tool '{tool_name}' is not registered.",
        )

    if tool_name not in execution_context.allowed_tools:
        return await _finalize_result(
            status=ToolExecutionStatus.denied,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="TOOL_NOT_ALLOWED",
            error_message=f"Tool '{tool_name}' is outside allowed_tools for this agent context.",
        )

    if execution_context.role not in spec.allowed_roles:
        return await _finalize_result(
            status=ToolExecutionStatus.denied,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="FORBIDDEN",
            error_message=(f"Role '{execution_context.role.value}' cannot invoke '{tool_name}'."),
        )

    if execution_context.system_execution and not spec.allow_system_execution:
        return await _finalize_result(
            status=ToolExecutionStatus.denied,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="SYSTEM_EXECUTION_FORBIDDEN",
            error_message=f"Tool '{tool_name}' does not permit unverified system execution.",
        )

    if not isinstance(arguments, dict):
        return await _finalize_result(
            status=ToolExecutionStatus.failed,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="VALIDATION_ERROR",
            error_message="Tool arguments must be a JSON object.",
        )

    banned_keys = _find_forbidden_keys(arguments)
    if banned_keys:
        return await _finalize_result(
            status=ToolExecutionStatus.denied,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="FORGED_CONTEXT_FIELD",
            error_message=(
                "Tool arguments contain protected identity or approval override fields: "
                + ", ".join(sorted(set(banned_keys)))
            ),
        )

    if (
        "organization_id" in arguments
        and str(arguments["organization_id"]).strip().lower()
        != str(execution_context.organization_id).lower()
    ):
        return await _finalize_result(
            status=ToolExecutionStatus.denied,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="CROSS_TENANT_ARGUMENT",
            error_message="Tool arguments attempted cross-tenant organization_id access.",
        )

    if session is None:
        return await _finalize_result(
            status=ToolExecutionStatus.failed,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="SESSION_REQUIRED",
            error_message="Database session is required to execute registered tools.",
        )

    # Validate input schema before executing DB profile/handler checks
    try:
        validated_input = spec.input_schema.model_validate(arguments)
    except ValidationError as exc:
        first_err = exc.errors()[0] if exc.errors() else {"msg": "Validation failed."}
        loc = ".".join(str(p) for p in first_err.get("loc", ()))
        msg = f"{loc}: {first_err.get('msg')}" if loc else str(first_err.get("msg"))
        return await _finalize_result(
            status=ToolExecutionStatus.failed,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="VALIDATION_ERROR",
            error_message=msg,
        )

    resolved_idem_key = idempotency_key or getattr(validated_input, "idempotency_key", None)
    sanitized_args_cache = sanitize_event_data(
        validated_input.model_dump(mode="json"), settings=settings
    )
    request_hash = _compute_request_hash(
        spec.name, spec.version, validated_input.model_dump(mode="json")
    )

    verifier = actor_verifier or _default_actor_and_org_verifier
    require_staff = Role.client not in spec.allowed_roles

    try:
        entered_in_tx = session.in_transaction()
        try:
            await verifier(
                session, execution_context.organization_id, execution_context, require_staff
            )
        finally:
            if not entered_in_tx:
                await _end_autobegun_read_tx(session, entered_in_tx=False)
    except RelayError as exc:
        status = (
            ToolExecutionStatus.denied
            if isinstance(exc, ForbiddenError)
            else ToolExecutionStatus.failed
        )
        return await _finalize_result(
            status=status,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code=exc.code,
            error_message=exc.message,
            resolved_idem_key=resolved_idem_key,
        )

    if spec.supports_idempotency and resolved_idem_key:
        if idempotency_store is not None:
            cached = await idempotency_store.get(
                organization_id=execution_context.organization_id,
                tool_name=spec.name,
                tool_version=spec.version,
                idempotency_key=resolved_idem_key,
            )
            if cached is not None:
                prev_hash, prev_result = cached
                if prev_hash != request_hash:
                    return await _finalize_result(
                        status=ToolExecutionStatus.failed,
                        resolved_risk=spec.risk_level,
                        resolved_version=spec.version,
                        error_code="IDEMPOTENCY_CONFLICT",
                        error_message=(
                            f"Idempotency key '{resolved_idem_key}' reused "
                            "with conflicting arguments."
                        ),
                        resolved_idem_key=resolved_idem_key,
                    )
                return await _finalize_result(
                    status=ToolExecutionStatus.replayed,
                    resolved_risk=spec.risk_level,
                    resolved_version=spec.version,
                    output=prev_result.output,
                    needs_review=prev_result.needs_review,
                    review_item_id=prev_result.review_item_id,
                    idempotent_replay=True,
                    resolved_idem_key=resolved_idem_key,
                )
        elif spec.manages_own_transactions and persist_db_audit:
            res_client = None
            entered_client_tx = session.in_transaction()
            try:
                res_client = await get_client_identity(
                    session, organization_id=execution_context.organization_id
                )
            finally:
                if not entered_client_tx:
                    await _end_autobegun_read_tx(session, entered_in_tx=False)
            if res_client is not None:
                actor_row = None
                entered_actor_tx = session.in_transaction()
                try:
                    actor_row = (
                        await session.execute(
                            sa.select(user_profiles_table.c.id).where(
                                user_profiles_table.c.id == execution_context.user_id
                            )
                        )
                    ).first()
                finally:
                    if not entered_actor_tx:
                        await _end_autobegun_read_tx(session, entered_in_tx=False)
                persisted_actor_id = execution_context.user_id if actor_row is not None else None

                if session.in_transaction():
                    idem_status, cached_out = await reserve_tool_execution_idempotency(
                        session,
                        execution_id=execution_id,
                        organization_id=execution_context.organization_id,
                        task_id=execution_context.task_id,
                        agent_run_id=execution_context.agent_run_id,
                        actor_user_id=persisted_actor_id,
                        actor_role=execution_context.role.value,
                        agent_name=execution_context.agent_name,
                        tool_name=spec.name,
                        risk_level=spec.risk_level.value,
                        idempotency_key=resolved_idem_key,
                        args_sanitized=sanitized_args_cache,
                        args_hash=request_hash,
                        started_at=started_at_dt,
                    )
                else:
                    async with session.begin():
                        idem_status, cached_out = await reserve_tool_execution_idempotency(
                            session,
                            execution_id=execution_id,
                            organization_id=execution_context.organization_id,
                            task_id=execution_context.task_id,
                            agent_run_id=execution_context.agent_run_id,
                            actor_user_id=persisted_actor_id,
                            actor_role=execution_context.role.value,
                            agent_name=execution_context.agent_name,
                            tool_name=spec.name,
                            risk_level=spec.risk_level.value,
                            idempotency_key=resolved_idem_key,
                            args_sanitized=sanitized_args_cache,
                            args_hash=request_hash,
                            started_at=started_at_dt,
                        )
                if idem_status == "conflict":
                    return await _finalize_result(
                        status=ToolExecutionStatus.failed,
                        resolved_risk=spec.risk_level,
                        resolved_version=spec.version,
                        error_code="IDEMPOTENCY_CONFLICT",
                        error_message=(
                            f"Idempotency key '{resolved_idem_key}' reused "
                            "with conflicting arguments."
                        ),
                        resolved_idem_key=resolved_idem_key,
                    )
                if idem_status == "in_progress":
                    return await _finalize_result(
                        status=ToolExecutionStatus.failed,
                        resolved_risk=spec.risk_level,
                        resolved_version=spec.version,
                        error_code="IDEMPOTENCY_IN_PROGRESS",
                        error_message=(
                            f"Execution for idempotency key '{resolved_idem_key}' is already "
                            "in progress."
                        ),
                        resolved_idem_key=resolved_idem_key,
                    )
                if idem_status == "match":
                    return await _finalize_result(
                        status=ToolExecutionStatus.replayed,
                        resolved_risk=spec.risk_level,
                        resolved_version=spec.version,
                        output=cached_out,
                        idempotent_replay=True,
                        resolved_idem_key=resolved_idem_key,
                    )
                if idem_status == "reserved":
                    reserved_exec_id = execution_id
        else:
            entered_idem_tx = session.in_transaction()
            try:
                db_idem = PostgresToolIdempotencyStore(session)
                idem_status, cached_out = await db_idem.lookup(
                    organization_id=execution_context.organization_id,
                    tool_name=spec.name,
                    idempotency_key=resolved_idem_key,
                    args_hash=request_hash,
                )
            finally:
                if not entered_idem_tx:
                    await _end_autobegun_read_tx(session, entered_in_tx=False)
            if idem_status == "conflict":
                return await _finalize_result(
                    status=ToolExecutionStatus.failed,
                    resolved_risk=spec.risk_level,
                    resolved_version=spec.version,
                    error_code="IDEMPOTENCY_CONFLICT",
                    error_message=(
                        f"Idempotency key '{resolved_idem_key}' reused with conflicting arguments."
                    ),
                    resolved_idem_key=resolved_idem_key,
                )
            if idem_status == "in_progress":
                return await _finalize_result(
                    status=ToolExecutionStatus.failed,
                    resolved_risk=spec.risk_level,
                    resolved_version=spec.version,
                    error_code="IDEMPOTENCY_IN_PROGRESS",
                    error_message=(
                        f"Execution for idempotency key '{resolved_idem_key}' is already "
                        "in progress."
                    ),
                    resolved_idem_key=resolved_idem_key,
                )
            if idem_status == "match":
                return await _finalize_result(
                    status=ToolExecutionStatus.replayed,
                    resolved_risk=spec.risk_level,
                    resolved_version=spec.version,
                    output=cached_out,
                    idempotent_replay=True,
                    resolved_idem_key=resolved_idem_key,
                )

    await emit_runtime_event(
        event_sink,
        event_type=EventType.tool_started,
        organization_id=execution_context.organization_id,
        sequence_id=1,
        task_id=execution_context.task_id,
        agent_run_id=execution_context.agent_run_id,
        agent_name=execution_context.agent_name,
        tool_name=spec.name,
        data={
            "execution_id": str(execution_id),
            "tool_version": spec.version,
            "risk_level": spec.risk_level.value,
        },
        settings=settings,
    )

    # Enforce trusted persisted approval for every consequential action
    approval_review_id: UUID | None = None
    if spec.risk_level == ToolRisk.consequential:
        assert spec.approval_verifier is not None
        try:
            entered_in_tx = session.in_transaction()
            try:
                approval_check = await spec.approval_verifier(
                    session, validated_input, execution_context
                )
            finally:
                if not entered_in_tx:
                    await _end_autobegun_read_tx(session, entered_in_tx=False)
        except RelayError as exc:
            return await _finalize_result(
                status=ToolExecutionStatus.failed,
                resolved_risk=spec.risk_level,
                resolved_version=spec.version,
                error_code=exc.code,
                error_message=exc.message,
                resolved_idem_key=resolved_idem_key,
            )

        if not approval_check.approved:
            await emit_runtime_event(
                event_sink,
                event_type=EventType.review_required,
                organization_id=execution_context.organization_id,
                sequence_id=1,
                task_id=execution_context.task_id,
                agent_run_id=execution_context.agent_run_id,
                agent_name=execution_context.agent_name,
                tool_name=spec.name,
                data={
                    "execution_id": str(execution_id),
                    "reason": approval_check.reason,
                    **(
                        {"review_item_id": str(approval_check.review_item_id)}
                        if approval_check.review_item_id
                        else {}
                    ),
                },
                settings=settings,
            )
            return await _finalize_result(
                status=ToolExecutionStatus.approval_required,
                resolved_risk=spec.risk_level,
                resolved_version=spec.version,
                error_code="APPROVAL_REQUIRED",
                error_message=approval_check.reason,
                needs_review=True,
                review_item_id=approval_check.review_item_id,
                resolved_idem_key=resolved_idem_key,
            )
        approval_review_id = approval_check.review_item_id

    persisted_failure_outcome: tuple[str, str, dict[str, Any] | None] | None = None

    async def _persist_and_consume_inside_tx(
        output_dict_val: dict[str, Any] | None,
        *,
        consume_approval: bool = True,
        final_status: ToolExecutionStatus = ToolExecutionStatus.succeeded,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        nonlocal persisted_in_handler_tx
        now_done = datetime.now(UTC)
        entry_preview = ToolExecutionAuditRecord(
            execution_id=execution_id,
            organization_id=execution_context.organization_id,
            task_id=execution_context.task_id,
            agent_run_id=execution_context.agent_run_id,
            agent_name=execution_context.agent_name,
            actor_user_id=execution_context.user_id,
            actor_role=execution_context.role.value,
            tool_name=spec.name,
            tool_version=spec.version,
            risk_level=spec.risk_level,
            status=final_status,
            idempotency_key=resolved_idem_key,
            review_item_id=approval_review_id,
            error_code=error_code,
            error_message=error_message,
            duration_ms=max(0, int((time.monotonic() - started_monotonic) * 1000)),
            created_at=now_done,
        )
        if persist_db_audit:
            try:
                shared_rev_id = await _write_tool_persistence_in_tx(
                    session,
                    entry=entry_preview,
                    args_sanitized=sanitized_args_cache,
                    args_hash=request_hash,
                    output_summary=output_dict_val,
                    started_at=started_at_dt,
                    include_bookkeeping_audit=not spec.read_only,
                    write_tool_exec_row=True,
                )
            except Exception as audit_exc:
                logger.exception(
                    "In-tx tool audit persistence failed (tool=%s execution_id=%s)",
                    spec.name,
                    execution_id,
                )
                raise ToolAuditPersistenceError(str(audit_exc)) from audit_exc
            persisted_in_handler_tx = True
            if (
                consume_approval
                and shared_rev_id is not None
                and spec.risk_level == ToolRisk.consequential
            ):
                shared_row = (
                    (
                        await session.execute(
                            sa.select(review_items_table).where(
                                review_items_table.c.id == shared_rev_id,
                                review_items_table.c.organization_id
                                == execution_context.organization_id,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if shared_row is not None:
                    await verify_and_consume_review_approval(
                        session,
                        organization_id=execution_context.organization_id,
                        review_id=shared_rev_id,
                        expected_action_type=shared_row["action_type"],
                        expected_entity_type=shared_row["entity_type"],
                        expected_entity_id=shared_row["entity_id"],
                        live_payload=shared_row["proposed_payload"],
                        executing_actor_id=execution_context.user_id,
                        consume=True,
                        tool_execution_id=execution_id,
                    )

    # Execute domain tool handler inside safe transaction/read-only boundary
    class _WriteTxShortCircuit(Exception):
        def __init__(
            self,
            *,
            status: ToolExecutionStatus,
            output: dict[str, Any] | None = None,
            error_code: str | None = None,
            error_message: str | None = None,
            needs_review: bool = False,
            review_item_id: UUID | None = None,
            idempotent_replay: bool = False,
        ) -> None:
            self.status = status
            self.output = output
            self.error_code = error_code
            self.error_message = error_message
            self.needs_review = needs_review
            self.review_item_id = review_item_id
            self.idempotent_replay = idempotent_replay

    async def _execute_mutating_body() -> dict[str, Any]:
        nonlocal approval_review_id, persisted_failure_outcome
        # Serialize concurrent same-idempotency-key writes on PostgreSQL inside the active write tx
        if spec.supports_idempotency and resolved_idem_key and idempotency_store is None:
            db_idem_in_tx = PostgresToolIdempotencyStore(session)
            idem_status_tx, cached_out_tx = await db_idem_in_tx.lookup(
                organization_id=execution_context.organization_id,
                tool_name=spec.name,
                idempotency_key=resolved_idem_key,
                args_hash=request_hash,
            )
            if idem_status_tx == "conflict":
                raise _WriteTxShortCircuit(
                    status=ToolExecutionStatus.failed,
                    error_code="IDEMPOTENCY_CONFLICT",
                    error_message=(
                        f"Idempotency key '{resolved_idem_key}' reused with conflicting arguments."
                    ),
                )
            if idem_status_tx == "in_progress":
                raise _WriteTxShortCircuit(
                    status=ToolExecutionStatus.failed,
                    error_code="IDEMPOTENCY_IN_PROGRESS",
                    error_message=(
                        f"Execution for idempotency key '{resolved_idem_key}' is already "
                        "in progress."
                    ),
                )
            if idem_status_tx == "match":
                raise _WriteTxShortCircuit(
                    status=ToolExecutionStatus.replayed,
                    output=cached_out_tx,
                    idempotent_replay=True,
                )

        # Re-verify consequential approval inside the write tx to eliminate check->consume TOCTOU
        if spec.risk_level == ToolRisk.consequential:
            assert spec.approval_verifier is not None
            recheck = await spec.approval_verifier(session, validated_input, execution_context)
            if not recheck.approved:
                raise _WriteTxShortCircuit(
                    status=ToolExecutionStatus.approval_required,
                    error_code="APPROVAL_REQUIRED",
                    error_message=recheck.reason,
                    needs_review=True,
                    review_item_id=recheck.review_item_id,
                )
            approval_review_id = recheck.review_item_id

        try:
            raw_out_local = await spec.handler(session, validated_input, execution_context)
        except ToolPersistedFailureError as pfe:
            fail_out_dict: dict[str, Any] | None = None
            if pfe.output is not None:
                fail_validated = spec.output_schema.model_validate(pfe.output)
                fail_out_dict = fail_validated.model_dump(mode="json")
            await _persist_and_consume_inside_tx(
                fail_out_dict,
                consume_approval=False,
                final_status=ToolExecutionStatus.failed,
                error_code=pfe.code,
                error_message=pfe.message,
            )
            persisted_failure_outcome = (pfe.code, pfe.message, fail_out_dict)
            return fail_out_dict or {}
        validated_out_local = spec.output_schema.model_validate(raw_out_local)
        output_dict_local = validated_out_local.model_dump(mode="json")
        await _persist_and_consume_inside_tx(output_dict_local)
        return output_dict_local

    try:
        if spec.read_only:
            proxy: AsyncSession = _ReadOnlyAsyncSessionProxy(session)  # type: ignore[assignment]
            if session.in_transaction():
                # Outer caller owns a read-write tx (e.g. durable workflow step) that must write
                # tool_executions / audit_events / checkpoints; _ReadOnlyAsyncSessionProxy
                # blocks handler writes without poisoning the outer PG transaction as READ ONLY.
                raw_out = await spec.handler(proxy, validated_input, execution_context)
                validated_out = spec.output_schema.model_validate(raw_out)
                output_dict = validated_out.model_dump(mode="json")
            else:
                async with session.begin():
                    await enforce_postgres_read_only_tx(session)
                    raw_out = await spec.handler(proxy, validated_input, execution_context)
                    validated_out = spec.output_schema.model_validate(raw_out)
                    output_dict = validated_out.model_dump(mode="json")
        elif spec.manages_own_transactions:
            handler_ctx = execution_context
            if reserved_exec_id is not None:
                handler_ctx = execution_context.model_copy(
                    update={"tool_execution_id": reserved_exec_id}
                )
            try:
                raw_out = await spec.handler(session, validated_input, handler_ctx)
                validated_out = spec.output_schema.model_validate(raw_out)
                output_dict = validated_out.model_dump(mode="json")
            except ToolPersistedFailureError as pfe:
                fail_out_dict: dict[str, Any] | None = None
                if pfe.output is not None:
                    fail_validated = spec.output_schema.model_validate(pfe.output)
                    fail_out_dict = fail_validated.model_dump(mode="json")
                persisted_failure_outcome = (pfe.code, pfe.message, fail_out_dict)
                output_dict = fail_out_dict or {}
        else:
            if session.in_transaction():
                output_dict = await _execute_mutating_body()
            else:
                async with session.begin():
                    output_dict = await _execute_mutating_body()
    except _WriteTxShortCircuit as sc:
        if session.in_transaction():
            await session.rollback()
        return await _finalize_result(
            status=sc.status,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            output=sc.output,
            error_code=sc.error_code,
            error_message=sc.error_message,
            needs_review=sc.needs_review,
            review_item_id=sc.review_item_id,
            idempotent_replay=sc.idempotent_replay,
            resolved_idem_key=resolved_idem_key,
        )
    except (RelayError, ValueError, ConflictError) as exc:
        if session.in_transaction():
            await session.rollback()
        err_code = exc.code if isinstance(exc, RelayError) else "TOOL_EXECUTION_ERROR"
        err_msg = exc.message if isinstance(exc, RelayError) else str(exc)
        err_status = (
            ToolExecutionStatus.denied
            if isinstance(exc, ForbiddenError)
            else ToolExecutionStatus.failed
        )
        return await _finalize_result(
            status=err_status,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code=err_code,
            error_message=err_msg,
            resolved_idem_key=resolved_idem_key,
        )
    except asyncio.CancelledError:
        await _release_reserved_on_error(
            "EXECUTION_CANCELLED", "Tool execution was cancelled before completion."
        )
        raise
    except ToolAuditPersistenceError as audit_exc:
        if session.in_transaction():
            await session.rollback()
        persisted_in_handler_tx = True
        return await _finalize_result(
            status=ToolExecutionStatus.failed,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="AUDIT_PERSISTENCE_FAILED",
            error_message=f"Tool audit persistence failed: {audit_exc}",
            resolved_idem_key=resolved_idem_key,
        )
    except Exception as exc:
        if session.in_transaction():
            await session.rollback()
        return await _finalize_result(
            status=ToolExecutionStatus.failed,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            error_code="INTERNAL_TOOL_ERROR",
            error_message=f"{exc.__class__.__name__}: {exc}",
            resolved_idem_key=resolved_idem_key,
        )

    if persisted_failure_outcome is not None:
        fail_code, fail_msg, fail_out = persisted_failure_outcome
        return await _finalize_result(
            status=ToolExecutionStatus.failed,
            resolved_risk=spec.risk_level,
            resolved_version=spec.version,
            output=fail_out,
            error_code=fail_code,
            error_message=fail_msg,
            review_item_id=approval_review_id,
            resolved_idem_key=resolved_idem_key,
        )

    result = await _finalize_result(
        status=ToolExecutionStatus.succeeded,
        resolved_risk=spec.risk_level,
        resolved_version=spec.version,
        output=output_dict,
        review_item_id=approval_review_id,
        resolved_idem_key=resolved_idem_key,
    )
    if spec.supports_idempotency and resolved_idem_key and idempotency_store is not None:
        await idempotency_store.put(
            organization_id=execution_context.organization_id,
            tool_name=spec.name,
            tool_version=spec.version,
            idempotency_key=resolved_idem_key,
            request_hash=request_hash,
            result=result,
        )
    return result


def build_default_executor_stores() -> tuple[InMemoryToolIdempotencyStore, InMemoryToolAuditSink]:
    """Convenience constructor for standalone execution/test harnesses."""
    return InMemoryToolIdempotencyStore(), InMemoryToolAuditSink()
