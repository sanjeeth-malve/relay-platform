"""Regression tests for extraction-to-invoice conversion with invalid GSTINs."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.db.bookkeeping.masters import create_financial_period
from backend.db.bookkeeping.tables import accounting_invoices_table, accounting_parties_table
from backend.db.document_extractions import document_extractions_table
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountingInvoiceCorrectionRequest,
    AccountingInvoiceFromExtractionRequest,
    AccountingInvoiceWorkflowStatus,
    FinancialPeriodCreate,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    ExtractedInvoiceLine,
    ExtractedInvoicePayload,
    PartyInfo,
)
from backend.services.bookkeeping.accounting import (
    approve_accounting_invoice,
    correct_and_revalidate_invoice,
    create_invoice_from_extraction,
    post_accounting_invoice,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = UUID("33333333-3333-4333-8333-333333333333")
ORG_B = UUID("33333333-3333-4333-8333-333333333399")
CLIENT_A = UUID("44444444-4444-4444-8444-444444444441")
REVIEWER = UUID("44444444-4444-4444-8444-444444444442")


def _valid_gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def _seed_env(session: SqliteAsyncSession) -> None:
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Demo Org A",
                    "gstin": None,
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Other Org B",
                    "gstin": None,
                    "state_code": "27",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await session.execute(
        sa.insert(user_profiles_table).values(
            [
                {
                    "id": CLIENT_A,
                    "organization_id": ORG_A,
                    "role": "client",
                    "display_name": "Client A",
                    "email": "client-a@example.com",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer",
                    "email": "reviewer@example.com",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await create_financial_period(
        session,
        organization_id=ORG_A,
        payload=FinancialPeriodCreate(
            name="December 2026",
            period_code="2026-12",
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    await session.commit()


async def _insert_extraction(
    session: SqliteAsyncSession,
    *,
    sup_gstin: str | None,
    buy_gstin: str | None,
    invoice_number: str = "DOS/2026-27/0142",
    validation_status: str = "invalid",
    validation_errors: list[dict[str, str]] | None = None,
    raw_payload_override: dict[str, object] | None = None,
) -> UUID:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    doc_id = uuid4()
    ext_id = uuid4()
    await session.execute(
        sa.insert(documents_table).values(
            id=doc_id,
            organization_id=ORG_A,
            client_uploaded_by=CLIENT_A,
            client_uploader_role="client",
            staff_uploaded_by=None,
            staff_uploader_role=None,
            kind="invoice",
            storage_path=f"relay_test/{ORG_A}/{doc_id}/inv.pdf",
            status="processed",
            original_filename="inv.pdf",
            content_type="application/pdf",
            size_bytes=2000,
            uploaded_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    payload = raw_payload_override or ExtractedInvoicePayload(
        direction="purchase",
        invoice_number=invoice_number,
        invoice_date=date(2026, 12, 12),
        period="2026-12",
        supplier=PartyInfo(
            name="Deccan Office Supplies Pvt Ltd",
            gstin=sup_gstin,
            state_code="29",
        ),
        buyer=PartyInfo(name="Demo Org A", gstin=buy_gstin, state_code="29"),
        place_of_supply="29",
        lines=[
            ExtractedInvoiceLine(
                description="A4 Copier Paper",
                hsn_code="4802",
                quantity=Decimal("20"),
                unit_price=Decimal("250.00"),
                taxable_value=Decimal("5000.00"),
                gst_rate=Decimal("12.00"),
                cgst=Decimal("300.00"),
                sgst=Decimal("300.00"),
                igst=Decimal("0.00"),
            )
        ],
        taxable_total=Decimal("5000.00"),
        cgst_total=Decimal("300.00"),
        sgst_total=Decimal("300.00"),
        igst_total=Decimal("0.00"),
        grand_total=Decimal("5600.00"),
    ).model_dump(mode="json")

    await session.execute(
        sa.insert(document_extractions_table).values(
            id=ext_id,
            organization_id=ORG_A,
            document_id=doc_id,
            idempotency_key=f"ext-{ext_id}",
            content_sha256="b" * 64,
            extractor_version="bookkeeping_v1",
            llm_mode="fake",
            model_id=None,
            prompt_version="v1",
            status="needs_review" if validation_status != "valid" else "completed",
            doc_type=BookkeepingDocType.purchase_invoice.value,
            extraction_method="pdf_text",
            page_count=1,
            ocr_used=False,
            classification_confidence=Decimal("0.9900"),
            overall_confidence=Decimal("0.9900"),
            extracted_payload=payload,
            field_confidences={},
            source_evidence=[],
            validation_status=validation_status,
            validation_errors=validation_errors or [],
            validation_warnings=[],
            attempt_count=1,
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()
    return ext_id


async def test_invalid_supplier_gstin_stages_needs_review_and_blocks_approve_post() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_env(session)
        valid_buy = _valid_gstin("29AABCR0000D1Z")
        ext_id = await _insert_extraction(
            session,
            sup_gstin="29AAACD0000A1Z5",
            buy_gstin=valid_buy,
            validation_status="invalid",
            validation_errors=[
                {
                    "code": "GSTIN_INVALID_CHECKSUM",
                    "severity": "error",
                    "field_path": "supplier.gstin",
                    "message": "GSTIN '29AAACD0000A1Z5' failed Mod-36 checksum verification.",
                }
            ],
        )

        # 1. Invalid supplier GSTIN stages needs_review / invalid without fabricating GSTIN.
        inv = await create_invoice_from_extraction(
            session,
            organization_id=ORG_A,
            request=AccountingInvoiceFromExtractionRequest(extraction_id=ext_id),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
        await session.commit()
        assert inv.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
        assert inv.validation_status == "invalid"
        assert inv.party_gstin == "29AAACD0000A1Z5"
        assert inv.party_id is None
        assert any("29AAACD0000A1Z5" in issue for issue in inv.validation_issues)

        # 2. Duplicate conversion returns the exact same invoice (no duplicate row).
        inv_dup = await create_invoice_from_extraction(
            session,
            organization_id=ORG_A,
            request=AccountingInvoiceFromExtractionRequest(extraction_id=ext_id),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
        assert inv_dup.id == inv.id
        total_rows = (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(accounting_invoices_table)
                .where(accounting_invoices_table.c.organization_id == ORG_A)
            )
        ).scalar_one()
        assert total_rows == 1

        # 3. Invalid invoice cannot be approved or posted.
        with pytest.raises(ConflictError, match="Cannot approve invalid invoice"):
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv.id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
        with pytest.raises(ConflictError):
            await post_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv.id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        # 4. Tenant isolation: ORG_B cannot convert ORG_A's extraction or approve its invoice.
        with pytest.raises(NotFoundError):
            await create_invoice_from_extraction(
                session,
                organization_id=ORG_B,
                request=AccountingInvoiceFromExtractionRequest(extraction_id=ext_id),
            )
        with pytest.raises(NotFoundError):
            await approve_accounting_invoice(
                session,
                organization_id=ORG_B,
                invoice_id=inv.id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        # 5. Staff correction fixes GSTIN -> revalidates to valid, links party, and approves.
        valid_sup = _valid_gstin("29AAACD0000A1Z")
        corrected = await correct_and_revalidate_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=inv.id,
            payload=AccountingInvoiceCorrectionRequest(
                party_gstin=valid_sup,
                reason="Corrected supplier GSTIN checksum digit",
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await session.commit()
        assert corrected.validation_status == "valid"
        assert corrected.party_gstin == valid_sup
        assert corrected.party_id is not None

        approved = await approve_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=inv.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await session.commit()
        assert approved.workflow_status == AccountingInvoiceWorkflowStatus.approved
    finally:
        session.conn.close()


async def test_invalid_buyer_and_both_invalid_gstins_preserve_errors_and_valid_draft() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_env(session)
        valid_sup = _valid_gstin("29AAACD0000A1Z")
        valid_buy = _valid_gstin("29AABCR0000D1Z")

        # Invalid buyer GSTIN only
        ext_buy = await _insert_extraction(
            session,
            sup_gstin=valid_sup,
            buy_gstin="29AABCR0000D1Z9",
            validation_status="invalid",
        )
        inv_buy = await create_invoice_from_extraction(
            session,
            organization_id=ORG_A,
            request=AccountingInvoiceFromExtractionRequest(extraction_id=ext_buy),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
        await session.commit()
        assert inv_buy.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
        assert inv_buy.validation_status == "invalid"
        assert any("29AABCR0000D1Z9" in issue for issue in inv_buy.validation_issues)

        # Both GSTINs invalid -> both errors preserved
        ext_both = await _insert_extraction(
            session,
            sup_gstin="29AAACD0000A1Z5",
            buy_gstin="29AABCR0000D1Z9",
            validation_status="invalid",
        )
        inv_both = await create_invoice_from_extraction(
            session,
            organization_id=ORG_A,
            request=AccountingInvoiceFromExtractionRequest(
                extraction_id=ext_both,
                allow_duplicate_for_review=True,
            ),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
        await session.commit()
        assert inv_both.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
        assert inv_both.validation_status == "invalid"
        assert any("29AAACD0000A1Z5" in issue for issue in inv_both.validation_issues)
        assert any("29AABCR0000D1Z9" in issue for issue in inv_both.validation_issues)

        # Valid GSTINs -> clean draft
        ext_ok = await _insert_extraction(
            session,
            sup_gstin=valid_sup,
            buy_gstin=valid_buy,
            invoice_number="DOS/2026-27/0143",
            validation_status="valid",
        )
        inv_ok = await create_invoice_from_extraction(
            session,
            organization_id=ORG_A,
            request=AccountingInvoiceFromExtractionRequest(
                extraction_id=ext_ok,
                allow_duplicate_for_review=True,
            ),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
        await session.commit()
        assert inv_ok.workflow_status == AccountingInvoiceWorkflowStatus.draft
        assert inv_ok.validation_status == "valid"
        assert inv_ok.party_id is not None
    finally:
        session.conn.close()


async def test_malformed_extraction_rejected_and_conversion_failure_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_env(session)
        # Structurally invalid payload (negative grand_total) still rejected with BadRequestError
        ext_bad = await _insert_extraction(
            session,
            sup_gstin=None,
            buy_gstin=None,
            raw_payload_override={"direction": "purchase", "grand_total": "-100.00"},
        )
        with pytest.raises(BadRequestError):
            await create_invoice_from_extraction(
                session,
                organization_id=ORG_A,
                request=AccountingInvoiceFromExtractionRequest(extraction_id=ext_bad),
            )

        # Genuine insert failure rolls back transaction (neither party nor invoice persisted)
        valid_sup = _valid_gstin("29AAACD0000A1Z")
        valid_buy = _valid_gstin("29AABCR0000D1Z")
        ext_ok = await _insert_extraction(
            session,
            sup_gstin=valid_sup,
            buy_gstin=valid_buy,
            validation_status="valid",
        )

        async def _boom_insert(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError("simulated DB failure")

        monkeypatch.setattr(
            "backend.services.bookkeeping.accounting.insert_accounting_invoice",
            _boom_insert,
        )
        with pytest.raises(RuntimeError, match="simulated DB failure"):
            async with session.begin():
                await create_invoice_from_extraction(
                    session,
                    organization_id=ORG_A,
                    request=AccountingInvoiceFromExtractionRequest(extraction_id=ext_ok),
                    actor_user_id=CLIENT_A,
                    actor_role="client",
                )

        inv_count = (
            await session.execute(sa.select(sa.func.count()).select_from(accounting_invoices_table))
        ).scalar_one()
        party_count = (
            await session.execute(sa.select(sa.func.count()).select_from(accounting_parties_table))
        ).scalar_one()
        assert inv_count == 0
        assert party_count == 0
    finally:
        session.conn.close()
