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
