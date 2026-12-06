"""Shared platform runtime SQLAlchemy Core tables and persistence helpers (Migration 8)."""

from __future__ import annotations

import hashlib
import json
import struct
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.documents import clients_table, documents_table, user_profiles_table

runtime_metadata = sa.MetaData()

# Reference shared base tables cleanly in metadata without redefining columns.
clients_ref = clients_table
user_profiles_ref = user_profiles_table
documents_ref = documents_table

tasks_table = sa.Table(
    "tasks",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("created_by", sa.Uuid(), nullable=True),
    sa.Column("type", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("message", sa.Text(), nullable=True),
    sa.Column("document_ids", JSONB(), nullable=False),
    sa.Column("idempotency_key", sa.Text(), nullable=False),
    sa.Column("request_fingerprint", sa.Text(), nullable=False),
    sa.Column("target_period", sa.Text(), nullable=True),
    sa.Column("plan", JSONB(), nullable=True),
    sa.Column("summary_output", JSONB(), nullable=True),
    sa.Column("error_code", sa.Text(), nullable=True),
    sa.Column("error_message", sa.Text(), nullable=True),
    sa.Column("attempt_count", sa.Integer(), nullable=False),
    sa.Column("max_attempts", sa.Integer(), nullable=False),
    sa.Column("interruption_count", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("max_interruptions", sa.Integer(), nullable=False, server_default="5"),
    sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("locked_by", sa.Text(), nullable=True),
    sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("lease_fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
    sa.Column("cancel_requested", sa.Boolean(), nullable=False),
    sa.Column("cancelled_by", sa.Uuid(), nullable=True),
    sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

task_documents_table = sa.Table(
    "task_documents",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=False),
    sa.Column("document_id", sa.Uuid(), nullable=False),
    sa.Column("position", sa.Integer(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

task_events_table = sa.Table(
    "task_events",
    runtime_metadata,
    sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=False),
    sa.Column("task_seq", sa.Integer(), nullable=False),
    sa.Column("type", sa.Text(), nullable=False),
    sa.Column("event_subtype", sa.Text(), nullable=False),
    sa.Column("data", JSONB(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

agent_runs_table = sa.Table(
    "agent_runs",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=False),
    sa.Column("agent_name", sa.Text(), nullable=False),
    sa.Column("step_name", sa.Text(), nullable=True),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("llm_mode", sa.Text(), nullable=False),
    sa.Column("model_id", sa.Text(), nullable=True),
    sa.Column("input_summary", JSONB(), nullable=False),
    sa.Column("output_result", JSONB(), nullable=True),
    sa.Column("error_code", sa.Text(), nullable=True),
    sa.Column("error_message", sa.Text(), nullable=True),
    sa.Column("confidence", sa.Numeric(5, 4), nullable=False),
    sa.Column("needs_review", sa.Boolean(), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

tool_executions_table = sa.Table(
    "tool_executions",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=True),
    sa.Column("agent_run_id", sa.Uuid(), nullable=True),
    sa.Column("actor_user_id", sa.Uuid(), nullable=True),
    sa.Column("actor_role", sa.Text(), nullable=True),
    sa.Column("agent_name", sa.Text(), nullable=True),
    sa.Column("tool_name", sa.Text(), nullable=False),
    sa.Column("risk_level", sa.Text(), nullable=False),
    sa.Column("idempotency_key", sa.Text(), nullable=True),
    sa.Column("args_hash", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("idempotent_replay", sa.Boolean(), nullable=False),
    sa.Column("review_item_id", sa.Uuid(), nullable=True),
    sa.Column("args_sanitized", JSONB(), nullable=False),
    sa.Column("output_summary", JSONB(), nullable=True),
    sa.Column("error_code", sa.Text(), nullable=True),
    sa.Column("error_message", sa.Text(), nullable=True),
    sa.Column("reservation_expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

review_items_table = sa.Table(
    "review_items",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=True),
    sa.Column("agent_run_id", sa.Uuid(), nullable=True),
    sa.Column("bookkeeping_review_item_id", sa.Uuid(), nullable=True),
    sa.Column("review_category", sa.Text(), nullable=False, server_default="general_bookkeeping"),
    sa.Column("risk_level", sa.Text(), nullable=False, server_default="consequential"),
    sa.Column("required_permission", sa.Text(), nullable=False, server_default="reviewer"),
    sa.Column("kind", sa.Text(), nullable=False),
    sa.Column("action_type", sa.Text(), nullable=False),
    sa.Column("entity_type", sa.Text(), nullable=False),
    sa.Column("entity_id", sa.Uuid(), nullable=False),
    sa.Column("title", sa.Text(), nullable=True),
    sa.Column("explanation", sa.Text(), nullable=True),
    sa.Column("summary", sa.Text(), nullable=False),
    sa.Column("evidence", JSONB(), nullable=False),
    sa.Column("evidence_refs", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    sa.Column("suggested_action", sa.Text(), nullable=False),
    sa.Column("proposed_payload", JSONB(), nullable=False),
    sa.Column("proposed_payload_hash", sa.Text(), nullable=False),
    sa.Column("proposed_version", sa.Integer(), nullable=False),
    sa.Column("source_tool_execution_id", sa.Uuid(), nullable=True),
    sa.Column("predecessor_review_id", sa.Uuid(), nullable=True),
    sa.Column(
        "related_document_ids", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
    ),
    sa.Column("requested_by", sa.Uuid(), nullable=True),
    sa.Column("assigned_reviewer_id", sa.Uuid(), nullable=True),
    sa.Column("claimed_by", sa.Uuid(), nullable=True),
    sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("decision", JSONB(), nullable=True),
    sa.Column("decided_by", sa.Uuid(), nullable=True),
    sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("consumed_by_execution_id", sa.Uuid(), nullable=True),
    sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("invalidated_reason", sa.Text(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

review_proposal_versions_table = sa.Table(
    "review_proposal_versions",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("review_item_id", sa.Uuid(), nullable=False),
    sa.Column("predecessor_review_id", sa.Uuid(), nullable=True),
    sa.Column("predecessor_version_id", sa.Uuid(), nullable=True),
    sa.Column("version_number", sa.Integer(), nullable=False),
    sa.Column("action_type", sa.Text(), nullable=False),
    sa.Column("entity_type", sa.Text(), nullable=False),
    sa.Column("entity_id", sa.Uuid(), nullable=False),
    sa.Column("payload", JSONB(), nullable=False),
    sa.Column("payload_hash", sa.Text(), nullable=False),
    sa.Column("validation_result", JSONB(), nullable=False),
    sa.Column("change_reason", sa.Text(), nullable=False),
    sa.Column("correction_request", JSONB(), nullable=True),
    sa.Column("created_by", sa.Uuid(), nullable=True),
    sa.Column("created_by_role", sa.Text(), nullable=True),
    sa.Column("source_agent_run_id", sa.Uuid(), nullable=True),
    sa.Column("source_tool_execution_id", sa.Uuid(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

review_information_requests_table = sa.Table(
    "review_information_requests",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("review_item_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=True),
    sa.Column("question", sa.Text(), nullable=False),
    sa.Column("required_fields", JSONB(), nullable=False),
    sa.Column("required_document_kind", sa.Text(), nullable=True),
    sa.Column("explanation", sa.Text(), nullable=False),
    sa.Column("responder_policy", sa.Text(), nullable=False),
    sa.Column("requested_by", sa.Uuid(), nullable=False),
    sa.Column("requested_by_role", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("response_text", sa.Text(), nullable=True),
    sa.Column("response_data", JSONB(), nullable=True),
    sa.Column("linked_document_ids", JSONB(), nullable=False),
    sa.Column("responded_by", sa.Uuid(), nullable=True),
    sa.Column("responded_by_role", sa.Text(), nullable=True),
    sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("validation_notes", sa.Text(), nullable=True),
    sa.Column("validated_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

audit_events_table = sa.Table(
    "audit_events",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("seq", sa.BigInteger(), nullable=False),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=True),
    sa.Column("actor_user_id", sa.Uuid(), nullable=True),
    sa.Column("actor_role", sa.Text(), nullable=True),
    sa.Column("event_type", sa.Text(), nullable=False),
    sa.Column("entity_type", sa.Text(), nullable=False),
    sa.Column("entity_id", sa.Uuid(), nullable=False),
    sa.Column("details", JSONB(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

simulated_actions_table = sa.Table(
    "simulated_actions",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=True),
    sa.Column("kind", sa.Text(), nullable=False),
    sa.Column("payload", JSONB(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("created_by", sa.Uuid(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

workflow_checkpoints_table = sa.Table(
    "workflow_checkpoints",
    runtime_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=False),
    sa.Column("workflow_name", sa.Text(), nullable=False),
    sa.Column("step_index", sa.Integer(), nullable=False),
    sa.Column("node_name", sa.Text(), nullable=False),
    sa.Column("state_json", JSONB(), nullable=False),
    sa.Column("state_hash", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def is_postgresql_session(session: AsyncSession) -> bool:
    bind = session.get_bind() if hasattr(session, "get_bind") else None
    return getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"


def _json_default(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()  # type: ignore[union-attr]
    return str(value)


def canonical_json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=_json_default)


def compute_payload_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_dumps(value).encode("utf-8")).hexdigest()


async def acquire_runtime_advisory_lock(
    session: AsyncSession,
    *,
    namespace: str,
    scope_key: str,
) -> None:
    """Acquire a transaction-scoped advisory lock in PostgreSQL."""
    if not is_postgresql_session(session):
        return
    digest = hashlib.blake2b(f"{namespace}:{scope_key}".encode(), digest_size=8).digest()
    key1, key2 = struct.unpack(">ii", digest)
    await session.execute(
        sa.text("SELECT pg_advisory_xact_lock(:k1, :k2)"),
        {"k1": key1, "k2": key2},
    )
