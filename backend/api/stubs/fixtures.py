"""Realistic Indian SMB stub fixtures for Phase 0B typed routes."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from backend.auth.dependencies import DEV_ORGANIZATION_ID
from backend.core.config import get_settings
from backend.core.errors import BadRequestError, ConflictError
from backend.schemas.bookkeeping import Client
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import (
    DocumentKind,
    DocumentStatus,
    EventType,
    ReviewStatus,
    TaskStatus,
    TaskType,
    format_unsupported_task_type_message,
    is_supported_task_type,
)
from backend.schemas.shared.reviews import ReviewItem
from backend.schemas.shared.tasks import TaskCreate, TaskEvent, TaskOut

_BASE_TIME = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)

STUB_CLIENT = Client(
    id=DEV_ORGANIZATION_ID,
    name="Sharma Traders Pvt Ltd",
    gstin="29AABCS1429B1ZS",
    state_code="29",
    business_type="pvt_ltd",
    filing_frequency="monthly",
)

DOC_INVOICE_ID = UUID("33333333-3333-4333-8333-333333333301")
DOC_BANK_ID = UUID("33333333-3333-4333-8333-333333333302")
TASK_SAMPLE_ID = UUID("44444444-4444-4444-8444-444444444401")
REVIEW_SAMPLE_ID = UUID("55555555-5555-4555-8555-555555555501")

_INITIAL_DOCUMENTS: list[DocumentOut] = [
    DocumentOut(
        id=DOC_INVOICE_ID,
        client_id=DEV_ORGANIZATION_ID,
        kind=DocumentKind.invoice,
        storage_path=f"relay_dev/{DEV_ORGANIZATION_ID}/{DOC_INVOICE_ID}/inv-001.jpg",
        status=DocumentStatus.processed,
        original_filename="inv-001.jpg",
        content_type="image/jpeg",
        size_bytes=245760,
        uploaded_at=_BASE_TIME,
        download_url=None,
    ),
    DocumentOut(
        id=DOC_BANK_ID,
        client_id=DEV_ORGANIZATION_ID,
        kind=DocumentKind.bank_statement,
        storage_path=f"relay_dev/{DEV_ORGANIZATION_ID}/{DOC_BANK_ID}/hdfc-nov-2026.pdf",
        status=DocumentStatus.processed,
        original_filename="hdfc-nov-2026.pdf",
        content_type="application/pdf",
        size_bytes=512000,
        uploaded_at=_BASE_TIME,
        download_url=None,
    ),
]

_INITIAL_TASKS: list[TaskOut] = [
    TaskOut(
        id=TASK_SAMPLE_ID,
        organization_id=DEV_ORGANIZATION_ID,
        type=TaskType.monthly_close,
        status=TaskStatus.waiting_approval,
        message="Close November 2026 books and prepare GST return.",
        document_ids=[DOC_INVOICE_ID, DOC_BANK_ID],
        idempotency_key="seed-monthly-close-2026-11",
        created_at=_BASE_TIME,
        updated_at=_BASE_TIME + timedelta(minutes=2),
    ),
]

_INITIAL_REVIEWS: list[ReviewItem] = [
    ReviewItem(
        id=REVIEW_SAMPLE_ID,
        task_id=TASK_SAMPLE_ID,
        kind="unmatched_debit",
        summary="Unmatched bank debit of INR 14,500.00 to 'Ramesh Logistics' lacks tax invoice.",
        evidence={
            "narration": "NEFT-RAMESH LOGISTICS-9812",
            "amount": "14500.00",
            "threshold": "5000.00",
        },
        suggested_action="Request missing tax invoice from client or classify as advance.",
        status=ReviewStatus.pending,
        decision=None,
        decided_by=None,
    ),
]

_DOCUMENTS: dict[UUID, DocumentOut] = {}
_TASKS: dict[UUID, TaskOut] = {}
_IDEMPOTENCY_INDEX: dict[tuple[UUID, str], tuple[UUID, str]] = {}
_REVIEWS: dict[UUID, ReviewItem] = {}


def _hash_task_payload(payload: TaskCreate) -> str:
    canonical = json.dumps(
        {
            "type": payload.type.value,
            "message": payload.message,
            "document_ids": [str(doc_id) for doc_id in payload.document_ids],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def reset_stub_store() -> None:
    """Reset in-memory stub fixtures to deterministic initial state."""
    _DOCUMENTS.clear()
    _TASKS.clear()
    _IDEMPOTENCY_INDEX.clear()
    _REVIEWS.clear()

    for doc in _INITIAL_DOCUMENTS:
        _DOCUMENTS[doc.id] = doc.model_copy(deep=True)
    for task in _INITIAL_TASKS:
        _TASKS[task.id] = task.model_copy(deep=True)
        seed_payload = TaskCreate(
            type=task.type,
            message=task.message,
            document_ids=task.document_ids,
            idempotency_key=task.idempotency_key,
        )
        _IDEMPOTENCY_INDEX[(task.organization_id, task.idempotency_key)] = (
            task.id,
            _hash_task_payload(seed_payload),
        )
    for review in _INITIAL_REVIEWS:
        _REVIEWS[review.id] = review.model_copy(deep=True)


reset_stub_store()


def list_stub_documents(
    *,
    organization_id: UUID,
    kind: DocumentKind | None = None,
    status: DocumentStatus | None = None,
) -> list[DocumentOut]:
    items = [d for d in _DOCUMENTS.values() if d.client_id == organization_id]
    if kind is not None:
        items = [d for d in items if d.kind == kind]
    if status is not None:
        items = [d for d in items if d.status == status]
    return items


def get_stub_document(document_id: UUID, organization_id: UUID) -> DocumentOut | None:
    doc = _DOCUMENTS.get(document_id)
    if doc is None or doc.client_id != organization_id:
        return None
    return doc


def add_stub_document(
    *,
    organization_id: UUID,
    kind: DocumentKind,
    filename: str,
    content_type: str | None = None,
    size_bytes: int | None = None,
) -> DocumentOut:
    doc_id = uuid4()
    safe_name = filename.replace("/", "_").replace("\\", "_") or "upload.bin"
    schema = get_settings().DB_SCHEMA
    doc = DocumentOut(
        id=doc_id,
        client_id=organization_id,
        kind=kind,
        storage_path=f"{schema}/{organization_id}/{doc_id}/{safe_name}",
        status=DocumentStatus.uploaded,
        original_filename=safe_name,
        content_type=content_type,
        size_bytes=size_bytes,
        uploaded_at=datetime.now(UTC),
        download_url=None,
    )
    _DOCUMENTS[doc.id] = doc
    return doc


def create_or_get_stub_task(
    *,
    organization_id: UUID,
    payload: TaskCreate,
) -> TaskOut:
    raw_type = str(getattr(payload.type, "value", payload.type))
    if not is_supported_task_type(raw_type):
        raise BadRequestError(format_unsupported_task_type_message(raw_type))
    key = (organization_id, payload.idempotency_key)
    payload_hash = _hash_task_payload(payload)
    existing = _IDEMPOTENCY_INDEX.get(key)
    if existing is not None:
        existing_id, existing_hash = existing
        if existing_hash != payload_hash:
            raise ConflictError(
                "idempotency_key was already used with a different request payload."
            )
        if existing_id in _TASKS:
            return _TASKS[existing_id]

    now = datetime.now(UTC)
    task = TaskOut(
        id=uuid4(),
        organization_id=organization_id,
        type=TaskType(raw_type),
        status=TaskStatus.queued,
        message=payload.message,
        document_ids=payload.document_ids,
        idempotency_key=payload.idempotency_key,
        created_at=now,
        updated_at=now,
    )
    _TASKS[task.id] = task
    _IDEMPOTENCY_INDEX[key] = (task.id, payload_hash)
    return task


def list_stub_tasks(
    *,
    organization_id: UUID,
    task_type: TaskType | None = None,
    status: TaskStatus | None = None,
) -> list[TaskOut]:
    items = [t for t in _TASKS.values() if t.organization_id == organization_id]
    if task_type is not None:
        items = [t for t in items if t.type == task_type]
    if status is not None:
        items = [t for t in items if t.status == status]
    return items


def get_stub_task(task_id: UUID, organization_id: UUID) -> TaskOut | None:
    task = _TASKS.get(task_id)
    if task is None or task.organization_id != organization_id:
        return None
    return task


def cancel_stub_task(task: TaskOut) -> TaskOut:
    updated = task.model_copy(
        update={
            "status": TaskStatus.cancelled,
            "updated_at": datetime.now(UTC),
        }
    )
    _TASKS[task.id] = updated
    return updated


def build_stub_task_events(task_id: UUID) -> list[TaskEvent]:
    """Return the scripted Phase 0B SSE event sequence for a task."""
    sequence: list[tuple[EventType, dict[str, object]]] = [
        (EventType.task_status, {"status": TaskStatus.planning.value}),
        (
            EventType.plan_created,
            {"steps": ["intake", "bookkeeping", "verifier", "tax"]},
        ),
        (EventType.agent_started, {"agent_name": "bookkeeping"}),
        (
            EventType.tool_started,
            {"tool_name": "extract_invoice_vision", "risk_level": "read"},
        ),
        (
            EventType.tool_completed,
            {"tool_name": "extract_invoice_vision", "status": "ok"},
        ),
        (
            EventType.review_required,
            {
                "review_item_id": str(REVIEW_SAMPLE_ID),
                "reason": "Unmatched bank debit >= INR 5000.00",
            },
        ),
        (
            EventType.agent_completed,
            {"agent_name": "bookkeeping", "status": "completed", "confidence": 0.91},
        ),
        (
            EventType.output_ready,
            {"summary": "Monthly close stub output ready.", "simulated_actions": 1},
        ),
    ]
    return [
        TaskEvent(
            id=idx,
            task_id=task_id,
            type=event_type,
            data=data,
            created_at=_BASE_TIME + timedelta(seconds=idx * 2),
        )
        for idx, (event_type, data) in enumerate(sequence, start=1)
    ]


def list_stub_reviews(
    *,
    status: ReviewStatus | None = None,
    task_id: UUID | None = None,
) -> list[ReviewItem]:
    items = list(_REVIEWS.values())
    if status is not None:
        items = [r for r in items if r.status == status]
    if task_id is not None:
        items = [r for r in items if r.task_id == task_id]
    return items


def get_stub_review(review_id: UUID) -> ReviewItem | None:
    return _REVIEWS.get(review_id)


def update_stub_review(
    review: ReviewItem,
    *,
    status: ReviewStatus,
    decision: dict[str, object] | None,
    decided_by: UUID,
) -> ReviewItem:
    updated = review.model_copy(
        update={
            "status": status,
            "decision": decision,
            "decided_by": decided_by,
        }
    )
    _REVIEWS[review.id] = updated
    return updated
