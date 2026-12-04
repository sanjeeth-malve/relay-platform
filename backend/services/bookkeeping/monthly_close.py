"""Framework-independent Bookkeeping Phase 5 orchestration and tool-ready service layer.

Lock Order & Transaction Safety:
  Every journal-posting path acquires org advisory locks `2a: journal_write` then
  `2b: review_items` BEFORE locking `accounting_invoices` or `accounting_expenses` (`FOR UPDATE`),
  preventing ABBA deadlocks with `reverse_journal_entry` and serializing review creation vs
  posting under PostgreSQL `READ COMMITTED`.

Authentication & CR-010 Platform Boundary:
  - Service entrypoints calling `verify_active_actor_profile` check `(actor_user_id, actor_role)`
    against persisted active `user_profiles` rows (preventing forged/inactive roles in
    standalone tests), but do NOT verify JWT/OAuth signatures themselves.
  - Lower-level helpers (`create_invoice_from_extraction`, `create_expense_from_extraction`,
    `post_accounting_invoice`, `post_accounting_expense`, `reverse_posted_journal`,
    `post_draft_journal`, `post_party_opening_balance`) allow `actor_role=None`/`system` for
    trusted internal callers until wrapped by Lead-owned `ExecutionContext` adapters (`CR-010`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, TypeVar
from uuid import UUID

import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    RelayError,
    ServiceUnavailableError,
)
from backend.core.logging import redact_secrets
from backend.db.bookkeeping.accounting import (
    fetch_period_close_blocker_counts,
    fetch_verified_period_status,
    get_accounting_expense,
    get_accounting_expense_by_extraction,
    get_accounting_invoice,
    get_accounting_invoice_by_extraction,
    get_journal_entry,
    get_trial_balance,
    list_accounting_expenses_keyset,
    list_accounting_invoices_keyset,
    list_active_period_currencies,
    list_bookkeeping_documents_keyset,
)
from backend.db.bookkeeping.masters import (
    count_pending_reviews_for_entity,
    create_review_item,
    get_financial_period_by_code,
    get_latest_review_for_entity_kind,
    list_review_items_keyset,
    verify_active_actor_profile,
)
from backend.db.bookkeeping.reconciliation import (
    get_bank_account,
    get_bank_transaction,
    get_reconciliation_session,
    get_statement_by_extraction,
    list_bank_accounts,
    list_bank_transactions_keyset,
    list_reconciliation_sessions,
)
from backend.db.bookkeeping.tables import acquire_org_advisory_lock
from backend.db.connection import collect_redaction_secrets
from backend.db.document_extractions import (
    get_client_identity,
    get_document_extraction_by_id,
    list_document_extractions,
)
from backend.db.documents import get_document_by_id, user_profiles_table
from backend.db.tenancy import verify_staff_org_membership
from backend.integrations.supabase_storage import SupabaseStorageClient
from backend.rules.bookkeeping.monthly_close_rules import (
    BankAccountCloseEvidence,
    evaluate_expense_posting_eligibility,
    evaluate_invoice_posting_eligibility,
    evaluate_monthly_close_outcome,
    extract_extraction_period_hint,
    is_extraction_out_of_period,
    is_future_period_hint,
    select_target_bank_account_id,
)
from backend.schemas.accounting import (
    AccountingInvoiceFromExtractionRequest,
    AccountingInvoicePostRequest,
    AccountingInvoiceWorkflowStatus,
    BookkeepingReviewItemOut,
    BookkeepingReviewStatus,
    ExpenseClassification,
    ExpenseFromExtractionRequest,
    ExpenseWorkflowStatus,
    FinancialPeriodStatus,
    TrialBalanceOut,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    DocumentExtractionOut,
    DocumentIntelligenceResult,
    ExtractedBankStatementPayload,
    ExtractedInvoicePayload,
    ExtractedReceiptPayload,
    ExtractionStatus,
    ExtractionValidationStatus,
)
from backend.schemas.bookkeeping_workflow import (
    ApplyBankReconciliationMatchesInput,
    ApproveBankAdjustmentToolInput,
    ExtractBookkeepingDocumentInput,
    GetPeriodCloseStatusInput,
    ImportBankStatementExtractionInput,
    MonthlyCloseDocumentDisposition,
    MonthlyCloseDocumentOutcome,
    MonthlyClosePeriodSummary,
    MonthlyClosePostingOutcome,
    MonthlyCloseRunRequest,
    MonthlyCloseRunResult,
    PostApprovedExpenseInput,
    PostApprovedExpenseOutput,
    PostApprovedInvoiceInput,
    PostApprovedInvoiceOutput,
    PostingDecisionStatus,
    PrepareExpenseFromExtractionInput,
    PrepareExpenseFromExtractionOutput,
    PrepareInvoiceFromExtractionInput,
    PrepareInvoiceFromExtractionOutput,
    ProposeBankAdjustmentToolInput,
    ProposeBankAdjustmentToolOutput,
    RunBankReconciliationMatchingInput,
    SuggestBankReconciliationMatchesInput,
)
from backend.schemas.reconciliation import (
    BankAccountOut,
    BankAdjustmentApproveRequest,
    BankAdjustmentApproveResult,
    BankStatementImportResult,
    BankTransactionMatchStatus,
    MatchRunRequest,
    MatchRunResult,
    ReconciliationReportOut,
    ReconciliationSessionOut,
    ReconciliationSessionStatus,
)
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import DocumentKind, Role
from backend.services.bookkeeping.accounting import (
    create_expense_from_extraction,
    create_invoice_from_extraction,
    post_accounting_expense,
    post_accounting_invoice,
)
from backend.services.bookkeeping.reconciliation import (
    approve_and_post_bank_adjustment,
    complete_reconciliation,
    compute_reconciliation_report,
    import_pdf_bank_statement_from_extraction,
    propose_bank_adjustment_for_review,
    run_deterministic_matching,
)
from backend.services.document_extractors import DocumentExtractor
from backend.services.document_intelligence import analyze_and_persist_document
from backend.services.documents import DocumentTransactionError, _end_autobegun_read_tx

_T = TypeVar("_T")

_BOOKKEEPING_DOC_KINDS: frozenset[DocumentKind] = frozenset(
    {DocumentKind.invoice, DocumentKind.bank_statement, DocumentKind.other}
)
_RECONCILED_TXN_STATUSES: frozenset[BankTransactionMatchStatus] = frozenset(
    {
        BankTransactionMatchStatus.matched,
        BankTransactionMatchStatus.adjusted,
        BankTransactionMatchStatus.ignored,
    }
)


async def _run_in_tx(session: AsyncSession, fn: Callable[[], Awaitable[_T]]) -> _T:
    """Execute a DB operation in its own transaction when the caller has not begun one."""
    if session.in_transaction():
        return await fn()
    async with session.begin():
        return await fn()


def _scrub_error_text(text: str, *, settings: Settings | None) -> str:
    """Redact credentials, tokens, and DSN passwords before storing or returning errors."""
    extra = collect_redaction_secrets(settings) if settings is not None else ()
    return redact_secrets(text, extra)


async def _verify_active_staff_user_id(
    session: AsyncSession, *, user_id: UUID | None, action: str
) -> None:
    """Verify an explicit approver/reviewer UUID belongs to an active reviewer or admin profile."""
    if user_id is None:
        raise ForbiddenError(f"Active reviewer or admin approval is required to {action}.")
    profile = (
        (
            await session.execute(
                sa.select(user_profiles_table).where(user_profiles_table.c.id == user_id)
            )
        )
        .mappings()
        .first()
    )
    if profile is None or not bool(profile["is_active"]):
        raise ForbiddenError(f"Approver user profile is missing or inactive to {action}.")
    if profile["role"] not in (Role.reviewer.value, Role.admin.value):
        raise ForbiddenError(f"Approver user must hold reviewer or admin role to {action}.")


async def _first_pending_review_id(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str,
    entity_id: UUID,
) -> UUID | None:
    items = await list_review_items_keyset(
        session,
        organization_id=organization_id,
        status=BookkeepingReviewStatus.pending,
        entity_type=entity_type,
        entity_id=entity_id,
        limit=1,
    )
    return items[0].id if items else None


def _issue_messages(issues: list[Any]) -> list[str]:
    """Convert ExtractionValidationIssue models (or strings) into plain JSON-safe messages."""
    messages: list[str] = []
    for issue in issues:
        if hasattr(issue, "code") and hasattr(issue, "message"):
            messages.append(f"{issue.code}: {issue.message}")
        else:
            messages.append(str(issue))
    return messages


def _serialize_issues(issues: list[Any]) -> list[Any]:
    """Convert ExtractionValidationIssue models into JSON-serializable dicts."""
    return [
        issue.model_dump(mode="json") if hasattr(issue, "model_dump") else issue for issue in issues
    ]


def _inspect_missing_required_fields(extraction: DocumentExtractionOut) -> list[str]:
    """Identify missing required accounting fields without mutating extraction payloads."""
    payload = extraction.extracted_payload or {}
    missing: list[str] = []

    if extraction.doc_type in (
        BookkeepingDocType.sales_invoice,
        BookkeepingDocType.purchase_invoice,
    ):
        try:
            inv = ExtractedInvoicePayload.model_validate(payload)
        except ValidationError as exc:
            return [f"Malformed invoice payload: {exc.errors()[0]['loc']}"]
        if not inv.invoice_number or not inv.invoice_number.strip():
            missing.append("invoice_number")
        if inv.invoice_date is None:
            missing.append("invoice_date")
        counterparty = inv.buyer if inv.direction == "sales" else inv.supplier
        if not counterparty.name.strip():
            missing.append("counterparty_name")
        return missing

    if extraction.doc_type == BookkeepingDocType.expense_receipt:
        try:
            rec = ExtractedReceiptPayload.model_validate(payload)
        except ValidationError as exc:
            return [f"Malformed receipt payload: {exc.errors()[0]['loc']}"]
        if not rec.merchant_name.strip():
            missing.append("merchant_name")
        if rec.receipt_date is None:
            missing.append("receipt_date")
        return missing

    if extraction.doc_type == BookkeepingDocType.bank_statement:
        try:
            stmt = ExtractedBankStatementPayload.model_validate(payload)
        except ValidationError as exc:
            return [f"Malformed bank statement payload: {exc.errors()[0]['loc']}"]
        if not stmt.transactions:
            missing.append("transactions")
        return missing

    return missing


# ---------------------------------------------------------------------------
# Tool-Ready Typed Service Entrypoints (Framework-Independent)
# ---------------------------------------------------------------------------


async def tool_extract_document(
    session: AsyncSession,
    input_data: ExtractBookkeepingDocumentInput,
    *,
    storage_client: SupabaseStorageClient | None = None,
    extractor: DocumentExtractor | None = None,
    settings: Settings | None = None,
) -> DocumentIntelligenceResult:
    """Tool-ready wrapper over lease-safe Phase 2 document extraction."""
    entered_in_tx = session.in_transaction()
    try:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="extract bookkeeping document",
            require_staff=False,
        )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

    return await analyze_and_persist_document(
        session,
        organization_id=input_data.organization_id,
        document_id=input_data.document_id,
        extractor_version=input_data.extractor_version,
        force_reprocess=input_data.force_reprocess,
        task_id=input_data.task_id,
        agent_run_id=input_data.agent_run_id,
        idempotency_key=input_data.idempotency_key,
        storage_client=storage_client,
        extractor=extractor,
        settings=settings,
    )


async def tool_prepare_invoice_from_extraction(
    session: AsyncSession,
    input_data: PrepareInvoiceFromExtractionInput,
) -> PrepareInvoiceFromExtractionOutput:
    """Idempotently stage a draft/needs_review invoice from a Phase 2 extraction."""

    async def _op() -> PrepareInvoiceFromExtractionOutput:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="prepare accounting invoice from extraction",
            require_staff=False,
        )
        existing = await get_accounting_invoice_by_extraction(
            session,
            organization_id=input_data.organization_id,
            extraction_id=input_data.extraction_id,
        )
        if existing is not None:
            return PrepareInvoiceFromExtractionOutput(invoice=existing, reused_existing=True)

        req = AccountingInvoiceFromExtractionRequest(
            extraction_id=input_data.extraction_id,
            party_id=input_data.party_id,
            document_kind=input_data.document_kind,
            related_invoice_id=input_data.related_invoice_id,
            due_date=input_data.due_date,
            allow_duplicate_for_review=input_data.allow_duplicate_for_review,
        )
        created = await create_invoice_from_extraction(
            session,
            organization_id=input_data.organization_id,
            request=req,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )
        return PrepareInvoiceFromExtractionOutput(invoice=created, reused_existing=False)

    return await _run_in_tx(session, _op)


async def tool_prepare_expense_from_extraction(
    session: AsyncSession,
    input_data: PrepareExpenseFromExtractionInput,
) -> PrepareExpenseFromExtractionOutput:
    """Idempotently stage a draft/needs_review expense from a receipt extraction."""

    async def _op() -> PrepareExpenseFromExtractionOutput:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="prepare accounting expense from extraction",
            require_staff=False,
        )
        existing = await get_accounting_expense_by_extraction(
            session,
            organization_id=input_data.organization_id,
            extraction_id=input_data.extraction_id,
        )
        if existing is not None:
            return PrepareExpenseFromExtractionOutput(expense=existing, reused_existing=True)

        req = ExpenseFromExtractionRequest(
            extraction_id=input_data.extraction_id,
            expense_account_id=input_data.expense_account_id,
            payment_account_id=input_data.payment_account_id,
            expense_classification=input_data.expense_classification,
            category_confidence=input_data.category_confidence,
            notes=input_data.notes,
        )
        created = await create_expense_from_extraction(
            session,
            organization_id=input_data.organization_id,
            request=req,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )
        return PrepareExpenseFromExtractionOutput(expense=created, reused_existing=False)

    return await _run_in_tx(session, _op)


async def tool_post_approved_invoice(
    session: AsyncSession,
    input_data: PostApprovedInvoiceInput,
) -> PostApprovedInvoiceOutput:
    """Post a human-approved invoice to GL; rejects unapproved AI drafts."""

    async def _op() -> PostApprovedInvoiceOutput:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="post invoices to the general ledger",
            require_staff=True,
        )
        await acquire_org_advisory_lock(
            session, namespace="journal_write", organization_id=input_data.organization_id
        )
        await acquire_org_advisory_lock(
            session, namespace="review_items", organization_id=input_data.organization_id
        )
        inv = await get_accounting_invoice(
            session,
            organization_id=input_data.organization_id,
            invoice_id=input_data.invoice_id,
            for_update=True,
        )
        if inv is None:
            raise NotFoundError(f"Invoice {input_data.invoice_id} was not found.")

        period_obj = await get_financial_period_by_code(
            session,
            organization_id=input_data.organization_id,
            period_code=inv.period,
            lock_for_share=True,
        )
        pending_cnt = await count_pending_reviews_for_entity(
            session,
            organization_id=input_data.organization_id,
            entity_type="accounting_invoice",
            entity_id=inv.id,
        )
        decision = evaluate_invoice_posting_eligibility(
            inv,
            pending_review_count=pending_cnt,
            period_closed=period_obj is not None
            and period_obj.status == FinancialPeriodStatus.closed,
            auto_post_eligible=True,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )
        if decision.status == PostingDecisionStatus.already_posted:
            journal = (
                await get_journal_entry(
                    session,
                    organization_id=input_data.organization_id,
                    journal_id=inv.posted_journal_id,
                )
                if inv.posted_journal_id is not None
                else None
            )
            return PostApprovedInvoiceOutput(
                invoice=inv, journal_entry=journal, already_posted=True
            )
        if decision.status == PostingDecisionStatus.skipped_insufficient_role:
            raise ForbiddenError("; ".join(decision.reasons))
        if not decision.eligible:
            raise ConflictError("; ".join(decision.reasons))

        await _verify_active_staff_user_id(
            session, user_id=inv.reviewed_by, action="approve accounting invoice before posting"
        )

        post_req = AccountingInvoicePostRequest(
            revenue_or_expense_account_id=input_data.revenue_or_expense_account_id,
            receivable_or_payable_account_id=input_data.receivable_or_payable_account_id,
            gst_account_id=input_data.gst_account_id,
            rounding_account_id=input_data.rounding_account_id,
            memo=input_data.memo,
        )
        posted_inv, journal = await post_accounting_invoice(
            session,
            organization_id=input_data.organization_id,
            invoice_id=input_data.invoice_id,
            post_request=post_req,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )
        return PostApprovedInvoiceOutput(
            invoice=posted_inv, journal_entry=journal, already_posted=False
        )

    return await _run_in_tx(session, _op)


async def tool_post_approved_expense(
    session: AsyncSession,
    input_data: PostApprovedExpenseInput,
) -> PostApprovedExpenseOutput:
    """Post a human-approved business expense to GL; rejects unapproved AI drafts."""

    async def _op() -> PostApprovedExpenseOutput:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="post expenses to the general ledger",
            require_staff=True,
        )
        await acquire_org_advisory_lock(
            session, namespace="journal_write", organization_id=input_data.organization_id
        )
        await acquire_org_advisory_lock(
            session, namespace="review_items", organization_id=input_data.organization_id
        )
        exp = await get_accounting_expense(
            session,
            organization_id=input_data.organization_id,
            expense_id=input_data.expense_id,
            for_update=True,
        )
        if exp is None:
            raise NotFoundError(f"Expense {input_data.expense_id} was not found.")

        period_obj = await get_financial_period_by_code(
            session,
            organization_id=input_data.organization_id,
            period_code=exp.period,
            lock_for_share=True,
        )
        pending_cnt = await count_pending_reviews_for_entity(
            session,
            organization_id=input_data.organization_id,
            entity_type="accounting_expense",
            entity_id=exp.id,
        )
        decision = evaluate_expense_posting_eligibility(
            exp,
            pending_review_count=pending_cnt,
            period_closed=period_obj is not None
            and period_obj.status == FinancialPeriodStatus.closed,
            auto_post_eligible=True,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )
        if decision.status == PostingDecisionStatus.already_posted:
            journal = (
                await get_journal_entry(
                    session,
                    organization_id=input_data.organization_id,
                    journal_id=exp.posted_journal_id,
                )
                if exp.posted_journal_id is not None
                else None
            )
            return PostApprovedExpenseOutput(
                expense=exp, journal_entry=journal, already_posted=True
            )
        if decision.status == PostingDecisionStatus.skipped_insufficient_role:
            raise ForbiddenError("; ".join(decision.reasons))
        if not decision.eligible:
            raise ConflictError("; ".join(decision.reasons))

        posted_exp, journal = await post_accounting_expense(
            session,
            organization_id=input_data.organization_id,
            expense_id=input_data.expense_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )
        return PostApprovedExpenseOutput(
            expense=posted_exp, journal_entry=journal, already_posted=False
        )

    return await _run_in_tx(session, _op)


async def tool_import_bank_statement_extraction(
    session: AsyncSession,
    input_data: ImportBankStatementExtractionInput,
) -> BankStatementImportResult:
    """Tool-ready wrapper for idempotent bank statement import from Phase 2 extraction."""

    async def _op() -> BankStatementImportResult:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="import bank statement extraction",
            require_staff=False,
        )
        return await import_pdf_bank_statement_from_extraction(
            session,
            organization_id=input_data.organization_id,
            bank_account_id=input_data.bank_account_id,
            extraction_id=input_data.extraction_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )

    return await _run_in_tx(session, _op)


async def tool_suggest_bank_reconciliation_matches(
    session: AsyncSession,
    input_data: SuggestBankReconciliationMatchesInput,
) -> MatchRunResult:
    """Suggestion-only bank matching entrypoint; never applies links or settlement GL journals."""

    async def _op() -> MatchRunResult:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="generate bank reconciliation match suggestions",
            require_staff=True,
        )
        req = MatchRunRequest(
            period=input_data.period,
            date_tolerance_days=input_data.date_tolerance_days,
            auto_apply_exact=False,
            post_settlement_journal=False,
        )
        return await run_deterministic_matching(
            session,
            organization_id=input_data.organization_id,
            bank_account_id=input_data.bank_account_id,
            request=req,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )

    return await _run_in_tx(session, _op)


async def tool_apply_bank_reconciliation_matches(
    session: AsyncSession,
    input_data: ApplyBankReconciliationMatchesInput,
) -> MatchRunResult:
    """Consequential bank-match application requiring verified staff auth and human approval."""

    async def _op() -> MatchRunResult:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="apply bank reconciliation matches",
            require_staff=True,
        )
        if not input_data.human_approved:
            raise ForbiddenError(
                "Explicit human approval (human_approved=True) is required to apply bank matches."
            )
        approver_id = input_data.approved_by or input_data.actor_user_id
        await _verify_active_staff_user_id(
            session,
            user_id=approver_id,
            action="approve bank reconciliation match application",
        )
        req = MatchRunRequest(
            period=input_data.period,
            date_tolerance_days=input_data.date_tolerance_days,
            auto_apply_exact=True,
            post_settlement_journal=input_data.post_settlement_journal,
        )
        return await run_deterministic_matching(
            session,
            organization_id=input_data.organization_id,
            bank_account_id=input_data.bank_account_id,
            request=req,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )

    return await _run_in_tx(session, _op)


async def tool_run_bank_reconciliation_matching(
    session: AsyncSession,
    input_data: RunBankReconciliationMatchingInput,
) -> MatchRunResult:
    """Tool-ready wrapper for deterministic bank matching (suggestions-only unless approved)."""

    async def _op() -> MatchRunResult:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="execute bank reconciliation matching",
            require_staff=True,
        )
        if input_data.auto_apply_exact or input_data.post_settlement_journal:
            if not input_data.human_approved:
                raise ForbiddenError(
                    "Explicit human approval (human_approved=True) is required before "
                    "auto-applying bank matches or posting settlement journals."
                )
            approver_id = input_data.approved_by or input_data.actor_user_id
            await _verify_active_staff_user_id(
                session,
                user_id=approver_id,
                action="approve bank reconciliation match application",
            )
        req = MatchRunRequest(
            period=input_data.period,
            date_tolerance_days=input_data.date_tolerance_days,
            auto_apply_exact=input_data.auto_apply_exact,
            post_settlement_journal=input_data.post_settlement_journal,
        )
        return await run_deterministic_matching(
            session,
            organization_id=input_data.organization_id,
            bank_account_id=input_data.bank_account_id,
            request=req,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )

    return await _run_in_tx(session, _op)


async def tool_propose_bank_adjustment(
    session: AsyncSession,
    input_data: ProposeBankAdjustmentToolInput,
) -> ProposeBankAdjustmentToolOutput:
    """Tool-ready wrapper to propose a bank-only adjustment for human review."""

    async def _op() -> ProposeBankAdjustmentToolOutput:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="propose bank reconciliation adjustment",
            require_staff=True,
        )
        review_id = await propose_bank_adjustment_for_review(
            session,
            organization_id=input_data.organization_id,
            bank_transaction_id=input_data.bank_transaction_id,
            offset_account_id=input_data.offset_account_id,
            memo=input_data.memo,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )
        return ProposeBankAdjustmentToolOutput(review_item_id=review_id)

    return await _run_in_tx(session, _op)


async def tool_approve_bank_adjustment(
    session: AsyncSession,
    input_data: ApproveBankAdjustmentToolInput,
) -> BankAdjustmentApproveResult:
    """Tool-ready wrapper for human-approved bank adjustment GL posting."""

    async def _op() -> BankAdjustmentApproveResult:
        await verify_active_actor_profile(
            session,
            organization_id=input_data.organization_id,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
            action="approve and post bank reconciliation adjustment",
            require_staff=True,
        )
        req = BankAdjustmentApproveRequest(
            offset_account_id=input_data.offset_account_id,
            memo=input_data.memo,
            notes=input_data.notes,
        )
        return await approve_and_post_bank_adjustment(
            session,
            organization_id=input_data.organization_id,
            bank_transaction_id=input_data.bank_transaction_id,
            request=req,
            actor_user_id=input_data.actor_user_id,
            actor_role=input_data.actor_role,
        )

    return await _run_in_tx(session, _op)


async def _compute_trial_balances_by_currency(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    primary_currency: str,
) -> tuple[TrialBalanceOut, dict[str, TrialBalanceOut]]:
    """Compute balanced trial balances for primary_currency plus every active period currency."""
    currencies = await list_active_period_currencies(
        session,
        organization_id=organization_id,
        period=period,
        primary_currency=primary_currency,
    )
    tb_map: dict[str, TrialBalanceOut] = {}
    for curr in currencies:
        tb_map[curr] = await get_trial_balance(
            session,
            organization_id=organization_id,
            currency=curr,
            period=period,
        )
    return tb_map[primary_currency], tb_map


async def _resolve_review_item_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    item: BookkeepingReviewItemOut,
    cache: dict[tuple[str, UUID], str | None],
) -> str | None:
    """Resolve the accounting YYYY-MM period for a review item, or None if indeterminate."""
    key = (item.entity_type, item.entity_id)
    if key in cache:
        return cache[key]

    resolved: str | None = None
    if item.entity_type == "accounting_invoice":
        inv = await get_accounting_invoice(
            session, organization_id=organization_id, invoice_id=item.entity_id
        )
        resolved = inv.period if inv is not None else None
    elif item.entity_type == "accounting_expense":
        exp = await get_accounting_expense(
            session, organization_id=organization_id, expense_id=item.entity_id
        )
        resolved = exp.period if exp is not None else None
    elif item.entity_type == "bank_transaction":
        txn = await get_bank_transaction(
            session, organization_id=organization_id, bank_transaction_id=item.entity_id
        )
        resolved = txn.period if txn is not None else None
    elif item.entity_type == "reconciliation_session":
        sess = await get_reconciliation_session(
            session, organization_id=organization_id, session_id=item.entity_id
        )
        resolved = sess.period if sess is not None else None
    elif item.entity_type == "journal_entry":
        journal = await get_journal_entry(
            session, organization_id=organization_id, journal_id=item.entity_id
        )
        resolved = journal.period if journal is not None else None
    elif item.entity_type == "document_extraction":
        ext = await get_document_extraction_by_id(
            session, extraction_id=item.entity_id, organization_id=organization_id
        )
        resolved = extract_extraction_period_hint(ext) if ext is not None else None
    elif item.entity_type == "document":
        exts = await list_document_extractions(
            session, organization_id=organization_id, document_id=item.entity_id, limit=1
        )
        resolved = extract_extraction_period_hint(exts[0]) if exts else None

    cache[key] = resolved
    return resolved


async def _compute_period_scoped_pending_reviews(
    session: AsyncSession,
    *,
    organization_id: UUID,
    target_period: str,
) -> tuple[int, int]:
    """Count pending reviews blocking target_period vs deferred future-period reviews."""
    in_scope = 0
    future_count = 0
    cursor_created_at: datetime | None = None
    cursor_id: UUID | None = None
    cache: dict[tuple[str, UUID], str | None] = {}

    while True:
        batch = await list_review_items_keyset(
            session,
            organization_id=organization_id,
            status=BookkeepingReviewStatus.pending,
            cursor_created_at=cursor_created_at,
            cursor_id=cursor_id,
            limit=200,
        )
        if not batch:
            break
        for item in batch:
            resolved_period = await _resolve_review_item_period(
                session, organization_id=organization_id, item=item, cache=cache
            )
            if is_future_period_hint(resolved_period, target_period=target_period):
                future_count += 1
            else:
                in_scope += 1
        cursor_created_at = batch[-1].created_at
        cursor_id = batch[-1].id
        if len(batch) < 200:
            break

    return in_scope, future_count


async def _gather_period_close_snapshot(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    primary_currency: str,
) -> dict[str, Any]:
    """Read period status, multi-currency TBs, scoped review counts, and DB blocker counts."""
    entered_in_tx = session.in_transaction()
    try:
        period_status = await fetch_verified_period_status(
            session, client_id=organization_id, period=period
        )
        primary_tb, tb_by_currency = await _compute_trial_balances_by_currency(
            session,
            organization_id=organization_id,
            period=period,
            primary_currency=primary_currency,
        )
        pending_period_reviews, future_reviews = await _compute_period_scoped_pending_reviews(
            session, organization_id=organization_id, target_period=period
        )
        blocker_counts = await fetch_period_close_blocker_counts(
            session, organization_id=organization_id, period=period
        )
        return {
            "period_status": period_status,
            "primary_tb": primary_tb,
            "trial_balances_by_currency": tb_by_currency,
            "pending_review_count": pending_period_reviews,
            "future_review_count": future_reviews,
            "blocker_counts": blocker_counts,
        }
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)


async def tool_get_period_close_status(
    session: AsyncSession,
    input_data: GetPeriodCloseStatusInput,
) -> MonthlyClosePeriodSummary:
    """Read verified period status, multi-currency trial balances, and scoped pending counts."""
    snap = await _gather_period_close_snapshot(
        session,
        organization_id=input_data.organization_id,
        period=input_data.period,
        primary_currency=input_data.currency,
    )
    blockers = snap["blocker_counts"]
    return MonthlyClosePeriodSummary(
        organization_id=input_data.organization_id,
        period=input_data.period,
        period_status=snap["period_status"],
        trial_balance=snap["primary_tb"],
        trial_balances_by_currency=snap["trial_balances_by_currency"],
        pending_review_count=snap["pending_review_count"],
        failed_documents_count=blockers["failed_documents_count"],
        failed_extractions_count=blockers["failed_extractions_count"],
        unposted_journals_count=blockers["unposted_journals_count"],
    )


async def get_period_close_status(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    currency: str = "INR",
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
    settings: Settings | None = None,
) -> MonthlyClosePeriodSummary:
    """Verify active client and caller before reading period-close readiness metrics."""
    entered_in_tx = session.in_transaction()
    try:
        client = await get_client_identity(
            session, organization_id=organization_id, settings=settings
        )
        if client is None:
            raise NotFoundError(f"Organization {organization_id} was not found or is inactive.")
        if actor_user_id is not None or actor_role is not None:
            await verify_active_actor_profile(
                session,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                action="view bookkeeping period close status",
                require_staff=False,
            )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

    return await tool_get_period_close_status(
        session,
        GetPeriodCloseStatusInput(
            organization_id=organization_id,
            period=period,
            currency=currency,
        ),
    )


# ---------------------------------------------------------------------------
# Monthly-Close Domain Orchestration
# ---------------------------------------------------------------------------


async def _preflight_monthly_close(
    session: AsyncSession,
    *,
    organization_id: UUID,
    request: MonthlyCloseRunRequest,
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> tuple[list[DocumentOut], list[BankAccountOut]]:
    client = await get_client_identity(session, organization_id=organization_id, settings=settings)
    if client is None:
        raise NotFoundError(f"Organization {organization_id} was not found or is inactive.")

    if actor_user_id is not None or actor_role is not None:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="run monthly bookkeeping close",
            require_staff=False,
        )

    if request.apply_exact_bank_matches or request.post_settlement_journals:
        if not request.human_approved_bank_matching:
            raise ForbiddenError(
                "Explicit human approval (human_approved_bank_matching=True) is required before "
                "auto-applying bank matches or posting settlement journals."
            )
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="apply bank matches or post settlement journals",
            require_staff=True,
        )
        approver_id = request.bank_matching_approved_by or actor_user_id
        await _verify_active_staff_user_id(
            session,
            user_id=approver_id,
            action="approve bank matching application during monthly close",
        )

    if request.bank_account_id is not None:
        acct = await get_bank_account(
            session, organization_id=organization_id, bank_account_id=request.bank_account_id
        )
        if acct is None:
            raise NotFoundError(f"Bank account {request.bank_account_id} was not found.")
        if not acct.is_active:
            raise ConflictError(f"Bank account '{acct.account_name}' is inactive.")

    if request.reconciliation_session_id is not None:
        recon_sess = await get_reconciliation_session(
            session,
            organization_id=organization_id,
            session_id=request.reconciliation_session_id,
        )
        if recon_sess is None:
            raise NotFoundError(
                f"Reconciliation session {request.reconciliation_session_id} was not found."
            )

    docs: list[DocumentOut] = []
    if request.document_ids:
        seen: set[UUID] = set()
        for doc_id in request.document_ids:
            if doc_id in seen:
                continue
            seen.add(doc_id)
            doc = await get_document_by_id(
                session, document_id=doc_id, organization_id=organization_id, settings=settings
            )
            if doc is None:
                raise NotFoundError(f"Document {doc_id} was not found.")
            docs.append(doc)
    else:
        docs = await list_bookkeeping_documents_keyset(
            session,
            organization_id=organization_id,
            kinds=_BOOKKEEPING_DOC_KINDS,
            page_size=100,
        )

    active_bank_accounts = await list_bank_accounts(
        session, organization_id=organization_id, active_only=True
    )
    return docs, active_bank_accounts


_VALID_DISCARD_DISPOSITIONS: frozenset[str] = frozenset({"discard", "discard_document", "exclude"})


def _parse_optional_uuid(raw_value: Any) -> UUID | None:
    if raw_value is None:
        return None
    try:
        return UUID(str(raw_value))
    except (ValueError, TypeError):
        return None


def _has_valid_discard_decision(review: BookkeepingReviewItemOut) -> tuple[bool, str]:
    decision = review.decision or {}
    notes = str(decision.get("notes") or "").strip()
    edits = decision.get("edits") if isinstance(decision.get("edits"), dict) else {}
    raw_disp = decision.get("disposition") or (edits.get("disposition") if edits else None)
    disp = str(raw_disp or "").strip().lower()
    if len(notes) < 3 or disp not in _VALID_DISCARD_DISPOSITIONS:
        return False, ""
    return True, notes


async def _find_valid_modified_replacement(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review: BookkeepingReviewItemOut,
    ext: DocumentExtractionOut,
) -> tuple[MonthlyCloseDocumentDisposition, str, UUID] | None:
    """Verify whether a valid corrected invoice, expense, or statement exists after `modified`."""
    edits = (review.decision or {}).get("edits")
    edits_dict = edits if isinstance(edits, dict) else {}

    async with session.begin():
        if ext.doc_type in (BookkeepingDocType.sales_invoice, BookkeepingDocType.purchase_invoice):
            rep_id = _parse_optional_uuid(edits_dict.get("replacement_invoice_id"))
            inv = (
                await get_accounting_invoice(
                    session, organization_id=organization_id, invoice_id=rep_id
                )
                if rep_id is not None
                else await get_accounting_invoice_by_extraction(
                    session, organization_id=organization_id, extraction_id=ext.id
                )
            )
            if (
                inv is not None
                and inv.workflow_status
                in (
                    AccountingInvoiceWorkflowStatus.approved,
                    AccountingInvoiceWorkflowStatus.posted,
                    AccountingInvoiceWorkflowStatus.partially_paid,
                    AccountingInvoiceWorkflowStatus.paid,
                    AccountingInvoiceWorkflowStatus.draft,
                )
                and inv.validation_status == "valid"
            ):
                pending_cnt = await count_pending_reviews_for_entity(
                    session,
                    organization_id=organization_id,
                    entity_type="accounting_invoice",
                    entity_id=inv.id,
                )
                if pending_cnt == 0:
                    return (
                        MonthlyCloseDocumentDisposition.staged_invoice,
                        "accounting_invoice",
                        inv.id,
                    )
        elif ext.doc_type == BookkeepingDocType.expense_receipt:
            rep_id = _parse_optional_uuid(edits_dict.get("replacement_expense_id"))
            exp = (
                await get_accounting_expense(
                    session, organization_id=organization_id, expense_id=rep_id
                )
                if rep_id is not None
                else await get_accounting_expense_by_extraction(
                    session, organization_id=organization_id, extraction_id=ext.id
                )
            )
            if (
                exp is not None
                and exp.workflow_status
                in (
                    ExpenseWorkflowStatus.approved,
                    ExpenseWorkflowStatus.posted,
                    ExpenseWorkflowStatus.draft,
                )
                and exp.expense_classification != ExpenseClassification.ambiguous
            ):
                pending_cnt = await count_pending_reviews_for_entity(
                    session,
                    organization_id=organization_id,
                    entity_type="accounting_expense",
                    entity_id=exp.id,
                )
                if pending_cnt == 0:
                    return (
                        MonthlyCloseDocumentDisposition.staged_expense,
                        "accounting_expense",
                        exp.id,
                    )
        elif ext.doc_type == BookkeepingDocType.bank_statement:
            stmt = await get_statement_by_extraction(
                session, organization_id=organization_id, extraction_id=ext.id
            )
            if stmt is not None:
                return (
                    MonthlyCloseDocumentDisposition.imported_bank_statement,
                    "bank_statement",
                    stmt.id,
                )
    return None


async def _resolve_modified_bank_account_from_review(
    session: AsyncSession,
    *,
    organization_id: UUID,
    extraction_id: UUID,
    active_bank_accounts: list[BankAccountOut],
) -> UUID | None:
    """Resolve explicit staff-provided bank_account_id only from a `modified` selection review."""
    async with session.begin():
        latest = await get_latest_review_for_entity_kind(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=extraction_id,
            kind="bank_account_selection_required",
        )
    if latest is None or latest.status != BookkeepingReviewStatus.modified:
        return None
    edits = (latest.decision or {}).get("edits")
    if not isinstance(edits, dict):
        return None
    cand_id = _parse_optional_uuid(edits.get("bank_account_id"))
    if cand_id is None:
        return None
    active_ids = {a.id for a in active_bank_accounts}
    return cand_id if cand_id in active_ids else None


async def _ensure_or_reuse_extraction_review(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str,
    entity_id: UUID,
    kind: str,
    summary: str,
    evidence: dict[str, Any],
    suggested_action: str,
    extraction: DocumentExtractionOut | None,
    force_reprocess: bool,
) -> tuple[BookkeepingReviewItemOut, bool]:
    """Return an active or prior review item without recreating resolved human decisions."""
    async with session.begin():
        latest = await get_latest_review_for_entity_kind(
            session,
            organization_id=organization_id,
            entity_type=entity_type,
            entity_id=entity_id,
            kind=kind,
        )
        if latest is not None:
            if latest.status == BookkeepingReviewStatus.pending:
                return latest, True

            attempt_changed = (
                extraction is not None
                and "extraction_attempt" in latest.evidence
                and latest.evidence.get("extraction_attempt") != extraction.attempt_count
            )
            updated_after_decision = (
                extraction is not None
                and latest.decided_at is not None
                and extraction.updated_at > latest.decided_at
            )
            if not force_reprocess and not attempt_changed and not updated_after_decision:
                return latest, False

        enriched = dict(evidence)
        if extraction is not None:
            enriched.setdefault("extraction_attempt", extraction.attempt_count)
            enriched.setdefault("extraction_updated_at", extraction.updated_at.isoformat())
        item = await create_review_item(
            session,
            organization_id=organization_id,
            entity_type=entity_type,
            entity_id=entity_id,
            kind=kind,
            summary=summary,
            evidence=enriched,
            suggested_action=suggested_action,
        )
        return item, True


async def _evaluate_exception_review_outcome(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review: BookkeepingReviewItemOut,
    is_pending: bool,
    ext: DocumentExtractionOut,
    base_fields: dict[str, Any],
    default_blocking_disposition: MonthlyCloseDocumentDisposition,
    default_pending_reasons: list[str],
    error_code: str | None = None,
    error_message: str | None = None,
) -> MonthlyCloseDocumentOutcome:
    """Enforce safe exception review resolution across pending, approved, modified, and rejected.

    - `pending`: fails closed with `default_blocking_disposition`.
    - `approved`: NEVER drops an un-staged/invalid exception without valid replacement data.
    - `modified`: resolves ONLY when a valid validated replacement target now exists in DB.
    - `rejected`: discards to `skipped_other` ONLY with explicit non-empty `notes` (>= 3 chars)
      AND explicit discard `disposition` (`discard` / `discard_document` / `exclude`).
    """
    if is_pending or review.status == BookkeepingReviewStatus.pending:
        return MonthlyCloseDocumentOutcome(
            **base_fields,
            disposition=default_blocking_disposition,
            review_item_id=review.id,
            reasons=default_pending_reasons,
            error_code=error_code,
            error_message=error_message,
        )

    if review.status == BookkeepingReviewStatus.rejected:
        valid_discard, discard_notes = _has_valid_discard_decision(review)
        if valid_discard:
            return MonthlyCloseDocumentOutcome(
                **base_fields,
                disposition=MonthlyCloseDocumentDisposition.skipped_other,
                review_item_id=review.id,
                reasons=[
                    f"Document explicitly discarded by staff decision (review {review.id}): "
                    f"{discard_notes}"
                ],
                error_code=error_code,
                error_message=error_message,
            )
        return MonthlyCloseDocumentOutcome(
            **base_fields,
            disposition=default_blocking_disposition,
            review_item_id=review.id,
            reasons=[
                f"Review {review.id} ({review.kind}) was rejected without both non-empty notes "
                "and an explicit discard disposition; cannot exclude silently.",
                *default_pending_reasons,
            ],
            error_code=error_code,
            error_message=error_message,
        )

    if review.status == BookkeepingReviewStatus.modified:
        replacement = await _find_valid_modified_replacement(
            session, organization_id=organization_id, review=review, ext=ext
        )
        if replacement is not None:
            rep_disp, rep_type, rep_id = replacement
            return MonthlyCloseDocumentOutcome(
                **base_fields,
                disposition=rep_disp,
                target_entity_type=rep_type,
                target_entity_id=rep_id,
                reused_existing_target=True,
                review_item_id=review.id,
                reasons=[
                    f"Resolved via valid corrected {rep_type} {rep_id} under modified review "
                    f"{review.id}."
                ],
            )
        return MonthlyCloseDocumentOutcome(
            **base_fields,
            disposition=default_blocking_disposition,
            review_item_id=review.id,
            reasons=[
                f"Review {review.id} ({review.kind}) was marked 'modified', but no valid "
                "corrected accounting record or validated staging target exists yet.",
                *default_pending_reasons,
            ],
            error_code=error_code,
            error_message=error_message,
        )

    return MonthlyCloseDocumentOutcome(
        **base_fields,
        disposition=default_blocking_disposition,
        review_item_id=review.id,
        reasons=[
            f"Review {review.id} ({review.kind}) was marked 'approved' without valid corrected "
            "source data or an explicit discard decision; exception cannot be bypassed.",
            *default_pending_reasons,
        ],
        error_code=error_code,
        error_message=error_message,
    )


async def _stage_extraction_result(
    session: AsyncSession,
    *,
    organization_id: UUID,
    document: DocumentOut,
    ext_result: DocumentIntelligenceResult,
    target_period: str,
    active_bank_accounts: list[BankAccountOut],
    requested_bank_account_id: UUID | None,
    force_reprocess: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> tuple[MonthlyCloseDocumentOutcome, UUID | None, str | None]:
    ext = ext_result.extraction
    base_fields: dict[str, Any] = {
        "document_id": document.id,
        "extraction_id": ext.id,
        "doc_type": ext.doc_type,
        "extraction_status": ext.status,
        "validation_status": ext.validation_status,
        "reused_cached_extraction": ext_result.reused_cached,
    }

    if ext_result.in_progress:
        return (
            MonthlyCloseDocumentOutcome(
                **base_fields,
                disposition=MonthlyCloseDocumentDisposition.in_progress,
                reasons=["Extraction is currently in progress under an active worker lease."],
            ),
            None,
            None,
        )

    if ext.status == ExtractionStatus.failed:
        err_msg = _scrub_error_text(
            ext.error_message or "Document extraction failed.", settings=settings
        )
        return (
            MonthlyCloseDocumentOutcome(
                **base_fields,
                disposition=MonthlyCloseDocumentDisposition.extraction_failed,
                error_code=ext.error_code or "EXTRACTION_FAILED",
                error_message=err_msg,
            ),
            None,
            None,
        )

    is_out_period, period_label = is_extraction_out_of_period(ext, target_period=target_period)
    if is_out_period:
        relation = (
            "prior" if (period_label is not None and period_label < target_period) else "other"
        )
        doc_label = document.original_filename or document.id
        return (
            MonthlyCloseDocumentOutcome(
                **base_fields,
                disposition=MonthlyCloseDocumentDisposition.deferred_other_period,
                reasons=[
                    f"Document belongs to {relation} period '{period_label}' "
                    f"and is deferred without staging during '{target_period}' close."
                ],
            ),
            None,
            (
                f"Deferred {relation}-period document '{doc_label}' "
                f"(period '{period_label}') while closing '{target_period}'."
            ),
        )

    # Identical uploaded duplicate file (different document row linked via file SHA dedup)
    if ext.document_id != document.id:
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document",
            entity_id=document.id,
            kind="duplicate_document_upload",
            summary=(
                f"Uploaded document '{document.original_filename or document.id}' matches an "
                f"already extracted file (canonical document {ext.document_id})."
            ),
            evidence={
                "canonical_document_id": str(ext.document_id),
                "extraction_id": str(ext.id),
                "content_sha256": ext.content_sha256,
            },
            suggested_action="Confirm whether this duplicate upload should be ignored or archived.",
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        if not is_pending:
            return (
                MonthlyCloseDocumentOutcome(
                    **base_fields,
                    disposition=MonthlyCloseDocumentDisposition.skipped_other,
                    target_entity_type="document",
                    target_entity_id=ext.document_id,
                    reused_existing_target=True,
                    review_item_id=review_item.id,
                    reasons=["Duplicate upload review was already resolved by staff."],
                ),
                None,
                None,
            )
        return (
            MonthlyCloseDocumentOutcome(
                **base_fields,
                disposition=MonthlyCloseDocumentDisposition.duplicate_flagged,
                target_entity_type="document",
                target_entity_id=ext.document_id,
                reused_existing_target=True,
                review_item_id=review_item.id,
                reasons=["Duplicate file hash matches an existing extracted document."],
            ),
            None,
            None,
        )

    missing_fields = _inspect_missing_required_fields(ext)
    if missing_fields:
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=ext.id,
            kind="missing_required_fields",
            summary=(
                f"Document extraction {ext.id} ({ext.doc_type.value}) is missing required fields: "
                + ", ".join(missing_fields)
            ),
            evidence={
                "missing_fields": missing_fields,
                "validation_errors": _serialize_issues(ext.validation_errors),
            },
            suggested_action="Supply the missing accounting fields manually before staging.",
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        outcome = await _evaluate_exception_review_outcome(
            session,
            organization_id=organization_id,
            review=review_item,
            is_pending=is_pending,
            ext=ext,
            base_fields=base_fields,
            default_blocking_disposition=MonthlyCloseDocumentDisposition.missing_information,
            default_pending_reasons=[f"Missing required field(s): {', '.join(missing_fields)}"],
        )
        return outcome, None, None

    if ext.validation_status == ExtractionValidationStatus.invalid:
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=ext.id,
            kind="invalid_document_extraction",
            summary=(
                f"Document extraction {ext.id} ({ext.doc_type.value}) failed deterministic "
                "validation and was withheld from staging."
            ),
            evidence={
                "validation_errors": _serialize_issues(ext.validation_errors),
                "validation_warnings": _serialize_issues(ext.validation_warnings),
            },
            suggested_action="Inspect extracted values against source document and re-enter.",
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        outcome = await _evaluate_exception_review_outcome(
            session,
            organization_id=organization_id,
            review=review_item,
            is_pending=is_pending,
            ext=ext,
            base_fields=base_fields,
            default_blocking_disposition=MonthlyCloseDocumentDisposition.needs_review,
            default_pending_reasons=_issue_messages(ext.validation_errors)
            or ["Extraction failed validation rules."],
        )
        return outcome, None, None

    if ext.doc_type in (BookkeepingDocType.sales_invoice, BookkeepingDocType.purchase_invoice):
        return await _stage_invoice_doc(
            session,
            organization_id=organization_id,
            ext=ext,
            base_fields=base_fields,
            target_period=target_period,
            force_reprocess=force_reprocess,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            settings=settings,
        )

    if ext.doc_type == BookkeepingDocType.expense_receipt:
        return await _stage_expense_doc(
            session,
            organization_id=organization_id,
            ext=ext,
            base_fields=base_fields,
            target_period=target_period,
            force_reprocess=force_reprocess,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            settings=settings,
        )

    if ext.doc_type == BookkeepingDocType.bank_statement:
        return await _stage_bank_statement_doc(
            session,
            organization_id=organization_id,
            ext=ext,
            base_fields=base_fields,
            active_bank_accounts=active_bank_accounts,
            requested_bank_account_id=requested_bank_account_id,
            force_reprocess=force_reprocess,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            settings=settings,
        )

    review_id: UUID | None = None
    if ext.status == ExtractionStatus.needs_review:
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=ext.id,
            kind="unclassified_document_review",
            summary=(
                f"Document '{document.original_filename or document.id}' requires classification."
            ),
            evidence={
                "doc_type": ext.doc_type.value,
                "validation_warnings": _serialize_issues(ext.validation_warnings),
            },
            suggested_action="Classify document or confirm it is non-accounting support material.",
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        review_id = review_item.id
        if is_pending:
            disposition = MonthlyCloseDocumentDisposition.needs_review
            reasons = _issue_messages(ext.validation_warnings) or [
                "Document classified as 'other' with review flag."
            ]
        else:
            disposition = MonthlyCloseDocumentDisposition.skipped_other
            reasons = ["Unclassified document review was previously resolved by staff."]
    else:
        disposition = MonthlyCloseDocumentDisposition.skipped_other
        reasons = ["Document classified as non-ledger 'other' material."]
    return (
        MonthlyCloseDocumentOutcome(
            **base_fields,
            disposition=disposition,
            review_item_id=review_id,
            reasons=reasons,
        ),
        None,
        None,
    )


async def _stage_invoice_doc(
    session: AsyncSession,
    *,
    organization_id: UUID,
    ext: DocumentExtractionOut,
    base_fields: dict[str, Any],
    target_period: str,
    force_reprocess: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> tuple[MonthlyCloseDocumentOutcome, None, str | None]:
    try:
        async with session.begin():
            staged = await tool_prepare_invoice_from_extraction(
                session,
                PrepareInvoiceFromExtractionInput(
                    organization_id=organization_id,
                    extraction_id=ext.id,
                    allow_duplicate_for_review=True,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                ),
            )
            inv = staged.invoice
            review_id = await _first_pending_review_id(
                session,
                organization_id=organization_id,
                entity_type="accounting_invoice",
                entity_id=inv.id,
            )
    except (RelayError, ValidationError, ValueError, IntegrityError) as exc:
        err_code = exc.code if isinstance(exc, RelayError) else "INVOICE_STAGING_FAILED"
        raw_msg = exc.message if isinstance(exc, RelayError) else str(exc)
        err_msg = _scrub_error_text(raw_msg, settings=settings)
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=ext.id,
            kind="invoice_staging_exception",
            summary=f"Failed to stage invoice extraction {ext.id}: {err_msg[:200]}",
            evidence={"error_code": err_code, "error": err_msg[:300]},
            suggested_action="Review extracted invoice fields and resolve validation conflicts.",
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        outcome = await _evaluate_exception_review_outcome(
            session,
            organization_id=organization_id,
            review=review_item,
            is_pending=is_pending,
            ext=ext,
            base_fields=base_fields,
            default_blocking_disposition=MonthlyCloseDocumentDisposition.needs_review,
            default_pending_reasons=[err_msg],
            error_code=err_code,
            error_message=err_msg,
        )
        return outcome, None, None

    reasons = list(inv.validation_issues)
    is_already_reviewed_or_posted = inv.workflow_status in (
        AccountingInvoiceWorkflowStatus.approved,
        AccountingInvoiceWorkflowStatus.posted,
        AccountingInvoiceWorkflowStatus.partially_paid,
        AccountingInvoiceWorkflowStatus.paid,
    )
    if inv.workflow_status == AccountingInvoiceWorkflowStatus.voided:
        disposition = MonthlyCloseDocumentDisposition.skipped_other
        reasons = reasons or ["Invoice was voided by staff."]
    elif "SUSPECTED_DUPLICATE_INVOICE_NUMBER" in inv.validation_issues and (
        review_id is not None or not is_already_reviewed_or_posted
    ):
        disposition = MonthlyCloseDocumentDisposition.duplicate_flagged
    elif review_id is not None or (
        not is_already_reviewed_or_posted
        and (
            inv.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
            or inv.validation_status != "valid"
            or ext.status == ExtractionStatus.needs_review
        )
    ):
        disposition = MonthlyCloseDocumentDisposition.needs_review
        if not reasons:
            reasons.append("Invoice requires human confidence/validation review.")
    else:
        disposition = MonthlyCloseDocumentDisposition.staged_invoice

    period_warning = (
        f"Staged invoice '{inv.invoice_number}' ({inv.id}) belongs to period '{inv.period}', "
        f"not target period '{target_period}'."
        if inv.period != target_period
        else None
    )
    return (
        MonthlyCloseDocumentOutcome(
            **base_fields,
            disposition=disposition,
            target_entity_type="accounting_invoice",
            target_entity_id=inv.id,
            reused_existing_target=staged.reused_existing,
            review_item_id=review_id,
            reasons=reasons,
        ),
        None,
        period_warning,
    )


async def _stage_expense_doc(
    session: AsyncSession,
    *,
    organization_id: UUID,
    ext: DocumentExtractionOut,
    base_fields: dict[str, Any],
    target_period: str,
    force_reprocess: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> tuple[MonthlyCloseDocumentOutcome, None, str | None]:
    try:
        async with session.begin():
            staged = await tool_prepare_expense_from_extraction(
                session,
                PrepareExpenseFromExtractionInput(
                    organization_id=organization_id,
                    extraction_id=ext.id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                ),
            )
            exp = staged.expense
            review_id = await _first_pending_review_id(
                session,
                organization_id=organization_id,
                entity_type="accounting_expense",
                entity_id=exp.id,
            )
    except (RelayError, ValidationError, ValueError, IntegrityError) as exc:
        err_code = exc.code if isinstance(exc, RelayError) else "EXPENSE_STAGING_FAILED"
        raw_msg = exc.message if isinstance(exc, RelayError) else str(exc)
        err_msg = _scrub_error_text(raw_msg, settings=settings)
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=ext.id,
            kind="expense_staging_exception",
            summary=f"Failed to stage expense extraction {ext.id}: {err_msg[:200]}",
            evidence={"error_code": err_code, "error": err_msg[:300]},
            suggested_action="Review extracted receipt fields and resolve validation issues.",
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        outcome = await _evaluate_exception_review_outcome(
            session,
            organization_id=organization_id,
            review=review_item,
            is_pending=is_pending,
            ext=ext,
            base_fields=base_fields,
            default_blocking_disposition=MonthlyCloseDocumentDisposition.needs_review,
            default_pending_reasons=[err_msg],
            error_code=err_code,
            error_message=err_msg,
        )
        return outcome, None, None

    reasons: list[str] = _issue_messages(ext.validation_warnings)
    is_already_reviewed_or_posted = exp.workflow_status in (
        ExpenseWorkflowStatus.approved,
        ExpenseWorkflowStatus.posted,
    )
    if review_id is not None or (
        not is_already_reviewed_or_posted
        and (
            exp.workflow_status == ExpenseWorkflowStatus.needs_review
            or ext.status == ExtractionStatus.needs_review
        )
    ):
        disposition = MonthlyCloseDocumentDisposition.needs_review
        reasons.append("Expense classification or category confidence requires human review.")
    else:
        disposition = MonthlyCloseDocumentDisposition.staged_expense

    period_warning = (
        f"Staged expense '{exp.vendor_name}' ({exp.id}) belongs to period '{exp.period}', "
        f"not target period '{target_period}'."
        if exp.period != target_period
        else None
    )
    return (
        MonthlyCloseDocumentOutcome(
            **base_fields,
            disposition=disposition,
            target_entity_type="accounting_expense",
            target_entity_id=exp.id,
            reused_existing_target=staged.reused_existing,
            review_item_id=review_id,
            reasons=list(dict.fromkeys(reasons)),
        ),
        None,
        period_warning,
    )


async def _stage_bank_statement_doc(
    session: AsyncSession,
    *,
    organization_id: UUID,
    ext: DocumentExtractionOut,
    base_fields: dict[str, Any],
    active_bank_accounts: list[BankAccountOut],
    requested_bank_account_id: UUID | None,
    force_reprocess: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> tuple[MonthlyCloseDocumentOutcome, UUID | None, None]:
    try:
        parsed_stmt = ExtractedBankStatementPayload.model_validate(ext.extracted_payload)
    except (ValidationError, ValueError) as exc:
        err_msg = _scrub_error_text(str(exc), settings=settings)
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=ext.id,
            kind="bank_statement_import_exception",
            summary=f"Malformed bank statement payload for extraction {ext.id}: {err_msg[:200]}",
            evidence={"error_code": "INVALID_BANK_STATEMENT_PAYLOAD", "error": err_msg[:300]},
            suggested_action="Inspect extracted statement rows and re-import.",
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        outcome = await _evaluate_exception_review_outcome(
            session,
            organization_id=organization_id,
            review=review_item,
            is_pending=is_pending,
            ext=ext,
            base_fields=base_fields,
            default_blocking_disposition=MonthlyCloseDocumentDisposition.needs_review,
            default_pending_reasons=[err_msg],
            error_code="INVALID_BANK_STATEMENT_PAYLOAD",
            error_message=err_msg,
        )
        return outcome, None, None

    target_bank_acct_id = select_target_bank_account_id(
        requested_bank_account_id=requested_bank_account_id,
        active_bank_accounts=active_bank_accounts,
        last4_hint=parsed_stmt.account_number_last4,
    )
    if target_bank_acct_id is None:
        target_bank_acct_id = await _resolve_modified_bank_account_from_review(
            session,
            organization_id=organization_id,
            extraction_id=ext.id,
            active_bank_accounts=active_bank_accounts,
        )
    if target_bank_acct_id is None:
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=ext.id,
            kind="bank_account_selection_required",
            summary=(
                "Could not unambiguously determine target bank account for statement extraction "
                f"{ext.id} (last4='{parsed_stmt.account_number_last4}')."
            ),
            evidence={
                "account_number_last4": parsed_stmt.account_number_last4,
                "active_bank_account_count": len(active_bank_accounts),
            },
            suggested_action=(
                "Specify bank_account_id explicitly or register/match the bank account."
            ),
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        outcome = await _evaluate_exception_review_outcome(
            session,
            organization_id=organization_id,
            review=review_item,
            is_pending=is_pending,
            ext=ext,
            base_fields=base_fields,
            default_blocking_disposition=MonthlyCloseDocumentDisposition.needs_review,
            default_pending_reasons=["Target bank account could not be unambiguously resolved."],
        )
        return outcome, None, None

    try:
        async with session.begin():
            imp = await tool_import_bank_statement_extraction(
                session,
                ImportBankStatementExtractionInput(
                    organization_id=organization_id,
                    bank_account_id=target_bank_acct_id,
                    extraction_id=ext.id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                ),
            )
    except (RelayError, ValidationError, ValueError, IntegrityError) as exc:
        err_code = exc.code if isinstance(exc, RelayError) else "BANK_STATEMENT_IMPORT_FAILED"
        raw_msg = exc.message if isinstance(exc, RelayError) else str(exc)
        err_msg = _scrub_error_text(raw_msg, settings=settings)
        review_item, is_pending = await _ensure_or_reuse_extraction_review(
            session,
            organization_id=organization_id,
            entity_type="document_extraction",
            entity_id=ext.id,
            kind="bank_statement_import_exception",
            summary=f"Bank statement import exception for extraction {ext.id}: {err_msg[:200]}",
            evidence={
                "bank_account_id": str(target_bank_acct_id),
                "error_code": err_code,
                "error": err_msg[:300],
            },
            suggested_action="Verify statement bank account last4/currency and re-import.",
            extraction=ext,
            force_reprocess=force_reprocess,
        )
        outcome = await _evaluate_exception_review_outcome(
            session,
            organization_id=organization_id,
            review=review_item,
            is_pending=is_pending,
            ext=ext,
            base_fields=base_fields,
            default_blocking_disposition=MonthlyCloseDocumentDisposition.needs_review,
            default_pending_reasons=[err_msg],
            error_code=err_code,
            error_message=err_msg,
        )
        return outcome, None, None

    return (
        MonthlyCloseDocumentOutcome(
            **base_fields,
            disposition=MonthlyCloseDocumentDisposition.imported_bank_statement,
            target_entity_type="bank_statement",
            target_entity_id=imp.statement.id,
            reused_existing_target=imp.reused_existing_statement,
            reasons=list(imp.statement.continuity_warnings),
        ),
        target_bank_acct_id,
        None,
    )


async def _post_single_invoice_in_tx(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invoice_id: UUID,
    auto_post_eligible: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> MonthlyClosePostingOutcome:
    """Re-verify invoice state, pending reviews, and period lock atomically inside write tx."""
    ref_label = str(invoice_id)
    try:
        async with session.begin():
            await acquire_org_advisory_lock(
                session, namespace="journal_write", organization_id=organization_id
            )
            await acquire_org_advisory_lock(
                session, namespace="review_items", organization_id=organization_id
            )
            locked_inv = await get_accounting_invoice(
                session,
                organization_id=organization_id,
                invoice_id=invoice_id,
                for_update=True,
            )
            if locked_inv is None:
                raise NotFoundError(f"Invoice {invoice_id} was not found.")
            ref_label = locked_inv.invoice_number

            period_obj = await get_financial_period_by_code(
                session,
                organization_id=organization_id,
                period_code=locked_inv.period,
                lock_for_share=True,
            )
            pending_cnt = await count_pending_reviews_for_entity(
                session,
                organization_id=organization_id,
                entity_type="accounting_invoice",
                entity_id=locked_inv.id,
            )
            decision = evaluate_invoice_posting_eligibility(
                locked_inv,
                pending_review_count=pending_cnt,
                period_closed=period_obj is not None
                and period_obj.status == FinancialPeriodStatus.closed,
                auto_post_eligible=auto_post_eligible,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )
            if not decision.eligible:
                return MonthlyClosePostingOutcome(
                    entity_type="accounting_invoice",
                    entity_id=locked_inv.id,
                    reference_label=locked_inv.invoice_number,
                    status=decision.status,
                    journal_id=locked_inv.posted_journal_id,
                    reasons=decision.reasons,
                )

            assert actor_user_id is not None and actor_role is not None
            await verify_active_actor_profile(
                session,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                action="post approved invoice",
                require_staff=True,
                for_share=True,
            )
            if settings is not None and settings.AUTH_MODE == "prod":
                await verify_staff_org_membership(
                    session,
                    user_id=actor_user_id,
                    expected_role=Role(actor_role),
                    organization_id=organization_id,
                    for_share=True,
                )
            await _verify_active_staff_user_id(
                session,
                user_id=locked_inv.reviewed_by,
                action="verify invoice approver before posting",
            )
            posted_inv, journal = await post_accounting_invoice(
                session,
                organization_id=organization_id,
                invoice_id=locked_inv.id,
                post_request=AccountingInvoicePostRequest(),
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )
            return MonthlyClosePostingOutcome(
                entity_type="accounting_invoice",
                entity_id=posted_inv.id,
                reference_label=posted_inv.invoice_number,
                status=PostingDecisionStatus.posted,
                journal_id=journal.id,
                entry_number=journal.entry_number,
                reasons=["Posted human-approved invoice to general ledger."],
            )
    except (RelayError, ValueError, IntegrityError) as exc:
        err_code = exc.code if isinstance(exc, RelayError) else "INVOICE_POST_FAILED"
        raw_msg = exc.message if isinstance(exc, RelayError) else str(exc)
        err_msg = _scrub_error_text(raw_msg, settings=settings)
        status = (
            PostingDecisionStatus.skipped_insufficient_role
            if isinstance(exc, ForbiddenError)
            else PostingDecisionStatus.failed
        )
        return MonthlyClosePostingOutcome(
            entity_type="accounting_invoice",
            entity_id=invoice_id,
            reference_label=ref_label,
            status=status,
            reasons=[err_msg],
            error_code=err_code,
            error_message=err_msg,
        )


async def _post_single_expense_in_tx(
    session: AsyncSession,
    *,
    organization_id: UUID,
    expense_id: UUID,
    auto_post_eligible: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> MonthlyClosePostingOutcome:
    """Re-verify expense state, pending reviews, and period lock atomically inside write tx."""
    ref_label = str(expense_id)
    try:
        async with session.begin():
            await acquire_org_advisory_lock(
                session, namespace="journal_write", organization_id=organization_id
            )
            await acquire_org_advisory_lock(
                session, namespace="review_items", organization_id=organization_id
            )
            locked_exp = await get_accounting_expense(
                session,
                organization_id=organization_id,
                expense_id=expense_id,
                for_update=True,
            )
            if locked_exp is None:
                raise NotFoundError(f"Expense {expense_id} was not found.")
            ref_label = locked_exp.vendor_name

            period_obj = await get_financial_period_by_code(
                session,
                organization_id=organization_id,
                period_code=locked_exp.period,
                lock_for_share=True,
            )
            pending_cnt = await count_pending_reviews_for_entity(
                session,
                organization_id=organization_id,
                entity_type="accounting_expense",
                entity_id=locked_exp.id,
            )
            decision = evaluate_expense_posting_eligibility(
                locked_exp,
                pending_review_count=pending_cnt,
                period_closed=period_obj is not None
                and period_obj.status == FinancialPeriodStatus.closed,
                auto_post_eligible=auto_post_eligible,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )
            if not decision.eligible:
                return MonthlyClosePostingOutcome(
                    entity_type="accounting_expense",
                    entity_id=locked_exp.id,
                    reference_label=locked_exp.vendor_name,
                    status=decision.status,
                    journal_id=locked_exp.posted_journal_id,
                    reasons=decision.reasons,
                )

            assert actor_user_id is not None and actor_role is not None
            await verify_active_actor_profile(
                session,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                action="post approved expense",
                require_staff=True,
                for_share=True,
            )
            if settings is not None and settings.AUTH_MODE == "prod":
                await verify_staff_org_membership(
                    session,
                    user_id=actor_user_id,
                    expected_role=Role(actor_role),
                    organization_id=organization_id,
                    for_share=True,
                )
            posted_exp, journal = await post_accounting_expense(
                session,
                organization_id=organization_id,
                expense_id=locked_exp.id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )
            return MonthlyClosePostingOutcome(
                entity_type="accounting_expense",
                entity_id=posted_exp.id,
                reference_label=posted_exp.vendor_name,
                status=PostingDecisionStatus.posted,
                journal_id=journal.id,
                entry_number=journal.entry_number,
                reasons=["Posted human-approved expense to general ledger."],
            )
    except (RelayError, ValueError, IntegrityError) as exc:
        err_code = exc.code if isinstance(exc, RelayError) else "EXPENSE_POST_FAILED"
        raw_msg = exc.message if isinstance(exc, RelayError) else str(exc)
        err_msg = _scrub_error_text(raw_msg, settings=settings)
        status = (
            PostingDecisionStatus.skipped_insufficient_role
            if isinstance(exc, ForbiddenError)
            else PostingDecisionStatus.failed
        )
        return MonthlyClosePostingOutcome(
            entity_type="accounting_expense",
            entity_id=expense_id,
            reference_label=ref_label,
            status=status,
            reasons=[err_msg],
            error_code=err_code,
            error_message=err_msg,
        )


async def _post_eligible_items_for_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    auto_post_eligible: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> list[MonthlyClosePostingOutcome]:
    outcomes: list[MonthlyClosePostingOutcome] = []

    entered_in_tx = session.in_transaction()
    try:
        invoices = await list_accounting_invoices_keyset(
            session, organization_id=organization_id, period=period, page_size=200
        )
        expenses = await list_accounting_expenses_keyset(
            session, organization_id=organization_id, period=period, page_size=200
        )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

    for inv in invoices:
        outcomes.append(
            await _post_single_invoice_in_tx(
                session,
                organization_id=organization_id,
                invoice_id=inv.id,
                auto_post_eligible=auto_post_eligible,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                settings=settings,
            )
        )

    for exp in expenses:
        outcomes.append(
            await _post_single_expense_in_tx(
                session,
                organization_id=organization_id,
                expense_id=exp.id,
                auto_post_eligible=auto_post_eligible,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                settings=settings,
            )
        )

    return outcomes


async def _run_reconciliation_step(
    session: AsyncSession,
    *,
    organization_id: UUID,
    request: MonthlyCloseRunRequest,
    operation_bank_accounts: list[BankAccountOut],
    evaluation_bank_accounts: list[BankAccountOut],
    actor_user_id: UUID | None,
    actor_role: str | None,
    settings: Settings | None,
) -> tuple[
    list[MatchRunResult],
    list[BankAccountCloseEvidence],
    list[ReconciliationReportOut],
    ReconciliationReportOut | None,
    list[ReconciliationSessionOut],
    ReconciliationSessionOut | None,
    list[str],
    list[str],
]:
    match_results: list[MatchRunResult] = []
    warnings: list[str] = []
    errors: list[str] = []
    is_staff = actor_user_id is not None and actor_role in (Role.reviewer.value, Role.admin.value)
    operation_account_ids = {acct.id for acct in operation_bank_accounts}

    if request.run_bank_matching:
        if not operation_bank_accounts:
            warnings.append("No active bank accounts configured for bank reconciliation matching.")
        elif not is_staff:
            warnings.append(
                "Skipping bank reconciliation matching: "
                "reviewer or admin actor credentials required."
            )
        else:
            apply_matches = (
                request.apply_exact_bank_matches and request.human_approved_bank_matching
            )
            post_settlement = (
                request.post_settlement_journals and request.human_approved_bank_matching
            )
            for acct in operation_bank_accounts:
                try:
                    async with session.begin():
                        res = await run_deterministic_matching(
                            session,
                            organization_id=organization_id,
                            bank_account_id=acct.id,
                            request=MatchRunRequest(
                                period=request.period,
                                date_tolerance_days=request.date_tolerance_days,
                                auto_apply_exact=apply_matches,
                                post_settlement_journal=post_settlement,
                            ),
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                        )
                    match_results.append(res)
                    warnings.extend(res.warnings)
                except (RelayError, ValueError, IntegrityError) as exc:
                    raw_msg = exc.message if isinstance(exc, RelayError) else str(exc)
                    msg = _scrub_error_text(raw_msg, settings=settings)
                    errors.append(f"Bank matching failed for account {acct.id}: {msg}")

    # Refresh period GL activity after settlement/matching so bank evidence is exact
    entered_in_tx = session.in_transaction()
    try:
        counts = await fetch_period_close_blocker_counts(
            session, organization_id=organization_id, period=request.period
        )
        gl_accts_with_activity: set[UUID] = set(counts["gl_account_ids_with_period_activity"])
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

    evidences: list[BankAccountCloseEvidence] = []
    all_reports: list[ReconciliationReportOut] = []
    completed_sessions: list[ReconciliationSessionOut] = []
    primary_report: ReconciliationReportOut | None = None

    # Evaluate EVERY active bank account in the organization for close readiness even when
    # `request.bank_account_id` narrows the operational matching/completion target.
    for acct in evaluation_bank_accounts:
        entered_in_tx = session.in_transaction()
        try:
            period_txns = await list_bank_transactions_keyset(
                session,
                organization_id=organization_id,
                bank_account_id=acct.id,
                period=request.period,
                page_size=200,
            )
            sessions = await list_reconciliation_sessions(
                session,
                organization_id=organization_id,
                bank_account_id=acct.id,
                period=request.period,
            )
            if request.reconciliation_session_id is not None and not any(
                s.id == request.reconciliation_session_id for s in sessions
            ):
                explicit_sess = await get_reconciliation_session(
                    session,
                    organization_id=organization_id,
                    session_id=request.reconciliation_session_id,
                )
                if explicit_sess is not None and explicit_sess.bank_account_id == acct.id:
                    sessions = [explicit_sess, *sessions]

            acct_reports: list[ReconciliationReportOut] = []
            for sess in sessions:
                rep = await compute_reconciliation_report(
                    session, organization_id=organization_id, session_id=sess.id
                )
                acct_reports.append(rep)
        finally:
            await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

        if (
            request.complete_reconciliation_if_ready
            and acct_reports
            and acct.id in operation_account_ids
        ):
            if not is_staff:
                warnings.append(
                    "Cannot complete reconciliation session: "
                    "reviewer or admin credentials required."
                )
            else:
                updated_sessions: list[ReconciliationSessionOut] = []
                updated_reports: list[ReconciliationReportOut] = []
                for idx, rep in enumerate(acct_reports):
                    if (
                        rep.ready_to_complete
                        and rep.session.status != ReconciliationSessionStatus.completed
                    ):
                        assert actor_user_id is not None and actor_role is not None
                        try:
                            async with session.begin():
                                comp_sess = await complete_reconciliation(
                                    session,
                                    organization_id=organization_id,
                                    session_id=rep.session.id,
                                    actor_user_id=actor_user_id,
                                    actor_role=actor_role,
                                )
                            completed_sessions.append(comp_sess)
                            updated_sessions.append(comp_sess)
                            entered_in_tx = session.in_transaction()
                            try:
                                refreshed_rep = await compute_reconciliation_report(
                                    session,
                                    organization_id=organization_id,
                                    session_id=rep.session.id,
                                )
                            finally:
                                await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)
                            updated_reports.append(refreshed_rep)
                        except (RelayError, ValueError, IntegrityError) as exc:
                            raw_msg = exc.message if isinstance(exc, RelayError) else str(exc)
                            msg = _scrub_error_text(raw_msg, settings=settings)
                            errors.append(
                                f"Reconciliation completion failed for session "
                                f"{rep.session.id}: {msg}"
                            )
                            updated_sessions.append(sessions[idx])
                            updated_reports.append(rep)
                    else:
                        updated_sessions.append(sessions[idx])
                        updated_reports.append(rep)
                sessions = updated_sessions
                acct_reports = updated_reports

        for rep in acct_reports:
            all_reports.append(rep)
            if (
                request.reconciliation_session_id is not None
                and rep.session.id == request.reconciliation_session_id
            ):
                primary_report = rep

        exception_txns = sum(
            1 for t in period_txns if t.match_status not in _RECONCILED_TXN_STATUSES
        )
        evidences.append(
            BankAccountCloseEvidence(
                bank_account_id=acct.id,
                account_name=acct.account_name,
                currency=acct.currency,
                has_period_gl_activity=acct.gl_account_id in gl_accts_with_activity,
                period_transaction_count=len(period_txns),
                unreconciled_or_exception_txn_count=exception_txns,
                sessions=sessions,
                reports=acct_reports,
            )
        )

    if primary_report is None and all_reports:
        primary_report = all_reports[0]
    primary_completed = completed_sessions[0] if completed_sessions else None

    return (
        match_results,
        evidences,
        all_reports,
        primary_report,
        completed_sessions,
        primary_completed,
        warnings,
        errors,
    )


async def run_monthly_close(
    session: AsyncSession,
    *,
    organization_id: UUID,
    request: MonthlyCloseRunRequest,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
    extractor_version: str = "bookkeeping_v1",
    storage_client: SupabaseStorageClient | None = None,
    extractor: DocumentExtractor | None = None,
    settings: Settings | None = None,
) -> MonthlyCloseRunResult:
    """Orchestrate Bookkeeping monthly close cleanly across Phases 2, 3, and 4."""
    if session.in_transaction():
        raise DocumentTransactionError(
            "run_monthly_close manages its own extraction and posting transactions; "
            "pass a clean AsyncSession with no active transaction."
        )

    warnings: list[str] = []
    operational_errors: list[str] = []

    try:
        entered_in_tx = session.in_transaction()
        try:
            docs, active_bank_accounts = await _preflight_monthly_close(
                session,
                organization_id=organization_id,
                request=request,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                settings=settings,
            )
        finally:
            await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

        document_outcomes: list[MonthlyCloseDocumentOutcome] = []
        imported_bank_acct_ids: list[UUID] = []

        for doc in docs:
            doc_idem_key = (
                f"{request.idempotency_key}:{doc.id}" if request.idempotency_key else None
            )
            try:
                ext_result = await analyze_and_persist_document(
                    session,
                    organization_id=organization_id,
                    document_id=doc.id,
                    extractor_version=extractor_version,
                    force_reprocess=request.force_reprocess_extractions,
                    idempotency_key=doc_idem_key,
                    storage_client=storage_client,
                    extractor=extractor,
                    settings=settings,
                )
            except (
                RelayError,
                ValidationError,
                ValueError,
                RuntimeError,
                OSError,
                TimeoutError,
            ) as exc:
                err_code = exc.code if isinstance(exc, RelayError) else "EXTRACTION_EXECUTION_ERROR"
                raw_msg = exc.message if isinstance(exc, RelayError) else str(exc)
                err_msg = _scrub_error_text(raw_msg, settings=settings)
                document_outcomes.append(
                    MonthlyCloseDocumentOutcome(
                        document_id=doc.id,
                        disposition=MonthlyCloseDocumentDisposition.extraction_failed,
                        error_code=err_code,
                        error_message=err_msg,
                    )
                )
                continue

            outcome, imported_acct_id, period_warn = await _stage_extraction_result(
                session,
                organization_id=organization_id,
                document=doc,
                ext_result=ext_result,
                target_period=request.period,
                active_bank_accounts=active_bank_accounts,
                requested_bank_account_id=request.bank_account_id,
                force_reprocess=request.force_reprocess_extractions,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                settings=settings,
            )
            document_outcomes.append(outcome)
            if imported_acct_id is not None and imported_acct_id not in imported_bank_acct_ids:
                imported_bank_acct_ids.append(imported_acct_id)
            if period_warn is not None:
                warnings.append(period_warn)

        posting_outcomes = await _post_eligible_items_for_period(
            session,
            organization_id=organization_id,
            period=request.period,
            auto_post_eligible=request.auto_post_eligible,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            settings=settings,
        )

        acct_by_id = {a.id: a for a in active_bank_accounts}
        if request.bank_account_id is not None:
            operation_bank_accounts = (
                [acct_by_id[request.bank_account_id]]
                if request.bank_account_id in acct_by_id
                else []
            )
        else:
            seen_op: set[UUID] = set()
            operation_bank_accounts = []
            for acct_id in [*imported_bank_acct_ids, *(a.id for a in active_bank_accounts)]:
                if acct_id not in seen_op and acct_id in acct_by_id:
                    seen_op.add(acct_id)
                    operation_bank_accounts.append(acct_by_id[acct_id])

        seen_eval: set[UUID] = set()
        evaluation_bank_accounts: list[BankAccountOut] = []
        for acct in [
            *operation_bank_accounts,
            *(acct_by_id[aid] for aid in imported_bank_acct_ids if aid in acct_by_id),
            *active_bank_accounts,
        ]:
            if acct.id not in seen_eval:
                seen_eval.add(acct.id)
                evaluation_bank_accounts.append(acct)

        (
            match_results,
            bank_evidences,
            reconciliation_reports,
            reconciliation_report,
            completed_sessions,
            completed_session,
            recon_warnings,
            recon_errors,
        ) = await _run_reconciliation_step(
            session,
            organization_id=organization_id,
            request=request,
            operation_bank_accounts=operation_bank_accounts,
            evaluation_bank_accounts=evaluation_bank_accounts,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            settings=settings,
        )
        warnings.extend(recon_warnings)
        operational_errors.extend(recon_errors)

        snap = await _gather_period_close_snapshot(
            session,
            organization_id=organization_id,
            period=request.period,
            primary_currency=request.currency,
        )
        if snap["future_review_count"] > 0:
            warnings.append(
                f"Deferred {snap['future_review_count']} pending future-period review item(s) "
                f"beyond target period '{request.period}'."
            )
        deferred_other_period_count = sum(
            1
            for doc in document_outcomes
            if doc.disposition == MonthlyCloseDocumentDisposition.deferred_other_period
        )

        blockers = snap["blocker_counts"]
        outcome_status, ready_for_period_close, blocking_reasons = evaluate_monthly_close_outcome(
            target_period=request.period,
            document_outcomes=document_outcomes,
            posting_outcomes=posting_outcomes,
            match_results=match_results,
            bank_account_evidences=bank_evidences,
            period_status=snap["period_status"],
            trial_balances_by_currency=snap["trial_balances_by_currency"],
            pending_period_review_count=snap["pending_review_count"],
            failed_documents_count=blockers["failed_documents_count"],
            failed_extractions_count=blockers["failed_extractions_count"],
            uploaded_or_processing_documents_count=blockers[
                "uploaded_or_processing_documents_count"
            ],
            unposted_journals_count=blockers["unposted_journals_count"],
            operational_errors=operational_errors,
        )

        return MonthlyCloseRunResult(
            organization_id=organization_id,
            period=request.period,
            shared_task_executed=False,
            verifier_checked=False,
            outcome_status=outcome_status,
            ready_for_period_close=ready_for_period_close,
            document_outcomes=document_outcomes,
            posting_outcomes=posting_outcomes,
            match_results=match_results,
            reconciliation_report=reconciliation_report,
            reconciliation_reports=reconciliation_reports,
            completed_reconciliation_session=completed_session,
            completed_reconciliation_sessions=completed_sessions,
            period_status=snap["period_status"],
            trial_balance=snap["primary_tb"],
            trial_balances_by_currency=snap["trial_balances_by_currency"],
            pending_review_count=snap["pending_review_count"],
            deferred_other_period_documents_count=deferred_other_period_count,
            failed_documents_count=blockers["failed_documents_count"],
            unposted_journals_count=blockers["unposted_journals_count"],
            blocking_reasons=[
                _scrub_error_text(reason, settings=settings) for reason in blocking_reasons
            ],
            warnings=list(dict.fromkeys(_scrub_error_text(w, settings=settings) for w in warnings)),
        )
    except (RelayError, DocumentTransactionError):
        raise
    except Exception as exc:
        safe_msg = _scrub_error_text(str(exc), settings=settings)
        raise ServiceUnavailableError(
            f"Monthly close orchestration encountered an unexpected error: {safe_msg}"
        ) from None
