"""Canonical HITL review lifecycle, claiming, versioning, info requests & single-use gates."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from backend.core.events import sanitize_text
from backend.db.bookkeeping.masters import verify_active_actor_profile
from backend.db.bookkeeping.tables import bookkeeping_review_items_table
from backend.db.documents import documents_table, user_profiles_table
from backend.db.runtime.review_queries import (
    ReviewGoneError,
    get_review_evidence,
    get_review_history,
    get_review_item_row,
    list_review_information_requests,
    list_review_items,
    list_review_proposal_versions,
    list_review_queue_keyset,
    row_to_info_request,
    row_to_proposal_version,
    row_to_review_detail,
    row_to_review_item,
    scrub_review_data,
)
from backend.db.runtime.tables import (
    acquire_runtime_advisory_lock,
    compute_payload_sha256,
    ensure_utc,
    is_postgresql_session,
    review_information_requests_table,
    review_items_table,
    review_proposal_versions_table,
    task_documents_table,
    tasks_table,
    utcnow,
)
from backend.db.runtime.tasks import record_task_event
from backend.db.runtime.tools import record_runtime_audit_event
from backend.db.tenancy import verify_staff_org_membership
from backend.schemas.accounting import (
    AccountingInvoiceCorrectionRequest,
    BookkeepingReviewStatus,
    ExpenseClassification,
)
from backend.schemas.reviews import (
    ACTIVE_OPEN_REVIEW_STATUSES,
    GONE_REVIEW_STATUSES,
    ReviewCategory,
    ReviewChangeFieldSpec,
    ReviewInformationRequestOut,
    ReviewLifecycleStatus,
    ReviewRiskLevel,
    get_review_category_policy,
    infer_review_category,
    infer_review_risk_level,
    is_valid_review_transition,
)
from backend.schemas.shared.enums import DocumentStatus, EventType, ReviewStatus, Role, TaskStatus
from backend.schemas.shared.reviews import ReviewDecision, ReviewItem

_OPEN_STATUS_VALUES: tuple[str, ...] = tuple(s.value for s in ACTIVE_OPEN_REVIEW_STATUSES)
_GONE_STATUS_VALUES: frozenset[str] = frozenset(s.value for s in GONE_REVIEW_STATUSES)
_RESUMABLE_BLOCKER_STATUSES: tuple[str, ...] = (
    ReviewLifecycleStatus.pending.value,
    ReviewLifecycleStatus.claimed.value,
    ReviewLifecycleStatus.information_requested.value,
    ReviewLifecycleStatus.changes_requested.value,
)
_APPROVED_COMPAT_VALUES: tuple[str, ...] = (
    ReviewLifecycleStatus.approved.value,
    ReviewLifecycleStatus.modified.value,
)


class _InvoiceReviewEditsModel(AccountingInvoiceCorrectionRequest):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = None


class _ExpenseReviewEditsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expense_classification: ExpenseClassification | None = None
    expense_account_id: UUID | None = None


def _resolve_category_risk_permission(
    *,
    action_type: str,
    kind: str,
    entity_type: str,
    review_category: ReviewCategory | str | None = None,
    risk_level: ReviewRiskLevel | str | None = None,
    required_permission: str | None = None,
) -> tuple[str, str, str]:
    category = (
        ReviewCategory(str(review_category))
        if review_category is not None
        else infer_review_category(action_type=action_type, kind=kind, entity_type=entity_type)
    )
    risk = (
        ReviewRiskLevel(str(risk_level))
        if risk_level is not None
        else infer_review_risk_level(category)
    )
    perm = str(required_permission or get_review_category_policy(category).required_permission)
    if perm not in ("reviewer", "admin"):
        raise BadRequestError(f"Unsupported review permission requirement '{perm}'.")
    return category.value, risk.value, perm


def _assert_required_permission(row: Mapping[str, Any], *, actor_role: str) -> None:
    req_perm = str(row.get("required_permission") or "reviewer")
    if req_perm == "admin" and actor_role != Role.admin.value:
        raise ForbiddenError("This review item requires admin authorization.")


def _assert_not_self_actor(row: Mapping[str, Any], *, actor_user_id: UUID, action: str) -> None:
    if row.get("requested_by") is not None and row["requested_by"] == actor_user_id:
        raise ForbiddenError(f"Review requester cannot {action} their own request.")


def _assert_not_claimed_by_other(
    row: Mapping[str, Any],
    *,
    actor_user_id: UUID,
    now: datetime,
    allow_admin_override: bool = False,
    actor_role: str | None = None,
) -> None:
    if row["status"] != ReviewLifecycleStatus.claimed.value:
        return
    claimed_by = row.get("claimed_by")
    claim_exp = ensure_utc(row.get("claim_expires_at"))
    if (
        claimed_by is not None
        and claimed_by != actor_user_id
        and (claim_exp is None or claim_exp > now)
    ):
        if allow_admin_override and actor_role == Role.admin.value:
            return
        raise ConflictError(
            f"Review item {row['id']} is currently claimed by another reviewer"
            + (f" until {claim_exp.isoformat()}." if claim_exp is not None else ".")
        )


def _assert_version_and_hash(
    row: Mapping[str, Any],
    *,
    expected_version: int | None = None,
    expected_payload_hash: str | None = None,
) -> None:
    current_version = int(row["proposed_version"])
    if expected_version is not None and current_version != expected_version:
        raise ConflictError(
            f"Stale review version: expected version {expected_version}, "
            f"current is {current_version}."
        )
    if (
        expected_payload_hash is not None
        and str(row["proposed_payload_hash"]) != expected_payload_hash
    ):
        raise ConflictError(
            "Stale proposed_payload_hash: the review proposal has changed since it was loaded."
        )


async def _get_latest_proposal_version_row(
    session: AsyncSession,
    *,
    organization_id: UUID,
    action_type: str,
    entity_type: str,
    entity_id: UUID,
) -> Mapping[str, Any] | None:
    return (
        (
            await session.execute(
                sa.select(review_proposal_versions_table)
                .where(
                    review_proposal_versions_table.c.organization_id == organization_id,
                    review_proposal_versions_table.c.action_type == action_type,
                    review_proposal_versions_table.c.entity_type == entity_type,
                    review_proposal_versions_table.c.entity_id == entity_id,
                )
                .order_by(
                    review_proposal_versions_table.c.version_number.desc(),
                    review_proposal_versions_table.c.created_at.desc(),
                )
                .limit(1)
            )
        )
        .mappings()
        .first()
    )


async def _insert_proposal_version(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_item_id: UUID,
    predecessor_review_id: UUID | None,
    predecessor_version_id: UUID | None,
    version_number: int,
    action_type: str,
    entity_type: str,
    entity_id: UUID,
    payload: dict[str, Any],
    payload_hash: str,
    validation_result: dict[str, Any] | None = None,
    change_reason: str = "Initial proposal",
    correction_request: dict[str, Any] | list[Any] | None = None,
    created_by: UUID | None = None,
    created_by_role: str | None = None,
    source_agent_run_id: UUID | None = None,
    source_tool_execution_id: UUID | None = None,
    created_at: datetime | None = None,
) -> Mapping[str, Any]:
    ts = ensure_utc(created_at) or utcnow()
    version_id = uuid4()
    return (
        (
            await session.execute(
                sa.insert(review_proposal_versions_table)
                .values(
                    id=version_id,
                    organization_id=organization_id,
                    review_item_id=review_item_id,
                    predecessor_review_id=predecessor_review_id,
                    predecessor_version_id=predecessor_version_id,
                    version_number=version_number,
                    action_type=action_type,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    payload=dict(payload),
                    payload_hash=payload_hash,
                    validation_result=scrub_review_data(dict(validation_result or {})),
                    change_reason=sanitize_text(change_reason, max_len=500) or "Proposal update",
                    correction_request=correction_request,
                    created_by=created_by,
                    created_by_role=created_by_role,
                    source_agent_run_id=source_agent_run_id,
                    source_tool_execution_id=source_tool_execution_id,
                    created_at=ts,
                )
                .returning(review_proposal_versions_table)
            )
        )
        .mappings()
        .one()
    )


async def _mark_row_expired_in_tx(
    session: AsyncSession,
    *,
    row: Mapping[str, Any],
    now: datetime,
    reason: str = "review_decision_ttl_elapsed",
) -> None:
    review_id = row["id"]
    org_id = row["organization_id"]
    await session.execute(
        sa.update(review_items_table)
        .where(review_items_table.c.id == review_id)
        .values(
            status=ReviewLifecycleStatus.expired.value,
            claimed_by=None,
            claimed_at=None,
            claim_expires_at=None,
            invalidated_at=now,
            resolved_at=now,
            invalidated_reason=reason,
            updated_at=now,
        )
    )
    await session.execute(
        sa.update(review_information_requests_table)
        .where(
            review_information_requests_table.c.review_item_id == review_id,
            review_information_requests_table.c.organization_id == org_id,
            review_information_requests_table.c.status == "open",
        )
        .values(status="expired", updated_at=now)
    )
    await record_runtime_audit_event(
        session,
        organization_id=org_id,
        task_id=row.get("task_id"),
        actor_user_id=None,
        actor_role="system",
        event_type="review.expired",
        entity_type="review_item",
        entity_id=review_id,
        details={"reason": reason, "previous_status": row["status"]},
    )


async def _load_locked_review_for_org(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
) -> tuple[UUID, Mapping[str, Any]]:
    scope_row = (
        (
            await session.execute(
                sa.select(review_items_table.c.organization_id).where(
                    review_items_table.c.id == review_id
                )
            )
        )
        .mappings()
        .first()
    )
    if scope_row is None or (
        organization_id is not None and scope_row["organization_id"] != organization_id
    ):
        raise NotFoundError(f"Review item {review_id} was not found.")

    target_org_id: UUID = scope_row["organization_id"]
    await acquire_runtime_advisory_lock(
        session,
        namespace="review_items",
        scope_key=str(target_org_id),
    )
    row = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.organization_id == target_org_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Review item {review_id} was not found.")
    return target_org_id, row


async def _assert_parent_task_active_for_review(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID | None,
    review_id: UUID,
    allow_waiting_input: bool = False,
) -> Mapping[str, Any] | None:
    if task_id is None:
        return None
    task_row = (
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
    if task_row is None:
        raise ConflictError(f"Parent task {task_id} for review {review_id} was not found.")
    if task_row["status"] == TaskStatus.cancelled.value or bool(task_row["cancel_requested"]):
        raise ReviewGoneError(
            f"Cannot operate on review item {review_id} because parent task {task_id} "
            "is cancelled or pending cancellation."
        )
    if task_row["status"] in (TaskStatus.completed.value, TaskStatus.failed.value):
        raise ConflictError(
            f"Cannot operate on review item {review_id} because parent task {task_id} "
            f"is in terminal state {task_row['status']}."
        )
    if not allow_waiting_input and task_row["status"] == TaskStatus.waiting_input.value:
        raise ConflictError(
            f"Review item {review_id} is awaiting requested information before decisions."
        )
    return task_row


async def _sync_linked_bk_review(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bk_id: UUID | None,
    status_value: str,
    decision: dict[str, Any],
    decided_by: UUID,
    now: datetime,
) -> None:
    if bk_id is None:
        return
    if status_value not in (
        BookkeepingReviewStatus.approved.value,
        BookkeepingReviewStatus.rejected.value,
        BookkeepingReviewStatus.modified.value,
    ):
        return
    await session.execute(
        sa.update(bookkeeping_review_items_table)
        .where(
            bookkeeping_review_items_table.c.id == bk_id,
            bookkeeping_review_items_table.c.organization_id == organization_id,
            bookkeeping_review_items_table.c.status == BookkeepingReviewStatus.pending.value,
        )
        .values(
            status=status_value,
            decision=dict(decision),
            decided_by=decided_by,
            decided_at=now,
            updated_at=now,
        )
    )


async def _maybe_resume_waiting_task(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID | None,
    now: datetime,
    reason: str = "all_reviews_decided",
    from_statuses: tuple[str, ...] = (TaskStatus.waiting_approval.value,),
) -> bool:
    if task_id is None:
        return False
    remaining_open = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(review_items_table)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.task_id == task_id,
                    review_items_table.c.status.in_(_RESUMABLE_BLOCKER_STATUSES),
                )
            )
        ).scalar_one()
    )
    if remaining_open != 0:
        return False
    resumed_row = (
        (
            await session.execute(
                sa.update(tasks_table)
                .where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == organization_id,
                    tasks_table.c.status.in_(from_statuses),
                    tasks_table.c.cancel_requested.is_(False),
                )
                .values(
                    status=TaskStatus.queued.value,
                    next_run_at=now,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    updated_at=now,
                )
                .returning(tasks_table.c.id)
            )
        )
        .mappings()
        .first()
    )
    if resumed_row is None:
        return False
    await record_task_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        event_type=EventType.task_status,
        event_subtype="task.queued",
        data={"task_id": str(task_id), "status": TaskStatus.queued.value, "reason": reason},
    )
    return True


async def _enqueue_task_for_reprocessing(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID | None,
    now: datetime,
    reason: str,
    from_statuses: tuple[str, ...],
) -> bool:
    if task_id is None:
        return False
    # Never auto-resume while another open information request is still awaiting external input.
    info_blockers = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(review_items_table)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.task_id == task_id,
                    review_items_table.c.status
                    == ReviewLifecycleStatus.information_requested.value,
                )
            )
        ).scalar_one()
    )
    if info_blockers > 0:
        return False
    resumed_row = (
        (
            await session.execute(
                sa.update(tasks_table)
                .where(
                    tasks_table.c.id == task_id,
                    tasks_table.c.organization_id == organization_id,
                    tasks_table.c.status.in_(from_statuses),
                    tasks_table.c.cancel_requested.is_(False),
                )
                .values(
                    status=TaskStatus.queued.value,
                    next_run_at=now,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    updated_at=now,
                )
                .returning(tasks_table.c.id)
            )
        )
        .mappings()
        .first()
    )
    if resumed_row is None:
        return False
    await record_task_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        event_type=EventType.task_status,
        event_subtype="task.queued",
        data={"task_id": str(task_id), "status": TaskStatus.queued.value, "reason": reason},
    )
    return True


async def create_or_get_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID,
    action_type: str,
    entity_type: str,
    entity_id: UUID,
    kind: str,
    summary: str,
    evidence: dict[str, Any],
    suggested_action: str,
    proposed_payload: dict[str, Any],
    requested_by: UUID | None = None,
    assigned_reviewer_id: UUID | None = None,
    task_id: UUID | None = None,
    agent_run_id: UUID | None = None,
    bookkeeping_review_item_id: UUID | None = None,
    ttl_hours: float | None = 168.0,
    review_category: ReviewCategory | str | None = None,
    risk_level: ReviewRiskLevel | str | None = None,
    required_permission: str | None = None,
    title: str | None = None,
    explanation: str | None = None,
    source_tool_execution_id: UUID | None = None,
    predecessor_review_id: UUID | None = None,
    related_document_ids: list[UUID | str] | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
    validation_result: dict[str, Any] | None = None,
    change_reason: str = "Initial AI proposal",
) -> tuple[Mapping[str, Any], bool]:
    """Create or idempotently reuse an active review item with immutable proposal versioning."""
    await acquire_runtime_advisory_lock(
        session,
        namespace="review_items",
        scope_key=str(organization_id),
    )
    cat_val, risk_val, perm_val = _resolve_category_risk_permission(
        action_type=action_type,
        kind=kind,
        entity_type=entity_type,
        review_category=review_category,
        risk_level=risk_level,
        required_permission=required_permission,
    )
    stored_payload = dict(proposed_payload)
    payload_hash = compute_payload_sha256(stored_payload)
    now = utcnow()
    expires_at = now + timedelta(hours=ttl_hours) if ttl_hours is not None else None
    clean_evidence = scrub_review_data(dict(evidence))
    doc_id_list = [str(d) for d in (related_document_ids or [])]
    clean_refs = [scrub_review_data(dict(ref)) for ref in (evidence_refs or [])]

    existing = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.action_type == action_type,
                    review_items_table.c.entity_type == entity_type,
                    review_items_table.c.entity_id == entity_id,
                    review_items_table.c.status.in_(_OPEN_STATUS_VALUES),
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    resolved_predecessor_review_id = predecessor_review_id
    if existing is not None:
        exp_at = ensure_utc(existing.get("expires_at"))
        if exp_at is not None and exp_at <= now:
            await _mark_row_expired_in_tx(
                session, row=existing, now=now, reason="superseded_after_ttl_expiry"
            )
            resolved_predecessor_review_id = existing["id"]
        elif existing["proposed_payload_hash"] == payload_hash:
            return existing, False
        else:
            await session.execute(
                sa.update(review_items_table)
                .where(review_items_table.c.id == existing["id"])
                .values(
                    status=ReviewLifecycleStatus.superseded.value,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    invalidated_at=now,
                    resolved_at=now,
                    invalidated_reason="superseded_by_modified_payload",
                    updated_at=now,
                )
            )
            await session.execute(
                sa.update(review_information_requests_table)
                .where(
                    review_information_requests_table.c.review_item_id == existing["id"],
                    review_information_requests_table.c.organization_id == organization_id,
                    review_information_requests_table.c.status == "open",
                )
                .values(status="cancelled", updated_at=now)
            )
            resolved_predecessor_review_id = existing["id"]
            await record_runtime_audit_event(
                session,
                organization_id=organization_id,
                task_id=task_id or existing.get("task_id"),
                actor_user_id=requested_by,
                actor_role="system",
                event_type="review.superseded",
                entity_type="review_item",
                entity_id=existing["id"],
                details={
                    "reason": "superseded_by_modified_payload",
                    "action_type": action_type,
                    "previous_version": int(existing["proposed_version"]),
                },
            )

    prev_ver_row = await _get_latest_proposal_version_row(
        session,
        organization_id=organization_id,
        action_type=action_type,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    max_item_ver = int(
        (
            await session.execute(
                sa.select(
                    sa.func.coalesce(sa.func.max(review_items_table.c.proposed_version), 0)
                ).where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.action_type == action_type,
                    review_items_table.c.entity_type == entity_type,
                    review_items_table.c.entity_id == entity_id,
                )
            )
        ).scalar_one()
    )
    max_hist_ver = int(prev_ver_row["version_number"]) if prev_ver_row is not None else 0
    next_version = max(max_item_ver, max_hist_ver) + 1

    review_id = uuid4()
    try:
        created = (
            (
                await session.execute(
                    sa.insert(review_items_table)
                    .values(
                        id=review_id,
                        organization_id=organization_id,
                        task_id=task_id,
                        agent_run_id=agent_run_id,
                        bookkeeping_review_item_id=bookkeeping_review_item_id,
                        review_category=cat_val,
                        risk_level=risk_val,
                        required_permission=perm_val,
                        kind=kind,
                        action_type=action_type,
                        entity_type=entity_type,
                        entity_id=entity_id,
                        title=title or summary[:120],
                        explanation=explanation or summary,
                        summary=summary,
                        evidence=clean_evidence,
                        evidence_refs=clean_refs,
                        suggested_action=suggested_action,
                        proposed_payload=stored_payload,
                        proposed_payload_hash=payload_hash,
                        proposed_version=next_version,
                        source_tool_execution_id=source_tool_execution_id,
                        predecessor_review_id=resolved_predecessor_review_id,
                        related_document_ids=doc_id_list,
                        requested_by=requested_by,
                        assigned_reviewer_id=assigned_reviewer_id,
                        claimed_by=None,
                        claimed_at=None,
                        claim_expires_at=None,
                        status=ReviewLifecycleStatus.pending.value,
                        decision=None,
                        decided_by=None,
                        decided_at=None,
                        resolved_at=None,
                        expires_at=expires_at,
                        consumed_at=None,
                        consumed_by_execution_id=None,
                        invalidated_at=None,
                        invalidated_reason=None,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(review_items_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError:
        winner = (
            (
                await session.execute(
                    sa.select(review_items_table).where(
                        review_items_table.c.organization_id == organization_id,
                        review_items_table.c.action_type == action_type,
                        review_items_table.c.entity_type == entity_type,
                        review_items_table.c.entity_id == entity_id,
                        review_items_table.c.status.in_(_OPEN_STATUS_VALUES),
                    )
                )
            )
            .mappings()
            .first()
        )
        if winner is not None:
            return winner, False
        raise

    await _insert_proposal_version(
        session,
        organization_id=organization_id,
        review_item_id=review_id,
        predecessor_review_id=resolved_predecessor_review_id,
        predecessor_version_id=prev_ver_row["id"] if prev_ver_row is not None else None,
        version_number=next_version,
        action_type=action_type,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=stored_payload,
        payload_hash=payload_hash,
        validation_result=validation_result,
        change_reason=change_reason,
        created_by=requested_by,
        created_by_role="system" if requested_by is None else None,
        source_agent_run_id=agent_run_id,
        source_tool_execution_id=source_tool_execution_id,
        created_at=now,
    )

    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=task_id,
        actor_user_id=requested_by,
        actor_role=None,
        event_type="review.created",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "action_type": action_type,
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "review_category": cat_val,
            "risk_level": risk_val,
            "proposed_version": next_version,
            "predecessor_review_id": (
                str(resolved_predecessor_review_id) if resolved_predecessor_review_id else None
            ),
        },
    )
    if task_id is not None:
        await record_task_event(
            session,
            organization_id=organization_id,
            task_id=task_id,
            event_type=EventType.review_required,
            event_subtype="review.required",
            data={
                "review_id": str(review_id),
                "action_type": action_type,
                "entity_type": entity_type,
                "entity_id": str(entity_id),
                "review_category": cat_val,
                "proposed_version": next_version,
                "summary": summary,
            },
        )
    return created, True


async def supersede_review_with_new_proposal(
    session: AsyncSession,
    *,
    organization_id: UUID,
    predecessor_review_id: UUID,
    new_proposed_payload: dict[str, Any],
    summary: str | None = None,
    explanation: str | None = None,
    evidence: dict[str, Any] | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
    validation_result: dict[str, Any] | None = None,
    change_reason: str = "Corrective reprocessing updated proposal",
    correction_request: dict[str, Any] | list[Any] | None = None,
    created_by: UUID | None = None,
    created_by_role: str | None = "system",
    agent_run_id: UUID | None = None,
    source_tool_execution_id: UUID | None = None,
    related_document_ids: list[UUID | str] | None = None,
    ttl_hours: float | None = 168.0,
) -> Mapping[str, Any]:
    """Supersede an open or changes_requested review atomically with an immutable v+1 proposal."""
    target_org_id, pred_row = await _load_locked_review_for_org(
        session, organization_id=organization_id, review_id=predecessor_review_id
    )
    if pred_row["consumed_at"] is not None:
        raise ConflictError(
            f"Cannot supersede already consumed review item {predecessor_review_id}."
        )
    pred_status = str(pred_row["status"])
    if pred_status in _GONE_STATUS_VALUES or pred_status in (
        ReviewLifecycleStatus.rejected.value,
        ReviewLifecycleStatus.consumed.value,
    ):
        raise ReviewGoneError(
            f"Review item {predecessor_review_id} cannot be superseded from status {pred_status}."
        )
    if pred_status in _APPROVED_COMPAT_VALUES:
        raise ConflictError(
            f"Review item {predecessor_review_id} is already {pred_status} "
            "and cannot be superseded."
        )

    now = utcnow()
    await _assert_parent_task_active_for_review(
        session,
        organization_id=target_org_id,
        task_id=pred_row.get("task_id"),
        review_id=predecessor_review_id,
        allow_waiting_input=True,
    )
    await session.execute(
        sa.update(review_items_table)
        .where(review_items_table.c.id == predecessor_review_id)
        .values(
            status=ReviewLifecycleStatus.superseded.value,
            claimed_by=None,
            claimed_at=None,
            claim_expires_at=None,
            invalidated_at=now,
            resolved_at=now,
            invalidated_reason="superseded_by_reprocessed_proposal",
            updated_at=now,
        )
    )
    await session.execute(
        sa.update(review_information_requests_table)
        .where(
            review_information_requests_table.c.review_item_id == predecessor_review_id,
            review_information_requests_table.c.organization_id == target_org_id,
            review_information_requests_table.c.status == "open",
        )
        .values(status="cancelled", updated_at=now)
    )

    action_type = str(pred_row["action_type"])
    entity_type = str(pred_row["entity_type"])
    entity_id = pred_row["entity_id"]
    prev_ver_row = await _get_latest_proposal_version_row(
        session,
        organization_id=target_org_id,
        action_type=action_type,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    max_item_ver = int(
        (
            await session.execute(
                sa.select(
                    sa.func.coalesce(sa.func.max(review_items_table.c.proposed_version), 0)
                ).where(
                    review_items_table.c.organization_id == target_org_id,
                    review_items_table.c.action_type == action_type,
                    review_items_table.c.entity_type == entity_type,
                    review_items_table.c.entity_id == entity_id,
                )
            )
        ).scalar_one()
    )
    next_version = max(max_item_ver, int(prev_ver_row["version_number"]) if prev_ver_row else 0) + 1
    stored_payload = dict(new_proposed_payload)
    payload_hash = compute_payload_sha256(stored_payload)
    expires_at = now + timedelta(hours=ttl_hours) if ttl_hours is not None else None
    merged_docs = list(
        dict.fromkeys(
            [str(d) for d in (pred_row.get("related_document_ids") or [])]
            + [str(d) for d in (related_document_ids or [])]
        )
    )
    new_id = uuid4()
    new_row = (
        (
            await session.execute(
                sa.insert(review_items_table)
                .values(
                    id=new_id,
                    organization_id=target_org_id,
                    task_id=pred_row.get("task_id"),
                    agent_run_id=agent_run_id or pred_row.get("agent_run_id"),
                    bookkeeping_review_item_id=pred_row.get("bookkeeping_review_item_id"),
                    review_category=pred_row.get("review_category") or "general_bookkeeping",
                    risk_level=pred_row.get("risk_level") or "consequential",
                    required_permission=pred_row.get("required_permission") or "reviewer",
                    kind=pred_row["kind"],
                    action_type=action_type,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    title=pred_row.get("title"),
                    explanation=explanation or pred_row.get("explanation") or pred_row["summary"],
                    summary=summary or pred_row["summary"],
                    evidence=(
                        scrub_review_data(dict(evidence))
                        if evidence is not None
                        else dict(pred_row.get("evidence") or {})
                    ),
                    evidence_refs=(
                        [scrub_review_data(dict(ref)) for ref in evidence_refs]
                        if evidence_refs is not None
                        else list(pred_row.get("evidence_refs") or [])
                    ),
                    suggested_action=pred_row["suggested_action"],
                    proposed_payload=stored_payload,
                    proposed_payload_hash=payload_hash,
                    proposed_version=next_version,
                    source_tool_execution_id=source_tool_execution_id,
                    predecessor_review_id=predecessor_review_id,
                    related_document_ids=merged_docs,
                    requested_by=pred_row.get("requested_by"),
                    assigned_reviewer_id=pred_row.get("assigned_reviewer_id"),
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    status=ReviewLifecycleStatus.pending.value,
                    decision=None,
                    decided_by=None,
                    decided_at=None,
                    resolved_at=None,
                    expires_at=expires_at,
                    consumed_at=None,
                    consumed_by_execution_id=None,
                    invalidated_at=None,
                    invalidated_reason=None,
                    created_at=now,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )

    await _insert_proposal_version(
        session,
        organization_id=target_org_id,
        review_item_id=new_id,
        predecessor_review_id=predecessor_review_id,
        predecessor_version_id=prev_ver_row["id"] if prev_ver_row is not None else None,
        version_number=next_version,
        action_type=action_type,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=stored_payload,
        payload_hash=payload_hash,
        validation_result=validation_result,
        change_reason=change_reason,
        correction_request=correction_request or pred_row.get("decision"),
        created_by=created_by,
        created_by_role=created_by_role,
        source_agent_run_id=agent_run_id,
        source_tool_execution_id=source_tool_execution_id,
        created_at=now,
    )
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=pred_row.get("task_id"),
        actor_user_id=created_by,
        actor_role=created_by_role,
        event_type="review.superseded",
        entity_type="review_item",
        entity_id=predecessor_review_id,
        details={
            "superseded_by": str(new_id),
            "new_version": next_version,
            "reason": change_reason,
        },
    )
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=pred_row.get("task_id"),
        actor_user_id=created_by,
        actor_role=created_by_role,
        event_type="review.created",
        entity_type="review_item",
        entity_id=new_id,
        details={
            "predecessor_review_id": str(predecessor_review_id),
            "proposed_version": next_version,
            "reason": change_reason,
        },
    )
    if pred_row.get("task_id") is not None:
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=pred_row["task_id"],
            event_type=EventType.review_required,
            event_subtype="review.revised",
            data={
                "review_id": str(new_id),
                "predecessor_review_id": str(predecessor_review_id),
                "proposed_version": next_version,
                "action_type": action_type,
                "summary": new_row["summary"],
            },
        )
    return new_row


async def claim_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    reviewer_id: UUID,
    actor_role: str,
    ttl_minutes: int = 30,
    expected_version: int | None = None,
) -> Mapping[str, Any]:
    """Claim an open pending review item exclusively for a staff reviewer."""
    target_org_id, row = await _load_locked_review_for_org(
        session, organization_id=organization_id, review_id=review_id
    )
    await verify_active_actor_profile(
        session,
        organization_id=target_org_id,
        actor_user_id=reviewer_id,
        actor_role=actor_role,
        action="claim review item",
        require_staff=True,
    )
    _assert_required_permission(row, actor_role=actor_role)
    _assert_not_self_actor(row, actor_user_id=reviewer_id, action="claim")

    now = utcnow()
    expires_at = ensure_utc(row.get("expires_at"))
    if expires_at is not None and expires_at <= now:
        await _mark_row_expired_in_tx(session, row=row, now=now)
        raise ReviewGoneError(f"Review item {review_id} expired at {expires_at.isoformat()}.")

    status_str = str(row["status"])
    if status_str in _GONE_STATUS_VALUES:
        raise ReviewGoneError(f"Review item {review_id} is no longer active (status={status_str}).")
    if status_str not in (ReviewLifecycleStatus.pending.value, ReviewLifecycleStatus.claimed.value):
        raise ConflictError(f"Cannot claim review item {review_id} from status '{status_str}'.")

    _assert_not_claimed_by_other(row, actor_user_id=reviewer_id, now=now)
    _assert_version_and_hash(row, expected_version=expected_version)
    await _assert_parent_task_active_for_review(
        session,
        organization_id=target_org_id,
        task_id=row.get("task_id"),
        review_id=review_id,
        allow_waiting_input=False,
    )

    claim_expires_at = now + timedelta(minutes=max(1, ttl_minutes))
    updated = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(review_items_table.c.id == review_id)
                .values(
                    status=ReviewLifecycleStatus.claimed.value,
                    claimed_by=reviewer_id,
                    claimed_at=now,
                    claim_expires_at=claim_expires_at,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=row.get("task_id"),
        actor_user_id=reviewer_id,
        actor_role=actor_role,
        event_type="review.claimed",
        entity_type="review_item",
        entity_id=review_id,
        details={"claim_expires_at": claim_expires_at.isoformat()},
    )
    return updated


async def release_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    reason: str | None = None,
) -> Mapping[str, Any]:
    """Release an active review claim back to the pending queue."""
    target_org_id, row = await _load_locked_review_for_org(
        session, organization_id=organization_id, review_id=review_id
    )
    await verify_active_actor_profile(
        session,
        organization_id=target_org_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="release review claim",
        require_staff=True,
    )
    status_str = str(row["status"])
    if status_str in _GONE_STATUS_VALUES:
        raise ReviewGoneError(f"Review item {review_id} is no longer active (status={status_str}).")
    if status_str != ReviewLifecycleStatus.claimed.value:
        raise ConflictError(f"Review item {review_id} is not claimed (status={status_str}).")
    if row.get("claimed_by") != actor_user_id and actor_role != Role.admin.value:
        raise ForbiddenError("Only the claiming reviewer or an admin may release this claim.")

    now = utcnow()
    updated = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(review_items_table.c.id == review_id)
                .values(
                    status=ReviewLifecycleStatus.pending.value,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=row.get("task_id"),
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="review.released",
        entity_type="review_item",
        entity_id=review_id,
        details={"reason": reason or "released_by_staff"},
    )
    return updated


async def reassign_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    admin_user_id: UUID,
    actor_role: str,
    assignee_user_id: UUID,
    reason: str,
    ttl_minutes: int = 60,
    enforce_org_membership: bool = False,
) -> Mapping[str, Any]:
    """Admin-only reassignment of an active review to another verified staff reviewer."""
    if actor_role != Role.admin.value:
        raise ForbiddenError("Only an active admin may reassign reviews.")
    target_org_id, row = await _load_locked_review_for_org(
        session, organization_id=organization_id, review_id=review_id
    )
    await verify_active_actor_profile(
        session,
        organization_id=target_org_id,
        actor_user_id=admin_user_id,
        actor_role=actor_role,
        action="reassign review item",
        require_staff=True,
    )
    if enforce_org_membership:
        await verify_staff_org_membership(
            session,
            user_id=admin_user_id,
            expected_role=Role(actor_role),
            organization_id=target_org_id,
        )
    assignee = (
        (
            await session.execute(
                sa.select(user_profiles_table).where(user_profiles_table.c.id == assignee_user_id)
            )
        )
        .mappings()
        .first()
    )
    if (
        assignee is None
        or not bool(assignee["is_active"])
        or assignee["role"] not in (Role.reviewer.value, Role.admin.value)
    ):
        raise BadRequestError("Target assignee must be an active reviewer or admin profile.")
    if enforce_org_membership:
        await verify_staff_org_membership(
            session,
            user_id=assignee_user_id,
            expected_role=Role(str(assignee["role"])),
            organization_id=target_org_id,
        )
    _assert_required_permission(row, actor_role=str(assignee["role"]))
    _assert_not_self_actor(row, actor_user_id=assignee_user_id, action="be assigned to decide")

    now = utcnow()
    expires_at = ensure_utc(row.get("expires_at"))
    if expires_at is not None and expires_at <= now:
        await _mark_row_expired_in_tx(session, row=row, now=now)
        raise ReviewGoneError(f"Review item {review_id} expired at {expires_at.isoformat()}.")
    if str(row["status"]) in _GONE_STATUS_VALUES:
        raise ReviewGoneError(
            f"Review item {review_id} is no longer active (status={row['status']})."
        )
    if str(row["status"]) not in (
        ReviewLifecycleStatus.pending.value,
        ReviewLifecycleStatus.claimed.value,
    ):
        raise ConflictError(
            f"Cannot reassign review item {review_id} from status '{row['status']}'."
        )
    await _assert_parent_task_active_for_review(
        session,
        organization_id=target_org_id,
        task_id=row.get("task_id"),
        review_id=review_id,
        allow_waiting_input=False,
    )

    claim_expires_at = now + timedelta(minutes=max(1, ttl_minutes))
    updated = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(review_items_table.c.id == review_id)
                .values(
                    status=ReviewLifecycleStatus.claimed.value,
                    assigned_reviewer_id=assignee_user_id,
                    claimed_by=assignee_user_id,
                    claimed_at=now,
                    claim_expires_at=claim_expires_at,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=row.get("task_id"),
        actor_user_id=admin_user_id,
        actor_role=actor_role,
        event_type="review.reassigned",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "assignee_user_id": str(assignee_user_id),
            "assignee_role": str(assignee["role"]),
            "reason": sanitize_text(reason, max_len=500),
            "claim_expires_at": claim_expires_at.isoformat(),
        },
    )
    return updated


async def _prepare_decidable_review_locked(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    action_label: str,
    target_status: ReviewLifecycleStatus,
    expected_version: int | None = None,
    expected_payload_hash: str | None = None,
) -> tuple[UUID, Mapping[str, Any], datetime]:
    target_org_id, row = await _load_locked_review_for_org(
        session, organization_id=organization_id, review_id=review_id
    )
    await verify_active_actor_profile(
        session,
        organization_id=target_org_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action=action_label,
        require_staff=True,
    )
    _assert_required_permission(row, actor_role=actor_role)
    _assert_not_self_actor(row, actor_user_id=actor_user_id, action=action_label)

    now = utcnow()
    expires_at = ensure_utc(row.get("expires_at"))
    if expires_at is not None and expires_at <= now:
        await _mark_row_expired_in_tx(session, row=row, now=now)
        raise ReviewGoneError(f"Review item {review_id} expired at {expires_at.isoformat()}.")

    current_status = str(row["status"])
    if current_status in _GONE_STATUS_VALUES:
        raise ReviewGoneError(
            f"Review item {review_id} is no longer active (status={current_status})."
        )
    if not is_valid_review_transition(current_status, target_status):
        raise ConflictError(
            f"Invalid review transition from '{current_status}' to '{target_status.value}'."
        )

    _assert_not_claimed_by_other(row, actor_user_id=actor_user_id, now=now)
    _assert_version_and_hash(
        row, expected_version=expected_version, expected_payload_hash=expected_payload_hash
    )
    await _assert_parent_task_active_for_review(
        session,
        organization_id=target_org_id,
        task_id=row.get("task_id"),
        review_id=review_id,
        allow_waiting_input=False,
    )
    return target_org_id, row, now


async def _promote_domain_posting_approval(
    session: AsyncSession,
    *,
    organization_id: UUID,
    row: Mapping[str, Any],
    decided_by: UUID,
    actor_role: str,
    now: datetime,
    parsed_invoice_corr: AccountingInvoiceCorrectionRequest | None = None,
    parsed_expense_edits: _ExpenseReviewEditsModel | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    from backend.services.bookkeeping.accounting import (
        approve_accounting_expense,
        approve_accounting_invoice,
        correct_and_revalidate_invoice,
    )

    if (
        row["action_type"] == "bookkeeping.post_invoice"
        and row["entity_type"] == "accounting_invoice"
    ):
        if parsed_invoice_corr is not None:
            from backend.tools.bookkeeping.approval import _invoice_payload_snapshot

            corrected_inv = await correct_and_revalidate_invoice(
                session,
                organization_id=organization_id,
                invoice_id=row["entity_id"],
                payload=parsed_invoice_corr,
                actor_user_id=decided_by,
                actor_role=actor_role,
                sync_shared_review=False,
            )
            approved_inv = await approve_accounting_invoice(
                session,
                organization_id=organization_id,
                invoice_id=row["entity_id"],
                actor_user_id=decided_by,
                actor_role=actor_role,
                sync_shared_review=False,
            )
            target_inv = approved_inv or corrected_inv
            new_payload = _invoice_payload_snapshot(target_inv)
            return new_payload, compute_payload_sha256(new_payload)
        await approve_accounting_invoice(
            session,
            organization_id=organization_id,
            invoice_id=row["entity_id"],
            actor_user_id=decided_by,
            actor_role=actor_role,
            sync_shared_review=False,
        )
    elif (
        row["action_type"] == "bookkeeping.post_expense"
        and row["entity_type"] == "accounting_expense"
    ):
        parsed_cls = (
            parsed_expense_edits.expense_classification
            if parsed_expense_edits is not None
            else None
        )
        parsed_acct = (
            parsed_expense_edits.expense_account_id if parsed_expense_edits is not None else None
        )
        approved_exp = await approve_accounting_expense(
            session,
            organization_id=organization_id,
            expense_id=row["entity_id"],
            actor_user_id=decided_by,
            actor_role=actor_role,
            classification=parsed_cls,
            expense_account_id=parsed_acct,
            sync_shared_review=False,
        )
        if parsed_cls is not None or parsed_acct is not None:
            from backend.tools.bookkeeping.approval import _expense_payload_snapshot

            new_payload = _expense_payload_snapshot(approved_exp)
            return new_payload, compute_payload_sha256(new_payload)
    elif row["action_type"] == "tax.submit_gst_return" and row["entity_type"] == "tax_return_draft":
        from backend.services.tax.gst_service import sync_tax_return_draft_on_review_approved

        await sync_tax_return_draft_on_review_approved(
            session,
            organization_id=organization_id,
            draft_id=row["entity_id"],
            review_item_id=row["id"],
        )
    return None, None


async def approve_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    decided_by: UUID,
    actor_role: str,
    notes: str | None = None,
    expected_version: int | None = None,
    expected_payload_hash: str | None = None,
) -> tuple[Mapping[str, Any], UUID | None, bool]:
    """Explicitly approve a pending or claimed review item and resume waiting task if unblocked."""
    target_org_id, row, now = await _prepare_decidable_review_locked(
        session,
        organization_id=organization_id,
        review_id=review_id,
        actor_user_id=decided_by,
        actor_role=actor_role,
        action_label="approve review item",
        target_status=ReviewLifecycleStatus.approved,
        expected_version=expected_version,
        expected_payload_hash=expected_payload_hash,
    )
    decision_payload = {"notes": sanitize_text(notes or "", max_len=1000) or None}
    updated = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.status.in_(
                        (ReviewLifecycleStatus.pending.value, ReviewLifecycleStatus.claimed.value)
                    ),
                )
                .values(
                    status=ReviewLifecycleStatus.approved.value,
                    decision=decision_payload,
                    decided_by=decided_by,
                    decided_at=now,
                    resolved_at=now,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    await _sync_linked_bk_review(
        session,
        organization_id=target_org_id,
        bk_id=row.get("bookkeeping_review_item_id"),
        status_value=BookkeepingReviewStatus.approved.value,
        decision=decision_payload,
        decided_by=decided_by,
        now=now,
    )
    await _promote_domain_posting_approval(
        session,
        organization_id=target_org_id,
        row=row,
        decided_by=decided_by,
        actor_role=actor_role,
        now=now,
    )
    task_id: UUID | None = row.get("task_id")
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        actor_user_id=decided_by,
        actor_role=actor_role,
        event_type="review.approved",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "action_type": row["action_type"],
            "entity_type": row["entity_type"],
            "entity_id": str(row["entity_id"]),
            "proposed_version": int(row["proposed_version"]),
            "decision": decision_payload,
        },
    )
    if task_id is not None:
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=task_id,
            event_type=EventType.review_resolved,
            event_subtype="review.approved",
            data={
                "review_id": str(review_id),
                "status": ReviewLifecycleStatus.approved.value,
                "decided_by": str(decided_by),
                "proposed_version": int(row["proposed_version"]),
            },
        )
    resumed = await _maybe_resume_waiting_task(
        session, organization_id=target_org_id, task_id=task_id, now=now
    )
    return updated, task_id, resumed


async def reject_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    decided_by: UUID,
    actor_role: str,
    reason: str,
    disposition: str | None = None,
    expected_version: int | None = None,
) -> tuple[Mapping[str, Any], UUID | None, bool]:
    """Explicitly reject a pending or claimed review item with structured reason/disposition."""
    clean_reason = sanitize_text(reason, max_len=1000).strip()
    if len(clean_reason) < 3:
        raise BadRequestError("A structured rejection reason (at least 3 characters) is required.")

    target_org_id, row, now = await _prepare_decidable_review_locked(
        session,
        organization_id=organization_id,
        review_id=review_id,
        actor_user_id=decided_by,
        actor_role=actor_role,
        action_label="reject review item",
        target_status=ReviewLifecycleStatus.rejected,
        expected_version=expected_version,
    )
    cat_str = str(row.get("review_category") or ReviewCategory.general_bookkeeping.value)
    policy = get_review_category_policy(cat_str)
    if (
        disposition is not None
        and policy.rejection_behavior != "discard_if_explicit"
        and disposition not in ("block", "fail_task", "cancel")
    ):
        raise BadRequestError(
            f"Review category '{cat_str}' does not accept discard disposition '{disposition}'."
        )

    decision_payload = {"reason": clean_reason, "disposition": disposition}
    updated = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.status.in_(
                        (ReviewLifecycleStatus.pending.value, ReviewLifecycleStatus.claimed.value)
                    ),
                )
                .values(
                    status=ReviewLifecycleStatus.rejected.value,
                    decision=decision_payload,
                    decided_by=decided_by,
                    decided_at=now,
                    resolved_at=now,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    await _sync_linked_bk_review(
        session,
        organization_id=target_org_id,
        bk_id=row.get("bookkeeping_review_item_id"),
        status_value=BookkeepingReviewStatus.rejected.value,
        decision=decision_payload,
        decided_by=decided_by,
        now=now,
    )
    if row["action_type"] == "tax.submit_gst_return" and row["entity_type"] == "tax_return_draft":
        from backend.services.tax.gst_service import sync_tax_return_draft_on_review_rejected

        await sync_tax_return_draft_on_review_rejected(
            session,
            organization_id=target_org_id,
            draft_id=row["entity_id"],
        )
    task_id: UUID | None = row.get("task_id")
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        actor_user_id=decided_by,
        actor_role=actor_role,
        event_type="review.rejected",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "action_type": row["action_type"],
            "entity_type": row["entity_type"],
            "entity_id": str(row["entity_id"]),
            "review_category": cat_str,
            "decision": decision_payload,
        },
    )
    if task_id is not None:
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=task_id,
            event_type=EventType.review_resolved,
            event_subtype="review.rejected",
            data={
                "review_id": str(review_id),
                "status": ReviewLifecycleStatus.rejected.value,
                "decided_by": str(decided_by),
                "reason": clean_reason,
                "disposition": disposition,
            },
        )
    resumed = await _maybe_resume_waiting_task(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        now=now,
        reason="review_rejected",
    )
    return updated, task_id, resumed


async def request_review_changes(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    reviewer_id: UUID,
    actor_role: str,
    comments: str,
    changes: list[ReviewChangeFieldSpec],
    expected_version: int | None = None,
) -> tuple[Mapping[str, Any], UUID | None, bool]:
    """Request structured field corrections on a proposal, transitioning to changes_requested."""
    if not changes:
        raise BadRequestError("At least one structured field change specification is required.")
    clean_comments = sanitize_text(comments, max_len=1000).strip()
    if len(clean_comments) < 3:
        raise BadRequestError("Structured change request comments are required.")

    target_org_id, row, now = await _prepare_decidable_review_locked(
        session,
        organization_id=organization_id,
        review_id=review_id,
        actor_user_id=reviewer_id,
        actor_role=actor_role,
        action_label="request changes on review item",
        target_status=ReviewLifecycleStatus.changes_requested,
        expected_version=expected_version,
    )
    cat_str = str(row.get("review_category") or ReviewCategory.general_bookkeeping.value)
    policy = get_review_category_policy(cat_str)
    if not policy.supports_change_requests:
        raise BadRequestError(
            f"Review category '{cat_str}' does not support structured change requests."
        )

    change_items = [
        {
            "field": sanitize_text(c.field, max_len=120),
            "previous_value": c.previous_value,
            "requested_value": c.requested_value,
            "reason": sanitize_text(c.reason, max_len=500),
            "required": bool(c.required),
        }
        for c in changes
    ]
    decision_payload = {"comments": clean_comments, "changes": change_items}
    updated = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.status.in_(
                        (ReviewLifecycleStatus.pending.value, ReviewLifecycleStatus.claimed.value)
                    ),
                )
                .values(
                    status=ReviewLifecycleStatus.changes_requested.value,
                    decision=decision_payload,
                    decided_by=reviewer_id,
                    decided_at=now,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    task_id: UUID | None = row.get("task_id")
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        actor_user_id=reviewer_id,
        actor_role=actor_role,
        event_type="review.changes_requested",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "action_type": row["action_type"],
            "entity_type": row["entity_type"],
            "entity_id": str(row["entity_id"]),
            "proposed_version": int(row["proposed_version"]),
            "changes_count": len(change_items),
        },
    )
    if task_id is not None:
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=task_id,
            event_type=EventType.review_resolved,
            event_subtype="review.changes_requested",
            data={
                "review_id": str(review_id),
                "status": ReviewLifecycleStatus.changes_requested.value,
                "requested_by": str(reviewer_id),
                "changes_count": len(change_items),
            },
        )
    resumed = await _enqueue_task_for_reprocessing(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        now=now,
        reason="review_changes_requested",
        from_statuses=(TaskStatus.waiting_approval.value,),
    )
    return updated, task_id, resumed


async def request_review_information(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    reviewer_id: UUID,
    actor_role: str,
    question: str,
    explanation: str,
    required_fields: list[str] | None = None,
    required_document_kind: str | None = None,
    responder_policy: str = "client_or_staff",
    expected_version: int | None = None,
) -> tuple[Mapping[str, Any], ReviewInformationRequestOut]:
    """Request missing documents or fields on a review and pause parent task in waiting_input."""
    if responder_policy not in ("client_only", "staff_only", "client_or_staff"):
        raise BadRequestError(f"Unsupported responder_policy '{responder_policy}'.")

    target_org_id, row, now = await _prepare_decidable_review_locked(
        session,
        organization_id=organization_id,
        review_id=review_id,
        actor_user_id=reviewer_id,
        actor_role=actor_role,
        action_label="request additional information for review",
        target_status=ReviewLifecycleStatus.information_requested,
        expected_version=expected_version,
    )
    existing_open = (
        (
            await session.execute(
                sa.select(review_information_requests_table.c.id).where(
                    review_information_requests_table.c.organization_id == target_org_id,
                    review_information_requests_table.c.review_item_id == review_id,
                    review_information_requests_table.c.status == "open",
                )
            )
        )
        .mappings()
        .first()
    )
    if existing_open is not None:
        raise ConflictError(f"Review item {review_id} already has an open information request.")

    clean_q = sanitize_text(question, max_len=1000).strip()
    clean_exp = sanitize_text(explanation, max_len=1000).strip()
    if len(clean_q) < 3 or len(clean_exp) < 3:
        raise BadRequestError(
            "Information request question and explanation must be at least 3 characters."
        )

    clean_fields = [
        sanitize_text(f, max_len=120).strip() for f in (required_fields or []) if f.strip()
    ]
    info_id = uuid4()
    task_id: UUID | None = row.get("task_id")

    info_row = (
        (
            await session.execute(
                sa.insert(review_information_requests_table)
                .values(
                    id=info_id,
                    organization_id=target_org_id,
                    review_item_id=review_id,
                    task_id=task_id,
                    question=clean_q,
                    required_fields=clean_fields,
                    required_document_kind=required_document_kind,
                    explanation=clean_exp,
                    responder_policy=responder_policy,
                    requested_by=reviewer_id,
                    requested_by_role=actor_role,
                    status="open",
                    response_text=None,
                    response_data=None,
                    linked_document_ids=[],
                    responded_by=None,
                    responded_by_role=None,
                    responded_at=None,
                    validation_notes=None,
                    validated_at=None,
                    created_at=now,
                    updated_at=now,
                )
                .returning(review_information_requests_table)
            )
        )
        .mappings()
        .one()
    )

    updated = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(review_items_table.c.id == review_id)
                .values(
                    status=ReviewLifecycleStatus.information_requested.value,
                    decision={"information_request_id": str(info_id), "question": clean_q},
                    decided_by=reviewer_id,
                    decided_at=now,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )

    if task_id is not None:
        await session.execute(
            sa.update(tasks_table)
            .where(
                tasks_table.c.id == task_id,
                tasks_table.c.organization_id == target_org_id,
                tasks_table.c.status.in_(
                    (TaskStatus.waiting_approval.value, TaskStatus.running.value)
                ),
                tasks_table.c.cancel_requested.is_(False),
            )
            .values(
                status=TaskStatus.waiting_input.value,
                locked_by=None,
                locked_at=None,
                lease_expires_at=None,
                updated_at=now,
            )
        )
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=task_id,
            event_type=EventType.task_status,
            event_subtype="review.information_requested",
            data={
                "task_id": str(task_id),
                "review_id": str(review_id),
                "information_request_id": str(info_id),
                "status": TaskStatus.waiting_input.value,
                "required_document_kind": required_document_kind,
                "required_fields": clean_fields,
            },
        )

    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        actor_user_id=reviewer_id,
        actor_role=actor_role,
        event_type="review.information_requested",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "information_request_id": str(info_id),
            "responder_policy": responder_policy,
            "required_document_kind": required_document_kind,
            "required_fields": clean_fields,
        },
    )
    return updated, row_to_info_request(info_row)


async def submit_review_information(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    responder_id: UUID,
    responder_role: str,
    response_text: str,
    response_data: dict[str, Any] | None = None,
    linked_document_ids: list[UUID] | None = None,
) -> tuple[Mapping[str, Any], ReviewInformationRequestOut, bool]:
    """Validate and accept an external or staff response to an open information request."""
    target_org_id, row = await _load_locked_review_for_org(
        session, organization_id=organization_id, review_id=review_id
    )
    await verify_active_actor_profile(
        session,
        organization_id=target_org_id,
        actor_user_id=responder_id,
        actor_role=responder_role,
        action="respond to review information request",
        require_staff=False,
    )

    now = utcnow()
    expires_at = ensure_utc(row.get("expires_at"))
    if expires_at is not None and expires_at <= now:
        await _mark_row_expired_in_tx(session, row=row, now=now)
        raise ReviewGoneError(f"Review item {review_id} expired at {expires_at.isoformat()}.")

    status_str = str(row["status"])
    if status_str in _GONE_STATUS_VALUES:
        raise ReviewGoneError(f"Review item {review_id} is no longer active (status={status_str}).")
    if status_str != ReviewLifecycleStatus.information_requested.value:
        raise ConflictError(
            f"Review item {review_id} is not awaiting information (status={status_str})."
        )

    info_row = (
        (
            await session.execute(
                sa.select(review_information_requests_table)
                .where(
                    review_information_requests_table.c.organization_id == target_org_id,
                    review_information_requests_table.c.review_item_id == review_id,
                    review_information_requests_table.c.status == "open",
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if info_row is None:
        raise ConflictError(f"No open information request found for review item {review_id}.")

    policy = str(info_row["responder_policy"])
    if policy == "client_only" and responder_role != Role.client.value:
        raise ForbiddenError(
            "Only the client organization may respond to this information request."
        )
    if policy == "staff_only" and responder_role not in (Role.reviewer.value, Role.admin.value):
        raise ForbiddenError("Only staff reviewers may respond to this information request.")

    task_id: UUID | None = row.get("task_id")
    task_row = await _assert_parent_task_active_for_review(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        review_id=review_id,
        allow_waiting_input=True,
    )
    if (
        responder_role == Role.client.value
        and task_row is not None
        and task_row.get("created_by") is not None
    ):
        task_creator = (
            (
                await session.execute(
                    sa.select(user_profiles_table.c.role).where(
                        user_profiles_table.c.id == task_row["created_by"]
                    )
                )
            )
            .mappings()
            .first()
        )
        if (
            task_creator is not None
            and task_creator["role"] == Role.client.value
            and task_row["created_by"] != responder_id
        ):
            raise ForbiddenError("Client responder does not own this task.")

    clean_data = scrub_review_data(dict(response_data or {}))
    clean_text = sanitize_text(response_text, max_len=2000).strip()
    if not clean_text:
        raise BadRequestError("Response text cannot be empty.")

    doc_ids = list(dict.fromkeys(linked_document_ids or []))
    req_kind = info_row.get("required_document_kind")
    if req_kind is not None and not doc_ids:
        raise BadRequestError(f"At least one uploaded document of kind '{req_kind}' is required.")

    validated_doc_strs: list[str] = []
    if doc_ids:
        doc_rows = (
            (
                await session.execute(
                    sa.select(documents_table).where(
                        documents_table.c.organization_id == target_org_id,
                        documents_table.c.id.in_(doc_ids),
                    )
                )
            )
            .mappings()
            .all()
        )
        by_id = {d["id"]: d for d in doc_rows}
        if len(by_id) != len(doc_ids):
            raise NotFoundError("One or more linked documents were not found in this organization.")
        for did in doc_ids:
            drow = by_id[did]
            if drow["status"] in (DocumentStatus.failed.value,):
                raise BadRequestError(f"Document {did} has failed validation and cannot be linked.")
            if req_kind is not None and str(drow["kind"]) != str(req_kind):
                raise BadRequestError(
                    f"Linked document {did} has kind '{drow['kind']}', expected '{req_kind}'."
                )
            validated_doc_strs.append(str(did))

    req_fields = [str(f) for f in (info_row.get("required_fields") or [])]
    missing_fields = [
        f
        for f in req_fields
        if f not in clean_data
        or clean_data[f] is None
        or (isinstance(clean_data[f], str) and not clean_data[f].strip())
    ]
    if missing_fields:
        raise BadRequestError(
            f"Response is missing required field(s): {', '.join(missing_fields)}."
        )

    # Link newly supplied documents onto parent task & review item idempotently.
    if task_id is not None and doc_ids:
        existing_td_rows = (
            (
                await session.execute(
                    sa.select(
                        task_documents_table.c.document_id,
                        task_documents_table.c.position,
                    ).where(
                        task_documents_table.c.organization_id == target_org_id,
                        task_documents_table.c.task_id == task_id,
                    )
                )
            )
            .mappings()
            .all()
        )
        existing_td_ids = {r["document_id"] for r in existing_td_rows}
        next_pos = max((int(r["position"]) for r in existing_td_rows), default=-1) + 1
        current_task_docs = (
            [str(x) for x in (task_row.get("document_ids") or [])] if task_row else []
        )
        for did in doc_ids:
            if did not in existing_td_ids:
                await session.execute(
                    sa.insert(task_documents_table).values(
                        id=uuid4(),
                        organization_id=target_org_id,
                        task_id=task_id,
                        document_id=did,
                        position=next_pos,
                        created_at=now,
                    )
                )
                next_pos += 1
            if str(did) not in current_task_docs:
                current_task_docs.append(str(did))
        await session.execute(
            sa.update(tasks_table)
            .where(tasks_table.c.id == task_id, tasks_table.c.organization_id == target_org_id)
            .values(document_ids=current_task_docs, updated_at=now)
        )

    merged_review_docs = list(
        dict.fromkeys(
            [str(d) for d in (row.get("related_document_ids") or [])] + validated_doc_strs
        )
    )
    updated_info = (
        (
            await session.execute(
                sa.update(review_information_requests_table)
                .where(review_information_requests_table.c.id == info_row["id"])
                .values(
                    status="validated",
                    response_text=clean_text,
                    response_data=clean_data,
                    linked_document_ids=validated_doc_strs,
                    responded_by=responder_id,
                    responded_by_role=responder_role,
                    responded_at=now,
                    validation_notes="Validated required fields and linked documents",
                    validated_at=now,
                    updated_at=now,
                )
                .returning(review_information_requests_table)
            )
        )
        .mappings()
        .one()
    )
    updated_review = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(review_items_table.c.id == review_id)
                .values(
                    status=ReviewLifecycleStatus.pending.value,
                    related_document_ids=merged_review_docs,
                    decision={
                        "information_request_id": str(info_row["id"]),
                        "response_status": "validated",
                        "linked_document_ids": validated_doc_strs,
                    },
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        actor_user_id=responder_id,
        actor_role=responder_role,
        event_type="review.information_supplied",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "information_request_id": str(info_row["id"]),
            "linked_document_ids": validated_doc_strs,
            "response_keys": sorted(clean_data.keys()),
        },
    )
    if task_id is not None:
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=task_id,
            event_type=EventType.review_resolved,
            event_subtype="review.information_supplied",
            data={
                "review_id": str(review_id),
                "information_request_id": str(info_row["id"]),
                "linked_document_ids": validated_doc_strs,
            },
        )
    resumed = await _enqueue_task_for_reprocessing(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        now=now,
        reason="review_information_supplied",
        from_statuses=(TaskStatus.waiting_input.value, TaskStatus.waiting_approval.value),
    )
    return updated_review, row_to_info_request(updated_info), resumed


async def expire_overdue_reviews(
    session: AsyncSession,
    *,
    organization_id: UUID | None = None,
    review_id: UUID | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Sweep overdue review TTLs to 'expired' and release expired claims back to 'pending'."""
    ts = ensure_utc(now) or utcnow()
    scoped_org = organization_id
    if scoped_org is None and review_id is not None:
        scoped_org = (
            await session.execute(
                sa.select(review_items_table.c.organization_id).where(
                    review_items_table.c.id == review_id
                )
            )
        ).scalar_one_or_none()
    if scoped_org is not None:
        await acquire_runtime_advisory_lock(
            session, namespace="review_items", scope_key=str(scoped_org)
        )

    exp_clauses: list[Any] = [
        review_items_table.c.consumed_at.is_(None),
        review_items_table.c.expires_at.is_not(None),
        review_items_table.c.expires_at <= ts,
        review_items_table.c.status.in_(
            (
                ReviewLifecycleStatus.pending.value,
                ReviewLifecycleStatus.claimed.value,
                ReviewLifecycleStatus.changes_requested.value,
                ReviewLifecycleStatus.information_requested.value,
                ReviewLifecycleStatus.approved.value,
                ReviewLifecycleStatus.modified.value,
            )
        ),
    ]
    claim_clauses: list[Any] = [
        review_items_table.c.status == ReviewLifecycleStatus.claimed.value,
        review_items_table.c.claim_expires_at.is_not(None),
        review_items_table.c.claim_expires_at <= ts,
        sa.or_(
            review_items_table.c.expires_at.is_(None),
            review_items_table.c.expires_at > ts,
        ),
    ]
    if organization_id is not None:
        exp_clauses.append(review_items_table.c.organization_id == organization_id)
        claim_clauses.append(review_items_table.c.organization_id == organization_id)
    if review_id is not None:
        exp_clauses.append(review_items_table.c.id == review_id)
        claim_clauses.append(review_items_table.c.id == review_id)

    exp_sel = (
        sa.select(review_items_table.c.id)
        .where(*exp_clauses)
        .order_by(review_items_table.c.id.asc())
        .limit(200)
    )
    if is_postgresql_session(session):
        exp_sel = exp_sel.with_for_update(skip_locked=True)
    exp_candidate_ids = list((await session.execute(exp_sel)).scalars().all())

    expired_rows: list[Mapping[str, Any]] = []
    if exp_candidate_ids:
        exp_update_clauses: list[Any] = [
            review_items_table.c.id.in_(exp_candidate_ids),
            review_items_table.c.consumed_at.is_(None),
        ]
        if organization_id is not None:
            exp_update_clauses.append(review_items_table.c.organization_id == organization_id)
        expired_rows = (
            (
                await session.execute(
                    sa.update(review_items_table)
                    .where(*exp_update_clauses)
                    .values(
                        status=ReviewLifecycleStatus.expired.value,
                        claimed_by=None,
                        claimed_at=None,
                        claim_expires_at=None,
                        invalidated_at=ts,
                        resolved_at=ts,
                        invalidated_reason="review_ttl_expired",
                        updated_at=ts,
                    )
                    .returning(
                        review_items_table.c.id,
                        review_items_table.c.organization_id,
                        review_items_table.c.task_id,
                    )
                )
            )
            .mappings()
            .all()
        )
    if expired_rows:
        exp_ids = [r["id"] for r in expired_rows]
        await session.execute(
            sa.update(review_information_requests_table)
            .where(
                review_information_requests_table.c.review_item_id.in_(exp_ids),
                review_information_requests_table.c.status == "open",
            )
            .values(status="expired", updated_at=ts)
        )
        for er in expired_rows:
            await record_runtime_audit_event(
                session,
                organization_id=er["organization_id"],
                task_id=er.get("task_id"),
                actor_user_id=None,
                actor_role="system",
                event_type="review.expired",
                entity_type="review_item",
                entity_id=er["id"],
                details={"reason": "review_ttl_expired"},
            )
            if er.get("task_id") is not None:
                await _maybe_resume_waiting_task(
                    session,
                    organization_id=er["organization_id"],
                    task_id=er["task_id"],
                    now=ts,
                    reason="review_expired",
                    from_statuses=(
                        TaskStatus.waiting_approval.value,
                        TaskStatus.waiting_input.value,
                    ),
                )

    claim_sel = (
        sa.select(review_items_table.c.id)
        .where(*claim_clauses)
        .order_by(review_items_table.c.id.asc())
        .limit(200)
    )
    if is_postgresql_session(session):
        claim_sel = claim_sel.with_for_update(skip_locked=True)
    claim_candidate_ids = list((await session.execute(claim_sel)).scalars().all())

    released_rows: list[Mapping[str, Any]] = []
    if claim_candidate_ids:
        claim_update_clauses: list[Any] = [
            review_items_table.c.id.in_(claim_candidate_ids),
            review_items_table.c.status == ReviewLifecycleStatus.claimed.value,
        ]
        if organization_id is not None:
            claim_update_clauses.append(review_items_table.c.organization_id == organization_id)
        released_rows = (
            (
                await session.execute(
                    sa.update(review_items_table)
                    .where(*claim_update_clauses)
                    .values(
                        status=ReviewLifecycleStatus.pending.value,
                        claimed_by=None,
                        claimed_at=None,
                        claim_expires_at=None,
                        updated_at=ts,
                    )
                    .returning(
                        review_items_table.c.id,
                        review_items_table.c.organization_id,
                        review_items_table.c.task_id,
                    )
                )
            )
            .mappings()
            .all()
        )
    for rr in released_rows:
        await record_runtime_audit_event(
            session,
            organization_id=rr["organization_id"],
            task_id=rr.get("task_id"),
            actor_user_id=None,
            actor_role="system",
            event_type="review.claim_expired",
            entity_type="review_item",
            entity_id=rr["id"],
            details={"reason": "claim_ttl_elapsed"},
        )
    return {"expired_reviews": len(expired_rows), "released_claims": len(released_rows)}


async def cancel_reviews_for_task(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
    reason: str = "parent_task_cancelled",
) -> int:
    """Atomically cancel open and approved-unconsumed reviews tied to a cancelled task."""
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    now = utcnow()
    cancelled_rows = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.task_id == task_id,
                    review_items_table.c.consumed_at.is_(None),
                    review_items_table.c.status.in_(
                        (
                            ReviewLifecycleStatus.pending.value,
                            ReviewLifecycleStatus.claimed.value,
                            ReviewLifecycleStatus.changes_requested.value,
                            ReviewLifecycleStatus.information_requested.value,
                            ReviewLifecycleStatus.approved.value,
                            ReviewLifecycleStatus.modified.value,
                        )
                    ),
                )
                .values(
                    status=ReviewLifecycleStatus.cancelled.value,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    invalidated_at=now,
                    resolved_at=now,
                    invalidated_reason=reason,
                    updated_at=now,
                )
                .returning(review_items_table.c.id)
            )
        )
        .mappings()
        .all()
    )
    if cancelled_rows:
        cids = [r["id"] for r in cancelled_rows]
        await session.execute(
            sa.update(review_information_requests_table)
            .where(
                review_information_requests_table.c.organization_id == organization_id,
                review_information_requests_table.c.review_item_id.in_(cids),
                review_information_requests_table.c.status == "open",
            )
            .values(status="cancelled", updated_at=now)
        )
        for cr in cancelled_rows:
            await record_runtime_audit_event(
                session,
                organization_id=organization_id,
                task_id=task_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                event_type="review.cancelled",
                entity_type="review_item",
                entity_id=cr["id"],
                details={"reason": reason, "task_id": str(task_id)},
            )
    return len(cancelled_rows)


async def decide_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    decided_by: UUID,
    actor_role: str,
    decision: ReviewDecision,
) -> tuple[ReviewItem, UUID | None, bool]:
    """Backward-compatible approve/reject/modify entrypoint enforcing Phase 6 invariants."""
    if decision.status == ReviewStatus.approved and not (decision.decision or {}).get("edits"):
        updated_row, tid, resumed = await approve_review_item(
            session,
            organization_id=organization_id,
            review_id=review_id,
            decided_by=decided_by,
            actor_role=actor_role,
            notes=(decision.decision or {}).get("notes"),
        )
        return row_to_review_item(updated_row), tid, resumed

    dec_payload = dict(decision.decision or {})
    raw_edits = dec_payload.get("edits")
    if raw_edits is not None and not isinstance(raw_edits, dict):
        raise BadRequestError("decision.edits must be a JSON object when supplied.")
    edits: dict[str, Any] = dict(raw_edits or {})

    if decision.status in (ReviewStatus.approved, ReviewStatus.rejected) and edits:
        raise BadRequestError("decision.edits may only be provided with status='modified'.")

    if decision.status == ReviewStatus.rejected:
        reason = str(
            dec_payload.get("reason") or dec_payload.get("notes") or "Rejected by reviewer"
        )
        updated_row, tid, resumed = await reject_review_item(
            session,
            organization_id=organization_id,
            review_id=review_id,
            decided_by=decided_by,
            actor_role=actor_role,
            reason=reason if len(reason.strip()) >= 3 else "Rejected by reviewer",
            disposition=dec_payload.get("disposition"),
        )
        return row_to_review_item(updated_row), tid, resumed

    target_org_id, row, now = await _prepare_decidable_review_locked(
        session,
        organization_id=organization_id,
        review_id=review_id,
        actor_user_id=decided_by,
        actor_role=actor_role,
        action_label="decide review item",
        target_status=ReviewLifecycleStatus.modified,
    )

    bk_id = row.get("bookkeeping_review_item_id")
    parsed_invoice_corr: AccountingInvoiceCorrectionRequest | None = None
    parsed_expense_edits: _ExpenseReviewEditsModel | None = None

    if (
        row["action_type"] == "bookkeeping.post_invoice"
        and row["entity_type"] == "accounting_invoice"
    ):
        if not edits:
            raise BadRequestError(
                "status='modified' on invoice posting reviews requires non-empty edits."
            )
        try:
            parsed_edits = _InvoiceReviewEditsModel.model_validate(edits)
            corr_fields = parsed_edits.model_dump(exclude_none=True)
            raw_reason = corr_fields.pop("reason", None)
            if not corr_fields:
                raise BadRequestError(
                    "status='modified' on invoice posting reviews must alter an invoice field."
                )
            note_reason = str(dec_payload.get("notes") or "").strip()
            resolved_reason = (
                raw_reason
                if raw_reason and len(str(raw_reason).strip()) >= 3
                else (note_reason if len(note_reason) >= 3 else "Reviewer modified invoice details")
            )
            parsed_invoice_corr = AccountingInvoiceCorrectionRequest(
                **corr_fields, reason=resolved_reason
            )
        except ValidationError as exc:
            raise BadRequestError(f"Invalid invoice review edits: {exc}") from exc
    elif (
        row["action_type"] == "bookkeeping.post_expense"
        and row["entity_type"] == "accounting_expense"
    ):
        if not edits:
            raise BadRequestError(
                "status='modified' on expense posting reviews requires non-empty edits."
            )
        try:
            parsed_expense_edits = _ExpenseReviewEditsModel.model_validate(edits)
        except ValidationError as exc:
            raise BadRequestError(f"Invalid expense review edits: {exc}") from exc
        if (
            parsed_expense_edits.expense_classification is None
            and parsed_expense_edits.expense_account_id is None
        ):
            raise BadRequestError(
                "Expense edits must specify expense_classification and/or expense_account_id."
            )
    else:
        raise BadRequestError(
            f"Review action '{row['action_type']}' does not support inline status='modified' edits."
        )

    updated = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.status.in_(
                        (ReviewLifecycleStatus.pending.value, ReviewLifecycleStatus.claimed.value)
                    ),
                )
                .values(
                    status=ReviewStatus.modified.value,
                    decision=decision.decision,
                    decided_by=decided_by,
                    decided_at=now,
                    resolved_at=now,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    await _sync_linked_bk_review(
        session,
        organization_id=target_org_id,
        bk_id=bk_id,
        status_value=BookkeepingReviewStatus.modified.value,
        decision=decision.decision or {},
        decided_by=decided_by,
        now=now,
    )
    new_payload, new_hash = await _promote_domain_posting_approval(
        session,
        organization_id=target_org_id,
        row=row,
        decided_by=decided_by,
        actor_role=actor_role,
        now=now,
        parsed_invoice_corr=parsed_invoice_corr,
        parsed_expense_edits=parsed_expense_edits,
    )
    if new_payload is not None and new_hash is not None:
        prev_ver_row = await _get_latest_proposal_version_row(
            session,
            organization_id=target_org_id,
            action_type=str(row["action_type"]),
            entity_type=str(row["entity_type"]),
            entity_id=row["entity_id"],
        )
        next_version = (
            max(
                int(row["proposed_version"]),
                int(prev_ver_row["version_number"]) if prev_ver_row is not None else 0,
            )
            + 1
        )
        updated = (
            (
                await session.execute(
                    sa.update(review_items_table)
                    .where(review_items_table.c.id == review_id)
                    .values(
                        proposed_payload=new_payload,
                        proposed_payload_hash=new_hash,
                        proposed_version=next_version,
                        updated_at=now,
                    )
                    .returning(review_items_table)
                )
            )
            .mappings()
            .one()
        )
        await _insert_proposal_version(
            session,
            organization_id=target_org_id,
            review_item_id=review_id,
            predecessor_review_id=None,
            predecessor_version_id=prev_ver_row["id"] if prev_ver_row is not None else None,
            version_number=next_version,
            action_type=str(row["action_type"]),
            entity_type=str(row["entity_type"]),
            entity_id=row["entity_id"],
            payload=new_payload,
            payload_hash=new_hash,
            change_reason="Reviewer inline modification during decision",
            correction_request=edits,
            created_by=decided_by,
            created_by_role=actor_role,
            created_at=now,
        )

    task_id: UUID | None = row.get("task_id")
    await record_runtime_audit_event(
        session,
        organization_id=target_org_id,
        task_id=task_id,
        actor_user_id=decided_by,
        actor_role=actor_role,
        event_type="review.modified",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "action_type": row["action_type"],
            "entity_type": row["entity_type"],
            "entity_id": str(row["entity_id"]),
            "proposed_version": int(updated["proposed_version"]),
            "decision": decision.decision,
        },
    )
    if task_id is not None:
        await record_task_event(
            session,
            organization_id=target_org_id,
            task_id=task_id,
            event_type=EventType.review_resolved,
            event_subtype="review.modified",
            data={
                "review_id": str(review_id),
                "status": ReviewStatus.modified.value,
                "decided_by": str(decided_by),
                "proposed_version": int(updated["proposed_version"]),
            },
        )
    task_resumed = await _maybe_resume_waiting_task(
        session, organization_id=target_org_id, task_id=task_id, now=now
    )
    return row_to_review_item(updated), task_id, task_resumed


async def invalidate_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID,
    reason: str,
    actor_user_id: UUID | None = None,
) -> None:
    now = utcnow()
    row = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.consumed_at.is_(None),
                )
                .values(
                    status=ReviewLifecycleStatus.invalidated.value,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    invalidated_at=now,
                    resolved_at=now,
                    invalidated_reason=reason,
                    updated_at=now,
                )
                .returning(review_items_table.c.task_id)
            )
        )
        .mappings()
        .first()
    )
    if row is not None:
        await session.execute(
            sa.update(review_information_requests_table)
            .where(
                review_information_requests_table.c.review_item_id == review_id,
                review_information_requests_table.c.organization_id == organization_id,
                review_information_requests_table.c.status == "open",
            )
            .values(status="cancelled", updated_at=now)
        )
        await record_runtime_audit_event(
            session,
            organization_id=organization_id,
            task_id=row.get("task_id"),
            actor_user_id=actor_user_id,
            actor_role=None,
            event_type="review.invalidated",
            entity_type="review_item",
            entity_id=review_id,
            details={"reason": reason},
        )


async def verify_and_consume_review_approval(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID,
    expected_action_type: str,
    expected_entity_type: str,
    expected_entity_id: UUID,
    live_payload: dict[str, Any],
    executing_actor_id: UUID,
    consume: bool = True,
    tool_execution_id: UUID | None = None,
    expected_category: ReviewCategory | str | None = None,
    expected_version: int | None = None,
) -> Mapping[str, Any]:
    """Enforce binding, category, version, payload-hash, expiry, active-staff & single-use gates."""
    await acquire_runtime_advisory_lock(
        session,
        namespace="review_items",
        scope_key=str(organization_id),
    )
    await acquire_runtime_advisory_lock(
        session,
        namespace="review_consume",
        scope_key=str(review_id),
    )
    row = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ForbiddenError(
            f"Approved review item {review_id} was not found for this organization."
        )
    if (
        row["action_type"] != expected_action_type
        or row["entity_type"] != expected_entity_type
        or row["entity_id"] != expected_entity_id
    ):
        raise ForbiddenError("Review item does not bind to this target entity and action.")

    row_category = (
        ReviewCategory(str(row["review_category"]))
        if row.get("review_category")
        and str(row["review_category"]) != ReviewCategory.general_bookkeeping.value
        else infer_review_category(
            action_type=str(row["action_type"]),
            kind=str(row["kind"]),
            entity_type=str(row["entity_type"]),
        )
    )
    if expected_category is not None and row_category != ReviewCategory(str(expected_category)):
        raise ForbiddenError(
            f"Review item category '{row_category.value}' does not match '{expected_category}'."
        )
    if expected_version is not None and int(row["proposed_version"]) != expected_version:
        raise ConflictError(
            f"Approved review version {row['proposed_version']} does not match "
            f"expected version {expected_version}."
        )
    if (
        row.get("consumed_at") is not None
        or row.get("consumed_by_execution_id") is not None
        or row["status"] == ReviewLifecycleStatus.consumed.value
    ):
        raise ConflictError(f"Review item {review_id} has already been consumed.")

    status_str = str(row["status"])
    if status_str in _GONE_STATUS_VALUES:
        raise ReviewGoneError(f"Review item {review_id} is no longer valid (status={status_str}).")
    if status_str not in _APPROVED_COMPAT_VALUES:
        raise ForbiddenError(f"Review item {review_id} is not approved (status={status_str}).")

    now = utcnow()
    expires_at = ensure_utc(row.get("expires_at"))
    if expires_at is not None and expires_at <= now:
        await _mark_row_expired_in_tx(
            session, row=row, now=now, reason="approval_expired_before_execution"
        )
        raise ReviewGoneError(f"Approval for review item {review_id} has expired.")

    live_hash = compute_payload_sha256(live_payload)
    if live_hash != row["proposed_payload_hash"]:
        await session.execute(
            sa.update(review_items_table)
            .where(review_items_table.c.id == review_id)
            .values(
                status=ReviewLifecycleStatus.invalidated.value,
                invalidated_at=now,
                resolved_at=now,
                invalidated_reason="target_payload_changed_after_approval",
                updated_at=now,
            )
        )
        raise ReviewGoneError(
            "Target payload changed after approval; prior review approval has been invalidated."
        )

    approver_id = row.get("decided_by")
    if approver_id is None:
        raise ForbiddenError("Review item lacks an authenticated deciding staff member.")
    if row.get("requested_by") is not None and approver_id == row["requested_by"]:
        raise ForbiddenError("Self-approved review decisions cannot authorize execution.")

    approver = (
        (
            await session.execute(
                sa.select(user_profiles_table).where(user_profiles_table.c.id == approver_id)
            )
        )
        .mappings()
        .first()
    )
    if (
        approver is None
        or not bool(approver["is_active"])
        or approver["role"] not in (Role.reviewer.value, Role.admin.value)
    ):
        raise ForbiddenError("Approving staff user is no longer active or lacks staff privileges.")
    _assert_required_permission(row, actor_role=str(approver["role"]))

    if not consume:
        return row

    if tool_execution_id is None:
        raise ConflictError("tool_execution_id is required to consume an approval decision.")

    consumed = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(
                    review_items_table.c.id == review_id,
                    review_items_table.c.status.in_(_APPROVED_COMPAT_VALUES),
                    review_items_table.c.consumed_at.is_(None),
                )
                .values(
                    status=ReviewLifecycleStatus.consumed.value,
                    consumed_at=now,
                    consumed_by_execution_id=tool_execution_id,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .first()
    )
    if consumed is None:
        raise ConflictError(f"Review item {review_id} was already consumed concurrently.")

    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=row.get("task_id"),
        actor_user_id=executing_actor_id,
        actor_role=None,
        event_type="review.consumed",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "tool_execution_id": str(tool_execution_id),
            "action_type": expected_action_type,
            "review_category": row_category.value,
            "proposed_version": int(row["proposed_version"]),
        },
    )
    return consumed


async def invalidate_unconsumed_reviews_for_entity(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str,
    entity_id: UUID,
    action_type: str | None = None,
    reason: str = "entity_state_changed",
    actor_user_id: UUID | None = None,
    exclude_review_id: UUID | None = None,
) -> int:
    """Invalidate open or approved-unconsumed reviews when an entity changes or voids."""
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    now = utcnow()
    clauses = [
        review_items_table.c.organization_id == organization_id,
        review_items_table.c.entity_type == entity_type,
        review_items_table.c.entity_id == entity_id,
        review_items_table.c.consumed_at.is_(None),
        review_items_table.c.status.in_(
            (
                ReviewLifecycleStatus.pending.value,
                ReviewLifecycleStatus.claimed.value,
                ReviewLifecycleStatus.changes_requested.value,
                ReviewLifecycleStatus.information_requested.value,
                ReviewLifecycleStatus.approved.value,
                ReviewLifecycleStatus.modified.value,
            )
        ),
    ]
    if action_type is not None:
        clauses.append(review_items_table.c.action_type == action_type)
    if exclude_review_id is not None:
        clauses.append(review_items_table.c.id != exclude_review_id)
    invalidated_rows = (
        (
            await session.execute(
                sa.update(review_items_table)
                .where(*clauses)
                .values(
                    status=ReviewLifecycleStatus.invalidated.value,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    invalidated_at=now,
                    resolved_at=now,
                    invalidated_reason=reason,
                    updated_at=now,
                )
                .returning(review_items_table.c.id, review_items_table.c.task_id)
            )
        )
        .mappings()
        .all()
    )
    if invalidated_rows:
        inv_ids = [r["id"] for r in invalidated_rows]
        await session.execute(
            sa.update(review_information_requests_table)
            .where(
                review_information_requests_table.c.organization_id == organization_id,
                review_information_requests_table.c.review_item_id.in_(inv_ids),
                review_information_requests_table.c.status == "open",
            )
            .values(status="cancelled", updated_at=now)
        )
    for inv_row in invalidated_rows:
        await record_runtime_audit_event(
            session,
            organization_id=organization_id,
            task_id=inv_row.get("task_id"),
            actor_user_id=actor_user_id,
            actor_role=None,
            event_type="review.invalidated",
            entity_type="review_item",
            entity_id=inv_row["id"],
            details={"reason": reason, "entity_type": entity_type, "entity_id": str(entity_id)},
        )
    return len(invalidated_rows)


async def sync_approved_posting_review(
    session: AsyncSession,
    *,
    organization_id: UUID,
    action_type: str,
    entity_type: str,
    entity_id: UUID,
    summary: str,
    evidence: dict[str, Any],
    proposed_payload: dict[str, Any],
    decided_by: UUID,
    actor_role: str,
    notes: str = "Approved by active staff reviewer",
    ttl_hours: float = 168.0,
) -> Mapping[str, Any]:
    """Promote open shared review or create canonical approved review_items record."""
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    now = utcnow()
    stored_payload = dict(proposed_payload)
    payload_hash = compute_payload_sha256(stored_payload)
    cat_val, risk_val, perm_val = _resolve_category_risk_permission(
        action_type=action_type,
        kind=f"{entity_type}_posting_approval",
        entity_type=entity_type,
    )

    open_rows = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.action_type == action_type,
                    review_items_table.c.entity_type == entity_type,
                    review_items_table.c.entity_id == entity_id,
                    review_items_table.c.status.in_(_OPEN_STATUS_VALUES),
                )
                .with_for_update()
            )
        )
        .mappings()
        .all()
    )
    for blocker in open_rows:
        st = str(blocker["status"])
        if st == ReviewLifecycleStatus.changes_requested.value:
            raise ConflictError(
                "Cannot directly approve while a 'changes_requested' review is awaiting "
                "corrective reprocessing."
            )
        if st == ReviewLifecycleStatus.information_requested.value:
            raise ConflictError(
                "Cannot directly approve while an 'information_requested' review is awaiting "
                "customer information."
            )
    open_row = next(
        (
            r
            for r in open_rows
            if str(r["status"])
            in (ReviewLifecycleStatus.pending.value, ReviewLifecycleStatus.claimed.value)
        ),
        None,
    )
    if open_row is not None:
        _assert_not_self_actor(open_row, actor_user_id=decided_by, action="approve")
        _assert_not_claimed_by_other(
            open_row,
            actor_user_id=decided_by,
            now=now,
            allow_admin_override=True,
            actor_role=actor_role,
        )
        _assert_required_permission(open_row, actor_role=actor_role)
        p_task_id: UUID | None = open_row.get("task_id")
        await _assert_parent_task_active_for_review(
            session,
            organization_id=organization_id,
            task_id=p_task_id,
            review_id=open_row["id"],
            allow_waiting_input=False,
        )
        p_exp = ensure_utc(open_row.get("expires_at"))
        if p_exp is not None and p_exp <= now:
            await _mark_row_expired_in_tx(session, row=open_row, now=now)
            raise ReviewGoneError(f"Review item {open_row['id']} expired at {p_exp.isoformat()}.")

        next_version = int(open_row["proposed_version"])
        if payload_hash != open_row["proposed_payload_hash"]:
            prev_ver_row = await _get_latest_proposal_version_row(
                session,
                organization_id=organization_id,
                action_type=action_type,
                entity_type=entity_type,
                entity_id=entity_id,
            )
            max_item_ver = int(
                (
                    await session.execute(
                        sa.select(
                            sa.func.coalesce(sa.func.max(review_items_table.c.proposed_version), 0)
                        ).where(
                            review_items_table.c.organization_id == organization_id,
                            review_items_table.c.action_type == action_type,
                            review_items_table.c.entity_type == entity_type,
                            review_items_table.c.entity_id == entity_id,
                        )
                    )
                ).scalar_one()
            )
            next_version = (
                max(max_item_ver, int(prev_ver_row["version_number"]) if prev_ver_row else 0) + 1
            )
            await _insert_proposal_version(
                session,
                organization_id=organization_id,
                review_item_id=open_row["id"],
                predecessor_review_id=None,
                predecessor_version_id=prev_ver_row["id"] if prev_ver_row else None,
                version_number=next_version,
                action_type=action_type,
                entity_type=entity_type,
                entity_id=entity_id,
                payload=stored_payload,
                payload_hash=payload_hash,
                change_reason="Domain staff approval aligned payload",
                created_by=decided_by,
                created_by_role=actor_role,
                created_at=now,
            )

        updated = (
            (
                await session.execute(
                    sa.update(review_items_table)
                    .where(review_items_table.c.id == open_row["id"])
                    .values(
                        status=ReviewLifecycleStatus.approved.value,
                        decision={"notes": notes},
                        decided_by=decided_by,
                        decided_at=now,
                        resolved_at=now,
                        claimed_by=None,
                        claimed_at=None,
                        claim_expires_at=None,
                        proposed_payload=stored_payload,
                        proposed_payload_hash=payload_hash,
                        proposed_version=next_version,
                        updated_at=now,
                    )
                    .returning(review_items_table)
                )
            )
            .mappings()
            .one()
        )
        await record_runtime_audit_event(
            session,
            organization_id=organization_id,
            task_id=p_task_id,
            actor_user_id=decided_by,
            actor_role=actor_role,
            event_type="review.approved",
            entity_type="review_item",
            entity_id=updated["id"],
            details={
                "action_type": action_type,
                "entity_type": entity_type,
                "entity_id": str(entity_id),
                "proposed_version": next_version,
                "source": "staff_domain_approval",
            },
        )
        if p_task_id is not None:
            await record_task_event(
                session,
                organization_id=organization_id,
                task_id=p_task_id,
                event_type=EventType.review_resolved,
                event_subtype="review.approved",
                data={
                    "review_id": str(updated["id"]),
                    "status": ReviewLifecycleStatus.approved.value,
                    "decided_by": str(decided_by),
                },
            )
            await _maybe_resume_waiting_task(
                session, organization_id=organization_id, task_id=p_task_id, now=now
            )
        return updated

    # Reuse matching active unconsumed approval idempotently before invalidating stale ones.
    existing_approved = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.action_type == action_type,
                    review_items_table.c.entity_type == entity_type,
                    review_items_table.c.entity_id == entity_id,
                    review_items_table.c.consumed_at.is_(None),
                    review_items_table.c.status.in_(
                        (ReviewLifecycleStatus.approved.value, ReviewLifecycleStatus.modified.value)
                    ),
                )
                .order_by(review_items_table.c.proposed_version.desc())
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if existing_approved is not None:
        app_exp = ensure_utc(existing_approved.get("expires_at"))
        is_unexpired = app_exp is None or app_exp > now
        same_actor = (
            existing_approved.get("decided_by") is not None
            and UUID(str(existing_approved["decided_by"])) == decided_by
        )
        if (
            is_unexpired
            and same_actor
            and existing_approved["proposed_payload_hash"] == payload_hash
        ):
            return existing_approved

    # Expire/invalidate stale unconsumed approved records on re-approval.
    await invalidate_unconsumed_reviews_for_entity(
        session,
        organization_id=organization_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action_type=action_type,
        reason="reapproved_with_fresh_decision",
        actor_user_id=decided_by,
    )
    prev_ver_row = await _get_latest_proposal_version_row(
        session,
        organization_id=organization_id,
        action_type=action_type,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    max_ver = int(
        (
            await session.execute(
                sa.select(
                    sa.func.coalesce(sa.func.max(review_items_table.c.proposed_version), 0)
                ).where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.action_type == action_type,
                    review_items_table.c.entity_type == entity_type,
                    review_items_table.c.entity_id == entity_id,
                )
            )
        ).scalar_one()
    )
    next_version = max(max_ver, int(prev_ver_row["version_number"]) if prev_ver_row else 0) + 1
    review_id = uuid4()
    created = (
        (
            await session.execute(
                sa.insert(review_items_table)
                .values(
                    id=review_id,
                    organization_id=organization_id,
                    task_id=None,
                    agent_run_id=None,
                    bookkeeping_review_item_id=None,
                    review_category=cat_val,
                    risk_level=risk_val,
                    required_permission=perm_val,
                    kind=f"{entity_type}_posting_approval",
                    action_type=action_type,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    title=summary[:120],
                    explanation=summary,
                    summary=summary,
                    evidence=scrub_review_data(dict(evidence)),
                    evidence_refs=[],
                    suggested_action="Execute approved GL posting",
                    proposed_payload=stored_payload,
                    proposed_payload_hash=payload_hash,
                    proposed_version=next_version,
                    source_tool_execution_id=None,
                    predecessor_review_id=None,
                    related_document_ids=[],
                    requested_by=None,
                    assigned_reviewer_id=decided_by,
                    claimed_by=None,
                    claimed_at=None,
                    claim_expires_at=None,
                    status=ReviewLifecycleStatus.approved.value,
                    decision={"notes": notes},
                    decided_by=decided_by,
                    decided_at=now,
                    resolved_at=now,
                    expires_at=now + timedelta(hours=ttl_hours),
                    consumed_at=None,
                    consumed_by_execution_id=None,
                    invalidated_at=None,
                    invalidated_reason=None,
                    created_at=now,
                    updated_at=now,
                )
                .returning(review_items_table)
            )
        )
        .mappings()
        .one()
    )
    await _insert_proposal_version(
        session,
        organization_id=organization_id,
        review_item_id=review_id,
        predecessor_review_id=None,
        predecessor_version_id=prev_ver_row["id"] if prev_ver_row is not None else None,
        version_number=next_version,
        action_type=action_type,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=stored_payload,
        payload_hash=payload_hash,
        change_reason="Direct staff approval",
        created_by=decided_by,
        created_by_role=actor_role,
        created_at=now,
    )
    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=None,
        actor_user_id=decided_by,
        actor_role=actor_role,
        event_type="review.approved",
        entity_type="review_item",
        entity_id=review_id,
        details={
            "action_type": action_type,
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "proposed_version": next_version,
            "source": "direct_staff_approval",
        },
    )
    return created


__all__ = [
    "ReviewGoneError",
    "approve_review_item",
    "cancel_reviews_for_task",
    "claim_review_item",
    "create_or_get_review_item",
    "decide_review_item",
    "expire_overdue_reviews",
    "get_review_evidence",
    "get_review_history",
    "get_review_item_row",
    "invalidate_review_item",
    "invalidate_unconsumed_reviews_for_entity",
    "list_review_information_requests",
    "list_review_items",
    "list_review_proposal_versions",
    "list_review_queue_keyset",
    "reassign_review_item",
    "reject_review_item",
    "release_review_item",
    "request_review_changes",
    "request_review_information",
    "row_to_info_request",
    "row_to_proposal_version",
    "row_to_review_detail",
    "row_to_review_item",
    "scrub_review_data",
    "submit_review_information",
    "supersede_review_with_new_proposal",
    "sync_approved_posting_review",
    "verify_and_consume_review_approval",
]
