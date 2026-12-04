"""Tax domain Pydantic v2 schemas for Indian GST compliance (GSTR-1 & GSTR-3B)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.shared.primitives import Money, Period, UtcDatetime


class TaxBreakup(BaseModel):
    cgst: Money
    sgst: Money
    igst: Money
    total: Money


class BlockedItcItem(BaseModel):
    invoice_id: UUID
    reason: str
    amount: Money


class GstReturnDraft(BaseModel):
    client_id: UUID
    period: Period
    outward_summary: dict[str, Any] = Field(default_factory=dict)
    output_tax: TaxBreakup
    itc_claimed: TaxBreakup
    blocked_itc: list[BlockedItcItem] = Field(default_factory=list)
    tax_payable: TaxBreakup
    status: Literal["draft", "awaiting_approval", "approved", "filed_simulated"]
    explanation: str


class GstReturnType(StrEnum):
    gstr_1 = "gstr_1"
    gstr_3b = "gstr_3b"


class TaxFilingWorkflowStatus(StrEnum):
    draft = "draft"
    validating = "validating"
    discrepancies_found = "discrepancies_found"
    awaiting_information = "awaiting_information"
    awaiting_approval = "awaiting_approval"
    approved = "approved"
    submission_pending = "submission_pending"
    submitted = "submitted"
    filing_failed = "filing_failed"
    filed_and_acknowledged = "filed_and_acknowledged"


class DiscrepancySeverity(StrEnum):
    critical = "critical"
    warning = "warning"
    info = "info"


class DiscrepancyResolutionStatus(StrEnum):
    open = "open"
    acknowledged = "acknowledged"
    resolved = "resolved"
    ignored = "ignored"


class FilingAttemptStatus(StrEnum):
    pending = "pending"
    submitted = "submitted"
    uncertain = "uncertain"
    failed = "failed"
    acknowledged = "acknowledged"


class FilingDispatchState(StrEnum):
    prepared = "prepared"
    intent_reserved = "intent_reserved"
    dispatching = "dispatching"
    provider_accepted = "provider_accepted"
    provider_rejected = "provider_rejected"
    uncertain_reconcile_required = "uncertain_reconcile_required"
    acknowledged = "acknowledged"


class OrganizationTaxProfile(BaseModel):
    organization_id: UUID
    name: str
    gstin: str | None = None
    state_code: str
    business_type: str
    filing_frequency: str
    is_active: bool


class GstValidationIssue(BaseModel):
    code: str
    severity: DiscrepancySeverity
    source_record_type: str
    source_record_id: str | None = None
    field_name: str | None = None
    message: str
    suggested_fix: str | None = None


class GstValidationReport(BaseModel):
    rule_version: str
    is_ready_for_filing: bool
    blocking_error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    missing_fields: list[str] = Field(default_factory=list)
    issues: list[GstValidationIssue] = Field(default_factory=list)


class Gstr1SupplyLineItem(BaseModel):
    rt: Money
    txval: Money
    camt: Money
    samt: Money
    iamt: Money
    csamt: Money = Decimal("0.00")


class Gstr1InvoiceEntry(BaseModel):
    source_invoice_id: UUID
    source_document_id: UUID | None = None
    posted_journal_id: UUID | None = None
    inum: str
    idt: date
    val: Money
    pos: str | None = None
    rchrg: Literal["Y", "N"] = "N"
    inv_typ: str = "R"
    itms: list[Gstr1SupplyLineItem] = Field(default_factory=list)


class Gstr1B2bReceiverBlock(BaseModel):
    ctin: str
    inv: list[Gstr1InvoiceEntry] = Field(default_factory=list)


class Gstr1B2csSummaryRow(BaseModel):
    sply_ty: Literal["INTRA", "INTER"]
    pos: str
    rt: Money
    txval: Money
    camt: Money
    samt: Money
    iamt: Money
    csamt: Money = Decimal("0.00")
    source_invoice_ids: list[UUID] = Field(default_factory=list)


class Gstr1CreditDebitNoteEntry(BaseModel):
    source_invoice_id: UUID
    nt_num: str
    nt_dt: date
    ntty: Literal["C", "D"]
    ctin: str | None = None
    pos: str | None = None
    val: Money
    itms: list[Gstr1SupplyLineItem] = Field(default_factory=list)


class Gstr1HsnSummaryRow(BaseModel):
    hsn_sc: str
    qty: Money
    txval: Money
    camt: Money
    samt: Money
    iamt: Money
    csamt: Money = Decimal("0.00")


class Gstr1PayloadOut(BaseModel):
    schema_version: str = "in-gstr1-v1"
    rule_version: str
    gstin: str | None = None
    fp: str
    b2b: list[Gstr1B2bReceiverBlock] = Field(default_factory=list)
    b2cl: list[Gstr1InvoiceEntry] = Field(default_factory=list)
    b2cs: list[Gstr1B2csSummaryRow] = Field(default_factory=list)
    cdnr: list[Gstr1CreditDebitNoteEntry] = Field(default_factory=list)
    cdnur: list[Gstr1CreditDebitNoteEntry] = Field(default_factory=list)
    exports: list[Gstr1InvoiceEntry] = Field(default_factory=list)
    nil_exempt_taxable_total: Money = Decimal("0.00")
    hsn_summary: list[Gstr1HsnSummaryRow] = Field(default_factory=list)
    total_taxable_value: Money
    total_igst: Money
    total_cgst: Money
    total_sgst: Money
    total_cess: Money
    total_invoice_value: Money
    source_invoice_ids: list[UUID] = Field(default_factory=list)


class Gstr3bTaxRow(BaseModel):
    taxable_value: Money
    igst: Money
    cgst: Money
    sgst: Money
    cess: Money = Decimal("0.00")


class Gstr3bPayloadOut(BaseModel):
    schema_version: str = "in-gstr3b-v1"
    rule_version: str
    gstin: str | None = None
    ret_period: str
    table_3_1_a_outward_taxable: Gstr3bTaxRow
    table_3_1_b_zero_rated: Gstr3bTaxRow
    table_3_1_c_nil_exempt: Gstr3bTaxRow
    table_3_1_d_inward_rcm: Gstr3bTaxRow
    table_4_a_3_inward_rcm_itc: Gstr3bTaxRow
    table_4_a_5_all_other_itc: Gstr3bTaxRow
    table_4_b_ineligible_itc: Gstr3bTaxRow
    net_itc_available: Gstr3bTaxRow
    blocked_itc_items: list[BlockedItcItem] = Field(default_factory=list)
    regular_tax_payable_after_itc: TaxBreakup
    rcm_cash_tax_payable: TaxBreakup
    total_cess_payable: Money
    total_cash_liability: TaxBreakup
    excess_itc_carryforward: TaxBreakup
    manual_verification_notes: list[str] = Field(default_factory=list)
    gstr1_cross_check_diff: Money = Decimal("0.00")
    gl_output_tax_diff: Money = Decimal("0.00")
    gl_input_tax_diff: Money = Decimal("0.00")
    source_invoice_ids: list[UUID] = Field(default_factory=list)
    source_expense_ids: list[UUID] = Field(default_factory=list)
    gst_return_draft_compat: GstReturnDraft


class ExternalGstr2bRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_gstin: str = Field(min_length=15, max_length=15)
    invoice_number: str = Field(min_length=1, max_length=100)
    document_kind: Literal["invoice", "credit_note", "debit_note"] = "invoice"
    invoice_date: date | None = None
    place_of_supply: str | None = Field(default=None, min_length=2, max_length=2)
    is_reverse_charge: bool | None = None
    taxable_value: Money
    igst: Money = Decimal("0.00")
    cgst: Money = Decimal("0.00")
    sgst: Money = Decimal("0.00")
    cess: Money = Decimal("0.00")
    itc_available: Literal["Y", "N"] = "Y"


class TaxDiscrepancyOut(BaseModel):
    id: UUID
    organization_id: UUID
    reconciliation_id: UUID
    period: Period
    source_record_type: str
    source_record_id: str | None = None
    category: str
    expected_value: str
    actual_value: str
    difference_amount: Money
    severity: DiscrepancySeverity
    explanation: str
    suggested_resolution: str
    resolution_status: DiscrepancyResolutionStatus
    resolution_notes: str | None = None
    resolved_by: UUID | None = None
    resolved_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class TaxReconciliationOut(BaseModel):
    id: UUID
    organization_id: UUID
    period: Period
    status: str
    source_type: Literal["bookkeeping_only", "gstr2b_import"]
    rule_version: str
    summary: dict[str, Any] = Field(default_factory=dict)
    discrepancy_count: int = Field(ge=0)
    critical_discrepancy_count: int = Field(ge=0)
    discrepancies: list[TaxDiscrepancyOut] = Field(default_factory=list)
    created_at: UtcDatetime
    updated_at: UtcDatetime


class TaxPeriodOut(BaseModel):
    id: UUID
    organization_id: UUID
    period: Period
    financial_period_id: UUID | None = None
    filing_frequency: str
    status: TaxFilingWorkflowStatus
    gstin_snapshot: str | None = None
    readiness_snapshot: dict[str, Any] = Field(default_factory=dict)
    last_prepared_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class GstReadinessOut(BaseModel):
    organization_id: UUID
    period: Period
    organization_gstin: str | None = None
    state_code: str
    filing_frequency: str
    bookkeeping_period_status: str
    reconciliation_completed_count: int = Field(ge=0)
    posted_sales_count: int = Field(ge=0)
    posted_purchase_count: int = Field(ge=0)
    posted_expense_count: int = Field(ge=0)
    draft_or_unposted_invoice_count: int = Field(ge=0)
    draft_or_unposted_expense_count: int = Field(ge=0)
    open_critical_discrepancies: int = Field(default=0, ge=0)
    is_ready_for_preparation: bool
    ready_to_approve: bool = False
    blockers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class TaxReturnDraftOut(BaseModel):
    id: UUID
    organization_id: UUID
    tax_period_id: UUID
    period: Period
    return_type: GstReturnType
    status: TaxFilingWorkflowStatus
    current_version: int
    payload_hash: str
    rule_version: str
    payload: dict[str, Any] = Field(default_factory=dict)
    validation_report: GstValidationReport
    calculation_trace: dict[str, Any] = Field(default_factory=dict)
    review_item_id: UUID | None = None
    filed_acknowledgement_number: str | None = None
    filed_at: UtcDatetime | None = None
    provider_name: str | None = None
    is_live_statutory_filing: bool = False
    created_at: UtcDatetime
    updated_at: UtcDatetime


class TaxReturnVersionOut(BaseModel):
    id: UUID
    organization_id: UUID
    tax_return_draft_id: UUID
    version_number: int
    payload_hash: str
    rule_version: str
    change_reason: str
    created_by: UUID | None = None
    created_by_role: str | None = None
    created_at: UtcDatetime


class TaxFilingAttemptOut(BaseModel):
    id: UUID
    organization_id: UUID
    tax_return_draft_id: UUID
    version_number: int
    idempotency_key: str
    provider_name: str
    is_live_statutory_filing: bool = False
    status: FilingAttemptStatus
    dispatch_state: FilingDispatchState = FilingDispatchState.prepared
    dispatch_intent_at: UtcDatetime | None = None
    dispatched_at: UtcDatetime | None = None
    request_payload_hash: str
    request_metadata: dict[str, Any] = Field(default_factory=dict)
    provider_reference_id: str | None = None
    provider_response: dict[str, Any] = Field(default_factory=dict)
    acknowledgement_number: str | None = None
    acknowledged_at: UtcDatetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    review_item_id: UUID | None = None
    initiated_by: UUID
    created_at: UtcDatetime
    updated_at: UtcDatetime


class TaxReturnPreparationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period
    change_reason: str = Field(
        default="Deterministic preparation from verified Bookkeeping records.",
        min_length=3,
        max_length=500,
    )


class GstReconciliationRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period
    gstr2b_records: list[ExternalGstr2bRecord] = Field(default_factory=list, max_length=2000)


class TaxDiscrepancyResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution_status: DiscrepancyResolutionStatus
    resolution_notes: str = Field(min_length=3, max_length=1000)


class TaxSubmitReturnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=4, max_length=128)
    review_item_id: UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)
    expected_payload_hash: str | None = Field(default=None, min_length=64, max_length=64)
    provider_mode: Literal["mock", "live"] | None = None
    simulated_provider_mode: Literal[
        "success",
        "validation_error",
        "timeout_uncertain",
        "delayed_ack",
        "provider_rejected",
    ] = "success"


class TaxAcknowledgementOut(BaseModel):
    tax_return_draft_id: UUID
    organization_id: UUID
    period: Period
    return_type: GstReturnType
    status: TaxFilingWorkflowStatus
    provider_name: str
    is_live_statutory_filing: bool = False
    acknowledgement_number: str | None = None
    provider_reference_id: str | None = None
    acknowledged_at: UtcDatetime | None = None
    attempts: list[TaxFilingAttemptOut] = Field(default_factory=list)
    disclosure: str


class GstPeriodListResponse(BaseModel):
    items: list[TaxPeriodOut] = Field(default_factory=list)
    total: int = Field(ge=0)


class GstReturnDraftListResponse(BaseModel):
    items: list[TaxReturnDraftOut] = Field(default_factory=list)
    total: int = Field(ge=0)


class GstReturnVersionListResponse(BaseModel):
    items: list[TaxReturnVersionOut] = Field(default_factory=list)
    total: int = Field(ge=0)


class GstRequestApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str | None = Field(default=None, min_length=3, max_length=300)


class GstRequestApprovalResponse(BaseModel):
    draft: TaxReturnDraftOut
    review_item_id: UUID
    review_status: str


class GstFilingSubmitResponse(BaseModel):
    attempt: TaxFilingAttemptOut
    draft: TaxReturnDraftOut


class GstFilingPollResponse(BaseModel):
    attempt: TaxFilingAttemptOut
    draft: TaxReturnDraftOut


class GstPeriodSummaryResponse(BaseModel):
    period: Period
    tax_period: TaxPeriodOut | None = None
    readiness: GstReadinessOut
    gstr1_draft: TaxReturnDraftOut | None = None
    gstr3b_draft: TaxReturnDraftOut | None = None
    gstr1_payload: Gstr1PayloadOut | None = None
    gstr3b_payload: Gstr3bPayloadOut | None = None
    latest_reconciliation: TaxReconciliationOut | None = None
    filing_attempts: list[TaxFilingAttemptOut] = Field(default_factory=list)
