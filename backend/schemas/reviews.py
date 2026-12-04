"""Phase 6 canonical HITL review lifecycle, queue, versioning, and correction schemas."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.bookkeeping import BookkeepingDocType
from backend.schemas.shared.enums import DocumentKind
from backend.schemas.shared.primitives import UtcDatetime


class ReviewLifecycleStatus(StrEnum):
    """Canonical review lifecycle states + backward-compatible Phase 5 status aliases."""

    pending = "pending"
    claimed = "claimed"
    approved = "approved"
    rejected = "rejected"
    changes_requested = "changes_requested"
    information_requested = "information_requested"
    expired = "expired"
    cancelled = "cancelled"
    superseded = "superseded"
    consumed = "consumed"
    # Backward-compatibility aliases preserved for Migration 8 callers/tests
    modified = "modified"
    invalidated = "invalidated"


TERMINAL_REVIEW_STATUSES: frozenset[ReviewLifecycleStatus] = frozenset(
    {
        ReviewLifecycleStatus.rejected,
        ReviewLifecycleStatus.expired,
        ReviewLifecycleStatus.cancelled,
        ReviewLifecycleStatus.superseded,
        ReviewLifecycleStatus.consumed,
        ReviewLifecycleStatus.invalidated,
    }
)

ACTIVE_OPEN_REVIEW_STATUSES: frozenset[ReviewLifecycleStatus] = frozenset(
    {
        ReviewLifecycleStatus.pending,
        ReviewLifecycleStatus.claimed,
        ReviewLifecycleStatus.changes_requested,
        ReviewLifecycleStatus.information_requested,
    }
)

GONE_REVIEW_STATUSES: frozenset[ReviewLifecycleStatus] = frozenset(
    {
        ReviewLifecycleStatus.expired,
        ReviewLifecycleStatus.cancelled,
        ReviewLifecycleStatus.superseded,
        ReviewLifecycleStatus.invalidated,
    }
)

REVIEW_ALLOWED_TRANSITIONS: dict[ReviewLifecycleStatus, frozenset[ReviewLifecycleStatus]] = {
    ReviewLifecycleStatus.pending: frozenset(
        {
            ReviewLifecycleStatus.claimed,
            ReviewLifecycleStatus.approved,
            ReviewLifecycleStatus.rejected,
            ReviewLifecycleStatus.modified,
            ReviewLifecycleStatus.changes_requested,
            ReviewLifecycleStatus.information_requested,
            ReviewLifecycleStatus.expired,
            ReviewLifecycleStatus.cancelled,
            ReviewLifecycleStatus.superseded,
            ReviewLifecycleStatus.invalidated,
        }
    ),
    ReviewLifecycleStatus.claimed: frozenset(
        {
            ReviewLifecycleStatus.pending,
            ReviewLifecycleStatus.claimed,
            ReviewLifecycleStatus.approved,
            ReviewLifecycleStatus.rejected,
            ReviewLifecycleStatus.modified,
            ReviewLifecycleStatus.changes_requested,
            ReviewLifecycleStatus.information_requested,
            ReviewLifecycleStatus.expired,
            ReviewLifecycleStatus.cancelled,
            ReviewLifecycleStatus.superseded,
            ReviewLifecycleStatus.invalidated,
        }
    ),
    ReviewLifecycleStatus.approved: frozenset(
        {
            ReviewLifecycleStatus.consumed,
            ReviewLifecycleStatus.expired,
            ReviewLifecycleStatus.cancelled,
            ReviewLifecycleStatus.superseded,
            ReviewLifecycleStatus.invalidated,
        }
    ),
    ReviewLifecycleStatus.modified: frozenset(
        {
            ReviewLifecycleStatus.consumed,
            ReviewLifecycleStatus.expired,
            ReviewLifecycleStatus.cancelled,
            ReviewLifecycleStatus.superseded,
            ReviewLifecycleStatus.invalidated,
        }
    ),
    ReviewLifecycleStatus.changes_requested: frozenset(
        {
            ReviewLifecycleStatus.superseded,
            ReviewLifecycleStatus.cancelled,
            ReviewLifecycleStatus.expired,
            ReviewLifecycleStatus.invalidated,
        }
    ),
    ReviewLifecycleStatus.information_requested: frozenset(
        {
            ReviewLifecycleStatus.pending,
            ReviewLifecycleStatus.superseded,
            ReviewLifecycleStatus.cancelled,
            ReviewLifecycleStatus.expired,
            ReviewLifecycleStatus.invalidated,
        }
    ),
    ReviewLifecycleStatus.rejected: frozenset(),
    ReviewLifecycleStatus.expired: frozenset(),
    ReviewLifecycleStatus.cancelled: frozenset(),
    ReviewLifecycleStatus.superseded: frozenset(),
    ReviewLifecycleStatus.consumed: frozenset(),
    ReviewLifecycleStatus.invalidated: frozenset(),
}


def is_valid_review_transition(
    current: ReviewLifecycleStatus | str, target: ReviewLifecycleStatus | str
) -> bool:
    """Return whether transitioning between canonical review statuses is permitted."""
    cur_enum = ReviewLifecycleStatus(str(current))
    tgt_enum = ReviewLifecycleStatus(str(target))
    return tgt_enum in REVIEW_ALLOWED_TRANSITIONS[cur_enum]


class ReviewCategory(StrEnum):
    invoice_approval = "invoice_approval"
    expense_approval = "expense_approval"
    journal_posting_approval = "journal_posting_approval"
    bank_reconciliation_approval = "bank_reconciliation_approval"
    extraction_correction = "extraction_correction"
    missing_information = "missing_information"
    validation_exception = "validation_exception"
    duplicate_resolution = "duplicate_resolution"
    monthly_close_exception = "monthly_close_exception"
    accounting_adjustment = "accounting_adjustment"
    general_bookkeeping = "general_bookkeeping"
    gst_return_approval = "gst_return_approval"
    gst_reconciliation_discrepancy = "gst_reconciliation_discrepancy"


class ReviewRiskLevel(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"
    consequential = "consequential"


class ReviewDecisionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: ReviewCategory
    required_permission: Literal["reviewer", "admin"] = "reviewer"
    authorizes_consequential_execution: bool = False
    allowed_action_types: tuple[str, ...] = ()
    allowed_entity_types: tuple[str, ...] = ()
    requires_reason_on_reject: bool = True
    requires_reason_on_approve: bool = False
    rejection_behavior: Literal["fail_task", "block_entity", "discard_if_explicit"] = "fail_task"
    supports_inline_modify: bool = True
    supports_change_requests: bool = True
    supports_info_requests: bool = True


CATEGORY_POLICIES: dict[ReviewCategory, ReviewDecisionPolicy] = {
    ReviewCategory.invoice_approval: ReviewDecisionPolicy(
        category=ReviewCategory.invoice_approval,
        authorizes_consequential_execution=True,
        allowed_action_types=("bookkeeping.post_invoice",),
        allowed_entity_types=("accounting_invoice",),
        rejection_behavior="fail_task",
    ),
    ReviewCategory.expense_approval: ReviewDecisionPolicy(
        category=ReviewCategory.expense_approval,
        authorizes_consequential_execution=True,
        allowed_action_types=("bookkeeping.post_expense",),
        allowed_entity_types=("accounting_expense",),
        rejection_behavior="fail_task",
    ),
    ReviewCategory.journal_posting_approval: ReviewDecisionPolicy(
        category=ReviewCategory.journal_posting_approval,
        authorizes_consequential_execution=True,
        allowed_action_types=("bookkeeping.post_journal",),
        allowed_entity_types=("journal_entry",),
        rejection_behavior="fail_task",
    ),
    ReviewCategory.bank_reconciliation_approval: ReviewDecisionPolicy(
        category=ReviewCategory.bank_reconciliation_approval,
        authorizes_consequential_execution=True,
        allowed_action_types=(
            "bookkeeping.apply_manual_match",
            "bookkeeping.apply_approved_bank_matches",
            "bookkeeping.reconcile_match",
        ),
        allowed_entity_types=(
            "bank_transaction",
            "reconciliation_session",
            "document_extraction",
        ),
        requires_reason_on_approve=False,
        rejection_behavior="block_entity",
    ),
    ReviewCategory.extraction_correction: ReviewDecisionPolicy(
        category=ReviewCategory.extraction_correction,
        authorizes_consequential_execution=False,
        allowed_action_types=("bookkeeping.correct_extraction", "bookkeeping.review_extraction"),
        allowed_entity_types=("document_extraction", "document"),
        rejection_behavior="block_entity",
        supports_inline_modify=False,
    ),
    ReviewCategory.missing_information: ReviewDecisionPolicy(
        category=ReviewCategory.missing_information,
        authorizes_consequential_execution=False,
        allowed_action_types=("bookkeeping.supply_information", "bookkeeping.unmatched_debit"),
        allowed_entity_types=("document_extraction", "document", "bank_transaction", "task"),
        rejection_behavior="block_entity",
    ),
    ReviewCategory.validation_exception: ReviewDecisionPolicy(
        category=ReviewCategory.validation_exception,
        authorizes_consequential_execution=False,
        allowed_action_types=(
            "bookkeeping.override_exception",
            "bookkeeping.resolve_validation",
        ),
        allowed_entity_types=(
            "document_extraction",
            "accounting_invoice",
            "accounting_expense",
            "client_period",
        ),
        rejection_behavior="discard_if_explicit",
    ),
    ReviewCategory.duplicate_resolution: ReviewDecisionPolicy(
        category=ReviewCategory.duplicate_resolution,
        authorizes_consequential_execution=False,
        allowed_action_types=("bookkeeping.resolve_duplicate",),
        allowed_entity_types=(
            "document",
            "document_extraction",
            "accounting_invoice",
            "bank_transaction",
        ),
        rejection_behavior="discard_if_explicit",
    ),
    ReviewCategory.monthly_close_exception: ReviewDecisionPolicy(
        category=ReviewCategory.monthly_close_exception,
        authorizes_consequential_execution=False,
        allowed_action_types=(
            "bookkeeping.resolve_close_blockers",
            "bookkeeping.run_monthly_close",
        ),
        allowed_entity_types=(
            "task",
            "accounting_invoice",
            "accounting_expense",
            "reconciliation_session",
        ),
        rejection_behavior="block_entity",
    ),
    ReviewCategory.accounting_adjustment: ReviewDecisionPolicy(
        category=ReviewCategory.accounting_adjustment,
        authorizes_consequential_execution=True,
        allowed_action_types=("bookkeeping.approve_adjustment",),
        allowed_entity_types=("bank_transaction", "journal_entry"),
        rejection_behavior="block_entity",
    ),
    ReviewCategory.general_bookkeeping: ReviewDecisionPolicy(
        category=ReviewCategory.general_bookkeeping,
        authorizes_consequential_execution=False,
        allowed_action_types=(),
        allowed_entity_types=(),
        rejection_behavior="fail_task",
    ),
    ReviewCategory.gst_return_approval: ReviewDecisionPolicy(
        category=ReviewCategory.gst_return_approval,
        authorizes_consequential_execution=True,
        allowed_action_types=("tax.submit_gst_return",),
        allowed_entity_types=("tax_return_draft",),
        requires_reason_on_approve=False,
        rejection_behavior="block_entity",
        supports_inline_modify=False,
    ),
    ReviewCategory.gst_reconciliation_discrepancy: ReviewDecisionPolicy(
        category=ReviewCategory.gst_reconciliation_discrepancy,
        authorizes_consequential_execution=False,
        allowed_action_types=("tax.resolve_discrepancy",),
        allowed_entity_types=("tax_reconciliation", "tax_discrepancy", "tax_return_draft"),
        rejection_behavior="block_entity",
    ),
}


def get_review_category_policy(category: ReviewCategory | str) -> ReviewDecisionPolicy:
    return CATEGORY_POLICIES[ReviewCategory(str(category))]


def infer_review_category(
    *,
    action_type: str,
    kind: str,
    entity_type: str,
) -> ReviewCategory:
    """Deterministically infer canonical review category without cross-category ambiguity."""
    norm_action = action_type.strip().lower()
    norm_kind = kind.strip().lower()
    norm_entity = entity_type.strip().lower()

    if norm_action == "bookkeeping.post_invoice" or (
        norm_entity == "accounting_invoice" and "posting" in norm_kind
    ):
        return ReviewCategory.invoice_approval
    if norm_action == "bookkeeping.post_expense" or (
        norm_entity == "accounting_expense" and "posting" in norm_kind
    ):
        return ReviewCategory.expense_approval
    if norm_action == "bookkeeping.post_journal" or norm_entity == "journal_entry":
        return ReviewCategory.journal_posting_approval
    if norm_action in (
        "bookkeeping.apply_manual_match",
        "bookkeeping.apply_approved_bank_matches",
    ) or norm_kind in (
        "ambiguous_bank_match",
        "partial_match_confirmation",
        "bank_account_selection_required",
    ):
        return ReviewCategory.bank_reconciliation_approval
    if norm_action == "bookkeeping.approve_adjustment" or "adjustment" in norm_kind:
        return ReviewCategory.accounting_adjustment
    if "duplicate" in norm_kind or "duplicate" in norm_action:
        return ReviewCategory.duplicate_resolution
    if "missing" in norm_kind or norm_kind == "unmatched_debit":
        return ReviewCategory.missing_information
    if "extract" in norm_kind or "ocr" in norm_kind or "extract" in norm_action:
        return ReviewCategory.extraction_correction
    if norm_kind in (
        "monthly_close_blockers",
        "journal_reversed_review",
        "staff_execution_required",
    ) or norm_action in ("bookkeeping.resolve_close_blockers", "bookkeeping.run_monthly_close"):
        return ReviewCategory.monthly_close_exception
    if norm_action == "tax.submit_gst_return" or (
        norm_entity == "tax_return_draft" and "gst" in norm_kind
    ):
        return ReviewCategory.gst_return_approval
    if norm_action == "tax.resolve_discrepancy" or norm_entity in (
        "tax_reconciliation",
        "tax_discrepancy",
    ):
        return ReviewCategory.gst_reconciliation_discrepancy
    if "validation" in norm_kind or "gst" in norm_kind or "override" in norm_action:
        return ReviewCategory.validation_exception
    return ReviewCategory.general_bookkeeping


def infer_review_risk_level(category: ReviewCategory) -> ReviewRiskLevel:
    policy = get_review_category_policy(category)
    if policy.authorizes_consequential_execution:
        return ReviewRiskLevel.consequential
    if category in (
        ReviewCategory.validation_exception,
        ReviewCategory.duplicate_resolution,
        ReviewCategory.monthly_close_exception,
        ReviewCategory.gst_reconciliation_discrepancy,
    ):
        return ReviewRiskLevel.high
    return ReviewRiskLevel.medium


class ReviewDetailOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID
    task_id: UUID | None = None
    agent_run_id: UUID | None = None
    source_tool_execution_id: UUID | None = None
    bookkeeping_review_item_id: UUID | None = None
    review_category: ReviewCategory
    action_type: str
    entity_type: str
    entity_id: UUID
    title: str
    explanation: str
    kind: str
    summary: str
    suggested_action: str
    proposed_payload: dict[str, Any] = Field(default_factory=dict)
    proposed_payload_hash: str
    proposed_version: int
    risk_level: ReviewRiskLevel
    required_permission: Literal["reviewer", "admin"]
    requested_by: UUID | None = None
    assigned_reviewer_id: UUID | None = None
    claimed_by: UUID | None = None
    claimed_at: UtcDatetime | None = None
    claim_expires_at: UtcDatetime | None = None
    status: ReviewLifecycleStatus
    decision: dict[str, Any] | None = None
    decided_by: UUID | None = None
    decided_at: UtcDatetime | None = None
    resolved_at: UtcDatetime | None = None
    expires_at: UtcDatetime | None = None
    consumed_at: UtcDatetime | None = None
    consumed_by_execution_id: UUID | None = None
    invalidated_at: UtcDatetime | None = None
    invalidated_reason: str | None = None
    predecessor_review_id: UUID | None = None
    related_document_ids: list[str] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    decision_policy: ReviewDecisionPolicy | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class ReviewQueuePageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ReviewDetailOut]
    next_cursor: str | None = None
    has_more: bool = False
    total: int
    limit: int


class ReviewProposalVersionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID
    review_item_id: UUID
    predecessor_review_id: UUID | None = None
    predecessor_version_id: UUID | None = None
    version_number: int
    action_type: str
    entity_type: str
    entity_id: UUID
    payload: dict[str, Any] = Field(default_factory=dict)
    payload_hash: str
    validation_result: dict[str, Any] = Field(default_factory=dict)
    change_reason: str
    correction_request: dict[str, Any] | list[Any] | None = None
    created_by: UUID | None = None
    created_by_role: str | None = None
    source_agent_run_id: UUID | None = None
    source_tool_execution_id: UUID | None = None
    created_at: UtcDatetime


class ReviewInformationRequestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID
    review_item_id: UUID
    task_id: UUID | None = None
    question: str
    required_fields: list[str] = Field(default_factory=list)
    required_document_kind: str | None = None
    explanation: str
    responder_policy: Literal["client_only", "staff_only", "client_or_staff"]
    requested_by: UUID
    requested_by_role: str
    status: Literal["open", "responded", "validated", "cancelled", "expired"]
    response_text: str | None = None
    response_data: dict[str, Any] | None = None
    linked_document_ids: list[str] = Field(default_factory=list)
    responded_by: UUID | None = None
    responded_by_role: str | None = None
    responded_at: UtcDatetime | None = None
    validation_notes: str | None = None
    validated_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class ReviewEvidenceDocumentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    kind: str
    status: str
    original_filename: str | None = None
    content_type: str | None = None
    size_bytes: int | None = None
    uploaded_at: UtcDatetime | None = None


class ReviewEvidenceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: UUID
    organization_id: UUID
    task_id: UUID | None = None
    task_status: str | None = None
    task_type: str | None = None
    target_period: str | None = None
    related_documents: list[ReviewEvidenceDocumentOut] = Field(default_factory=list)
    extractions: list[dict[str, Any]] = Field(default_factory=list)
    agent_runs: list[dict[str, Any]] = Field(default_factory=list)
    tool_executions: list[dict[str, Any]] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    entity_snapshot: dict[str, Any] = Field(default_factory=dict)


class ReviewDetailBundleOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review: ReviewDetailOut
    proposal_versions: list[ReviewProposalVersionOut] = Field(default_factory=list)
    information_requests: list[ReviewInformationRequestOut] = Field(default_factory=list)
    evidence_bundle: ReviewEvidenceOut


class ReviewClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ttl_minutes: int = Field(default=30, ge=1, le=240)
    expected_version: int | None = Field(default=None, ge=1)


class ReviewReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class ReviewReassignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assignee_user_id: UUID
    reason: str = Field(min_length=3, max_length=500)
    ttl_minutes: int = Field(default=60, ge=1, le=480)


class ReviewApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: str | None = Field(default=None, max_length=1000)
    expected_version: int | None = Field(default=None, ge=1)
    expected_payload_hash: str | None = Field(default=None, min_length=64, max_length=64)


class ReviewRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)
    disposition: str | None = Field(default=None, max_length=64)
    expected_version: int | None = Field(default=None, ge=1)


class ReviewChangeFieldSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=120)
    previous_value: Any = None
    requested_value: Any = None
    reason: str = Field(min_length=3, max_length=500)
    required: bool = True


class ReviewRequestChangesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comments: str = Field(min_length=3, max_length=1000)
    changes: list[ReviewChangeFieldSpec] = Field(min_length=1, max_length=50)
    expected_version: int | None = Field(default=None, ge=1)


class ReviewRequestInfoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=3, max_length=1000)
    explanation: str = Field(min_length=3, max_length=1000)
    required_fields: list[str] = Field(default_factory=list, max_length=25)
    required_document_kind: DocumentKind | None = None
    responder_policy: Literal["client_only", "staff_only", "client_or_staff"] = "client_or_staff"
    expected_version: int | None = Field(default=None, ge=1)


class ReviewRespondInfoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    response_text: str = Field(min_length=1, max_length=2000)
    response_data: dict[str, Any] = Field(default_factory=dict)
    linked_document_ids: list[UUID] = Field(default_factory=list, max_length=20)


class ExtractionCorrectionRequest(BaseModel):
    """Structured extraction field correction request triggering deterministic revalidation."""

    model_config = ConfigDict(extra="forbid")

    doc_type: BookkeepingDocType | None = None
    vendor_name: str | None = Field(default=None, max_length=200)
    customer_name: str | None = Field(default=None, max_length=200)
    party_name: str | None = Field(default=None, max_length=200)
    supplier_gstin: str | None = Field(default=None, max_length=32)
    buyer_gstin: str | None = Field(default=None, max_length=32)
    party_gstin: str | None = Field(default=None, max_length=32)
    invoice_number: str | None = Field(default=None, max_length=100)
    invoice_date: date | None = None
    due_date: date | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    place_of_supply: str | None = Field(default=None, min_length=2, max_length=2)
    taxable_amount: Decimal | None = None
    cgst_amount: Decimal | None = None
    sgst_amount: Decimal | None = None
    igst_amount: Decimal | None = None
    total_amount: Decimal | None = None
    line_items: list[dict[str, Any]] | None = None
    bank_account_number_last4: str | None = Field(default=None, min_length=4, max_length=4)
    bank_name: str | None = Field(default=None, max_length=120)
    statement_period_start: date | None = None
    statement_period_end: date | None = None
    statement_opening_balance: Decimal | None = None
    statement_closing_balance: Decimal | None = None
    bank_transactions: list[dict[str, Any]] | None = None
    reason: str = Field(min_length=3, max_length=500)
    review_item_id: UUID | None = None
