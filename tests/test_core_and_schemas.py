"""Unit tests for config redaction, Decimal Money serialization, and Period validation."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from backend.core.config import Settings
from backend.core.logging import redact_secrets
from backend.schemas.bookkeeping import (
    Account,
    BankTransaction,
    Invoice,
    InvoiceLine,
    LedgerEntry,
    PartyInfo,
)
from backend.schemas.compliance import Obligation
from backend.schemas.shared import (
    AgentResult,
    AgentResultStatus,
    Money,
    Period,
    SimulatedAction,
    UtcDatetime,
)
from backend.schemas.tax import GstReturnDraft, TaxBreakup


class _MoneyPeriodModel(BaseModel):
    amount: Money
    period: Period
    ts: UtcDatetime


def test_money_serializes_decimal_as_string_and_rejects_float() -> None:
    model = _MoneyPeriodModel(
        amount=Decimal("1250.5"),
        period="2026-11",
        ts=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
    )
    dumped = json.loads(model.model_dump_json())
    assert dumped["amount"] == "1250.50"
    assert isinstance(dumped["amount"], str)

    with pytest.raises(ValidationError):
        _MoneyPeriodModel(
            amount=12.50,  # type: ignore[arg-type]
            period="2026-11",
            ts=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        )


@pytest.mark.parametrize(
    "bad_period",
    ["2026-00", "2026-13", "26-11", "2026/11", "2026-1", "invalid"],
)
def test_period_rejects_invalid_formats(bad_period: str) -> None:
    with pytest.raises(ValidationError):
        _MoneyPeriodModel(
            amount=Decimal("100.00"),
            period=bad_period,
            ts=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        )


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValidationError):
        _MoneyPeriodModel(
            amount=Decimal("100.00"),
            period="2026-11",
            ts=datetime(2026, 12, 1, 10, 0),
        )


def test_domain_schemas_serialize_money_as_strings() -> None:
    cid = uuid4()
    did = uuid4()
    inv = Invoice(
        id=uuid4(),
        client_id=cid,
        document_id=did,
        direction="purchase",
        invoice_number="INV-2026-01",
        invoice_date=date(2026, 11, 15),
        period="2026-11",
        supplier=PartyInfo(name="Vendor Co", gstin="29ABCDE1234F1Z5", state_code="29"),
        buyer=PartyInfo(name="Sharma Traders Pvt Ltd", gstin="29AABCS1429B1ZS", state_code="29"),
        place_of_supply="29",
        lines=[
            InvoiceLine(
                description="Paper",
                hsn_code="4802",
                quantity=Decimal("2"),
                unit_price=Decimal("500.00"),
                taxable_value=Decimal("1000.00"),
                gst_rate=Decimal("18.00"),
                cgst=Decimal("90.00"),
                sgst=Decimal("90.00"),
                igst=Decimal("0.00"),
            )
        ],
        taxable_total=Decimal("1000.00"),
        cgst_total=Decimal("90.00"),
        sgst_total=Decimal("90.00"),
        igst_total=Decimal("0.00"),
        grand_total=Decimal("1180.00"),
        field_confidence=0.95,
        validation_status="valid",
    )
    inv_json = json.loads(inv.model_dump_json())
    assert inv_json["grand_total"] == "1180.00"
    assert inv_json["lines"][0]["cgst"] == "90.00"

    txn = BankTransaction(
        id=uuid4(),
        client_id=cid,
        date=date(2026, 11, 16),
        narration="NEFT VENDOR",
        direction="debit",
        amount=Decimal("1180.00"),
        balance=Decimal("50000.00"),
        matched_invoice_id=inv.id,
        match_status="matched",
    )
    assert json.loads(txn.model_dump_json())["amount"] == "1180.00"

    acc = Account(code="1010", name="Bank", type="asset")
    assert acc.code == "1010"

    entry = LedgerEntry(
        id=uuid4(),
        journal_id=uuid4(),
        client_id=cid,
        entry_date=date(2026, 11, 15),
        period="2026-11",
        account_code="5010",
        debit=Decimal("1000.00"),
        credit=Decimal("0.00"),
        source_type="invoice",
        source_id=inv.id,
        memo="Paper purchase",
    )
    assert json.loads(entry.model_dump_json())["debit"] == "1000.00"

    gst = GstReturnDraft(
        client_id=cid,
        period="2026-11",
        outward_summary={"b2b_count": 1},
        output_tax=TaxBreakup(
            cgst=Decimal("180.00"),
            sgst=Decimal("180.00"),
            igst=Decimal("0.00"),
            total=Decimal("360.00"),
        ),
        itc_claimed=TaxBreakup(
            cgst=Decimal("90.00"),
            sgst=Decimal("90.00"),
            igst=Decimal("0.00"),
            total=Decimal("180.00"),
        ),
        blocked_itc=[],
        tax_payable=TaxBreakup(
            cgst=Decimal("90.00"),
            sgst=Decimal("90.00"),
            igst=Decimal("0.00"),
            total=Decimal("180.00"),
        ),
        status="awaiting_approval",
        explanation="Net GST payable is INR 180.00.",
    )
    assert json.loads(gst.model_dump_json())["tax_payable"]["total"] == "180.00"

    ob = Obligation(
        id=uuid4(),
        client_id=cid,
        kind="gstr_3b",
        period="2026-11",
        due_date=date(2026, 12, 20),
        status="upcoming",
        source_rule_id="gst_gstr3b_monthly",
    )
    assert ob.period == "2026-11"

    res = AgentResult(
        agent_name="bookkeeping",
        status=AgentResultStatus.completed,
        confidence=0.9,
    )
    assert res.needs_review is False

    for valid_status in ("completed", "needs_review", "failed"):
        r = AgentResult(agent_name="tax", status=valid_status, confidence=0.5)  # type: ignore[arg-type]
        assert r.status == valid_status

    with pytest.raises(ValidationError):
        AgentResult(agent_name="tax", status="unknown_status", confidence=0.5)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        AgentResult(agent_name="tax", status=AgentResultStatus.completed, confidence=1.2)

    sim = SimulatedAction(
        id=uuid4(),
        organization_id=cid,
        task_id=uuid4(),
        kind="gst_filing",
        payload={"period": "2026-11"},
        status="simulated_completed",
        created_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
    )
    assert sim.status == "simulated_completed"


def test_settings_aliases_and_secret_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_ANON_KEY", "legacy-anon-token-value")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "legacy-service-token-value")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretKey12345")
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:supersecretpw@localhost:5432/db")

    settings = Settings(_env_file=None)
    assert settings.SUPABASE_PUBLISHABLE_KEY is not None
    assert settings.SUPABASE_SECRET_KEY is not None
    assert "supersecretpw" not in repr(settings)
    assert "AIzaTestSecretKey12345" not in repr(settings)

    redacted = redact_secrets(
        (
            "Bearer my-jwt-token "
            "postgresql://postgres:supersecretpw@localhost:5432/db "
            "AIzaTestSecretKey12345"
        ),
        settings.secret_values(),
    )
    assert "my-jwt-token" not in redacted
    assert "supersecretpw" not in redacted
    assert "AIzaTestSecretKey12345" not in redacted
