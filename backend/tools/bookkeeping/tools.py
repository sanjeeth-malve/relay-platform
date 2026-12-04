"""Registered Bookkeeping domain tools routing through central Tool Executor (CR-010)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import NotFoundError
from backend.db.bookkeeping.accounting import (
    get_accounting_expense,
    get_accounting_expense_by_extraction,
    get_accounting_invoice,
    get_accounting_invoice_by_extraction,
    get_general_ledger,
    get_journal_entry,
    get_trial_balance,
    list_accounting_expenses,
    list_accounting_invoices,
)
from backend.db.bookkeeping.masters import (
    count_pending_reviews_for_entity,
    get_financial_period_by_code,
    list_accounts,
    list_financial_periods,
    list_parties,
    list_review_items,
)
from backend.db.bookkeeping.reconciliation import (
    list_bank_accounts,
    list_bank_transactions,
    list_reconciliation_sessions,
)
from backend.integrations.supabase_storage import SupabaseStorageClient
from backend.rules.bookkeeping.monthly_close_rules import (
    evaluate_expense_posting_eligibility,
    evaluate_invoice_posting_eligibility,
)
from backend.schemas.accounting import (
    AccountingInvoiceFromExtractionRequest,
    AccountingInvoicePostRequest,
    ExpenseFromExtractionRequest,
    FinancialPeriodStatus,
)
from backend.schemas.bookkeeping import DocumentExtractionOut
from backend.schemas.bookkeeping_workflow import (
    MonthlyClosePeriodSummary,
    MonthlyCloseRunRequest,
    MonthlyCloseRunResult,
    PostApprovedExpenseOutput,
    PostApprovedInvoiceOutput,
    PrepareExpenseFromExtractionOutput,
    PrepareInvoiceFromExtractionOutput,
)
from backend.schemas.reconciliation import (
    BankAdjustmentApproveRequest,
    BankAdjustmentApproveResult,
    MatchRunRequest,
    MatchRunResult,
)
from backend.schemas.reviews import ExtractionCorrectionRequest
from backend.schemas.shared.enums import Role
from backend.services.bookkeeping.accounting import (
    create_expense_from_extraction,
    create_invoice_from_extraction,
    post_accounting_expense,
    post_accounting_invoice,
)
from backend.services.bookkeeping.monthly_close import (
    get_period_close_status,
    run_monthly_close,
)
from backend.services.bookkeeping.reconciliation import (
    apply_manual_match,
    approve_and_post_bank_adjustment,
    run_deterministic_matching,
)
from backend.services.document_extractors import DocumentExtractor
from backend.services.document_intelligence import (
    analyze_and_persist_document,
    correct_document_extraction,
    list_document_extractions_for_document,
)
from backend.tools.bookkeeping.approval import (
    verify_adjustment_approval,
    verify_batch_match_approval,
    verify_expense_posting_approval,
    verify_invoice_posting_approval,
    verify_manual_match_approval,
)
from backend.tools.bookkeeping.schemas import (
    BookkeepingApplyApprovedBankMatchesToolInput,
    BookkeepingApplyManualMatchToolInput,
    BookkeepingApplyManualMatchToolOutput,
    BookkeepingApproveAdjustmentToolInput,
    BookkeepingCorrectExtractionToolInput,
    BookkeepingDraftValidationStatusOutput,
    BookkeepingExtractDocumentToolInput,
    BookkeepingGetCloseStatusToolInput,
    BookkeepingGetDocumentExtractionsToolInput,
    BookkeepingGetDocumentExtractionsToolOutput,
    BookkeepingGetGeneralLedgerToolInput,
    BookkeepingGetTrialBalanceToolInput,
    BookkeepingListAccountsToolInput,
    BookkeepingListAccountsToolOutput,
    BookkeepingListBankReconciliationToolInput,
    BookkeepingListBankReconciliationToolOutput,
    BookkeepingListExpensesToolInput,
    BookkeepingListExpensesToolOutput,
    BookkeepingListInvoicesToolInput,
    BookkeepingListInvoicesToolOutput,
    BookkeepingListPartiesToolInput,
    BookkeepingListPartiesToolOutput,
    BookkeepingListPeriodsToolInput,
    BookkeepingListPeriodsToolOutput,
    BookkeepingListReviewsToolInput,
    BookkeepingListReviewsToolOutput,
    BookkeepingPostExpenseToolInput,
    BookkeepingPostInvoiceToolInput,
    BookkeepingPrepareExpenseToolInput,
    BookkeepingPrepareInvoiceToolInput,
    BookkeepingRunMonthlyCloseToolInput,
    BookkeepingSuggestBankMatchesToolInput,
    BookkeepingValidateDraftToolInput,
    DocumentIntelligenceResult,
    GeneralLedgerOut,
    TrialBalanceOut,
)
from backend.tools.framework.models import ExecutionContext, ToolRisk, ToolSpec

_ALL_ROLES = frozenset({Role.client, Role.reviewer, Role.admin})
_STAFF_ROLES = frozenset({Role.reviewer, Role.admin})


@dataclass(frozen=True)
class BookkeepingToolRuntimeDeps:
    """Optional external provider dependencies injected by API/worker/test harnesses."""

    storage_client: SupabaseStorageClient | None = None
    extractor: DocumentExtractor | None = None
    settings: Settings | None = None


_RUNTIME_DEPS: ContextVar[BookkeepingToolRuntimeDeps | None] = ContextVar(
    "bookkeeping_tool_runtime_deps", default=None
)


@contextmanager
def use_bookkeeping_tool_deps(
    *,
    storage_client: SupabaseStorageClient | None = None,
    extractor: DocumentExtractor | None = None,
    settings: Settings | None = None,
) -> Iterator[None]:
    """Bind scoped storage/extractor/settings dependencies cleanly for async tool runs."""
    token = _RUNTIME_DEPS.set(
        BookkeepingToolRuntimeDeps(
            storage_client=storage_client,
            extractor=extractor,
            settings=settings,
        )
    )
    try:
        yield
    finally:
        _RUNTIME_DEPS.reset(token)


def _get_runtime_deps() -> BookkeepingToolRuntimeDeps:
    return _RUNTIME_DEPS.get() or BookkeepingToolRuntimeDeps()


# ---------------------------------------------------------------------------
# Tool Handlers (Deterministic Python Services Only — Trusted ExecutionContext)
# ---------------------------------------------------------------------------


async def _handle_extract_document(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> DocumentIntelligenceResult:
    inp = BookkeepingExtractDocumentToolInput.model_validate(raw_input)
    deps = _get_runtime_deps()
    return await analyze_and_persist_document(
        session,
        organization_id=ctx.organization_id,
        document_id=inp.document_id,
        extractor_version=inp.extractor_version,
        force_reprocess=inp.force_reprocess,
        task_id=ctx.task_id,
        agent_run_id=ctx.agent_run_id,
        idempotency_key=inp.idempotency_key,
        storage_client=deps.storage_client,
        extractor=deps.extractor,
        settings=deps.settings,
    )


async def _handle_get_document_extractions(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingGetDocumentExtractionsToolOutput:
    inp = BookkeepingGetDocumentExtractionsToolInput.model_validate(raw_input)
    deps = _get_runtime_deps()
    items = await list_document_extractions_for_document(
        session,
        organization_id=ctx.organization_id,
        document_id=inp.document_id,
        limit=inp.limit,
        offset=inp.offset,
        settings=deps.settings,
    )
    summary: list[str] = []
    if items:
        latest = items[0]
        summary.append(
            f"status={latest.status.value}, validation={latest.validation_status.value}, "
            f"doc_type={latest.doc_type.value if latest.doc_type else 'unknown'}"
        )
        for err in latest.validation_errors:
            summary.append(f"error {err.code}: {err.message}")
        for warn in latest.validation_warnings:
            summary.append(f"warning {warn.code}: {warn.message}")
    return BookkeepingGetDocumentExtractionsToolOutput(
        document_id=inp.document_id,
        extractions=items,
        validation_summary=summary,
    )


async def _handle_prepare_invoice(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> PrepareInvoiceFromExtractionOutput:
    inp = BookkeepingPrepareInvoiceToolInput.model_validate(raw_input)
    existing = await get_accounting_invoice_by_extraction(
        session, organization_id=ctx.organization_id, extraction_id=inp.extraction_id
    )
    if existing is not None:
        return PrepareInvoiceFromExtractionOutput(invoice=existing, reused_existing=True)

    req = AccountingInvoiceFromExtractionRequest(
        extraction_id=inp.extraction_id,
        party_id=inp.party_id,
        document_kind=inp.document_kind,
        related_invoice_id=inp.related_invoice_id,
        due_date=inp.due_date,
        allow_duplicate_for_review=inp.allow_duplicate_for_review,
    )
    created = await create_invoice_from_extraction(
        session,
        organization_id=ctx.organization_id,
        request=req,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return PrepareInvoiceFromExtractionOutput(invoice=created, reused_existing=False)


async def _handle_prepare_expense(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> PrepareExpenseFromExtractionOutput:
    inp = BookkeepingPrepareExpenseToolInput.model_validate(raw_input)
    existing = await get_accounting_expense_by_extraction(
        session, organization_id=ctx.organization_id, extraction_id=inp.extraction_id
    )
    if existing is not None:
        return PrepareExpenseFromExtractionOutput(expense=existing, reused_existing=True)

    req = ExpenseFromExtractionRequest(
        extraction_id=inp.extraction_id,
        expense_account_id=inp.expense_account_id,
        payment_account_id=inp.payment_account_id,
        expense_classification=inp.expense_classification,
        category_confidence=inp.category_confidence,
        notes=inp.notes,
    )
    created = await create_expense_from_extraction(
        session,
        organization_id=ctx.organization_id,
        request=req,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return PrepareExpenseFromExtractionOutput(expense=created, reused_existing=False)


async def _handle_list_accounts(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingListAccountsToolOutput:
    inp = BookkeepingListAccountsToolInput.model_validate(raw_input)
    rows = await list_accounts(
        session,
        organization_id=ctx.organization_id,
        account_type=inp.account_type,
        active_only=inp.active_only,
    )
    return BookkeepingListAccountsToolOutput(accounts=rows)


async def _handle_list_parties(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingListPartiesToolOutput:
    inp = BookkeepingListPartiesToolInput.model_validate(raw_input)
    rows = await list_parties(
        session,
        organization_id=ctx.organization_id,
        party_type=inp.party_type,
        active_only=inp.active_only,
    )
    return BookkeepingListPartiesToolOutput(parties=rows)


async def _handle_list_periods(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingListPeriodsToolOutput:
    BookkeepingListPeriodsToolInput.model_validate(raw_input)
    rows = await list_financial_periods(session, organization_id=ctx.organization_id)
    return BookkeepingListPeriodsToolOutput(periods=rows)


async def _handle_list_invoices(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingListInvoicesToolOutput:
    inp = BookkeepingListInvoicesToolInput.model_validate(raw_input)
    items, total = await list_accounting_invoices(
        session,
        organization_id=ctx.organization_id,
        period=inp.period,
        workflow_status=inp.workflow_status,
        currency=inp.currency,
        limit=inp.limit,
        offset=inp.offset,
    )
    return BookkeepingListInvoicesToolOutput(items=items, total=total)


async def _handle_list_expenses(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingListExpensesToolOutput:
    inp = BookkeepingListExpensesToolInput.model_validate(raw_input)
    items, total = await list_accounting_expenses(
        session,
        organization_id=ctx.organization_id,
        period=inp.period,
        workflow_status=inp.workflow_status,
        limit=inp.limit,
        offset=inp.offset,
    )
    return BookkeepingListExpensesToolOutput(items=items, total=total)


async def _handle_get_invoice_validation_status(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingDraftValidationStatusOutput:
    inp = BookkeepingValidateDraftToolInput.model_validate(raw_input)
    inv = await get_accounting_invoice(
        session, organization_id=ctx.organization_id, invoice_id=inp.entity_id
    )
    if inv is None:
        raise NotFoundError(f"Invoice {inp.entity_id} was not found.")
    pending_cnt = await count_pending_reviews_for_entity(
        session,
        organization_id=ctx.organization_id,
        entity_type="accounting_invoice",
        entity_id=inv.id,
    )
    period_obj = await get_financial_period_by_code(
        session, organization_id=ctx.organization_id, period_code=inv.period
    )
    decision = evaluate_invoice_posting_eligibility(
        inv,
        pending_review_count=pending_cnt,
        period_closed=period_obj is not None and period_obj.status == FinancialPeriodStatus.closed,
        auto_post_eligible=True,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return BookkeepingDraftValidationStatusOutput(
        entity_type="accounting_invoice",
        entity_id=inv.id,
        workflow_status=inv.workflow_status.value,
        validation_status=inv.validation_status,
        eligible_to_post=decision.eligible,
        pending_review_count=pending_cnt,
        blocking_reasons=list(decision.reasons) if not decision.eligible else [],
        warnings=[str(i) for i in inv.validation_issues],
        details={
            "invoice_number": inv.invoice_number,
            "period": inv.period,
            "currency": inv.currency,
            "total_amount": str(inv.total_amount),
            "tax_total": str(inv.tax_total),
        },
    )


async def _handle_get_expense_validation_status(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingDraftValidationStatusOutput:
    inp = BookkeepingValidateDraftToolInput.model_validate(raw_input)
    exp = await get_accounting_expense(
        session, organization_id=ctx.organization_id, expense_id=inp.entity_id
    )
    if exp is None:
        raise NotFoundError(f"Expense {inp.entity_id} was not found.")
    pending_cnt = await count_pending_reviews_for_entity(
        session,
        organization_id=ctx.organization_id,
        entity_type="accounting_expense",
        entity_id=exp.id,
    )
    period_obj = await get_financial_period_by_code(
        session, organization_id=ctx.organization_id, period_code=exp.period
    )
    decision = evaluate_expense_posting_eligibility(
        exp,
        pending_review_count=pending_cnt,
        period_closed=period_obj is not None and period_obj.status == FinancialPeriodStatus.closed,
        auto_post_eligible=True,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return BookkeepingDraftValidationStatusOutput(
        entity_type="accounting_expense",
        entity_id=exp.id,
        workflow_status=exp.workflow_status.value,
        validation_status=exp.expense_classification.value,
        eligible_to_post=decision.eligible,
        pending_review_count=pending_cnt,
        blocking_reasons=list(decision.reasons) if not decision.eligible else [],
        details={
            "vendor_name": exp.vendor_name,
            "period": exp.period,
            "currency": exp.currency,
            "total_amount": str(exp.total_amount),
            "tax_amount": str(exp.tax_amount),
        },
    )


async def _handle_post_approved_invoice(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> PostApprovedInvoiceOutput:
    inp = BookkeepingPostInvoiceToolInput.model_validate(raw_input)
    existing = await get_accounting_invoice(
        session, organization_id=ctx.organization_id, invoice_id=inp.invoice_id
    )
    if existing is not None and existing.posted_journal_id is not None:
        journal = await get_journal_entry(
            session, organization_id=ctx.organization_id, journal_id=existing.posted_journal_id
        )
        return PostApprovedInvoiceOutput(
            invoice=existing, journal_entry=journal, already_posted=True
        )

    post_req = AccountingInvoicePostRequest(
        revenue_or_expense_account_id=inp.revenue_or_expense_account_id,
        receivable_or_payable_account_id=inp.receivable_or_payable_account_id,
        gst_account_id=inp.gst_account_id,
        rounding_account_id=inp.rounding_account_id,
        memo=inp.memo,
    )
    posted_inv, journal = await post_accounting_invoice(
        session,
        organization_id=ctx.organization_id,
        invoice_id=inp.invoice_id,
        post_request=post_req,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return PostApprovedInvoiceOutput(
        invoice=posted_inv, journal_entry=journal, already_posted=False
    )


async def _handle_post_approved_expense(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> PostApprovedExpenseOutput:
    inp = BookkeepingPostExpenseToolInput.model_validate(raw_input)
    existing = await get_accounting_expense(
        session, organization_id=ctx.organization_id, expense_id=inp.expense_id
    )
    if existing is not None and existing.posted_journal_id is not None:
        journal = await get_journal_entry(
            session, organization_id=ctx.organization_id, journal_id=existing.posted_journal_id
        )
        return PostApprovedExpenseOutput(
            expense=existing, journal_entry=journal, already_posted=True
        )

    posted_exp, journal = await post_accounting_expense(
        session,
        organization_id=ctx.organization_id,
        expense_id=inp.expense_id,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return PostApprovedExpenseOutput(
        expense=posted_exp, journal_entry=journal, already_posted=False
    )


async def _handle_get_general_ledger(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> GeneralLedgerOut:
    inp = BookkeepingGetGeneralLedgerToolInput.model_validate(raw_input)
    return await get_general_ledger(
        session,
        organization_id=ctx.organization_id,
        currency=inp.currency,
        account_id=inp.account_id,
        period=inp.period,
        date_from=inp.date_from,
        date_to=inp.date_to,
        party_id=inp.party_id,
        limit=inp.limit,
        offset=inp.offset,
    )


async def _handle_get_trial_balance(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> TrialBalanceOut:
    inp = BookkeepingGetTrialBalanceToolInput.model_validate(raw_input)
    return await get_trial_balance(
        session,
        organization_id=ctx.organization_id,
        currency=inp.currency,
        period=inp.period,
        as_of_date=inp.as_of_date,
        include_zero_balance=inp.include_zero_balance,
    )


async def _handle_list_bank_reconciliation_state(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingListBankReconciliationToolOutput:
    inp = BookkeepingListBankReconciliationToolInput.model_validate(raw_input)
    bank_accounts = await list_bank_accounts(
        session, organization_id=ctx.organization_id, active_only=False
    )
    txns, total = await list_bank_transactions(
        session,
        organization_id=ctx.organization_id,
        bank_account_id=inp.bank_account_id,
        period=inp.period,
        match_status=inp.match_status,
        limit=inp.limit,
        offset=inp.offset,
    )
    sessions = await list_reconciliation_sessions(
        session,
        organization_id=ctx.organization_id,
        bank_account_id=inp.bank_account_id,
        period=inp.period,
    )
    return BookkeepingListBankReconciliationToolOutput(
        bank_accounts=bank_accounts,
        transactions=txns,
        transactions_total=total,
        sessions=sessions,
    )


async def _handle_suggest_bank_matches(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> MatchRunResult:
    inp = BookkeepingSuggestBankMatchesToolInput.model_validate(raw_input)
    return await run_deterministic_matching(
        session,
        organization_id=ctx.organization_id,
        bank_account_id=inp.bank_account_id,
        request=MatchRunRequest(
            period=inp.period,
            date_tolerance_days=inp.date_tolerance_days,
            auto_apply_exact=False,
            post_settlement_journal=False,
        ),
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )


async def _handle_apply_manual_match(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingApplyManualMatchToolOutput:
    inp = BookkeepingApplyManualMatchToolInput.model_validate(raw_input)
    from backend.schemas.reconciliation import ManualMatchCreateRequest

    req = ManualMatchCreateRequest(
        bank_transaction_id=inp.bank_transaction_id,
        target_type=inp.target_type,
        target_id=inp.target_id,
        allocated_amount=inp.allocated_amount,
        allow_partial=inp.allow_partial,
        post_settlement_journal=inp.post_settlement_journal,
    )
    txn, link = await apply_manual_match(
        session,
        organization_id=ctx.organization_id,
        request=req,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )
    return BookkeepingApplyManualMatchToolOutput(bank_transaction=txn, match_link=link)


async def _handle_apply_approved_bank_matches(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> MatchRunResult:
    inp = BookkeepingApplyApprovedBankMatchesToolInput.model_validate(raw_input)
    return await run_deterministic_matching(
        session,
        organization_id=ctx.organization_id,
        bank_account_id=inp.bank_account_id,
        request=MatchRunRequest(
            period=inp.period,
            date_tolerance_days=inp.date_tolerance_days,
            auto_apply_exact=True,
            post_settlement_journal=inp.post_settlement_journal,
        ),
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )


async def _handle_correct_extraction(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> DocumentExtractionOut:
    inp = BookkeepingCorrectExtractionToolInput.model_validate(raw_input)
    deps = _get_runtime_deps()
    payload = inp.model_dump(exclude={"extraction_id"})
    corr = ExtractionCorrectionRequest.model_validate(payload)
    return await correct_document_extraction(
        session,
        organization_id=ctx.organization_id,
        extraction_id=inp.extraction_id,
        request=corr,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        settings=deps.settings,
    )


async def _handle_approve_adjustment(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BankAdjustmentApproveResult:
    inp = BookkeepingApproveAdjustmentToolInput.model_validate(raw_input)
    return await approve_and_post_bank_adjustment(
        session,
        organization_id=ctx.organization_id,
        bank_transaction_id=inp.bank_transaction_id,
        request=BankAdjustmentApproveRequest(
            offset_account_id=inp.offset_account_id,
            memo=inp.memo,
            notes=inp.notes,
        ),
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
    )


async def _handle_list_reviews(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> BookkeepingListReviewsToolOutput:
    inp = BookkeepingListReviewsToolInput.model_validate(raw_input)
    items, total = await list_review_items(
        session,
        organization_id=ctx.organization_id,
        status=inp.status,
        entity_type=inp.entity_type,
        entity_id=inp.entity_id,
        limit=inp.limit,
        offset=inp.offset,
    )
    return BookkeepingListReviewsToolOutput(items=items, total=total)


async def _handle_get_period_close_status(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> MonthlyClosePeriodSummary:
    inp = BookkeepingGetCloseStatusToolInput.model_validate(raw_input)
    deps = _get_runtime_deps()
    return await get_period_close_status(
        session,
        organization_id=ctx.organization_id,
        period=inp.period,
        currency=inp.currency,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        settings=deps.settings,
    )


async def _handle_run_monthly_close(
    session: AsyncSession, raw_input: BaseModel, ctx: ExecutionContext
) -> MonthlyCloseRunResult:
    inp = BookkeepingRunMonthlyCloseToolInput.model_validate(raw_input)
    deps = _get_runtime_deps()
    req = MonthlyCloseRunRequest(
        period=inp.period,
        document_ids=inp.document_ids,
        bank_account_id=inp.bank_account_id,
        reconciliation_session_id=inp.reconciliation_session_id,
        currency=inp.currency,
        auto_post_eligible=inp.auto_post_eligible,
        run_bank_matching=inp.run_bank_matching,
        apply_exact_bank_matches=False,
        post_settlement_journals=False,
        human_approved_bank_matching=False,
        bank_matching_approved_by=None,
        complete_reconciliation_if_ready=inp.complete_reconciliation_if_ready,
        date_tolerance_days=inp.date_tolerance_days,
        force_reprocess_extractions=inp.force_reprocess_extractions,
        idempotency_key=inp.idempotency_key,
    )
    return await run_monthly_close(
        session,
        organization_id=ctx.organization_id,
        request=req,
        actor_user_id=ctx.user_id,
        actor_role=ctx.role.value,
        storage_client=deps.storage_client,
        extractor=deps.extractor,
        settings=deps.settings,
    )


# ---------------------------------------------------------------------------
# Auto-Discovered Registered Bookkeeping ToolSpecs
# ---------------------------------------------------------------------------

TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="bookkeeping.extract_document",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Extract and classify an uploaded invoice, expense receipt, or bank statement "
            "using lease-fenced deterministic validation."
        ),
        risk_level=ToolRisk.write,
        read_only=False,
        requires_human_approval=False,
        allowed_roles=_ALL_ROLES,
        supports_idempotency=True,
        manages_own_transactions=True,
        input_schema=BookkeepingExtractDocumentToolInput,
        output_schema=DocumentIntelligenceResult,
        handler=_handle_extract_document,
    ),
    ToolSpec(
        name="bookkeeping.get_document_extractions",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Retrieve persisted document extraction records, confidence scores, and deterministic "
            "validation findings for a document."
        ),
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingGetDocumentExtractionsToolInput,
        output_schema=BookkeepingGetDocumentExtractionsToolOutput,
        handler=_handle_get_document_extractions,
    ),
    ToolSpec(
        name="bookkeeping.prepare_invoice_from_extraction",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Idempotently prepare an accounting invoice draft (or needs_review item) from a "
            "document extraction without posting to the general ledger."
        ),
        risk_level=ToolRisk.write,
        read_only=False,
        allowed_roles=_ALL_ROLES,
        supports_idempotency=True,
        input_schema=BookkeepingPrepareInvoiceToolInput,
        output_schema=PrepareInvoiceFromExtractionOutput,
        handler=_handle_prepare_invoice,
    ),
    ToolSpec(
        name="bookkeeping.prepare_expense_from_extraction",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Idempotently prepare a business or ambiguous expense draft from a receipt "
            "extraction without posting to the general ledger."
        ),
        risk_level=ToolRisk.write,
        read_only=False,
        allowed_roles=_ALL_ROLES,
        supports_idempotency=True,
        input_schema=BookkeepingPrepareExpenseToolInput,
        output_schema=PrepareExpenseFromExtractionOutput,
        handler=_handle_prepare_expense,
    ),
    ToolSpec(
        name="bookkeeping.list_accounts",
        version="1.0.0",
        domain="bookkeeping",
        description="List Chart of Accounts records for the organization.",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingListAccountsToolInput,
        output_schema=BookkeepingListAccountsToolOutput,
        handler=_handle_list_accounts,
    ),
    ToolSpec(
        name="bookkeeping.list_parties",
        version="1.0.0",
        domain="bookkeeping",
        description="List customer and supplier party master records for the organization.",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingListPartiesToolInput,
        output_schema=BookkeepingListPartiesToolOutput,
        handler=_handle_list_parties,
    ),
    ToolSpec(
        name="bookkeeping.list_financial_periods",
        version="1.0.0",
        domain="bookkeeping",
        description="List accounting financial periods and open/closed statuses.",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingListPeriodsToolInput,
        output_schema=BookkeepingListPeriodsToolOutput,
        handler=_handle_list_periods,
    ),
    ToolSpec(
        name="bookkeeping.list_invoices",
        version="1.0.0",
        domain="bookkeeping",
        description="List accounting invoices filtered by period, status, or currency.",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingListInvoicesToolInput,
        output_schema=BookkeepingListInvoicesToolOutput,
        handler=_handle_list_invoices,
    ),
    ToolSpec(
        name="bookkeeping.list_expenses",
        version="1.0.0",
        domain="bookkeeping",
        description="List accounting expenses filtered by period or workflow status.",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingListExpensesToolInput,
        output_schema=BookkeepingListExpensesToolOutput,
        handler=_handle_list_expenses,
    ),
    ToolSpec(
        name="bookkeeping.get_invoice_validation_status",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Evaluate deterministic validation issues, review items, and approval blockers "
            "explaining whether an invoice can be posted."
        ),
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingValidateDraftToolInput,
        output_schema=BookkeepingDraftValidationStatusOutput,
        handler=_handle_get_invoice_validation_status,
    ),
    ToolSpec(
        name="bookkeeping.get_expense_validation_status",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Evaluate deterministic classification, review items, and approval blockers "
            "explaining whether an expense can be posted."
        ),
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingValidateDraftToolInput,
        output_schema=BookkeepingDraftValidationStatusOutput,
        handler=_handle_get_expense_validation_status,
    ),
    ToolSpec(
        name="bookkeeping.post_approved_invoice",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Post a human-approved, validated invoice to the double-entry general ledger "
            "(consequential; requires verified active reviewer sign-off)."
        ),
        risk_level=ToolRisk.consequential,
        read_only=False,
        requires_human_approval=True,
        allowed_roles=_STAFF_ROLES,
        supports_idempotency=True,
        input_schema=BookkeepingPostInvoiceToolInput,
        output_schema=PostApprovedInvoiceOutput,
        handler=_handle_post_approved_invoice,
        approval_verifier=verify_invoice_posting_approval,
    ),
    ToolSpec(
        name="bookkeeping.post_approved_expense",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Post a human-approved business expense to the double-entry general ledger "
            "(consequential; requires verified active reviewer approval)."
        ),
        risk_level=ToolRisk.consequential,
        read_only=False,
        requires_human_approval=True,
        allowed_roles=_STAFF_ROLES,
        supports_idempotency=True,
        input_schema=BookkeepingPostExpenseToolInput,
        output_schema=PostApprovedExpenseOutput,
        handler=_handle_post_approved_expense,
        approval_verifier=verify_expense_posting_approval,
    ),
    ToolSpec(
        name="bookkeeping.get_general_ledger",
        version="1.0.0",
        domain="bookkeeping",
        description="Read deterministic general ledger entries and running totals.",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingGetGeneralLedgerToolInput,
        output_schema=GeneralLedgerOut,
        handler=_handle_get_general_ledger,
    ),
    ToolSpec(
        name="bookkeeping.get_trial_balance",
        version="1.0.0",
        domain="bookkeeping",
        description="Compute deterministic SQL-aggregated Trial Balance report.",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingGetTrialBalanceToolInput,
        output_schema=TrialBalanceOut,
        handler=_handle_get_trial_balance,
    ),
    ToolSpec(
        name="bookkeeping.list_bank_reconciliation_state",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Retrieve masked bank accounts (last4 only), imported statement transactions, and "
            "reconciliation sessions."
        ),
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingListBankReconciliationToolInput,
        output_schema=BookkeepingListBankReconciliationToolOutput,
        handler=_handle_list_bank_reconciliation_state,
    ),
    ToolSpec(
        name="bookkeeping.suggest_bank_matches",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Run deterministic bank reconciliation matching in suggestion-only mode without "
            "applying matches or posting settlement journals."
        ),
        risk_level=ToolRisk.write,
        read_only=False,
        allowed_roles=_STAFF_ROLES,
        input_schema=BookkeepingSuggestBankMatchesToolInput,
        output_schema=MatchRunResult,
        handler=_handle_suggest_bank_matches,
    ),
    ToolSpec(
        name="bookkeeping.apply_manual_match",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Apply a manually verified match between a bank transaction and posted accounting "
            "record (consequential; requires persisted human review approval)."
        ),
        risk_level=ToolRisk.consequential,
        read_only=False,
        requires_human_approval=True,
        allowed_roles=_STAFF_ROLES,
        supports_idempotency=True,
        input_schema=BookkeepingApplyManualMatchToolInput,
        output_schema=BookkeepingApplyManualMatchToolOutput,
        handler=_handle_apply_manual_match,
        approval_verifier=verify_manual_match_approval,
    ),
    ToolSpec(
        name="bookkeeping.apply_approved_bank_matches",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Apply exact deterministic bank matches and optional settlement GL journals strictly "
            "after persisted human review approval."
        ),
        risk_level=ToolRisk.consequential,
        read_only=False,
        requires_human_approval=True,
        allowed_roles=_STAFF_ROLES,
        supports_idempotency=True,
        input_schema=BookkeepingApplyApprovedBankMatchesToolInput,
        output_schema=MatchRunResult,
        handler=_handle_apply_approved_bank_matches,
        approval_verifier=verify_batch_match_approval,
    ),
    ToolSpec(
        name="bookkeeping.list_reviews",
        version="1.0.0",
        domain="bookkeeping",
        description="List pending or resolved bookkeeping review items and blockers.",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingListReviewsToolInput,
        output_schema=BookkeepingListReviewsToolOutput,
        handler=_handle_list_reviews,
    ),
    ToolSpec(
        name="bookkeeping.get_period_close_status",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Retrieve deterministic period-close readiness metrics, trial balances, pending "
            "reviews, and blocker counts."
        ),
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=_ALL_ROLES,
        input_schema=BookkeepingGetCloseStatusToolInput,
        output_schema=MonthlyClosePeriodSummary,
        handler=_handle_get_period_close_status,
    ),
    ToolSpec(
        name="bookkeeping.run_monthly_close",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Run deterministic monthly-close domain orchestration (extract, stage drafts, post "
            "approved items, suggest bank matches, report blockers without bypassing gates)."
        ),
        risk_level=ToolRisk.write,
        read_only=False,
        allowed_roles=_STAFF_ROLES,
        supports_idempotency=True,
        manages_own_transactions=True,
        input_schema=BookkeepingRunMonthlyCloseToolInput,
        output_schema=MonthlyCloseRunResult,
        handler=_handle_run_monthly_close,
    ),
    ToolSpec(
        name="bookkeeping.correct_extraction",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Apply staff corrections to a document extraction, preserve original provenance, "
            "and deterministically revalidate fields."
        ),
        risk_level=ToolRisk.write,
        read_only=False,
        allowed_roles=_STAFF_ROLES,
        supports_idempotency=False,
        input_schema=BookkeepingCorrectExtractionToolInput,
        output_schema=DocumentExtractionOut,
        handler=_handle_correct_extraction,
    ),
    ToolSpec(
        name="bookkeeping.approve_adjustment",
        version="1.0.0",
        domain="bookkeeping",
        description=(
            "Post an approved bank-only adjustment journal entry after persisted single-use human "
            "approval."
        ),
        risk_level=ToolRisk.consequential,
        read_only=False,
        requires_human_approval=True,
        allowed_roles=_STAFF_ROLES,
        supports_idempotency=True,
        input_schema=BookkeepingApproveAdjustmentToolInput,
        output_schema=BankAdjustmentApproveResult,
        handler=_handle_approve_adjustment,
        approval_verifier=verify_adjustment_approval,
    ),
)

__all__ = [
    "TOOLS",
    "BookkeepingToolRuntimeDeps",
    "use_bookkeeping_tool_deps",
]
