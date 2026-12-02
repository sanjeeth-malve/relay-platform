"""Compliance domain schemas matching docs/DATA_CONTRACTS.md."""

from __future__ import annotations

from datetime import date as date_type
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from backend.schemas.shared.primitives import Period


class Obligation(BaseModel):
    id: UUID
    client_id: UUID
    kind: str
    period: Period
    due_date: date_type
    status: Literal["upcoming", "due_soon", "overdue", "done"]
    source_rule_id: str
