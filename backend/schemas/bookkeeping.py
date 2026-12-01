"""Bookkeeping domain schemas matching docs/DATA_CONTRACTS.md."""

from __future__ import annotations

from datetime import date as date_type
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, PlainSerializer, WithJsonSchema

from backend.schemas.shared.primitives import Money, Period

DecimalAsStr = Annotated[
    Decimal,
    PlainSerializer(lambda v: str(v), return_type=str, when_used="always"),
    WithJsonSchema({"type": "string"}),
]


class PartyInfo(BaseModel):
    name: str
    gstin: str | None = None
    state_code: str | None = None


class Client(BaseModel):
    id: UUID
    name: str
    gstin: str | None = None
    state_code: str
    business_type: str
    filing_frequency: str


class InvoiceLine(BaseModel):
    description: str
    hsn_code: str | None = None
    quantity: DecimalAsStr
    unit_price: Money
    taxable_value: Money
    gst_rate: DecimalAsStr
    cgst: Money
    sgst: Money
    igst: Money


class Invoice(BaseModel):
    id: UUID
    client_id: UUID
    document_id: UUID
    direction: Literal["sales", "purchase"]
    invoice_number: str
    invoice_date: date_type
    period: Period
    supplier: PartyInfo
    buyer: PartyInfo
    place_of_supply: str | None = None
    lines: list[InvoiceLine] = Field(default_factory=list)
    taxable_total: Money
    cgst_total: Money
    sgst_total: Money
    igst_total: Money
    grand_total: Money
    field_confidence: float = Field(ge=0.0, le=1.0)
    validation_status: Literal["valid", "invalid", "needs_review"]
    validation_issues: list[str] = Field(default_factory=list)


class BankTransaction(BaseModel):
    id: UUID
    client_id: UUID
    date: date_type
    narration: str
    direction: Literal["debit", "credit"]
    amount: Money
    balance: Money | None = None
    matched_invoice_id: UUID | None = None
    match_status: Literal["matched", "unmatched", "suspicious"]


class Account(BaseModel):
    code: str
    name: str
    type: Literal["asset", "liability", "equity", "income", "expense"]


class LedgerEntry(BaseModel):
    id: UUID
    journal_id: UUID
    client_id: UUID
    entry_date: date_type
    period: Period
    account_code: str
    debit: Money
    credit: Money
    source_type: str
    source_id: UUID
    memo: str
