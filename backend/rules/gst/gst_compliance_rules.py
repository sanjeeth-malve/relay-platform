"""Versioned deterministic Indian GST rules, validation, reconciliation, GSTR-1 & GSTR-3B."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from backend.rules.bookkeeping.accounting_rules import (
    derive_period_from_date,
    normalize_invoice_number,
    quantize_money,
)
from backend.rules.gst.india_gst import (
    is_valid_state_code,
    normalize_gstin,
    normalize_state_code,
    validate_gstin,
)
from backend.schemas.accounting import AccountingInvoiceOut, ExpenseClassification, ExpenseOut
from backend.schemas.tax import (
    BlockedItcItem,
    DiscrepancySeverity,
    ExternalGstr2bRecord,
    Gstr1B2bReceiverBlock,
    Gstr1B2csSummaryRow,
    Gstr1CreditDebitNoteEntry,
    Gstr1HsnSummaryRow,
    Gstr1InvoiceEntry,
    Gstr1PayloadOut,
    Gstr1SupplyLineItem,
    Gstr3bPayloadOut,
    Gstr3bTaxRow,
    GstReturnDraft,
    GstValidationIssue,
    GstValidationReport,
    OrganizationTaxProfile,
    TaxBreakup,
)

SUPPORTED_REGULAR_GST_FREQUENCIES: frozenset[str] = frozenset({"monthly", "quarterly", "qrmp"})
_TAX_PERIOD_FILING_FREQUENCY_MAP: dict[str, str] = {
    "monthly": "monthly",
    "quarterly": "qrmp",
    "qrmp": "qrmp",
}


def resolve_tax_period_filing_frequency(filing_frequency: str | None) -> str | None:
    """Map an organization's filing scheme to a tax_periods frequency, or None if inapplicable."""
    if not isinstance(filing_frequency, str):
        return None
    return _TAX_PERIOD_FILING_FREQUENCY_MAP.get(filing_frequency.strip().lower())


def assert_regular_gst_filing_scheme(filing_frequency: str | None) -> str:
    """Validate that GSTR-1 / GSTR-3B regular GST workflows apply and return ('monthly'|'qrmp')."""
    freq = filing_frequency.strip().lower() if isinstance(filing_frequency, str) else ""
    mapped = _TAX_PERIOD_FILING_FREQUENCY_MAP.get(freq)
    if mapped is not None:
        return mapped
    if freq == "composition":
        raise ValueError(
            "Organization is enrolled under the GST Composition Scheme; standard GSTR-1 and "
            "GSTR-3B return workflows do not apply (CMP-08 / GSTR-4 workflow required)."
        )
    if freq == "none":
        raise ValueError(
            "Organization is not GST-registered (filing frequency 'none'); "
            "GSTR-1 and GSTR-3B return preparation and reconciliation do not apply."
        )
    raise ValueError(
        f"Unsupported GST filing frequency '{filing_frequency}' for GSTR-1 and GSTR-3B workflows."
    )


GST_RULE_VERSION = "in-gst-cbic-2026.1"
GST_RULE_EFFECTIVE_DATE = "2026-04-01"
# CBIC Notification No. 12/2024-Central Tax (lowered B2CL threshold from 2,50,000 to 1,00,000 INR)
B2CL_INTERSTATE_THRESHOLD = Decimal("100000.00")
_ZERO = Decimal("0.00")
_MATH_TOLERANCE = Decimal("0.05")

_SECTION_17_5_KEYWORDS = re.compile(
    r"\b(food|dining|restaurant|catering|club|membership|personal|cosmetic|"
    r"motor\s*(?:vehicle|car)|car\s*repair|cab|health\s*club|entertainment|gift)\b",
    re.IGNORECASE,
)


def compute_canonical_tax_hash(payload: dict[str, Any]) -> str:
    """Deterministic SHA-256 hex digest over sorted JSON payload."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def to_gstr_fp(period: str) -> str:
    """Convert YYYY-MM -> MMYYYY (official GSTN ret_period / fp format)."""
    year_s, month_s = period.split("-")
    return f"{month_s}{year_s}"


def _is_nil_rated_or_exempt(inv: AccountingInvoiceOut) -> bool:
    return (
        quantize_money(inv.cgst_total) == _ZERO
        and quantize_money(inv.sgst_total) == _ZERO
        and quantize_money(inv.igst_total) == _ZERO
        and quantize_money(inv.cess_total) == _ZERO
        and (not inv.lines or all(quantize_money(ln.gst_rate) == _ZERO for ln in inv.lines))
    )


def _expense_tax_validation_issues(exp: ExpenseOut) -> list[GstValidationIssue]:
    issues: list[GstValidationIssue] = []
    exp_id_str = str(exp.id)
    tx = quantize_money(exp.taxable_amount)
    cg = quantize_money(exp.cgst_amount)
    sg = quantize_money(exp.sgst_amount)
    ig = quantize_money(exp.igst_amount)
    tot = quantize_money(exp.total_amount)

    if tx < _ZERO or cg < _ZERO or sg < _ZERO or ig < _ZERO or tot < _ZERO:
        issues.append(
            GstValidationIssue(
                code="EXPENSE_NEGATIVE_TAX_OR_VALUE",
                severity=DiscrepancySeverity.critical,
                source_record_type="accounting_expense",
                source_record_id=exp_id_str,
                field_name="taxable_amount",
                message=(
                    f"Expense '{exp.vendor_name}' contains negative taxable or tax amount "
                    f"(taxable {tx:.2f}, CGST {cg:.2f}, SGST {sg:.2f}, IGST {ig:.2f})."
                ),
                suggested_fix="Correct negative expense amounts in Bookkeeping.",
            )
        )
    if cg != sg and (cg > _ZERO or sg > _ZERO):
        issues.append(
            GstValidationIssue(
                code="EXPENSE_CGST_SGST_UNEQUAL",
                severity=DiscrepancySeverity.critical,
                source_record_type="accounting_expense",
                source_record_id=exp_id_str,
                field_name="cgst_amount",
                message=(
                    f"Expense '{exp.vendor_name}' has unequal CGST ({cg:.2f}) and SGST ({sg:.2f})."
                ),
                suggested_fix="Ensure intra-state CGST equals SGST.",
            )
        )
    if ig > _ZERO and (cg > _ZERO or sg > _ZERO):
        issues.append(
            GstValidationIssue(
                code="EXPENSE_MIXED_IGST_AND_CGST_SGST",
                severity=DiscrepancySeverity.critical,
                source_record_type="accounting_expense",
                source_record_id=exp_id_str,
                field_name="igst_amount",
                message=(
                    f"Expense '{exp.vendor_name}' mixes IGST ({ig:.2f}) with "
                    f"CGST/SGST ({cg:.2f}/{sg:.2f})."
                ),
                suggested_fix="Use either IGST (inter-state) or CGST+SGST (intra-state).",
            )
        )
    if abs(quantize_money(tx + cg + sg + ig - tot)) > _MATH_TOLERANCE:
        issues.append(
            GstValidationIssue(
                code="EXPENSE_TAX_TOTAL_MISMATCH",
                severity=DiscrepancySeverity.critical,
                source_record_type="accounting_expense",
                source_record_id=exp_id_str,
                field_name="total_amount",
                message=(
                    f"Expense '{exp.vendor_name}' taxable + GST ({(tx + cg + sg + ig):.2f}) "
                    f"does not equal total ({tot:.2f})."
                ),
                suggested_fix="Reconcile expense GST breakup with total in Bookkeeping.",
            )
        )
    return issues


def _compute_outward_t31_rows(
    *,
    invoices: list[AccountingInvoiceOut],
    org_profile: OrganizationTaxProfile,
) -> tuple[Gstr3bTaxRow, Gstr3bTaxRow, Gstr3bTaxRow, list[UUID]]:
    out_31a_tx = out_31a_ig = out_31a_cg = out_31a_sg = out_31a_cs = _ZERO
    out_31b_tx = out_31b_ig = out_31b_cg = out_31b_sg = out_31b_cs = _ZERO
    out_31c_tx = _ZERO
    out_sales_ids: list[UUID] = []

    for inv in invoices:
        if inv.direction != "sales":
            continue
        out_sales_ids.append(inv.id)
        sign = Decimal("-1") if inv.document_kind == "credit_note" else Decimal("1")
        tx = quantize_money(inv.taxable_total * sign)
        ig = quantize_money(inv.igst_total * sign)
        cg = quantize_money(inv.cgst_total * sign)
        sg = quantize_money(inv.sgst_total * sign)
        cs = quantize_money(inv.cess_total * sign)
        eff_pos, _ = _resolve_invoice_pos_and_supply_type(inv, org_profile=org_profile)

        if eff_pos == "96":
            out_31b_tx = quantize_money(out_31b_tx + tx)
            out_31b_ig = quantize_money(out_31b_ig + ig)
            out_31b_cg = quantize_money(out_31b_cg + cg)
            out_31b_sg = quantize_money(out_31b_sg + sg)
            out_31b_cs = quantize_money(out_31b_cs + cs)
        elif _is_nil_rated_or_exempt(inv):
            out_31c_tx = quantize_money(out_31c_tx + tx)
        else:
            out_31a_tx = quantize_money(out_31a_tx + tx)
            out_31a_ig = quantize_money(out_31a_ig + ig)
            out_31a_cg = quantize_money(out_31a_cg + cg)
            out_31a_sg = quantize_money(out_31a_sg + sg)
            out_31a_cs = quantize_money(out_31a_cs + cs)

    return (
        Gstr3bTaxRow(
            taxable_value=out_31a_tx,
            igst=out_31a_ig,
            cgst=out_31a_cg,
            sgst=out_31a_sg,
            cess=out_31a_cs,
        ),
        Gstr3bTaxRow(
            taxable_value=out_31b_tx,
            igst=out_31b_ig,
            cgst=out_31b_cg,
            sgst=out_31b_sg,
            cess=out_31b_cs,
        ),
        Gstr3bTaxRow(taxable_value=out_31c_tx, igst=_ZERO, cgst=_ZERO, sgst=_ZERO, cess=_ZERO),
        out_sales_ids,
    )


def _resolve_invoice_pos_and_supply_type(
    inv: AccountingInvoiceOut,
    *,
    org_profile: OrganizationTaxProfile,
) -> tuple[str | None, Literal["INTRA", "INTER"] | None]:
    supplier_state = (
        normalize_state_code(org_profile.state_code)
        if inv.direction == "sales"
        else normalize_state_code(inv.party_state_code)
    )
    if supplier_state is None and inv.direction == "purchase" and inv.party_gstin:
        supplier_state = normalize_gstin(inv.party_gstin)[:2]

    recipient_state = (
        normalize_state_code(inv.place_of_supply)
        or normalize_state_code(inv.party_state_code)
        or (
            normalize_gstin(inv.party_gstin)[:2]
            if inv.direction == "sales" and inv.party_gstin
            else normalize_state_code(org_profile.state_code)
        )
    )
    eff_pos = normalize_state_code(inv.place_of_supply) or recipient_state
    if eff_pos is None or supplier_state is None:
        return eff_pos, None
    if eff_pos == "96":
        return eff_pos, "INTER"
    return eff_pos, ("INTRA" if eff_pos == supplier_state else "INTER")


def validate_tax_period_data(
    *,
    org_profile: OrganizationTaxProfile,
    period: str,
    invoices: list[AccountingInvoiceOut],
    expenses: list[ExpenseOut],
    period_status: Any | None = None,
    unposted_invoice_count: int = 0,
    unposted_expense_count: int = 0,
) -> GstValidationReport:
    """Run deterministic statutory field, GSTIN, POS, tax-split, HSN & duplicate checks."""
    issues: list[GstValidationIssue] = []
    missing_fields: list[str] = []
    norm_frequency = (org_profile.filing_frequency or "").strip().lower()

    if norm_frequency == "none":
        issues.append(
            GstValidationIssue(
                code="NON_GST_FILING_NOT_APPLICABLE",
                severity=DiscrepancySeverity.critical,
                source_record_type="organization",
                source_record_id=str(org_profile.organization_id),
                field_name="filing_frequency",
                message=(
                    "Organization is not GST-registered (filing frequency is 'none'); "
                    "GSTR-1 and GSTR-3B preparation and filing do not apply."
                ),
                suggested_fix=(
                    "No GST returns are required while non-registered; update GST registration "
                    "in Business Profile if the entity registers under GST."
                ),
            )
        )
    else:
        if norm_frequency == "composition":
            issues.append(
                GstValidationIssue(
                    code="COMPOSITION_SCHEME_GSTR1_3B_UNSUPPORTED",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="organization",
                    source_record_id=str(org_profile.organization_id),
                    field_name="filing_frequency",
                    message=(
                        "Organization is enrolled under the GST Composition Scheme; regular "
                        "GSTR-1 and GSTR-3B returns do not apply (file CMP-08 / GSTR-4 instead)."
                    ),
                    suggested_fix=(
                        "Composition taxpayers cannot prepare standard GSTR-1/GSTR-3B drafts "
                        "or claim ITC; use a CMP-08 / GSTR-4 filing workflow."
                    ),
                )
            )
        elif norm_frequency not in SUPPORTED_REGULAR_GST_FREQUENCIES:
            issues.append(
                GstValidationIssue(
                    code="UNSUPPORTED_FILING_FREQUENCY",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="organization",
                    source_record_id=str(org_profile.organization_id),
                    field_name="filing_frequency",
                    message=(
                        f"Unsupported GST filing frequency '{org_profile.filing_frequency}'; "
                        "expected 'monthly', 'quarterly'/'qrmp', 'composition', or 'none'."
                    ),
                )
            )
        elif norm_frequency in ("quarterly", "qrmp"):
            issues.append(
                GstValidationIssue(
                    code="QRMP_QUARTERLY_SCHEME",
                    severity=DiscrepancySeverity.info,
                    source_record_type="organization",
                    source_record_id=str(org_profile.organization_id),
                    field_name="filing_frequency",
                    message=(
                        "Organization is configured for quarterly QRMP GST filing cadence "
                        "(mapped to QRMP period tracking)."
                    ),
                )
            )

        org_gstin_res = validate_gstin(org_profile.gstin)
        if not org_gstin_res.is_valid:
            missing_fields.append("organization.gstin")
            issues.append(
                GstValidationIssue(
                    code="ORG_GSTIN_INVALID_OR_MISSING",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="organization",
                    source_record_id=str(org_profile.organization_id),
                    field_name="gstin",
                    message=org_gstin_res.message or "Organization GSTIN is missing or invalid.",
                    suggested_fix=(
                        "Set a valid 15-character organization GSTIN before statutory filing."
                    ),
                )
            )
        elif org_gstin_res.state_code != normalize_state_code(org_profile.state_code):
            issues.append(
                GstValidationIssue(
                    code="ORG_STATE_GSTIN_MISMATCH",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="organization",
                    source_record_id=str(org_profile.organization_id),
                    field_name="state_code",
                    message=(
                        f"Organization state code '{org_profile.state_code}' disagrees with GSTIN "
                        f"prefix '{org_gstin_res.state_code}'."
                    ),
                )
            )

    seen_keys: dict[tuple[str, str, str, str], UUID] = {}

    for inv in invoices:
        inv_id_str = str(inv.id)
        if derive_period_from_date(inv.invoice_date) != period or inv.period != period:
            issues.append(
                GstValidationIssue(
                    code="INVOICE_PERIOD_BOUNDARY_MISMATCH",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="invoice_date",
                    message=(
                        f"Invoice {inv.invoice_number} date {inv.invoice_date} falls outside "
                        f"tax period {period}."
                    ),
                )
            )

        taxable = quantize_money(inv.taxable_total)
        cgst = quantize_money(inv.cgst_total)
        sgst = quantize_money(inv.sgst_total)
        igst = quantize_money(inv.igst_total)
        cess = quantize_money(inv.cess_total)
        total_tax = quantize_money(cgst + sgst + igst + cess)

        norm_inum = normalize_invoice_number(inv.invoice_number)
        party_key = normalize_gstin(inv.party_gstin) or inv.party_name.strip().upper()
        dup_key = (inv.direction, inv.document_kind, party_key, norm_inum)
        if dup_key in seen_keys:
            issues.append(
                GstValidationIssue(
                    code="DUPLICATE_GST_INVOICE",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="invoice_number",
                    message=(
                        f"Duplicate {inv.direction} {inv.document_kind} '{inv.invoice_number}' for "
                        f"counterparty '{party_key}'."
                    ),
                    suggested_fix="Reverse duplicate entry in Bookkeeping before filing.",
                )
            )
        else:
            seen_keys[dup_key] = inv.id

        if inv.party_gstin:
            pg_res = validate_gstin(inv.party_gstin)
            if not pg_res.is_valid:
                issues.append(
                    GstValidationIssue(
                        code="COUNTERPARTY_GSTIN_INVALID",
                        severity=DiscrepancySeverity.critical,
                        source_record_type="accounting_invoice",
                        source_record_id=inv_id_str,
                        field_name="party_gstin",
                        message=(
                            f"Invoice {inv.invoice_number} has invalid counterparty GSTIN "
                            f"'{inv.party_gstin}': {pg_res.message}"
                        ),
                    )
                )
        elif inv.direction == "purchase" and total_tax > _ZERO and not inv.is_reverse_charge:
            issues.append(
                GstValidationIssue(
                    code="PURCHASE_ITC_MISSING_SUPPLIER_GSTIN",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="party_gstin",
                    message=(
                        f"Purchase bill {inv.invoice_number} claims INR {total_tax:.2f} ITC "
                        "without a valid supplier GSTIN."
                    ),
                    suggested_fix="Record valid supplier GSTIN or mark ITC ineligible.",
                )
            )

        eff_pos, sply_type = _resolve_invoice_pos_and_supply_type(inv, org_profile=org_profile)
        if eff_pos is None or (not is_valid_state_code(eff_pos) and eff_pos != "96"):
            missing_fields.append(f"invoice:{inv.invoice_number}:place_of_supply")
            issues.append(
                GstValidationIssue(
                    code="MISSING_OR_INVALID_PLACE_OF_SUPPLY",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="place_of_supply",
                    message=f"Invoice {inv.invoice_number} lacks a valid 2-digit Place of Supply.",
                )
            )
        elif sply_type == "INTRA" and igst > _ZERO:
            issues.append(
                GstValidationIssue(
                    code="INTRASTATE_WITH_IGST",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="igst_total",
                    message=(
                        f"Intra-state invoice {inv.invoice_number} (POS {eff_pos}) cannot charge "
                        "IGST instead of CGST+SGST."
                    ),
                )
            )
        elif sply_type == "INTER" and (cgst > _ZERO or sgst > _ZERO) and eff_pos != "96":
            issues.append(
                GstValidationIssue(
                    code="INTERSTATE_WITH_CGST_SGST",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="cgst_total",
                    message=(
                        f"Inter-state invoice {inv.invoice_number} (POS {eff_pos}) cannot charge "
                        "CGST/SGST instead of IGST."
                    ),
                )
            )

        if cgst != sgst and (cgst > _ZERO or sgst > _ZERO):
            issues.append(
                GstValidationIssue(
                    code="CGST_SGST_UNEQUAL",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="cgst_total",
                    message=(
                        f"Invoice {inv.invoice_number} has unequal CGST ({cgst}) and SGST ({sgst})."
                    ),
                )
            )

        if inv.direction == "sales" and not inv.lines and taxable > _ZERO:
            issues.append(
                GstValidationIssue(
                    code="MISSING_INVOICE_RATE_BREAKUP",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="lines",
                    message=(
                        f"Sales invoice {inv.invoice_number} lacks line-item GST rate breakup "
                        "required for GSTR-1 rate classification."
                    ),
                )
            )
        elif any(
            not (ln.hsn_code and ln.hsn_code.strip()) and ln.taxable_value > _ZERO
            for ln in inv.lines
        ):
            issues.append(
                GstValidationIssue(
                    code="MISSING_HSN_SAC",
                    severity=DiscrepancySeverity.warning,
                    source_record_type="accounting_invoice",
                    source_record_id=inv_id_str,
                    field_name="hsn_code",
                    message=(
                        f"Invoice {inv.invoice_number} has taxable lines without HSN/SAC codes."
                    ),
                )
            )

    for exp in expenses:
        if exp.period != period or derive_period_from_date(exp.expense_date) != period:
            issues.append(
                GstValidationIssue(
                    code="EXPENSE_PERIOD_BOUNDARY_MISMATCH",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="accounting_expense",
                    source_record_id=str(exp.id),
                    field_name="expense_date",
                    message=(
                        f"Expense '{exp.vendor_name}' date {exp.expense_date} outside {period}."
                    ),
                )
            )
        issues.extend(_expense_tax_validation_issues(exp))
        exp_tax = quantize_money(exp.cgst_amount + exp.sgst_amount + exp.igst_amount)
        if exp.is_business_expense and exp_tax > _ZERO:
            text_blob = f"{exp.vendor_name} {exp.notes or ''}"
            if _SECTION_17_5_KEYWORDS.search(text_blob):
                issues.append(
                    GstValidationIssue(
                        code="SECTION_17_5_POTENTIAL_BLOCKED_CREDIT",
                        severity=DiscrepancySeverity.warning,
                        source_record_type="accounting_expense",
                        source_record_id=str(exp.id),
                        field_name="notes",
                        message=(
                            f"Business expense '{exp.vendor_name}' (GST INR {exp_tax:.2f}) matches "
                            "Section 17(5) restricted category keywords; confirm ITC eligibility."
                        ),
                    )
                )

    t31a_chk, t31b_chk, t31c_chk, _ = _compute_outward_t31_rows(
        invoices=invoices, org_profile=org_profile
    )
    for tbl_label, row_chk in (
        ("Table 3.1(a)", t31a_chk),
        ("Table 3.1(b)", t31b_chk),
        ("Table 3.1(c)", t31c_chk),
    ):
        if any(
            v < _ZERO
            for v in (
                row_chk.taxable_value,
                row_chk.igst,
                row_chk.cgst,
                row_chk.sgst,
                row_chk.cess,
            )
        ):
            issues.append(
                GstValidationIssue(
                    code="NEGATIVE_NET_OUTWARD_SUPPLIES",
                    severity=DiscrepancySeverity.critical,
                    source_record_type="tax_period",
                    source_record_id=period,
                    field_name=tbl_label,
                    message=(
                        f"Net GSTR-3B {tbl_label} totals are negative (taxable "
                        f"{row_chk.taxable_value:.2f}, IGST {row_chk.igst:.2f}, "
                        f"CGST {row_chk.cgst:.2f}, SGST {row_chk.sgst:.2f}). "
                        "GSTN does not permit negative Table 3.1 totals; review cross-period "
                        "credit note adjustments in Bookkeeping before filing."
                    ),
                    suggested_fix=(
                        "Verify credit-note period attribution or defer excess credit notes "
                        "with CA review."
                    ),
                )
            )

    itc_eval_chk = evaluate_itc_eligibility(invoices=invoices, expenses=expenses)
    t31d_chk = itc_eval_chk.rcm_liability
    if any(
        v < _ZERO
        for v in (
            t31d_chk.taxable_value,
            t31d_chk.igst,
            t31d_chk.cgst,
            t31d_chk.sgst,
            t31d_chk.cess,
        )
    ):
        issues.append(
            GstValidationIssue(
                code="NEGATIVE_NET_RCM_SUPPLIES",
                severity=DiscrepancySeverity.critical,
                source_record_type="tax_period",
                source_record_id=period,
                field_name="Table 3.1(d)",
                message=(
                    f"Net GSTR-3B Table 3.1(d) inward RCM totals are negative (taxable "
                    f"{t31d_chk.taxable_value:.2f}, IGST {t31d_chk.igst:.2f}, "
                    f"CGST {t31d_chk.cgst:.2f}, SGST {t31d_chk.sgst:.2f}). "
                    "GSTN Table 3.1(d) cannot report negative net RCM tax liability; "
                    "excess RCM credit notes require period attribution review or refund/"
                    "adjustment handling rather than negative net Table 3.1(d) reporting."
                ),
                suggested_fix=(
                    "Verify reverse-charge credit note period attribution or adjust prior "
                    "RCM self-invoice / refund (RFD-01) with CA review."
                ),
            )
        )

    net_itc_tx = quantize_money(
        itc_eval_chk.eligible_regular.taxable_value + itc_eval_chk.eligible_rcm.taxable_value
    )
    net_itc_ig = quantize_money(itc_eval_chk.eligible_regular.igst + itc_eval_chk.eligible_rcm.igst)
    net_itc_cg = quantize_money(itc_eval_chk.eligible_regular.cgst + itc_eval_chk.eligible_rcm.cgst)
    net_itc_sg = quantize_money(itc_eval_chk.eligible_regular.sgst + itc_eval_chk.eligible_rcm.sgst)
    net_itc_cs = quantize_money(itc_eval_chk.eligible_regular.cess + itc_eval_chk.eligible_rcm.cess)
    if any(v < _ZERO for v in (net_itc_tx, net_itc_ig, net_itc_cg, net_itc_sg, net_itc_cs)):
        issues.append(
            GstValidationIssue(
                code="NEGATIVE_NET_ITC_AVAILABLE",
                severity=DiscrepancySeverity.critical,
                source_record_type="tax_period",
                source_record_id=period,
                field_name="Table 4(A)",
                message=(
                    f"Net GSTR-3B Table 4(A) ITC is negative (taxable {net_itc_tx:.2f}, "
                    f"IGST {net_itc_ig:.2f}, CGST {net_itc_cg:.2f}, SGST {net_itc_sg:.2f}) "
                    "because purchase credit notes exceed gross inward ITC in this period."
                ),
                suggested_fix=(
                    "Reconcile excess purchase credit notes via Table 4(B) ITC reversal or "
                    "period adjustment with CA review before filing."
                ),
            )
        )

    del period_status
    if unposted_invoice_count > 0 or unposted_expense_count > 0:
        issues.append(
            GstValidationIssue(
                code="UNPOSTED_DOCUMENTS_EXCLUDED",
                severity=DiscrepancySeverity.warning,
                source_record_type="tax_period",
                source_record_id=period,
                message=(
                    f"{unposted_invoice_count} unposted invoice(s) and "
                    f"{unposted_expense_count} unposted expense(s) exist in {period} "
                    "and are excluded from GST returns until posted."
                ),
                suggested_fix="Approve and post pending documents in Bookkeeping before filing.",
            )
        )

    blockers = sum(1 for i in issues if i.severity == DiscrepancySeverity.critical)
    warnings = sum(1 for i in issues if i.severity == DiscrepancySeverity.warning)
    return GstValidationReport(
        rule_version=GST_RULE_VERSION,
        is_ready_for_filing=(blockers == 0),
        blocking_error_count=blockers,
        warning_count=warnings,
        missing_fields=sorted(set(missing_fields)),
        issues=issues,
    )


@dataclass(frozen=True)
class EvaluatedItcSummary:
    eligible_regular: Gstr3bTaxRow
    eligible_rcm: Gstr3bTaxRow
    rcm_liability: Gstr3bTaxRow
    ineligible: Gstr3bTaxRow
    blocked_items: list[BlockedItcItem]
    notes: list[str]
    source_purchase_ids: list[UUID]
    source_expense_ids: list[UUID]


def evaluate_itc_eligibility(
    *,
    invoices: list[AccountingInvoiceOut],
    expenses: list[ExpenseOut],
) -> EvaluatedItcSummary:
    """Deterministically split inward GST into regular ITC, RCM ITC, and blocked/ineligible ITC."""
    reg_tx = reg_igst = reg_cgst = reg_sgst = reg_cess = _ZERO
    rcm_tx = rcm_igst = rcm_cgst = rcm_sgst = rcm_cess = _ZERO
    rcm_liab_tx = rcm_liab_ig = rcm_liab_cg = rcm_liab_sg = rcm_liab_cs = _ZERO
    in_tx = in_igst = in_cgst = in_sgst = in_cess = _ZERO

    blocked_items: list[BlockedItcItem] = []
    notes: list[str] = []
    src_inv: list[UUID] = []
    src_exp: list[UUID] = []

    for inv in invoices:
        if inv.direction != "purchase":
            continue
        src_inv.append(inv.id)
        sign = Decimal("-1") if inv.document_kind == "credit_note" else Decimal("1")
        raw_tot_tax = quantize_money(
            inv.igst_total + inv.cgst_total + inv.sgst_total + inv.cess_total
        )
        tx = quantize_money(inv.taxable_total * sign)
        ig = quantize_money(inv.igst_total * sign)
        cg = quantize_money(inv.cgst_total * sign)
        sg = quantize_money(inv.sgst_total * sign)
        cs = quantize_money(inv.cess_total * sign)
        tot_tax = quantize_money(ig + cg + sg + cs)

        has_valid_gstin = inv.party_gstin is not None and validate_gstin(inv.party_gstin).is_valid
        inv_text = f"{inv.party_name} " + " ".join(ln.description for ln in inv.lines)
        is_missing_gstin = not inv.is_reverse_charge and raw_tot_tax > _ZERO and not has_valid_gstin
        is_sec_17_5 = raw_tot_tax > _ZERO and bool(_SECTION_17_5_KEYWORDS.search(inv_text))

        if inv.is_reverse_charge:
            rcm_liab_tx = quantize_money(rcm_liab_tx + tx)
            rcm_liab_ig = quantize_money(rcm_liab_ig + ig)
            rcm_liab_cg = quantize_money(rcm_liab_cg + cg)
            rcm_liab_sg = quantize_money(rcm_liab_sg + sg)
            rcm_liab_cs = quantize_money(rcm_liab_cs + cs)
            if is_sec_17_5:
                in_tx = quantize_money(in_tx + tx)
                in_igst = quantize_money(in_igst + ig)
                in_cgst = quantize_money(in_cgst + cg)
                in_sgst = quantize_money(in_sgst + sg)
                in_cess = quantize_money(in_cess + cs)
                blocked_items.append(
                    BlockedItcItem(
                        invoice_id=inv.id,
                        reason=(
                            f"RCM {inv.document_kind} '{inv.invoice_number}' cash tax liability "
                            "applies in Table 3.1(d), while ITC is blocked under Section 17(5) "
                            "keyword screen."
                        ),
                        amount=tot_tax,
                    )
                )
            else:
                rcm_tx = quantize_money(rcm_tx + tx)
                rcm_igst = quantize_money(rcm_igst + ig)
                rcm_cgst = quantize_money(rcm_cgst + cg)
                rcm_sgst = quantize_money(rcm_sgst + sg)
                rcm_cess = quantize_money(rcm_cess + cs)
        elif is_missing_gstin:
            in_tx = quantize_money(in_tx + tx)
            in_igst = quantize_money(in_igst + ig)
            in_cgst = quantize_money(in_cgst + cg)
            in_sgst = quantize_money(in_sgst + sg)
            in_cess = quantize_money(in_cess + cs)
            blocked_items.append(
                BlockedItcItem(
                    invoice_id=inv.id,
                    reason=(
                        f"Purchase {inv.document_kind} '{inv.invoice_number}' lacks a valid "
                        "supplier GSTIN (Section 16(2) CGST Act)."
                    ),
                    amount=tot_tax,
                )
            )
        elif is_sec_17_5:
            in_tx = quantize_money(in_tx + tx)
            in_igst = quantize_money(in_igst + ig)
            in_cgst = quantize_money(in_cgst + cg)
            in_sgst = quantize_money(in_sgst + sg)
            in_cess = quantize_money(in_cess + cs)
            blocked_items.append(
                BlockedItcItem(
                    invoice_id=inv.id,
                    reason=(
                        f"Purchase {inv.document_kind} '{inv.invoice_number}' matches "
                        "Section 17(5) blocked credit category."
                    ),
                    amount=tot_tax,
                )
            )
        else:
            reg_tx = quantize_money(reg_tx + tx)
            reg_igst = quantize_money(reg_igst + ig)
            reg_cgst = quantize_money(reg_cgst + cg)
            reg_sgst = quantize_money(reg_sgst + sg)
            reg_cess = quantize_money(reg_cess + cs)

    for exp in expenses:
        src_exp.append(exp.id)
        tx = quantize_money(exp.taxable_amount)
        ig = quantize_money(exp.igst_amount)
        cg = quantize_money(exp.cgst_amount)
        sg = quantize_money(exp.sgst_amount)
        tot_tax = quantize_money(ig + cg + sg)

        exp_tax_issues = _expense_tax_validation_issues(exp)
        if exp_tax_issues:
            # Never admit internally inconsistent expense tax splits into eligible ITC.
            if tx > _ZERO or tot_tax > _ZERO:
                in_tx = quantize_money(in_tx + max(_ZERO, tx))
                in_igst = quantize_money(in_igst + max(_ZERO, ig))
                in_cgst = quantize_money(in_cgst + max(_ZERO, cg))
                in_sgst = quantize_money(in_sgst + max(_ZERO, sg))
            blocked_items.append(
                BlockedItcItem(
                    invoice_id=exp.id,
                    reason=(
                        f"Expense '{exp.vendor_name}' excluded from eligible ITC due to "
                        f"invalid tax breakup ({exp_tax_issues[0].code})."
                    ),
                    amount=tot_tax,
                )
            )
            continue

        is_personal = (
            not exp.is_business_expense
            or exp.expense_classification != ExpenseClassification.business
        )
        is_sec_17_5 = bool(_SECTION_17_5_KEYWORDS.search(f"{exp.vendor_name} {exp.notes or ''}"))
        if tot_tax == _ZERO:
            continue
        if is_personal or is_sec_17_5:
            reason = (
                f"Non-business/personal expense '{exp.vendor_name}' excluded from ITC (Sec 17(5))."
                if is_personal
                else f"Restricted expense '{exp.vendor_name}' flagged as Section 17(5) blocked ITC."
            )
            in_tx = quantize_money(in_tx + tx)
            in_igst = quantize_money(in_igst + ig)
            in_cgst = quantize_money(in_cgst + cg)
            in_sgst = quantize_money(in_sgst + sg)
            blocked_items.append(BlockedItcItem(invoice_id=exp.id, reason=reason, amount=tot_tax))
        else:
            reg_tx = quantize_money(reg_tx + tx)
            reg_igst = quantize_money(reg_igst + ig)
            reg_cgst = quantize_money(reg_cgst + cg)
            reg_sgst = quantize_money(reg_sgst + sg)
            notes.append(
                f"Expense '{exp.vendor_name}' (ITC INR {tot_tax:.2f}) included in Table 4(A)(5); "
                "ExpenseOut schema lacks supplier GSTIN, so verify GSTR-2B reflection manually."
            )

    if blocked_items or src_exp:
        notes.append(
            "Section 17(5) keyword screening is a deterministic aid only and does not substitute "
            "for full statutory ITC eligibility verification under Sections 16-17 CGST Act."
        )

    return EvaluatedItcSummary(
        eligible_regular=Gstr3bTaxRow(
            taxable_value=reg_tx, igst=reg_igst, cgst=reg_cgst, sgst=reg_sgst, cess=reg_cess
        ),
        eligible_rcm=Gstr3bTaxRow(
            taxable_value=rcm_tx, igst=rcm_igst, cgst=rcm_cgst, sgst=rcm_sgst, cess=rcm_cess
        ),
        rcm_liability=Gstr3bTaxRow(
            taxable_value=rcm_liab_tx,
            igst=rcm_liab_ig,
            cgst=rcm_liab_cg,
            sgst=rcm_liab_sg,
            cess=rcm_liab_cs,
        ),
        ineligible=Gstr3bTaxRow(
            taxable_value=in_tx, igst=in_igst, cgst=in_cgst, sgst=in_sgst, cess=in_cess
        ),
        blocked_items=blocked_items,
        notes=notes,
        source_purchase_ids=src_inv,
        source_expense_ids=src_exp,
    )


def build_gstr1_return_payload(
    *,
    org_profile: OrganizationTaxProfile,
    period: str,
    invoices: list[AccountingInvoiceOut],
) -> tuple[Gstr1PayloadOut, dict[str, Any]]:
    """Deterministically prepare official-structure GSTR-1 return tables & calculation trace."""
    b2b_map: dict[str, list[Gstr1InvoiceEntry]] = defaultdict(list)
    b2cl_list: list[Gstr1InvoiceEntry] = []
    b2cs_map: dict[tuple[Literal["INTRA", "INTER"], str, Decimal], dict[str, Any]] = {}
    cdnr_list: list[Gstr1CreditDebitNoteEntry] = []
    cdnur_list: list[Gstr1CreditDebitNoteEntry] = []
    exports_list: list[Gstr1InvoiceEntry] = []
    nil_exempt_taxable = _ZERO
    hsn_map: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {
            "qty": _ZERO,
            "txval": _ZERO,
            "camt": _ZERO,
            "samt": _ZERO,
            "iamt": _ZERO,
            "csamt": _ZERO,
        }
    )
    source_ids: list[UUID] = []

    tot_tx = tot_ig = tot_cg = tot_sg = tot_cs = tot_val = _ZERO

    for inv in sorted(invoices, key=lambda x: (x.invoice_date, x.invoice_number, str(x.id))):
        if inv.direction != "sales":
            continue
        source_ids.append(inv.id)
        eff_pos, sply_ty = _resolve_invoice_pos_and_supply_type(inv, org_profile=org_profile)
        sign = Decimal("-1") if inv.document_kind == "credit_note" else Decimal("1")

        # Line items summarized by GST rate
        rate_buckets: dict[Decimal, dict[str, Decimal]] = defaultdict(
            lambda: {"txval": _ZERO, "camt": _ZERO, "samt": _ZERO, "iamt": _ZERO, "csamt": _ZERO}
        )
        if inv.lines:
            for ln in inv.lines:
                rt = quantize_money(ln.gst_rate)
                rb = rate_buckets[rt]
                rb["txval"] = quantize_money(rb["txval"] + ln.taxable_value)
                rb["camt"] = quantize_money(rb["camt"] + ln.cgst)
                rb["samt"] = quantize_money(rb["samt"] + ln.sgst)
                rb["iamt"] = quantize_money(rb["iamt"] + ln.igst)

                hsn_key = (ln.hsn_code or "UNSPECIFIED").strip() or "UNSPECIFIED"
                hb = hsn_map[hsn_key]
                hb["qty"] = quantize_money(hb["qty"] + (ln.quantity * sign))
                hb["txval"] = quantize_money(hb["txval"] + (ln.taxable_value * sign))
                hb["camt"] = quantize_money(hb["camt"] + (ln.cgst * sign))
                hb["samt"] = quantize_money(hb["samt"] + (ln.sgst * sign))
                hb["iamt"] = quantize_money(hb["iamt"] + (ln.igst * sign))
        else:
            inferred_rt = _ZERO
            if inv.taxable_total > _ZERO:
                tax_sum = inv.cgst_total + inv.sgst_total + inv.igst_total
                inferred_rt = quantize_money((tax_sum * Decimal("100")) / inv.taxable_total)
            rate_buckets[inferred_rt] = {
                "txval": quantize_money(inv.taxable_total),
                "camt": quantize_money(inv.cgst_total),
                "samt": quantize_money(inv.sgst_total),
                "iamt": quantize_money(inv.igst_total),
                "csamt": quantize_money(inv.cess_total),
            }

        itms = [
            Gstr1SupplyLineItem(
                rt=rt,
                txval=vals["txval"],
                camt=vals["camt"],
                samt=vals["samt"],
                iamt=vals["iamt"],
                csamt=vals["csamt"],
            )
            for rt, vals in sorted(rate_buckets.items(), key=lambda kv: kv[0])
        ]

        tot_tx = quantize_money(tot_tx + inv.taxable_total * sign)
        tot_cg = quantize_money(tot_cg + inv.cgst_total * sign)
        tot_sg = quantize_money(tot_sg + inv.sgst_total * sign)
        tot_ig = quantize_money(tot_ig + inv.igst_total * sign)
        tot_cs = quantize_money(tot_cs + inv.cess_total * sign)
        tot_val = quantize_money(tot_val + inv.grand_total * sign)

        has_valid_recipient_gstin = (
            inv.party_gstin is not None and validate_gstin(inv.party_gstin).is_valid
        )
        is_export = eff_pos == "96"
        is_nil_only = (
            inv.cgst_total == _ZERO
            and inv.sgst_total == _ZERO
            and inv.igst_total == _ZERO
            and inv.cess_total == _ZERO
            and all(rt == _ZERO for rt in rate_buckets)
        )

        if inv.document_kind in ("credit_note", "debit_note"):
            ntty: Literal["C", "D"] = "C" if inv.document_kind == "credit_note" else "D"
            note_entry = Gstr1CreditDebitNoteEntry(
                source_invoice_id=inv.id,
                nt_num=inv.invoice_number,
                nt_dt=inv.invoice_date,
                ntty=ntty,
                ctin=normalize_gstin(inv.party_gstin) if has_valid_recipient_gstin else None,
                pos=eff_pos,
                val=quantize_money(inv.grand_total),
                itms=itms,
            )
            if has_valid_recipient_gstin:
                cdnr_list.append(note_entry)
            elif (sply_ty == "INTER" and inv.grand_total > B2CL_INTERSTATE_THRESHOLD) or is_export:
                cdnur_list.append(note_entry)
            elif is_nil_only:
                nil_exempt_taxable = quantize_money(nil_exempt_taxable + inv.taxable_total * sign)
            else:
                # Unregistered taxable B2CS credit/debit notes net into Table 7
                pos_key = eff_pos or "NA"
                s_ty: Literal["INTRA", "INTER"] = sply_ty or "INTRA"
                for item in itms:
                    bk = (s_ty, pos_key, item.rt)
                    if bk not in b2cs_map:
                        b2cs_map[bk] = {
                            "txval": _ZERO,
                            "camt": _ZERO,
                            "samt": _ZERO,
                            "iamt": _ZERO,
                            "csamt": _ZERO,
                            "ids": [],
                        }
                    bucket = b2cs_map[bk]
                    bucket["txval"] = quantize_money(bucket["txval"] + item.txval * sign)
                    bucket["camt"] = quantize_money(bucket["camt"] + item.camt * sign)
                    bucket["samt"] = quantize_money(bucket["samt"] + item.samt * sign)
                    bucket["iamt"] = quantize_money(bucket["iamt"] + item.iamt * sign)
                    bucket["csamt"] = quantize_money(bucket["csamt"] + item.csamt * sign)
                    if inv.id not in bucket["ids"]:
                        bucket["ids"].append(inv.id)
            continue

        entry = Gstr1InvoiceEntry(
            source_invoice_id=inv.id,
            source_document_id=inv.document_id,
            posted_journal_id=inv.posted_journal_id,
            inum=inv.invoice_number,
            idt=inv.invoice_date,
            val=quantize_money(inv.grand_total),
            pos=eff_pos,
            rchrg="Y" if inv.is_reverse_charge else "N",
            inv_typ="EXPWOP" if is_export and is_nil_only else ("EXPWP" if is_export else "R"),
            itms=itms,
        )

        if is_export:
            exports_list.append(entry)
        elif has_valid_recipient_gstin:
            assert inv.party_gstin is not None
            b2b_map[normalize_gstin(inv.party_gstin) or inv.party_gstin].append(entry)
        elif is_nil_only:
            nil_exempt_taxable = quantize_money(nil_exempt_taxable + inv.taxable_total)
        elif sply_ty == "INTER" and inv.grand_total > B2CL_INTERSTATE_THRESHOLD:
            b2cl_list.append(entry)
        else:
            pos_key = eff_pos or "NA"
            s_ty = sply_ty or "INTRA"
            for item in itms:
                bk = (s_ty, pos_key, item.rt)
                if bk not in b2cs_map:
                    b2cs_map[bk] = {
                        "txval": _ZERO,
                        "camt": _ZERO,
                        "samt": _ZERO,
                        "iamt": _ZERO,
                        "csamt": _ZERO,
                        "ids": [],
                    }
                bucket = b2cs_map[bk]
                bucket["txval"] = quantize_money(bucket["txval"] + item.txval)
                bucket["camt"] = quantize_money(bucket["camt"] + item.camt)
                bucket["samt"] = quantize_money(bucket["samt"] + item.samt)
                bucket["iamt"] = quantize_money(bucket["iamt"] + item.iamt)
                bucket["csamt"] = quantize_money(bucket["csamt"] + item.csamt)
                if inv.id not in bucket["ids"]:
                    bucket["ids"].append(inv.id)

    b2b_blocks = [
        Gstr1B2bReceiverBlock(ctin=ctin, inv=invs) for ctin, invs in sorted(b2b_map.items())
    ]
    b2cs_rows = [
        Gstr1B2csSummaryRow(
            sply_ty=s_ty,
            pos=pos_k,
            rt=rt_k,
            txval=vals["txval"],
            camt=vals["camt"],
            samt=vals["samt"],
            iamt=vals["iamt"],
            csamt=vals["csamt"],
            source_invoice_ids=vals["ids"],
        )
        for (s_ty, pos_k, rt_k), vals in sorted(b2cs_map.items())
    ]
    hsn_rows = [
        Gstr1HsnSummaryRow(
            hsn_sc=hsn,
            qty=vals["qty"],
            txval=vals["txval"],
            camt=vals["camt"],
            samt=vals["samt"],
            iamt=vals["iamt"],
            csamt=vals["csamt"],
        )
        for hsn, vals in sorted(hsn_map.items())
    ]

    payload = Gstr1PayloadOut(
        rule_version=GST_RULE_VERSION,
        gstin=normalize_gstin(org_profile.gstin),
        fp=to_gstr_fp(period),
        b2b=b2b_blocks,
        b2cl=b2cl_list,
        b2cs=b2cs_rows,
        cdnr=cdnr_list,
        cdnur=cdnur_list,
        exports=exports_list,
        nil_exempt_taxable_total=nil_exempt_taxable,
        hsn_summary=hsn_rows,
        total_taxable_value=tot_tx,
        total_igst=tot_ig,
        total_cgst=tot_cg,
        total_sgst=tot_sg,
        total_cess=tot_cs,
        total_invoice_value=tot_val,
        source_invoice_ids=source_ids,
    )
    trace = {
        "rule_version": GST_RULE_VERSION,
        "b2cl_threshold_inr": str(B2CL_INTERSTATE_THRESHOLD),
        "sales_document_count": len(source_ids),
        "b2b_receiver_count": len(b2b_blocks),
        "b2cl_count": len(b2cl_list),
        "b2cs_group_count": len(b2cs_rows),
        "cdnr_count": len(cdnr_list),
        "cdnur_count": len(cdnur_list),
        "exports_count": len(exports_list),
    }
    return payload, trace


def compute_rule_88a_itc_offset(
    *,
    liab_igst: Decimal,
    liab_cgst: Decimal,
    liab_sgst: Decimal,
    liab_cess: Decimal,
    itc_igst: Decimal,
    itc_cgst: Decimal,
    itc_sgst: Decimal,
    itc_cess: Decimal,
) -> dict[str, Any]:
    """Compute legally compliant Indian GST Section 49A/49B & Rule 88A ITC utilization.

    Legal compliance & deterministic policy (Circular No. 98/17/2019-GST):
    1. Mandatory IGST-first (Section 49A / Rule 88A): IGST ITC MUST first discharge IGST
       output liability (`use_ig_on_ig = min(itc_igst, liab_igst)`).
    2. Flexible allocation of remaining IGST ITC (Rule 88A & Circular No. 98/17/2019-GST):
       Remaining IGST credit (`rem_ig`) MUST be completely exhausted (up to `liab_cgst +
       liab_sgst`) before utilizing CGST or SGST ITC, and may be applied toward CGST and SGST
       in any order/proportion. Deterministic policy: first cover uncovered head shortfalls
       (`need_cg = max(0, liab_cgst - itc_cgst)`, `need_sg = max(0, liab_sgst - itc_sg)`, CGST
       first then SGST), then exhaust any leftover `rem_ig` against remaining CGST then SGST
       liability. This minimizes cash tax outflow legally without violating Section 49A.
    3. Own-head & remaining-IGST utilization (proviso to Rule 88A): CGST ITC pays CGST then
       remaining IGST (never SGST); SGST ITC pays SGST then remaining IGST (never CGST).
    4. Cess ITC applies strictly to Cess liability only.
    """
    orig_liab_ig = max(_ZERO, quantize_money(liab_igst))
    orig_liab_cg = max(_ZERO, quantize_money(liab_cgst))
    orig_liab_sg = max(_ZERO, quantize_money(liab_sgst))
    orig_liab_cs = max(_ZERO, quantize_money(liab_cess))

    rem_ig_itc = max(_ZERO, quantize_money(itc_igst))
    rem_cg_itc = max(_ZERO, quantize_money(itc_cgst))
    rem_sg_itc = max(_ZERO, quantize_money(itc_sgst))
    rem_cs_itc = max(_ZERO, quantize_money(itc_cess))

    liab_ig = orig_liab_ig
    liab_cg = orig_liab_cg
    liab_sg = orig_liab_sg
    liab_cs = orig_liab_cs

    # Step 1: Mandatory IGST credit against IGST liability (Sec 49A / Rule 88A)
    use_ig_on_ig = min(rem_ig_itc, liab_ig)
    liab_ig = quantize_money(liab_ig - use_ig_on_ig)
    rem_ig_itc = quantize_money(rem_ig_itc - use_ig_on_ig)

    # Step 2: Remaining IGST credit toward CGST & SGST in uncovered-shortfall order,
    # then residual liabilities so IGST credit is completely exhausted prior to CGST/SGST.
    need_cg = max(_ZERO, quantize_money(liab_cg - rem_cg_itc))
    need_sg = max(_ZERO, quantize_money(liab_sg - rem_sg_itc))

    ig_on_cg_shortfall = min(rem_ig_itc, need_cg)
    liab_cg = quantize_money(liab_cg - ig_on_cg_shortfall)
    rem_ig_itc = quantize_money(rem_ig_itc - ig_on_cg_shortfall)

    ig_on_sg_shortfall = min(rem_ig_itc, need_sg)
    liab_sg = quantize_money(liab_sg - ig_on_sg_shortfall)
    rem_ig_itc = quantize_money(rem_ig_itc - ig_on_sg_shortfall)

    ig_on_cg_residual = min(rem_ig_itc, liab_cg)
    liab_cg = quantize_money(liab_cg - ig_on_cg_residual)
    rem_ig_itc = quantize_money(rem_ig_itc - ig_on_cg_residual)

    ig_on_sg_residual = min(rem_ig_itc, liab_sg)
    liab_sg = quantize_money(liab_sg - ig_on_sg_residual)
    rem_ig_itc = quantize_money(rem_ig_itc - ig_on_sg_residual)

    use_ig_on_cg = quantize_money(ig_on_cg_shortfall + ig_on_cg_residual)
    use_ig_on_sg = quantize_money(ig_on_sg_shortfall + ig_on_sg_residual)

    # Step 3: CGST credit -> CGST then remaining IGST (never SGST);
    # SGST credit -> SGST then remaining IGST (never CGST).
    use_cg_on_cg = min(rem_cg_itc, liab_cg)
    liab_cg = quantize_money(liab_cg - use_cg_on_cg)
    rem_cg_itc = quantize_money(rem_cg_itc - use_cg_on_cg)

    use_cg_on_ig = min(rem_cg_itc, liab_ig)
    liab_ig = quantize_money(liab_ig - use_cg_on_ig)
    rem_cg_itc = quantize_money(rem_cg_itc - use_cg_on_ig)

    use_sg_on_sg = min(rem_sg_itc, liab_sg)
    liab_sg = quantize_money(liab_sg - use_sg_on_sg)
    rem_sg_itc = quantize_money(rem_sg_itc - use_sg_on_sg)

    use_sg_on_ig = min(rem_sg_itc, liab_ig)
    liab_ig = quantize_money(liab_ig - use_sg_on_ig)
    rem_sg_itc = quantize_money(rem_sg_itc - use_sg_on_ig)

    # Step 4: Cess credit strictly vs Cess liability
    use_cs_on_cs = min(rem_cs_itc, liab_cs)
    liab_cs = quantize_money(liab_cs - use_cs_on_cs)
    rem_cs_itc = quantize_money(rem_cs_itc - use_cs_on_cs)

    trace = {
        "policy": (
            "Section 49A/49B & Rule 88A (Circular No. 98/17/2019-GST): IGST->IGST first, "
            "remaining IGST exhausted across CGST/SGST prioritizing uncovered head shortfalls "
            "(preserving own CGST/SGST credit where cash shortfall exists in the other head), "
            "then CGST->CGST/IGST and SGST->SGST/IGST."
        ),
        "opening_liability": {
            "igst": f"{orig_liab_ig:.2f}",
            "cgst": f"{orig_liab_cg:.2f}",
            "sgst": f"{orig_liab_sg:.2f}",
            "cess": f"{orig_liab_cs:.2f}",
        },
        "opening_itc": {
            "igst": f"{max(_ZERO, quantize_money(itc_igst)):.2f}",
            "cgst": f"{max(_ZERO, quantize_money(itc_cgst)):.2f}",
            "sgst": f"{max(_ZERO, quantize_money(itc_sgst)):.2f}",
            "cess": f"{max(_ZERO, quantize_money(itc_cess)):.2f}",
        },
        "igst_credit_used": {
            "on_igst": f"{use_ig_on_ig:.2f}",
            "on_cgst_shortfall": f"{ig_on_cg_shortfall:.2f}",
            "on_sgst_shortfall": f"{ig_on_sg_shortfall:.2f}",
            "on_cgst_residual": f"{ig_on_cg_residual:.2f}",
            "on_sgst_residual": f"{ig_on_sg_residual:.2f}",
            "on_cgst_total": f"{use_ig_on_cg:.2f}",
            "on_sgst_total": f"{use_ig_on_sg:.2f}",
        },
        "cgst_credit_used": {
            "on_cgst": f"{use_cg_on_cg:.2f}",
            "on_igst": f"{use_cg_on_ig:.2f}",
            "on_sgst": "0.00",
        },
        "sgst_credit_used": {
            "on_sgst": f"{use_sg_on_sg:.2f}",
            "on_igst": f"{use_sg_on_ig:.2f}",
            "on_cgst": "0.00",
        },
        "cess_credit_used": {"on_cess": f"{use_cs_on_cs:.2f}"},
        "cash_payable_regular": {
            "igst": f"{liab_ig:.2f}",
            "cgst": f"{liab_cg:.2f}",
            "sgst": f"{liab_sg:.2f}",
            "cess": f"{liab_cs:.2f}",
        },
        "excess_itc_carryforward": {
            "igst": f"{rem_ig_itc:.2f}",
            "cgst": f"{rem_cg_itc:.2f}",
            "sgst": f"{rem_sg_itc:.2f}",
            "cess": f"{rem_cs_itc:.2f}",
        },
    }
    return {
        "liab_ig": liab_ig,
        "liab_cg": liab_cg,
        "liab_sg": liab_sg,
        "liab_cs": liab_cs,
        "rem_ig_itc": rem_ig_itc,
        "rem_cg_itc": rem_cg_itc,
        "rem_sg_itc": rem_sg_itc,
        "rem_cs_itc": rem_cs_itc,
        "trace": trace,
    }


def build_gstr3b_return_payload(
    *,
    org_profile: OrganizationTaxProfile,
    period: str,
    invoices: list[AccountingInvoiceOut],
    expenses: list[ExpenseOut],
    gstr1_payload: Gstr1PayloadOut | None,
    gl_net_output_gst: Decimal,
    gl_net_input_gst: Decimal,
) -> tuple[Gstr3bPayloadOut, dict[str, Any]]:
    """Deterministically prepare GSTR-3B tables 3.1, 4, and 6.1 cross-checked against GL/GSTR-1."""
    t31a, t31b, t31c, out_sales_ids = _compute_outward_t31_rows(
        invoices=invoices, org_profile=org_profile
    )
    itc_eval = evaluate_itc_eligibility(invoices=invoices, expenses=expenses)
    t31d = itc_eval.rcm_liability

    net_itc_ig = quantize_money(itc_eval.eligible_regular.igst + itc_eval.eligible_rcm.igst)
    net_itc_cg = quantize_money(itc_eval.eligible_regular.cgst + itc_eval.eligible_rcm.cgst)
    net_itc_sg = quantize_money(itc_eval.eligible_regular.sgst + itc_eval.eligible_rcm.sgst)
    net_itc_cs = quantize_money(itc_eval.eligible_regular.cess + itc_eval.eligible_rcm.cess)
    net_itc = Gstr3bTaxRow(
        taxable_value=quantize_money(
            itc_eval.eligible_regular.taxable_value + itc_eval.eligible_rcm.taxable_value
        ),
        igst=net_itc_ig,
        cgst=net_itc_cg,
        sgst=net_itc_sg,
        cess=net_itc_cs,
    )

    offset = compute_rule_88a_itc_offset(
        liab_igst=quantize_money(t31a.igst + t31b.igst),
        liab_cgst=quantize_money(t31a.cgst + t31b.cgst),
        liab_sgst=quantize_money(t31a.sgst + t31b.sgst),
        liab_cess=quantize_money(t31a.cess + t31b.cess),
        itc_igst=net_itc.igst,
        itc_cgst=net_itc.cgst,
        itc_sgst=net_itc.sgst,
        itc_cess=net_itc.cess,
    )
    liab_ig = offset["liab_ig"]
    liab_cg = offset["liab_cg"]
    liab_sg = offset["liab_sg"]
    liab_cs = offset["liab_cs"]
    rem_ig_itc = offset["rem_ig_itc"]
    rem_cg_itc = offset["rem_cg_itc"]
    rem_sg_itc = offset["rem_sg_itc"]

    reg_payable = TaxBreakup(
        cgst=liab_cg,
        sgst=liab_sg,
        igst=liab_ig,
        total=quantize_money(liab_cg + liab_sg + liab_ig + liab_cs),
    )
    # Reverse Charge liability MUST be discharged in cash (cannot be offset by ITC per Sec 49(4))
    rcm_payable = TaxBreakup(
        cgst=max(_ZERO, t31d.cgst),
        sgst=max(_ZERO, t31d.sgst),
        igst=max(_ZERO, t31d.igst),
        total=quantize_money(
            max(_ZERO, t31d.cgst)
            + max(_ZERO, t31d.sgst)
            + max(_ZERO, t31d.igst)
            + max(_ZERO, t31d.cess)
        ),
    )
    tot_cash_cess = quantize_money(liab_cs + max(_ZERO, t31d.cess))
    total_cash = TaxBreakup(
        cgst=quantize_money(reg_payable.cgst + rcm_payable.cgst),
        sgst=quantize_money(reg_payable.sgst + rcm_payable.sgst),
        igst=quantize_money(reg_payable.igst + rcm_payable.igst),
        total=quantize_money(reg_payable.total + rcm_payable.total),
    )
    excess_itc = TaxBreakup(
        cgst=rem_cg_itc,
        sgst=rem_sg_itc,
        igst=rem_ig_itc,
        total=quantize_money(rem_cg_itc + rem_sg_itc + rem_ig_itc),
    )

    out_tax_total = quantize_money(
        t31a.igst
        + t31a.cgst
        + t31a.sgst
        + t31a.cess
        + t31b.igst
        + t31b.cgst
        + t31b.sgst
        + t31b.cess
    )
    in_tax_total = quantize_money(net_itc.igst + net_itc.cgst + net_itc.sgst + net_itc.cess)

    gstr1_diff = _ZERO
    if gstr1_payload is not None:
        g1_tax = quantize_money(
            gstr1_payload.total_igst
            + gstr1_payload.total_cgst
            + gstr1_payload.total_sgst
            + gstr1_payload.total_cess
        )
        gstr1_diff = quantize_money(out_tax_total - g1_tax)

    gl_out_expected = quantize_money(out_tax_total + t31d.igst + t31d.cgst + t31d.sgst + t31d.cess)
    gl_out_diff = quantize_money(gl_out_expected - gl_net_output_gst)
    gl_in_diff = quantize_money(in_tax_total - gl_net_input_gst)

    notes = list(itc_eval.notes)
    if any(
        v < _ZERO
        for r in (t31a, t31b, t31c, t31d)
        for v in (r.taxable_value, r.igst, r.cgst, r.sgst, r.cess)
    ):
        notes.append(
            "One or more Table 3.1 rows are negative due to credit notes exceeding gross supplies; "
            "statutory filing is blocked until credit-note period allocation is resolved."
        )
    if abs(gstr1_diff) > _MATH_TOLERANCE:
        notes.append(f"GSTR-3B outward tax differs from GSTR-1 by INR {gstr1_diff:.2f}.")
    if abs(gl_out_diff) > _MATH_TOLERANCE:
        notes.append(f"GSTR-3B outward tax differs from GL account 2100 by INR {gl_out_diff:.2f}.")
    if abs(gl_in_diff) > _MATH_TOLERANCE:
        notes.append(
            f"GSTR-3B eligible ITC differs from GL account 1200 by INR {gl_in_diff:.2f} "
            "(check blocked/personal credits or opening balances)."
        )
    if rcm_payable.total > _ZERO:
        notes.append(
            f"Reverse-charge liability INR {rcm_payable.total:.2f} requires cash ledger payment "
            "prior to claiming Table 4(A)(3) ITC."
        )

    compat = GstReturnDraft(
        client_id=org_profile.organization_id,
        period=period,
        outward_summary={
            "taxable_sales_regular": f"{t31a.taxable_value:.2f}",
            "taxable_zero_rated": f"{t31b.taxable_value:.2f}",
            "nil_exempt": f"{t31c.taxable_value:.2f}",
            "reverse_charge_inward": f"{t31d.taxable_value:.2f}",
        },
        output_tax=TaxBreakup(
            cgst=quantize_money(t31a.cgst + t31b.cgst + t31d.cgst),
            sgst=quantize_money(t31a.sgst + t31b.sgst + t31d.sgst),
            igst=quantize_money(t31a.igst + t31b.igst + t31d.igst),
            total=quantize_money(out_tax_total + rcm_payable.total),
        ),
        itc_claimed=TaxBreakup(
            cgst=net_itc.cgst,
            sgst=net_itc.sgst,
            igst=net_itc.igst,
            total=in_tax_total,
        ),
        blocked_itc=itc_eval.blocked_items,
        tax_payable=total_cash,
        status="draft",
        explanation=(
            f"Deterministic GST computation under rule version {GST_RULE_VERSION} "
            f"(cash payable INR {total_cash.total:.2f}; "
            f"excess ITC carryforward INR {excess_itc.total:.2f})."
        ),
    )

    payload = Gstr3bPayloadOut(
        rule_version=GST_RULE_VERSION,
        gstin=normalize_gstin(org_profile.gstin),
        ret_period=to_gstr_fp(period),
        table_3_1_a_outward_taxable=t31a,
        table_3_1_b_zero_rated=t31b,
        table_3_1_c_nil_exempt=t31c,
        table_3_1_d_inward_rcm=t31d,
        table_4_a_3_inward_rcm_itc=itc_eval.eligible_rcm,
        table_4_a_5_all_other_itc=itc_eval.eligible_regular,
        table_4_b_ineligible_itc=itc_eval.ineligible,
        net_itc_available=net_itc,
        blocked_itc_items=itc_eval.blocked_items,
        regular_tax_payable_after_itc=reg_payable,
        rcm_cash_tax_payable=rcm_payable,
        total_cess_payable=tot_cash_cess,
        total_cash_liability=total_cash,
        excess_itc_carryforward=excess_itc,
        manual_verification_notes=notes,
        gstr1_cross_check_diff=gstr1_diff,
        gl_output_tax_diff=gl_out_diff,
        gl_input_tax_diff=gl_in_diff,
        source_invoice_ids=[*out_sales_ids, *itc_eval.source_purchase_ids],
        source_expense_ids=itc_eval.source_expense_ids,
        gst_return_draft_compat=compat,
    )
    trace = {
        "rule_version": GST_RULE_VERSION,
        "offset_order": (
            "Section 49A / Rule 88A / Circular 98/17/2019-GST (IGST->IGST first; remaining IGST "
            "covers uncovered CGST/SGST shortfalls then residual; CGST->CGST/IGST; SGST->SGST/IGST)"
        ),
        "rule_88a_allocation": offset["trace"],
        "blocked_itc_count": len(itc_eval.blocked_items),
        "gstr1_cross_check_diff": f"{gstr1_diff:.2f}",
        "gl_output_tax_diff": f"{gl_out_diff:.2f}",
        "gl_input_tax_diff": f"{gl_in_diff:.2f}",
    }
    return payload, trace


@dataclass(frozen=True)
class RawDiscrepancy:
    source_record_type: str
    source_record_id: str | None
    category: str
    expected_value: str
    actual_value: str
    difference_amount: Decimal
    severity: DiscrepancySeverity
    explanation: str
    suggested_resolution: str


def reconcile_gst_period_data(
    *,
    org_profile: OrganizationTaxProfile,
    period: str,
    invoices: list[AccountingInvoiceOut],
    expenses: list[ExpenseOut],
    gl_net_output_gst: Decimal,
    gl_net_input_gst: Decimal,
    gstr2b_records: list[ExternalGstr2bRecord],
) -> tuple[list[RawDiscrepancy], dict[str, Any]]:
    """Reconcile posted sales, purchases, tax GL balances, and optional imported GSTR-2B rows."""
    discrepancies: list[RawDiscrepancy] = []
    validation = validate_tax_period_data(
        org_profile=org_profile, period=period, invoices=invoices, expenses=expenses
    )
    for issue in validation.issues:
        discrepancies.append(
            RawDiscrepancy(
                source_record_type=issue.source_record_type,
                source_record_id=issue.source_record_id,
                category=issue.code,
                expected_value="valid_gst_attribute",
                actual_value=issue.field_name or "invalid",
                difference_amount=_ZERO,
                severity=issue.severity,
                explanation=issue.message,
                suggested_resolution=issue.suggested_fix
                or "Review source record in Bookkeeping before statutory submission.",
            )
        )

    gstr1_payload, _ = build_gstr1_return_payload(
        org_profile=org_profile, period=period, invoices=invoices
    )
    gstr3b_payload, _ = build_gstr3b_return_payload(
        org_profile=org_profile,
        period=period,
        invoices=invoices,
        expenses=expenses,
        gstr1_payload=gstr1_payload,
        gl_net_output_gst=gl_net_output_gst,
        gl_net_input_gst=gl_net_input_gst,
    )

    if abs(gstr3b_payload.gl_output_tax_diff) > _MATH_TOLERANCE:
        discrepancies.append(
            RawDiscrepancy(
                source_record_type="ledger_account_2100",
                source_record_id=None,
                category="GL_OUTPUT_TAX_MISMATCH",
                expected_value=f"{gl_net_output_gst:.2f}",
                actual_value=f"{(gl_net_output_gst + gstr3b_payload.gl_output_tax_diff):.2f}",
                difference_amount=gstr3b_payload.gl_output_tax_diff,
                severity=DiscrepancySeverity.critical,
                explanation=(
                    f"Posted sales + RCM output GST differs from GL Output GST Payable (2100) by "
                    f"INR {gstr3b_payload.gl_output_tax_diff:.2f}."
                ),
                suggested_resolution="Check manual journals posted directly to 2100 Output GST.",
            )
        )

    if abs(gstr3b_payload.gl_input_tax_diff) > _MATH_TOLERANCE:
        discrepancies.append(
            RawDiscrepancy(
                source_record_type="ledger_account_1200",
                source_record_id=None,
                category="GL_INPUT_TAX_MISMATCH",
                expected_value=f"{gl_net_input_gst:.2f}",
                actual_value=f"{(gl_net_input_gst + gstr3b_payload.gl_input_tax_diff):.2f}",
                difference_amount=gstr3b_payload.gl_input_tax_diff,
                severity=DiscrepancySeverity.warning,
                explanation=(
                    f"Eligible GSTR-3B ITC differs from GL Input GST (1200) by "
                    f"INR {gstr3b_payload.gl_input_tax_diff:.2f} "
                    "(check ineligible/blocked ITC or journals)."
                ),
                suggested_resolution=(
                    "Inspect blocked ITC items and manual journals in account 1200."
                ),
            )
        )

    # Optional external GSTR-2B reconciliation against posted purchases (document-kind aware)
    matched_2b_count = 0
    if gstr2b_records:
        purchase_groups: dict[tuple[str, str, str], list[AccountingInvoiceOut]] = defaultdict(list)
        purchase_by_gstin_inum: dict[tuple[str, str], list[AccountingInvoiceOut]] = defaultdict(
            list
        )
        for inv in invoices:
            if inv.direction == "purchase" and inv.party_gstin:
                ngstin = normalize_gstin(inv.party_gstin) or ""
                ninum = normalize_invoice_number(inv.invoice_number)
                purchase_groups[(ngstin, ninum, inv.document_kind)].append(inv)
                purchase_by_gstin_inum[(ngstin, ninum)].append(inv)

        portal_groups: dict[tuple[str, str, str], list[ExternalGstr2bRecord]] = defaultdict(list)
        for rec in gstr2b_records:
            gstin_chk = validate_gstin(rec.supplier_gstin)
            if not gstin_chk.is_valid:
                discrepancies.append(
                    RawDiscrepancy(
                        source_record_type="gstr2b_entry",
                        source_record_id=f"{rec.supplier_gstin}:{rec.invoice_number}:{rec.document_kind}",
                        category="GSTR2B_INVALID_SUPPLIER_GSTIN",
                        expected_value="valid_15_char_gstin",
                        actual_value=rec.supplier_gstin,
                        difference_amount=quantize_money(rec.igst + rec.cgst + rec.sgst + rec.cess),
                        severity=DiscrepancySeverity.critical,
                        explanation=(
                            f"Imported GSTR-2B {rec.document_kind} '{rec.invoice_number}' contains "
                            f"invalid supplier GSTIN '{rec.supplier_gstin}' ({gstin_chk.message})."
                        ),
                        suggested_resolution=(
                            "Reject malformed supplier GSTIN or verify GSTR-2B source JSON."
                        ),
                    )
                )
                continue
            rec_gstin = normalize_gstin(rec.supplier_gstin) or rec.supplier_gstin
            rec_inum = normalize_invoice_number(rec.invoice_number)
            portal_groups[(rec_gstin, rec_inum, rec.document_kind)].append(rec)

        ambiguous_book_keys: set[tuple[str, str, str]] = set()
        for key, group in sorted(purchase_groups.items()):
            if len(group) > 1:
                ambiguous_book_keys.add(key)
                discrepancies.append(
                    RawDiscrepancy(
                        source_record_type="accounting_invoice",
                        source_record_id=str(group[0].id),
                        category="GSTR2B_AMBIGUOUS_BOOK_PURCHASE",
                        expected_value="1_unique_purchase_record",
                        actual_value=f"{len(group)}_colliding_records",
                        difference_amount=_ZERO,
                        severity=DiscrepancySeverity.critical,
                        explanation=(
                            f"{len(group)} posted purchase {key[2]} records share normalized "
                            f"supplier GSTIN '{key[0]}' and document number '{key[1]}'."
                        ),
                        suggested_resolution=(
                            "Reverse duplicate or disambiguate document numbers in Bookkeeping "
                            "before matching against GSTR-2B."
                        ),
                    )
                )

        ambiguous_portal_keys: set[tuple[str, str, str]] = set()
        for key, pgroup in sorted(portal_groups.items()):
            if len(pgroup) > 1:
                ambiguous_portal_keys.add(key)
                discrepancies.append(
                    RawDiscrepancy(
                        source_record_type="gstr2b_entry",
                        source_record_id=f"{key[0]}:{pgroup[0].invoice_number}:{key[2]}",
                        category="GSTR2B_DUPLICATE_PORTAL_RECORD",
                        expected_value="1_unique_portal_record",
                        actual_value=f"{len(pgroup)}_portal_records",
                        difference_amount=_ZERO,
                        severity=DiscrepancySeverity.critical,
                        explanation=(
                            f"Imported GSTR-2B contains {len(pgroup)} entries for supplier "
                            f"{key[0]} {key[2]} '{pgroup[0].invoice_number}'."
                        ),
                        suggested_resolution=(
                            "Deduplicate or inspect imported GSTR-2B JSON statement before filing."
                        ),
                    )
                )

        seen_purchase_keys: set[tuple[str, str, str]] = set(ambiguous_book_keys)
        for key, pgroup in sorted(portal_groups.items()):
            rec_gstin, rec_inum, rec_kind = key
            if key in ambiguous_portal_keys:
                if key in purchase_groups:
                    seen_purchase_keys.add(key)
                continue
            rec = pgroup[0]
            rec_tax = quantize_money(rec.igst + rec.cgst + rec.sgst + rec.cess)

            if key in ambiguous_book_keys:
                seen_purchase_keys.add(key)
                continue

            exact_group = purchase_groups.get(key)
            if not exact_group:
                cross_kind_matches = [
                    inv
                    for inv in purchase_by_gstin_inum.get((rec_gstin, rec_inum), [])
                    if inv.document_kind != rec_kind
                ]
                if cross_kind_matches:
                    matched_other = cross_kind_matches[0]
                    seen_purchase_keys.add((rec_gstin, rec_inum, matched_other.document_kind))
                    discrepancies.append(
                        RawDiscrepancy(
                            source_record_type="accounting_invoice",
                            source_record_id=str(matched_other.id),
                            category="GSTR2B_DOCUMENT_KIND_MISMATCH",
                            expected_value=rec_kind,
                            actual_value=matched_other.document_kind,
                            difference_amount=rec_tax,
                            severity=DiscrepancySeverity.critical,
                            explanation=(
                                f"GSTR-2B reports {rec_kind} '{rec.invoice_number}' from "
                                f"{rec_gstin}, while Bookkeeping recorded "
                                f"'{matched_other.invoice_number}' as "
                                f"'{matched_other.document_kind}'."
                            ),
                            suggested_resolution=(
                                "Verify document kind (invoice vs credit/debit note) "
                                "in Bookkeeping."
                            ),
                        )
                    )
                    continue

                discrepancies.append(
                    RawDiscrepancy(
                        source_record_type="gstr2b_entry",
                        source_record_id=f"{rec_gstin}:{rec.invoice_number}:{rec_kind}",
                        category="MISSING_PURCHASE_IN_BOOKS",
                        expected_value=f"{rec_tax:.2f}",
                        actual_value="0.00",
                        difference_amount=rec_tax,
                        severity=DiscrepancySeverity.warning,
                        explanation=(
                            f"GSTR-2B {rec_kind} {rec.invoice_number} from supplier {rec_gstin} "
                            f"(tax INR {rec_tax:.2f}) has no matching posted purchase {rec_kind}."
                        ),
                        suggested_resolution=(
                            "Upload missing supplier document to Bookkeeping or verify period."
                        ),
                    )
                )
                continue

            matched_inv = exact_group[0]
            seen_purchase_keys.add(key)
            matched_2b_count += 1
            book_tax = quantize_money(
                matched_inv.igst_total
                + matched_inv.cgst_total
                + matched_inv.sgst_total
                + matched_inv.cess_total
            )
            diff_tax = quantize_money(book_tax - rec_tax)
            if abs(diff_tax) > _MATH_TOLERANCE:
                discrepancies.append(
                    RawDiscrepancy(
                        source_record_type="accounting_invoice",
                        source_record_id=str(matched_inv.id),
                        category="GSTR2B_TAX_AMOUNT_MISMATCH",
                        expected_value=f"{rec_tax:.2f}",
                        actual_value=f"{book_tax:.2f}",
                        difference_amount=diff_tax,
                        severity=DiscrepancySeverity.critical,
                        explanation=(
                            f"Purchase {matched_inv.document_kind} {matched_inv.invoice_number} "
                            f"book tax (INR {book_tax:.2f}) disagrees with GSTR-2B tax "
                            f"(INR {rec_tax:.2f})."
                        ),
                        suggested_resolution=(
                            "Correct purchase tax or restrict ITC to GSTR-2B amount."
                        ),
                    )
                )
            if rec.place_of_supply is not None:
                book_pos, _ = _resolve_invoice_pos_and_supply_type(
                    matched_inv, org_profile=org_profile
                )
                rec_pos = normalize_state_code(rec.place_of_supply)
                if rec_pos != book_pos:
                    discrepancies.append(
                        RawDiscrepancy(
                            source_record_type="accounting_invoice",
                            source_record_id=str(matched_inv.id),
                            category="GSTR2B_POS_MISMATCH",
                            expected_value=rec_pos or "missing",
                            actual_value=book_pos or "missing",
                            difference_amount=_ZERO,
                            severity=DiscrepancySeverity.critical,
                            explanation=(
                                f"Purchase {matched_inv.invoice_number} POS '{book_pos}' disagrees "
                                f"with GSTR-2B POS '{rec_pos}'."
                            ),
                            suggested_resolution=(
                                "Reconcile Place of Supply with supplier invoice and GSTR-2B."
                            ),
                        )
                    )
            if (
                rec.is_reverse_charge is not None
                and rec.is_reverse_charge != matched_inv.is_reverse_charge
            ):
                discrepancies.append(
                    RawDiscrepancy(
                        source_record_type="accounting_invoice",
                        source_record_id=str(matched_inv.id),
                        category="GSTR2B_RCM_MISMATCH",
                        expected_value="Y" if rec.is_reverse_charge else "N",
                        actual_value="Y" if matched_inv.is_reverse_charge else "N",
                        difference_amount=_ZERO,
                        severity=DiscrepancySeverity.critical,
                        explanation=(
                            f"Purchase {matched_inv.invoice_number} reverse-charge flag "
                            f"({matched_inv.is_reverse_charge}) disagrees with GSTR-2B "
                            f"({rec.is_reverse_charge})."
                        ),
                        suggested_resolution=(
                            "Verify reverse-charge applicability against original tax invoice."
                        ),
                    )
                )
            if rec.itc_available == "N":
                discrepancies.append(
                    RawDiscrepancy(
                        source_record_type="accounting_invoice",
                        source_record_id=str(matched_inv.id),
                        category="GSTR2B_ITC_INELIGIBLE",
                        expected_value="0.00",
                        actual_value=f"{book_tax:.2f}",
                        difference_amount=book_tax,
                        severity=DiscrepancySeverity.critical,
                        explanation=(
                            f"GSTR-2B marks supplier {matched_inv.document_kind} "
                            f"{matched_inv.invoice_number} as ITC unavailable."
                        ),
                        suggested_resolution=(
                            "Exclude this invoice from eligible Table 4(A)(5) ITC."
                        ),
                    )
                )

        for key, group in sorted(purchase_groups.items()):
            if key in seen_purchase_keys:
                continue
            inv = group[0]
            inv_tax = quantize_money(
                inv.igst_total + inv.cgst_total + inv.sgst_total + inv.cess_total
            )
            if inv_tax > _ZERO:
                discrepancies.append(
                    RawDiscrepancy(
                        source_record_type="accounting_invoice",
                        source_record_id=str(inv.id),
                        category="BOOK_PURCHASE_MISSING_IN_GSTR2B",
                        expected_value=f"{inv_tax:.2f}",
                        actual_value="0.00",
                        difference_amount=inv_tax,
                        severity=DiscrepancySeverity.warning,
                        explanation=(
                            f"Posted purchase {inv.document_kind} {inv.invoice_number} "
                            f"(ITC INR {inv_tax:.2f}) is missing from imported GSTR-2B statement."
                        ),
                        suggested_resolution=(
                            "Follow up with supplier to file GSTR-1 or defer ITC claim."
                        ),
                    )
                )

    g1_out_tax = quantize_money(
        gstr1_payload.total_igst
        + gstr1_payload.total_cgst
        + gstr1_payload.total_sgst
        + gstr1_payload.total_cess
    )
    g3b_itc_tot = quantize_money(
        gstr3b_payload.net_itc_available.igst
        + gstr3b_payload.net_itc_available.cgst
        + gstr3b_payload.net_itc_available.sgst
        + gstr3b_payload.net_itc_available.cess
    )
    summary = {
        "rule_version": GST_RULE_VERSION,
        "gstr1_output_tax_total": f"{g1_out_tax:.2f}",
        "gstr3b_eligible_itc_total": f"{g3b_itc_tot:.2f}",
        "gstr3b_net_cash_total": f"{gstr3b_payload.total_cash_liability.total:.2f}",
        "gstr2b_records_imported": len(gstr2b_records),
        "gstr2b_records_matched": matched_2b_count,
        "discrepancy_count": len(discrepancies),
    }
    return discrepancies, summary
