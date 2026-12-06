"""Database-backed Human-in-the-Loop review queue and lifecycle routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    AuthContext,
    RequestScopeInput,
    assert_reviewer_permission,
    get_current_user,
    get_request_scope_input,
    require_reviewer,
    require_reviewer_permission,
    resolve_scoped_organization_id,
    revalidate_actor_membership_in_tx,
)
from backend.core.errors import BadRequestError, ForbiddenError, NotFoundError
from backend.db.runtime.reviews import (
    approve_review_item as repo_approve_review_item,
)
from backend.db.runtime.reviews import (
    claim_review_item as repo_claim_review_item,
)
from backend.db.runtime.reviews import (
    decide_review_item as repo_decide_review_item,
)
from backend.db.runtime.reviews import (
    expire_overdue_reviews,
    get_review_item_row,
    row_to_review_detail,
    row_to_review_item,
)
from backend.db.runtime.reviews import (
    get_review_evidence as repo_get_review_evidence,
)
from backend.db.runtime.reviews import (
    get_review_history as repo_get_review_history,
)
from backend.db.runtime.reviews import (
    list_review_information_requests as repo_list_review_information_requests,
)
from backend.db.runtime.reviews import (
    list_review_items as repo_list_review_items,
)
from backend.db.runtime.reviews import (
    list_review_proposal_versions as repo_list_review_proposal_versions,
)
from backend.db.runtime.reviews import (
    list_review_queue_keyset as repo_list_review_queue_keyset,
)
from backend.db.runtime.reviews import (
    reassign_review_item as repo_reassign_review_item,
)
from backend.db.runtime.reviews import (
    reject_review_item as repo_reject_review_item,
)
from backend.db.runtime.reviews import (
    release_review_item as repo_release_review_item,
)
from backend.db.runtime.reviews import (
    request_review_changes as repo_request_review_changes,
)
from backend.db.runtime.reviews import (
    request_review_information as repo_request_review_information,
)
from backend.db.runtime.reviews import (
    submit_review_information as repo_submit_review_information,
)
from backend.db.session import get_db_session
from backend.schemas.membership import ReviewerPermission
from backend.schemas.reviews import (
    ReviewApproveRequest,
    ReviewCategory,
    ReviewClaimRequest,
    ReviewDetailBundleOut,
    ReviewDetailOut,
    ReviewEvidenceOut,
    ReviewLifecycleStatus,
    ReviewProposalVersionOut,
    ReviewQueuePageOut,
    ReviewReassignRequest,
    ReviewRejectRequest,
    ReviewReleaseRequest,
    ReviewRequestChangesInput,
    ReviewRequestInfoInput,
    ReviewRespondInfoInput,
    ReviewRiskLevel,
)
from backend.schemas.shared.enums import ReviewStatus, Role
from backend.schemas.shared.reviews import ReviewDecision, ReviewItem

router = APIRouter(prefix="/reviews", tags=["reviews"])

_T = TypeVar("_T")

_VALID_STATUS_FILTERS: frozenset[str] = frozenset(s.value for s in ReviewLifecycleStatus)
_VALID_CATEGORIES: frozenset[str] = frozenset(c.value for c in ReviewCategory)
_VALID_RISK_LEVELS: frozenset[str] = frozenset(r.value for r in ReviewRiskLevel)
_COMPLETED_STATUSES: tuple[str, ...] = (
    ReviewLifecycleStatus.approved.value,
    ReviewLifecycleStatus.rejected.value,
    ReviewLifecycleStatus.modified.value,
    ReviewLifecycleStatus.expired.value,
    ReviewLifecycleStatus.cancelled.value,
    ReviewLifecycleStatus.superseded.value,
    ReviewLifecycleStatus.invalidated.value,
    ReviewLifecycleStatus.consumed.value,
)


class ReviewListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ReviewItem]
    total: int
    limit: int
    offset: int
    next_cursor: str | None = None


class ReviewHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review: dict[str, Any]
    audit_events: list[dict[str, Any]]
    consumed_execution: dict[str, Any] | None = None
    proposal_versions: list[dict[str, Any]] = Field(default_factory=list)
    information_requests: list[dict[str, Any]] = Field(default_factory=list)
    tool_executions: list[dict[str, Any]] = Field(default_factory=list)
    task_events: list[dict[str, Any]] = Field(default_factory=list)
    final_outcome: str | None = None


class ReviewAuditSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    event_type: str
    created_at: datetime


async def _end_read_tx_cleanly(session: AsyncSession) -> None:
    if session.in_transaction():
        await session.rollback()


def _validate_queue_filters(
    *,
    status: str | None,
    category: str | None,
    risk_level: str | None,
    completed_only: bool,
) -> tuple[str | None, tuple[str, ...] | None]:
    if status is not None and status not in _VALID_STATUS_FILTERS:
        allowed = ", ".join(sorted(_VALID_STATUS_FILTERS))
        raise BadRequestError(f"Invalid review status '{status}'. Expected one of: {allowed}.")
    if category is not None and category not in _VALID_CATEGORIES:
        allowed = ", ".join(sorted(_VALID_CATEGORIES))
        raise BadRequestError(f"Invalid review category '{category}'. Expected one of: {allowed}.")
    if risk_level is not None and risk_level not in _VALID_RISK_LEVELS:
        allowed = ", ".join(sorted(_VALID_RISK_LEVELS))
        raise BadRequestError(f"Invalid risk_level '{risk_level}'. Expected one of: {allowed}.")
    statuses = _COMPLETED_STATUSES if (completed_only and status is None) else None
    return status, statuses


async def _run_write_with_expiry_sweep(
    session: AsyncSession,
    *,
    organization_id: UUID | None,
    review_id: UUID,
    fn: Callable[[], Awaitable[_T]],
) -> _T:
    if session.in_transaction():
        return await fn()
    async with session.begin():
        await expire_overdue_reviews(session, organization_id=organization_id, review_id=review_id)
    async with session.begin():
        return await fn()


async def _run_verified_review_write(
    session: AsyncSession,
    *,
    current_user: AuthContext,
    scope: RequestScopeInput,
    requested_organization_id: UUID | None,
    review_id: UUID,
    action: str,
    require_staff: bool,
    fn: Callable[[UUID | None], Awaitable[_T]],
) -> _T:
    """Resolve org scope, run expiry sweep, and re-verify membership inside the write tx."""
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=requested_organization_id,
        action=action,
        require_staff=require_staff,
        allow_unscoped_staff_in_dev=True,
    )

    async def _verified_op() -> _T:
        await revalidate_actor_membership_in_tx(
            session,
            current_user=current_user,
            settings=scope.settings,
            organization_id=target_org,
            action=action,
            require_staff=require_staff,
        )
        return await fn(target_org)

    return await _run_write_with_expiry_sweep(
        session, organization_id=target_org, review_id=review_id, fn=_verified_op
    )


@router.get(
    "",
    response_model=ReviewListResponse,
    summary="List persisted review queue items (backward-compatible projection)",
)
async def list_reviews(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = Query(default=None),
    status: str | None = Query(default=None),
    task_id: UUID | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    category: str | None = Query(default=None),
    risk_level: str | None = Query(default=None),
    assigned_to_me: bool = Query(default=False),
    claimed_by_me: bool = Query(default=False),
    completed_only: bool = Query(default=False),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewListResponse:
    norm_status, statuses = _validate_queue_filters(
        status=status, category=category, risk_level=risk_level, completed_only=completed_only
    )
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="list review items",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    assigned_uid = current_user.user_id if assigned_to_me else None
    claimed_uid = current_user.user_id if claimed_by_me else None
    try:
        items, total = await repo_list_review_items(
            session,
            organization_id=target_org,
            status=norm_status,
            statuses=statuses,
            task_id=task_id,
            review_category=category,
            risk_level=risk_level,
            assigned_user_id=assigned_uid,
            claimed_by_user_id=claimed_uid,
            date_from=date_from,
            date_to=date_to,
            cursor=cursor,
            limit=limit,
            offset=offset,
        )
        page = await repo_list_review_queue_keyset(
            session,
            organization_id=target_org,
            status=norm_status,
            statuses=statuses,
            task_id=task_id,
            review_category=category,
            risk_level=risk_level,
            assigned_user_id=assigned_uid,
            claimed_by_user_id=claimed_uid,
            date_from=date_from,
            date_to=date_to,
            cursor=cursor,
            limit=limit,
        )
    finally:
        await _end_read_tx_cleanly(session)
    return ReviewListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        next_cursor=page.next_cursor,
    )


@router.get(
    "/queue",
    response_model=ReviewQueuePageOut,
    summary="Keyset-paginated rich HITL review queue",
)
async def list_review_queue(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None),
    status: str | None = Query(default=None),
    task_id: UUID | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    category: str | None = Query(default=None),
    risk_level: str | None = Query(default=None),
    assigned_to_me: bool = Query(default=False),
    claimed_by_me: bool = Query(default=False),
    completed_only: bool = Query(default=False),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewQueuePageOut:
    norm_status, statuses = _validate_queue_filters(
        status=status, category=category, risk_level=risk_level, completed_only=completed_only
    )
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="list review queue",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    assigned_uid = current_user.user_id if assigned_to_me else None
    claimed_uid = current_user.user_id if claimed_by_me else None
    try:
        return await repo_list_review_queue_keyset(
            session,
            organization_id=target_org,
            status=norm_status,
            statuses=statuses,
            task_id=task_id,
            review_category=category,
            risk_level=risk_level,
            assigned_user_id=assigned_uid,
            claimed_by_user_id=claimed_uid,
            date_from=date_from,
            date_to=date_to,
            cursor=cursor,
            limit=limit,
        )
    finally:
        await _end_read_tx_cleanly(session)


@router.get(
    "/{review_id}",
    response_model=ReviewItem,
    summary="Get a persisted review item by ID",
)
async def get_review(
    review_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewItem:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="get review item",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        row = await get_review_item_row(session, organization_id=target_org, review_id=review_id)
        if row is None:
            raise NotFoundError(f"Review item {review_id} was not found.")
    finally:
        await _end_read_tx_cleanly(session)
    return row_to_review_item(row)


@router.get(
    "/{review_id}/detail",
    response_model=ReviewDetailBundleOut,
    summary="Inspect rich review detail, proposal versions, info requests, and sanitized evidence",
)
async def get_review_detail_bundle(
    review_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailBundleOut:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="inspect review detail",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        row = await get_review_item_row(session, organization_id=target_org, review_id=review_id)
        if row is None:
            raise NotFoundError(f"Review item {review_id} was not found.")
        org_id = row["organization_id"]
        detail = row_to_review_detail(row)
        versions = await repo_list_review_proposal_versions(
            session, organization_id=org_id, review_id=review_id, include_entity_chain=True
        )
        chain_ids = list({review_id, *(v.review_item_id for v in versions)})
        info_reqs = await repo_list_review_information_requests(
            session, organization_id=org_id, review_ids=chain_ids
        )
        evidence_bundle = await repo_get_review_evidence(
            session, organization_id=org_id, review_id=review_id
        )
    finally:
        await _end_read_tx_cleanly(session)
    return ReviewDetailBundleOut(
        review=detail,
        proposal_versions=versions,
        information_requests=info_reqs,
        evidence_bundle=evidence_bundle,
    )


@router.get(
    "/{review_id}/versions",
    response_model=list[ReviewProposalVersionOut],
    summary="List immutable proposal versions across a review chain",
)
async def list_review_versions(
    review_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> list[ReviewProposalVersionOut]:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="list review proposal versions",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        row = await get_review_item_row(session, organization_id=target_org, review_id=review_id)
        if row is None:
            raise NotFoundError(f"Review item {review_id} was not found.")
        return await repo_list_review_proposal_versions(
            session,
            organization_id=row["organization_id"],
            review_id=review_id,
            include_entity_chain=True,
        )
    finally:
        await _end_read_tx_cleanly(session)


@router.get(
    "/{review_id}/evidence",
    response_model=ReviewEvidenceOut,
    summary="Inspect sanitized review evidence bundle without secret or raw path leaks",
)
async def get_review_evidence(
    review_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewEvidenceOut:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="inspect review evidence",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        row = await get_review_item_row(session, organization_id=target_org, review_id=review_id)
        if row is None:
            raise NotFoundError(f"Review item {review_id} was not found.")
        return await repo_get_review_evidence(
            session, organization_id=row["organization_id"], review_id=review_id
        )
    finally:
        await _end_read_tx_cleanly(session)


@router.get(
    "/{review_id}/history",
    response_model=ReviewHistoryResponse,
    summary=(
        "Inspect lifecycle metadata, audit history, versions, and consumption for a review item"
    ),
)
async def get_review_history(
    review_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewHistoryResponse:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="inspect review history",
        require_staff=False,
        allow_unscoped_staff_in_dev=True,
    )
    try:
        row = await get_review_item_row(session, organization_id=target_org, review_id=review_id)
        if row is None:
            raise NotFoundError(f"Review item {review_id} was not found.")
        history = await repo_get_review_history(
            session, organization_id=row["organization_id"], review_id=review_id
        )
    finally:
        await _end_read_tx_cleanly(session)
    return ReviewHistoryResponse(**history)


@router.post(
    "/{review_id}/claim",
    response_model=ReviewDetailOut,
    summary="Claim a pending review item exclusively for a staff reviewer",
)
async def claim_review(
    review_id: UUID,
    payload: ReviewClaimRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailOut:
    req = payload or ReviewClaimRequest()

    async def _op(target_org: UUID | None):
        return await repo_claim_review_item(
            session,
            organization_id=target_org,
            review_id=review_id,
            reviewer_id=current_user.user_id,
            actor_role=current_user.role.value,
            ttl_minutes=req.ttl_minutes,
            expected_version=req.expected_version,
        )

    row = await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="claim review item",
        require_staff=True,
        fn=_op,
    )
    return row_to_review_detail(row)


@router.post(
    "/{review_id}/release",
    response_model=ReviewDetailOut,
    summary="Release a claimed review item back to pending",
)
async def release_review(
    review_id: UUID,
    payload: ReviewReleaseRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailOut:
    req = payload or ReviewReleaseRequest()

    async def _op(target_org: UUID | None):
        return await repo_release_review_item(
            session,
            organization_id=target_org,
            review_id=review_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            reason=req.reason,
        )

    row = await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="release review item",
        require_staff=True,
        fn=_op,
    )
    return row_to_review_detail(row)


@router.post(
    "/{review_id}/reassign",
    response_model=ReviewDetailOut,
    summary="Admin reassignment of a pending or claimed review item to another active staff user",
)
async def reassign_review(
    review_id: UUID,
    payload: ReviewReassignRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailOut:
    if current_user.role != Role.admin:
        raise ForbiddenError("Only an active admin may reassign reviews.")

    async def _op(target_org: UUID | None):
        return await repo_reassign_review_item(
            session,
            organization_id=target_org,
            review_id=review_id,
            admin_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            assignee_user_id=payload.assignee_user_id,
            reason=payload.reason,
            ttl_minutes=payload.ttl_minutes,
            enforce_org_membership=(scope.settings.AUTH_MODE == "prod"),
        )

    row = await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="reassign review item",
        require_staff=True,
        fn=_op,
    )
    return row_to_review_detail(row)


@router.post(
    "/{review_id}/approve",
    response_model=ReviewDetailOut,
    summary="Explicitly approve a review item with optional version and hash pinning",
)
async def approve_review(
    review_id: UUID,
    payload: ReviewApproveRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.review_approve)
    ),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailOut:
    req = payload or ReviewApproveRequest()

    async def _op(target_org: UUID | None):
        row, _tid, _resumed = await repo_approve_review_item(
            session,
            organization_id=target_org,
            review_id=review_id,
            decided_by=current_user.user_id,
            actor_role=current_user.role.value,
            notes=req.notes,
            expected_version=req.expected_version,
            expected_payload_hash=req.expected_payload_hash,
        )
        return row

    row = await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="approve review item",
        require_staff=True,
        fn=_op,
    )
    return row_to_review_detail(row)


@router.post(
    "/{review_id}/reject",
    response_model=ReviewDetailOut,
    summary=(
        "Explicitly reject a review item with structured reason and optional category disposition"
    ),
)
async def reject_review(
    review_id: UUID,
    payload: ReviewRejectRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailOut:
    async def _op(target_org: UUID | None):
        row, _tid, _resumed = await repo_reject_review_item(
            session,
            organization_id=target_org,
            review_id=review_id,
            decided_by=current_user.user_id,
            actor_role=current_user.role.value,
            reason=payload.reason,
            disposition=payload.disposition,
            expected_version=payload.expected_version,
        )
        return row

    row = await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="reject review item",
        require_staff=True,
        fn=_op,
    )
    return row_to_review_detail(row)


@router.post(
    "/{review_id}/request-changes",
    response_model=ReviewDetailOut,
    summary="Request structured corrections and enqueue AI/deterministic proposal revision",
)
async def request_changes(
    review_id: UUID,
    payload: ReviewRequestChangesInput,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailOut:
    async def _op(target_org: UUID | None):
        row, _tid, _resumed = await repo_request_review_changes(
            session,
            organization_id=target_org,
            review_id=review_id,
            reviewer_id=current_user.user_id,
            actor_role=current_user.role.value,
            comments=payload.comments,
            changes=payload.changes,
            expected_version=payload.expected_version,
        )
        return row

    row = await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="request review changes",
        require_staff=True,
        fn=_op,
    )
    return row_to_review_detail(row)


@router.post(
    "/{review_id}/request-info",
    response_model=ReviewDetailOut,
    summary="Request missing documents or facts and pause parent task in waiting_input",
)
async def request_info(
    review_id: UUID,
    payload: ReviewRequestInfoInput,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailOut:
    async def _op(target_org: UUID | None):
        row, _info = await repo_request_review_information(
            session,
            organization_id=target_org,
            review_id=review_id,
            reviewer_id=current_user.user_id,
            actor_role=current_user.role.value,
            question=payload.question,
            explanation=payload.explanation,
            required_fields=payload.required_fields,
            required_document_kind=(
                payload.required_document_kind.value
                if payload.required_document_kind is not None
                else None
            ),
            responder_policy=payload.responder_policy,
            expected_version=payload.expected_version,
        )
        return row

    row = await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="request additional review information",
        require_staff=True,
        fn=_op,
    )
    return row_to_review_detail(row)


@router.post(
    "/{review_id}/respond-info",
    response_model=ReviewDetailOut,
    summary="Supply requested information or documents and resume the waiting task",
)
async def respond_info(
    review_id: UUID,
    payload: ReviewRespondInfoInput,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewDetailOut:
    async def _op(target_org: UUID | None):
        row, _info, _resumed = await repo_submit_review_information(
            session,
            organization_id=target_org,
            review_id=review_id,
            responder_id=current_user.user_id,
            responder_role=current_user.role.value,
            response_text=payload.response_text,
            response_data=payload.response_data,
            linked_document_ids=payload.linked_document_ids,
        )
        return row

    row = await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="respond to review information request",
        require_staff=False,
        fn=_op,
    )
    return row_to_review_detail(row)


@router.post(
    "/{review_id}/decide",
    response_model=ReviewItem,
    summary="Submit a human decision on a review item (backward-compatible endpoint)",
)
async def decide_review(
    review_id: UUID,
    payload: ReviewDecision,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
) -> ReviewItem:
    """Decide a pending or claimed review item with anti-self-approval & automatic task resume."""
    if payload.status not in (
        ReviewStatus.approved,
        ReviewStatus.rejected,
        ReviewStatus.modified,
    ):
        raise BadRequestError("Decision status must be approved, rejected, or modified.")
    if payload.status in (ReviewStatus.approved, ReviewStatus.modified):
        assert_reviewer_permission(
            current_user,
            ReviewerPermission.review_approve,
            settings=scope.settings,
            requested_organization_id=organization_id,
        )

    async def _op(target_org: UUID | None) -> ReviewItem:
        item, _tid, _resumed = await repo_decide_review_item(
            session,
            organization_id=target_org,
            review_id=review_id,
            decided_by=current_user.user_id,
            actor_role=current_user.role.value,
            decision=payload,
        )
        return item

    return await _run_verified_review_write(
        session,
        current_user=current_user,
        scope=scope,
        requested_organization_id=organization_id,
        review_id=review_id,
        action="decide review item",
        require_staff=True,
        fn=_op,
    )
