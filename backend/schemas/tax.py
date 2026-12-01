"""Tax domain schemas matching docs/DATA_CONTRACTS.md."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from backend.schemas.shared.primitives import Money, Period


class TaxBreakup(BaseModel):
    cgst: Money
    sgst: Money
    igst: Money
    total: Money


class BlockedItcItem(BaseModel):
    invoice_id: UUID
    reason: str
    amount: Money


class GstReturnDraft(BaseModel):
    client_id: UUID
    period: Period
    outward_summary: dict[str, Any] = Field(default_factory=dict)
    output_tax: TaxBreakup
    itc_claimed: TaxBreakup
    blocked_itc: list[BlockedItcItem] = Field(default_factory=list)
    tax_payable: TaxBreakup
    status: Literal["draft", "awaiting_approval", "approved", "filed_simulated"]
    explanation: str
