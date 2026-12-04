"""Document service layer coordinating validation, private Storage, and PostgreSQL metadata."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from asyncpg import PostgresError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import InternalServerError, NotFoundError
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets
from backend.db.documents import (
    DocumentConflictError,
    DocumentDatabaseError,
    build_document_storage_path,
    count_documents,
    create_document,
    get_document_by_id,
    list_documents,
    verify_active_client_and_uploader,
)
from backend.integrations.supabase_storage import (
    DEFAULT_SIGNED_URL_TTL_SECONDS,
    SupabaseStorageClient,
)
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import DocumentKind, DocumentStatus, Role
from backend.schemas.shared.pagination import PaginatedResponse
from backend.services.document_validation import validate_document_upload

logger = logging.getLogger(__name__)


class DocumentTransactionError(InternalServerError):
    """Raised when a session is already in a transaction that the service cannot safely manage."""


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


def _collect_secrets(settings: Settings) -> list[str]:
    return collect_redaction_secrets(settings)


def _sanitize_commit_exception(exc: Exception, secrets: list[str]) -> Exception:
    if isinstance(exc, IntegrityError):
        safe_msg = redact_secrets(str(exc), secrets)
        return DocumentConflictError(f"Document persistence conflict ({safe_msg[:300]}).")
    if isinstance(exc, (SQLAlchemyError, PostgresError)):
        safe_msg = redact_secrets(str(exc), secrets)
        return DocumentDatabaseError(f"Document database commit failed ({safe_msg[:300]}).")
    return exc


async def _end_autobegun_read_tx(session: AsyncSession, *, entered_in_tx: bool) -> None:
    if not entered_in_tx and session.in_transaction():
        await session.rollback()


async def _compensate_storage_delete(
    storage: SupabaseStorageClient,
    *,
    storage_path: str,
    secrets: list[str],
) -> None:
    try:
        await storage.delete_object(storage_path)
    except Exception as cleanup_exc:
        safe_detail = redact_secrets(str(cleanup_exc) or cleanup_exc.__class__.__name__, secrets)
        logger.warning(
            "Best-effort Supabase Storage cleanup failed for %s (%s).",
            storage_path,
            safe_detail[:300],
        )


async def upload_document(
    session: AsyncSession,
    *,
    organization_id: UUID,
    uploader_user_id: UUID,
    uploader_role: Role,
    kind: DocumentKind,
    filename: str | None,
    content_type: str | None,
    content: bytes,
    storage_client: SupabaseStorageClient | None = None,
    settings: Settings | None = None,
) -> DocumentOut:
    """Validate upload, write private Storage object, and atomically persist metadata."""
    if session.in_transaction():
        raise DocumentTransactionError(
            "Document upload requires a session without an active caller transaction."
        )

    cfg = settings or get_settings()
    secrets = _collect_secrets(cfg)

    validated = validate_document_upload(
        filename=filename,
        content_type=content_type,
        content=content,
    )
    doc_id = uuid4()

    # Preflight active organization/uploader check in a short read transaction,
    # then close that transaction before making any Storage HTTP request.
    try:
        await verify_active_client_and_uploader(
            session,
            organization_id=organization_id,
            uploader_user_id=uploader_user_id,
            uploader_role=uploader_role,
            settings=cfg,
        )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=False)

    storage_path = build_document_storage_path(
        db_schema=cfg.DB_SCHEMA,
        organization_id=organization_id,
        document_id=doc_id,
        filename=validated.sanitized_filename,
    )

    async with _use_storage_client(storage_client, cfg) as storage:
        await storage.upload_object(storage_path, validated.content, validated.content_type)

        try:
            async with session.begin():
                return await create_document(
                    session,
                    organization_id=organization_id,
                    uploader_user_id=uploader_user_id,
                    uploader_role=uploader_role,
                    kind=kind,
                    storage_path=storage_path,
                    original_filename=validated.sanitized_filename,
                    content_type=validated.content_type,
                    size_bytes=validated.size_bytes,
                    document_id=doc_id,
                    settings=cfg,
                )
        except Exception as db_exc:
            sanitized_exc = _sanitize_commit_exception(db_exc, secrets)
            await _compensate_storage_delete(
                storage,
                storage_path=storage_path,
                secrets=secrets,
            )
            if sanitized_exc is not db_exc:
                raise sanitized_exc from None
            raise


async def list_client_documents(
    session: AsyncSession,
    *,
    organization_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: Role | None = None,
    limit: int = 50,
    offset: int = 0,
    kind: DocumentKind | None = None,
    status: DocumentStatus | None = None,
    settings: Settings | None = None,
) -> PaginatedResponse[DocumentOut]:
    """List tenant-scoped documents with pagination counts and no signed URLs."""
    cfg = settings or get_settings()
    entered_in_tx = session.in_transaction()
    try:
        if actor_user_id is not None and actor_role is not None:
            await verify_active_client_and_uploader(
                session,
                organization_id=organization_id,
                uploader_user_id=actor_user_id,
                uploader_role=actor_role,
                settings=cfg,
            )
        items = await list_documents(
            session,
            organization_id=organization_id,
            limit=limit,
            offset=offset,
            kind=kind,
            status=status,
            settings=cfg,
        )
        total = await count_documents(
            session,
            organization_id=organization_id,
            kind=kind,
            status=status,
            settings=cfg,
        )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

    return PaginatedResponse[DocumentOut](
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )


async def get_document_detail(
    session: AsyncSession,
    *,
    document_id: UUID,
    organization_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: Role | None = None,
    expires_in: int = DEFAULT_SIGNED_URL_TTL_SECONDS,
    storage_client: SupabaseStorageClient | None = None,
    settings: Settings | None = None,
) -> DocumentOut:
    """Retrieve a tenant-scoped document and attach a short-lived private signed download URL."""
    cfg = settings or get_settings()
    entered_in_tx = session.in_transaction()
    try:
        if actor_user_id is not None and actor_role is not None:
            await verify_active_client_and_uploader(
                session,
                organization_id=organization_id,
                uploader_user_id=actor_user_id,
                uploader_role=actor_role,
                settings=cfg,
            )
        doc = await get_document_by_id(
            session,
            document_id=document_id,
            organization_id=organization_id,
            settings=cfg,
        )
    finally:
        await _end_autobegun_read_tx(session, entered_in_tx=entered_in_tx)

    if doc is None:
        raise NotFoundError("The requested document could not be found.")

    async with _use_storage_client(storage_client, cfg) as storage:
        signed_url = await storage.create_signed_url(doc.storage_path, expires_in=expires_in)

    return doc.model_copy(update={"download_url": signed_url})
