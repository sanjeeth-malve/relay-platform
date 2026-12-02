"""Independent Bookkeeping Phase 2 document intelligence orchestration service."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from typing import Any
from uuid import UUID

from asyncpg import PostgresError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import NotFoundError, RelayError
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets
from backend.db.document_extractions import (
    complete_extraction,
    create_or_claim_extraction,
    fail_extraction,
    get_client_identity,
    get_document_extraction_by_id,
    list_document_extractions,
)
from backend.db.documents import (
    DocumentConflictError,
    DocumentDatabaseError,
    InactiveOrganizationError,
    _validate_document_storage_path,
    get_document_by_id,
)
from backend.integrations.supabase_storage import SupabaseStorageClient
from backend.rules.bookkeeping.validation import (
    compute_overall_confidence,
    validate_extracted_document,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    DocumentExtractionOut,
    DocumentIntelligenceResult,
    ExtractionMethod,
    ExtractionStatus,
    ExtractionValidationStatus,
    GeminiExtractionOutput,
)
from backend.services.document_extractors import (
    DocumentExtractor,
    resolve_document_extractor,
)
from backend.services.document_parsing import compute_sha256, parse_document_bytes
from backend.services.document_validation import MAX_UPLOAD_BYTES
from backend.services.documents import DocumentTransactionError, _end_autobegun_read_tx

logger = logging.getLogger(__name__)

DEFAULT_EXTRACTOR_VERSION = "bookkeeping_v1"


@asynccontextmanager
async def _use_storage_client(
    storage_client: SupabaseStorageClient | None,
    settings: Settings,
) -> AsyncIterator[SupabaseStorageClient]:
    if storage_client is not None:
        yield storage_client
        return
    async with SupabaseStorageClient(settings) as owned_client:
        yield owned_client


def _sanitize_db_exception(exc: Exception, secrets: list[str]) -> Exception:
    if isinstance(exc, IntegrityError):
        safe_msg = redact_secrets(str(exc), secrets)
        return DocumentConflictError(
            f"Document extraction persistence conflict ({safe_msg[:300]})."
        )
    if isinstance(exc, (SQLAlchemyError, PostgresError)):
        safe_msg = redact_secrets(str(exc), secrets)
        return DocumentDatabaseError(
            f"Document extraction database operation failed ({safe_msg[:300]})."
        )
    return exc


def _extract_structured_payload_dict(
    doc_type: BookkeepingDocType,
    output: GeminiExtractionOutput,
) -> dict[str, Any]:
    if doc_type in (BookkeepingDocType.sales_invoice, BookkeepingDocType.purchase_invoice):
        if output.invoice is not None:
            data = output.invoice.model_dump(mode="json")
            data["direction"] = (
                "sales" if doc_type == BookkeepingDocType.sales_invoice else "purchase"
            )
            return data
        return {}
    if doc_type == BookkeepingDocType.expense_receipt:
        return output.expense_receipt.model_dump(mode="json") if output.expense_receipt else {}
    if doc_type == BookkeepingDocType.bank_statement:
        return output.bank_statement.model_dump(mode="json") if output.bank_statement else {}
    return output.other.model_dump(mode="json") if output.other else {}


async def _record_failure_safely(
    session: AsyncSession,
    *,
    extraction_id: UUID,
    organization_id: UUID,
    document_id: UUID,
    error_code: str,
    error_message: str,
    expected_attempt_count: int | None,
    settings: Settings,
    secrets: list[str],
) -> None:
    try:
        async with session.begin():
            await fail_extraction(
                session,
                extraction_id=extraction_id,
                organization_id=organization_id,
                document_id=document_id,
                expected_attempt_count=expected_attempt_count,
                error_code=error_code,
                error_message=error_message,
                settings=settings,
            )
    except Exception as cleanup_exc:
        safe_detail = redact_secrets(str(cleanup_exc) or cleanup_exc.__class__.__name__, secrets)
        logger.warning(
            "Failed to record document extraction failure state for %s (%s).",
            extraction_id,
            safe_detail[:300],
        )


async def analyze_and_persist_document(
    session: AsyncSession,
    *,
    organization_id: UUID,
    document_id: UUID,
    extractor_version: str = DEFAULT_EXTRACTOR_VERSION,
    force_reprocess: bool = False,
    task_id: UUID | None = None,
    agent_run_id: UUID | None = None,
    idempotency_key: str | None = None,
    lease_seconds: float | None = None,
    now: datetime | None = None,
    storage_client: SupabaseStorageClient | None = None,
    extractor: DocumentExtractor | None = None,
    settings: Settings | None = None,
) -> DocumentIntelligenceResult:
    """Run document intelligence: load, parse, classify/extract, validate, and persist."""
    if session.in_transaction():
        raise DocumentTransactionError(
            "Document intelligence requires a session without an active caller transaction."
        )

    cfg = settings or get_settings()
    secrets = collect_redaction_secrets(cfg)

    # 1. Preflight tenant-scoped metadata & client context read (closes tx before HTTP I/O).
    try:
        doc = await get_document_by_id(
            session,
            document_id=document_id,
            organization_id=organization_id,
            settings=cfg,
        )
        if doc is None:
            raise NotFoundError("The requested document could not be found.")
        clean_path = _validate_document_storage_path(
            storage_path=doc.storage_path,
            organization_id=organization_id,
            document_id=document_id,
        )
        client_identity = await get_client_identity(
            session,
            organization_id=organization_id,
            settings=cfg,
        )
        if client_identity is None:
            raise InactiveOrganizationError(
                "Target client organization does not exist or is inactive."
            )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=False)

    # 2. Load raw bytes securely from private authenticated Storage outside any DB tx.
    async with _use_storage_client(storage_client, cfg) as storage:
        downloaded = await storage.download_object(clean_path, max_bytes=MAX_UPLOAD_BYTES)

    content_sha256 = compute_sha256(downloaded.content)
    provider, llm_mode, model_id, prompt_version = resolve_document_extractor(
        cfg,
        extractor=extractor,
    )
    initial_method = ExtractionMethod.fake if llm_mode == "fake" else ExtractionMethod.pdf_text

    # 3. Atomically claim extraction slot, reuse cached finished output, or detect active lease.
    try:
        async with session.begin():
            claimed, acquired = await create_or_claim_extraction(
                session,
                organization_id=organization_id,
                document_id=document_id,
                content_sha256=content_sha256,
                extractor_version=extractor_version,
                llm_mode=llm_mode,
                model_id=model_id,
                prompt_version=prompt_version,
                extraction_method=initial_method,
                page_count=None,
                ocr_used=False,
                task_id=task_id,
                agent_run_id=agent_run_id,
                idempotency_key=idempotency_key,
                force_reprocess=force_reprocess,
                lease_seconds=lease_seconds,
                now=now,
                settings=cfg,
            )
    except Exception as exc:
        sanitized = _sanitize_db_exception(exc, secrets)
        if sanitized is not exc:
            raise sanitized from None
        raise

    if not acquired:
        if claimed.status == ExtractionStatus.processing:
            return DocumentIntelligenceResult(
                extraction=claimed,
                reused_cached=False,
                in_progress=True,
            )
        return DocumentIntelligenceResult(
            extraction=claimed,
            reused_cached=True,
            in_progress=False,
        )

    # 4. Parse, classify/extract, and deterministically validate outside any DB transaction.
    parsed_page_count: int | None = None
    parsed_ocr_used = False
    final_method = initial_method

    try:
        parsed = await parse_document_bytes(
            downloaded.content,
            expected_content_type=doc.content_type or downloaded.content_type,
        )
        parsed_page_count = parsed.page_count
        parsed_ocr_used = parsed.ocr_used
        final_method = parsed.extraction_method

        raw_result = await provider.extract(
            parsed,
            document=doc,
            client_context=client_identity,
        )
        validation = validate_extracted_document(
            raw_result.output,
            client=client_identity,
            text_truncated=parsed.text_truncated,
            truncated_pages=parsed.truncated_page_numbers,
        )
        effective_doc_type = validation.corrected_doc_type or raw_result.output.doc_type
        overall_confidence = compute_overall_confidence(raw_result.output)
        field_confidences = {
            trace.field_path: round(trace.confidence, 4) for trace in raw_result.output.field_traces
        }
        extracted_payload = _extract_structured_payload_dict(effective_doc_type, raw_result.output)
        final_status = (
            ExtractionStatus.completed
            if validation.validation_status == ExtractionValidationStatus.valid
            else ExtractionStatus.needs_review
        )
    except asyncio.CancelledError:
        with suppress(Exception):
            await asyncio.shield(
                _record_failure_safely(
                    session,
                    extraction_id=claimed.id,
                    organization_id=organization_id,
                    document_id=document_id,
                    expected_attempt_count=claimed.attempt_count,
                    error_code="EXTRACTION_CANCELLED",
                    error_message="Document extraction task was cancelled before completion.",
                    settings=cfg,
                    secrets=secrets,
                )
            )
        raise
    except RelayError as err:
        await _record_failure_safely(
            session,
            extraction_id=claimed.id,
            organization_id=organization_id,
            document_id=document_id,
            expected_attempt_count=claimed.attempt_count,
            error_code=err.code,
            error_message=err.message,
            settings=cfg,
            secrets=secrets,
        )
        raise
    except Exception as exc:
        safe_msg = redact_secrets(str(exc) or exc.__class__.__name__, secrets)[:300]
        await _record_failure_safely(
            session,
            extraction_id=claimed.id,
            organization_id=organization_id,
            document_id=document_id,
            expected_attempt_count=claimed.attempt_count,
            error_code="EXTRACTION_UNEXPECTED_ERROR",
            error_message=safe_msg,
            settings=cfg,
            secrets=secrets,
        )
        raise

    # 5. Persist extraction result and update documents.status atomically under attempt fence.
    try:
        async with session.begin():
            persisted = await complete_extraction(
                session,
                extraction_id=claimed.id,
                organization_id=organization_id,
                document_id=document_id,
                expected_attempt_count=claimed.attempt_count,
                status=final_status,
                doc_type=effective_doc_type,
                extraction_method=final_method,
                page_count=parsed_page_count,
                ocr_used=parsed_ocr_used,
                classification_confidence=raw_result.output.classification_confidence,
                overall_confidence=overall_confidence,
                extracted_payload=extracted_payload,
                field_confidences=field_confidences,
                source_evidence=raw_result.output.field_traces,
                validation_status=validation.validation_status,
                validation_errors=validation.errors,
                validation_warnings=validation.warnings,
                token_usage=raw_result.token_usage,
                settings=cfg,
            )
    except DocumentConflictError:
        # Attempt was superseded after lease expiry; preserve newer attempt's state cleanly.
        raise
    except Exception as exc:
        sanitized = _sanitize_db_exception(exc, secrets)
        err_code = (
            sanitized.code if isinstance(sanitized, RelayError) else "EXTRACTION_PERSIST_ERROR"
        )
        err_msg = (
            sanitized.message
            if isinstance(sanitized, RelayError)
            else redact_secrets(str(exc) or exc.__class__.__name__, secrets)[:300]
        )
        await _record_failure_safely(
            session,
            extraction_id=claimed.id,
            organization_id=organization_id,
            document_id=document_id,
            expected_attempt_count=claimed.attempt_count,
            error_code=err_code,
            error_message=err_msg,
            settings=cfg,
            secrets=secrets,
        )
        if sanitized is not exc:
            raise sanitized from None
        raise

    return DocumentIntelligenceResult(
        extraction=persisted,
        reused_cached=False,
        in_progress=False,
    )


async def get_extraction_detail(
    session: AsyncSession,
    *,
    extraction_id: UUID,
    organization_id: UUID,
    settings: Settings | None = None,
) -> DocumentExtractionOut:
    """Retrieve a tenant-scoped document extraction record cleanly closing read tx."""
    cfg = settings or get_settings()
    entered_in_tx = session.in_transaction()
    try:
        row = await get_document_extraction_by_id(
            session,
            extraction_id=extraction_id,
            organization_id=organization_id,
            settings=cfg,
        )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

    if row is None:
        raise NotFoundError("The requested document extraction could not be found.")
    return row


async def list_client_extractions(
    session: AsyncSession,
    *,
    organization_id: UUID,
    document_id: UUID | None = None,
    status: ExtractionStatus | None = None,
    limit: int = 50,
    offset: int = 0,
    settings: Settings | None = None,
) -> list[DocumentExtractionOut]:
    """List tenant-scoped document extractions cleanly closing read tx."""
    cfg = settings or get_settings()
    entered_in_tx = session.in_transaction()
    try:
        return await list_document_extractions(
            session,
            organization_id=organization_id,
            document_id=document_id,
            status=status,
            limit=limit,
            offset=offset,
            settings=cfg,
        )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)
