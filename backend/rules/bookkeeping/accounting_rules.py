"""Deterministic accounting, normalization, GST, and journal-posting rules."""

from __future__ import annotations

import calendar
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from backend.rules.bookkeeping.thresholds import (
    CATEGORY_CONFIDENCE_THRESHOLD,
    KEY_FIELD_CONFIDENCE_THRESHOLD,
)
from backend.rules.gst.india_gst import normalize_gstin, normalize_state_code, validate_gstin
from backend.schemas.accounting import (
    ACCOUNT_TYPE_NORMAL_BALANCE,
    AccountingPartyOut,
    ExpenseClassification,
    InvoiceDocumentKind,
    JournalLineInput,
    NormalBalance,
)
from backend.schemas.accounting import (
    AccountingInvoiceCreate as _InvoiceCreate,
)
from backend.schemas.accounting import (
    AccountingInvoiceLineInput as _LineInput,
)
from backend.schemas.accounting import (
    AccountType as _AccountType,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    Client,
    DocumentExtractionOut,
    ExtractedInvoicePayload,
    ExtractedReceiptPayload,
    InvoiceLine,
)

_TWO_PLACES = Decimal("0.01")
_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_MATH_TOLERANCE = Decimal("0.02")


def quantize_money(value: Decimal) -> Decimal:
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def normalize_party_name(name: str) -> str:
    cleaned = _MULTI_SPACE_RE.sub(" ", name.strip().lower())
    return cleaned


def normalize_invoice_number(invoice_number: str) -> str:
    return _NON_ALNUM_RE.sub("", invoice_number.strip().upper())


def derive_period_from_date(value: date) -> str:
    return f"{value.year:04d}-{value.month:02d}"


def default_month_bounds(period_code: str) -> tuple[date, date]:
    year_str, month_str = period_code.split("-")
    year = int(year_str)
    month = int(month_str)
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def compute_normal_balance_signed(
    *,
    normal_balance: NormalBalance | str,
    debit_total: Decimal,
    credit_total: Decimal,
) -> Decimal:
    """Return signed balance according to account normal balance convention."""
    nb = NormalBalance(normal_balance)
    if nb == NormalBalance.debit:
        return quantize_money(debit_total - credit_total)
    return quantize_money(credit_total - debit_total)


def expected_normal_balance(account_type: _AccountType | str) -> NormalBalance:
    return ACCOUNT_TYPE_NORMAL_BALANCE[_AccountType(account_type)]


def validate_account_hierarchy_no_cycle(
    *,
    account_id: Any,
    proposed_parent_id: Any,
    parent_map: dict[Any, Any],
) -> None:
    """Ensure assigning proposed_parent_id cannot create an ancestor cycle."""
    if proposed_parent_id is None:
        return
    if proposed_parent_id == account_id:
        raise ValueError("An account cannot be its own parent.")
    visited: set[Any] = {account_id}
    cursor = proposed_parent_id
    while cursor is not None:
        if cursor in visited:
            raise ValueError("Circular parent hierarchy detected in Chart of Accounts.")
        visited.add(cursor)
        cursor = parent_map.get(cursor)


def detect_potential_duplicate_parties(
    *,
    name: str,
    gstin: str | None,
    existing_parties: list[AccountingPartyOut],
) -> list[str]:
    """Detect non-obvious potential duplicates when GSTIN is absent or names closely collide."""
    warnings: list[str] = []
    norm_target = normalize_party_name(name)
    norm_tokens = {tok for tok in re.split(r"[^a-z0-9]+", norm_target) if len(tok) >= 3}

    for existing in existing_parties:
        if gstin and existing.gstin == gstin:
            continue
        if existing.normalized_name == norm_target:
            warnings.append(
                f"Exact normalized name match with existing party "
                f"'{existing.name}' ({existing.id})."
            )
            continue
        if not gstin and norm_tokens:
            existing_tokens = {
                tok for tok in re.split(r"[^a-z0-9]+", existing.normalized_name) if len(tok) >= 3
            }
            overlap = norm_tokens & existing_tokens
            if overlap and len(overlap) >= max(1, min(len(norm_tokens), len(existing_tokens))):
                warnings.append(
                    "High token similarity with unregistered/existing party "
                    f"'{existing.name}' ({existing.id})."
                )
    return warnings


def validate_party_gstin_and_state(
    *,
    gstin: str | None,
    state_code: str | None,
) -> tuple[str | None, str | None]:
    """Normalize and validate optional GSTIN and state code against Indian GST rules."""
    norm_gstin = normalize_gstin(gstin)
    norm_state = normalize_state_code(state_code)
    if norm_gstin is not None:
        result = validate_gstin(norm_gstin)
        if not result.is_valid:
            raise ValueError(result.message or f"Invalid GSTIN '{norm_gstin}'.")
        if norm_state is not None and norm_state != norm_gstin[:2]:
            raise ValueError(
                f"State code '{norm_state}' does not match GSTIN state prefix '{norm_gstin[:2]}'."
            )
        norm_state = norm_gstin[:2]
    return norm_gstin, norm_state


def normalize_invoice_payload_and_validate(
    *,
    client: Client,
    payload: _InvoiceCreate,
    field_confidence: float = 1.0,
    duplicate_matches_found: int = 0,
    existing_validation_issues: list[str] | None = None,
) -> tuple[str, list[str], list[InvoiceLine]]:
    """Run deterministic financial, GST, and tenant-party checks on an accounting invoice."""
    issues: list[str] = list(existing_validation_issues or [])

    if payload.due_date is not None and payload.due_date < payload.invoice_date:
        issues.append("DUE_DATE_BEFORE_INVOICE_DATE")

    period = payload.period or derive_period_from_date(payload.invoice_date)
    if period != derive_period_from_date(payload.invoice_date):
        issues.append("INVOICE_PERIOD_DATE_MISMATCH")

    taxable = quantize_money(payload.taxable_total)
    cgst = quantize_money(payload.cgst_total)
    sgst = quantize_money(payload.sgst_total)
    igst = quantize_money(payload.igst_total)
    cess = quantize_money(payload.cess_total)
    tcs = quantize_money(payload.tcs_amount)
    round_off = quantize_money(payload.round_off)
    grand_total = quantize_money(payload.grand_total)

    expected_grand = quantize_money(taxable + cgst + sgst + igst + cess + tcs + round_off)
    if abs(expected_grand - grand_total) > _MATH_TOLERANCE:
        issues.append(f"GRAND_TOTAL_MISMATCH: expected {expected_grand:.2f}, got {grand_total:.2f}")

    if payload.lines:
        line_taxable = quantize_money(
            sum((line.taxable_value for line in payload.lines), Decimal("0.00"))
        )
        line_cgst = quantize_money(sum((line.cgst for line in payload.lines), Decimal("0.00")))
        line_sgst = quantize_money(sum((line.sgst for line in payload.lines), Decimal("0.00")))
        line_igst = quantize_money(sum((line.igst for line in payload.lines), Decimal("0.00")))
        if abs(line_taxable - taxable) > _MATH_TOLERANCE:
            issues.append(
                f"LINE_TAXABLE_SUM_MISMATCH: lines {line_taxable:.2f} vs header {taxable:.2f}"
            )
        if abs(line_cgst - cgst) > _MATH_TOLERANCE:
            issues.append(f"LINE_CGST_SUM_MISMATCH: lines {line_cgst:.2f} vs header {cgst:.2f}")
        if abs(line_sgst - sgst) > _MATH_TOLERANCE:
            issues.append(f"LINE_SGST_SUM_MISMATCH: lines {line_sgst:.2f} vs header {sgst:.2f}")
        if abs(line_igst - igst) > _MATH_TOLERANCE:
            issues.append(f"LINE_IGST_SUM_MISMATCH: lines {line_igst:.2f} vs header {igst:.2f}")

    if (cgst > Decimal("0.00") or sgst > Decimal("0.00")) and igst > Decimal("0.00"):
        issues.append("MIXED_INTRA_AND_INTER_STATE_TAX")
    if cgst != sgst and (cgst > Decimal("0.00") or sgst > Decimal("0.00")):
        issues.append("CGST_SGST_UNEQUAL")

    if payload.is_reverse_charge:
        issues.append("REVERSE_CHARGE_REVIEW_REQUIRED")

    if duplicate_matches_found > 0:
        issues.append("SUSPECTED_DUPLICATE_INVOICE_NUMBER")

    if field_confidence < KEY_FIELD_CONFIDENCE_THRESHOLD:
        issues.append(
            f"LOW_EXTRACTION_CONFIDENCE: {field_confidence:.2f} < "
            f"{KEY_FIELD_CONFIDENCE_THRESHOLD:.2f}"
        )

    # Check counterparty GSTIN validity and tenant GSTIN consistency
    if payload.party and payload.party.gstin:
        party_gstin_res = validate_gstin(payload.party.gstin)
        if not party_gstin_res.is_valid:
            msg = party_gstin_res.message or f"Invalid GSTIN '{payload.party.gstin}'."
            code_prefix = "GSTIN_INVALID_CHECKSUM" if "Mod-36" in msg else "GSTIN_INVALID_FORMAT"
            if not any(msg in existing for existing in issues):
                issues.append(f"{code_prefix}: {msg}")

    # Check tenant GSTIN consistency when client has a GSTIN and counterparty GSTIN is present
    if (
        client.gstin
        and payload.party
        and payload.party.gstin
        and normalize_gstin(client.gstin) == normalize_gstin(payload.party.gstin)
    ):
        issues.append("COUNTERPARTY_GSTIN_MATCHES_CLIENT")

    # Convert lines to public InvoiceLine models
    normalized_lines = [
        InvoiceLine(
            description=line.description,
            hsn_code=line.hsn_code,
            quantity=line.quantity,
            unit_price=quantize_money(line.unit_price),
            taxable_value=quantize_money(line.taxable_value),
            gst_rate=line.gst_rate,
            cgst=quantize_money(line.cgst),
            sgst=quantize_money(line.sgst),
            igst=quantize_money(line.igst),
        )
        for line in payload.lines
    ]

    hard_errors = [
        issue
        for issue in issues
        if issue.startswith("GRAND_TOTAL_MISMATCH")
        or issue.startswith("LINE_")
        or issue.startswith("GSTIN_")
        or issue.startswith("INVALID_PARTY_GSTIN")
        or issue
        in (
            "MIXED_INTRA_AND_INTER_STATE_TAX",
            "CGST_SGST_UNEQUAL",
            "DUE_DATE_BEFORE_INVOICE_DATE",
            "TENANT_GSTIN_MISMATCH",
        )
    ]
    if hard_errors:
        validation_status = "invalid"
    elif issues:
        validation_status = "needs_review"
    else:
        validation_status = "valid"

    return validation_status, issues, normalized_lines


def build_invoice_create_from_extraction(
    *,
    extraction: DocumentExtractionOut,
    client: Client,
    party_id: Any = None,
    document_kind: InvoiceDocumentKind = InvoiceDocumentKind.invoice,
    related_invoice_id: Any = None,
    due_date: date | None = None,
    allow_duplicate_for_review: bool = True,
) -> tuple[_InvoiceCreate, list[str], float, dict[str, Any]]:
    """Map a persisted Phase 2 DocumentExtractionOut into an AccountingInvoiceCreate."""
    if extraction.doc_type not in (
        BookkeepingDocType.sales_invoice,
        BookkeepingDocType.purchase_invoice,
    ):
        raise ValueError(
            f"Extraction {extraction.id} has doc_type '{extraction.doc_type.value}', "
            "which is not an invoice."
        )

    parsed = ExtractedInvoicePayload.model_validate(extraction.extracted_payload)
    direction = "sales" if extraction.doc_type == BookkeepingDocType.sales_invoice else "purchase"
    counterparty = parsed.buyer if direction == "sales" else parsed.supplier
    own_party = parsed.supplier if direction == "sales" else parsed.buyer

    issues: list[str] = [
        f"{issue.code}: {issue.message}"
        for issue in (extraction.validation_errors + extraction.validation_warnings)
    ]

    if own_party.gstin:
        own_gstin_res = validate_gstin(own_party.gstin)
        if not own_gstin_res.is_valid:
            msg = own_gstin_res.message or f"Invalid GSTIN '{own_party.gstin}'."
            code_prefix = "GSTIN_INVALID_CHECKSUM" if "Mod-36" in msg else "GSTIN_INVALID_FORMAT"
            if not any(msg in existing for existing in issues):
                issues.append(f"{code_prefix}: {msg}")

    # Re-Audit Issue B defense: unrelated third-party GSTIN check on B2B invoices
    if client.gstin and own_party.gstin:
        if normalize_gstin(own_party.gstin) != normalize_gstin(client.gstin):
            issues.append("TENANT_GSTIN_MISMATCH")
    elif (
        client.gstin
        and counterparty.gstin
        and normalize_gstin(counterparty.gstin) == normalize_gstin(client.gstin)
    ):
        issues.append("TENANT_GSTIN_MISMATCH")

    # Preserve non-INR currency explicitly when extracted currency metadata is present
    currency = "INR"
    raw_currency = extraction.extracted_payload.get("currency")
    if isinstance(raw_currency, str) and raw_currency.strip():
        currency = raw_currency.strip().upper()
        if currency != "INR":
            issues.append(f"FOREIGN_CURRENCY_REVIEW_REQUIRED:{currency}")

    lines = [
        _LineInput(
            description=line.description,
            hsn_code=line.hsn_code,
            quantity=line.quantity,
            unit_price=line.unit_price,
            taxable_value=line.taxable_value,
            gst_rate=line.gst_rate,
            cgst=line.cgst,
            sgst=line.sgst,
            igst=line.igst,
        )
        for line in parsed.lines
    ]

    create_payload = _InvoiceCreate(
        direction=direction,
        document_kind=document_kind,
        related_invoice_id=related_invoice_id,
        document_id=extraction.document_id,
        party_id=party_id,
        party=counterparty,
        place_of_supply=parsed.place_of_supply,
        invoice_number=parsed.invoice_number,
        invoice_date=parsed.invoice_date,
        due_date=due_date,
        period=parsed.period,
        currency=currency,
        is_reverse_charge=parsed.is_reverse_charge,
        lines=lines,
        taxable_total=parsed.taxable_total,
        cgst_total=parsed.cgst_total,
        sgst_total=parsed.sgst_total,
        igst_total=parsed.igst_total,
        cess_total=parsed.cess_total,
        tcs_amount=parsed.tcs_amount,
        round_off=parsed.round_off,
        grand_total=parsed.grand_total,
        allow_duplicate_for_review=allow_duplicate_for_review,
    )
    confidence = extraction.overall_confidence if extraction.overall_confidence is not None else 0.0
    snapshot = {
        "extraction_id": str(extraction.id),
        "extractor_version": extraction.extractor_version,
        "overall_confidence": confidence,
        "extracted_payload": extraction.extracted_payload,
    }
    return create_payload, issues, confidence, snapshot


def classify_expense_workflow_status(
    *,
    classification: ExpenseClassification,
    is_business_expense: bool,
    category_confidence: float,
) -> tuple[str, list[str]]:
    """Enforce deterministic business vs personal and confidence review thresholds."""
    reasons: list[str] = []
    if classification == ExpenseClassification.ambiguous:
        reasons.append("EXPENSE_BUSINESS_PERSONAL_AMBIGUITY")
    if classification == ExpenseClassification.personal and is_business_expense:
        reasons.append("PERSONAL_EXPENSE_CANNOT_BE_BUSINESS_DEDUCTION")
    if category_confidence < CATEGORY_CONFIDENCE_THRESHOLD:
        reasons.append(
            f"LOW_CATEGORY_CONFIDENCE: {category_confidence:.2f} < "
            f"{CATEGORY_CONFIDENCE_THRESHOLD:.2f}"
        )
    if reasons:
        return "needs_review", reasons
    return "draft", []


def build_invoice_posting_lines(
    *,
    direction: str,
    document_kind: InvoiceDocumentKind,
    taxable_total: Decimal,
    cgst_total: Decimal,
    sgst_total: Decimal,
    igst_total: Decimal,
    cess_total: Decimal,
    tcs_amount: Decimal,
    round_off: Decimal,
    grand_total: Decimal,
    is_reverse_charge: bool,
    party_id: Any,
    ar_or_ap_account_id: Any,
    rev_or_exp_account_id: Any,
    input_or_output_gst_account_id: Any,
    rcm_output_gst_account_id: Any | None,
    rounding_account_id: Any,
    memo_prefix: str,
) -> list[JournalLineInput]:
    """Construct balanced double-entry journal lines for invoices and credit/debit notes."""
    tax_total = quantize_money(cgst_total + sgst_total + igst_total + cess_total + tcs_amount)
    taxable = quantize_money(taxable_total)
    ro = quantize_money(round_off)
    grand = quantize_money(grand_total)

    expected = quantize_money(taxable + tax_total + ro)
    if expected != grand:
        raise ValueError(
            f"Cannot build journal: grand_total ({grand:.2f}) != "
            f"taxable + tax + round_off ({expected:.2f})."
        )

    lines: list[JournalLineInput] = []

    if direction == "sales":
        # Standard sales invoice: Dr AR, Cr Sales, Cr Output GST (+ round-off)
        # Sales credit note reverses these signs: Cr AR, Dr Sales, Dr Output GST
        invert = document_kind == InvoiceDocumentKind.credit_note
        if document_kind == InvoiceDocumentKind.debit_note:
            # Supplementary sales debit note behaves like additional sales receivable
            invert = False

        if grand > Decimal("0.00"):
            lines.append(
                JournalLineInput(
                    account_id=ar_or_ap_account_id,
                    party_id=party_id,
                    debit=Decimal("0.00") if invert else grand,
                    credit=grand if invert else Decimal("0.00"),
                    memo=f"{memo_prefix} - Customer Receivable",
                )
            )
        if taxable > Decimal("0.00"):
            lines.append(
                JournalLineInput(
                    account_id=rev_or_exp_account_id,
                    party_id=party_id,
                    debit=taxable if invert else Decimal("0.00"),
                    credit=Decimal("0.00") if invert else taxable,
                    memo=f"{memo_prefix} - Sales Revenue",
                )
            )
        if tax_total > Decimal("0.00"):
            lines.append(
                JournalLineInput(
                    account_id=input_or_output_gst_account_id,
                    party_id=party_id,
                    debit=tax_total if invert else Decimal("0.00"),
                    credit=Decimal("0.00") if invert else tax_total,
                    memo=f"{memo_prefix} - Output GST",
                )
            )
        if ro != Decimal("0.00"):
            abs_ro = abs(ro)
            # Positive round-off increases AR (credit round-off offset)
            ro_credit = (
                abs_ro if (ro > 0 and not invert) or (ro < 0 and invert) else Decimal("0.00")
            )
            ro_debit = Decimal("0.00") if ro_credit > 0 else abs_ro
            lines.append(
                JournalLineInput(
                    account_id=rounding_account_id,
                    party_id=party_id,
                    debit=ro_debit,
                    credit=ro_credit,
                    memo=f"{memo_prefix} - Rounding Adjustment",
                )
            )
    else:
        # Purchase bill / purchase debit note
        invert = document_kind == InvoiceDocumentKind.debit_note
        if is_reverse_charge:
            if rcm_output_gst_account_id is None:
                raise ValueError("Reverse charge purchase requires Output GST Payable account.")
            payable_amt = quantize_money(taxable + ro)
            if taxable > Decimal("0.00"):
                lines.append(
                    JournalLineInput(
                        account_id=rev_or_exp_account_id,
                        party_id=party_id,
                        debit=Decimal("0.00") if invert else taxable,
                        credit=taxable if invert else Decimal("0.00"),
                        memo=f"{memo_prefix} - Purchase (RCM)",
                    )
                )
            if tax_total > Decimal("0.00"):
                lines.append(
                    JournalLineInput(
                        account_id=input_or_output_gst_account_id,
                        party_id=party_id,
                        debit=Decimal("0.00") if invert else tax_total,
                        credit=tax_total if invert else Decimal("0.00"),
                        memo=f"{memo_prefix} - Input GST (RCM)",
                    )
                )
                lines.append(
                    JournalLineInput(
                        account_id=rcm_output_gst_account_id,
                        party_id=party_id,
                        debit=tax_total if invert else Decimal("0.00"),
                        credit=Decimal("0.00") if invert else tax_total,
                        memo=f"{memo_prefix} - RCM Output GST Liability",
                    )
                )
            if ro != Decimal("0.00"):
                abs_ro = abs(ro)
                ro_debit = (
                    abs_ro if (ro > 0 and not invert) or (ro < 0 and invert) else Decimal("0.00")
                )
                ro_credit = Decimal("0.00") if ro_debit > 0 else abs_ro
                lines.append(
                    JournalLineInput(
                        account_id=rounding_account_id,
                        party_id=party_id,
                        debit=ro_debit,
                        credit=ro_credit,
                        memo=f"{memo_prefix} - Rounding Adjustment",
                    )
                )
            if payable_amt > Decimal("0.00"):
                lines.append(
                    JournalLineInput(
                        account_id=ar_or_ap_account_id,
                        party_id=party_id,
                        debit=payable_amt if invert else Decimal("0.00"),
                        credit=Decimal("0.00") if invert else payable_amt,
                        memo=f"{memo_prefix} - Vendor Payable (excl. RCM GST)",
                    )
                )
        else:
            if taxable > Decimal("0.00"):
                lines.append(
                    JournalLineInput(
                        account_id=rev_or_exp_account_id,
                        party_id=party_id,
                        debit=Decimal("0.00") if invert else taxable,
                        credit=taxable if invert else Decimal("0.00"),
                        memo=f"{memo_prefix} - Purchase / Expense",
                    )
                )
            if tax_total > Decimal("0.00"):
                lines.append(
                    JournalLineInput(
                        account_id=input_or_output_gst_account_id,
                        party_id=party_id,
                        debit=Decimal("0.00") if invert else tax_total,
                        credit=tax_total if invert else Decimal("0.00"),
                        memo=f"{memo_prefix} - Input GST Credit",
                    )
                )
            if ro != Decimal("0.00"):
                abs_ro = abs(ro)
                ro_debit = (
                    abs_ro if (ro > 0 and not invert) or (ro < 0 and invert) else Decimal("0.00")
                )
                ro_credit = Decimal("0.00") if ro_debit > 0 else abs_ro
                lines.append(
                    JournalLineInput(
                        account_id=rounding_account_id,
                        party_id=party_id,
                        debit=ro_debit,
                        credit=ro_credit,
                        memo=f"{memo_prefix} - Rounding Adjustment",
                    )
                )
            if grand > Decimal("0.00"):
                lines.append(
                    JournalLineInput(
                        account_id=ar_or_ap_account_id,
                        party_id=party_id,
                        debit=grand if invert else Decimal("0.00"),
                        credit=Decimal("0.00") if invert else grand,
                        memo=f"{memo_prefix} - Vendor Payable",
                    )
                )

    validate_balanced_lines(lines)
    return lines


def build_expense_posting_lines(
    *,
    is_business_expense: bool,
    taxable_amount: Decimal,
    gst_total: Decimal,
    total_amount: Decimal,
    party_id: Any,
    expense_account_id: Any,
    drawings_account_id: Any,
    input_gst_account_id: Any,
    payment_account_id: Any,
    memo_prefix: str,
    cess_amount: Decimal = Decimal("0.00"),
    round_off: Decimal = Decimal("0.00"),
    rounding_account_id: Any = None,
) -> list[JournalLineInput]:
    """Construct balanced journal lines keeping business expenses and owner drawings separated."""
    total = quantize_money(total_amount)
    taxable = quantize_money(taxable_amount)
    tax_total = quantize_money(gst_total + cess_amount)
    ro = quantize_money(round_off)

    lines: list[JournalLineInput] = []
    if is_business_expense:
        expected = quantize_money(taxable + tax_total + ro)
        if expected != total:
            raise ValueError(
                f"Business expense total ({total:.2f}) != "
                f"taxable ({taxable:.2f}) + tax ({tax_total:.2f}) + round_off ({ro:.2f})."
            )
        if taxable > Decimal("0.00"):
            lines.append(
                JournalLineInput(
                    account_id=expense_account_id,
                    party_id=party_id,
                    debit=taxable,
                    credit=Decimal("0.00"),
                    memo=f"{memo_prefix} - Business Expense",
                )
            )
        if tax_total > Decimal("0.00"):
            lines.append(
                JournalLineInput(
                    account_id=input_gst_account_id,
                    party_id=party_id,
                    debit=tax_total,
                    credit=Decimal("0.00"),
                    memo=f"{memo_prefix} - Input GST",
                )
            )
        if ro != Decimal("0.00"):
            abs_ro = abs(ro)
            target_rounding_acct = (
                rounding_account_id if rounding_account_id is not None else expense_account_id
            )
            lines.append(
                JournalLineInput(
                    account_id=target_rounding_acct,
                    party_id=party_id,
                    debit=abs_ro if ro > Decimal("0.00") else Decimal("0.00"),
                    credit=Decimal("0.00") if ro > Decimal("0.00") else abs_ro,
                    memo=f"{memo_prefix} - Rounding Adjustment",
                )
            )
        lines.append(
            JournalLineInput(
                account_id=payment_account_id,
                party_id=party_id,
                debit=Decimal("0.00"),
                credit=total,
                memo=f"{memo_prefix} - Payment / Payable",
            )
        )
    else:
        # Personal expense paid via business account posts ONLY to Owner Drawings, never P&L/ITC
        lines.append(
            JournalLineInput(
                account_id=drawings_account_id,
                party_id=party_id,
                debit=total,
                credit=Decimal("0.00"),
                memo=f"{memo_prefix} - Owner Personal Drawing (Excluded from Business Expense/ITC)",
            )
        )
        lines.append(
            JournalLineInput(
                account_id=payment_account_id,
                party_id=party_id,
                debit=Decimal("0.00"),
                credit=total,
                memo=f"{memo_prefix} - Bank/Cash Draw",
            )
        )

    validate_balanced_lines(lines)
    return lines


def validate_balanced_lines(lines: list[JournalLineInput]) -> tuple[Decimal, Decimal]:
    """Validate >=2 one-sided positive lines and exact debit == credit equality."""
    if len(lines) < 2:
        raise ValueError("A double-entry journal must contain at least 2 lines.")
    total_debit = Decimal("0.00")
    total_credit = Decimal("0.00")
    for line in lines:
        d = quantize_money(line.debit)
        c = quantize_money(line.credit)
        if (d > Decimal("0.00") and c > Decimal("0.00")) or (
            d == Decimal("0.00") and c == Decimal("0.00")
        ):
            raise ValueError("Every journal line must be strictly positive on debit OR credit.")
        total_debit = quantize_money(total_debit + d)
        total_credit = quantize_money(total_credit + c)
    if total_debit <= Decimal("0.00") or total_debit != total_credit:
        raise ValueError(
            f"Unbalanced journal entry: total_debit={total_debit:.2f} != "
            f"total_credit={total_credit:.2f}."
        )
    return total_debit, total_credit


def extract_receipt_defaults(
    extraction: DocumentExtractionOut,
) -> tuple[
    str,
    date,
    Decimal,
    Decimal,
    Decimal,
    Decimal,
    Decimal,
    Decimal,
    Decimal,
    str,
    bool,
    float | None,
]:
    """Extract normalized amounts, currency, and hints from an expense_receipt extraction."""
    if extraction.doc_type != BookkeepingDocType.expense_receipt:
        raise ValueError(
            f"Extraction {extraction.id} has doc_type '{extraction.doc_type.value}', "
            "expected 'expense_receipt'."
        )
    receipt = ExtractedReceiptPayload.model_validate(extraction.extracted_payload)
    if receipt.receipt_date is None:
        raise ValueError(
            f"Expense receipt extraction {extraction.id} is missing receipt_date "
            "and requires review."
        )
    taxable = quantize_money(receipt.taxable_total)
    cgst = quantize_money(receipt.cgst_total)
    sgst = quantize_money(receipt.sgst_total)
    igst = quantize_money(receipt.igst_total)
    cess = quantize_money(receipt.cess_total)
    round_off = quantize_money(receipt.round_off)
    total = quantize_money(receipt.grand_total)
    currency = (receipt.currency or "INR").strip().upper()
    return (
        receipt.merchant_name,
        receipt.receipt_date,
        taxable,
        cgst,
        sgst,
        igst,
        cess,
        round_off,
        total,
        currency,
        receipt.is_business_expense_ambiguous,
        receipt.category_confidence,
    )
