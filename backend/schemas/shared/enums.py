"""Shared enums matching docs/API_INTEGRATION_CONTRACTS.md and docs/DATA_CONTRACTS.md."""

from __future__ import annotations

from enum import StrEnum


class TaskStatus(StrEnum):
    queued = "queued"
    planning = "planning"
    running = "running"
    waiting_input = "waiting_input"
    waiting_approval = "waiting_approval"
    verifying = "verifying"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class TaskType(StrEnum):
    monthly_close = "monthly_close"
    gst_return_prep = "gst_return_prep"
    compliance_check = "compliance_check"
    insurance_claim = "insurance_claim"
    hiring_shortlist = "hiring_shortlist"
    support_chat = "support_chat"


class SupportedTaskType(StrEnum):
    """Task types actively supported by RELAY (Bookkeeping & Tax Filing only)."""

    monthly_close = "monthly_close"
    gst_return_prep = "gst_return_prep"


SUPPORTED_TASK_TYPES: frozenset[TaskType] = frozenset(
    {
        TaskType.monthly_close,
        TaskType.gst_return_prep,
    }
)
SUPPORTED_TASK_TYPE_VALUES: frozenset[str] = frozenset(t.value for t in SUPPORTED_TASK_TYPES)


def is_supported_task_type(value: str | TaskType | SupportedTaskType) -> bool:
    """Return True iff the task type belongs to Bookkeeping or Tax Filing."""
    raw = str(getattr(value, "value", value))
    return raw in SUPPORTED_TASK_TYPE_VALUES


def format_unsupported_task_type_message(value: str | TaskType | SupportedTaskType) -> str:
    """Canonical error message for unsupported workflow domain rejections."""
    raw = str(getattr(value, "value", value))
    return (
        f"Task type '{raw}' is outside RELAY's supported domains; "
        "only Bookkeeping ('monthly_close') and Tax Filing ('gst_return_prep') "
        "workflows are permitted."
    )


class EventType(StrEnum):
    task_status = "task.status"
    plan_created = "plan.created"
    agent_started = "agent.started"
    agent_completed = "agent.completed"
    agent_handoff = "agent.handoff"
    tool_started = "tool.started"
    tool_completed = "tool.completed"
    review_required = "review.required"
    review_resolved = "review.resolved"
    verification_completed = "verification.completed"
    output_ready = "output.ready"
    task_failed = "task.failed"


class Role(StrEnum):
    client = "client"
    reviewer = "reviewer"
    admin = "admin"


class DocumentKind(StrEnum):
    invoice = "invoice"
    bank_statement = "bank_statement"
    policy = "policy"
    resume = "resume"
    other = "other"


class SupportedDocumentKind(StrEnum):
    """Document kinds actively supported by RELAY (Bookkeeping & Tax Filing only)."""

    invoice = "invoice"
    bank_statement = "bank_statement"
    other = "other"


SUPPORTED_DOCUMENT_KINDS: frozenset[DocumentKind] = frozenset(
    {
        DocumentKind.invoice,
        DocumentKind.bank_statement,
        DocumentKind.other,
    }
)
SUPPORTED_DOCUMENT_KIND_VALUES: frozenset[str] = frozenset(
    k.value for k in SUPPORTED_DOCUMENT_KINDS
)


class DocumentStatus(StrEnum):
    uploaded = "uploaded"
    processing = "processing"
    processed = "processed"
    failed = "failed"


class ReviewStatus(StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    modified = "modified"


class AgentResultStatus(StrEnum):
    completed = "completed"
    needs_review = "needs_review"
    failed = "failed"
