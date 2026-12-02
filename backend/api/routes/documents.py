"""Document upload and listing stub routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status

from backend.api.stubs.fixtures import (
    add_stub_document,
    get_stub_document,
    list_stub_documents,
)
from backend.auth.dependencies import AuthContext, get_current_user
from backend.core.errors import NotFoundError
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import DocumentKind, DocumentStatus
from backend.schemas.shared.pagination import PaginatedResponse

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post(
    "",
    response_model=DocumentOut,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a document (stub)",
)
async def upload_document(
    file: UploadFile = File(...),
    kind: DocumentKind = Form(DocumentKind.invoice),
    current_user: AuthContext = Depends(get_current_user),
) -> DocumentOut:
    content = await file.read()
    return add_stub_document(
        organization_id=current_user.organization_id,
        kind=kind,
        filename=file.filename or "upload.bin",
        content_type=file.content_type,
        size_bytes=len(content),
    )


@router.get(
    "",
    response_model=PaginatedResponse[DocumentOut],
    summary="List documents for the caller's organization (stub)",
)
async def list_documents(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    kind: DocumentKind | None = Query(default=None),
    doc_status: DocumentStatus | None = Query(default=None, alias="status"),
    current_user: AuthContext = Depends(get_current_user),
) -> PaginatedResponse[DocumentOut]:
    all_items = list_stub_documents(
        organization_id=current_user.organization_id,
        kind=kind,
        status=doc_status,
    )
    return PaginatedResponse[DocumentOut](
        items=all_items[offset : offset + limit],
        total=len(all_items),
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{document_id}",
    response_model=DocumentOut,
    summary="Get document metadata by ID (stub)",
)
async def get_document(
    document_id: UUID,
    current_user: AuthContext = Depends(get_current_user),
) -> DocumentOut:
    doc = get_stub_document(document_id, current_user.organization_id)
    if doc is None:
        raise NotFoundError("The requested document could not be found.")
    return doc
