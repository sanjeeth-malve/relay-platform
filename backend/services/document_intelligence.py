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


async def list_document_extractions_for_document(
    session: AsyncSession,
    *,
    organization_id: UUID,
    document_id: UUID,
    limit: int = 50,
    offset: int = 0,
    settings: Settings | None = None,
) -> list[DocumentExtractionOut]:
    """Verify tenant document ownership and list persisted extraction attempts."""
    cfg = settings or get_settings()
    entered_in_tx = session.in_transaction()
    try:
        doc = await get_document_by_id(
            session,
            document_id=document_id,
            organization_id=organization_id,
            settings=cfg,
        )
        if doc is None:
            raise NotFoundError("The requested document could not be found.")
        return await list_document_extractions(
            session,
            organization_id=organization_id,
            document_id=document_id,
            limit=limit,
            offset=offset,
            settings=cfg,
        )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)


async def correct_document_extraction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    extraction_id: UUID,
    request: Any,
    actor_user_id: UUID,
    actor_role: str,
    settings: Settings | None = None,
    exclude_review_id: UUID | None = None,
) -> DocumentExtractionOut:
    """Apply staff corrections to an extraction, preserve provenance, and revalidate."""
    from datetime import UTC
    from decimal import Decimal

    import sqlalchemy as sa
    from pydantic import ValidationError as PydanticValidationError

    from backend.core.errors import BadRequestError, ConflictError
    from backend.db.bookkeeping.masters import (
        acquire_org_advisory_lock,
        record_audit_event,
        verify_active_actor_profile,
    )
    from backend.db.bookkeeping.tables import (
        accounting_expenses_table,
        accounting_invoices_table,
        bank_statements_table,
        bank_transactions_table,
    )
    from backend.db.document_extractions import (
        get_document_extraction_row_for_update,
        persist_corrected_extraction,
    )
    from backend.db.runtime.reviews import invalidate_unconsumed_reviews_for_entity
    from backend.db.runtime.tables import acquire_runtime_advisory_lock, review_items_table
    from backend.db.runtime.tools import record_runtime_audit_event
    from backend.schemas.accounting import AccountingInvoiceWorkflowStatus, ExpenseWorkflowStatus
    from backend.schemas.bookkeeping import (
        ExtractedBankStatementPayload,
        ExtractedInvoicePayload,
        ExtractedOtherDocumentPayload,
        ExtractedReceiptPayload,
        FieldTrace,
    )
    from backend.schemas.reviews import ExtractionCorrectionRequest

    cfg = settings or get_settings()
    corr = (
        request
        if isinstance(request, ExtractionCorrectionRequest)
        else ExtractionCorrectionRequest.model_validate(request)
    )
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="correct and revalidate document extractions",
        require_staff=True,
    )
    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )

    row = await get_document_extraction_row_for_update(
        session,
        extraction_id=extraction_id,
        organization_id=organization_id,
        settings=cfg,
    )
    if row is None:
        raise NotFoundError(f"Document extraction {extraction_id} was not found.")
    if row["status"] in (ExtractionStatus.processing.value, ExtractionStatus.failed.value):
        raise ConflictError(f"Cannot correct extraction in '{row['status']}' state.")

    inv_row = (
        (
            await session.execute(
                sa.select(accounting_invoices_table)
                .where(
                    accounting_invoices_table.c.organization_id == organization_id,
                    accounting_invoices_table.c.extraction_id == extraction_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if inv_row is not None and (
        inv_row.get("posted_journal_id") is not None
        or inv_row["workflow_status"]
        in (
            AccountingInvoiceWorkflowStatus.posted.value,
            AccountingInvoiceWorkflowStatus.partially_paid.value,
            AccountingInvoiceWorkflowStatus.paid.value,
            AccountingInvoiceWorkflowStatus.voided.value,
        )
    ):
        raise ConflictError(
            "Cannot correct document extraction because its downstream invoice is "
            "already posted or voided."
        )

    exp_row = (
        (
            await session.execute(
                sa.select(accounting_expenses_table)
                .where(
                    accounting_expenses_table.c.organization_id == organization_id,
                    accounting_expenses_table.c.extraction_id == extraction_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if exp_row is not None and (
        exp_row.get("posted_journal_id") is not None
        or exp_row["workflow_status"]
        in (ExpenseWorkflowStatus.posted.value, ExpenseWorkflowStatus.voided.value)
    ):
        raise ConflictError(
            "Cannot correct document extraction because its downstream expense is "
            "already posted or voided."
        )

    stmt_ids = list(
        (
            await session.execute(
                sa.select(bank_statements_table.c.id).where(
                    bank_statements_table.c.organization_id == organization_id,
                    bank_statements_table.c.extraction_id == extraction_id,
                )
            )
        )
        .scalars()
        .all()
    )
    if stmt_ids:
        locked_txns = (
            (
                await session.execute(
                    sa.select(
                        bank_transactions_table.c.id,
                        bank_transactions_table.c.is_reconciled,
                        bank_transactions_table.c.matched_amount,
                        bank_transactions_table.c.adjustment_journal_id,
                    )
                    .where(
                        bank_transactions_table.c.organization_id == organization_id,
                        bank_transactions_table.c.statement_id.in_(stmt_ids),
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .all()
        )
        for txn_r in locked_txns:
            if (
                bool(txn_r["is_reconciled"])
                or Decimal(str(txn_r["matched_amount"])) > Decimal("0.00")
                or txn_r.get("adjustment_journal_id") is not None
            ):
                raise ConflictError(
                    "Cannot correct bank statement extraction because imported transactions "
                    "already have active matches, adjustments, or reconciliation locks."
                )

    raw_snapshot = (
        dict(row["raw_extracted_payload"])
        if row.get("raw_extracted_payload") is not None
        else dict(row["extracted_payload"] or {})
    )
    current_doc_type = BookkeepingDocType(str(row["doc_type"]))
    target_doc_type = corr.doc_type or current_doc_type
    payload = dict(row["extracted_payload"] or {})
    changed_fields: dict[str, dict[str, Any]] = {}
    corrected_confidences = {
        str(k): float(v) for k, v in dict(row["field_confidences"] or {}).items()
    }

    def _track(path: str, before: Any, after: Any) -> None:
        changed_fields[path] = {"before": before, "after": after}
        corrected_confidences[path] = 1.0

    if corr.doc_type is not None and corr.doc_type != current_doc_type:
        _track("doc_type", current_doc_type.value, corr.doc_type.value)

    if target_doc_type in (
        BookkeepingDocType.sales_invoice,
        BookkeepingDocType.purchase_invoice,
    ):
        direction_str = (
            "sales" if target_doc_type == BookkeepingDocType.sales_invoice else "purchase"
        )
        if payload.get("direction") != direction_str:
            _track("direction", payload.get("direction"), direction_str)
            payload["direction"] = direction_str
        supplier = dict(payload.get("supplier") or {"name": "Unknown Supplier"})
        buyer = dict(payload.get("buyer") or {"name": "Unknown Buyer"})
        if corr.vendor_name is not None:
            _track("supplier.name", supplier.get("name"), corr.vendor_name)
            supplier["name"] = corr.vendor_name
        if corr.customer_name is not None:
            _track("buyer.name", buyer.get("name"), corr.customer_name)
            buyer["name"] = corr.customer_name
        if corr.party_name is not None:
            if direction_str == "purchase":
                _track("supplier.name", supplier.get("name"), corr.party_name)
                supplier["name"] = corr.party_name
            else:
                _track("buyer.name", buyer.get("name"), corr.party_name)
                buyer["name"] = corr.party_name
        if corr.supplier_gstin is not None:
            _track("supplier.gstin", supplier.get("gstin"), corr.supplier_gstin)
            supplier["gstin"] = corr.supplier_gstin
            if len(corr.supplier_gstin.strip()) >= 2 and corr.supplier_gstin[:2].isdigit():
                supplier["state_code"] = corr.supplier_gstin[:2]
        if corr.buyer_gstin is not None:
            _track("buyer.gstin", buyer.get("gstin"), corr.buyer_gstin)
            buyer["gstin"] = corr.buyer_gstin
            if len(corr.buyer_gstin.strip()) >= 2 and corr.buyer_gstin[:2].isdigit():
                buyer["state_code"] = corr.buyer_gstin[:2]
        if corr.party_gstin is not None:
            if direction_str == "purchase":
                _track("supplier.gstin", supplier.get("gstin"), corr.party_gstin)
                supplier["gstin"] = corr.party_gstin
                if len(corr.party_gstin.strip()) >= 2 and corr.party_gstin[:2].isdigit():
                    supplier["state_code"] = corr.party_gstin[:2]
            else:
                _track("buyer.gstin", buyer.get("gstin"), corr.party_gstin)
                buyer["gstin"] = corr.party_gstin
                if len(corr.party_gstin.strip()) >= 2 and corr.party_gstin[:2].isdigit():
                    buyer["state_code"] = corr.party_gstin[:2]
        payload["supplier"] = supplier
        payload["buyer"] = buyer

        simple_map: dict[str, Any] = {
            "invoice_number": corr.invoice_number,
            "invoice_date": corr.invoice_date.isoformat() if corr.invoice_date else None,
            "currency": corr.currency.upper() if corr.currency else None,
            "place_of_supply": corr.place_of_supply,
            "taxable_total": f"{corr.taxable_amount:.2f}"
            if corr.taxable_amount is not None
            else None,
            "cgst_total": f"{corr.cgst_amount:.2f}" if corr.cgst_amount is not None else None,
            "sgst_total": f"{corr.sgst_amount:.2f}" if corr.sgst_amount is not None else None,
            "igst_total": f"{corr.igst_amount:.2f}" if corr.igst_amount is not None else None,
            "grand_total": f"{corr.total_amount:.2f}" if corr.total_amount is not None else None,
            "lines": corr.line_items,
        }
        for key, new_val in simple_map.items():
            if new_val is not None:
                _track(key, payload.get(key), new_val)
                payload[key] = new_val
        if corr.invoice_date is not None:
            payload["period"] = corr.invoice_date.strftime("%Y-%m")
        try:
            inv_model = ExtractedInvoicePayload.model_validate(payload)
        except PydanticValidationError as exc:
            raise BadRequestError(f"Invalid invoice extraction correction: {exc}") from exc
        normalized_payload = inv_model.model_dump(mode="json")
        normalized_payload["direction"] = direction_str
        gemini_out = GeminiExtractionOutput(
            doc_type=target_doc_type,
            classification_confidence=float(row.get("classification_confidence") or 1.0),
            invoice=inv_model,
            field_traces=[FieldTrace.model_validate(t) for t in (row.get("source_evidence") or [])],
        )
    elif target_doc_type == BookkeepingDocType.expense_receipt:
        simple_map = {
            "merchant_name": corr.vendor_name or corr.party_name,
            "merchant_gstin": corr.supplier_gstin or corr.party_gstin,
            "receipt_number": corr.invoice_number,
            "receipt_date": corr.invoice_date.isoformat() if corr.invoice_date else None,
            "currency": corr.currency.upper() if corr.currency else None,
            "place_of_supply": corr.place_of_supply,
            "taxable_total": f"{corr.taxable_amount:.2f}"
            if corr.taxable_amount is not None
            else None,
            "cgst_total": f"{corr.cgst_amount:.2f}" if corr.cgst_amount is not None else None,
            "sgst_total": f"{corr.sgst_amount:.2f}" if corr.sgst_amount is not None else None,
            "igst_total": f"{corr.igst_amount:.2f}" if corr.igst_amount is not None else None,
            "grand_total": f"{corr.total_amount:.2f}" if corr.total_amount is not None else None,
            "lines": corr.line_items,
        }
        for key, new_val in simple_map.items():
            if new_val is not None:
                _track(key, payload.get(key), new_val)
                payload[key] = new_val
        gstin_src = corr.supplier_gstin or corr.party_gstin
        if gstin_src and len(gstin_src.strip()) >= 2 and gstin_src[:2].isdigit():
            payload["merchant_state_code"] = gstin_src[:2]
        if corr.invoice_date is not None:
            payload["period"] = corr.invoice_date.strftime("%Y-%m")
        try:
            rec_model = ExtractedReceiptPayload.model_validate(payload)
        except PydanticValidationError as exc:
            raise BadRequestError(f"Invalid expense extraction correction: {exc}") from exc
        normalized_payload = rec_model.model_dump(mode="json")
        gemini_out = GeminiExtractionOutput(
            doc_type=target_doc_type,
            classification_confidence=float(row.get("classification_confidence") or 1.0),
            expense_receipt=rec_model,
            field_traces=[FieldTrace.model_validate(t) for t in (row.get("source_evidence") or [])],
        )
    elif target_doc_type == BookkeepingDocType.bank_statement:
        simple_map = {
            "bank_name": corr.bank_name,
            "account_number_last4": corr.bank_account_number_last4,
            "statement_period_start": (
                corr.statement_period_start.isoformat() if corr.statement_period_start else None
            ),
            "statement_period_end": (
                corr.statement_period_end.isoformat() if corr.statement_period_end else None
            ),
            "opening_balance": (
                f"{corr.statement_opening_balance:.2f}"
                if corr.statement_opening_balance is not None
                else None
            ),
            "closing_balance": (
                f"{corr.statement_closing_balance:.2f}"
                if corr.statement_closing_balance is not None
                else None
            ),
            "currency": corr.currency.upper() if corr.currency else None,
            "transactions": corr.bank_transactions,
        }
        for key, new_val in simple_map.items():
            if new_val is not None:
                _track(key, payload.get(key), new_val)
                payload[key] = new_val
        try:
            bank_model = ExtractedBankStatementPayload.model_validate(payload)
        except PydanticValidationError as exc:
            raise BadRequestError(f"Invalid bank statement extraction correction: {exc}") from exc
        normalized_payload = bank_model.model_dump(mode="json")
        gemini_out = GeminiExtractionOutput(
            doc_type=target_doc_type,
            classification_confidence=float(row.get("classification_confidence") or 1.0),
            bank_statement=bank_model,
            field_traces=[FieldTrace.model_validate(t) for t in (row.get("source_evidence") or [])],
        )
    else:
        if corr.vendor_name or corr.party_name:
            summary_val = corr.vendor_name or corr.party_name
            _track("summary", payload.get("summary"), summary_val)
            payload["summary"] = summary_val
        try:
            other_model = ExtractedOtherDocumentPayload.model_validate(payload)
        except PydanticValidationError as exc:
            raise BadRequestError(f"Invalid extraction correction: {exc}") from exc
        normalized_payload = other_model.model_dump(mode="json")
        gemini_out = GeminiExtractionOutput(
            doc_type=target_doc_type,
            classification_confidence=float(row.get("classification_confidence") or 1.0),
            other=other_model,
            field_traces=[FieldTrace.model_validate(t) for t in (row.get("source_evidence") or [])],
        )

    if not changed_fields:
        raise BadRequestError("Extraction correction must alter at least one field.")

    allowed_entities = {extraction_id, row["document_id"]}
    if inv_row is not None:
        allowed_entities.add(inv_row["id"])
    if exp_row is not None:
        allowed_entities.add(exp_row["id"])
    if corr.review_item_id is not None:
        rev_row = (
            (
                await session.execute(
                    sa.select(review_items_table).where(
                        review_items_table.c.id == corr.review_item_id,
                        review_items_table.c.organization_id == organization_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if rev_row is None:
            raise NotFoundError(f"Review item {corr.review_item_id} was not found.")
        if rev_row["entity_id"] not in allowed_entities:
            raise BadRequestError(
                "Supplied review_item_id does not govern this extraction or its draft."
            )

    client_identity = await get_client_identity(
        session, organization_id=organization_id, settings=cfg
    )
    validation = validate_extracted_document(gemini_out, client=client_identity)
    effective_doc_type = validation.corrected_doc_type or target_doc_type
    new_status = (
        ExtractionStatus.completed
        if validation.validation_status == ExtractionValidationStatus.valid
        else ExtractionStatus.needs_review
    )
    now = datetime.now(UTC)
    history = list(row.get("correction_history") or [])
    history.append(
        {
            "corrected_by": str(actor_user_id),
            "actor_role": actor_role,
            "reason": corr.reason,
            "corrected_at": now.isoformat(),
            "previous_validation_status": str(row["validation_status"]),
            "new_validation_status": validation.validation_status.value,
            "changed_fields": changed_fields,
            "review_item_id": str(corr.review_item_id) if corr.review_item_id else None,
        }
    )

    updated_out = await persist_corrected_extraction(
        session,
        extraction_id=extraction_id,
        organization_id=organization_id,
        doc_type=effective_doc_type,
        extracted_payload=normalized_payload,
        raw_extracted_payload=raw_snapshot,
        field_confidences=corrected_confidences,
        validation_status=validation.validation_status,
        validation_errors=validation.errors,
        validation_warnings=validation.warnings,
        status=new_status,
        correction_history=history,
        corrected_by=actor_user_id,
        corrected_at=now,
        settings=cfg,
    )

    if inv_row is not None:
        await session.execute(
            sa.update(accounting_invoices_table)
            .where(
                accounting_invoices_table.c.id == inv_row["id"],
                accounting_invoices_table.c.organization_id == organization_id,
            )
            .values(
                workflow_status=AccountingInvoiceWorkflowStatus.needs_review.value,
                reviewed_by=None,
                reviewed_at=None,
                updated_at=now,
            )
        )
        await invalidate_unconsumed_reviews_for_entity(
            session,
            organization_id=organization_id,
            entity_type="accounting_invoice",
            entity_id=inv_row["id"],
            action_type="bookkeeping.post_invoice",
            reason="source_extraction_corrected",
            actor_user_id=actor_user_id,
        )
    if exp_row is not None:
        await session.execute(
            sa.update(accounting_expenses_table)
            .where(
                accounting_expenses_table.c.id == exp_row["id"],
                accounting_expenses_table.c.organization_id == organization_id,
            )
            .values(
                workflow_status=ExpenseWorkflowStatus.needs_review.value,
                updated_at=now,
            )
        )
        await invalidate_unconsumed_reviews_for_entity(
            session,
            organization_id=organization_id,
            entity_type="accounting_expense",
            entity_id=exp_row["id"],
            action_type="bookkeeping.post_expense",
            reason="source_extraction_corrected",
            actor_user_id=actor_user_id,
        )

    await invalidate_unconsumed_reviews_for_entity(
        session,
        organization_id=organization_id,
        entity_type="document_extraction",
        entity_id=extraction_id,
        reason="extraction_corrected",
        actor_user_id=actor_user_id,
        exclude_review_id=exclude_review_id,
    )

    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="extraction.corrected",
        entity_type="document_extraction",
        entity_id=extraction_id,
        details={
            "reason": corr.reason,
            "changed_fields": sorted(changed_fields.keys()),
            "validation_status": validation.validation_status.value,
        },
    )
    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        task_id=updated_out.task_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="extraction.corrected",
        entity_type="document_extraction",
        entity_id=extraction_id,
        details={
            "reason": corr.reason,
            "changed_fields": sorted(changed_fields.keys()),
            "validation_status": validation.validation_status.value,
        },
    )
    return updated_out
