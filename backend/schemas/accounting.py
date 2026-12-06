"""Pydantic v2 schemas for Bookkeeping Phase 3 Accounting Engine."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as date_type
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator

from backend.schemas.bookkeeping import InvoiceLine, PartyInfo, StrictDecimal
from backend.schemas.shared.primitives import Money, Period, UtcDatetime

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def _parse_currency(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Currency must be a 3-letter ISO-4217 uppercase code.")
    normalized = value.strip().upper()
    if not _CURRENCY_RE.match(normalized):
        raise ValueError(f"Invalid currency code {value!r}; expected 3 uppercase letters.")
    return normalized


CurrencyCode = Annotated[str, BeforeValidator(_parse_currency)]


class AccountType(StrEnum):
    asset = "asset"
    liability = "liability"
    equity = "equity"
    income = "income"
    expense = "expense"


class NormalBalance(StrEnum):
    debit = "debit"
    credit = "credit"


ACCOUNT_TYPE_NORMAL_BALANCE: dict[AccountType, NormalBalance] = {
    AccountType.asset: NormalBalance.debit,
    AccountType.expense: NormalBalance.debit,
    AccountType.liability: NormalBalance.credit,
    AccountType.equity: NormalBalance.credit,
    AccountType.income: NormalBalance.credit,
}


@dataclass(frozen=True)
class DefaultAccountTemplate:
    code: str
    name: str
    account_type: AccountType
    description: str
    is_system: bool = True


DEFAULT_CHART_OF_ACCOUNTS: tuple[DefaultAccountTemplate, ...] = (
    DefaultAccountTemplate("1000", "Cash", AccountType.asset, "Cash in hand"),
    DefaultAccountTemplate("1010", "Bank", AccountType.asset, "Business bank account(s)"),
    DefaultAccountTemplate(
        "1100", "Accounts Receivable", AccountType.asset, "Customer receivables"
    ),
    DefaultAccountTemplate(
        "1200", "Input GST", AccountType.asset, "Eligible Input Tax Credit (CGST/SGST/IGST)"
    ),
    DefaultAccountTemplate("2010", "Accounts Payable", AccountType.liability, "Vendor payables"),
    DefaultAccountTemplate(
        "2100", "Output GST Payable", AccountType.liability, "Output GST collected on sales"
    ),
    DefaultAccountTemplate(
        "3000", "Owner Capital", AccountType.equity, "Owner capital / opening balance equity"
    ),
    DefaultAccountTemplate(
        "3010", "Owner Drawings", AccountType.equity, "Owner personal withdrawals / non-business"
    ),
    DefaultAccountTemplate("4010", "Sales", AccountType.income, "Revenue from goods/services"),
    DefaultAccountTemplate(
        "4900", "Other Income", AccountType.income, "Bank interest and miscellaneous income"
    ),
    DefaultAccountTemplate("5010", "Purchases", AccountType.expense, "Direct purchases / COGS"),
    DefaultAccountTemplate("5100", "Rent", AccountType.expense, "Office/shop rent"),
    DefaultAccountTemplate(
        "5110", "Utilities", AccountType.expense, "Electricity, internet, telecom"
    ),
    DefaultAccountTemplate("5120", "Salaries", AccountType.expense, "Payroll / staff salaries"),
    DefaultAccountTemplate("5200", "Bank Charges", AccountType.expense, "Bank and payment fees"),
    DefaultAccountTemplate(
        "5900", "Other Expenses", AccountType.expense, "Miscellaneous business expenses"
    ),
    DefaultAccountTemplate(
        "5910", "Rounding Adjustment", AccountType.expense, "Invoice/bill penny round-off"
    ),
)


class AccountCreate(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=120)
    account_type: AccountType
    normal_balance: NormalBalance | None = None
    parent_id: UUID | None = None
    description: str | None = Field(default=None, max_length=500)
    currency: CurrencyCode = "INR"
    is_system: bool = False

    @field_validator("code", "name")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must not be blank.")
        return stripped

    @model_validator(mode="after")
    def _validate_normal_balance(self) -> AccountCreate:
        expected = ACCOUNT_TYPE_NORMAL_BALANCE[self.account_type]
        if self.normal_balance is None:
            self.normal_balance = expected
        elif self.normal_balance != expected:
            raise ValueError(
                f"Account type '{self.account_type.value}' requires "
                f"normal balance '{expected.value}'."
            )
        return self


class AccountUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    parent_id: UUID | None = None
    clear_parent: bool = False
    description: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None
    allow_archive_with_history: bool = False

    @field_validator("name")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("Name must not be blank.")
        return stripped


class AccountOut(BaseModel):
    id: UUID
    organization_id: UUID
    code: str
    name: str
    account_type: AccountType
    normal_balance: NormalBalance
    parent_id: UUID | None = None
    description: str | None = None
    currency: CurrencyCode
    is_system: bool
    is_active: bool
    created_at: UtcDatetime
    updated_at: UtcDatetime


class FinancialPeriodStatus(StrEnum):
    open = "open"
    closed = "closed"


class FinancialPeriodCreate(BaseModel):
    period_code: Period
    name: str | None = Field(default=None, max_length=100)
    start_date: date_type | None = None
    end_date: date_type | None = None

    @model_validator(mode="after")
    def _check_dates(self) -> FinancialPeriodCreate:
        if (self.start_date is None) ^ (self.end_date is None):
            raise ValueError("Provide both start_date and end_date or omit both.")
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError("start_date must be <= end_date.")
        return self


class FinancialPeriodReopenRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 3:
            raise ValueError("Reopen reason must contain at least 3 characters.")
        return stripped


class FinancialPeriodOut(BaseModel):
    id: UUID
    organization_id: UUID
    period_code: Period
    name: str
    start_date: date_type
    end_date: date_type
    status: FinancialPeriodStatus
    closed_at: UtcDatetime | None = None
    closed_by: UUID | None = None
    reopened_at: UtcDatetime | None = None
    reopened_by: UUID | None = None
    reopen_reason: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class PartyType(StrEnum):
    customer = "customer"
    supplier = "supplier"
    both = "both"


class OpeningBalanceSide(StrEnum):
    none = "none"
    debit = "debit"
    credit = "credit"


class AccountingPartyCreate(BaseModel):
    party_type: PartyType
    name: str = Field(min_length=1, max_length=200)
    gstin: str | None = None
    state_code: str | None = None
    email: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=40)
    address: str | None = Field(default=None, max_length=500)
    default_account_id: UUID | None = None
    opening_balance: Money = Decimal("0.00")
    opening_balance_side: OpeningBalanceSide = OpeningBalanceSide.none
    opening_balance_currency: CurrencyCode = "INR"
    opening_balance_date: date_type | None = None
    allow_potential_duplicate: bool = False

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Party name must not be blank.")
        return stripped

    @model_validator(mode="after")
    def _validate_opening_balance(self) -> AccountingPartyCreate:
        if self.opening_balance < Decimal("0.00"):
            raise ValueError("opening_balance must be non-negative.")
        if self.opening_balance == Decimal("0.00"):
            self.opening_balance_side = OpeningBalanceSide.none
        elif self.opening_balance_side == OpeningBalanceSide.none:
            raise ValueError(
                "opening_balance_side ('debit' or 'credit') is required when opening_balance > 0."
            )
        return self


class AccountingPartyUpdate(BaseModel):
    party_type: PartyType | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    gstin: str | None = None
    state_code: str | None = None
    email: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=40)
    address: str | None = Field(default=None, max_length=500)
    default_account_id: UUID | None = None
    is_active: bool | None = None


class AccountingPartyOut(BaseModel):
    id: UUID
    organization_id: UUID
    party_type: PartyType
    name: str
    normalized_name: str
    gstin: str | None = None
    state_code: str | None = None
    email: str | None = None
    phone: str | None = None
    address: str | None = None
    default_account_id: UUID | None = None
    opening_balance: Money
    opening_balance_side: OpeningBalanceSide
    opening_balance_currency: CurrencyCode
    opening_balance_date: date_type | None = None
    opening_balance_journal_id: UUID | None = None
    duplicate_warnings: list[str] = Field(default_factory=list)
    is_active: bool
    created_at: UtcDatetime
    updated_at: UtcDatetime


class InvoiceDocumentKind(StrEnum):
    invoice = "invoice"
    credit_note = "credit_note"
    debit_note = "debit_note"


class AccountingInvoiceWorkflowStatus(StrEnum):
    draft = "draft"
    needs_review = "needs_review"
    approved = "approved"
    posted = "posted"
    partially_paid = "partially_paid"
    paid = "paid"
    voided = "voided"


class AccountingInvoiceLineInput(BaseModel):
    description: str = Field(min_length=1, max_length=300)
    hsn_code: str | None = Field(default=None, max_length=32)
    quantity: StrictDecimal = Decimal("1")
    unit_price: Money
    taxable_value: Money
    gst_rate: StrictDecimal = Decimal("0.00")
    cgst: Money = Decimal("0.00")
    sgst: Money = Decimal("0.00")
    igst: Money = Decimal("0.00")


class AccountingInvoiceCreate(BaseModel):
    direction: Literal["sales", "purchase"]
    document_kind: InvoiceDocumentKind = InvoiceDocumentKind.invoice
    related_invoice_id: UUID | None = None
    document_id: UUID | None = None
    party_id: UUID | None = None
    party: PartyInfo | None = None
    place_of_supply: str | None = None
    invoice_number: str = Field(min_length=1, max_length=120)
    invoice_date: date_type
    due_date: date_type | None = None
    period: Period | None = None
    currency: CurrencyCode = "INR"
    is_reverse_charge: bool = False
    lines: list[AccountingInvoiceLineInput] = Field(default_factory=list)
    taxable_total: Money
    cgst_total: Money = Decimal("0.00")
    sgst_total: Money = Decimal("0.00")
    igst_total: Money = Decimal("0.00")
    cess_total: Money = Decimal("0.00")
    tcs_amount: Money = Decimal("0.00")
    round_off: Money = Decimal("0.00")
    grand_total: Money
    allow_duplicate_for_review: bool = False


class AccountingInvoiceFromExtractionRequest(BaseModel):
    extraction_id: UUID
    party_id: UUID | None = None
    document_kind: InvoiceDocumentKind = InvoiceDocumentKind.invoice
    related_invoice_id: UUID | None = None
    due_date: date_type | None = None
    allow_duplicate_for_review: bool = True


class AccountingInvoiceCorrectionRequest(BaseModel):
    party_id: UUID | None = None
    party_name: str | None = None
    party_gstin: str | None = None
    party_state_code: str | None = None
    place_of_supply: str | None = None
    invoice_number: str | None = None
    invoice_date: date_type | None = None
    due_date: date_type | None = None
    period: Period | None = None
    currency: CurrencyCode | None = None
    is_reverse_charge: bool | None = None
    lines: list[AccountingInvoiceLineInput] | None = None
    taxable_total: Money | None = None
    cgst_total: Money | None = None
    sgst_total: Money | None = None
    igst_total: Money | None = None
    cess_total: Money | None = None
    tcs_amount: Money | None = None
    round_off: Money | None = None
    grand_total: Money | None = None
    reason: str = Field(min_length=3, max_length=500)


class AccountingInvoicePostRequest(BaseModel):
    revenue_or_expense_account_id: UUID | None = None
    receivable_or_payable_account_id: UUID | None = None
    gst_account_id: UUID | None = None
    rounding_account_id: UUID | None = None
    memo: str | None = Field(default=None, max_length=500)


class AccountingInvoiceOut(BaseModel):
    id: UUID
    organization_id: UUID
    direction: Literal["sales", "purchase"]
    document_kind: InvoiceDocumentKind
    related_invoice_id: UUID | None = None
    document_id: UUID | None = None
    extraction_id: UUID | None = None
    party_id: UUID | None = None
    party_name: str
    party_gstin: str | None = None
    party_state_code: str | None = None
    place_of_supply: str | None = None
    invoice_number: str
    normalized_invoice_number: str
    invoice_date: date_type
    due_date: date_type | None = None
    period: Period
    currency: CurrencyCode
    is_reverse_charge: bool
    lines: list[InvoiceLine] = Field(default_factory=list)
    extracted_snapshot: dict[str, Any] | None = None
    taxable_total: Money
    cgst_total: Money
    sgst_total: Money
    igst_total: Money
    cess_total: Money
    tcs_amount: Money
    round_off: Money
    grand_total: Money
    paid_amount: Money
    remaining_amount: Money
    field_confidence: float = Field(ge=0.0, le=1.0)
    validation_status: Literal["valid", "invalid", "needs_review"]
    validation_issues: list[str] = Field(default_factory=list)
    workflow_status: AccountingInvoiceWorkflowStatus
    posted_journal_id: UUID | None = None
    last_reversed_journal_id: UUID | None = None
    last_reversal_journal_id: UUID | None = None
    last_reversed_at: UtcDatetime | None = None
    reversal_count: int = Field(default=0, ge=0)
    reviewed_by: UUID | None = None
    reviewed_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class ExpenseClassification(StrEnum):
    business = "business"
    personal = "personal"
    ambiguous = "ambiguous"


class ExpenseWorkflowStatus(StrEnum):
    draft = "draft"
    needs_review = "needs_review"
    approved = "approved"
    posted = "posted"
    rejected = "rejected"


class ExpenseCreate(BaseModel):
    document_id: UUID | None = None
    party_id: UUID | None = None
    vendor_name: str = Field(min_length=1, max_length=200)
    expense_date: date_type
    period: Period | None = None
    currency: CurrencyCode = "INR"
    expense_account_id: UUID | None = None
    payment_account_id: UUID | None = None
    taxable_amount: Money
    cgst_amount: Money = Decimal("0.00")
    sgst_amount: Money = Decimal("0.00")
    igst_amount: Money = Decimal("0.00")
    cess_amount: Money = Decimal("0.00")
    round_off: Money = Decimal("0.00")
    total_amount: Money
    expense_classification: ExpenseClassification = ExpenseClassification.business
    is_business_expense: bool = True
    category_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    notes: str | None = Field(default=None, max_length=500)


class ExpenseFromExtractionRequest(BaseModel):
    extraction_id: UUID
    expense_account_id: UUID | None = None
    payment_account_id: UUID | None = None
    expense_classification: ExpenseClassification | None = None
    category_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    notes: str | None = Field(default=None, max_length=500)


class ExpenseOut(BaseModel):
    id: UUID
    organization_id: UUID
    document_id: UUID | None = None
    extraction_id: UUID | None = None
    party_id: UUID | None = None
    vendor_name: str
    expense_date: date_type
    period: Period
    currency: CurrencyCode
    expense_account_id: UUID | None = None
    payment_account_id: UUID | None = None
    taxable_amount: Money
    cgst_amount: Money
    sgst_amount: Money
    igst_amount: Money
    cess_amount: Money = Decimal("0.00")
    round_off: Money = Decimal("0.00")
    total_amount: Money
    expense_classification: ExpenseClassification
    is_business_expense: bool
    category_confidence: float = Field(ge=0.0, le=1.0)
    workflow_status: ExpenseWorkflowStatus
    posted_journal_id: UUID | None = None
    last_reversed_journal_id: UUID | None = None
    last_reversal_journal_id: UUID | None = None
    last_reversed_at: UtcDatetime | None = None
    reversal_count: int = Field(default=0, ge=0)
    notes: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class JournalSourceType(StrEnum):
    invoice = "invoice"
    expense = "expense"
    bank_transaction = "bank_transaction"
    bank_adjustment = "bank_adjustment"
    opening_balance = "opening_balance"
    manual_adjustment = "manual_adjustment"
    reversal = "reversal"


class JournalStatus(StrEnum):
    draft = "draft"
    pending_review = "pending_review"
    approved = "approved"
    posted = "posted"
    reversed = "reversed"


class JournalLineInput(BaseModel):
    account_id: UUID
    party_id: UUID | None = None
    debit: Money = Decimal("0.00")
    credit: Money = Decimal("0.00")
    memo: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_one_sided_positive(self) -> JournalLineInput:
        if self.debit < Decimal("0.00") or self.credit < Decimal("0.00"):
            raise ValueError("Journal line debit and credit cannot be negative.")
        if (self.debit > Decimal("0.00") and self.credit > Decimal("0.00")) or (
            self.debit == Decimal("0.00") and self.credit == Decimal("0.00")
        ):
            raise ValueError(
                "Each journal line must have either debit > 0 or credit > 0 (not both)."
            )
        return self


class JournalEntryCreate(BaseModel):
    entry_date: date_type
    period: Period | None = None
    currency: CurrencyCode = "INR"
    source_type: JournalSourceType = JournalSourceType.manual_adjustment
    source_id: UUID | None = None
    memo: str = Field(min_length=1, max_length=500)
    idempotency_key: str = Field(min_length=1, max_length=128)
    lines: list[JournalLineInput] = Field(min_length=2)
    auto_post: bool = False


class JournalEntryUpdate(BaseModel):
    entry_date: date_type | None = None
    period: Period | None = None
    memo: str | None = Field(default=None, min_length=1, max_length=500)
    lines: list[JournalLineInput] | None = Field(default=None, min_length=2)


class JournalReversalRequest(BaseModel):
    reversal_date: date_type | None = None
    reason: str = Field(min_length=3, max_length=500)


class JournalLineOut(BaseModel):
    id: UUID
    journal_id: UUID
    organization_id: UUID
    line_no: int = Field(ge=1)
    entry_date: date_type
    period: Period
    account_id: UUID
    account_code: str
    party_id: UUID | None = None
    currency: CurrencyCode
    debit: Money
    credit: Money
    source_type: str
    source_id: UUID
    memo: str
    created_at: UtcDatetime


class JournalEntryOut(BaseModel):
    id: UUID
    organization_id: UUID
    entry_number: str
    entry_date: date_type
    period: Period
    period_id: UUID
    currency: CurrencyCode
    source_type: JournalSourceType
    source_id: UUID
    memo: str
    status: JournalStatus
    idempotency_key: str
    reversal_of_journal_id: UUID | None = None
    reversed_by_journal_id: UUID | None = None
    total_debit: Money
    total_credit: Money
    lines: list[JournalLineOut] = Field(default_factory=list)
    created_by: UUID | None = None
    approved_by: UUID | None = None
    posted_by: UUID | None = None
    approved_at: UtcDatetime | None = None
    posted_at: UtcDatetime | None = None
    reversed_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class GeneralLedgerRowOut(BaseModel):
    line_id: UUID
    journal_id: UUID
    entry_number: str
    entry_date: date_type
    period: Period
    account_id: UUID
    account_code: str
    account_name: str
    account_type: AccountType
    normal_balance: NormalBalance
    party_id: UUID | None = None
    currency: CurrencyCode
    debit: Money
    credit: Money
    running_balance: Money
    source_type: str
    source_id: UUID
    memo: str
    journal_status: JournalStatus


class GeneralLedgerOut(BaseModel):
    organization_id: UUID
    currency: CurrencyCode
    account_id: UUID | None = None
    period: Period | None = None
    date_from: date_type | None = None
    date_to: date_type | None = None
    opening_balance: Money | None = None
    rows: list[GeneralLedgerRowOut] = Field(default_factory=list)
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=500)
    offset: int = Field(ge=0)


class TrialBalanceRowOut(BaseModel):
    account_id: UUID
    account_code: str
    account_name: str
    account_type: AccountType
    normal_balance: NormalBalance
    currency: CurrencyCode
    total_debit: Money
    total_credit: Money
    net_debit: Money
    net_credit: Money


class TrialBalanceOut(BaseModel):
    organization_id: UUID
    currency: CurrencyCode
    period: Period | None = None
    as_of_date: date_type | None = None
    rows: list[TrialBalanceRowOut] = Field(default_factory=list)
    total_debits: Money
    total_credits: Money
    total_net_debits: Money
    total_net_credits: Money
    imbalance_amount: Money
    is_balanced: bool


class BookkeepingReviewStatus(StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    modified = "modified"


class BookkeepingReviewItemOut(BaseModel):
    id: UUID
    organization_id: UUID
    task_id: UUID | None = None
    entity_type: str
    entity_id: UUID
    kind: str
    summary: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    suggested_action: str
    status: BookkeepingReviewStatus
    decision: dict[str, Any] | None = None
    decided_by: UUID | None = None
    decided_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class BookkeepingReviewDecisionRequest(BaseModel):
    status: Literal["approved", "rejected", "modified"]
    notes: str | None = Field(default=None, max_length=1000)
    edits: dict[str, Any] = Field(default_factory=dict)
    disposition: str | None = Field(default=None, max_length=64)


class BookkeepingAuditEventOut(BaseModel):
    id: UUID
    organization_id: UUID
    actor_user_id: UUID | None = None
    actor_role: str | None = None
    event_type: str
    entity_type: str
    entity_id: UUID
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: UtcDatetime


class PeriodStatus(BaseModel):
    """Cross-domain PeriodStatus contract matching docs/DATA_CONTRACTS.md LedgerReader."""

    client_id: UUID
    period: Period
    has_period_record: bool
    is_closed: bool
    unprocessed_documents: int = Field(ge=0)
    pending_review_items: int = Field(ge=0)
    posted_invoices: int = Field(ge=0)
    posted_ledger_entries: int = Field(ge=0)
    is_verified_complete: bool
