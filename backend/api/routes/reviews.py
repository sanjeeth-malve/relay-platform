"""Human-in-the-loop review queue stub routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from backend.api.stubs.fixtures import (
    get_stub_review,
    list_stub_reviews,
    update_stub_review,
)
from backend.auth.dependencies import AuthContext, get_current_user, require_reviewer
from backend.core.errors import ConflictError, NotFoundError
from backend.schemas.shared.enums import ReviewStatus
from backend.schemas.shared.pagination import PaginatedResponse
from backend.schemas.shared.reviews import ReviewDecision, ReviewItem

router = APIRouter(prefix="/reviews", tags=["reviews"])


@router.get(
    "",
    response_model=PaginatedResponse[ReviewItem],
    summary="List review queue items (stub)",
)
async def list_reviews(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    review_status: ReviewStatus | None = Query(default=None, alias="status"),
    task_id: UUID | None = Query(default=None),
    _current_user: AuthContext = Depends(get_current_user),
) -> PaginatedResponse[ReviewItem]:
    all_items = list_stub_reviews(status=review_status, task_id=task_id)
    return PaginatedResponse[ReviewItem](
        items=all_items[offset : offset + limit],
        total=len(all_items),
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{review_id}",
    response_model=ReviewItem,
    summary="Get a review item by ID (stub)",
)
async def get_review(
    review_id: UUID,
    _current_user: AuthContext = Depends(get_current_user),
) -> ReviewItem:
    review = get_stub_review(review_id)
    if review is None:
        raise NotFoundError("The requested review item could not be found.")
    return review


@router.post(
    "/{review_id}/decide",
    response_model=ReviewItem,
    summary="Submit a human decision on a review item (stub)",
)
async def decide_review(
    review_id: UUID,
    payload: ReviewDecision,
    current_user: AuthContext = Depends(require_reviewer),
) -> ReviewItem:
    review = get_stub_review(review_id)
    if review is None:
        raise NotFoundError("The requested review item could not be found.")
    if review.status != ReviewStatus.pending:
        raise ConflictError(f"Review item already decided with status '{review.status}'.")
    return update_stub_review(
        review,
        status=payload.status,
        decision=payload.decision,
        decided_by=current_user.user_id,
    )
