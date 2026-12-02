"""Shared document schemas."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

from backend.schemas.shared.enums import DocumentKind, DocumentStatus
from backend.schemas.shared.primitives import UtcDatetime


class DocumentOut(BaseModel):
    id: UUID
    client_id: UUID
    kind: DocumentKind
    storage_path: str
    status: DocumentStatus
    original_filename: str | None = None
    content_type: str | None = None
    size_bytes: int | None = None
    uploaded_at: UtcDatetime | None = None
    download_url: str | None = None
