"""Deterministic GST, Decimal math, date/period, bank-balance, and confidence rule tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.rules.bookkeeping.validation import (
    KEY_FIELD_CONFIDENCE_THRESHOLD,
    compute_overall_confidence,
    validate_extracted_document,
)
from backend.rules.gst.india_gst import (
    compute_gstin_check_digit,
    is_valid_state_code,
    validate_gstin,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    Client,
    ExtractedBankStatementPayload,
    ExtractedBankTransactionRow,
    ExtractedInvoiceLine,
    ExtractedInvoicePayload,
    ExtractedOtherDocumentPayload,
    ExtractedReceiptPayload,
    ExtractionValidationStatus,
    FieldTrace,
    GeminiExtractionOutput,
    PartyInfo,
)


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _trace(path: str = "grand_total", conf: float = 0.95) -> FieldTrace:
    return FieldTrace(
        field_path=path,
        confidence=conf,
        source_page=1,
        source_method="pdf_text",
        source_excerpt="Verified excerpt",
    )


def _valid_intrastate_invoice(
    *,
    supplier_gstin: str | None = None,
    buyer_gstin: str | None = None,
    taxable: Decimal = Decimal("1000.00"),
    cgst: Decimal = Decimal("90.00"),
    sgst: Decimal = Decimal("90.00"),
    igst: Decimal = Decimal("0.00"),
    grand_total: Decimal = Decimal("1180.00"),
    invoice_date: date = date(2026, 11, 18),
    period: str = "2026-11",
    direction: str = "purchase",
    doc_type: BookkeepingDocType = BookkeepingDocType.purchase_invoice,
    conf: float = 0.94,
) -> GeminiExtractionOutput:
    sup_gstin = supplier_gstin or _gstin("29AAACV1234F1Z")
    buy_gstin = buyer_gstin or _gstin("29AABCS1429B1Z")
    return GeminiExtractionOutput(
        doc_type=doc_type,
        classification_confidence=conf,
        invoice=ExtractedInvoicePayload(
            direction=direction,  # type: ignore[arg-type]
            invoice_number="INV-2026-001",
            invoice_date=invoice_date,
            period=period,
            supplier=PartyInfo(name="Vendor Ltd", gstin=sup_gstin, state_code=sup_gstin[:2]),
            buyer=PartyInfo(name="Sharma Traders", gstin=buy_gstin, state_code=buy_gstin[:2]),
            place_of_supply=buy_gstin[:2],
            lines=[
                ExtractedInvoiceLine(
                    description="Consultancy Services",
                    hsn_code="998311",
                    quantity=Decimal("2"),
                    unit_price=Decimal("500.00"),
                    taxable_value=taxable,
                    gst_rate=Decimal("18.00"),
                    cgst=cgst,
                    sgst=sgst,
                    igst=igst,
                )
            ],
            taxable_total=taxable,
            cgst_total=cgst,
            sgst_total=sgst,
            igst_total=igst,
            grand_total=grand_total,
        ),
        field_traces=[
            _trace("invoice_number", conf),
            _trace("invoice_date", conf),
            _trace("grand_total", conf),
        ],
    )


def test_schema_rejects_floats_and_masks_bank_account_numbers() -> None:
    with pytest.raises(ValidationError):
        ExtractedInvoiceLine(
            description="Widget",
            quantity=1.5,  # type: ignore[arg-type]
            unit_price=Decimal("100.00"),
            taxable_value=Decimal("150.00"),
            gst_rate=Decimal("18.00"),
        )

    with pytest.raises(ValidationError):
        ExtractedInvoiceLine(
            description="Widget",
            quantity=True,  # type: ignore[arg-type]
            unit_price=Decimal("100.00"),
            taxable_value=Decimal("100.00"),
            gst_rate=Decimal("18.00"),
        )

    bank = ExtractedBankStatementPayload(
        bank_name="HDFC Bank",
        account_number_last4="98765432101234",
        transactions=[],
    )
    assert bank.account_number_last4 == "1234"
    assert ExtractedBankStatementPayload(account_number_last4="12").account_number_last4 is None


def test_india_gstin_format_state_code_and_mod36_checksum() -> None:
    ka_valid = _gstin("29AABCS1429B1Z")
    assert ka_valid == "29AABCS1429B1ZQ"
    res_ok = validate_gstin(f" {ka_valid.lower()} ")
    assert res_ok.is_valid is True
    assert res_ok.normalized == ka_valid
    assert res_ok.state_code == "29"

    # Seed's historical synthetic suffix 'S' fails strict Mod-36 verification.
    res_bad_chk = validate_gstin("29AABCS1429B1ZS")
    assert res_bad_chk.is_valid is False
    assert res_bad_chk.error_code == "GSTIN_INVALID_CHECKSUM"

    assert validate_gstin("BADGSTIN").error_code == "GSTIN_INVALID_FORMAT"
    assert validate_gstin("98AABCS1429B1Z0").error_code == "GSTIN_INVALID_STATE_CODE"
    assert validate_gstin(None).error_code == "GSTIN_MISSING"
    assert is_valid_state_code("29") is True
    assert is_valid_state_code("99") is True
    assert is_valid_state_code("98") is False


def test_valid_intrastate_and_interstate_invoices_pass_without_review() -> None:
    today = date(2026, 11, 30)
    client = Client(
        id=uuid4(),
        name="Sharma Traders Pvt Ltd",
        gstin=_gstin("29AABCS1429B1Z"),
        state_code="29",
        business_type="retail",
        filing_frequency="monthly",
    )

    intra_summary = validate_extracted_document(
        _valid_intrastate_invoice(),
        client=client,
        today=today,
    )
    assert intra_summary.validation_status == ExtractionValidationStatus.valid
    assert intra_summary.needs_review is False
    assert intra_summary.errors == []
    assert intra_summary.warnings == []

    # Inter-state: Maharashtra vendor (27) selling to Karnataka buyer (29) with IGST 180.00
    inter_output = _valid_intrastate_invoice(
        supplier_gstin=_gstin("27AAACV1234F1Z"),
        buyer_gstin=client.gstin,
        cgst=Decimal("0.00"),
        sgst=Decimal("0.00"),
        igst=Decimal("180.00"),
    )
    inter_summary = validate_extracted_document(inter_output, client=client, today=today)
    assert inter_summary.validation_status == ExtractionValidationStatus.valid
    assert inter_summary.needs_review is False


def test_gst_math_rounding_tiers_and_tax_regime_errors() -> None:
    today = date(2026, 11, 30)

    # Difference <= 0.02 passes cleanly (exact rounding tolerance).
    paise_ok = validate_extracted_document(
        _valid_intrastate_invoice(grand_total=Decimal("1180.02")),
        today=today,
    )
    assert paise_ok.validation_status == ExtractionValidationStatus.valid

    # Difference 0.03..1.00 raises warning -> needs_review.
    rupee_warn = validate_extracted_document(
        _valid_intrastate_invoice(grand_total=Decimal("1180.50")),
        today=today,
    )
    assert rupee_warn.validation_status == ExtractionValidationStatus.needs_review
    assert rupee_warn.needs_review is True
    assert any(w.code == "GRAND_TOTAL_MISMATCH_ROUNDING" for w in rupee_warn.warnings)

    # Difference > 1.00 raises error -> invalid.
    tax_mismatch = validate_extracted_document(
        _valid_intrastate_invoice(cgst=Decimal("50.00"), sgst=Decimal("50.00")),
        today=today,
    )
    assert tax_mismatch.validation_status == ExtractionValidationStatus.invalid
    assert {e.code for e in tax_mismatch.errors} >= {"LINE_GST_MISMATCH", "GRAND_TOTAL_MISMATCH"}

    # Intra-state charging IGST fails.
    intra_igst = validate_extracted_document(
        _valid_intrastate_invoice(
            cgst=Decimal("0.00"),
            sgst=Decimal("0.00"),
            igst=Decimal("180.00"),
        ),
        today=today,
    )
    assert any(e.code == "INTRA_STATE_IGST_USED" for e in intra_igst.errors)

    # Inter-state charging CGST/SGST fails.
    inter_cgst = validate_extracted_document(
        _valid_intrastate_invoice(supplier_gstin=_gstin("27AAACV1234F1Z")),
        today=today,
    )
    assert any(e.code == "INTER_STATE_CGST_SGST_USED" for e in inter_cgst.errors)

    # CGST/SGST asymmetry fails.
    asymmetry = validate_extracted_document(
        _valid_intrastate_invoice(cgst=Decimal("95.00"), sgst=Decimal("85.00")),
        today=today,
    )
    assert any(e.code == "CGST_SGST_ASYMMETRY" for e in asymmetry.errors)


def test_dates_period_confidence_and_client_direction_rules() -> None:
    today = date(2026, 11, 30)
    client = Client(
        id=uuid4(),
        name="Sharma Traders Pvt Ltd",
        gstin=_gstin("29AABCS1429B1Z"),
        state_code="29",
        business_type="retail",
        filing_frequency="monthly",
    )

    # Future date > today + 2 days -> warning triggering needs_review
    future = validate_extracted_document(
        _valid_intrastate_invoice(invoice_date=date(2026, 12, 15), period="2026-12"),
        today=today,
    )
    assert future.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "DOCUMENT_DATE_IN_FUTURE" for w in future.warnings)

    # Period / date mismatch -> error (invalid)
    period_mismatch = validate_extracted_document(
        _valid_intrastate_invoice(invoice_date=date(2026, 10, 15), period="2026-11"),
        today=today,
    )
    assert period_mismatch.validation_status == ExtractionValidationStatus.invalid
    assert any(e.code == "PERIOD_DATE_MISMATCH" for e in period_mismatch.errors)

    # Supplier GSTIN is client GSTIN on purchase_invoice -> auto-corrected with review.
    wrong_dir = _valid_intrastate_invoice(
        supplier_gstin=client.gstin,
        buyer_gstin=_gstin("29AAACB5678L1Z"),
        direction="purchase",
        doc_type=BookkeepingDocType.purchase_invoice,
    )
    dir_summary = validate_extracted_document(wrong_dir, client=client, today=today)
    assert dir_summary.corrected_doc_type == BookkeepingDocType.sales_invoice
    assert any(w.code == "DIRECTION_CORRECTED_TO_SALES" for w in dir_summary.warnings)

    # Self-invoicing -> error
    self_inv = _valid_intrastate_invoice(
        supplier_gstin=client.gstin,
        buyer_gstin=client.gstin,
    )
    self_summary = validate_extracted_document(self_inv, client=client, today=today)
    assert any(e.code == "SELF_INVOICING_GSTIN" for e in self_summary.errors)

    # Confidence threshold (< 0.80) forces needs_review even when math is valid.
    low_conf = _valid_intrastate_invoice(conf=KEY_FIELD_CONFIDENCE_THRESHOLD - 0.05)
    assert compute_overall_confidence(low_conf) < KEY_FIELD_CONFIDENCE_THRESHOLD
    low_conf_summary = validate_extracted_document(low_conf, today=today)
    assert low_conf_summary.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "LOW_EXTRACTION_CONFIDENCE" for w in low_conf_summary.warnings)


def test_expense_receipt_bank_statement_and_other_validation_rules() -> None:
    today = date(2026, 11, 30)

    # Receipt with low category confidence & ambiguity -> needs_review
    receipt_out = GeminiExtractionOutput(
        doc_type=BookkeepingDocType.expense_receipt,
        classification_confidence=0.92,
        expense_receipt=ExtractedReceiptPayload(
            merchant_name="City Fuel Station",
            merchant_gstin=_gstin("29AAACC1234M1Z"),
            merchant_state_code="29",
            receipt_date=date(2026, 11, 20),
            period="2026-11",
            category_hint="travel_fuel",
            category_confidence=0.55,
            is_business_expense_ambiguous=True,
            taxable_total=Decimal("500.00"),
            grand_total=Decimal("500.00"),
        ),
        field_traces=[
            _trace("merchant_name", 0.92),
            _trace("receipt_date", 0.92),
            _trace("grand_total", 0.92),
        ],
    )
    receipt_val = validate_extracted_document(receipt_out, today=today)
    assert receipt_val.validation_status == ExtractionValidationStatus.needs_review
    assert {"LOW_CATEGORY_CONFIDENCE", "BUSINESS_VS_PERSONAL_AMBIGUITY"} <= {
        w.code for w in receipt_val.warnings
    }

    # Inter-state GST expense receipt without place_of_supply passes valid.
    interstate_receipt = GeminiExtractionOutput(
        doc_type=BookkeepingDocType.expense_receipt,
        classification_confidence=0.94,
        expense_receipt=ExtractedReceiptPayload(
            merchant_name="Mumbai Airport Hotel",
            merchant_gstin=_gstin("27AAACH1111A1Z"),
            merchant_state_code="27",
            receipt_date=date(2026, 11, 20),
            period="2026-11",
            taxable_total=Decimal("2000.00"),
            igst_total=Decimal("360.00"),
            grand_total=Decimal("2360.00"),
        ),
        field_traces=[
            _trace("merchant_name", 0.94),
            _trace("receipt_date", 0.94),
            _trace("grand_total", 0.94),
        ],
    )
    inter_receipt_val = validate_extracted_document(interstate_receipt, today=today)
    assert inter_receipt_val.validation_status == ExtractionValidationStatus.valid

    # Valid bank statement -> valid
    bank_ok = GeminiExtractionOutput(
        doc_type=BookkeepingDocType.bank_statement,
        classification_confidence=0.95,
        bank_statement=ExtractedBankStatementPayload(
            bank_name="HDFC Bank",
            account_number_last4="987654321234",
            statement_period_start=date(2026, 11, 1),
            statement_period_end=date(2026, 11, 30),
            opening_balance=Decimal("100000.00"),
            closing_balance=Decimal("113000.00"),
            transactions=[
                ExtractedBankTransactionRow(
                    date=date(2026, 11, 5),
                    narration="NEFT RECEIPT",
                    direction="credit",
                    amount=Decimal("25000.00"),
                    balance=Decimal("125000.00"),
                ),
                ExtractedBankTransactionRow(
                    date=date(2026, 11, 10),
                    narration="VENDOR PAYOUT",
                    direction="debit",
                    amount=Decimal("12000.00"),
                    balance=Decimal("113000.00"),
                ),
            ],
        ),
        field_traces=[_trace("closing_balance", 0.95)],
    )
    bank_val = validate_extracted_document(bank_ok, today=today)
    assert bank_val.validation_status == ExtractionValidationStatus.valid
    assert bank_val.needs_review is False

    # Running balance and closing balance mismatch -> invalid
    bank_bad = GeminiExtractionOutput(
        doc_type=BookkeepingDocType.bank_statement,
        classification_confidence=0.95,
        bank_statement=ExtractedBankStatementPayload(
            bank_name="HDFC Bank",
            account_number_last4="1234",
            statement_period_start=date(2026, 11, 1),
            statement_period_end=date(2026, 11, 30),
            opening_balance=Decimal("100000.00"),
            closing_balance=Decimal("99999.00"),
            transactions=[
                ExtractedBankTransactionRow(
                    date=date(2026, 12, 2),
                    narration="OUTSIDE RANGE AND BAD BALANCE",
                    direction="debit",
                    amount=Decimal("5000.00"),
                    balance=Decimal("90000.00"),
                )
            ],
        ),
        field_traces=[_trace("closing_balance", 0.95)],
    )
    bank_bad_val = validate_extracted_document(bank_bad, today=today)
    assert bank_bad_val.validation_status == ExtractionValidationStatus.invalid
    assert {"BANK_RUNNING_BALANCE_MISMATCH", "BANK_CLOSING_BALANCE_MISMATCH"} <= {
        e.code for e in bank_bad_val.errors
    }
    assert any(w.code == "TXN_DATE_OUTSIDE_STATEMENT_PERIOD" for w in bank_bad_val.warnings)

    # 'other' doc always flags needs_review
    other_val = validate_extracted_document(
        GeminiExtractionOutput(
            doc_type=BookkeepingDocType.other,
            classification_confidence=0.60,
            other=ExtractedOtherDocumentPayload(summary="General letter"),
        ),
        today=today,
    )
    assert other_val.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "OTHER_DOCUMENT_CLASSIFICATION" for w in other_val.warnings)


def test_finding_3_comprehensive_gst_and_bookkeeping_edge_cases() -> None:
    today = date(2026, 11, 30)
    client = Client(
        id=uuid4(),
        name="Sharma Traders Pvt Ltd",
        gstin=_gstin("29AABCS1429B1Z"),
        state_code="29",
        business_type="retail",
        filing_frequency="monthly",
    )

    # 1. Supplier GSTIN missing while tax charged -> needs_review (not invalid).
    no_sup_gstin = _valid_intrastate_invoice(buyer_gstin=client.gstin)
    assert no_sup_gstin.invoice is not None
    no_sup_gstin.invoice.supplier.gstin = None
    no_sup_res = validate_extracted_document(no_sup_gstin, client=client, today=today)
    assert no_sup_res.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "SUPPLIER_GSTIN_MISSING_WITH_TAX" for w in no_sup_res.warnings)

    # 2. Missing buyer GSTIN on purchase invoice for registered client -> needs_review.
    no_buy_gstin = _valid_intrastate_invoice(supplier_gstin=_gstin("29AAACV1234F1Z"))
    assert no_buy_gstin.invoice is not None
    no_buy_gstin.invoice.buyer.gstin = None
    no_buy_res = validate_extracted_document(no_buy_gstin, client=client, today=today)
    assert no_buy_res.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "BUYER_GSTIN_MISSING_FOR_REGISTERED_CLIENT" for w in no_buy_res.warnings)

    # 3. Empty invoice lines -> needs_review (MISSING_LINE_ITEMS), not valid.
    empty_lines = _valid_intrastate_invoice()
    assert empty_lines.invoice is not None
    empty_lines.invoice.lines = []
    empty_res = validate_extracted_document(empty_lines, client=client, today=today)
    assert empty_res.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "MISSING_LINE_ITEMS" for w in empty_res.warnings)

    # 4. Negative line values and invalid rate -> invalid; uncommon rate -> needs_review.
    neg_line = _valid_intrastate_invoice()
    assert neg_line.invoice is not None
    neg_line.invoice.lines[0].unit_price = Decimal("-50.00")
    neg_res = validate_extracted_document(neg_line, client=client, today=today)
    assert neg_res.validation_status == ExtractionValidationStatus.invalid
    assert any(e.code == "NEGATIVE_LINE_VALUE" for e in neg_res.errors)

    bad_rate = _valid_intrastate_invoice()
    assert bad_rate.invoice is not None
    bad_rate.invoice.lines[0].gst_rate = Decimal("14.00")
    bad_rate.invoice.lines[0].cgst = Decimal("70.00")
    bad_rate.invoice.lines[0].sgst = Decimal("70.00")
    bad_rate.invoice.cgst_total = Decimal("70.00")
    bad_rate.invoice.sgst_total = Decimal("70.00")
    bad_rate.invoice.grand_total = Decimal("1140.00")
    uncommon_res = validate_extracted_document(bad_rate, client=client, today=today)
    assert uncommon_res.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "UNCOMMON_GST_RATE" for w in uncommon_res.warnings)

    # 5. SEZ intra-state IGST supply + Cess + TCS + Round-Off reconcile cleanly as valid.
    sez_inv = _valid_intrastate_invoice(
        supplier_gstin=_gstin("29AAACV1234F1Z"),
        buyer_gstin=client.gstin,
        cgst=Decimal("0.00"),
        sgst=Decimal("0.00"),
        igst=Decimal("180.00"),
        grand_total=Decimal("1215.49"),
    )
    assert sez_inv.invoice is not None
    sez_inv.invoice.is_sez_or_zero_rated = True
    sez_inv.invoice.cess_total = Decimal("25.00")
    sez_inv.invoice.tcs_amount = Decimal("10.00")
    sez_inv.invoice.round_off = Decimal("0.49")
    sez_res = validate_extracted_document(sez_inv, client=client, today=today)
    assert sez_res.validation_status == ExtractionValidationStatus.valid

    # 6. Reverse-chronological bank statement passes valid; missing opening balance -> needs_review.
    rev_bank = GeminiExtractionOutput(
        doc_type=BookkeepingDocType.bank_statement,
        classification_confidence=0.95,
        bank_statement=ExtractedBankStatementPayload(
            bank_name="ICICI Bank",
            account_number_last4="9876",
            statement_period_start=date(2026, 11, 1),
            statement_period_end=date(2026, 11, 30),
            opening_balance=Decimal("100000.00"),
            closing_balance=Decimal("113000.00"),
            transactions=[
                ExtractedBankTransactionRow(
                    date=date(2026, 11, 10),
                    narration="VENDOR PAYOUT",
                    direction="debit",
                    amount=Decimal("12000.00"),
                    balance=Decimal("113000.00"),
                ),
                ExtractedBankTransactionRow(
                    date=date(2026, 11, 5),
                    narration="NEFT RECEIPT",
                    direction="credit",
                    amount=Decimal("25000.00"),
                    balance=Decimal("125000.00"),
                ),
            ],
        ),
        field_traces=[_trace("closing_balance", 0.95)],
    )
    assert validate_extracted_document(rev_bank, today=today).validation_status == (
        ExtractionValidationStatus.valid
    )

    no_hdr_bank = rev_bank.model_copy(
        update={
            "bank_statement": rev_bank.bank_statement.model_copy(  # type: ignore[union-attr]
                update={"opening_balance": None}
            )
        }
    )
    no_hdr_res = validate_extracted_document(no_hdr_bank, today=today)
    assert no_hdr_res.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "MISSING_BANK_BALANCE_HEADER" for w in no_hdr_res.warnings)

    # 7. Missing period, incomplete provenance, and truncated text route to needs_review.
    no_period = _valid_intrastate_invoice()
    assert no_period.invoice is not None
    no_period.invoice.period = None
    no_period_res = validate_extracted_document(no_period, client=client, today=today)
    assert any(w.code == "MISSING_FINANCIAL_PERIOD" for w in no_period_res.warnings)

    partial_prov = _valid_intrastate_invoice()
    partial_prov.field_traces = [_trace("grand_total", 0.94)]
    partial_res = validate_extracted_document(partial_prov, client=client, today=today)
    assert any(w.code == "INCOMPLETE_FIELD_PROVENANCE" for w in partial_res.warnings)

    trunc_res = validate_extracted_document(
        _valid_intrastate_invoice(),
        client=client,
        today=today,
        text_truncated=True,
        truncated_pages=(12, 13),
    )
    assert trunc_res.validation_status == ExtractionValidationStatus.needs_review
    assert any(w.code == "DOCUMENT_TEXT_TRUNCATED" for w in trunc_res.warnings)
