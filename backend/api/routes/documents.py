"""Document upload, listing, and detail API routes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    AuthContext,
    RequestScopeInput,
    get_current_user,
    get_request_scope_input,
    resolve_scoped_organization_id,
)
from backend.core.config import Settings, get_settings
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import SupabaseStorageClient
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import (
    DocumentKind,
    DocumentStatus,
    SupportedDocumentKind,
)
from backend.schemas.shared.pagination import PaginatedResponse
from backend.services.document_validation import MAX_UPLOAD_BYTES
from backend.services.documents import (
    get_document_detail,
    list_client_documents,
)
from backend.services.documents import (
    upload_document as upload_document_service,
)

router = APIRouter(prefix="/documents", tags=["documents"])

_UPLOAD_READ_CHUNK_BYTES = 1024 * 1024  # 1 MiB


async def get_storage_client(
    settings: Settings = Depends(get_settings),
) -> AsyncIterator[SupabaseStorageClient]:
    """Yield a request-scoped Supabase Storage client and close it cleanly."""
    async with SupabaseStorageClient(settings) as storage_client:
        yield storage_client


async def _read_bounded_upload(
    file: UploadFile,
    *,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> bytes:
    """Read uploaded bytes up to max_bytes + 1 and always close the UploadFile."""
    limit = max_bytes + 1
    chunks: list[bytes] = []
    bytes_read = 0
    try:
        while bytes_read < limit:
            remaining = limit - bytes_read
            chunk = await file.read(min(_UPLOAD_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            bytes_read += len(chunk)
    finally:
        await file.close()
    return b"".join(chunks)


@router.post(
    "",
    response_model=DocumentOut,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a document for Bookkeeping or Tax Filing",
)
async def upload_document(
    file: UploadFile = File(...),
    kind: SupportedDocumentKind = Form(SupportedDocumentKind.invoice),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
    storage_client: SupabaseStorageClient = Depends(get_storage_client),
    settings: Settings = Depends(get_settings),
) -> DocumentOut:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        action="upload document",
        require_staff=False,
        verify_actor_in_dev=False,
    )
    assert target_org is not None
    content = await _read_bounded_upload(file)
    return await upload_document_service(
        session,
        organization_id=target_org,
        uploader_user_id=current_user.user_id,
        uploader_role=current_user.role,
        kind=DocumentKind(kind.value),
        filename=file.filename,
        content_type=file.content_type,
        content=content,
        storage_client=storage_client,
        settings=settings,
    )


@router.get(
    "",
    response_model=PaginatedResponse[DocumentOut],
    summary="List documents for the authorized organization",
)
async def list_documents(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    kind: SupportedDocumentKind | None = Query(default=None),
    doc_status: DocumentStatus | None = Query(default=None, alias="status"),
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> PaginatedResponse[DocumentOut]:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="list documents",
        require_staff=False,
        verify_actor_in_dev=False,
    )
    assert target_org is not None
    return await list_client_documents(
        session,
        organization_id=target_org,
        actor_user_id=current_user.user_id,
        actor_role=current_user.role,
        limit=limit,
        offset=offset,
        kind=DocumentKind(kind.value) if kind is not None else None,
        status=doc_status,
        settings=settings,
    )


@router.get(
    "/{document_id}",
    response_model=DocumentOut,
    summary="Get document metadata by ID",
)
async def get_document(
    document_id: UUID,
    organization_id: UUID | None = Query(default=None),
    current_user: AuthContext = Depends(get_current_user),
    scope: RequestScopeInput = Depends(get_request_scope_input),
    session: AsyncSession = Depends(get_db_session),
    storage_client: SupabaseStorageClient = Depends(get_storage_client),
    settings: Settings = Depends(get_settings),
) -> DocumentOut:
    target_org = await resolve_scoped_organization_id(
        session,
        current_user=current_user,
        settings=scope.settings,
        x_organization_id=scope.x_organization_id,
        requested_organization_id=organization_id,
        action="get document details",
        require_staff=False,
        verify_actor_in_dev=False,
    )
    assert target_org is not None
    return await get_document_detail(
        session,
        document_id=document_id,
        organization_id=target_org,
        actor_user_id=current_user.user_id,
        actor_role=current_user.role,
        storage_client=storage_client,
        settings=settings,
    )
