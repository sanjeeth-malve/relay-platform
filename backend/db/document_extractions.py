"""SQLAlchemy Core async repository for tenant-scoped bookkeeping document extractions."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from asyncpg import PostgresError
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import BadRequestError
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets
from backend.db.documents import (
    DocumentConflictError,
    DocumentDatabaseError,
    clients_table,
    documents_table,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    Client,
    DocumentExtractionOut,
    ExtractionMethod,
    ExtractionStatus,
    ExtractionValidationIssue,
    ExtractionValidationStatus,
    FieldTrace,
)
from backend.schemas.shared.enums import DocumentStatus

_METADATA = MetaData()
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# Rationale for 300s default lease: worst-case single attempt covers Storage download (15s) +
# PDF parse/rasterization (20s) + up to 3 Gemini API attempts with backoff (~137s) = ~172s.
# 300s leaves >120s safety margin before a crashed worker's stalled lease is eligible for reclaim.
DEFAULT_EXTRACTION_LEASE_SECONDS = 300.0
MIN_EXTRACTION_LEASE_SECONDS = 1.0
MAX_EXTRACTION_LEASE_SECONDS = 86_400.0


def resolve_extraction_lease_seconds(lease_seconds: float | None = None) -> float:
    """Resolve and validate the processing lease TTL from argument or EXTRACTION_LEASE_SECONDS."""
    if lease_seconds is not None:
        raw_value = float(lease_seconds)
    else:
        env_raw = os.getenv("EXTRACTION_LEASE_SECONDS", "").strip()
        if not env_raw:
            return DEFAULT_EXTRACTION_LEASE_SECONDS
        try:
            raw_value = float(env_raw)
        except ValueError:
            raise BadRequestError("EXTRACTION_LEASE_SECONDS must be a numeric duration.") from None

    if (
        not math.isfinite(raw_value)
        or raw_value < MIN_EXTRACTION_LEASE_SECONDS
        or raw_value > MAX_EXTRACTION_LEASE_SECONDS
    ):
        raise BadRequestError(
            f"Extraction lease duration must be between {MIN_EXTRACTION_LEASE_SECONDS} "
            f"and {MAX_EXTRACTION_LEASE_SECONDS} seconds."
        )
    return raw_value


def _normalize_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None or value.utcoffset() is None:
        raise BadRequestError("Timestamp must be timezone-aware.")
    return value.astimezone(UTC)


document_extractions_table = Table(
    "document_extractions",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column(
        "organization_id",
        PG_UUID(as_uuid=True),
        ForeignKey(clients_table.c.id, ondelete="RESTRICT"),
        nullable=False,
    ),
    Column(
        "document_id",
        PG_UUID(as_uuid=True),
        ForeignKey(documents_table.c.id, ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("task_id", PG_UUID(as_uuid=True), nullable=True),
    Column("agent_run_id", PG_UUID(as_uuid=True), nullable=True),
    Column("idempotency_key", Text, nullable=False),
    Column("content_sha256", Text, nullable=False),
    Column("extractor_version", Text, nullable=False),
    Column("llm_mode", Text, nullable=False),
    Column("model_id", Text, nullable=True),
    Column("prompt_version", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("doc_type", Text, nullable=False),
    Column("extraction_method", Text, nullable=False),
    Column("page_count", Integer, nullable=True),
    Column("ocr_used", Boolean, nullable=False),
    Column("classification_confidence", Numeric(5, 4), nullable=True),
    Column("overall_confidence", Numeric(5, 4), nullable=True),
    Column("extracted_payload", JSONB, nullable=False),
    Column("field_confidences", JSONB, nullable=False),
    Column("source_evidence", JSONB, nullable=False),
    Column("validation_status", Text, nullable=False),
    Column("validation_errors", JSONB, nullable=False),
    Column("validation_warnings", JSONB, nullable=False),
    Column("token_usage", JSONB, nullable=True),
    Column("attempt_count", Integer, nullable=False),
    Column("error_code", Text, nullable=True),
    Column("error_message", Text, nullable=True),
    Column("raw_extracted_payload", JSONB, nullable=True),
    Column("correction_history", JSONB, nullable=False, server_default="[]"),
    Column("corrected_by", PG_UUID(as_uuid=True), nullable=True),
    Column("corrected_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

_EXTRACTION_COLUMNS = tuple(document_extractions_table.c)


def build_extraction_idempotency_key(
    *,
    document_id: UUID,
    content_sha256: str,
    extractor_version: str,
) -> str:
    """Build deterministic idempotency key scoped by document, content hash, and extractor."""
    normalized_hash = content_sha256.strip().lower()
    if not _SHA256_RE.match(normalized_hash):
        raise BadRequestError("content_sha256 must be a valid 64-character hex digest.")
    cleaned_version = extractor_version.strip()
    if not cleaned_version:
        raise BadRequestError("extractor_version must be non-empty.")
    return f"{document_id}:{normalized_hash}:{cleaned_version}"


async def _execute_safely(
    session: AsyncSession,
    statement: Any,
    *,
    settings: Settings | None = None,
) -> Any:
    try:
        return await session.execute(statement)
    except IntegrityError as exc:
        safe_msg = redact_secrets(str(exc), collect_redaction_secrets(settings))
        raise DocumentConflictError(
            f"Document extraction persistence conflict ({safe_msg[:300]})."
        ) from None
    except (SQLAlchemyError, PostgresError) as exc:
        safe_msg = redact_secrets(str(exc), collect_redaction_secrets(settings))
        raise DocumentDatabaseError(
            f"Document extraction database operation failed ({safe_msg[:300]})."
        ) from None


def _coerce_uuid(value: object) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _coerce_opt_uuid(value: object) -> UUID | None:
    return None if value is None else _coerce_uuid(value)


def _coerce_opt_float(value: object) -> float | None:
    return None if value is None else float(str(value))


def _row_to_extraction_out(row: Mapping[str, Any]) -> DocumentExtractionOut:
    raw_evidence = row["source_evidence"] or []
    raw_errors = row["validation_errors"] or []
    raw_warnings = row["validation_warnings"] or []
    return DocumentExtractionOut(
        id=_coerce_uuid(row["id"]),
        organization_id=_coerce_uuid(row["organization_id"]),
        document_id=_coerce_uuid(row["document_id"]),
        task_id=_coerce_opt_uuid(row["task_id"]),
        agent_run_id=_coerce_opt_uuid(row["agent_run_id"]),
        idempotency_key=str(row["idempotency_key"]),
        content_sha256=str(row["content_sha256"]),
        extractor_version=str(row["extractor_version"]),
        llm_mode=row["llm_mode"],
        model_id=row["model_id"],
        prompt_version=str(row["prompt_version"]),
        status=ExtractionStatus(row["status"]),
        doc_type=BookkeepingDocType(row["doc_type"]),
        extraction_method=ExtractionMethod(row["extraction_method"]),
        page_count=row["page_count"],
        ocr_used=bool(row["ocr_used"]),
        classification_confidence=_coerce_opt_float(row["classification_confidence"]),
        overall_confidence=_coerce_opt_float(row["overall_confidence"]),
        extracted_payload=dict(row["extracted_payload"] or {}),
        field_confidences={
            str(k): float(v) for k, v in dict(row["field_confidences"] or {}).items()
        },
        source_evidence=[FieldTrace.model_validate(item) for item in raw_evidence],
        validation_status=ExtractionValidationStatus(row["validation_status"]),
        validation_errors=[ExtractionValidationIssue.model_validate(e) for e in raw_errors],
        validation_warnings=[ExtractionValidationIssue.model_validate(w) for w in raw_warnings],
        token_usage=dict(row["token_usage"]) if row["token_usage"] is not None else None,
        attempt_count=int(row["attempt_count"]),
        error_code=row["error_code"],
        error_message=row["error_message"],
        raw_extracted_payload=(
            dict(row["raw_extracted_payload"])
            if row.get("raw_extracted_payload") is not None
            else None
        ),
        correction_history=[dict(item) for item in (row.get("correction_history") or [])],
        corrected_by=_coerce_opt_uuid(row.get("corrected_by")),
        corrected_at=row.get("corrected_at"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


async def get_client_identity(
    session: AsyncSession,
    *,
    organization_id: UUID,
    settings: Settings | None = None,
) -> Client | None:
    """Fetch active client metadata scoped strictly to organization_id."""
    stmt = select(
        clients_table.c.id,
        clients_table.c.name,
        clients_table.c.gstin,
        clients_table.c.state_code,
        clients_table.c.business_type,
        clients_table.c.filing_frequency,
        clients_table.c.is_active,
    ).where(clients_table.c.id == organization_id)
    result = await _execute_safely(session, stmt, settings=settings)
    row = result.mappings().first()
    if row is None or row["is_active"] is not True:
        return None
    return Client(
        id=_coerce_uuid(row["id"]),
        name=str(row["name"]),
        gstin=row["gstin"],
        state_code=str(row["state_code"]),
        business_type=str(row["business_type"]),
        filing_frequency=str(row["filing_frequency"]),
    )


async def get_document_extraction_by_id(
    session: AsyncSession,
    *,
    extraction_id: UUID,
    organization_id: UUID,
    settings: Settings | None = None,
) -> DocumentExtractionOut | None:
    """Fetch a single extraction record strictly scoped to organization_id."""
    stmt = select(*_EXTRACTION_COLUMNS).where(
        document_extractions_table.c.id == extraction_id,
        document_extractions_table.c.organization_id == organization_id,
    )
    result = await _execute_safely(session, stmt, settings=settings)
    row = result.mappings().first()
    return None if row is None else _row_to_extraction_out(row)


async def get_extraction_by_dedup_key(
    session: AsyncSession,
    *,
    organization_id: UUID,
    document_id: UUID,
    content_sha256: str,
    extractor_version: str,
    settings: Settings | None = None,
) -> DocumentExtractionOut | None:
    """Look up an existing extraction by (org, document, content hash, extractor version)."""
    normalized_hash = content_sha256.strip().lower()
    stmt = select(*_EXTRACTION_COLUMNS).where(
        document_extractions_table.c.organization_id == organization_id,
        document_extractions_table.c.document_id == document_id,
        document_extractions_table.c.content_sha256 == normalized_hash,
        document_extractions_table.c.extractor_version == extractor_version.strip(),
    )
    result = await _execute_safely(session, stmt, settings=settings)
    row = result.mappings().first()
    return None if row is None else _row_to_extraction_out(row)


async def list_document_extractions(
    session: AsyncSession,
    *,
    organization_id: UUID,
    document_id: UUID | None = None,
    status: ExtractionStatus | None = None,
    limit: int = 50,
    offset: int = 0,
    settings: Settings | None = None,
) -> list[DocumentExtractionOut]:
    """List tenant-scoped document extractions newest-first."""
    if not (1 <= limit <= 100) or offset < 0:
        raise BadRequestError("Pagination requires 1 <= limit <= 100 and offset >= 0.")

    filters = [document_extractions_table.c.organization_id == organization_id]
    if document_id is not None:
        filters.append(document_extractions_table.c.document_id == document_id)
    if status is not None:
        filters.append(document_extractions_table.c.status == status.value)

    stmt = (
        select(*_EXTRACTION_COLUMNS)
        .where(*filters)
        .order_by(
            document_extractions_table.c.created_at.desc(),
            document_extractions_table.c.id.desc(),
        )
        .limit(limit)
        .offset(offset)
    )
    result = await _execute_safely(session, stmt, settings=settings)
    return [_row_to_extraction_out(row) for row in result.mappings().all()]


async def _set_document_status(
    session: AsyncSession,
    *,
    document_id: UUID,
    organization_id: UUID,
    status: DocumentStatus,
    updated_at: datetime,
    settings: Settings | None = None,
) -> None:
    stmt = (
        update(documents_table)
        .where(
            documents_table.c.id == document_id,
            documents_table.c.organization_id == organization_id,
        )
        .values(status=status.value, updated_at=updated_at)
    )
    await _execute_safely(session, stmt, settings=settings)


async def create_or_claim_extraction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    document_id: UUID,
    content_sha256: str,
    extractor_version: str,
    llm_mode: str,
    model_id: str | None,
    prompt_version: str,
    extraction_method: ExtractionMethod,
    page_count: int | None,
    ocr_used: bool,
    task_id: UUID | None = None,
    agent_run_id: UUID | None = None,
    idempotency_key: str | None = None,
    force_reprocess: bool = False,
    lease_seconds: float | None = None,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> tuple[DocumentExtractionOut, bool]:
    """Atomically claim an extraction slot, return cached finished output, or report active lease.

    Uses ``INSERT ... ON CONFLICT DO NOTHING`` followed by ``SELECT ... FOR UPDATE`` so
    simultaneous initial requests never fail with an unhandled unique constraint error.

    Returns ``(extraction, acquired)``:
    - ``acquired=True``: caller now owns the active ``processing`` lease
      (at ``extraction.attempt_count``).
    - ``acquired=False`` with ``status in (completed, needs_review)``: cached result reused.
    - ``acquired=False`` with ``status == processing``: valid active lease held by another worker.
    """
    normalized_hash = content_sha256.strip().lower()
    cleaned_version = extractor_version.strip()
    canonical_key = build_extraction_idempotency_key(
        document_id=document_id,
        content_sha256=normalized_hash,
        extractor_version=cleaned_version,
    )
    resolved_key = (
        idempotency_key.strip() if idempotency_key and idempotency_key.strip() else canonical_key
    )
    effective_lease = resolve_extraction_lease_seconds(lease_seconds)
    ts = _normalize_utc(now)
    stale_cutoff = ts - timedelta(seconds=effective_lease)

    candidate_id = uuid4()
    atomic_insert = (
        pg_insert(document_extractions_table)
        .values(
            id=candidate_id,
            organization_id=organization_id,
            document_id=document_id,
            task_id=task_id,
            agent_run_id=agent_run_id,
            idempotency_key=resolved_key,
            content_sha256=normalized_hash,
            extractor_version=cleaned_version,
            llm_mode=llm_mode,
            model_id=model_id,
            prompt_version=prompt_version,
            status=ExtractionStatus.processing.value,
            doc_type=BookkeepingDocType.other.value,
            extraction_method=extraction_method.value,
            page_count=page_count,
            ocr_used=ocr_used,
            classification_confidence=None,
            overall_confidence=None,
            extracted_payload={},
            field_confidences={},
            source_evidence=[],
            validation_status=ExtractionValidationStatus.not_validated.value,
            validation_errors=[],
            validation_warnings=[],
            token_usage=None,
            attempt_count=1,
            error_code=None,
            error_message=None,
            created_at=ts,
            updated_at=ts,
        )
        .on_conflict_do_nothing()
        .returning(*_EXTRACTION_COLUMNS)
    )
    insert_res = await _execute_safely(session, atomic_insert, settings=settings)
    inserted_row = insert_res.mappings().first()
    if inserted_row is not None:
        await _set_document_status(
            session,
            document_id=document_id,
            organization_id=organization_id,
            status=DocumentStatus.processing,
            updated_at=ts,
            settings=settings,
        )
        return _row_to_extraction_out(inserted_row), True

    # Conflict occurred on initial insert; inspect the committed row under FOR UPDATE.
    existing_stmt = (
        select(*_EXTRACTION_COLUMNS)
        .where(
            document_extractions_table.c.organization_id == organization_id,
            document_extractions_table.c.document_id == document_id,
            document_extractions_table.c.content_sha256 == normalized_hash,
            document_extractions_table.c.extractor_version == cleaned_version,
        )
        .with_for_update()
    )
    existing_res = await _execute_safely(session, existing_stmt, settings=settings)
    existing_row = existing_res.mappings().first()

    if existing_row is None:
        # Conflict came from uq_document_extractions_org_idempotency with a different payload.
        by_key_stmt = (
            select(*_EXTRACTION_COLUMNS)
            .where(
                document_extractions_table.c.organization_id == organization_id,
                document_extractions_table.c.idempotency_key == resolved_key,
            )
            .with_for_update()
        )
        by_key_res = await _execute_safely(session, by_key_stmt, settings=settings)
        by_key_row = by_key_res.mappings().first()
        if by_key_row is not None:
            raise DocumentConflictError(
                "Extraction idempotency_key is already bound to another document extraction."
            )
        raise DocumentConflictError("Document extraction claim conflicted with concurrent state.")

    existing = _row_to_extraction_out(existing_row)
    if existing.status in (ExtractionStatus.completed, ExtractionStatus.needs_review) and (
        not force_reprocess
    ):
        return existing, False

    if existing.status == ExtractionStatus.processing:
        existing_updated = existing.updated_at.astimezone(UTC)
        if existing_updated > stale_cutoff:
            # Active valid lease held by another worker; return non-acquired in-progress record.
            return existing, False

    reclaim_stmt = (
        update(document_extractions_table)
        .where(
            document_extractions_table.c.id == existing.id,
            document_extractions_table.c.organization_id == organization_id,
            document_extractions_table.c.attempt_count == existing.attempt_count,
        )
        .values(
            task_id=task_id,
            agent_run_id=agent_run_id,
            llm_mode=llm_mode,
            model_id=model_id,
            prompt_version=prompt_version,
            status=ExtractionStatus.processing.value,
            extraction_method=extraction_method.value,
            page_count=page_count,
            ocr_used=ocr_used,
            attempt_count=existing.attempt_count + 1,
            error_code=None,
            error_message=None,
            updated_at=ts,
        )
        .returning(*_EXTRACTION_COLUMNS)
    )
    reclaim_res = await _execute_safely(session, reclaim_stmt, settings=settings)
    reclaim_row = reclaim_res.mappings().first()
    if reclaim_row is None:
        raise DocumentConflictError("Extraction reclaim conflicted with a newer attempt.")

    await _set_document_status(
        session,
        document_id=document_id,
        organization_id=organization_id,
        status=DocumentStatus.processing,
        updated_at=ts,
        settings=settings,
    )
    return _row_to_extraction_out(reclaim_row), True


async def complete_extraction(
    session: AsyncSession,
    *,
    extraction_id: UUID,
    organization_id: UUID,
    document_id: UUID,
    expected_attempt_count: int | None = None,
    status: ExtractionStatus,
    doc_type: BookkeepingDocType,
    extraction_method: ExtractionMethod,
    page_count: int | None,
    ocr_used: bool,
    classification_confidence: float,
    overall_confidence: float,
    extracted_payload: dict[str, Any],
    field_confidences: dict[str, float],
    source_evidence: list[FieldTrace],
    validation_status: ExtractionValidationStatus,
    validation_errors: list[ExtractionValidationIssue],
    validation_warnings: list[ExtractionValidationIssue],
    token_usage: dict[str, int] | None = None,
    settings: Settings | None = None,
) -> DocumentExtractionOut:
    """Persist completed/needs_review extraction output with optional attempt-count fencing."""
    if status not in (ExtractionStatus.completed, ExtractionStatus.needs_review):
        raise BadRequestError("complete_extraction requires completed or needs_review status.")

    ts = datetime.now(UTC)
    predicates = [
        document_extractions_table.c.id == extraction_id,
        document_extractions_table.c.organization_id == organization_id,
        document_extractions_table.c.status == ExtractionStatus.processing.value,
    ]
    if expected_attempt_count is not None:
        predicates.append(document_extractions_table.c.attempt_count == expected_attempt_count)

    stmt = (
        update(document_extractions_table)
        .where(*predicates)
        .values(
            status=status.value,
            doc_type=doc_type.value,
            extraction_method=extraction_method.value,
            page_count=page_count,
            ocr_used=ocr_used,
            classification_confidence=round(classification_confidence, 4),
            overall_confidence=round(overall_confidence, 4),
            extracted_payload=extracted_payload,
            field_confidences=field_confidences,
            source_evidence=[item.model_dump(mode="json") for item in source_evidence],
            validation_status=validation_status.value,
            validation_errors=[item.model_dump(mode="json") for item in validation_errors],
            validation_warnings=[item.model_dump(mode="json") for item in validation_warnings],
            token_usage=token_usage,
            error_code=None,
            error_message=None,
            updated_at=ts,
        )
        .returning(*_EXTRACTION_COLUMNS)
    )
    res = await _execute_safely(session, stmt, settings=settings)
    row = res.mappings().first()
    if row is None:
        raise DocumentConflictError(
            "Extraction attempt is stale or no longer owns an active processing lease."
        )

    await _set_document_status(
        session,
        document_id=document_id,
        organization_id=organization_id,
        status=DocumentStatus.processed,
        updated_at=ts,
        settings=settings,
    )
    return _row_to_extraction_out(row)


async def fail_extraction(
    session: AsyncSession,
    *,
    extraction_id: UUID,
    organization_id: UUID,
    document_id: UUID,
    error_code: str,
    error_message: str,
    expected_attempt_count: int | None = None,
    settings: Settings | None = None,
) -> DocumentExtractionOut | None:
    """Persist failed extraction status with attempt fencing; no-op if superseded."""
    ts = datetime.now(UTC)
    safe_message = redact_secrets(error_message, collect_redaction_secrets(settings))[:400]
    predicates = [
        document_extractions_table.c.id == extraction_id,
        document_extractions_table.c.organization_id == organization_id,
        document_extractions_table.c.status == ExtractionStatus.processing.value,
    ]
    if expected_attempt_count is not None:
        predicates.append(document_extractions_table.c.attempt_count == expected_attempt_count)

    stmt = (
        update(document_extractions_table)
        .where(*predicates)
        .values(
            status=ExtractionStatus.failed.value,
            error_code=error_code.strip()[:80],
            error_message=safe_message,
            updated_at=ts,
        )
        .returning(*_EXTRACTION_COLUMNS)
    )
    res = await _execute_safely(session, stmt, settings=settings)
    row = res.mappings().first()
    if row is None:
        # Superseded by a newer lease/completion; do not clobber document status.
        return None

    await _set_document_status(
        session,
        document_id=document_id,
        organization_id=organization_id,
        status=DocumentStatus.failed,
        updated_at=ts,
        settings=settings,
    )
    return _row_to_extraction_out(row)


async def get_document_extraction_row_for_update(
    session: AsyncSession,
    *,
    extraction_id: UUID,
    organization_id: UUID,
    settings: Settings | None = None,
) -> Mapping[str, Any] | None:
    """Lock and return a raw document_extractions row scoped to organization_id."""
    stmt = (
        select(*_EXTRACTION_COLUMNS)
        .where(
            document_extractions_table.c.id == extraction_id,
            document_extractions_table.c.organization_id == organization_id,
        )
        .with_for_update()
    )
    return (await _execute_safely(session, stmt, settings=settings)).mappings().first()


async def persist_corrected_extraction(
    session: AsyncSession,
    *,
    extraction_id: UUID,
    organization_id: UUID,
    doc_type: BookkeepingDocType,
    extracted_payload: dict[str, Any],
    raw_extracted_payload: dict[str, Any],
    field_confidences: dict[str, float],
    validation_status: ExtractionValidationStatus,
    validation_errors: list[ExtractionValidationIssue],
    validation_warnings: list[ExtractionValidationIssue],
    status: ExtractionStatus,
    correction_history: list[dict[str, Any]],
    corrected_by: UUID,
    corrected_at: datetime,
    settings: Settings | None = None,
) -> DocumentExtractionOut:
    """Persist corrected extraction payload and immutable correction history."""
    ts = _normalize_utc(corrected_at)
    stmt = (
        update(document_extractions_table)
        .where(
            document_extractions_table.c.id == extraction_id,
            document_extractions_table.c.organization_id == organization_id,
        )
        .values(
            doc_type=doc_type.value,
            status=status.value,
            extracted_payload=extracted_payload,
            raw_extracted_payload=raw_extracted_payload,
            field_confidences=field_confidences,
            validation_status=validation_status.value,
            validation_errors=[item.model_dump(mode="json") for item in validation_errors],
            validation_warnings=[item.model_dump(mode="json") for item in validation_warnings],
            correction_history=correction_history,
            corrected_by=corrected_by,
            corrected_at=ts,
            updated_at=ts,
        )
        .returning(*_EXTRACTION_COLUMNS)
    )
    row = (await _execute_safely(session, stmt, settings=settings)).mappings().first()
    if row is None:
        raise DocumentConflictError(f"Document extraction {extraction_id} was not found.")
    return _row_to_extraction_out(row)
