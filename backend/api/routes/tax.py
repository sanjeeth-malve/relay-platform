"""FastAPI routes for Phase 10 Tax Filing Agent — Indian GST Compliance."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    AuthContext,
    RequestScopeInput,
    get_current_user,
    get_request_scope_input,
    resolve_scoped_organization_id,
)
from backend.db.session import get_db_session
from backend.db.tax.gst_returns import (
    get_tax_return_draft_by_id,
    list_filing_attempts_for_draft,
    list_tax_discrepancies,
    list_tax_periods,
    list_tax_return_drafts,
    list_tax_return_versions,
)
from backend.schemas.shared.primitives import Period
from backend.schemas.tax import (
    GstFilingPollResponse,
    GstFilingSubmitResponse,
    GstPeriodListResponse,
    GstPeriodSummaryResponse,
    GstReadinessOut,
    GstReconciliationRunRequest,
    GstRequestApprovalRequest,
    GstRequestApprovalResponse,
    GstReturnDraftListResponse,
    GstReturnVersionListResponse,
    TaxAcknowledgementOut,
    TaxDiscrepancyOut,
    TaxDiscrepancyResolveRequest,
    TaxFilingAttemptOut,
    TaxReconciliationOut,
    TaxReturnDraftOut,
    TaxReturnPreparationRequest,
    TaxSubmitReturnRequest,
)
from backend.services.tax.gst_service import (
    compute_gst_period_summary,
    get_gst_acknowledgement,
    get_gst_export_document,
    get_gst_readiness,
    poll_gst_filing_status,
    prepare_gstr1_return,
    prepare_gstr3b_return,
    request_gst_return_approval,
    resolve_gst_discrepancy,
    run_gst_reconciliation,
    submit_gst_return_filing,
    validate_tax_return_draft,
)

router = APIRouter(prefix="/tax/gst", tags=["tax"])

_T = TypeVar("_T")


async def _run_in_tx(session: AsyncSession, fn: Callable[[], Awaitable[_T]]) -> _T:
    if session.in_transaction():
        return await fn()
    async with session.begin():
        return await fn()


async def _resolve_tax_org_and_actor(
    db_session: AsyncSession,
    *,
    current_user: AuthContext,
    requested_organization_id: UUID | None,
    action: str,
    require_staff: bool,
    scope: RequestScopeInput,
    for_share_in_tx: bool | None = None,
) -> UUID:
    target_org_id = await resolve_scoped_organization_id(
        db_session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=requested_organization_id,
        action=action,
        require_staff=require_staff,
        for_share_in_tx=require_staff if for_share_in_tx is None else for_share_in_tx,
    )
    assert target_org_id is not None
    return target_org_id


@router.get("/periods", response_model=GstPeriodListResponse)
async def list_tax_periods_endpoint(
    organization_id: UUID | None = Query(default=None),
    limit: int = Query(default=24, ge=1, le=100),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstPeriodListResponse:
    async def _op() -> GstPeriodListResponse:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="list GST tax periods",
            require_staff=False,
            scope=scope,
        )
        items = await list_tax_periods(db_session, organization_id=org_id, limit=limit)
        return GstPeriodListResponse(items=items, total=len(items))

    return await _run_in_tx(db_session, _op)


@router.get("/summary", response_model=GstPeriodSummaryResponse)
async def get_gst_period_summary_endpoint(
    period: Annotated[Period, Query(...)],
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstPeriodSummaryResponse:
    async def _op() -> GstPeriodSummaryResponse:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="view GST period compliance summary",
            require_staff=False,
            scope=scope,
        )
        return await compute_gst_period_summary(db_session, organization_id=org_id, period=period)

    return await _run_in_tx(db_session, _op)


@router.get("/readiness", response_model=GstReadinessOut)
async def get_gst_readiness_endpoint(
    period: Annotated[Period, Query(...)],
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstReadinessOut:
    async def _op() -> GstReadinessOut:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="check GST filing readiness",
            require_staff=False,
            scope=scope,
        )
        return await get_gst_readiness(
            db_session, organization_id=org_id, period=period, persist_period=False
        )

    return await _run_in_tx(db_session, _op)


@router.post("/reconcile", response_model=TaxReconciliationOut)
async def reconcile_gst_period_endpoint(
    payload: GstReconciliationRunRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> TaxReconciliationOut:
    async def _op() -> TaxReconciliationOut:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="run GST reconciliation",
            require_staff=True,
            scope=scope,
        )
        return await run_gst_reconciliation(
            db_session,
            organization_id=org_id,
            period=payload.period,
            gstr2b_records=payload.gstr2b_records,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )

    return await _run_in_tx(db_session, _op)


@router.get("/discrepancies", response_model=list[TaxDiscrepancyOut])
async def list_gst_discrepancies_endpoint(
    period: Annotated[Period, Query(...)],
    only_latest: bool = Query(default=True),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[TaxDiscrepancyOut]:
    async def _op() -> list[TaxDiscrepancyOut]:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="list GST discrepancies",
            require_staff=False,
            scope=scope,
        )
        return await list_tax_discrepancies(
            db_session,
            organization_id=org_id,
            period=period,
            only_latest_reconciliation=only_latest,
        )

    return await _run_in_tx(db_session, _op)


@router.post("/discrepancies/{discrepancy_id}/resolve", response_model=TaxDiscrepancyOut)
async def resolve_gst_discrepancy_endpoint(
    discrepancy_id: UUID = Path(...),
    payload: TaxDiscrepancyResolveRequest = ...,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> TaxDiscrepancyOut:
    async def _op() -> TaxDiscrepancyOut:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="resolve GST discrepancy",
            require_staff=True,
            scope=scope,
        )
        return await resolve_gst_discrepancy(
            db_session,
            organization_id=org_id,
            discrepancy_id=discrepancy_id,
            resolution_status=payload.resolution_status,
            resolution_notes=payload.resolution_notes,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )

    return await _run_in_tx(db_session, _op)


@router.post("/returns/gstr1/prepare", response_model=TaxReturnDraftOut)
async def prepare_gstr1_endpoint(
    payload: TaxReturnPreparationRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> TaxReturnDraftOut:
    async def _op() -> TaxReturnDraftOut:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="prepare GSTR-1 return draft",
            require_staff=True,
            scope=scope,
        )
        return await prepare_gstr1_return(
            db_session,
            organization_id=org_id,
            period=payload.period,
            change_reason=payload.change_reason,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )

    return await _run_in_tx(db_session, _op)


@router.post("/returns/gstr3b/prepare", response_model=TaxReturnDraftOut)
async def prepare_gstr3b_endpoint(
    payload: TaxReturnPreparationRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> TaxReturnDraftOut:
    async def _op() -> TaxReturnDraftOut:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="prepare GSTR-3B return draft",
            require_staff=True,
            scope=scope,
        )
        return await prepare_gstr3b_return(
            db_session,
            organization_id=org_id,
            period=payload.period,
            change_reason=payload.change_reason,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )

    return await _run_in_tx(db_session, _op)


@router.get("/returns", response_model=GstReturnDraftListResponse)
async def list_gst_return_drafts_endpoint(
    period: Annotated[Period | None, Query()] = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstReturnDraftListResponse:
    async def _op() -> GstReturnDraftListResponse:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="list GST return drafts",
            require_staff=False,
            scope=scope,
        )
        items = await list_tax_return_drafts(db_session, organization_id=org_id, period=period)
        return GstReturnDraftListResponse(items=items, total=len(items))

    return await _run_in_tx(db_session, _op)


@router.get("/returns/{draft_id}", response_model=TaxReturnDraftOut)
async def get_gst_return_draft_endpoint(
    draft_id: UUID = Path(...),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> TaxReturnDraftOut:
    async def _op() -> TaxReturnDraftOut:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="view GST return draft",
            require_staff=False,
            scope=scope,
        )
        return await get_tax_return_draft_by_id(
            db_session, organization_id=org_id, draft_id=draft_id
        )

    return await _run_in_tx(db_session, _op)


@router.get("/returns/{draft_id}/versions", response_model=GstReturnVersionListResponse)
async def list_gst_return_versions_endpoint(
    draft_id: UUID = Path(...),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstReturnVersionListResponse:
    async def _op() -> GstReturnVersionListResponse:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="view GST return versions",
            require_staff=False,
            scope=scope,
        )
        await get_tax_return_draft_by_id(db_session, organization_id=org_id, draft_id=draft_id)
        items = await list_tax_return_versions(
            db_session, organization_id=org_id, draft_id=draft_id
        )
        return GstReturnVersionListResponse(items=items, total=len(items))

    return await _run_in_tx(db_session, _op)


@router.post("/returns/{draft_id}/validate", response_model=TaxReturnDraftOut)
async def validate_gst_return_draft_endpoint(
    draft_id: UUID = Path(...),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> TaxReturnDraftOut:
    async def _op() -> TaxReturnDraftOut:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="validate GST return draft",
            require_staff=True,
            scope=scope,
        )
        return await validate_tax_return_draft(
            db_session,
            organization_id=org_id,
            draft_id=draft_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )

    return await _run_in_tx(db_session, _op)


@router.post("/returns/{draft_id}/request-approval", response_model=GstRequestApprovalResponse)
async def request_gst_return_approval_endpoint(
    draft_id: UUID = Path(...),
    payload: GstRequestApprovalRequest = GstRequestApprovalRequest(),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstRequestApprovalResponse:
    async def _op() -> GstRequestApprovalResponse:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="request HITL approval for GST return",
            require_staff=True,
            scope=scope,
        )
        updated_draft, review_row = await request_gst_return_approval(
            db_session,
            organization_id=org_id,
            draft_id=draft_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            summary=payload.summary,
        )
        return GstRequestApprovalResponse(
            draft=updated_draft,
            review_item_id=review_row["id"],
            review_status=str(review_row["status"]),
        )

    return await _run_in_tx(db_session, _op)


@router.post("/returns/{draft_id}/submit", response_model=GstFilingSubmitResponse)
async def submit_gst_return_endpoint(
    draft_id: UUID = Path(...),
    payload: TaxSubmitReturnRequest = ...,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstFilingSubmitResponse:
    async def _resolve() -> UUID:
        return await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="submit GST return for statutory filing",
            require_staff=True,
            scope=scope,
        )

    org_id = await _run_in_tx(db_session, _resolve)
    attempt, updated_draft = await submit_gst_return_filing(
        db_session,
        organization_id=org_id,
        draft_id=draft_id,
        idempotency_key=payload.idempotency_key,
        actor_user_id=current_user.user_id,
        actor_role=current_user.role.value,
        review_id=payload.review_item_id,
        expected_version=payload.expected_version,
        expected_payload_hash=payload.expected_payload_hash,
        provider_mode=payload.provider_mode,
        simulated_provider_mode=payload.simulated_provider_mode,
        auth_mode=scope.settings.AUTH_MODE,
    )
    return GstFilingSubmitResponse(attempt=attempt, draft=updated_draft)


@router.post("/filing-attempts/{attempt_id}/poll", response_model=GstFilingPollResponse)
async def poll_gst_filing_status_endpoint(
    attempt_id: UUID = Path(...),
    provider_mode: str | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstFilingPollResponse:
    async def _resolve() -> UUID:
        return await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="poll GST filing status",
            require_staff=True,
            scope=scope,
        )

    org_id = await _run_in_tx(db_session, _resolve)
    attempt, updated_draft = await poll_gst_filing_status(
        db_session,
        organization_id=org_id,
        attempt_id=attempt_id,
        actor_user_id=current_user.user_id,
        actor_role=current_user.role.value,
        provider_mode=provider_mode,
        auth_mode=scope.settings.AUTH_MODE,
    )
    return GstFilingPollResponse(attempt=attempt, draft=updated_draft)


@router.get("/returns/{draft_id}/attempts", response_model=list[TaxFilingAttemptOut])
async def list_gst_filing_attempts_endpoint(
    draft_id: UUID = Path(...),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[TaxFilingAttemptOut]:
    async def _op() -> list[TaxFilingAttemptOut]:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="view GST filing attempts",
            require_staff=False,
            scope=scope,
        )
        await get_tax_return_draft_by_id(db_session, organization_id=org_id, draft_id=draft_id)
        return await list_filing_attempts_for_draft(
            db_session, organization_id=org_id, draft_id=draft_id
        )

    return await _run_in_tx(db_session, _op)


@router.get("/returns/{draft_id}/acknowledgement", response_model=TaxAcknowledgementOut)
async def get_gst_acknowledgement_endpoint(
    draft_id: UUID = Path(...),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> TaxAcknowledgementOut:
    async def _op() -> TaxAcknowledgementOut:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="view GST filing acknowledgement",
            require_staff=False,
            scope=scope,
        )
        return await get_gst_acknowledgement(db_session, organization_id=org_id, draft_id=draft_id)

    return await _run_in_tx(db_session, _op)


@router.get("/returns/{draft_id}/export")
async def export_gst_return_json_endpoint(
    draft_id: UUID = Path(...),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    async def _op() -> tuple[str, dict[str, Any]]:
        org_id = await _resolve_tax_org_and_actor(
            db_session,
            current_user=current_user,
            requested_organization_id=organization_id,
            action="export GST return JSON package",
            require_staff=False,
            scope=scope,
        )
        return await get_gst_export_document(db_session, organization_id=org_id, draft_id=draft_id)

    filename, doc = await _run_in_tx(db_session, _op)
    content = json.dumps(doc, indent=2, sort_keys=True)
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
