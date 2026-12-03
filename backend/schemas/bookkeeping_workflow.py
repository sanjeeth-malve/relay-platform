"""Framework-independent Pydantic contracts for Bookkeeping Phase 5 orchestration and tools.

Authentication & Execution Boundary Status (see CR-010):
- Lower-level bookkeeping functions validate caller-supplied `(actor_user_id, actor_role)`
  against active rows in `user_profiles` (`verify_active_actor_profile`), preventing
  inactive/unknown/mismatched DB role usage in standalone service calls. That DB check is
  NOT cryptographic token verification and relies on the API dependency or Lead runtime
  to authenticate callers.
- Direct domain service helpers (`create_invoice_from_extraction`,
  `create_expense_from_extraction`, `post_accounting_invoice`, `post_accounting_expense`,
  `reverse_posted_journal`, `post_draft_journal`, `post_party_opening_balance`) allow
  internal callers (`actor_role=None`/`system`) and are **trusted-caller only** until
  wrapped by `CR-010` ExecutionContext tool adapters.
- Consequential tool entrypoints (`tool_*`, `apply_manual_match`,
  `run_deterministic_matching`, `complete_reconciliation`, `reopen_reconciliation`) enforce
  strict active staff profile checks (`allow_none=False, allow_system=False`). Once `CR-010`
  is approved, the shared Tool Executor adapter must inject authenticated context directly:
  - `ExecutionContext.user_id -> actor_user_id`
  - `ExecutionContext.role -> actor_role`
  - `ExecutionContext.organization_id -> organization_id`
  - `ExecutionContext.human_approved -> human_approved_bank_matching` / approval gate
"""

from __future__ import annotations

from datetime import date as date_type
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.accounting import (
    AccountingInvoiceOut,
    CurrencyCode,
    ExpenseClassification,
    ExpenseOut,
    InvoiceDocumentKind,
    JournalEntryOut,
    PeriodStatus,
    TrialBalanceOut,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    ExtractionStatus,
    ExtractionValidationStatus,
)
from backend.schemas.reconciliation import (
    MatchRunResult,
    ReconciliationReportOut,
    ReconciliationSessionOut,
)
from backend.schemas.shared.agents import AgentResult
from backend.schemas.shared.enums import AgentResultStatus
from backend.schemas.shared.primitives import Period

PENDING_PLATFORM_DEPENDENCIES: tuple[str, ...] = (
    "shared_migration_2_tasks_and_audit_tables",
    "lead_tool_executor_and_agent_runtime",
    "lead_supervisor_and_verifier_agents",
    "lead_polling_worker_and_task_sse_routes",
)


class ToolContractRiskLevel(StrEnum):
    """Declared risk level matching the frozen ToolSpec architecture."""

    read = "read"
    write = "write"
    consequential = "consequential"


class BookkeepingToolContractDescriptor(BaseModel):
    """Static metadata describing a tool-ready Bookkeeping service entrypoint."""

    name: str
    risk_level: ToolContractRiskLevel
    requires_human_approval: bool
    input_schema: str
    output_schema: str
    description: str


# ---------------------------------------------------------------------------
# Tool-Ready Input / Output Contracts (for future thin ToolSpec adapters)
# ---------------------------------------------------------------------------


class ExtractBookkeepingDocumentInput(BaseModel):
    organization_id: UUID
    document_id: UUID
    extractor_version: str = Field(default="bookkeeping_v1", min_length=1, max_length=64)
    force_reprocess: bool = False
    task_id: UUID | None = None
    agent_run_id: UUID | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    actor_user_id: UUID | None = None
    actor_role: str | None = None


class PrepareInvoiceFromExtractionInput(BaseModel):
    organization_id: UUID
    extraction_id: UUID
    party_id: UUID | None = None
    document_kind: InvoiceDocumentKind = InvoiceDocumentKind.invoice
    related_invoice_id: UUID | None = None
    due_date: date_type | None = None
    allow_duplicate_for_review: bool = True
    actor_user_id: UUID | None = None
    actor_role: str | None = None


class PrepareInvoiceFromExtractionOutput(BaseModel):
    invoice: AccountingInvoiceOut
    reused_existing: bool = False


class PrepareExpenseFromExtractionInput(BaseModel):
    organization_id: UUID
    extraction_id: UUID
    expense_account_id: UUID | None = None
    payment_account_id: UUID | None = None
    expense_classification: ExpenseClassification | None = None
    category_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    notes: str | None = Field(default=None, max_length=500)
    actor_user_id: UUID | None = None
    actor_role: str | None = None


class PrepareExpenseFromExtractionOutput(BaseModel):
    expense: ExpenseOut
    reused_existing: bool = False


class PostApprovedInvoiceInput(BaseModel):
    organization_id: UUID
    invoice_id: UUID
    revenue_or_expense_account_id: UUID | None = None
    receivable_or_payable_account_id: UUID | None = None
    gst_account_id: UUID | None = None
    rounding_account_id: UUID | None = None
    memo: str | None = Field(default=None, max_length=500)
    actor_user_id: UUID
    actor_role: str


class PostApprovedInvoiceOutput(BaseModel):
    invoice: AccountingInvoiceOut
    journal_entry: JournalEntryOut | None = None
    already_posted: bool = False


class PostApprovedExpenseInput(BaseModel):
    organization_id: UUID
    expense_id: UUID
    actor_user_id: UUID
    actor_role: str


class PostApprovedExpenseOutput(BaseModel):
    expense: ExpenseOut
    journal_entry: JournalEntryOut | None = None
    already_posted: bool = False


class ImportBankStatementExtractionInput(BaseModel):
    organization_id: UUID
    bank_account_id: UUID
    extraction_id: UUID
    actor_user_id: UUID | None = None
    actor_role: str | None = None


class SuggestBankReconciliationMatchesInput(BaseModel):
    """Suggestion-only deterministic matching input (never applies matches or GL postings)."""

    organization_id: UUID
    bank_account_id: UUID
    period: Period | None = None
    date_tolerance_days: int = Field(default=14, ge=0, le=60)
    actor_user_id: UUID | None = None
    actor_role: str | None = None


class ApplyBankReconciliationMatchesInput(BaseModel):
    """Consequential exact-match application requiring staff auth and human approval."""

    organization_id: UUID
    bank_account_id: UUID
    period: Period | None = None
    date_tolerance_days: int = Field(default=14, ge=0, le=60)
    post_settlement_journal: bool = False
    human_approved: bool = False
    approved_by: UUID | None = None
    actor_user_id: UUID | None = None
    actor_role: str | None = None


class RunBankReconciliationMatchingInput(BaseModel):
    """Combined matching input defaulting safely to suggestions unless explicitly approved."""

    organization_id: UUID
    bank_account_id: UUID
    period: Period | None = None
    date_tolerance_days: int = Field(default=14, ge=0, le=60)
    auto_apply_exact: bool = False
    post_settlement_journal: bool = False
    human_approved: bool = False
    approved_by: UUID | None = None
    actor_user_id: UUID | None = None
    actor_role: str | None = None


class ProposeBankAdjustmentToolInput(BaseModel):
    organization_id: UUID
    bank_transaction_id: UUID
    offset_account_id: UUID | None = None
    memo: str | None = Field(default=None, max_length=500)
    actor_user_id: UUID | None = None
    actor_role: str | None = None


class ProposeBankAdjustmentToolOutput(BaseModel):
    review_item_id: UUID


class ApproveBankAdjustmentToolInput(BaseModel):
    organization_id: UUID
    bank_transaction_id: UUID
    offset_account_id: UUID | None = None
    memo: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=500)
    actor_user_id: UUID
    actor_role: str


class GetPeriodCloseStatusInput(BaseModel):
    organization_id: UUID
    period: Period
    currency: CurrencyCode = "INR"


class MonthlyClosePeriodSummary(BaseModel):
    organization_id: UUID
    period: Period
    period_status: PeriodStatus
    trial_balance: TrialBalanceOut
    trial_balances_by_currency: dict[str, TrialBalanceOut] = Field(default_factory=dict)
    pending_review_count: int = Field(ge=0)
    deferred_other_period_documents_count: int = Field(default=0, ge=0)
    failed_documents_count: int = Field(default=0, ge=0)
    failed_extractions_count: int = Field(default=0, ge=0)
    unposted_journals_count: int = Field(default=0, ge=0)


class DocumentExtractRequest(BaseModel):
    """Authenticated HTTP request payload for triggering Phase 2 extraction."""

    model_config = ConfigDict(extra="forbid")

    extractor_version: str = Field(default="bookkeeping_v1", min_length=1, max_length=64)
    force_reprocess: bool = False
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class MonthlyCloseApiRunRequest(BaseModel):
    """Authenticated HTTP request payload for domain monthly close.

    Excludes caller-supplied identity fields and consequential bank-matching
    approval booleans so HTTP callers cannot bypass review-queue approvals.
    """

    model_config = ConfigDict(extra="forbid")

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


BOOKKEEPING_TOOL_CONTRACTS: dict[str, BookkeepingToolContractDescriptor] = {
    "bookkeeping.extract_document": BookkeepingToolContractDescriptor(
        name="bookkeeping.extract_document",
        risk_level=ToolContractRiskLevel.write,
        requires_human_approval=False,
        input_schema="ExtractBookkeepingDocumentInput",
        output_schema="DocumentIntelligenceResult",
        description=(
            "Classify and extract structured fields from an uploaded document with lease fencing."
        ),
    ),
    "bookkeeping.prepare_invoice_from_extraction": BookkeepingToolContractDescriptor(
        name="bookkeeping.prepare_invoice_from_extraction",
        risk_level=ToolContractRiskLevel.write,
        requires_human_approval=False,
        input_schema="PrepareInvoiceFromExtractionInput",
        output_schema="PrepareInvoiceFromExtractionOutput",
        description=(
            "Idempotently stage a draft/needs_review accounting invoice from an extraction."
        ),
    ),
    "bookkeeping.prepare_expense_from_extraction": BookkeepingToolContractDescriptor(
        name="bookkeeping.prepare_expense_from_extraction",
        risk_level=ToolContractRiskLevel.write,
        requires_human_approval=False,
        input_schema="PrepareExpenseFromExtractionInput",
        output_schema="PrepareExpenseFromExtractionOutput",
        description=(
            "Idempotently stage a draft/needs_review accounting expense from a receipt extraction."
        ),
    ),
    "bookkeeping.post_approved_invoice": BookkeepingToolContractDescriptor(
        name="bookkeeping.post_approved_invoice",
        risk_level=ToolContractRiskLevel.consequential,
        requires_human_approval=True,
        input_schema="PostApprovedInvoiceInput",
        output_schema="PostApprovedInvoiceOutput",
        description=(
            "Post a human-approved valid accounting invoice to the double-entry general ledger."
        ),
    ),
    "bookkeeping.post_approved_expense": BookkeepingToolContractDescriptor(
        name="bookkeeping.post_approved_expense",
        risk_level=ToolContractRiskLevel.consequential,
        requires_human_approval=True,
        input_schema="PostApprovedExpenseInput",
        output_schema="PostApprovedExpenseOutput",
        description="Post a human-approved business expense to the double-entry general ledger.",
    ),
    "bookkeeping.import_bank_statement_extraction": BookkeepingToolContractDescriptor(
        name="bookkeeping.import_bank_statement_extraction",
        risk_level=ToolContractRiskLevel.write,
        requires_human_approval=False,
        input_schema="ImportBankStatementExtractionInput",
        output_schema="BankStatementImportResult",
        description="Idempotently normalize and import bank statement rows from a PDF extraction.",
    ),
    "bookkeeping.suggest_bank_matches": BookkeepingToolContractDescriptor(
        name="bookkeeping.suggest_bank_matches",
        risk_level=ToolContractRiskLevel.write,
        requires_human_approval=False,
        input_schema="SuggestBankReconciliationMatchesInput",
        output_schema="MatchRunResult",
        description=(
            "Run deterministic bank matching in suggestion-only mode and record exception reviews."
        ),
    ),
    "bookkeeping.apply_bank_matches": BookkeepingToolContractDescriptor(
        name="bookkeeping.apply_bank_matches",
        risk_level=ToolContractRiskLevel.consequential,
        requires_human_approval=True,
        input_schema="ApplyBankReconciliationMatchesInput",
        output_schema="MatchRunResult",
        description=(
            "Apply human-approved exact bank matches and optionally post settlement GL journals."
        ),
    ),
    "bookkeeping.run_bank_matching": BookkeepingToolContractDescriptor(
        name="bookkeeping.run_bank_matching",
        risk_level=ToolContractRiskLevel.consequential,
        requires_human_approval=True,
        input_schema="RunBankReconciliationMatchingInput",
        output_schema="MatchRunResult",
        description=(
            "Run bank matching (suggestions by default; human approval required for auto-apply "
            "or settlement journal posting)."
        ),
    ),
    "bookkeeping.propose_bank_adjustment": BookkeepingToolContractDescriptor(
        name="bookkeeping.propose_bank_adjustment",
        risk_level=ToolContractRiskLevel.write,
        requires_human_approval=False,
        input_schema="ProposeBankAdjustmentToolInput",
        output_schema="ProposeBankAdjustmentToolOutput",
        description="Create a review item proposing a bank-only GL adjustment without posting.",
    ),
    "bookkeeping.approve_bank_adjustment": BookkeepingToolContractDescriptor(
        name="bookkeeping.approve_bank_adjustment",
        risk_level=ToolContractRiskLevel.consequential,
        requires_human_approval=True,
        input_schema="ApproveBankAdjustmentToolInput",
        output_schema="BankAdjustmentApproveResult",
        description="Post a human-approved bank-only GL adjustment via the double-entry engine.",
    ),
    "bookkeeping.get_period_close_status": BookkeepingToolContractDescriptor(
        name="bookkeeping.get_period_close_status",
        risk_level=ToolContractRiskLevel.read,
        requires_human_approval=False,
        input_schema="GetPeriodCloseStatusInput",
        output_schema="MonthlyClosePeriodSummary",
        description="Read verified period status, trial balances, and pending review counts.",
    ),
}


# ---------------------------------------------------------------------------
# Monthly-Close Domain Orchestration Contracts
# ---------------------------------------------------------------------------


class MonthlyCloseDocumentDisposition(StrEnum):
    staged_invoice = "staged_invoice"
    staged_expense = "staged_expense"
    imported_bank_statement = "imported_bank_statement"
    skipped_other = "skipped_other"
    deferred_other_period = "deferred_other_period"
    needs_review = "needs_review"
    duplicate_flagged = "duplicate_flagged"
    missing_information = "missing_information"
    extraction_failed = "extraction_failed"
    in_progress = "in_progress"
    error = "error"


class PostingDecisionStatus(StrEnum):
    posted = "posted"
    already_posted = "already_posted"
    skipped_requires_approval = "skipped_requires_approval"
    skipped_ineligible = "skipped_ineligible"
    skipped_not_requested = "skipped_not_requested"
    skipped_insufficient_role = "skipped_insufficient_role"
    failed = "failed"


class MonthlyCloseOutcomeStatus(StrEnum):
    ready_to_close = "ready_to_close"
    needs_review = "needs_review"
    blocked = "blocked"
    failed = "failed"


class MonthlyCloseDocumentOutcome(BaseModel):
    document_id: UUID
    extraction_id: UUID | None = None
    doc_type: BookkeepingDocType | None = None
    extraction_status: ExtractionStatus | None = None
    validation_status: ExtractionValidationStatus | None = None
    reused_cached_extraction: bool = False
    disposition: MonthlyCloseDocumentDisposition
    target_entity_type: str | None = None
    target_entity_id: UUID | None = None
    reused_existing_target: bool = False
    review_item_id: UUID | None = None
    reasons: list[str] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None


class MonthlyClosePostingOutcome(BaseModel):
    entity_type: Literal["accounting_invoice", "accounting_expense"]
    entity_id: UUID
    reference_label: str
    status: PostingDecisionStatus
    journal_id: UUID | None = None
    entry_number: str | None = None
    reasons: list[str] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None


class MonthlyCloseRunRequest(BaseModel):
    """Input configuration for framework-independent monthly-close domain orchestration."""

    period: Period
    document_ids: list[UUID] = Field(default_factory=list)
    bank_account_id: UUID | None = None
    reconciliation_session_id: UUID | None = None
    currency: CurrencyCode = "INR"
    auto_post_eligible: bool = False
    run_bank_matching: bool = True
    apply_exact_bank_matches: bool = False
    post_settlement_journals: bool = False
    human_approved_bank_matching: bool = False
    bank_matching_approved_by: UUID | None = None
    complete_reconciliation_if_ready: bool = False
    date_tolerance_days: int = Field(default=14, ge=0, le=60)
    force_reprocess_extractions: bool = False
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class MonthlyCloseRunResult(BaseModel):
    """Structured result of monthly-close domain orchestration (honest runtime flags)."""

    organization_id: UUID
    period: Period
    workflow_mode: Literal["domain_orchestration_only"] = "domain_orchestration_only"
    shared_task_executed: bool = False
    verifier_checked: bool = False
    pending_platform_dependencies: list[str] = Field(
        default_factory=lambda: list(PENDING_PLATFORM_DEPENDENCIES)
    )
    outcome_status: MonthlyCloseOutcomeStatus
    ready_for_period_close: bool
    document_outcomes: list[MonthlyCloseDocumentOutcome] = Field(default_factory=list)
    posting_outcomes: list[MonthlyClosePostingOutcome] = Field(default_factory=list)
    match_results: list[MatchRunResult] = Field(default_factory=list)
    reconciliation_report: ReconciliationReportOut | None = None
    reconciliation_reports: list[ReconciliationReportOut] = Field(default_factory=list)
    completed_reconciliation_session: ReconciliationSessionOut | None = None
    completed_reconciliation_sessions: list[ReconciliationSessionOut] = Field(default_factory=list)
    period_status: PeriodStatus
    trial_balance: TrialBalanceOut
    trial_balances_by_currency: dict[str, TrialBalanceOut] = Field(default_factory=dict)
    pending_review_count: int = Field(ge=0)
    deferred_other_period_documents_count: int = Field(default=0, ge=0)
    failed_documents_count: int = Field(default=0, ge=0)
    unposted_journals_count: int = Field(default=0, ge=0)
    blocking_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def to_agent_result(self) -> AgentResult:
        """Project domain orchestration result onto the frozen shared AgentResult envelope."""
        if self.outcome_status == MonthlyCloseOutcomeStatus.ready_to_close:
            agent_status = AgentResultStatus.completed
            confidence = 1.0
            needs_review = False
            errors: list[str] = []
            review_reason: str | None = None
        elif self.outcome_status == MonthlyCloseOutcomeStatus.failed:
            agent_status = AgentResultStatus.failed
            confidence = 0.0
            needs_review = self.pending_review_count > 0
            errors = list(self.blocking_reasons)
            review_reason = "; ".join(self.blocking_reasons[:3]) if needs_review else None
        else:
            agent_status = AgentResultStatus.needs_review
            confidence = (
                0.6 if self.outcome_status == MonthlyCloseOutcomeStatus.needs_review else 0.5
            )
            needs_review = True
            errors = []
            review_reason = (
                "; ".join(self.blocking_reasons[:3]) or "Monthly close requires attention."
            )

        tb_map = self.trial_balances_by_currency or {
            self.trial_balance.currency: self.trial_balance
        }
        all_tbs_balanced = all(tb.is_balanced for tb in tb_map.values())
        tb_evidence = [
            {
                "kind": "trial_balance",
                "currency": curr,
                "total_debits": str(tb.total_debits),
                "total_credits": str(tb.total_credits),
                "is_balanced": tb.is_balanced,
            }
            for curr, tb in sorted(tb_map.items())
        ]

        return AgentResult(
            agent_name="bookkeeping",
            status=agent_status,
            data={
                "organization_id": str(self.organization_id),
                "period": self.period,
                "workflow_mode": self.workflow_mode,
                "shared_task_executed": self.shared_task_executed,
                "verifier_checked": self.verifier_checked,
                "outcome_status": self.outcome_status.value,
                "ready_for_period_close": self.ready_for_period_close,
                "documents_processed": len(self.document_outcomes),
                "posting_count": len(self.posting_outcomes),
                "pending_review_count": self.pending_review_count,
                "deferred_other_period_documents_count": self.deferred_other_period_documents_count,
                "failed_documents_count": self.failed_documents_count,
                "unposted_journals_count": self.unposted_journals_count,
                "posted_invoices": self.period_status.posted_invoices,
                "posted_ledger_entries": self.period_status.posted_ledger_entries,
                "trial_balance_balanced": all_tbs_balanced,
                "trial_balance_currencies": sorted(tb_map.keys()),
            },
            evidence=[
                {
                    "kind": "period_status",
                    "period": self.period,
                    "has_period_record": self.period_status.has_period_record,
                    "is_closed": self.period_status.is_closed,
                    "unprocessed_documents": self.period_status.unprocessed_documents,
                    "pending_review_items": self.period_status.pending_review_items,
                },
                *tb_evidence,
            ],
            errors=errors,
            confidence=confidence,
            needs_review=needs_review,
            review_reason=review_reason,
        )
