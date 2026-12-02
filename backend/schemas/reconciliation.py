"""Pydantic v2 schemas for Bookkeeping Phase 4 Bank Reconciliation."""

from __future__ import annotations

import re
from datetime import date as date_type
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from backend.schemas.accounting import CurrencyCode, JournalEntryOut
from backend.schemas.bookkeeping import BankTransaction
from backend.schemas.shared.primitives import Money, Period, UtcDatetime

_LAST4_RE = re.compile(r"^[A-Za-z0-9]{4}$")
_IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")


class BankStatementSourceType(StrEnum):
    csv = "csv"
    pdf_extraction = "pdf_extraction"


class BankTransactionMatchStatus(StrEnum):
    unmatched = "unmatched"
    matched = "matched"
    partially_matched = "partially_matched"
    ambiguous = "ambiguous"
    adjusted = "adjusted"
    suspicious = "suspicious"
    ignored = "ignored"


class MatchTargetType(StrEnum):
    invoice = "invoice"
    expense = "expense"
    journal_entry = "journal_entry"


class MatchKind(StrEnum):
    exact = "exact"
    reference_utr = "reference_utr"
    strong_candidate = "strong_candidate"
    partial = "partial"
    manual = "manual"
    bank_adjustment = "bank_adjustment"


class ReconciliationSessionStatus(StrEnum):
    draft = "draft"
    in_progress = "in_progress"
    awaiting_review = "awaiting_review"
    completed = "completed"
    reopened = "reopened"


class BankAccountCreate(BaseModel):
    account_name: str = Field(min_length=1, max_length=120)
    bank_name: str = Field(min_length=1, max_length=120)
    account_number_last4: str = Field(min_length=4, max_length=4)
    ifsc_code: str | None = Field(default=None, max_length=11)
    currency: CurrencyCode = "INR"
    gl_account_id: UUID | None = None
    opening_balance: Money = Decimal("0.00")
    opening_balance_date: date_type | None = None

    @field_validator("account_name", "bank_name")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned

    @field_validator("account_number_last4")
    @classmethod
    def _validate_last4(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not _LAST4_RE.match(cleaned):
            raise ValueError("account_number_last4 must be exactly 4 alphanumeric characters.")
        return cleaned

    @field_validator("ifsc_code")
    @classmethod
    def _validate_ifsc(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().upper()
        if not cleaned:
            return None
        if not _IFSC_RE.match(cleaned):
            raise ValueError(f"Invalid IFSC format: '{cleaned}'.")
        return cleaned


class BankAccountOut(BaseModel):
    id: UUID
    organization_id: UUID
    account_name: str
    bank_name: str
    account_number_last4: str
    ifsc_code: str | None = None
    currency: CurrencyCode
    gl_account_id: UUID
    opening_balance: Money
    opening_balance_date: date_type | None = None
    is_active: bool
    created_at: UtcDatetime
    updated_at: UtcDatetime


class BankAccountUpdate(BaseModel):
    account_name: str | None = Field(default=None, min_length=1, max_length=120)
    bank_name: str | None = Field(default=None, min_length=1, max_length=120)
    ifsc_code: str | None = Field(default=None, max_length=11)
    gl_account_id: UUID | None = None
    is_active: bool | None = None

    @field_validator("account_name", "bank_name")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned

    @field_validator("ifsc_code")
    @classmethod
    def _validate_optional_ifsc(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().upper()
        if not cleaned:
            return None
        if not _IFSC_RE.match(cleaned):
            raise ValueError(f"Invalid IFSC format: '{cleaned}'.")
        return cleaned


class BankCsvColumnMap(BaseModel):
    date_column: str | None = None
    value_date_column: str | None = None
    narration_column: str | None = None
    reference_column: str | None = None
    debit_column: str | None = None
    credit_column: str | None = None
    amount_column: str | None = None
    direction_column: str | None = None
    balance_column: str | None = None
    currency_column: str | None = None


class BankStatementOut(BaseModel):
    id: UUID
    organization_id: UUID
    bank_account_id: UUID
    source_type: BankStatementSourceType
    document_id: UUID | None = None
    extraction_id: UUID | None = None
    file_sha256: str | None = None
    original_filename: str | None = None
    period_start: date_type | None = None
    period_end: date_type | None = None
    currency: CurrencyCode
    statement_opening_balance: Money | None = None
    statement_closing_balance: Money | None = None
    imported_count: int = Field(ge=0)
    skipped_duplicate_count: int = Field(ge=0)
    continuity_warnings: list[str] = Field(default_factory=list)
    created_by: UUID | None = None
    created_at: UtcDatetime


class BankTransactionOut(BaseModel):
    id: UUID
    organization_id: UUID
    bank_account_id: UUID
    statement_id: UUID
    row_index: int = Field(ge=1)
    transaction_date: date_type
    value_date: date_type | None = None
    period: Period
    narration: str
    normalized_narration: str
    reference: str | None = None
    counterparty_name: str | None = None
    direction: Literal["debit", "credit"]
    amount: Money
    balance: Money | None = None
    currency: CurrencyCode
    dedup_fingerprint: str
    occurrence_index: int = Field(ge=1)
    match_status: BankTransactionMatchStatus
    matched_amount: Money
    unmatched_amount: Money
    matched_invoice_id: UUID | None = None
    adjustment_journal_id: UUID | None = None
    reconciled_session_id: UUID | None = None
    is_reconciled: bool
    created_at: UtcDatetime
    updated_at: UtcDatetime

    def to_shared_bank_transaction(self) -> BankTransaction:
        mapped_status: Literal["matched", "unmatched", "suspicious"]
        if self.match_status in (
            BankTransactionMatchStatus.matched,
            BankTransactionMatchStatus.adjusted,
        ):
            mapped_status = "matched"
        elif self.match_status == BankTransactionMatchStatus.suspicious:
            mapped_status = "suspicious"
        else:
            mapped_status = "unmatched"
        return BankTransaction(
            id=self.id,
            client_id=self.organization_id,
            date=self.transaction_date,
            narration=self.narration,
            direction=self.direction,
            amount=self.amount,
            balance=self.balance,
            matched_invoice_id=self.matched_invoice_id,
            match_status=mapped_status,
        )


class BankStatementImportResult(BaseModel):
    statement: BankStatementOut
    reused_existing_statement: bool = False
    transactions: list[BankTransactionOut] = Field(default_factory=list)


class BankMatchLinkOut(BaseModel):
    id: UUID
    organization_id: UUID
    bank_transaction_id: UUID
    target_type: MatchTargetType
    target_id: UUID
    allocated_amount: Money
    match_kind: MatchKind
    confidence: float = Field(ge=0.0, le=1.0)
    match_reasons: list[str] = Field(default_factory=list)
    settlement_journal_id: UUID | None = None
    status: Literal["active", "reversed"]
    created_by: UUID | None = None
    created_at: UtcDatetime


class MatchCandidateOut(BaseModel):
    target_type: MatchTargetType
    target_id: UUID
    reference_label: str
    target_date: date_type
    remaining_amount: Money
    currency: CurrencyCode
    suggested_kind: MatchKind
    confidence: float = Field(ge=0.0, le=1.0)
    reasons: list[str] = Field(default_factory=list)


class BankTransactionMatchSuggestionOut(BaseModel):
    bank_transaction_id: UUID
    outcome: Literal[
        "auto_matched",
        "ambiguous_review_required",
        "partial_candidate_suggested",
        "unmatched",
    ]
    matched_link: BankMatchLinkOut | None = None
    candidates: list[MatchCandidateOut] = Field(default_factory=list)
    review_item_id: UUID | None = None


class MatchRunRequest(BaseModel):
    period: Period | None = None
    date_tolerance_days: int = Field(default=14, ge=0, le=60)
    auto_apply_exact: bool = True
    post_settlement_journal: bool = True


class MatchRunResult(BaseModel):
    bank_account_id: UUID
    evaluated_count: int = Field(ge=0)
    auto_matched_count: int = Field(ge=0)
    ambiguous_count: int = Field(ge=0)
    partial_suggested_count: int = Field(ge=0)
    unmatched_count: int = Field(ge=0)
    unmatched_high_value_debit_reviews: int = Field(ge=0)
    unmatched_debit_threshold_currency: str = "INR"
    skipped_non_inr_debit_threshold_count: int = Field(default=0, ge=0)
    warnings: list[str] = Field(default_factory=list)
    results: list[BankTransactionMatchSuggestionOut] = Field(default_factory=list)


class ManualMatchCreateRequest(BaseModel):
    bank_transaction_id: UUID
    target_type: MatchTargetType
    target_id: UUID
    allocated_amount: Money | None = None
    allow_partial: bool = False
    post_settlement_journal: bool = True


class BankAdjustmentSuggestionOut(BaseModel):
    bank_transaction_id: UUID
    suggested_account_code: str
    suggested_account_name: str
    classification_label: str
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str


class BankAdjustmentProposalRequest(BaseModel):
    bank_transaction_id: UUID
    offset_account_id: UUID | None = None
    memo: str | None = Field(default=None, max_length=500)


class BankAdjustmentApproveRequest(BaseModel):
    offset_account_id: UUID | None = None
    memo: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=500)


class BankAdjustmentApproveResult(BaseModel):
    bank_transaction: BankTransactionOut
    journal_entry: JournalEntryOut
    match_link: BankMatchLinkOut


class ReconciliationSessionCreate(BaseModel):
    bank_account_id: UUID
    period: Period
    statement_id: UUID | None = None
    period_start: date_type | None = None
    period_end: date_type | None = None
    statement_opening_balance: Money | None = None
    statement_closing_balance: Money


class ReconciliationSessionReopenRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ReconciliationSessionOut(BaseModel):
    id: UUID
    organization_id: UUID
    bank_account_id: UUID
    period: Period
    period_id: UUID
    statement_id: UUID | None = None
    period_start: date_type
    period_end: date_type
    currency: CurrencyCode
    statement_opening_balance: Money
    statement_closing_balance: Money
    book_closing_balance: Money
    reconciled_book_balance: Money
    difference_amount: Money
    status: ReconciliationSessionStatus
    summary_snapshot: dict[str, Any] = Field(default_factory=dict)
    completed_at: UtcDatetime | None = None
    completed_by: UUID | None = None
    reopened_at: UtcDatetime | None = None
    reopened_by: UUID | None = None
    reopen_reason: str | None = None
    created_by: UUID | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class ReconciliationReportOut(BaseModel):
    session: ReconciliationSessionOut
    total_statement_transactions: int = Field(ge=0)
    matched_count: int = Field(ge=0)
    adjusted_count: int = Field(ge=0)
    ambiguous_count: int = Field(ge=0)
    partially_matched_count: int = Field(ge=0)
    unmatched_count: int = Field(ge=0)
    pending_review_count: int = Field(ge=0)
    matched_statement_total: Money
    unmatched_statement_total: Money
    unmatched_book_gl_entries_count: int = Field(ge=0)
    unmatched_book_gl_net_amount: Money
    unexplained_difference: Money
    ready_to_complete: bool
    blocking_reasons: list[str] = Field(default_factory=list)
    unmatched_transactions: list[BankTransactionOut] = Field(default_factory=list)
    ambiguous_transactions: list[BankTransactionOut] = Field(default_factory=list)
