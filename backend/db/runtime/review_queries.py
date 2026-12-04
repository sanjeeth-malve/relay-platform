"""Read-only queries, keyset pagination, evidence assembly, and history for HITL reviews."""

from __future__ import annotations

import base64
import contextlib
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.core.events import sanitize_event_data, sanitize_text
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    accounting_invoices_table,
    bank_transactions_table,
    journal_entries_table,
)
from backend.db.document_extractions import document_extractions_table
from backend.db.documents import documents_table
from backend.db.runtime.tables import (
    agent_runs_table,
    audit_events_table,
    ensure_utc,
    review_information_requests_table,
    review_items_table,
    review_proposal_versions_table,
    task_documents_table,
    task_events_table,
    tasks_table,
    tool_executions_table,
)
from backend.schemas.reviews import (
    ReviewCategory,
    ReviewDetailOut,
    ReviewEvidenceDocumentOut,
    ReviewEvidenceOut,
    ReviewInformationRequestOut,
    ReviewLifecycleStatus,
    ReviewProposalVersionOut,
    ReviewQueuePageOut,
    ReviewRiskLevel,
    get_review_category_policy,
    infer_review_category,
    infer_review_risk_level,
)
from backend.schemas.shared.enums import ReviewStatus

_LEGACY_SENSITIVE_FIELDS: frozenset[str] = frozenset(
    {
        "storage_path",
        "signed_url",
        "download_url",
        "file_bytes",
        "account_number",
        "raw_text",
        "extracted_text",
        "document_content",
        "api_key",
        "secret",
        "token",
        "password",
    }
)


class ReviewGoneError(ConflictError):
    """Raised when a review item or approval is expired, superseded, invalidated, or cancelled."""

    status_code = 410
    code = "REVIEW_GONE"


def _scrub_nested(value: Any, *, key_hint: str | None = None) -> Any:
    if key_hint:
        norm = key_hint.strip().lower()
        is_sensitive = norm in _LEGACY_SENSITIVE_FIELDS or any(
            frag in norm
            for frag in (
                "storage_path",
                "signed_url",
                "download_url",
                "secret",
                "token",
                "password",
                "passwd",
                "api_key",
                "apikey",
                "authorization",
                "private_key",
                "cookie",
                "file_bytes",
            )
        )
        if is_sensitive and norm not in (
            "account_number_last4",
            "last4",
            "idempotency_key",
            "lease_fencing_token",
            "max_tokens",
        ):
            return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _scrub_nested(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_nested(item, key_hint=key_hint) for item in value]
    if isinstance(value, str):
        return sanitize_text(value, max_len=2000)
    return value


def scrub_review_data(data: dict[str, Any] | None) -> dict[str, Any]:
    """Sanitize review evidence/payload dicts while preserving safe non-secret identifiers."""
    if not data:
        return {}
    cleaned = sanitize_event_data(dict(data))
    scrubbed = _scrub_nested(cleaned)
    return scrubbed if isinstance(scrubbed, dict) else {}


def _coerce_uuid(val: Any) -> UUID:
    return val if isinstance(val, UUID) else UUID(str(val))


def _coerce_opt_uuid(val: Any) -> UUID | None:
    return None if val is None else _coerce_uuid(val)


def encode_review_cursor(created_at: datetime, review_id: UUID) -> str:
    ts = ensure_utc(created_at)
    assert ts is not None
    raw = json.dumps({"ts": ts.isoformat(), "id": str(review_id)}, separators=(",", ":")).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_review_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        obj = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        ts = datetime.fromisoformat(str(obj["ts"]))
        if ts.tzinfo is None:
            raise ValueError("missing tz")
        rid = UUID(str(obj["id"]))
        return ensure_utc(ts), rid  # type: ignore[return-value]
    except Exception as exc:
        raise BadRequestError("Invalid review pagination cursor.") from exc


def _project_legacy_review_status(status_str: str) -> ReviewStatus:
    if status_str in (
        ReviewLifecycleStatus.pending.value,
        ReviewLifecycleStatus.claimed.value,
        ReviewLifecycleStatus.information_requested.value,
    ):
        return ReviewStatus.pending
    if status_str in (
        ReviewLifecycleStatus.approved.value,
        ReviewLifecycleStatus.consumed.value,
    ):
        return ReviewStatus.approved
    if status_str == ReviewLifecycleStatus.modified.value:
        return ReviewStatus.modified
    return ReviewStatus.rejected


def row_to_review_item(row: Mapping[str, Any]):
    """Project canonical review_items row onto the frozen wire ReviewItem contract."""
    from backend.schemas.shared.reviews import ReviewItem

    return ReviewItem(
        id=row["id"],
        task_id=row["task_id"] or row["entity_id"],
        kind=row["kind"],
        summary=row["summary"],
        evidence=_scrub_nested(dict(row.get("evidence") or {})),
        suggested_action=row["suggested_action"],
        status=_project_legacy_review_status(str(row["status"])),
        decision=dict(row["decision"]) if row.get("decision") is not None else None,
        decided_by=row.get("decided_by"),
    )


def row_to_review_detail_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    raw_cat = row.get("review_category")
    category = (
        ReviewCategory(str(raw_cat))
        if raw_cat
        and str(raw_cat) != ReviewCategory.general_bookkeeping.value
        and str(raw_cat) in {c.value for c in ReviewCategory}
        else infer_review_category(
            action_type=str(row["action_type"]),
            kind=str(row["kind"]),
            entity_type=str(row["entity_type"]),
        )
    )
    raw_risk = row.get("risk_level")
    risk = (
        ReviewRiskLevel(str(raw_risk))
        if raw_risk and str(raw_risk) in {r.value for r in ReviewRiskLevel}
        else infer_review_risk_level(category)
    )
    perm = str(
        row.get("required_permission") or get_review_category_policy(category).required_permission
    )
    if perm not in ("reviewer", "admin"):
        perm = "reviewer"
    return {
        "id": str(row["id"]),
        "organization_id": str(row["organization_id"]),
        "task_id": str(row["task_id"]) if row.get("task_id") else None,
        "agent_run_id": str(row["agent_run_id"]) if row.get("agent_run_id") else None,
        "source_tool_execution_id": (
            str(row["source_tool_execution_id"]) if row.get("source_tool_execution_id") else None
        ),
        "bookkeeping_review_item_id": (
            str(row["bookkeeping_review_item_id"])
            if row.get("bookkeeping_review_item_id")
            else None
        ),
        "review_category": category.value,
        "kind": row["kind"],
        "action_type": row["action_type"],
        "entity_type": row["entity_type"],
        "entity_id": str(row["entity_id"]),
        "title": str(row.get("title") or row["summary"])[:200],
        "explanation": str(row.get("explanation") or row["summary"]),
        "summary": row["summary"],
        "evidence": _scrub_nested(dict(row.get("evidence") or {})),
        "evidence_refs": [_scrub_nested(r) for r in (row.get("evidence_refs") or [])],
        "suggested_action": row["suggested_action"],
        "proposed_payload": _scrub_nested(dict(row.get("proposed_payload") or {})),
        "proposed_payload_hash": row["proposed_payload_hash"],
        "proposed_version": int(row["proposed_version"]),
        "risk_level": risk.value,
        "required_permission": perm,
        "requested_by": str(row["requested_by"]) if row.get("requested_by") else None,
        "assigned_reviewer_id": (
            str(row["assigned_reviewer_id"]) if row.get("assigned_reviewer_id") else None
        ),
        "claimed_by": str(row["claimed_by"]) if row.get("claimed_by") else None,
        "claimed_at": ensure_utc(row.get("claimed_at")),
        "claim_expires_at": ensure_utc(row.get("claim_expires_at")),
        "status": row["status"],
        "decision": dict(row["decision"]) if row.get("decision") is not None else None,
        "decided_by": str(row["decided_by"]) if row.get("decided_by") else None,
        "decided_at": ensure_utc(row.get("decided_at")),
        "resolved_at": ensure_utc(row.get("resolved_at")),
        "expires_at": ensure_utc(row.get("expires_at")),
        "consumed_at": ensure_utc(row.get("consumed_at")),
        "consumed_by_execution_id": (
            str(row["consumed_by_execution_id"]) if row.get("consumed_by_execution_id") else None
        ),
        "invalidated_at": ensure_utc(row.get("invalidated_at")),
        "invalidated_reason": row.get("invalidated_reason"),
        "predecessor_review_id": (
            str(row["predecessor_review_id"]) if row.get("predecessor_review_id") else None
        ),
        "related_document_ids": [str(x) for x in (row.get("related_document_ids") or [])],
        "created_at": ensure_utc(row.get("created_at")),
        "updated_at": ensure_utc(row.get("updated_at")),
    }


def row_to_review_detail(row: Mapping[str, Any], *, include_policy: bool = True) -> ReviewDetailOut:
    data = row_to_review_detail_dict(row)
    if include_policy:
        data["decision_policy"] = get_review_category_policy(data["review_category"])
    return ReviewDetailOut(**data)


def row_to_proposal_version(row: Mapping[str, Any]) -> ReviewProposalVersionOut:
    return ReviewProposalVersionOut(
        id=_coerce_uuid(row["id"]),
        organization_id=_coerce_uuid(row["organization_id"]),
        review_item_id=_coerce_uuid(row["review_item_id"]),
        predecessor_review_id=_coerce_opt_uuid(row.get("predecessor_review_id")),
        predecessor_version_id=_coerce_opt_uuid(row.get("predecessor_version_id")),
        version_number=int(row["version_number"]),
        action_type=str(row["action_type"]),
        entity_type=str(row["entity_type"]),
        entity_id=_coerce_uuid(row["entity_id"]),
        payload=_scrub_nested(dict(row.get("payload") or {})),
        payload_hash=str(row["payload_hash"]),
        validation_result=_scrub_nested(dict(row.get("validation_result") or {})),
        change_reason=str(row["change_reason"]),
        correction_request=_scrub_nested(row.get("correction_request"))
        if row.get("correction_request") is not None
        else None,
        created_by=_coerce_opt_uuid(row.get("created_by")),
        created_by_role=row.get("created_by_role"),
        source_agent_run_id=_coerce_opt_uuid(row.get("source_agent_run_id")),
        source_tool_execution_id=_coerce_opt_uuid(row.get("source_tool_execution_id")),
        created_at=ensure_utc(row["created_at"]),  # type: ignore[arg-type]
    )


def row_to_info_request(row: Mapping[str, Any]) -> ReviewInformationRequestOut:
    return ReviewInformationRequestOut(
        id=_coerce_uuid(row["id"]),
        organization_id=_coerce_uuid(row["organization_id"]),
        review_item_id=_coerce_uuid(row["review_item_id"]),
        task_id=_coerce_opt_uuid(row.get("task_id")),
        question=sanitize_text(str(row["question"]), max_len=1000),
        required_fields=[str(f) for f in (row.get("required_fields") or [])],
        required_document_kind=row.get("required_document_kind"),
        explanation=sanitize_text(str(row["explanation"]), max_len=1000),
        responder_policy=str(row["responder_policy"]),  # type: ignore[arg-type]
        requested_by=_coerce_uuid(row["requested_by"]),
        requested_by_role=str(row["requested_by_role"]),
        status=str(row["status"]),  # type: ignore[arg-type]
        response_text=(
            sanitize_text(str(row["response_text"]), max_len=2000)
            if row.get("response_text") is not None
            else None
        ),
        response_data=(
            _scrub_nested(dict(row["response_data"]))
            if row.get("response_data") is not None
            else None
        ),
        linked_document_ids=[str(d) for d in (row.get("linked_document_ids") or [])],
        responded_by=_coerce_opt_uuid(row.get("responded_by")),
        responded_by_role=row.get("responded_by_role"),
        responded_at=ensure_utc(row.get("responded_at")),
        validation_notes=row.get("validation_notes"),
        validated_at=ensure_utc(row.get("validated_at")),
        created_at=ensure_utc(row["created_at"]),  # type: ignore[arg-type]
        updated_at=ensure_utc(row["updated_at"]),  # type: ignore[arg-type]
    )


def _build_review_filter_clauses(
    *,
    organization_id: UUID | None,
    status: str | None = None,
    statuses: tuple[str, ...] | None = None,
    task_id: UUID | None = None,
    review_category: str | None = None,
    risk_level: str | None = None,
    assigned_user_id: UUID | None = None,
    claimed_by_user_id: UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> list[Any]:
    clauses: list[Any] = []
    if organization_id is not None:
        clauses.append(review_items_table.c.organization_id == organization_id)
    if status is not None:
        clauses.append(review_items_table.c.status == status)
    if statuses:
        clauses.append(review_items_table.c.status.in_(statuses))
    if task_id is not None:
        clauses.append(review_items_table.c.task_id == task_id)
    if review_category is not None:
        clauses.append(review_items_table.c.review_category == review_category)
    if risk_level is not None:
        clauses.append(review_items_table.c.risk_level == risk_level)
    if assigned_user_id is not None:
        clauses.append(
            sa.or_(
                review_items_table.c.assigned_reviewer_id == assigned_user_id,
                review_items_table.c.claimed_by == assigned_user_id,
            )
        )
    if claimed_by_user_id is not None:
        clauses.append(review_items_table.c.claimed_by == claimed_by_user_id)
    if date_from is not None:
        clauses.append(review_items_table.c.created_at >= ensure_utc(date_from))
    if date_to is not None:
        clauses.append(review_items_table.c.created_at <= ensure_utc(date_to))
    return clauses


async def get_review_item_row(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
) -> Mapping[str, Any] | None:
    clauses: list[Any] = [review_items_table.c.id == review_id]
    if organization_id is not None:
        clauses.append(review_items_table.c.organization_id == organization_id)
    return (await session.execute(sa.select(review_items_table).where(*clauses))).mappings().first()


async def list_review_items(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    status: str | None = None,
    statuses: tuple[str, ...] | None = None,
    task_id: UUID | None = None,
    review_category: str | None = None,
    risk_level: str | None = None,
    assigned_user_id: UUID | None = None,
    claimed_by_user_id: UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    cursor: str | None = None,
    limit: int = 50,
    offset: int = 0,
):
    clauses = _build_review_filter_clauses(
        organization_id=organization_id,
        status=status,
        statuses=statuses,
        task_id=task_id,
        review_category=review_category,
        risk_level=risk_level,
        assigned_user_id=assigned_user_id,
        claimed_by_user_id=claimed_by_user_id,
        date_from=date_from,
        date_to=date_to,
    )
    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(review_items_table).where(*clauses)
            )
        ).scalar_one()
    )
    page_clauses = list(clauses)
    effective_offset = offset
    if cursor is not None:
        cur_ts, cur_id = decode_review_cursor(cursor)
        page_clauses.append(
            sa.or_(
                review_items_table.c.created_at < cur_ts,
                sa.and_(
                    review_items_table.c.created_at == cur_ts,
                    review_items_table.c.id < cur_id,
                ),
            )
        )
        effective_offset = 0

    rows = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(*page_clauses)
                .order_by(review_items_table.c.created_at.desc(), review_items_table.c.id.desc())
                .limit(limit)
                .offset(effective_offset)
            )
        )
        .mappings()
        .all()
    )
    return [row_to_review_item(r) for r in rows], total


async def list_review_queue_keyset(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    status: str | None = None,
    statuses: tuple[str, ...] | None = None,
    task_id: UUID | None = None,
    review_category: str | None = None,
    risk_level: str | None = None,
    assigned_user_id: UUID | None = None,
    claimed_by_user_id: UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> ReviewQueuePageOut:
    """List complete ReviewDetailOut items with stable keyset pagination and zero N+1 queries."""
    capped_limit = min(max(limit, 1), 100)
    clauses = _build_review_filter_clauses(
        organization_id=organization_id,
        status=status,
        statuses=statuses,
        task_id=task_id,
        review_category=review_category,
        risk_level=risk_level,
        assigned_user_id=assigned_user_id,
        claimed_by_user_id=claimed_by_user_id,
        date_from=date_from,
        date_to=date_to,
    )
    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(review_items_table).where(*clauses)
            )
        ).scalar_one()
    )
    page_clauses = list(clauses)
    if cursor is not None:
        cur_ts, cur_id = decode_review_cursor(cursor)
        page_clauses.append(
            sa.or_(
                review_items_table.c.created_at < cur_ts,
                sa.and_(
                    review_items_table.c.created_at == cur_ts,
                    review_items_table.c.id < cur_id,
                ),
            )
        )

    rows = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(*page_clauses)
                .order_by(review_items_table.c.created_at.desc(), review_items_table.c.id.desc())
                .limit(capped_limit + 1)
            )
        )
        .mappings()
        .all()
    )
    has_more = len(rows) > capped_limit
    slice_rows = rows[:capped_limit]
    next_cursor: str | None = None
    if has_more and slice_rows:
        last_row = slice_rows[-1]
        next_cursor = encode_review_cursor(
            ensure_utc(last_row["created_at"]),  # type: ignore[arg-type]
            _coerce_uuid(last_row["id"]),
        )
    return ReviewQueuePageOut(
        items=[row_to_review_detail(r) for r in slice_rows],
        next_cursor=next_cursor,
        has_more=has_more,
        total=total,
        limit=capped_limit,
    )


async def list_review_proposal_versions(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID,
    include_entity_chain: bool = True,
) -> list[ReviewProposalVersionOut]:
    row = await get_review_item_row(session, organization_id=organization_id, review_id=review_id)
    if row is None:
        raise NotFoundError(f"Review item {review_id} was not found.")
    if include_entity_chain:
        stmt = sa.select(review_proposal_versions_table).where(
            review_proposal_versions_table.c.organization_id == organization_id,
            review_proposal_versions_table.c.action_type == row["action_type"],
            review_proposal_versions_table.c.entity_type == row["entity_type"],
            review_proposal_versions_table.c.entity_id == row["entity_id"],
        )
    else:
        stmt = sa.select(review_proposal_versions_table).where(
            review_proposal_versions_table.c.organization_id == organization_id,
            review_proposal_versions_table.c.review_item_id == review_id,
        )
    rows = (
        (
            await session.execute(
                stmt.order_by(
                    review_proposal_versions_table.c.version_number.asc(),
                    review_proposal_versions_table.c.created_at.asc(),
                )
            )
        )
        .mappings()
        .all()
    )
    return [row_to_proposal_version(r) for r in rows]


async def list_review_information_requests(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID | None = None,
    review_ids: list[UUID] | None = None,
) -> list[ReviewInformationRequestOut]:
    clauses: list[Any] = [review_information_requests_table.c.organization_id == organization_id]
    if review_ids:
        clauses.append(review_information_requests_table.c.review_item_id.in_(review_ids))
    elif review_id is not None:
        clauses.append(review_information_requests_table.c.review_item_id == review_id)
    else:
        return []
    rows = (
        (
            await session.execute(
                sa.select(review_information_requests_table)
                .where(*clauses)
                .order_by(
                    review_information_requests_table.c.created_at.asc(),
                    review_information_requests_table.c.id.asc(),
                )
            )
        )
        .mappings()
        .all()
    )
    return [row_to_info_request(r) for r in rows]


async def _load_entity_snapshot(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str,
    entity_id: UUID,
) -> dict[str, Any]:
    if entity_type == "accounting_invoice":
        row = (
            (
                await session.execute(
                    sa.select(accounting_invoices_table).where(
                        accounting_invoices_table.c.organization_id == organization_id,
                        accounting_invoices_table.c.id == entity_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        return _scrub_nested(dict(row)) if row is not None else {}
    if entity_type == "accounting_expense":
        row = (
            (
                await session.execute(
                    sa.select(accounting_expenses_table).where(
                        accounting_expenses_table.c.organization_id == organization_id,
                        accounting_expenses_table.c.id == entity_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        return _scrub_nested(dict(row)) if row is not None else {}
    if entity_type == "bank_transaction":
        row = (
            (
                await session.execute(
                    sa.select(bank_transactions_table).where(
                        bank_transactions_table.c.organization_id == organization_id,
                        bank_transactions_table.c.id == entity_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        return _scrub_nested(dict(row)) if row is not None else {}
    if entity_type == "journal_entry":
        row = (
            (
                await session.execute(
                    sa.select(journal_entries_table).where(
                        journal_entries_table.c.organization_id == organization_id,
                        journal_entries_table.c.id == entity_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        return _scrub_nested(dict(row)) if row is not None else {}
    if entity_type == "document_extraction":
        row = (
            (
                await session.execute(
                    sa.select(document_extractions_table).where(
                        document_extractions_table.c.organization_id == organization_id,
                        document_extractions_table.c.id == entity_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        return _scrub_nested(dict(row)) if row is not None else {}
    if entity_type == "tax_return_draft":
        from backend.db.tax.tables import tax_return_drafts_table

        row = (
            (
                await session.execute(
                    sa.select(tax_return_drafts_table).where(
                        tax_return_drafts_table.c.organization_id == organization_id,
                        tax_return_drafts_table.c.id == entity_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        return _scrub_nested(dict(row)) if row is not None else {}
    return {}


async def get_review_evidence(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID,
) -> ReviewEvidenceOut:
    """Assemble redacted documents, extractions, task/agent/tool context with zero N+1 queries."""
    row = await get_review_item_row(session, organization_id=organization_id, review_id=review_id)
    if row is None:
        raise NotFoundError(f"Review item {review_id} was not found.")

    task_id = _coerce_opt_uuid(row.get("task_id"))
    task_row = None
    if task_id is not None:
        task_row = (
            (
                await session.execute(
                    sa.select(tasks_table).where(
                        tasks_table.c.id == task_id,
                        tasks_table.c.organization_id == organization_id,
                    )
                )
            )
            .mappings()
            .first()
        )

    doc_ids: set[UUID] = set()
    for raw_did in row.get("related_document_ids") or []:
        try:
            doc_ids.add(UUID(str(raw_did)))
        except (ValueError, TypeError):
            continue
    if row["entity_type"] == "document":
        doc_ids.add(_coerce_uuid(row["entity_id"]))
    if task_id is not None:
        td_ids = (
            (
                await session.execute(
                    sa.select(task_documents_table.c.document_id).where(
                        task_documents_table.c.organization_id == organization_id,
                        task_documents_table.c.task_id == task_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        doc_ids.update(_coerce_uuid(d) for d in td_ids)

    entity_snap = await _load_entity_snapshot(
        session,
        organization_id=organization_id,
        entity_type=str(row["entity_type"]),
        entity_id=_coerce_uuid(row["entity_id"]),
    )
    if entity_snap.get("document_id"):
        with contextlib.suppress(ValueError, TypeError):
            doc_ids.add(UUID(str(entity_snap["document_id"])))

    related_docs: list[ReviewEvidenceDocumentOut] = []
    extractions_out: list[dict[str, Any]] = []
    if doc_ids:
        doc_rows = (
            (
                await session.execute(
                    sa.select(
                        documents_table.c.id,
                        documents_table.c.kind,
                        documents_table.c.status,
                        documents_table.c.original_filename,
                        documents_table.c.content_type,
                        documents_table.c.size_bytes,
                        documents_table.c.uploaded_at,
                    ).where(
                        documents_table.c.organization_id == organization_id,
                        documents_table.c.id.in_(list(doc_ids)),
                    )
                )
            )
            .mappings()
            .all()
        )
        related_docs = [
            ReviewEvidenceDocumentOut(
                id=_coerce_uuid(d["id"]),
                kind=str(d["kind"]),
                status=str(d["status"]),
                original_filename=d.get("original_filename"),
                content_type=d.get("content_type"),
                size_bytes=d.get("size_bytes"),
                uploaded_at=ensure_utc(d.get("uploaded_at")),
            )
            for d in doc_rows
        ]
        ext_rows = (
            (
                await session.execute(
                    sa.select(document_extractions_table)
                    .where(
                        document_extractions_table.c.organization_id == organization_id,
                        document_extractions_table.c.document_id.in_(list(doc_ids)),
                    )
                    .order_by(document_extractions_table.c.created_at.desc())
                    .limit(20)
                )
            )
            .mappings()
            .all()
        )
        extractions_out = [
            {
                "id": str(e["id"]),
                "document_id": str(e["document_id"]),
                "doc_type": e["doc_type"],
                "extraction_method": e["extraction_method"],
                "validation_status": e["validation_status"],
                "overall_confidence": (
                    float(e["overall_confidence"])
                    if e.get("overall_confidence") is not None
                    else None
                ),
                "validation_errors": _scrub_nested(list(e.get("validation_errors") or [])),
                "validation_warnings": _scrub_nested(list(e.get("validation_warnings") or [])),
                "extracted_payload": _scrub_nested(dict(e.get("extracted_payload") or {})),
                "correction_history": _scrub_nested(list(e.get("correction_history") or [])),
            }
            for e in ext_rows
        ]

    agent_runs: list[dict[str, Any]] = []
    tool_execs: list[dict[str, Any]] = []
    if task_id is not None:
        run_rows = (
            (
                await session.execute(
                    sa.select(agent_runs_table)
                    .where(
                        agent_runs_table.c.organization_id == organization_id,
                        agent_runs_table.c.task_id == task_id,
                    )
                    .order_by(agent_runs_table.c.started_at.desc())
                    .limit(25)
                )
            )
            .mappings()
            .all()
        )
        agent_runs = [
            {
                "id": str(r["id"]),
                "agent_name": r["agent_name"],
                "step_name": r.get("step_name"),
                "status": r["status"],
                "confidence": float(r["confidence"]),
                "needs_review": bool(r["needs_review"]),
                "started_at": ensure_utc(r.get("started_at")),
                "completed_at": ensure_utc(r.get("completed_at")),
            }
            for r in run_rows
        ]
        tool_rows = (
            (
                await session.execute(
                    sa.select(tool_executions_table)
                    .where(
                        tool_executions_table.c.organization_id == organization_id,
                        tool_executions_table.c.task_id == task_id,
                    )
                    .order_by(tool_executions_table.c.started_at.desc())
                    .limit(50)
                )
            )
            .mappings()
            .all()
        )
        tool_execs = [
            {
                "id": str(t["id"]),
                "tool_name": t["tool_name"],
                "risk_level": t["risk_level"],
                "status": t["status"],
                "idempotent_replay": bool(t["idempotent_replay"]),
                "error_code": t.get("error_code"),
                "started_at": ensure_utc(t.get("started_at")),
                "completed_at": ensure_utc(t.get("completed_at")),
            }
            for t in tool_rows
        ]

    return ReviewEvidenceOut(
        review_id=review_id,
        organization_id=organization_id,
        task_id=task_id,
        task_status=str(task_row["status"]) if task_row is not None else None,
        task_type=str(task_row["type"]) if task_row is not None else None,
        target_period=task_row.get("target_period") if task_row is not None else None,
        related_documents=related_docs,
        extractions=extractions_out,
        agent_runs=agent_runs,
        tool_executions=tool_execs,
        evidence=_scrub_nested(dict(row.get("evidence") or {})),
        evidence_refs=[_scrub_nested(r) for r in (row.get("evidence_refs") or [])],
        entity_snapshot=entity_snap,
    )


async def get_review_history(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID,
) -> dict[str, Any]:
    """Reconstruct complete immutable review history including versions, info requests & events."""
    row = await get_review_item_row(session, organization_id=organization_id, review_id=review_id)
    if row is None:
        raise NotFoundError(f"Review item {review_id} was not found.")

    versions = await list_review_proposal_versions(
        session,
        organization_id=organization_id,
        review_id=review_id,
        include_entity_chain=True,
    )
    chain_review_ids = list({review_id, *(v.review_item_id for v in versions)})
    audit_rows = (
        (
            await session.execute(
                sa.select(audit_events_table)
                .where(
                    audit_events_table.c.organization_id == organization_id,
                    audit_events_table.c.entity_type == "review_item",
                    audit_events_table.c.entity_id.in_(chain_review_ids),
                )
                .order_by(audit_events_table.c.created_at.asc(), audit_events_table.c.seq.asc())
                .limit(250)
            )
        )
        .mappings()
        .all()
    )
    events = [
        {
            "id": str(r["id"]),
            "seq": int(r["seq"]),
            "organization_id": str(r["organization_id"]),
            "task_id": str(r["task_id"]) if r.get("task_id") else None,
            "actor_user_id": str(r["actor_user_id"]) if r.get("actor_user_id") else None,
            "actor_role": r.get("actor_role"),
            "event_type": r["event_type"],
            "entity_type": r["entity_type"],
            "entity_id": str(r["entity_id"]),
            "details": _scrub_nested(dict(r.get("details") or {})),
            "created_at": ensure_utc(r["created_at"]),
        }
        for r in audit_rows
    ]

    consumed_exec = None
    if row.get("consumed_by_execution_id") is not None:
        consumed_exec_row = (
            (
                await session.execute(
                    sa.select(tool_executions_table).where(
                        tool_executions_table.c.id == row["consumed_by_execution_id"],
                        tool_executions_table.c.organization_id == organization_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if consumed_exec_row is not None:
            consumed_exec = _scrub_nested(dict(consumed_exec_row))

    info_reqs = await list_review_information_requests(
        session, organization_id=organization_id, review_ids=chain_review_ids
    )

    task_id = _coerce_opt_uuid(row.get("task_id"))
    task_events: list[dict[str, Any]] = []
    related_tools: list[dict[str, Any]] = []
    final_outcome: str | None = str(row["status"])
    if task_id is not None:
        te_rows = (
            (
                await session.execute(
                    sa.select(task_events_table)
                    .where(
                        task_events_table.c.organization_id == organization_id,
                        task_events_table.c.task_id == task_id,
                    )
                    .order_by(task_events_table.c.id.asc())
                    .limit(100)
                )
            )
            .mappings()
            .all()
        )
        task_events = [
            {
                "id": int(te["id"]),
                "task_seq": int(te["task_seq"]),
                "type": te["type"],
                "event_subtype": te["event_subtype"],
                "data": _scrub_nested(dict(te.get("data") or {})),
                "created_at": ensure_utc(te["created_at"]),
            }
            for te in te_rows
        ]
        tool_rows = (
            (
                await session.execute(
                    sa.select(tool_executions_table)
                    .where(
                        tool_executions_table.c.organization_id == organization_id,
                        sa.or_(
                            tool_executions_table.c.review_item_id == review_id,
                            tool_executions_table.c.task_id == task_id,
                        ),
                    )
                    .order_by(tool_executions_table.c.started_at.asc())
                    .limit(100)
                )
            )
            .mappings()
            .all()
        )
        related_tools = [_scrub_nested(dict(t)) for t in tool_rows]
        t_row = (
            (
                await session.execute(
                    sa.select(tasks_table.c.status).where(
                        tasks_table.c.id == task_id,
                        tasks_table.c.organization_id == organization_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if t_row is not None:
            final_outcome = f"review:{row['status']} / task:{t_row['status']}"

    return {
        "review": row_to_review_detail_dict(row),
        "audit_events": events,
        "consumed_execution": consumed_exec,
        "proposal_versions": [v.model_dump(mode="json") for v in versions],
        "information_requests": [ir.model_dump(mode="json") for ir in info_reqs],
        "tool_executions": related_tools,
        "task_events": task_events,
        "final_outcome": final_outcome,
    }
