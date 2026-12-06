"""FastAPI routes for Bookkeeping Phase 3 Accounting Engine & Phase 4 Bank Reconciliation."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Path, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.routes.documents import get_storage_client
from backend.auth.dependencies import (
    AuthContext,
    RequestScopeInput,
    assert_reviewer_permission,
    get_current_user,
    get_request_scope_input,
    require_reviewer,
    require_reviewer_permission,
    resolve_scoped_organization_id,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import BadRequestError, NotFoundError
from backend.db.bookkeeping.accounting import (
    create_journal_entry,
    get_accounting_invoice,
    get_general_ledger,
    get_journal_entry,
    get_trial_balance,
    list_accounting_expenses,
    list_accounting_invoices,
    list_journal_entries,
    update_draft_journal_entry,
)
from backend.db.bookkeeping.masters import (
    close_financial_period,
    create_account,
    create_financial_period,
    create_party,
    delete_account,
    get_party,
    list_accounts,
    list_audit_events,
    list_financial_periods,
    list_parties,
    list_review_items,
    reopen_financial_period,
    seed_default_chart_of_accounts,
    update_account,
    update_party,
)
from backend.db.bookkeeping.reconciliation import (
    create_bank_account,
    list_bank_accounts,
    list_bank_transactions,
    list_reconciliation_sessions,
    update_bank_account,
)
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import SupabaseStorageClient
from backend.rules.bookkeeping.reconciliation_rules import MAX_CSV_STATEMENT_BYTES
from backend.schemas.accounting import (
    AccountCreate,
    AccountingInvoiceCorrectionRequest,
    AccountingInvoiceCreate,
    AccountingInvoiceFromExtractionRequest,
    AccountingInvoiceOut,
    AccountingInvoicePostRequest,
    AccountingInvoiceWorkflowStatus,
    AccountingPartyCreate,
    AccountingPartyOut,
    AccountingPartyUpdate,
    AccountOut,
    AccountType,
    AccountUpdate,
    BookkeepingAuditEventOut,
    BookkeepingReviewDecisionRequest,
    BookkeepingReviewItemOut,
    BookkeepingReviewStatus,
    CurrencyCode,
    ExpenseClassification,
    ExpenseCreate,
    ExpenseFromExtractionRequest,
    ExpenseOut,
    ExpenseWorkflowStatus,
    FinancialPeriodCreate,
    FinancialPeriodOut,
    FinancialPeriodReopenRequest,
    GeneralLedgerOut,
    JournalEntryCreate,
    JournalEntryOut,
    JournalEntryUpdate,
    JournalReversalRequest,
    JournalSourceType,
    JournalStatus,
    PartyType,
    TrialBalanceOut,
)
from backend.schemas.bookkeeping import (
    DocumentExtractionOut,
    DocumentIntelligenceResult,
)
from backend.schemas.bookkeeping_workflow import (
    DocumentExtractRequest,
    ExtractBookkeepingDocumentInput,
    MonthlyCloseApiRunRequest,
    MonthlyClosePeriodSummary,
    MonthlyCloseRunRequest,
    MonthlyCloseRunResult,
)
from backend.schemas.membership import ReviewerPermission
from backend.schemas.reconciliation import (
    BankAccountCreate,
    BankAccountOut,
    BankAccountUpdate,
    BankAdjustmentApproveRequest,
    BankAdjustmentApproveResult,
    BankAdjustmentProposalRequest,
    BankAdjustmentSuggestionOut,
    BankCsvColumnMap,
    BankMatchLinkOut,
    BankStatementImportResult,
    BankTransactionMatchStatus,
    BankTransactionOut,
    ManualMatchCreateRequest,
    MatchRunRequest,
    MatchRunResult,
    ReconciliationReportOut,
    ReconciliationSessionCreate,
    ReconciliationSessionOut,
    ReconciliationSessionReopenRequest,
)
from backend.schemas.reviews import ExtractionCorrectionRequest
from backend.schemas.shared.pagination import PaginatedResponse
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    approve_accounting_invoice,
    correct_and_revalidate_invoice,
    create_accounting_expense,
    create_accounting_invoice,
    create_expense_from_extraction,
    create_invoice_from_extraction,
    post_accounting_expense,
    post_accounting_invoice,
    post_draft_journal,
    post_party_opening_balance,
    resolve_bookkeeping_review,
    revalidate_accounting_invoice,
    reverse_posted_journal,
)
from backend.services.bookkeeping.monthly_close import (
    get_period_close_status,
    run_monthly_close,
    tool_extract_document,
)
from backend.services.bookkeeping.reconciliation import (
    apply_manual_match,
    approve_and_post_bank_adjustment,
    complete_reconciliation,
    compute_reconciliation_report,
    create_reconciliation_session,
    import_csv_bank_statement,
    import_pdf_bank_statement_from_extraction,
    propose_bank_adjustment_for_review,
    reopen_reconciliation,
    run_deterministic_matching,
    suggest_bank_adjustment,
    unmatch_bank_transaction,
)
from backend.services.document_intelligence import (
    correct_document_extraction,
    list_document_extractions_for_document,
)

router = APIRouter(tags=["bookkeeping"])


class InvoicePostResult(BaseModel):
    invoice: AccountingInvoiceOut
    journal_entry: JournalEntryOut


class ExpenseApproveRequest(BaseModel):
    classification: ExpenseClassification | None = None
    expense_account_id: UUID | None = None


class ExpensePostResult(BaseModel):
    expense: ExpenseOut
    journal_entry: JournalEntryOut


class ManualMatchResult(BaseModel):
    bank_transaction: BankTransactionOut
    match_link: BankMatchLinkOut


class UnmatchRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ProposeAdjustmentResult(BaseModel):
    review_item_id: UUID


async def _resolve_verified_org_id(
    db_session: AsyncSession,
    *,
    current_user: AuthContext,
    requested_organization_id: UUID | None,
    action: str,
    scope: RequestScopeInput,
    require_staff: bool = False,
) -> UUID:
    target_org_id = await resolve_scoped_organization_id(
        db_session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=requested_organization_id,
        action=action,
        require_staff=require_staff,
    )
    assert target_org_id is not None
    return target_org_id


@asynccontextmanager
async def _verified_tx(
    db_session: AsyncSession,
    *,
    current_user: AuthContext,
    requested_organization_id: UUID | None,
    action: str,
    scope: RequestScopeInput,
    require_staff: bool = False,
) -> AsyncIterator[UUID]:
    if db_session.in_transaction():
        await db_session.commit()
    async with db_session.begin():
        target_org_id = await resolve_scoped_organization_id(
            db_session,
            current_user=current_user,
            settings=scope.settings,
            x_organization_id=scope.x_organization_id,
            requested_organization_id=requested_organization_id,
            action=action,
            require_staff=require_staff,
            for_share_in_tx=True,
        )
        assert target_org_id is not None
        yield target_org_id


async def _read_bounded_csv_upload(file: UploadFile) -> bytes:
    chunks: list[bytes] = []
    total = 0
    chunk_size = 64 * 1024
    try:
        while True:
            chunk = await file.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_CSV_STATEMENT_BYTES:
                raise BadRequestError(
                    f"CSV statement exceeds maximum upload size of {MAX_CSV_STATEMENT_BYTES} bytes."
                )
            chunks.append(chunk)
    finally:
        await file.close()
    raw = b"".join(chunks)
    if not raw:
        raise BadRequestError("Uploaded CSV bank statement file is empty.")
    return raw


# ---------------------------------------------------------------------------
# Chart of Accounts
# ---------------------------------------------------------------------------


@router.post("/bookkeeping/accounts/seed-default", response_model=list[AccountOut])
async def seed_coa_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> list[AccountOut]:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="seed default chart of accounts",
        require_staff=True,
        scope=scope,
    ) as org_id:
        return await seed_default_chart_of_accounts(
            db_session, organization_id=org_id, currency=currency
        )


@router.post(
    "/bookkeeping/accounts", response_model=AccountOut, status_code=status.HTTP_201_CREATED
)
async def create_account_endpoint(
    payload: AccountCreate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create chart of accounts entries",
        require_staff=True,
        scope=scope,
    ) as org_id:
        return await create_account(
            db_session,
            organization_id=org_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/bookkeeping/accounts", response_model=list[AccountOut])
async def list_accounts_endpoint(
    account_type: AccountType | None = Query(default=None),
    active_only: bool = Query(default=False),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> list[AccountOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list accounts",
        scope=scope,
    )
    return await list_accounts(
        db_session, organization_id=org_id, account_type=account_type, active_only=active_only
    )


@router.patch("/bookkeeping/accounts/{account_id}", response_model=AccountOut)
async def update_account_endpoint(
    account_id: UUID,
    payload: AccountUpdate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="update chart of accounts entries",
        require_staff=True,
        scope=scope,
    ) as org_id:
        return await update_account(
            db_session,
            organization_id=org_id,
            account_id=account_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.delete("/bookkeeping/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account_endpoint(
    account_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> None:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="delete chart of accounts entries",
        require_staff=True,
        scope=scope,
    ) as org_id:
        await delete_account(
            db_session,
            organization_id=org_id,
            account_id=account_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


# ---------------------------------------------------------------------------
# Financial Periods
# ---------------------------------------------------------------------------


@router.post(
    "/bookkeeping/periods",
    response_model=FinancialPeriodOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_period_endpoint(
    payload: FinancialPeriodCreate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> FinancialPeriodOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create financial periods",
        require_staff=True,
        scope=scope,
    ) as org_id:
        return await create_financial_period(
            db_session,
            organization_id=org_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/bookkeeping/periods", response_model=list[FinancialPeriodOut])
async def list_periods_endpoint(
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> list[FinancialPeriodOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list financial periods",
        scope=scope,
    )
    return await list_financial_periods(db_session, organization_id=org_id)


@router.post("/bookkeeping/periods/{period_id}/close", response_model=FinancialPeriodOut)
async def close_period_endpoint(
    period_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> FinancialPeriodOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="close period",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await close_financial_period(
            db_session,
            organization_id=org_id,
            period_id=period_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post("/bookkeeping/periods/{period_id}/reopen", response_model=FinancialPeriodOut)
async def reopen_period_endpoint(
    period_id: UUID,
    payload: FinancialPeriodReopenRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> FinancialPeriodOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="reopen period",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await reopen_financial_period(
            db_session,
            organization_id=org_id,
            period_id=period_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            reason=payload.reason,
        )


# ---------------------------------------------------------------------------
# Customers & Suppliers / Accounting Parties
# ---------------------------------------------------------------------------


@router.post(
    "/bookkeeping/parties",
    response_model=AccountingPartyOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_party_endpoint(
    payload: AccountingPartyCreate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingPartyOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create accounting party",
        scope=scope,
    ) as org_id:
        return await create_party(
            db_session,
            organization_id=org_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/bookkeeping/parties", response_model=list[AccountingPartyOut])
async def list_parties_endpoint(
    party_type: PartyType | None = Query(default=None),
    active_only: bool = Query(default=False),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> list[AccountingPartyOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list accounting parties",
        scope=scope,
    )
    return await list_parties(
        db_session, organization_id=org_id, party_type=party_type, active_only=active_only
    )


@router.get("/bookkeeping/parties/{party_id}", response_model=AccountingPartyOut)
async def get_party_endpoint(
    party_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingPartyOut:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="get accounting party",
        scope=scope,
    )
    party = await get_party(db_session, organization_id=org_id, party_id=party_id)
    if party is None:
        raise NotFoundError(f"Party {party_id} was not found.")
    return party


@router.patch("/bookkeeping/parties/{party_id}", response_model=AccountingPartyOut)
async def update_party_endpoint(
    party_id: UUID,
    payload: AccountingPartyUpdate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingPartyOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="update accounting party",
        scope=scope,
    ) as org_id:
        return await update_party(
            db_session,
            organization_id=org_id,
            party_id=party_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post("/bookkeeping/parties/{party_id}/post-opening-balance", response_model=JournalEntryOut)
async def post_party_opening_balance_endpoint(
    party_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.accounting_post)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> JournalEntryOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="post party opening balance",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await post_party_opening_balance(
            db_session,
            organization_id=org_id,
            party_id=party_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


# ---------------------------------------------------------------------------
# Sales Invoices, Purchase Bills, Credit/Debit Notes
# ---------------------------------------------------------------------------


@router.post(
    "/bookkeeping/invoices",
    response_model=AccountingInvoiceOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_invoice_endpoint(
    payload: AccountingInvoiceCreate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingInvoiceOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create invoice",
        scope=scope,
        require_staff=False,
    ) as org_id:
        return await create_accounting_invoice(
            db_session,
            organization_id=org_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post(
    "/bookkeeping/invoices/from-extraction",
    response_model=AccountingInvoiceOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_invoice_from_extraction_endpoint(
    payload: AccountingInvoiceFromExtractionRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingInvoiceOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create invoice from extraction",
        scope=scope,
        require_staff=False,
    ) as org_id:
        return await create_invoice_from_extraction(
            db_session,
            organization_id=org_id,
            request=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/bookkeeping/invoices", response_model=PaginatedResponse[AccountingInvoiceOut])
async def list_invoices_endpoint(
    period: str | None = Query(default=None),
    direction: str | None = Query(default=None),
    workflow_status: AccountingInvoiceWorkflowStatus | None = Query(default=None),
    currency: CurrencyCode | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> PaginatedResponse[AccountingInvoiceOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list invoices",
        scope=scope,
    )
    items, total = await list_accounting_invoices(
        db_session,
        organization_id=org_id,
        period=period,
        direction=direction,
        workflow_status=workflow_status,
        currency=currency,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[AccountingInvoiceOut](
        items=items, total=total, limit=limit, offset=offset
    )


@router.get("/bookkeeping/invoices/{invoice_id}", response_model=AccountingInvoiceOut)
async def get_invoice_endpoint(
    invoice_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingInvoiceOut:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="get invoice",
        scope=scope,
    )
    inv = await get_accounting_invoice(db_session, organization_id=org_id, invoice_id=invoice_id)
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} was not found.")
    return inv


@router.patch("/bookkeeping/invoices/{invoice_id}/correct", response_model=AccountingInvoiceOut)
async def correct_invoice_endpoint(
    invoice_id: UUID,
    payload: AccountingInvoiceCorrectionRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.review_correct)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingInvoiceOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="correct invoice",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await correct_and_revalidate_invoice(
            db_session,
            organization_id=org_id,
            invoice_id=invoice_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            allow_auto_approve=(current_user.active_membership is None),
        )


@router.post("/bookkeeping/invoices/{invoice_id}/revalidate", response_model=AccountingInvoiceOut)
async def revalidate_invoice_endpoint(
    invoice_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.review_revalidate)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingInvoiceOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="revalidate invoice",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await revalidate_accounting_invoice(
            db_session,
            organization_id=org_id,
            invoice_id=invoice_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post("/bookkeeping/invoices/{invoice_id}/approve", response_model=AccountingInvoiceOut)
async def approve_invoice_endpoint(
    invoice_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.review_approve)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> AccountingInvoiceOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="approve invoice",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await approve_accounting_invoice(
            db_session,
            organization_id=org_id,
            invoice_id=invoice_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post("/bookkeeping/invoices/{invoice_id}/post", response_model=InvoicePostResult)
async def post_invoice_endpoint(
    invoice_id: UUID,
    payload: AccountingInvoicePostRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.accounting_post)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> InvoicePostResult:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="post invoice",
        scope=scope,
        require_staff=True,
    ) as org_id:
        inv, journal = await post_accounting_invoice(
            db_session,
            organization_id=org_id,
            invoice_id=invoice_id,
            post_request=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )
        return InvoicePostResult(invoice=inv, journal_entry=journal)


# ---------------------------------------------------------------------------
# Expenses
# ---------------------------------------------------------------------------


@router.post(
    "/bookkeeping/expenses",
    response_model=ExpenseOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_expense_endpoint(
    payload: ExpenseCreate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ExpenseOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create expense",
        scope=scope,
        require_staff=False,
    ) as org_id:
        return await create_accounting_expense(
            db_session,
            organization_id=org_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post(
    "/bookkeeping/expenses/from-extraction",
    response_model=ExpenseOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_expense_from_extraction_endpoint(
    payload: ExpenseFromExtractionRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ExpenseOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create expense from extraction",
        scope=scope,
        require_staff=False,
    ) as org_id:
        return await create_expense_from_extraction(
            db_session,
            organization_id=org_id,
            request=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/bookkeeping/expenses", response_model=PaginatedResponse[ExpenseOut])
async def list_expenses_endpoint(
    period: str | None = Query(default=None),
    workflow_status: ExpenseWorkflowStatus | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> PaginatedResponse[ExpenseOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list expenses",
        scope=scope,
    )
    items, total = await list_accounting_expenses(
        db_session,
        organization_id=org_id,
        period=period,
        workflow_status=workflow_status,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[ExpenseOut](items=items, total=total, limit=limit, offset=offset)


@router.post("/bookkeeping/expenses/{expense_id}/approve", response_model=ExpenseOut)
async def approve_expense_endpoint(
    expense_id: UUID,
    payload: ExpenseApproveRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.review_approve)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ExpenseOut:
    req = payload or ExpenseApproveRequest()
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="approve expense",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await approve_accounting_expense(
            db_session,
            organization_id=org_id,
            expense_id=expense_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            classification=req.classification,
            expense_account_id=req.expense_account_id,
        )


@router.post("/bookkeeping/expenses/{expense_id}/post", response_model=ExpensePostResult)
async def post_expense_endpoint(
    expense_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.accounting_post)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ExpensePostResult:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="post expense",
        scope=scope,
        require_staff=True,
    ) as org_id:
        exp, journal = await post_accounting_expense(
            db_session,
            organization_id=org_id,
            expense_id=expense_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )
        return ExpensePostResult(expense=exp, journal_entry=journal)


# ---------------------------------------------------------------------------
# Journals, General Ledger, & Trial Balance
# ---------------------------------------------------------------------------


@router.post(
    "/bookkeeping/journals",
    response_model=JournalEntryOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_journal_endpoint(
    payload: JournalEntryCreate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> JournalEntryOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create journal entries",
        require_staff=True,
        scope=scope,
    ) as org_id:
        return await create_journal_entry(
            db_session,
            organization_id=org_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/bookkeeping/journals", response_model=PaginatedResponse[JournalEntryOut])
async def list_journals_endpoint(
    period: str | None = Query(default=None),
    journal_status: JournalStatus | None = Query(default=None, alias="status"),
    source_type: JournalSourceType | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> PaginatedResponse[JournalEntryOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list journals",
        scope=scope,
    )
    items, total = await list_journal_entries(
        db_session,
        organization_id=org_id,
        period=period,
        status=journal_status,
        source_type=source_type,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[JournalEntryOut](items=items, total=total, limit=limit, offset=offset)


@router.get("/bookkeeping/journals/{journal_id}", response_model=JournalEntryOut)
async def get_journal_endpoint(
    journal_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> JournalEntryOut:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="get journal entry",
        scope=scope,
    )
    journal = await get_journal_entry(db_session, organization_id=org_id, journal_id=journal_id)
    if journal is None:
        raise NotFoundError(f"Journal entry {journal_id} was not found.")
    return journal


@router.patch("/bookkeeping/journals/{journal_id}", response_model=JournalEntryOut)
async def update_journal_endpoint(
    journal_id: UUID,
    payload: JournalEntryUpdate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> JournalEntryOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="update draft journal entries",
        require_staff=True,
        scope=scope,
    ) as org_id:
        return await update_draft_journal_entry(
            db_session,
            organization_id=org_id,
            journal_id=journal_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post("/bookkeeping/journals/{journal_id}/post", response_model=JournalEntryOut)
async def post_journal_endpoint(
    journal_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.accounting_post)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> JournalEntryOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="post journal",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await post_draft_journal(
            db_session,
            organization_id=org_id,
            journal_id=journal_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post("/bookkeeping/journals/{journal_id}/reverse", response_model=JournalEntryOut)
async def reverse_journal_endpoint(
    journal_id: UUID,
    payload: JournalReversalRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.accounting_post)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> JournalEntryOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="reverse journal",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await reverse_posted_journal(
            db_session,
            organization_id=org_id,
            journal_id=journal_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/bookkeeping/general-ledger", response_model=GeneralLedgerOut)
async def get_general_ledger_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    account_id: UUID | None = Query(default=None),
    period: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    party_id: UUID | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> GeneralLedgerOut:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view general ledger",
        scope=scope,
    )
    return await get_general_ledger(
        db_session,
        organization_id=org_id,
        currency=currency,
        account_id=account_id,
        period=period,
        date_from=date_from,
        date_to=date_to,
        party_id=party_id,
        limit=limit,
        offset=offset,
    )


@router.get("/bookkeeping/trial-balance", response_model=TrialBalanceOut)
async def get_trial_balance_endpoint(
    currency: CurrencyCode = Query(default="INR"),
    period: str | None = Query(default=None),
    as_of_date: date | None = Query(default=None),
    include_zero_balance: bool = Query(default=False),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> TrialBalanceOut:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view trial balance",
        scope=scope,
    )
    return await get_trial_balance(
        db_session,
        organization_id=org_id,
        currency=currency,
        period=period,
        as_of_date=as_of_date,
        include_zero_balance=include_zero_balance,
    )


# ---------------------------------------------------------------------------
# Bookkeeping Reviews & Audit Log
# ---------------------------------------------------------------------------


@router.get("/bookkeeping/reviews", response_model=PaginatedResponse[BookkeepingReviewItemOut])
async def list_reviews_endpoint(
    review_status: BookkeepingReviewStatus | None = Query(default=None, alias="status"),
    entity_type: str | None = Query(default=None),
    entity_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> PaginatedResponse[BookkeepingReviewItemOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list bookkeeping reviews",
        scope=scope,
    )
    items, total = await list_review_items(
        db_session,
        organization_id=org_id,
        status=review_status,
        entity_type=entity_type,
        entity_id=entity_id,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[BookkeepingReviewItemOut](
        items=items, total=total, limit=limit, offset=offset
    )


@router.post("/bookkeeping/reviews/{review_id}/decide", response_model=BookkeepingReviewItemOut)
async def decide_review_endpoint(
    review_id: UUID,
    payload: BookkeepingReviewDecisionRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> BookkeepingReviewItemOut:
    if payload.status in ("approved", "modified"):
        assert_reviewer_permission(
            current_user,
            ReviewerPermission.review_approve,
            settings=scope.settings,
            requested_organization_id=organization_id,
        )
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="decide review",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await resolve_bookkeeping_review(
            db_session,
            organization_id=org_id,
            review_id=review_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            decision=payload,
        )


@router.get("/bookkeeping/audit-events", response_model=PaginatedResponse[BookkeepingAuditEventOut])
async def list_audit_events_endpoint(
    entity_type: str | None = Query(default=None),
    entity_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> PaginatedResponse[BookkeepingAuditEventOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list bookkeeping audit events",
        scope=scope,
    )
    items, total = await list_audit_events(
        db_session,
        organization_id=org_id,
        entity_type=entity_type,
        entity_id=entity_id,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[BookkeepingAuditEventOut](
        items=items, total=total, limit=limit, offset=offset
    )


# ---------------------------------------------------------------------------
# Phase 4: Bank Accounts, CSV/PDF Statement Ingestion & Matching
# ---------------------------------------------------------------------------


@router.post(
    "/reconciliation/bank-accounts",
    response_model=BankAccountOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_bank_account_endpoint(
    payload: BankAccountCreate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> BankAccountOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create bank account",
        require_staff=True,
        scope=scope,
    ) as org_id:
        return await create_bank_account(
            db_session,
            organization_id=org_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.patch("/reconciliation/bank-accounts/{bank_account_id}", response_model=BankAccountOut)
async def update_bank_account_endpoint(
    bank_account_id: UUID,
    payload: BankAccountUpdate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> BankAccountOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="update bank account",
        require_staff=True,
        scope=scope,
    ) as org_id:
        return await update_bank_account(
            db_session,
            organization_id=org_id,
            bank_account_id=bank_account_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/reconciliation/bank-accounts", response_model=list[BankAccountOut])
async def list_bank_accounts_endpoint(
    active_only: bool = Query(default=False),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> list[BankAccountOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list bank accounts",
        scope=scope,
    )
    return await list_bank_accounts(db_session, organization_id=org_id, active_only=active_only)


@router.post(
    "/reconciliation/bank-accounts/{bank_account_id}/import-csv",
    response_model=BankStatementImportResult,
    status_code=status.HTTP_201_CREATED,
)
async def import_csv_statement_endpoint(
    bank_account_id: UUID,
    file: UploadFile = File(...),
    column_map_json: str | None = Form(default=None),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> BankStatementImportResult:
    await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="import csv statement",
        scope=scope,
        require_staff=False,
    )
    col_map: BankCsvColumnMap | None = None
    if column_map_json:
        try:
            col_map = BankCsvColumnMap.model_validate(json.loads(column_map_json))
        except Exception as exc:
            raise BadRequestError(f"Invalid column_map_json payload: {exc}") from exc

    raw_bytes = await _read_bounded_csv_upload(file)
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="import csv statement",
        scope=scope,
        require_staff=False,
    ) as org_id:
        return await import_csv_bank_statement(
            db_session,
            organization_id=org_id,
            bank_account_id=bank_account_id,
            raw_bytes=raw_bytes,
            original_filename=file.filename,
            column_map=col_map,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post(
    "/reconciliation/bank-accounts/{bank_account_id}/import-pdf-extraction/{extraction_id}",
    response_model=BankStatementImportResult,
    status_code=status.HTTP_201_CREATED,
)
async def import_pdf_statement_endpoint(
    bank_account_id: UUID,
    extraction_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> BankStatementImportResult:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="import pdf statement",
        scope=scope,
        require_staff=False,
    ) as org_id:
        return await import_pdf_bank_statement_from_extraction(
            db_session,
            organization_id=org_id,
            bank_account_id=bank_account_id,
            extraction_id=extraction_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/reconciliation/transactions", response_model=PaginatedResponse[BankTransactionOut])
async def list_bank_transactions_endpoint(
    bank_account_id: UUID | None = Query(default=None),
    period: str | None = Query(default=None),
    match_status: BankTransactionMatchStatus | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> PaginatedResponse[BankTransactionOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list bank transactions",
        scope=scope,
    )
    items, total = await list_bank_transactions(
        db_session,
        organization_id=org_id,
        bank_account_id=bank_account_id,
        period=period,
        match_status=match_status,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[BankTransactionOut](
        items=items, total=total, limit=limit, offset=offset
    )


@router.post(
    "/reconciliation/bank-accounts/{bank_account_id}/match",
    response_model=MatchRunResult,
)
async def run_matching_endpoint(
    bank_account_id: UUID,
    payload: MatchRunRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> MatchRunResult:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="run matching",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await run_deterministic_matching(
            db_session,
            organization_id=org_id,
            bank_account_id=bank_account_id,
            request=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post("/reconciliation/matches/manual", response_model=ManualMatchResult)
async def manual_match_endpoint(
    payload: ManualMatchCreateRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ManualMatchResult:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="manual match",
        scope=scope,
        require_staff=True,
    ) as org_id:
        txn, link = await apply_manual_match(
            db_session,
            organization_id=org_id,
            request=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )
        return ManualMatchResult(bank_transaction=txn, match_link=link)


@router.post(
    "/reconciliation/transactions/{bank_transaction_id}/unmatch",
    response_model=BankTransactionOut,
)
async def unmatch_endpoint(
    bank_transaction_id: UUID,
    payload: UnmatchRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> BankTransactionOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="unmatch",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await unmatch_bank_transaction(
            db_session,
            organization_id=org_id,
            bank_transaction_id=bank_transaction_id,
            reason=payload.reason,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get(
    "/reconciliation/transactions/{bank_transaction_id}/adjustment-suggestion",
    response_model=BankAdjustmentSuggestionOut,
)
async def adjustment_suggestion_endpoint(
    bank_transaction_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> BankAdjustmentSuggestionOut:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="get bank adjustment suggestion",
        scope=scope,
    )
    return await suggest_bank_adjustment(
        db_session, organization_id=org_id, bank_transaction_id=bank_transaction_id
    )


@router.post(
    "/reconciliation/transactions/{bank_transaction_id}/propose-adjustment",
    response_model=ProposeAdjustmentResult,
)
async def propose_adjustment_endpoint(
    bank_transaction_id: UUID,
    payload: BankAdjustmentProposalRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ProposeAdjustmentResult:
    req = payload or BankAdjustmentProposalRequest(bank_transaction_id=bank_transaction_id)
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="propose adjustment",
        scope=scope,
        require_staff=False,
    ) as org_id:
        review_id = await propose_bank_adjustment_for_review(
            db_session,
            organization_id=org_id,
            bank_transaction_id=bank_transaction_id,
            offset_account_id=req.offset_account_id,
            memo=req.memo,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )
        return ProposeAdjustmentResult(review_item_id=review_id)


@router.post(
    "/reconciliation/transactions/{bank_transaction_id}/approve-adjustment",
    response_model=BankAdjustmentApproveResult,
    dependencies=[
        Depends(require_reviewer_permission(ReviewerPermission.review_approve)),
        Depends(require_reviewer_permission(ReviewerPermission.accounting_post)),
    ],
)
async def approve_adjustment_endpoint(
    bank_transaction_id: UUID,
    payload: BankAdjustmentApproveRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> BankAdjustmentApproveResult:
    req = payload or BankAdjustmentApproveRequest()
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="approve adjustment",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await approve_and_post_bank_adjustment(
            db_session,
            organization_id=org_id,
            bank_transaction_id=bank_transaction_id,
            request=req,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


# ---------------------------------------------------------------------------
# Phase 4: Reconciliation Sessions & Reporting
# ---------------------------------------------------------------------------


@router.post(
    "/reconciliation/sessions",
    response_model=ReconciliationSessionOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_session_endpoint(
    payload: ReconciliationSessionCreate,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ReconciliationSessionOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="create session",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await create_reconciliation_session(
            db_session,
            organization_id=org_id,
            payload=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.get("/reconciliation/sessions", response_model=list[ReconciliationSessionOut])
async def list_sessions_endpoint(
    bank_account_id: UUID | None = Query(default=None),
    period: str | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> list[ReconciliationSessionOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list reconciliation sessions",
        scope=scope,
    )
    return await list_reconciliation_sessions(
        db_session,
        organization_id=org_id,
        bank_account_id=bank_account_id,
        period=period,
    )


@router.get("/reconciliation/sessions/{session_id}/report", response_model=ReconciliationReportOut)
async def get_session_report_endpoint(
    session_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ReconciliationReportOut:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="view reconciliation session report",
        scope=scope,
    )
    return await compute_reconciliation_report(
        db_session, organization_id=org_id, session_id=session_id
    )


@router.post(
    "/reconciliation/sessions/{session_id}/complete",
    response_model=ReconciliationSessionOut,
)
async def complete_session_endpoint(
    session_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ReconciliationSessionOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="complete session",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await complete_reconciliation(
            db_session,
            organization_id=org_id,
            session_id=session_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


@router.post(
    "/reconciliation/sessions/{session_id}/reopen",
    response_model=ReconciliationSessionOut,
)
async def reopen_session_endpoint(
    session_id: UUID,
    payload: ReconciliationSessionReopenRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
) -> ReconciliationSessionOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="reopen session",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await reopen_reconciliation(
            db_session,
            organization_id=org_id,
            session_id=session_id,
            request=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        )


# ---------------------------------------------------------------------------
# Phase 2 & Phase 5: Document Intelligence & Domain Monthly Close
# ---------------------------------------------------------------------------


@router.post(
    "/bookkeeping/documents/{document_id}/extract",
    response_model=DocumentIntelligenceResult,
)
async def extract_document_endpoint(
    document_id: UUID,
    payload: DocumentExtractRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    storage_client: SupabaseStorageClient = Depends(get_storage_client),
    settings: Settings = Depends(get_settings),
) -> DocumentIntelligenceResult:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="extract document",
        scope=scope,
        require_staff=False,
    )
    req = payload or DocumentExtractRequest()
    return await tool_extract_document(
        db_session,
        ExtractBookkeepingDocumentInput(
            organization_id=org_id,
            document_id=document_id,
            extractor_version=req.extractor_version,
            force_reprocess=req.force_reprocess,
            idempotency_key=req.idempotency_key,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
        ),
        storage_client=storage_client,
        settings=settings,
    )


@router.get(
    "/bookkeeping/documents/{document_id}/extractions",
    response_model=list[DocumentExtractionOut],
)
async def list_document_extractions_endpoint(
    document_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    settings: Settings = Depends(get_settings),
) -> list[DocumentExtractionOut]:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="list document extractions",
        scope=scope,
    )
    return await list_document_extractions_for_document(
        db_session,
        organization_id=org_id,
        document_id=document_id,
        limit=limit,
        offset=offset,
        settings=settings,
    )


@router.post(
    "/bookkeeping/extractions/{extraction_id}/correct",
    response_model=DocumentExtractionOut,
)
async def correct_extraction_endpoint(
    extraction_id: UUID,
    payload: ExtractionCorrectionRequest,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(
        require_reviewer_permission(ReviewerPermission.review_correct)
    ),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    settings: Settings = Depends(get_settings),
) -> DocumentExtractionOut:
    async with _verified_tx(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="correct extraction",
        scope=scope,
        require_staff=True,
    ) as org_id:
        return await correct_document_extraction(
            db_session,
            organization_id=org_id,
            extraction_id=extraction_id,
            request=payload,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            settings=settings,
        )


_PERIOD_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


@router.get(
    "/bookkeeping/periods/{period}/close-status",
    response_model=MonthlyClosePeriodSummary,
)
async def get_period_close_status_endpoint(
    period: str = Path(..., pattern=_PERIOD_PATTERN),
    currency: CurrencyCode = Query(default="INR"),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    settings: Settings = Depends(get_settings),
) -> MonthlyClosePeriodSummary:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="get period close status",
        scope=scope,
        require_staff=False,
    )
    return await get_period_close_status(
        db_session,
        organization_id=org_id,
        period=period,
        currency=currency,
        actor_user_id=current_user.user_id,
        actor_role=current_user.role.value,
        settings=settings,
    )


@router.post(
    "/bookkeeping/periods/{period}/monthly-close",
    response_model=MonthlyCloseRunResult,
)
async def run_monthly_close_endpoint(
    period: str = Path(..., pattern=_PERIOD_PATTERN),
    payload: MonthlyCloseApiRunRequest | None = None,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(require_reviewer),
    db_session: AsyncSession = Depends(get_db_session),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    storage_client: SupabaseStorageClient = Depends(get_storage_client),
    settings: Settings = Depends(get_settings),
) -> MonthlyCloseRunResult:
    org_id = await _resolve_verified_org_id(
        db_session,
        current_user=current_user,
        requested_organization_id=organization_id,
        action="run monthly close",
        scope=scope,
        require_staff=True,
    )
    req = payload or MonthlyCloseApiRunRequest()
    if req.auto_post_eligible:
        assert_reviewer_permission(
            current_user,
            ReviewerPermission.accounting_post,
            settings=scope.settings,
            requested_organization_id=organization_id,
        )
    domain_request = MonthlyCloseRunRequest(
        period=period,
        document_ids=req.document_ids,
        bank_account_id=req.bank_account_id,
        reconciliation_session_id=req.reconciliation_session_id,
        currency=req.currency,
        auto_post_eligible=req.auto_post_eligible,
        run_bank_matching=req.run_bank_matching,
        apply_exact_bank_matches=False,
        post_settlement_journals=False,
        human_approved_bank_matching=False,
        bank_matching_approved_by=None,
        complete_reconciliation_if_ready=req.complete_reconciliation_if_ready,
        date_tolerance_days=req.date_tolerance_days,
        force_reprocess_extractions=req.force_reprocess_extractions,
        idempotency_key=req.idempotency_key,
    )
    return await run_monthly_close(
        db_session,
        organization_id=org_id,
        request=domain_request,
        actor_user_id=current_user.user_id,
        actor_role=current_user.role.value,
        storage_client=storage_client,
        settings=settings,
    )
