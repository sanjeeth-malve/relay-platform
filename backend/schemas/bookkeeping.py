"""Bookkeeping domain schemas matching docs/DATA_CONTRACTS.md."""

from __future__ import annotations

from datetime import date as date_type
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    PlainSerializer,
    WithJsonSchema,
    field_validator,
)

from backend.schemas.shared.agents import AgentResult
from backend.schemas.shared.enums import AgentResultStatus
from backend.schemas.shared.primitives import Money, Period, UtcDatetime

DecimalAsStr = Annotated[
    Decimal,
    PlainSerializer(lambda v: str(v), return_type=str, when_used="always"),
    WithJsonSchema({"type": "string"}),
]


def _parse_strict_decimal(value: object) -> Decimal:
    """Parse exact Decimal from str, int, or Decimal while rejecting floats and bools."""
    if isinstance(value, float):
        raise ValueError("Decimal fields must not be float; use Decimal or string.")
    if isinstance(value, bool):
        raise ValueError("Decimal fields must not be boolean.")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid Decimal value: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError("Decimal value must be finite.")
    return dec


StrictDecimal = Annotated[
    Decimal,
    BeforeValidator(_parse_strict_decimal),
    PlainSerializer(lambda v: str(v), return_type=str, when_used="always"),
    WithJsonSchema({"type": "string"}),
]


class PartyInfo(BaseModel):
    name: str
    gstin: str | None = None
    state_code: str | None = None


class Client(BaseModel):
    id: UUID
    name: str
    gstin: str | None = None
    state_code: str
    business_type: str
    filing_frequency: str


class InvoiceLine(BaseModel):
    description: str
    hsn_code: str | None = None
    quantity: DecimalAsStr
    unit_price: Money
    taxable_value: Money
    gst_rate: DecimalAsStr
    cgst: Money
    sgst: Money
    igst: Money


class Invoice(BaseModel):
    id: UUID
    client_id: UUID
    document_id: UUID
    direction: Literal["sales", "purchase"]
    invoice_number: str
    invoice_date: date_type
    period: Period
    supplier: PartyInfo
    buyer: PartyInfo
    place_of_supply: str | None = None
    lines: list[InvoiceLine] = Field(default_factory=list)
    taxable_total: Money
    cgst_total: Money
    sgst_total: Money
    igst_total: Money
    grand_total: Money
    field_confidence: float = Field(ge=0.0, le=1.0)
    validation_status: Literal["valid", "invalid", "needs_review"]
    validation_issues: list[str] = Field(default_factory=list)


class BankTransaction(BaseModel):
    id: UUID
    client_id: UUID
    date: date_type
    narration: str
    direction: Literal["debit", "credit"]
    amount: Money
    balance: Money | None = None
    matched_invoice_id: UUID | None = None
    match_status: Literal["matched", "unmatched", "suspicious"]


class Account(BaseModel):
    code: str
    name: str
    type: Literal["asset", "liability", "equity", "income", "expense"]


class LedgerEntry(BaseModel):
    id: UUID
    journal_id: UUID
    client_id: UUID
    entry_date: date_type
    period: Period
    account_code: str
    debit: Money
    credit: Money
    source_type: str
    source_id: UUID
    memo: str


class BookkeepingDocType(StrEnum):
    """Fine-grained bookkeeping document classification produced by Phase 2 intelligence."""

    sales_invoice = "sales_invoice"
    purchase_invoice = "purchase_invoice"
    expense_receipt = "expense_receipt"
    bank_statement = "bank_statement"
    other = "other"


class ExtractionStatus(StrEnum):
    """Lifecycle states of a document extraction attempt."""

    pending = "pending"
    processing = "processing"
    completed = "completed"
    needs_review = "needs_review"
    failed = "failed"


class ExtractionMethod(StrEnum):
    """Source extraction mechanism used for a document."""

    pdf_text = "pdf_text"
    ocr_vision = "ocr_vision"
    hybrid = "hybrid"
    fake = "fake"


class ExtractionValidationStatus(StrEnum):
    """Deterministic post-extraction validation outcome."""

    not_validated = "not_validated"
    valid = "valid"
    invalid = "invalid"
    needs_review = "needs_review"


class FieldTrace(BaseModel):
    """Per-field confidence score paired with page and bounded text provenance."""

    field_path: str = Field(min_length=1, max_length=120)
    confidence: float = Field(ge=0.0, le=1.0)
    source_page: int = Field(ge=1)
    source_method: Literal["pdf_text", "ocr_vision", "fake"]
    source_excerpt: str | None = Field(default=None, max_length=240)


class ExtractedInvoiceLine(BaseModel):
    """Extracted line item enforcing Decimal quantities, rates, and monetary amounts."""

    description: str = Field(min_length=1, max_length=300)
    hsn_code: str | None = Field(default=None, max_length=20)
    quantity: StrictDecimal
    unit_price: Money
    taxable_value: Money
    gst_rate: StrictDecimal
    cgst: Money = Decimal("0.00")
    sgst: Money = Decimal("0.00")
    igst: Money = Decimal("0.00")


class ExtractedInvoicePayload(BaseModel):
    """Structured extraction payload for GST sales or purchase tax invoices."""

    direction: Literal["sales", "purchase"]
    invoice_number: str | None = Field(default=None, max_length=100)
    invoice_date: date_type | None = None
    period: Period | None = None
    supplier: PartyInfo
    buyer: PartyInfo
    place_of_supply: str | None = Field(default=None, max_length=10)
    lines: list[ExtractedInvoiceLine] = Field(default_factory=list)
    taxable_total: Money = Decimal("0.00")
    cgst_total: Money = Decimal("0.00")
    sgst_total: Money = Decimal("0.00")
    igst_total: Money = Decimal("0.00")
    cess_total: Money = Decimal("0.00")
    tcs_amount: Money = Decimal("0.00")
    round_off: Money = Decimal("0.00")
    grand_total: Money = Decimal("0.00")
    is_sez_or_zero_rated: bool = False
    is_reverse_charge: bool = False
    currency: str = "INR"


class ExtractedReceiptPayload(BaseModel):
    """Structured extraction payload for merchant expense receipts."""

    merchant_name: str = Field(min_length=1, max_length=200)
    merchant_gstin: str | None = Field(default=None, max_length=20)
    merchant_state_code: str | None = Field(default=None, max_length=10)
    place_of_supply: str | None = Field(default=None, max_length=10)
    receipt_number: str | None = Field(default=None, max_length=100)
    receipt_date: date_type | None = None
    period: Period | None = None
    payment_method: str | None = Field(default=None, max_length=60)
    category_hint: str | None = Field(default=None, max_length=80)
    category_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    is_business_expense_ambiguous: bool = False
    lines: list[ExtractedInvoiceLine] = Field(default_factory=list)
    taxable_total: Money = Decimal("0.00")
    cgst_total: Money = Decimal("0.00")
    sgst_total: Money = Decimal("0.00")
    igst_total: Money = Decimal("0.00")
    cess_total: Money = Decimal("0.00")
    round_off: Money = Decimal("0.00")
    grand_total: Money = Decimal("0.00")
    currency: str = "INR"


class ExtractedBankTransactionRow(BaseModel):
    """Single row extracted from a client bank statement."""

    date: date_type
    narration: str = Field(min_length=1, max_length=500)
    direction: Literal["debit", "credit"]
    amount: Money
    balance: Money | None = None
    reference: str | None = Field(default=None, max_length=120)


class ExtractedBankStatementPayload(BaseModel):
    """Structured bank statement header and ordered transaction rows (masked account number)."""

    bank_name: str | None = Field(default=None, max_length=160)
    account_number_last4: str | None = Field(default=None, max_length=32)
    statement_period_start: date_type | None = None
    statement_period_end: date_type | None = None
    opening_balance: Money | None = None
    closing_balance: Money | None = None
    currency: str = "INR"
    transactions: list[ExtractedBankTransactionRow] = Field(default_factory=list)

    @field_validator("account_number_last4", mode="before")
    @classmethod
    def _mask_to_last4(cls, value: object) -> str | None:
        if value is None:
            return None
        digits = "".join(ch for ch in str(value) if ch.isdigit())
        if len(digits) < 4:
            return None
        return digits[-4:]


class ExtractedOtherDocumentPayload(BaseModel):
    """Minimal summary for non-invoice, non-statement documents classified as other."""

    summary: str = Field(min_length=1, max_length=1000)
    detected_language: str | None = Field(default=None, max_length=40)
    reason_unclassified: str | None = Field(default=None, max_length=300)


class GeminiExtractionOutput(BaseModel):
    """Strict structured JSON schema passed to extraction providers (fake or Gemini)."""

    doc_type: BookkeepingDocType
    classification_confidence: float = Field(ge=0.0, le=1.0)
    invoice: ExtractedInvoicePayload | None = None
    expense_receipt: ExtractedReceiptPayload | None = None
    bank_statement: ExtractedBankStatementPayload | None = None
    other: ExtractedOtherDocumentPayload | None = None
    field_traces: list[FieldTrace] = Field(default_factory=list)


class RawExtractionProviderResult(BaseModel):
    """Provider extraction result wrapping normalized output and token/model telemetry."""

    output: GeminiExtractionOutput
    llm_mode: Literal["fake", "real"]
    provider: Literal["fake", "openai", "gemini", "openrouter"] = "fake"
    model_id: str | None = None
    prompt_version: str
    token_usage: dict[str, int] | None = None


class ExtractionValidationIssue(BaseModel):
    """Deterministic validation error or warning produced outside the LLM."""

    code: str = Field(min_length=1, max_length=80)
    severity: Literal["error", "warning"]
    field_path: str | None = Field(default=None, max_length=120)
    message: str = Field(min_length=1, max_length=400)


class ExtractionValidationSummary(BaseModel):
    """Aggregated deterministic validation findings and HITL review escalation signals."""

    validation_status: ExtractionValidationStatus
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    errors: list[ExtractionValidationIssue] = Field(default_factory=list)
    warnings: list[ExtractionValidationIssue] = Field(default_factory=list)
    corrected_doc_type: BookkeepingDocType | None = None


class DocumentExtractionRequest(BaseModel):
    """Request parameters for running Phase 2 bookkeeping document intelligence."""

    document_id: UUID
    extractor_version: str = Field(default="bookkeeping_v1", min_length=1, max_length=64)
    force_reprocess: bool = False
    task_id: UUID | None = None
    agent_run_id: UUID | None = None


class DocumentExtractionOut(BaseModel):
    """Persisted bookkeeping document extraction record."""

    id: UUID
    organization_id: UUID
    document_id: UUID
    task_id: UUID | None = None
    agent_run_id: UUID | None = None
    idempotency_key: str
    content_sha256: str
    extractor_version: str
    llm_mode: Literal["fake", "real"]
    model_id: str | None = None
    prompt_version: str
    status: ExtractionStatus
    doc_type: BookkeepingDocType
    extraction_method: ExtractionMethod
    page_count: int | None = None
    ocr_used: bool = False
    classification_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    overall_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    extracted_payload: dict[str, Any] = Field(default_factory=dict)
    field_confidences: dict[str, float] = Field(default_factory=dict)
    source_evidence: list[FieldTrace] = Field(default_factory=list)
    validation_status: ExtractionValidationStatus
    validation_errors: list[ExtractionValidationIssue] = Field(default_factory=list)
    validation_warnings: list[ExtractionValidationIssue] = Field(default_factory=list)
    token_usage: dict[str, int] | None = None
    attempt_count: int = Field(ge=1)
    error_code: str | None = None
    error_message: str | None = None
    raw_extracted_payload: dict[str, Any] | None = None
    correction_history: list[dict[str, Any]] = Field(default_factory=list)
    corrected_by: UUID | None = None
    corrected_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class DocumentIntelligenceResult(BaseModel):
    """End-to-end Phase 2 service return value with future AgentResult adapter."""

    extraction: DocumentExtractionOut
    reused_cached: bool = False
    in_progress: bool = False

    def to_agent_result(self) -> AgentResult:
        """Convert persisted extraction outcome into shared AgentResult contract."""
        status_map = {
            ExtractionStatus.completed: AgentResultStatus.completed,
            ExtractionStatus.needs_review: AgentResultStatus.needs_review,
            ExtractionStatus.failed: AgentResultStatus.failed,
            ExtractionStatus.processing: AgentResultStatus.needs_review,
            ExtractionStatus.pending: AgentResultStatus.needs_review,
        }
        review_reason: str | None = None
        if self.in_progress or self.extraction.status == ExtractionStatus.processing:
            review_reason = "Document extraction is already in progress under an active lease."
        elif self.extraction.status == ExtractionStatus.needs_review:
            reasons = [issue.message for issue in self.extraction.validation_errors] + [
                issue.message for issue in self.extraction.validation_warnings
            ]
            review_reason = (
                "; ".join(reasons[:3])
                if reasons
                else "Low extraction confidence or manual review rule triggered."
            )
        errors = (
            [self.extraction.error_message]
            if self.extraction.error_message
            else [issue.message for issue in self.extraction.validation_errors]
        )
        return AgentResult(
            agent_name="bookkeeping",
            status=status_map[self.extraction.status],
            data={
                "extraction_id": str(self.extraction.id),
                "document_id": str(self.extraction.document_id),
                "doc_type": self.extraction.doc_type.value,
                "validation_status": self.extraction.validation_status.value,
                "reused_cached": self.reused_cached,
                "in_progress": self.in_progress,
            },
            evidence=[trace.model_dump(mode="json") for trace in self.extraction.source_evidence],
            errors=errors,
            confidence=self.extraction.overall_confidence
            if self.extraction.overall_confidence is not None
            else 0.0,
            needs_review=self.extraction.status == ExtractionStatus.needs_review,
            review_reason=review_reason,
        )
