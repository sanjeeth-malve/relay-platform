"""SQLAlchemy Core async repository for tenant-scoped document metadata."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from asyncpg import PostgresError
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    ColumnElement,
    DateTime,
    ForeignKey,
    MetaData,
    Table,
    Text,
    func,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings, validate_db_schema
from backend.core.errors import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    ServiceUnavailableError,
)
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets
from backend.integrations.supabase_storage import StoragePathError, normalize_object_path
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import DocumentKind, DocumentStatus, Role
from backend.services.document_validation import sanitize_filename

_METADATA = MetaData()

clients_table = Table(
    "clients",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("name", Text, nullable=False),
    Column("gstin", Text, nullable=True),
    Column("state_code", Text, nullable=False),
    Column("business_type", Text, nullable=False),
    Column("filing_frequency", Text, nullable=False),
    Column("is_active", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

user_profiles_table = Table(
    "user_profiles",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column(
        "organization_id",
        PG_UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("role", Text, nullable=False),
    Column("display_name", Text, nullable=True),
    Column("email", Text, nullable=True),
    Column("is_active", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

documents_table = Table(
    "documents",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column(
        "organization_id",
        PG_UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("client_uploaded_by", PG_UUID(as_uuid=True), nullable=True),
    Column("client_uploader_role", Text, nullable=True),
    Column("staff_uploaded_by", PG_UUID(as_uuid=True), nullable=True),
    Column("staff_uploader_role", Text, nullable=True),
    Column("kind", Text, nullable=False),
    Column("storage_path", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("original_filename", Text, nullable=True),
    Column("content_type", Text, nullable=True),
    Column("size_bytes", BigInteger, nullable=True),
    Column("uploaded_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

_DOCUMENT_OUT_COLUMNS = (
    documents_table.c.id,
    documents_table.c.organization_id,
    documents_table.c.kind,
    documents_table.c.storage_path,
    documents_table.c.status,
    documents_table.c.original_filename,
    documents_table.c.content_type,
    documents_table.c.size_bytes,
    documents_table.c.uploaded_at,
)


class InactiveOrganizationError(ForbiddenError):
    """Raised when the target organization does not exist or is inactive."""


class InactiveUploaderError(ForbiddenError):
    """Raised when the uploader profile is missing, inactive, or scope-mismatched."""


class DocumentConflictError(ConflictError):
    """Raised when a document database insert violates uniqueness or FK integrity."""


class DocumentDatabaseError(ServiceUnavailableError):
    """Raised when a database query fails, with credentials redacted."""


def build_document_storage_path(
    *,
    db_schema: str,
    organization_id: UUID,
    document_id: UUID,
    filename: str,
) -> str:
    """Construct and validate the canonical private Storage path for a document."""
    validated_schema = validate_db_schema(db_schema)
    safe_name = sanitize_filename(filename)
    return normalize_object_path(f"{validated_schema}/{organization_id}/{document_id}/{safe_name}")


def _validate_document_storage_path(
    *,
    storage_path: str,
    organization_id: UUID,
    document_id: UUID,
) -> str:
    clean_path = normalize_object_path(storage_path)
    parts = clean_path.split("/")
    if len(parts) != 4:
        raise StoragePathError(
            "Document storage_path must match <db_schema>/<organization_id>/<document_id>/<file>."
        )
    schema_part, org_part, doc_part, _filename_part = parts
    try:
        validate_db_schema(schema_part)
    except ValueError:
        raise StoragePathError("Document storage_path contains an invalid schema prefix.") from None
    if org_part != str(organization_id) or doc_part != str(document_id):
        raise StoragePathError(
            "Document storage_path must match the caller organization_id and generated document_id."
        )
    return clean_path


def _collect_redaction_secrets(settings: Settings | None = None) -> list[str]:
    return collect_redaction_secrets(settings)


async def _execute_safely(
    session: AsyncSession,
    statement: Any,
    *,
    settings: Settings | None = None,
) -> Any:
    try:
        return await session.execute(statement)
    except IntegrityError as exc:
        safe_msg = redact_secrets(str(exc), _collect_redaction_secrets(settings))
        raise DocumentConflictError(f"Document persistence conflict ({safe_msg[:300]}).") from None
    except (SQLAlchemyError, PostgresError) as exc:
        safe_msg = redact_secrets(str(exc), _collect_redaction_secrets(settings))
        raise DocumentDatabaseError(
            f"Document database operation failed ({safe_msg[:300]})."
        ) from None


def _coerce_uuid(value: object) -> UUID:
    if isinstance(value, UUID):
        return value
    return UUID(str(value))


def _row_to_document_out(row: Mapping[str, Any]) -> DocumentOut:
    return DocumentOut(
        id=_coerce_uuid(row["id"]),
        client_id=_coerce_uuid(row["organization_id"]),
        kind=DocumentKind(row["kind"]),
        storage_path=str(row["storage_path"]),
        status=DocumentStatus(row["status"]),
        original_filename=row["original_filename"],
        content_type=row["content_type"],
        size_bytes=row["size_bytes"],
        uploaded_at=row["uploaded_at"],
        download_url=None,
    )


def _resolve_uploader_columns(
    *,
    uploader_user_id: UUID,
    uploader_role: Role,
) -> tuple[UUID | None, str | None, UUID | None, str | None]:
    if uploader_role == Role.client:
        return uploader_user_id, Role.client.value, None, None
    return None, None, uploader_user_id, uploader_role.value


def _build_document_filters(
    *,
    organization_id: UUID,
    kind: DocumentKind | None = None,
    status: DocumentStatus | None = None,
) -> list[ColumnElement[bool]]:
    predicates: list[ColumnElement[bool]] = [
        documents_table.c.organization_id == organization_id,
    ]
    if kind is not None:
        predicates.append(documents_table.c.kind == kind.value)
    if status is not None:
        predicates.append(documents_table.c.status == status.value)
    return predicates


async def verify_active_client_and_uploader(
    session: AsyncSession,
    *,
    organization_id: UUID,
    uploader_user_id: UUID,
    uploader_role: Role,
    settings: Settings | None = None,
) -> None:
    """Verify target organization and uploader profile exist, are active, and match scope."""
    client_stmt = select(clients_table.c.id, clients_table.c.is_active).where(
        clients_table.c.id == organization_id
    )
    client_result = await _execute_safely(session, client_stmt, settings=settings)
    client_row = client_result.mappings().first()
    if client_row is None or client_row["is_active"] is not True:
        raise InactiveOrganizationError("Target client organization does not exist or is inactive.")

    profile_stmt = select(
        user_profiles_table.c.id,
        user_profiles_table.c.organization_id,
        user_profiles_table.c.role,
        user_profiles_table.c.is_active,
    ).where(user_profiles_table.c.id == uploader_user_id)
    profile_result = await _execute_safely(session, profile_stmt, settings=settings)
    profile_row = profile_result.mappings().first()
    if profile_row is None or profile_row["is_active"] is not True:
        raise InactiveUploaderError("Uploader user profile does not exist or is inactive.")

    if profile_row["role"] != uploader_role.value:
        raise InactiveUploaderError(
            "Uploader profile role does not match authenticated caller role."
        )

    profile_org = (
        _coerce_uuid(profile_row["organization_id"])
        if profile_row["organization_id"] is not None
        else None
    )
    if uploader_role == Role.client:
        if profile_org != organization_id:
            raise InactiveUploaderError(
                "Client uploader profile does not belong to target organization."
            )
    elif profile_org is not None:
        raise InactiveUploaderError(
            "Staff uploader profile must be global (organization_id must be NULL)."
        )


async def create_document(
    session: AsyncSession,
    *,
    organization_id: UUID,
    uploader_user_id: UUID,
    uploader_role: Role,
    kind: DocumentKind,
    storage_path: str | None = None,
    original_filename: str | None = None,
    content_type: str | None = None,
    size_bytes: int | None = None,
    document_id: UUID | None = None,
    uploaded_at: datetime | None = None,
    db_schema: str | None = None,
    settings: Settings | None = None,
) -> DocumentOut:
    """Validate actor/path invariants and insert document metadata without committing."""
    if size_bytes is not None and size_bytes < 0:
        raise BadRequestError("Document size_bytes must be non-negative.")

    doc_id = document_id if document_id is not None else uuid4()
    if storage_path is None:
        cfg = settings or get_settings()
        target_schema = db_schema if db_schema is not None else cfg.DB_SCHEMA
        clean_path = build_document_storage_path(
            db_schema=target_schema,
            organization_id=organization_id,
            document_id=doc_id,
            filename=original_filename or "upload.bin",
        )
    else:
        if document_id is None:
            raise StoragePathError(
                "Explicit storage_path requires passing its matching generated document_id."
            )
        clean_path = _validate_document_storage_path(
            storage_path=storage_path,
            organization_id=organization_id,
            document_id=doc_id,
        )

    await verify_active_client_and_uploader(
        session,
        organization_id=organization_id,
        uploader_user_id=uploader_user_id,
        uploader_role=uploader_role,
        settings=settings,
    )

    if uploaded_at is not None:
        if uploaded_at.tzinfo is None or uploaded_at.utcoffset() is None:
            raise BadRequestError("uploaded_at must be timezone-aware.")
        ts = uploaded_at.astimezone(UTC)
    else:
        ts = datetime.now(UTC)

    client_up, client_role, staff_up, staff_role = _resolve_uploader_columns(
        uploader_user_id=uploader_user_id,
        uploader_role=uploader_role,
    )
    safe_filename = sanitize_filename(original_filename) if original_filename is not None else None

    stmt = (
        insert(documents_table)
        .values(
            id=doc_id,
            organization_id=organization_id,
            client_uploaded_by=client_up,
            client_uploader_role=client_role,
            staff_uploaded_by=staff_up,
            staff_uploader_role=staff_role,
            kind=kind.value,
            storage_path=clean_path,
            status=DocumentStatus.uploaded.value,
            original_filename=safe_filename,
            content_type=content_type,
            size_bytes=size_bytes,
            uploaded_at=ts,
            created_at=ts,
            updated_at=ts,
        )
        .returning(*_DOCUMENT_OUT_COLUMNS)
    )
    result = await _execute_safely(session, stmt, settings=settings)
    row = result.mappings().one()
    return _row_to_document_out(row)


async def get_document_by_id(
    session: AsyncSession,
    *,
    document_id: UUID,
    organization_id: UUID,
    settings: Settings | None = None,
) -> DocumentOut | None:
    """Fetch a single document strictly scoped to organization_id."""
    stmt = select(*_DOCUMENT_OUT_COLUMNS).where(
        documents_table.c.id == document_id,
        documents_table.c.organization_id == organization_id,
    )
    result = await _execute_safely(session, stmt, settings=settings)
    row = result.mappings().first()
    if row is None:
        return None
    return _row_to_document_out(row)


async def list_documents(
    session: AsyncSession,
    *,
    organization_id: UUID,
    limit: int = 50,
    offset: int = 0,
    kind: DocumentKind | None = None,
    status: DocumentStatus | None = None,
    settings: Settings | None = None,
) -> list[DocumentOut]:
    """List tenant-scoped documents ordered newest-first with pagination and filters."""
    if not (1 <= limit <= 100) or offset < 0:
        raise BadRequestError("Pagination requires 1 <= limit <= 100 and offset >= 0.")

    filters = _build_document_filters(
        organization_id=organization_id,
        kind=kind,
        status=status,
    )
    stmt = (
        select(*_DOCUMENT_OUT_COLUMNS)
        .where(*filters)
        .order_by(documents_table.c.created_at.desc(), documents_table.c.id.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await _execute_safely(session, stmt, settings=settings)
    return [_row_to_document_out(row) for row in result.mappings().all()]


async def count_documents(
    session: AsyncSession,
    *,
    organization_id: UUID,
    kind: DocumentKind | None = None,
    status: DocumentStatus | None = None,
    settings: Settings | None = None,
) -> int:
    """Count tenant-scoped documents matching optional kind and status filters."""
    filters = _build_document_filters(
        organization_id=organization_id,
        kind=kind,
        status=status,
    )
    stmt = select(func.count()).select_from(documents_table).where(*filters)
    result = await _execute_safely(session, stmt, settings=settings)
    return int(result.scalar_one())
