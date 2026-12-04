"""FastAPI routes for Phase 8 Financial Statements, Reports & Exports."""

from __future__ import annotations

from datetime import date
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
from backend.schemas.accounting import CurrencyCode
from backend.schemas.reports import (
    BalanceSheetReportOut,
    CashFlowStatementOut,
    ExtendedTrialBalanceReportOut,
    FinancialReportType,
    GeneralLedgerReportOut,
    GstSummaryReportOut,
    ProfitAndLossReportOut,
    ReportExportFormat,
)
from backend.schemas.shared.primitives import Period
from backend.services.bookkeeping.report_exports import ReportModel, export_report_document
from backend.services.bookkeeping.reports import (
    generate_balance_sheet_report,
    generate_cash_flow_report,
    generate_general_ledger_report,
    generate_gst_summary_report,
    generate_profit_and_loss_report,
    generate_trial_balance_report,
)

router = APIRouter(tags=["bookkeeping"])


async def resolve_verified_report_org_id(
    db_session: AsyncSession,
    *,
    current_user: AuthContext,
    requested_organization_id: UUID | None,
    action: str,
    scope: RequestScopeInput,
) -> UUID:
    """Enforce tenant isolation and active actor/membership checks for bookkeeping reports."""
    target_org_id = await resolve_scoped_organization_id(
        db_session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=requested_organization_id,
        action=action,
        require_staff=False,
    )
    assert target_org_id is not None
    return target_org_id


@router.get("/bookkeeping/reports/profit-and-loss", response_model=ProfitAndLossReportOut)
async def get_profit_and_loss_report_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    period: Period | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    compare_prior_period: bool = Query(default=False),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> ProfitAndLossReportOut:
    org_id = await resolve_verified_report_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view profit and loss report",
        scope=scope,
    )
    return await generate_profit_and_loss_report(
        db_session,
        organization_id=org_id,
        currency=currency,
        period=period,
        start_date=start_date,
        end_date=end_date,
        compare_prior_period=compare_prior_period,
    )


@router.get("/bookkeeping/reports/balance-sheet", response_model=BalanceSheetReportOut)
async def get_balance_sheet_report_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    period: Period | None = Query(default=None),
    as_of_date: date | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> BalanceSheetReportOut:
    org_id = await resolve_verified_report_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view balance sheet report",
        scope=scope,
    )
    return await generate_balance_sheet_report(
        db_session,
        organization_id=org_id,
        currency=currency,
        period=period,
        as_of_date=as_of_date,
    )


@router.get("/bookkeeping/reports/trial-balance", response_model=ExtendedTrialBalanceReportOut)
async def get_extended_trial_balance_report_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    period: Period | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    include_zero_balance: bool = Query(default=False),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> ExtendedTrialBalanceReportOut:
    org_id = await resolve_verified_report_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view trial balance report",
        scope=scope,
    )
    return await generate_trial_balance_report(
        db_session,
        organization_id=org_id,
        currency=currency,
        period=period,
        start_date=start_date,
        end_date=end_date,
        include_zero_balance=include_zero_balance,
    )


@router.get("/bookkeeping/reports/cash-flow", response_model=CashFlowStatementOut)
async def get_cash_flow_report_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    period: Period | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> CashFlowStatementOut:
    org_id = await resolve_verified_report_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view cash flow statement",
        scope=scope,
    )
    return await generate_cash_flow_report(
        db_session,
        organization_id=org_id,
        currency=currency,
        period=period,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/bookkeeping/reports/general-ledger", response_model=GeneralLedgerReportOut)
async def get_general_ledger_report_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    account_id: UUID | None = Query(default=None),
    period: Period | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    party_id: UUID | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GeneralLedgerReportOut:
    org_id = await resolve_verified_report_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view general ledger report",
        scope=scope,
    )
    return await generate_general_ledger_report(
        db_session,
        organization_id=org_id,
        currency=currency,
        account_id=account_id,
        period=period,
        start_date=start_date,
        end_date=end_date,
        party_id=party_id,
        limit=limit,
        offset=offset,
        fetch_all_for_export=False,
    )


@router.get("/bookkeeping/reports/gst-summary", response_model=GstSummaryReportOut)
async def get_gst_summary_report_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    period: Period | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> GstSummaryReportOut:
    org_id = await resolve_verified_report_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view gst summary report",
        scope=scope,
    )
    return await generate_gst_summary_report(
        db_session,
        organization_id=org_id,
        currency=currency,
        period=period,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/bookkeeping/reports/{report_type}/export")
async def export_financial_report_endpoint(
    report_type: FinancialReportType = Path(...),
    export_format: ReportExportFormat = Query(..., alias="format"),
    currency: CurrencyCode = Query(default="INR"),
    period: Period | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    as_of_date: date | None = Query(default=None),
    compare_prior_period: bool = Query(default=False),
    include_zero_balance: bool = Query(default=False),
    account_id: UUID | None = Query(default=None),
    party_id: UUID | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    org_id = await resolve_verified_report_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action=f"export {report_type.value} report",
        scope=scope,
    )

    report: ReportModel
    if report_type == FinancialReportType.profit_and_loss:
        report = await generate_profit_and_loss_report(
            db_session,
            organization_id=org_id,
            currency=currency,
            period=period,
            start_date=start_date,
            end_date=end_date,
            compare_prior_period=compare_prior_period,
        )
    elif report_type == FinancialReportType.balance_sheet:
        report = await generate_balance_sheet_report(
            db_session,
            organization_id=org_id,
            currency=currency,
            period=period,
            as_of_date=as_of_date,
        )
    elif report_type == FinancialReportType.trial_balance:
        report = await generate_trial_balance_report(
            db_session,
            organization_id=org_id,
            currency=currency,
            period=period,
            start_date=start_date,
            end_date=end_date,
            include_zero_balance=include_zero_balance,
        )
    elif report_type == FinancialReportType.cash_flow:
        report = await generate_cash_flow_report(
            db_session,
            organization_id=org_id,
            currency=currency,
            period=period,
            start_date=start_date,
            end_date=end_date,
        )
    elif report_type == FinancialReportType.general_ledger:
        report = await generate_general_ledger_report(
            db_session,
            organization_id=org_id,
            currency=currency,
            account_id=account_id,
            period=period,
            start_date=start_date,
            end_date=end_date,
            party_id=party_id,
            fetch_all_for_export=True,
        )
    else:
        report = await generate_gst_summary_report(
            db_session,
            organization_id=org_id,
            currency=currency,
            period=period,
            start_date=start_date,
            end_date=end_date,
        )

    payload = export_report_document(report=report, export_format=export_format)
    return Response(
        content=payload.content,
        media_type=payload.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{payload.filename}"',
            "Cache-Control": "no-store",
        },
    )
