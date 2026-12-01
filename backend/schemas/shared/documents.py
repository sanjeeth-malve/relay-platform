"""Shared document schemas."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

from backend.schemas.shared.enums import DocumentKind, DocumentStatus


class DocumentOut(BaseModel):
    id: UUID
    client_id: UUID
    kind: DocumentKind
    storage_path: str
    status: DocumentStatus
