"""Typed Pydantic v2 input/output contracts for registered Bookkeeping tools (CR-010).

Security invariant: every tool input uses `ConfigDict(extra="forbid")` and excludes
`organization_id`, `actor_user_id`, `actor_role`, `human_approved`, and `approved_by`;
identity, tenant scope, and approval status come exclusively from trusted ExecutionContext
and persisted database approval records.
"""

from __future__ import annotations

from datetime import date as date_type
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.accounting import (
    AccountingInvoiceOut,
    AccountingInvoiceWorkflowStatus,
    AccountingPartyOut,
    AccountOut,
    AccountType,
    BookkeepingReviewItemOut,
    BookkeepingReviewStatus,
    CurrencyCode,
    ExpenseClassification,
    ExpenseOut,
    ExpenseWorkflowStatus,
    FinancialPeriodOut,
    GeneralLedgerOut,
    InvoiceDocumentKind,
    PartyType,
    TrialBalanceOut,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    DocumentExtractionOut,
    DocumentIntelligenceResult,
)
from backend.schemas.bookkeeping_workflow import (
    MonthlyClosePeriodSummary,
    MonthlyCloseRunResult,
)
from backend.schemas.reconciliation import (
    BankAccountOut,
    BankAdjustmentApproveResult,
    BankMatchLinkOut,
    BankTransactionMatchStatus,
    BankTransactionOut,
    MatchRunResult,
    ReconciliationSessionOut,
)
from backend.schemas.shared.primitives import Money, Period

# ---------------------------------------------------------------------------
# Document Intelligence Tools
# ---------------------------------------------------------------------------


class BookkeepingExtractDocumentToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    extractor_version: str = Field(default="bookkeeping_v1", min_length=1, max_length=64)
    force_reprocess: bool = False
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class BookkeepingGetDocumentExtractionsToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class BookkeepingGetDocumentExtractionsToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    extractions: list[DocumentExtractionOut] = Field(default_factory=list)
    validation_summary: list[str] = Field(default_factory=list)


class BookkeepingPrepareInvoiceToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extraction_id: UUID
    party_id: UUID | None = None
    document_kind: InvoiceDocumentKind = InvoiceDocumentKind.invoice
    related_invoice_id: UUID | None = None
    due_date: date_type | None = None
    allow_duplicate_for_review: bool = True
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class BookkeepingPrepareExpenseToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extraction_id: UUID
    expense_account_id: UUID | None = None
    payment_account_id: UUID | None = None
    expense_classification: ExpenseClassification | None = None
    category_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    notes: str | None = Field(default=None, max_length=500)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class BookkeepingCorrectExtractionToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extraction_id: UUID
    doc_type: BookkeepingDocType | None = None
    vendor_name: str | None = Field(default=None, max_length=200)
    customer_name: str | None = Field(default=None, max_length=200)
    party_name: str | None = Field(default=None, max_length=200)
    supplier_gstin: str | None = Field(default=None, max_length=32)
    buyer_gstin: str | None = Field(default=None, max_length=32)
    party_gstin: str | None = Field(default=None, max_length=32)
    invoice_number: str | None = Field(default=None, max_length=100)
    invoice_date: date_type | None = None
    due_date: date_type | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    place_of_supply: str | None = Field(default=None, min_length=2, max_length=2)
    taxable_amount: Money | None = None
    cgst_amount: Money | None = None
    sgst_amount: Money | None = None
    igst_amount: Money | None = None
    total_amount: Money | None = None
    line_items: list[dict[str, Any]] | None = None
    bank_account_number_last4: str | None = Field(default=None, min_length=4, max_length=4)
    bank_name: str | None = Field(default=None, max_length=120)
    statement_period_start: date_type | None = None
    statement_period_end: date_type | None = None
    statement_opening_balance: Money | None = None
    statement_closing_balance: Money | None = None
    bank_transactions: list[dict[str, Any]] | None = None
    reason: str = Field(min_length=3, max_length=500)
    review_item_id: UUID | None = None


# ---------------------------------------------------------------------------
# Accounting Read, Validation & Posting Tools
# ---------------------------------------------------------------------------


class BookkeepingListAccountsToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_type: AccountType | None = None
    active_only: bool = True


class BookkeepingListAccountsToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accounts: list[AccountOut] = Field(default_factory=list)


class BookkeepingListPartiesToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    party_type: PartyType | None = None
    active_only: bool = True


class BookkeepingListPartiesToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parties: list[AccountingPartyOut] = Field(default_factory=list)


class BookkeepingListPeriodsToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BookkeepingListPeriodsToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    periods: list[FinancialPeriodOut] = Field(default_factory=list)


class BookkeepingValidateDraftToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: UUID


class BookkeepingListInvoicesToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period | None = None
    workflow_status: AccountingInvoiceWorkflowStatus | None = None
    currency: CurrencyCode | None = None
    limit: int = Field(default=100, ge=1, le=200)
    offset: int = Field(default=0, ge=0)


class BookkeepingListInvoicesToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AccountingInvoiceOut] = Field(default_factory=list)
    total: int = Field(ge=0)


class BookkeepingListExpensesToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period | None = None
    workflow_status: ExpenseWorkflowStatus | None = None
    limit: int = Field(default=100, ge=1, le=200)
    offset: int = Field(default=0, ge=0)


class BookkeepingListExpensesToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ExpenseOut] = Field(default_factory=list)
    total: int = Field(ge=0)


class BookkeepingDraftValidationStatusOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_type: Literal["accounting_invoice", "accounting_expense"]
    entity_id: UUID
    workflow_status: str
    validation_status: str
    eligible_to_post: bool
    pending_review_count: int = Field(ge=0)
    blocking_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class BookkeepingPostInvoiceToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: UUID
    revenue_or_expense_account_id: UUID | None = None
    receivable_or_payable_account_id: UUID | None = None
    gst_account_id: UUID | None = None
    rounding_account_id: UUID | None = None
    memo: str | None = Field(default=None, max_length=500)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class BookkeepingPostExpenseToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expense_id: UUID
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class BookkeepingGetGeneralLedgerToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: CurrencyCode = "INR"
    account_id: UUID | None = None
    period: Period | None = None
    date_from: date_type | None = None
    date_to: date_type | None = None
    party_id: UUID | None = None
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class BookkeepingGetTrialBalanceToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: CurrencyCode = "INR"
    period: Period | None = None
    as_of_date: date_type | None = None
    include_zero_balance: bool = False


# ---------------------------------------------------------------------------
# Bank Reconciliation Tools
# ---------------------------------------------------------------------------


class BookkeepingListBankReconciliationToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_account_id: UUID | None = None
    period: Period | None = None
    match_status: BankTransactionMatchStatus | None = None
    limit: int = Field(default=200, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class BookkeepingListBankReconciliationToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_accounts: list[BankAccountOut] = Field(default_factory=list)
    transactions: list[BankTransactionOut] = Field(default_factory=list)
    transactions_total: int = Field(ge=0)
    sessions: list[ReconciliationSessionOut] = Field(default_factory=list)


class BookkeepingSuggestBankMatchesToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_account_id: UUID
    period: Period | None = None
    date_tolerance_days: int = Field(default=14, ge=0, le=60)


class BookkeepingApplyManualMatchToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_transaction_id: UUID
    target_type: Literal["invoice", "expense", "journal_entry"]
    target_id: UUID
    allocated_amount: Money | None = None
    allow_partial: bool = False
    post_settlement_journal: bool = False
    review_item_id: UUID | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class BookkeepingApplyManualMatchToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_transaction: BankTransactionOut
    match_link: BankMatchLinkOut


class BookkeepingApplyApprovedBankMatchesToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_account_id: UUID
    period: Period | None = None
    date_tolerance_days: int = Field(default=14, ge=0, le=60)
    post_settlement_journal: bool = True
    review_item_id: UUID
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class BookkeepingApproveAdjustmentToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_transaction_id: UUID
    offset_account_id: UUID | None = None
    memo: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=500)
    review_item_id: UUID
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


# ---------------------------------------------------------------------------
# Reviews & Monthly-Close Tools
# ---------------------------------------------------------------------------


class BookkeepingListReviewsToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: BookkeepingReviewStatus | None = BookkeepingReviewStatus.pending
    entity_type: str | None = None
    entity_id: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class BookkeepingListReviewsToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[BookkeepingReviewItemOut] = Field(default_factory=list)
    total: int = Field(ge=0)


class BookkeepingGetCloseStatusToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period
    currency: CurrencyCode = "INR"


class BookkeepingRunMonthlyCloseToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period
    document_ids: list[UUID] = Field(default_factory=list)
    bank_account_id: UUID | None = None
    reconciliation_session_id: UUID | None = None
    currency: CurrencyCode = "INR"
    auto_post_eligible: bool = False
    run_bank_matching: bool = True
    complete_reconciliation_if_ready: bool = False
    date_tolerance_days: int = Field(default=14, ge=0, le=60)
    force_reprocess_extractions: bool = False
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


__all__ = [
    "BankAdjustmentApproveResult",
    "BookkeepingApplyApprovedBankMatchesToolInput",
    "BookkeepingApplyManualMatchToolInput",
    "BookkeepingApplyManualMatchToolOutput",
    "BookkeepingApproveAdjustmentToolInput",
    "BookkeepingCorrectExtractionToolInput",
    "BookkeepingDraftValidationStatusOutput",
    "BookkeepingExtractDocumentToolInput",
    "BookkeepingGetCloseStatusToolInput",
    "BookkeepingGetDocumentExtractionsToolInput",
    "BookkeepingGetDocumentExtractionsToolOutput",
    "BookkeepingGetGeneralLedgerToolInput",
    "BookkeepingGetTrialBalanceToolInput",
    "BookkeepingListAccountsToolInput",
    "BookkeepingListAccountsToolOutput",
    "BookkeepingListBankReconciliationToolInput",
    "BookkeepingListBankReconciliationToolOutput",
    "BookkeepingListExpensesToolInput",
    "BookkeepingListExpensesToolOutput",
    "BookkeepingListInvoicesToolInput",
    "BookkeepingListInvoicesToolOutput",
    "BookkeepingListPartiesToolInput",
    "BookkeepingListPartiesToolOutput",
    "BookkeepingListPeriodsToolInput",
    "BookkeepingListPeriodsToolOutput",
    "BookkeepingListReviewsToolInput",
    "BookkeepingListReviewsToolOutput",
    "BookkeepingPostExpenseToolInput",
    "BookkeepingPostInvoiceToolInput",
    "BookkeepingPrepareExpenseToolInput",
    "BookkeepingPrepareInvoiceToolInput",
    "BookkeepingRunMonthlyCloseToolInput",
    "BookkeepingSuggestBankMatchesToolInput",
    "BookkeepingValidateDraftToolInput",
    "DocumentIntelligenceResult",
    "GeneralLedgerOut",
    "MatchRunResult",
    "MonthlyClosePeriodSummary",
    "MonthlyCloseRunResult",
    "TrialBalanceOut",
]
