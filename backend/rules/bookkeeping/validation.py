"""Deterministic financial, GST, date, bank-balance, and confidence validation rules."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from backend.rules.gst.india_gst import (
    is_common_gst_rate,
    is_valid_state_code,
    normalize_gstin,
    normalize_state_code,
    validate_gstin,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    Client,
    ExtractedBankStatementPayload,
    ExtractedInvoiceLine,
    ExtractedInvoicePayload,
    ExtractedReceiptPayload,
    ExtractionValidationIssue,
    ExtractionValidationStatus,
    ExtractionValidationSummary,
    GeminiExtractionOutput,
)

KEY_FIELD_CONFIDENCE_THRESHOLD = 0.80
CATEGORY_CONFIDENCE_THRESHOLD = 0.70
EXACT_ROUNDING_TOLERANCE = Decimal("0.02")
ROUNDING_WARNING_TOLERANCE = Decimal("1.00")
_TWO_PLACES = Decimal("0.01")
_HUNDRED = Decimal("100")


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _add_issue(
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
    *,
    code: str,
    severity: str,
    field_path: str | None,
    message: str,
) -> None:
    issue = ExtractionValidationIssue(
        code=code,
        severity="error" if severity == "error" else "warning",
        field_path=field_path,
        message=message[:400],
    )
    if severity == "error":
        errors.append(issue)
    else:
        warnings.append(issue)


def _compare_amount(
    actual: Decimal,
    expected: Decimal,
    *,
    code: str,
    field_path: str,
    label: str,
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
) -> None:
    diff = abs(_q2(actual) - _q2(expected))
    if diff <= EXACT_ROUNDING_TOLERANCE:
        return
    if diff <= ROUNDING_WARNING_TOLERANCE:
        _add_issue(
            errors,
            warnings,
            code=f"{code}_ROUNDING",
            severity="warning",
            field_path=field_path,
            message=(
                f"{label} differs by INR {diff:.2f} (actual {actual:.2f}, expected {expected:.2f})."
            ),
        )
        return
    _add_issue(
        errors,
        warnings,
        code=code,
        severity="error",
        field_path=field_path,
        message=f"{label} mismatch: actual INR {actual:.2f}, expected INR {expected:.2f}.",
    )


def _validate_party_gst_and_state(
    *,
    gstin: str | None,
    state_code: str | None,
    prefix_path: str,
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
) -> str | None:
    resolved_state: str | None = None
    norm_state = normalize_state_code(state_code)
    if norm_state is not None:
        if not is_valid_state_code(norm_state):
            _add_issue(
                errors,
                warnings,
                code="INVALID_STATE_CODE",
                severity="error",
                field_path=f"{prefix_path}.state_code",
                message=f"State code '{norm_state}' is not a valid 2-digit Indian GST state code.",
            )
        else:
            resolved_state = norm_state

    norm_gstin = normalize_gstin(gstin)
    if norm_gstin is not None:
        res = validate_gstin(norm_gstin)
        if not res.is_valid:
            _add_issue(
                errors,
                warnings,
                code=res.error_code or "INVALID_GSTIN",
                severity="error",
                field_path=f"{prefix_path}.gstin",
                message=res.message or "Invalid GSTIN.",
            )
        else:
            if resolved_state is not None and res.state_code != resolved_state:
                _add_issue(
                    errors,
                    warnings,
                    code="GSTIN_STATE_MISMATCH",
                    severity="error",
                    field_path=f"{prefix_path}.state_code",
                    message=(
                        f"State code '{resolved_state}' does not match GSTIN state prefix "
                        f"'{res.state_code}'."
                    ),
                )
            resolved_state = res.state_code
    return resolved_state


def _validate_date_and_period(
    *,
    doc_date: date | None,
    period: str | None,
    date_field: str,
    period_field: str,
    reference_today: date,
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
) -> None:
    if doc_date is None:
        _add_issue(
            errors,
            warnings,
            code="DOCUMENT_DATE_MISSING",
            severity="warning",
            field_path=date_field,
            message="Document date could not be extracted cleanly.",
        )
        if period is None:
            _add_issue(
                errors,
                warnings,
                code="MISSING_FINANCIAL_PERIOD",
                severity="warning",
                field_path=period_field,
                message="Financial period (YYYY-MM) is missing.",
            )
        return

    if doc_date > reference_today + timedelta(days=2):
        _add_issue(
            errors,
            warnings,
            code="DOCUMENT_DATE_IN_FUTURE",
            severity="warning",
            field_path=date_field,
            message=f"Extracted date {doc_date.isoformat()} is in the future.",
        )
    if period is None:
        _add_issue(
            errors,
            warnings,
            code="MISSING_FINANCIAL_PERIOD",
            severity="warning",
            field_path=period_field,
            message="Financial period (YYYY-MM) is missing.",
        )
        return
    derived_period = doc_date.strftime("%Y-%m")
    if period != derived_period:
        _add_issue(
            errors,
            warnings,
            code="PERIOD_DATE_MISMATCH",
            severity="error",
            field_path=period_field,
            message=(
                f"Extracted period '{period}' does not match date '{doc_date.isoformat()}' "
                f"(expected '{derived_period}')."
            ),
        )


def _validate_tax_supply_and_lines(
    *,
    lines: list[ExtractedInvoiceLine],
    taxable_total: Decimal,
    cgst_total: Decimal,
    sgst_total: Decimal,
    igst_total: Decimal,
    cess_total: Decimal = Decimal("0.00"),
    tcs_amount: Decimal = Decimal("0.00"),
    round_off: Decimal = Decimal("0.00"),
    grand_total: Decimal,
    origin_state: str | None,
    supply_state: str | None,
    is_sez_or_zero_rated: bool = False,
    supplier_gstin_present: bool = True,
    allow_missing_lines: bool = False,
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
) -> None:
    if any(
        val < Decimal("0.00")
        for val in (taxable_total, cgst_total, sgst_total, igst_total, cess_total, tcs_amount)
    ):
        _add_issue(
            errors,
            warnings,
            code="NEGATIVE_HEADER_AMOUNT",
            severity="error",
            field_path="taxable_total",
            message="Header taxable, tax, cess, and TCS totals must be non-negative.",
        )

    if abs(round_off) > Decimal("5.00"):
        _add_issue(
            errors,
            warnings,
            code="EXCESSIVE_ROUND_OFF",
            severity="warning",
            field_path="round_off",
            message=f"Invoice round-off adjustment INR {round_off:.2f} exceeds INR 5.00.",
        )

    if lines:
        sum_taxable = Decimal("0.00")
        sum_cgst = Decimal("0.00")
        sum_sgst = Decimal("0.00")
        sum_igst = Decimal("0.00")
        for idx, line in enumerate(lines):
            if line.quantity <= Decimal("0"):
                _add_issue(
                    errors,
                    warnings,
                    code="NON_POSITIVE_LINE_QUANTITY",
                    severity="error",
                    field_path=f"lines[{idx}].quantity",
                    message=f"Line {idx + 1} quantity must be positive.",
                )
            if any(
                val < Decimal("0")
                for val in (
                    line.unit_price,
                    line.taxable_value,
                    line.gst_rate,
                    line.cgst,
                    line.sgst,
                    line.igst,
                )
            ):
                _add_issue(
                    errors,
                    warnings,
                    code="NEGATIVE_LINE_VALUE",
                    severity="error",
                    field_path=f"lines[{idx}]",
                    message=f"Line {idx + 1} prices, rates, and taxes must be non-negative.",
                )
            if line.gst_rate < Decimal("0") or line.gst_rate > Decimal("100"):
                _add_issue(
                    errors,
                    warnings,
                    code="INVALID_GST_RATE_RANGE",
                    severity="error",
                    field_path=f"lines[{idx}].gst_rate",
                    message=f"Line {idx + 1} GST rate {line.gst_rate}% must be within 0-100%.",
                )
            elif not is_common_gst_rate(line.gst_rate):
                _add_issue(
                    errors,
                    warnings,
                    code="UNCOMMON_GST_RATE",
                    severity="warning",
                    field_path=f"lines[{idx}].gst_rate",
                    message=(
                        f"Line {idx + 1} GST rate {line.gst_rate}% is not a standard slab; "
                        "verify applicable GST category or exemption."
                    ),
                )

            expected_taxable = _q2(line.quantity * line.unit_price)
            _compare_amount(
                line.taxable_value,
                expected_taxable,
                code="LINE_TAXABLE_MISMATCH",
                field_path=f"lines[{idx}].taxable_value",
                label=f"Line {idx + 1} taxable_value",
                errors=errors,
                warnings=warnings,
            )
            expected_line_tax = _q2(line.taxable_value * line.gst_rate / _HUNDRED)
            actual_line_tax = line.cgst + line.sgst + line.igst
            _compare_amount(
                actual_line_tax,
                expected_line_tax,
                code="LINE_GST_MISMATCH",
                field_path=f"lines[{idx}]",
                label=f"Line {idx + 1} total GST (rate {line.gst_rate}%)",
                errors=errors,
                warnings=warnings,
            )
            if line.igst > Decimal("0.00") and (
                line.cgst > Decimal("0.00") or line.sgst > Decimal("0.00")
            ):
                _add_issue(
                    errors,
                    warnings,
                    code="MIXED_INTRA_INTER_TAX",
                    severity="error",
                    field_path=f"lines[{idx}]",
                    message=f"Line {idx + 1} mixes IGST with CGST/SGST.",
                )
            if (line.cgst > Decimal("0.00") or line.sgst > Decimal("0.00")) and abs(
                _q2(line.cgst) - _q2(line.sgst)
            ) > EXACT_ROUNDING_TOLERANCE:
                _add_issue(
                    errors,
                    warnings,
                    code="LINE_CGST_SGST_ASYMMETRY",
                    severity="error",
                    field_path=f"lines[{idx}]",
                    message=(
                        f"Line {idx + 1} CGST ({line.cgst:.2f}) and SGST ({line.sgst:.2f}) "
                        "must match."
                    ),
                )
            sum_taxable += line.taxable_value
            sum_cgst += line.cgst
            sum_sgst += line.sgst
            sum_igst += line.igst

        _compare_amount(
            taxable_total,
            sum_taxable,
            code="HEADER_TAXABLE_SUM_MISMATCH",
            field_path="taxable_total",
            label="Header taxable_total vs sum of lines",
            errors=errors,
            warnings=warnings,
        )
        _compare_amount(
            cgst_total,
            sum_cgst,
            code="HEADER_CGST_SUM_MISMATCH",
            field_path="cgst_total",
            label="Header cgst_total vs sum of lines",
            errors=errors,
            warnings=warnings,
        )
        _compare_amount(
            sgst_total,
            sum_sgst,
            code="HEADER_SGST_SUM_MISMATCH",
            field_path="sgst_total",
            label="Header sgst_total vs sum of lines",
            errors=errors,
            warnings=warnings,
        )
        _compare_amount(
            igst_total,
            sum_igst,
            code="HEADER_IGST_SUM_MISMATCH",
            field_path="igst_total",
            label="Header igst_total vs sum of lines",
            errors=errors,
            warnings=warnings,
        )
    elif not allow_missing_lines and (
        taxable_total > Decimal("0.00") or grand_total > Decimal("0.00")
    ):
        _add_issue(
            errors,
            warnings,
            code="MISSING_LINE_ITEMS",
            severity="warning",
            field_path="lines",
            message="No invoice line items were extracted; verify taxable rates manually.",
        )

    expected_grand = (
        taxable_total + cgst_total + sgst_total + igst_total + cess_total + tcs_amount + round_off
    )
    _compare_amount(
        grand_total,
        expected_grand,
        code="GRAND_TOTAL_MISMATCH",
        field_path="grand_total",
        label="Grand total vs taxable + taxes + cess + tcs + round_off",
        errors=errors,
        warnings=warnings,
    )
    if grand_total <= Decimal("0.00"):
        _add_issue(
            errors,
            warnings,
            code="NON_POSITIVE_GRAND_TOTAL",
            severity="error",
            field_path="grand_total",
            message="Total amount must be strictly greater than zero.",
        )

    if igst_total > Decimal("0.00") and (
        cgst_total > Decimal("0.00") or sgst_total > Decimal("0.00")
    ):
        _add_issue(
            errors,
            warnings,
            code="MIXED_HEADER_INTRA_INTER_TAX",
            severity="error",
            field_path="igst_total",
            message="Header mixes IGST with CGST/SGST on the same document.",
        )
    if (cgst_total > Decimal("0.00") or sgst_total > Decimal("0.00")) and abs(
        _q2(cgst_total) - _q2(sgst_total)
    ) > EXACT_ROUNDING_TOLERANCE:
        _add_issue(
            errors,
            warnings,
            code="CGST_SGST_ASYMMETRY",
            severity="error",
            field_path="cgst_total",
            message=(
                f"CGST ({cgst_total:.2f}) and SGST ({sgst_total:.2f}) "
                "must match for intra-state GST."
            ),
        )

    total_tax = cgst_total + sgst_total + igst_total
    if total_tax > Decimal("0.00") and not supplier_gstin_present:
        _add_issue(
            errors,
            warnings,
            code="SUPPLIER_GSTIN_MISSING_WITH_TAX",
            severity="warning",
            field_path="supplier.gstin",
            message="GST tax was charged without a supplier GSTIN extracted; verify registration.",
        )

    if origin_state is not None and supply_state is not None and total_tax > Decimal("0.00"):
        if origin_state == supply_state and igst_total > Decimal("0.00"):
            if not is_sez_or_zero_rated:
                _add_issue(
                    errors,
                    warnings,
                    code="INTRA_STATE_IGST_USED",
                    severity="error",
                    field_path="igst_total",
                    message=(
                        f"Intra-state supply ({origin_state} -> {supply_state}) charged "
                        "IGST instead of CGST + SGST."
                    ),
                )
        elif origin_state != supply_state and (
            cgst_total > Decimal("0.00") or sgst_total > Decimal("0.00")
        ):
            _add_issue(
                errors,
                warnings,
                code="INTER_STATE_CGST_SGST_USED",
                severity="error",
                field_path="cgst_total",
                message=(
                    f"Inter-state supply ({origin_state} -> {supply_state}) charged CGST/SGST "
                    "instead of IGST."
                ),
            )


def _validate_invoice_payload(
    *,
    doc_type: BookkeepingDocType,
    payload: ExtractedInvoicePayload,
    client: Client | None,
    reference_today: date,
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
    review_reasons: list[str],
) -> BookkeepingDocType | None:
    if not payload.invoice_number or not payload.invoice_number.strip():
        _add_issue(
            errors,
            warnings,
            code="INVOICE_NUMBER_MISSING",
            severity="warning",
            field_path="invoice_number",
            message="Invoice number could not be extracted.",
        )

    _validate_date_and_period(
        doc_date=payload.invoice_date,
        period=payload.period,
        date_field="invoice_date",
        period_field="period",
        reference_today=reference_today,
        errors=errors,
        warnings=warnings,
    )

    supplier_state = _validate_party_gst_and_state(
        gstin=payload.supplier.gstin,
        state_code=payload.supplier.state_code,
        prefix_path="supplier",
        errors=errors,
        warnings=warnings,
    )
    buyer_state = _validate_party_gst_and_state(
        gstin=payload.buyer.gstin,
        state_code=payload.buyer.state_code,
        prefix_path="buyer",
        errors=errors,
        warnings=warnings,
    )

    pos_state: str | None = None
    norm_pos = normalize_state_code(payload.place_of_supply)
    if norm_pos is not None:
        if not is_valid_state_code(norm_pos):
            _add_issue(
                errors,
                warnings,
                code="INVALID_PLACE_OF_SUPPLY",
                severity="error",
                field_path="place_of_supply",
                message=f"place_of_supply '{norm_pos}' is not a valid Indian GST state code.",
            )
        else:
            pos_state = norm_pos
    else:
        pos_state = buyer_state

    sup_gstin = normalize_gstin(payload.supplier.gstin)
    buy_gstin = normalize_gstin(payload.buyer.gstin)

    _validate_tax_supply_and_lines(
        lines=payload.lines,
        taxable_total=payload.taxable_total,
        cgst_total=payload.cgst_total,
        sgst_total=payload.sgst_total,
        igst_total=payload.igst_total,
        cess_total=payload.cess_total,
        tcs_amount=payload.tcs_amount,
        round_off=payload.round_off,
        grand_total=payload.grand_total,
        origin_state=supplier_state,
        supply_state=pos_state,
        is_sez_or_zero_rated=payload.is_sez_or_zero_rated,
        supplier_gstin_present=sup_gstin is not None,
        allow_missing_lines=False,
        errors=errors,
        warnings=warnings,
    )

    corrected_doc_type: BookkeepingDocType | None = None
    expected_direction = "sales" if doc_type == BookkeepingDocType.sales_invoice else "purchase"
    if payload.direction != expected_direction:
        _add_issue(
            errors,
            warnings,
            code="INVOICE_DIRECTION_MISMATCH",
            severity="warning",
            field_path="direction",
            message=(
                f"Document type '{doc_type.value}' conflicts with payload direction "
                f"'{payload.direction}'."
            ),
        )
        review_reasons.append("Invoice sales/purchase direction mismatch.")

    if client is not None and client.gstin:
        client_gstin = normalize_gstin(client.gstin)
        if sup_gstin == client_gstin and buy_gstin == client_gstin:
            _add_issue(
                errors,
                warnings,
                code="SELF_INVOICING_GSTIN",
                severity="error",
                field_path="buyer.gstin",
                message="Supplier and buyer GSTIN both match the client GSTIN.",
            )
        elif sup_gstin == client_gstin and doc_type != BookkeepingDocType.sales_invoice:
            corrected_doc_type = BookkeepingDocType.sales_invoice
            _add_issue(
                errors,
                warnings,
                code="DIRECTION_CORRECTED_TO_SALES",
                severity="warning",
                field_path="doc_type",
                message="Supplier GSTIN matches client GSTIN; classified as sales_invoice.",
            )
            review_reasons.append("Classification adjusted from supplier GSTIN ownership.")
        elif buy_gstin == client_gstin and doc_type != BookkeepingDocType.purchase_invoice:
            corrected_doc_type = BookkeepingDocType.purchase_invoice
            _add_issue(
                errors,
                warnings,
                code="DIRECTION_CORRECTED_TO_PURCHASE",
                severity="warning",
                field_path="doc_type",
                message="Buyer GSTIN matches client GSTIN; classified as purchase_invoice.",
            )
            review_reasons.append("Classification adjusted from buyer GSTIN ownership.")

        effective_type = corrected_doc_type or doc_type
        if effective_type == BookkeepingDocType.purchase_invoice and buy_gstin is None:
            _add_issue(
                errors,
                warnings,
                code="BUYER_GSTIN_MISSING_FOR_REGISTERED_CLIENT",
                severity="warning",
                field_path="buyer.gstin",
                message=(
                    "Buyer GSTIN was not extracted for a GST-registered client; "
                    "verify ITC eligibility."
                ),
            )

    return corrected_doc_type


def _validate_receipt_payload(
    *,
    payload: ExtractedReceiptPayload,
    reference_today: date,
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
    review_reasons: list[str],
) -> None:
    _validate_date_and_period(
        doc_date=payload.receipt_date,
        period=payload.period,
        date_field="receipt_date",
        period_field="period",
        reference_today=reference_today,
        errors=errors,
        warnings=warnings,
    )
    merchant_state = _validate_party_gst_and_state(
        gstin=payload.merchant_gstin,
        state_code=payload.merchant_state_code,
        prefix_path="merchant",
        errors=errors,
        warnings=warnings,
    )
    pos_state: str | None = None
    norm_pos = normalize_state_code(payload.place_of_supply)
    if norm_pos is not None:
        if not is_valid_state_code(norm_pos):
            _add_issue(
                errors,
                warnings,
                code="INVALID_PLACE_OF_SUPPLY",
                severity="error",
                field_path="place_of_supply",
                message=f"place_of_supply '{norm_pos}' is not a valid Indian GST state code.",
            )
        else:
            pos_state = norm_pos

    # Only enforce intra/inter-state tax regime when place_of_supply was explicitly extracted;
    # merchant_state != supply_state is valid for inter-state receipts (e.g. travel/SaaS IGST).
    _validate_tax_supply_and_lines(
        lines=payload.lines,
        taxable_total=payload.taxable_total,
        cgst_total=payload.cgst_total,
        sgst_total=payload.sgst_total,
        igst_total=payload.igst_total,
        cess_total=payload.cess_total,
        round_off=payload.round_off,
        grand_total=payload.grand_total,
        origin_state=merchant_state,
        supply_state=pos_state,
        supplier_gstin_present=normalize_gstin(payload.merchant_gstin) is not None,
        allow_missing_lines=True,
        errors=errors,
        warnings=warnings,
    )
    if (
        payload.category_confidence is not None
        and payload.category_confidence < CATEGORY_CONFIDENCE_THRESHOLD
    ):
        _add_issue(
            errors,
            warnings,
            code="LOW_CATEGORY_CONFIDENCE",
            severity="warning",
            field_path="category_confidence",
            message=(
                f"Expense category confidence {payload.category_confidence:.2f} is below "
                f"{CATEGORY_CONFIDENCE_THRESHOLD:.2f}."
            ),
        )
        review_reasons.append("Expense category confidence below 0.70 threshold.")
    if payload.is_business_expense_ambiguous:
        _add_issue(
            errors,
            warnings,
            code="BUSINESS_VS_PERSONAL_AMBIGUITY",
            severity="warning",
            field_path="is_business_expense_ambiguous",
            message="Receipt indicates potential business-vs-personal expense ambiguity.",
        )
        review_reasons.append("Business vs personal expense ambiguity.")


def _validate_bank_statement_payload(
    *,
    payload: ExtractedBankStatementPayload,
    reference_today: date,
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
    review_reasons: list[str],
) -> None:
    if (
        payload.statement_period_start is not None
        and payload.statement_period_end is not None
        and payload.statement_period_start > payload.statement_period_end
    ):
        _add_issue(
            errors,
            warnings,
            code="INVALID_STATEMENT_PERIOD",
            severity="error",
            field_path="statement_period_start",
            message="Statement period start date is after end date.",
        )
    if (
        payload.statement_period_end is not None
        and payload.statement_period_end > reference_today + timedelta(days=2)
    ):
        _add_issue(
            errors,
            warnings,
            code="STATEMENT_END_IN_FUTURE",
            severity="warning",
            field_path="statement_period_end",
            message="Statement period end date is in the future.",
        )

    if payload.opening_balance is None or payload.closing_balance is None:
        _add_issue(
            errors,
            warnings,
            code="MISSING_BANK_BALANCE_HEADER",
            severity="warning",
            field_path="closing_balance",
            message=(
                "Statement is missing opening_balance or closing_balance; "
                "balance reconciliation requires manual verification."
            ),
        )
        review_reasons.append("Missing bank opening or closing balance.")

    if not payload.transactions:
        _add_issue(
            errors,
            warnings,
            code="NO_BANK_TRANSACTIONS",
            severity="warning",
            field_path="transactions",
            message="Bank statement contains zero extracted transaction rows.",
        )
        review_reasons.append("No bank transactions extracted.")
        return

    dates = [row.date for row in payload.transactions]
    is_ascending = all(dates[i] <= dates[i + 1] for i in range(len(dates) - 1))
    is_reverse_chronological = (
        len(dates) > 1
        and dates[0] > dates[-1]
        and all(dates[i] >= dates[i + 1] for i in range(len(dates) - 1))
    )

    if is_reverse_chronological:
        ordered_rows = list(reversed(list(enumerate(payload.transactions))))
    else:
        ordered_rows = list(enumerate(payload.transactions))

    check_running_balances = is_ascending or is_reverse_chronological
    if not check_running_balances:
        _add_issue(
            errors,
            warnings,
            code="BANK_TXN_DATES_UNSORTED",
            severity="warning",
            field_path="transactions",
            message=(
                "Bank statement transaction dates are not monotonically ordered; "
                "running balance checks skipped for review."
            ),
        )

    running = payload.opening_balance
    total_credits = Decimal("0.00")
    total_debits = Decimal("0.00")

    for idx, row in ordered_rows:
        if row.amount <= Decimal("0.00"):
            _add_issue(
                errors,
                warnings,
                code="NON_POSITIVE_TXN_AMOUNT",
                severity="error",
                field_path=f"transactions[{idx}].amount",
                message=f"Transaction {idx + 1} amount must be positive.",
            )
        if (
            payload.statement_period_start is not None
            and payload.statement_period_end is not None
            and not (payload.statement_period_start <= row.date <= payload.statement_period_end)
        ):
            _add_issue(
                errors,
                warnings,
                code="TXN_DATE_OUTSIDE_STATEMENT_PERIOD",
                severity="warning",
                field_path=f"transactions[{idx}].date",
                message=(
                    f"Transaction {idx + 1} date {row.date.isoformat()} "
                    "falls outside statement range."
                ),
            )

        delta = row.amount if row.direction == "credit" else -row.amount
        if row.direction == "credit":
            total_credits += row.amount
        else:
            total_debits += row.amount

        if check_running_balances and running is not None and row.balance is not None:
            expected_balance = _q2(running + delta)
            if abs(_q2(row.balance) - expected_balance) > EXACT_ROUNDING_TOLERANCE:
                _add_issue(
                    errors,
                    warnings,
                    code="BANK_RUNNING_BALANCE_MISMATCH",
                    severity="error",
                    field_path=f"transactions[{idx}].balance",
                    message=(
                        f"Row {idx + 1} balance INR {row.balance:.2f} does not match expected "
                        f"INR {expected_balance:.2f}."
                    ),
                )
        if check_running_balances:
            if row.balance is not None:
                running = row.balance
            elif running is not None:
                running = _q2(running + delta)

    if payload.opening_balance is not None and payload.closing_balance is not None:
        expected_closing = _q2(payload.opening_balance + total_credits - total_debits)
        _compare_amount(
            payload.closing_balance,
            expected_closing,
            code="BANK_CLOSING_BALANCE_MISMATCH",
            field_path="closing_balance",
            label="Closing balance vs opening + credits - debits",
            errors=errors,
            warnings=warnings,
        )


def compute_overall_confidence(output: GeminiExtractionOutput) -> float:
    """Compute conservative minimum confidence across classification and field traces."""
    scores = [output.classification_confidence]
    scores.extend(trace.confidence for trace in output.field_traces)
    return round(min(scores), 4)


def _check_provenance_completeness(
    output: GeminiExtractionOutput,
    *,
    errors: list[ExtractionValidationIssue],
    warnings: list[ExtractionValidationIssue],
    review_reasons: list[str],
) -> None:
    if output.doc_type == BookkeepingDocType.other:
        return
    if not output.field_traces:
        _add_issue(
            errors,
            warnings,
            code="MISSING_FIELD_PROVENANCE",
            severity="warning",
            field_path="field_traces",
            message="Extraction did not report field-level confidence or page provenance traces.",
        )
        review_reasons.append("Missing field-level provenance traces.")
        return

    trace_paths = {trace.field_path for trace in output.field_traces}
    if output.doc_type in (BookkeepingDocType.sales_invoice, BookkeepingDocType.purchase_invoice):
        expected_fields = {"invoice_number", "invoice_date", "grand_total"}
    elif output.doc_type == BookkeepingDocType.expense_receipt:
        expected_fields = {"merchant_name", "receipt_date", "grand_total"}
    else:
        expected_fields = {"closing_balance"}

    missing = sorted(expected_fields - trace_paths)
    if missing:
        _add_issue(
            errors,
            warnings,
            code="INCOMPLETE_FIELD_PROVENANCE",
            severity="warning",
            field_path="field_traces",
            message=(f"Field provenance is incomplete; missing traces for: {', '.join(missing)}."),
        )
        review_reasons.append("Incomplete key-field provenance traces.")


def validate_extracted_document(
    output: GeminiExtractionOutput,
    *,
    client: Client | None = None,
    today: date | None = None,
    text_truncated: bool = False,
    truncated_pages: tuple[int, ...] = (),
) -> ExtractionValidationSummary:
    """Validate structured extraction output deterministically outside any LLM."""
    reference_today = today or date.today()
    errors: list[ExtractionValidationIssue] = []
    warnings: list[ExtractionValidationIssue] = []
    review_reasons: list[str] = []
    corrected_doc_type: BookkeepingDocType | None = None

    if text_truncated:
        pages_label = ", ".join(str(p) for p in truncated_pages) if truncated_pages else "unknown"
        _add_issue(
            errors,
            warnings,
            code="DOCUMENT_TEXT_TRUNCATED",
            severity="warning",
            field_path="pages",
            message=(
                f"Document digital text exceeded character limits and was truncated on page(s) "
                f"{pages_label}; manual review required."
            ),
        )
        review_reasons.append("Document text exceeded character limit and was truncated.")

    overall_conf = compute_overall_confidence(output)
    if overall_conf < KEY_FIELD_CONFIDENCE_THRESHOLD:
        _add_issue(
            errors,
            warnings,
            code="LOW_EXTRACTION_CONFIDENCE",
            severity="warning",
            field_path="overall_confidence",
            message=(
                f"Minimum confidence {overall_conf:.2f} is below review threshold "
                f"{KEY_FIELD_CONFIDENCE_THRESHOLD:.2f}."
            ),
        )
        review_reasons.append("Confidence below 0.80 human-review threshold.")

    _check_provenance_completeness(
        output,
        errors=errors,
        warnings=warnings,
        review_reasons=review_reasons,
    )

    if output.doc_type in (
        BookkeepingDocType.sales_invoice,
        BookkeepingDocType.purchase_invoice,
    ):
        if output.invoice is None:
            _add_issue(
                errors,
                warnings,
                code="MISSING_INVOICE_PAYLOAD",
                severity="error",
                field_path="invoice",
                message=f"Classification '{output.doc_type.value}' requires an invoice payload.",
            )
        else:
            corrected_doc_type = _validate_invoice_payload(
                doc_type=output.doc_type,
                payload=output.invoice,
                client=client,
                reference_today=reference_today,
                errors=errors,
                warnings=warnings,
                review_reasons=review_reasons,
            )
    elif output.doc_type == BookkeepingDocType.expense_receipt:
        if output.expense_receipt is None:
            _add_issue(
                errors,
                warnings,
                code="MISSING_RECEIPT_PAYLOAD",
                severity="error",
                field_path="expense_receipt",
                message="Classification 'expense_receipt' requires an expense_receipt payload.",
            )
        else:
            _validate_receipt_payload(
                payload=output.expense_receipt,
                reference_today=reference_today,
                errors=errors,
                warnings=warnings,
                review_reasons=review_reasons,
            )
    elif output.doc_type == BookkeepingDocType.bank_statement:
        if output.bank_statement is None:
            _add_issue(
                errors,
                warnings,
                code="MISSING_BANK_STATEMENT_PAYLOAD",
                severity="error",
                field_path="bank_statement",
                message="Classification 'bank_statement' requires a bank_statement payload.",
            )
        else:
            _validate_bank_statement_payload(
                payload=output.bank_statement,
                reference_today=reference_today,
                errors=errors,
                warnings=warnings,
                review_reasons=review_reasons,
            )
    else:
        _add_issue(
            errors,
            warnings,
            code="OTHER_DOCUMENT_CLASSIFICATION",
            severity="warning",
            field_path="doc_type",
            message="Document classified as 'other' requires human classification review.",
        )
        review_reasons.append("Document classified as other.")

    if errors:
        status = ExtractionValidationStatus.invalid
        needs_review = True
        if not review_reasons:
            review_reasons.append("Deterministic validation errors detected.")
    elif review_reasons or warnings:
        status = ExtractionValidationStatus.needs_review
        needs_review = True
    else:
        status = ExtractionValidationStatus.valid
        needs_review = False

    return ExtractionValidationSummary(
        validation_status=status,
        needs_review=needs_review,
        review_reasons=review_reasons,
        errors=errors,
        warnings=warnings,
        corrected_doc_type=corrected_doc_type,
    )
