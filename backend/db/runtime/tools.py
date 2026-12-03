"""Database repositories for tool executions, durable idempotency, agent runs, audits & actions."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.events import sanitize_event_data, sanitize_text
from backend.db.runtime.tables import (
    acquire_runtime_advisory_lock,
    agent_runs_table,
    audit_events_table,
    compute_payload_sha256,
    ensure_utc,
    is_postgresql_session,
    simulated_actions_table,
    tool_executions_table,
    utcnow,
)
from backend.schemas.shared.agents import SimulatedAction


def _next_audit_seq_fallback(session: AsyncSession) -> sa.Select[Any]:
    return sa.select(sa.func.coalesce(sa.func.max(audit_events_table.c.seq), 0) + 1)


async def record_runtime_audit_event(
    session: AsyncSession,
    *,
    organization_id: UUID,
    actor_user_id: UUID | None,
    actor_role: str | None,
    event_type: str,
    entity_type: str,
    entity_id: UUID,
    details: dict[str, Any] | None = None,
    task_id: UUID | None = None,
    secrets: list[str] | None = None,
) -> UUID:
    """Persist an immutable audit event with deterministic seq tie-breaking."""
    now = utcnow()
    event_id = uuid4()
    cleaned_details = sanitize_event_data(details or {}, extra_secrets=secrets or ())
    if is_postgresql_session(session):
        row = (
            (
                await session.execute(
                    sa.insert(audit_events_table)
                    .values(
                        id=event_id,
                        organization_id=organization_id,
                        task_id=task_id,
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                        event_type=event_type,
                        entity_type=entity_type,
                        entity_id=entity_id,
                        details=cleaned_details,
                        created_at=now,
                    )
                    .returning(audit_events_table.c.id)
                )
            )
            .mappings()
            .one()
        )
        return row["id"]

    next_seq = int((await session.execute(_next_audit_seq_fallback(session))).scalar_one())
    await session.execute(
        sa.insert(audit_events_table).values(
            id=event_id,
            seq=next_seq,
            organization_id=organization_id,
            task_id=task_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            details=cleaned_details,
            created_at=now,
        )
    )
    return event_id


async def list_runtime_audit_events(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    task_id: UUID | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[Any] = [audit_events_table.c.organization_id == organization_id]
    if entity_type is not None:
        clauses.append(audit_events_table.c.entity_type == entity_type)
    if entity_id is not None:
        clauses.append(audit_events_table.c.entity_id == entity_id)
    if task_id is not None:
        clauses.append(audit_events_table.c.task_id == task_id)
    rows = (
        (
            await session.execute(
                sa.select(audit_events_table)
                .where(*clauses)
                .order_by(audit_events_table.c.created_at.asc(), audit_events_table.c.seq.asc())
                .limit(min(max(limit, 1), 500))
            )
        )
        .mappings()
        .all()
    )
    return [
        {
            **dict(r),
            "created_at": ensure_utc(r["created_at"]),
        }
        for r in rows
    ]


async def create_agent_run(
    session: AsyncSession,
    *,
    run_id: UUID | None = None,
    organization_id: UUID,
    task_id: UUID,
    agent_name: str,
    step_name: str | None,
    llm_mode: str,
    model_id: str | None,
    input_summary: dict[str, Any],
    secrets: list[str] | None = None,
) -> UUID:
    now = utcnow()
    resolved_id = run_id or uuid4()
    await session.execute(
        sa.insert(agent_runs_table).values(
            id=resolved_id,
            organization_id=organization_id,
            task_id=task_id,
            agent_name=agent_name,
            step_name=step_name,
            status="running",
            llm_mode=llm_mode,
            model_id=model_id,
            input_summary=sanitize_event_data(input_summary, extra_secrets=secrets or ()),
            output_result=None,
            error_code=None,
            error_message=None,
            confidence=Decimal("1.0000"),
            needs_review=False,
            started_at=now,
            completed_at=None,
            created_at=now,
            updated_at=now,
        )
    )
    return resolved_id


async def complete_agent_run(
    session: AsyncSession,
    *,
    organization_id: UUID,
    run_id: UUID,
    status: str,
    output_result: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    confidence: float = 1.0,
    needs_review: bool = False,
    secrets: list[str] | None = None,
) -> None:
    now = utcnow()
    bounded_conf = max(0.0, min(1.0, float(confidence)))
    cleaned_msg = (
        sanitize_text(error_message, extra_secrets=secrets or ()) if error_message else None
    )
    await session.execute(
        sa.update(agent_runs_table)
        .where(
            agent_runs_table.c.id == run_id,
            agent_runs_table.c.organization_id == organization_id,
        )
        .values(
            status=status,
            output_result=(
                sanitize_event_data(output_result, extra_secrets=secrets or ())
                if output_result is not None
                else None
            ),
            error_code=error_code,
            error_message=cleaned_msg[:500] if cleaned_msg else None,
            confidence=Decimal(f"{bounded_conf:.4f}"),
            needs_review=needs_review,
            completed_at=now,
            updated_at=now,
        )
    )


async def list_agent_runs_for_task(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                sa.select(agent_runs_table)
                .where(
                    agent_runs_table.c.organization_id == organization_id,
                    agent_runs_table.c.task_id == task_id,
                )
                .order_by(agent_runs_table.c.started_at.asc(), agent_runs_table.c.id.asc())
            )
        )
        .mappings()
        .all()
    )
    return [
        {
            **dict(r),
            "confidence": float(r["confidence"]),
            "started_at": ensure_utc(r["started_at"]),
            "completed_at": ensure_utc(r["completed_at"]),
            "created_at": ensure_utc(r["created_at"]),
            "updated_at": ensure_utc(r["updated_at"]),
        }
        for r in rows
    ]


class PostgresToolIdempotencyStore:
    """PostgreSQL-backed tool idempotency cache serialized via advisory lock + partial UNIQUE."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lookup(
        self,
        *,
        organization_id: UUID,
        tool_name: str,
        idempotency_key: str,
        args_hash: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Return ('miss'|'match'|'conflict'|'in_progress', cached_output)."""
        await acquire_runtime_advisory_lock(
            self._session,
            namespace="tool_idempotency",
            scope_key=f"{organization_id}:{tool_name}:{idempotency_key}",
        )
        now = utcnow()
        row = (
            (
                await self._session.execute(
                    sa.select(tool_executions_table)
                    .where(
                        tool_executions_table.c.organization_id == organization_id,
                        tool_executions_table.c.tool_name == tool_name,
                        tool_executions_table.c.idempotency_key == idempotency_key,
                        tool_executions_table.c.status.in_(("started", "succeeded")),
                    )
                    .order_by(
                        tool_executions_table.c.created_at.desc(),
                        tool_executions_table.c.id.desc(),
                    )
                    .limit(1)
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return "miss", None
        if row["status"] == "started":
            res_exp = ensure_utc(row.get("reservation_expires_at"))
            if res_exp is not None and res_exp <= now:
                return "miss", None
            if row["args_hash"] != args_hash:
                return "conflict", None
            return "in_progress", None
        if row["args_hash"] != args_hash:
            return "conflict", None
        output = row["output_summary"]
        return "match", dict(output) if isinstance(output, dict) else output


async def reserve_tool_execution_idempotency(
    session: AsyncSession,
    *,
    execution_id: UUID,
    organization_id: UUID,
    task_id: UUID | None,
    agent_run_id: UUID | None,
    actor_user_id: UUID | None,
    actor_role: str | None,
    agent_name: str | None,
    tool_name: str,
    risk_level: str,
    idempotency_key: str,
    args_sanitized: dict[str, Any],
    args_hash: str,
    started_at: datetime | None = None,
    reservation_ttl_seconds: float = 300.0,
    secrets: list[str] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Reserve an active idempotency slot ('reserved'|'match'|'conflict'|'in_progress')."""
    await acquire_runtime_advisory_lock(
        session,
        namespace="tool_idempotency",
        scope_key=f"{organization_id}:{tool_name}:{idempotency_key}",
    )
    now = utcnow()
    existing = (
        (
            await session.execute(
                sa.select(tool_executions_table)
                .where(
                    tool_executions_table.c.organization_id == organization_id,
                    tool_executions_table.c.tool_name == tool_name,
                    tool_executions_table.c.idempotency_key == idempotency_key,
                    tool_executions_table.c.status.in_(("started", "succeeded")),
                )
                .order_by(
                    tool_executions_table.c.created_at.desc(),
                    tool_executions_table.c.id.desc(),
                )
                .limit(1)
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if existing is not None:
        if existing["status"] == "succeeded":
            if existing["args_hash"] != args_hash:
                return "conflict", None
            out = existing["output_summary"]
            return "match", dict(out) if isinstance(out, dict) else out
        res_exp = ensure_utc(existing.get("reservation_expires_at"))
        if res_exp is not None and res_exp > now:
            if existing["args_hash"] != args_hash:
                return "conflict", None
            return "in_progress", None
        # Stale crashed-worker reservation has expired; release it before reserving fresh slot.
        await session.execute(
            sa.update(tool_executions_table)
            .where(
                tool_executions_table.c.id == existing["id"],
                tool_executions_table.c.status == "started",
            )
            .values(
                status="failed",
                error_code="IDEMPOTENCY_RESERVATION_EXPIRED",
                error_message="Prior tool idempotency reservation expired before completion.",
                reservation_expires_at=None,
                completed_at=now,
            )
        )

    cleaned_args = sanitize_event_data(args_sanitized, extra_secrets=secrets or ())
    expires_at = now + timedelta(seconds=reservation_ttl_seconds)
    try:
        await session.execute(
            sa.insert(tool_executions_table).values(
                id=execution_id,
                organization_id=organization_id,
                task_id=task_id,
                agent_run_id=agent_run_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                agent_name=agent_name,
                tool_name=tool_name,
                risk_level=risk_level,
                idempotency_key=idempotency_key,
                args_hash=args_hash,
                status="started",
                idempotent_replay=False,
                review_item_id=None,
                args_sanitized=cleaned_args,
                output_summary=None,
                error_code=None,
                error_message=None,
                reservation_expires_at=expires_at,
                started_at=ensure_utc(started_at) or now,
                completed_at=None,
                created_at=now,
            )
        )
        return "reserved", None
    except IntegrityError:
        winner = (
            (
                await session.execute(
                    sa.select(tool_executions_table)
                    .where(
                        tool_executions_table.c.organization_id == organization_id,
                        tool_executions_table.c.tool_name == tool_name,
                        tool_executions_table.c.idempotency_key == idempotency_key,
                        tool_executions_table.c.status.in_(("started", "succeeded")),
                    )
                    .order_by(
                        tool_executions_table.c.created_at.desc(),
                        tool_executions_table.c.id.desc(),
                    )
                    .limit(1)
                )
            )
            .mappings()
            .first()
        )
        if winner is None:
            raise
        if winner["args_hash"] != args_hash:
            return "conflict", None
        if winner["status"] == "succeeded":
            out = winner["output_summary"]
            return "match", dict(out) if isinstance(out, dict) else out
        return "in_progress", None


async def finalize_tool_execution_row(
    session: AsyncSession,
    *,
    execution_id: UUID,
    status: str,
    review_item_id: UUID | None = None,
    output_summary: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    completed_at: datetime | None = None,
    secrets: list[str] | None = None,
) -> UUID:
    now = utcnow()
    cleaned_out = (
        sanitize_event_data(output_summary, extra_secrets=secrets or ())
        if output_summary is not None
        else None
    )
    cleaned_err = (
        sanitize_text(error_message, extra_secrets=secrets or ()) if error_message else None
    )
    await session.execute(
        sa.update(tool_executions_table)
        .where(tool_executions_table.c.id == execution_id)
        .values(
            status=status,
            review_item_id=review_item_id,
            output_summary=cleaned_out,
            error_code=error_code,
            error_message=cleaned_err[:500] if cleaned_err else None,
            reservation_expires_at=None,
            completed_at=ensure_utc(completed_at) or now,
        )
    )
    return execution_id


async def record_tool_execution_row(
    session: AsyncSession,
    *,
    execution_id: UUID | None = None,
    organization_id: UUID,
    task_id: UUID | None,
    agent_run_id: UUID | None,
    actor_user_id: UUID | None,
    actor_role: str | None,
    agent_name: str | None,
    tool_name: str,
    risk_level: str,
    idempotency_key: str | None,
    args_sanitized: dict[str, Any],
    args_hash: str | None = None,
    status: str,
    idempotent_replay: bool = False,
    review_item_id: UUID | None = None,
    output_summary: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
    secrets: list[str] | None = None,
) -> UUID:
    now = utcnow()
    exec_id = execution_id or uuid4()
    resolved_hash = args_hash or compute_payload_sha256(args_sanitized)
    cleaned_args = sanitize_event_data(args_sanitized, extra_secrets=secrets or ())
    cleaned_out = (
        sanitize_event_data(output_summary, extra_secrets=secrets or ())
        if output_summary is not None
        else None
    )
    cleaned_err = (
        sanitize_text(error_message, extra_secrets=secrets or ()) if error_message else None
    )
    try:
        await session.execute(
            sa.insert(tool_executions_table).values(
                id=exec_id,
                organization_id=organization_id,
                task_id=task_id,
                agent_run_id=agent_run_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                agent_name=agent_name,
                tool_name=tool_name,
                risk_level=risk_level,
                idempotency_key=idempotency_key,
                args_hash=resolved_hash,
                status=status,
                idempotent_replay=idempotent_replay,
                review_item_id=review_item_id,
                args_sanitized=cleaned_args,
                output_summary=cleaned_out,
                error_code=error_code,
                error_message=cleaned_err[:500] if cleaned_err else None,
                started_at=ensure_utc(started_at) or now,
                completed_at=ensure_utc(completed_at) or now,
                created_at=now,
            )
        )
    except IntegrityError:
        raise
    return exec_id


async def list_tool_executions_for_task(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                sa.select(tool_executions_table)
                .where(
                    tool_executions_table.c.organization_id == organization_id,
                    tool_executions_table.c.task_id == task_id,
                )
                .order_by(
                    tool_executions_table.c.created_at.asc(),
                    tool_executions_table.c.id.asc(),
                )
            )
        )
        .mappings()
        .all()
    )
    return [
        {
            **dict(r),
            "started_at": ensure_utc(r["started_at"]),
            "completed_at": ensure_utc(r["completed_at"]),
            "created_at": ensure_utc(r["created_at"]),
        }
        for r in rows
    ]


def _row_to_simulated_action(row: Mapping[str, Any]) -> SimulatedAction:
    return SimulatedAction(
        id=row["id"],
        organization_id=row["organization_id"],
        task_id=row["task_id"],
        kind=row["kind"],
        payload=dict(row["payload"] or {}),
        status=row["status"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
    )


async def record_simulated_action(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID | None,
    kind: str,
    payload: dict[str, Any],
    created_by: UUID | None = None,
    secrets: list[str] | None = None,
) -> SimulatedAction:
    now = utcnow()
    action_id = uuid4()
    cleaned_payload = sanitize_event_data(payload, extra_secrets=secrets or ())
    row = (
        (
            await session.execute(
                sa.insert(simulated_actions_table)
                .values(
                    id=action_id,
                    organization_id=organization_id,
                    task_id=task_id,
                    kind=kind,
                    payload=cleaned_payload,
                    status="simulated",
                    created_by=created_by,
                    created_at=now,
                )
                .returning(simulated_actions_table)
            )
        )
        .mappings()
        .one()
    )
    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        actor_user_id=created_by,
        actor_role="system" if created_by is None else None,
        event_type="simulated_action.recorded",
        entity_type="simulated_action",
        entity_id=action_id,
        details={"kind": kind, "status": "simulated"},
        secrets=secrets,
    )
    return _row_to_simulated_action(row)


async def list_simulated_actions_for_task(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
) -> list[SimulatedAction]:
    rows = (
        (
            await session.execute(
                sa.select(simulated_actions_table)
                .where(
                    simulated_actions_table.c.organization_id == organization_id,
                    simulated_actions_table.c.task_id == task_id,
                )
                .order_by(
                    simulated_actions_table.c.created_at.asc(),
                    simulated_actions_table.c.id.asc(),
                )
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_simulated_action(r) for r in rows]


async def enforce_postgres_read_only_tx(session: AsyncSession) -> None:
    """Assert DB-level read-only transaction when executing read tools on PostgreSQL."""
    if is_postgresql_session(session):
        await session.execute(sa.text("SET LOCAL TRANSACTION READ ONLY"))
