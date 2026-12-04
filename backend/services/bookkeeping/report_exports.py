"""Deterministic CSV, XLSX (OOXML), and PDF exporters for Phase 8 financial reports."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal
from xml.sax.saxutils import escape as xml_escape

from backend.schemas.reports import (
    BalanceSheetReportOut,
    CashFlowStatementOut,
    ExtendedTrialBalanceReportOut,
    GeneralLedgerReportOut,
    GstSummaryReportOut,
    ProfitAndLossReportOut,
    ReportBasisMetadata,
    ReportExportFormat,
    StatementLineItemOut,
)

ReportModel = (
    ProfitAndLossReportOut
    | BalanceSheetReportOut
    | ExtendedTrialBalanceReportOut
    | CashFlowStatementOut
    | GeneralLedgerReportOut
    | GstSummaryReportOut
)

_NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ExportCell:
    value: str | Decimal | date | None
    kind: Literal["text", "number", "date"] = "text"
    bold: bool = False


@dataclass(frozen=True)
class ExportSheet:
    name: str
    headers: list[str]
    rows: list[list[ExportCell]]


@dataclass(frozen=True)
class ExportDocument:
    title: str
    subtitle: str
    organization_line: str
    generated_line: str
    filename_stem: str
    sheets: list[ExportSheet]


@dataclass(frozen=True)
class ExportPayload:
    content: bytes
    media_type: str
    filename: str


def sanitize_filename(raw: str) -> str:
    """Restrict download filenames to safe ASCII tokens without path or header characters."""
    cleaned = _FILENAME_SAFE_RE.sub("-", raw.strip()).strip(".-")
    return cleaned[:100] or "relay-report"


def sanitize_spreadsheet_text(value: str) -> str:
    """Prevent CSV/Excel formula injection while leaving numeric strings untouched."""
    if not value:
        return ""
    if _NUMERIC_RE.match(value):
        return value
    trimmed_left = value.lstrip(" ")
    if trimmed_left and trimmed_left[0] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def _fmt_money(val: Decimal | None) -> str:
    if val is None:
        return ""
    return f"{val:,.2f}"


def _t(val: str | None, *, bold: bool = False) -> ExportCell:
    return ExportCell(value="" if val is None else val, kind="text", bold=bold)


def _n(val: Decimal | None, *, bold: bool = False) -> ExportCell:
    if val is None:
        return ExportCell(value="", kind="text", bold=bold)
    return ExportCell(value=val, kind="number", bold=bold)


def _d(val: date | None, *, bold: bool = False) -> ExportCell:
    if val is None:
        return ExportCell(value="", kind="text", bold=bold)
    return ExportCell(value=val, kind="date", bold=bold)


def _format_cell_display(cell: ExportCell) -> str:
    if cell.value is None or cell.value == "":
        return ""
    if cell.kind == "number" and isinstance(cell.value, Decimal):
        return f"{cell.value:.2f}"
    if cell.kind == "date" and isinstance(cell.value, date):
        return cell.value.isoformat()
    return str(cell.value)


def _metadata_sheet(
    meta: ReportBasisMetadata,
    disclosures: list[str],
    extra_notes: list[tuple[str, str]] | None = None,
) -> ExportSheet:
    rows: list[list[ExportCell]] = [
        [_t("Organization"), _t(meta.organization_name)],
        [_t("Organization ID"), _t(str(meta.organization_id))],
        [_t("GSTIN"), _t(meta.organization_gstin or "Not registered / Not set")],
        [_t("Currency"), _t(meta.currency)],
        [_t("Period"), _t(meta.period or "Custom / Cumulative")],
        [_t("Period Status"), _t(meta.period_status or "N/A")],
        [_t("Start Date"), _d(meta.start_date)],
        [_t("End Date"), _d(meta.end_date)],
        [_t("As Of Date"), _d(meta.as_of_date)],
        [_t("Generated At (UTC)"), _t(meta.generated_at.isoformat())],
        [_t("Posted Entries Only"), _t("Yes" if meta.posted_only else "No")],
        [_t("Draft Journals Excluded"), _t(str(meta.draft_journals_excluded_count))],
        [
            _t("Completed Reconciliations"),
            _t(str(meta.reconciliation_completed_count)),
        ],
    ]
    for label, note in extra_notes or []:
        rows.append([_t(label), _t(note)])
    for idx, disc in enumerate(disclosures, start=1):
        rows.append([_t(f"Disclosure {idx}"), _t(disc)])
    return ExportSheet(
        name="Basis & Disclosures",
        headers=["Attribute", "Value"],
        rows=rows,
    )


def _period_label(meta: ReportBasisMetadata) -> str:
    if meta.as_of_date and not meta.start_date:
        return f"As of {meta.as_of_date.isoformat()}"
    if meta.start_date and meta.end_date:
        base = f"{meta.start_date.isoformat()} to {meta.end_date.isoformat()}"
        return f"{meta.period} ({base})" if meta.period else base
    return meta.period or "Cumulative"


def _build_export_document(report: ReportModel) -> ExportDocument:
    meta = report.metadata
    org_line = f"{meta.organization_name}" + (
        f" | GSTIN: {meta.organization_gstin}" if meta.organization_gstin else ""
    )
    gen_line = (
        f"Generated {meta.generated_at.strftime('%Y-%m-%d %H:%M UTC')} | "
        f"Currency: {meta.currency} | Posted Records Only"
    )
    period_slug = meta.period or (
        meta.as_of_date.isoformat()
        if meta.as_of_date
        else (meta.start_date.isoformat() if meta.start_date else "report")
    )

    if isinstance(report, ProfitAndLossReportOut):
        headers = [
            "Section",
            "Account Code",
            "Account Name",
            f"Amount ({meta.currency})",
        ]
        if report.comparative_enabled:
            headers.extend(
                [
                    f"Prior ({meta.currency})",
                    f"Variance ({meta.currency})",
                    "Variance %",
                ]
            )

        rows: list[list[ExportCell]] = []

        def _append_pnl_section(
            title: str, items: list[StatementLineItemOut], total_label: str, total: Decimal
        ) -> None:
            rows.append(
                [_t(title, bold=True), _t(""), _t(""), _t("")]
                + ([_t(""), _t(""), _t("")] if report.comparative_enabled else [])
            )
            for item in items:
                row = [
                    _t(title),
                    _t(item.account_code),
                    _t(item.account_name),
                    _n(item.amount),
                ]
                if report.comparative_enabled:
                    row.extend(
                        [
                            _n(item.prior_amount),
                            _n(item.variance_amount),
                            _t(item.variance_pct or "-"),
                        ]
                    )
                rows.append(row)
            tot_row = [_t(total_label, bold=True), _t(""), _t(""), _n(total, bold=True)]
            if report.comparative_enabled:
                tot_row.extend([_t(""), _t(""), _t("")])
            rows.append(tot_row)

        _append_pnl_section(
            "Operating Revenue",
            report.revenue_items,
            "Total Operating Revenue",
            report.total_operating_revenue,
        )
        _append_pnl_section(
            "Cost of Goods Sold",
            report.cogs_items,
            "Total COGS",
            report.total_cogs,
        )
        rows.append(
            [_t("Gross Profit", bold=True), _t(""), _t(""), _n(report.gross_profit, bold=True)]
            + ([_t(""), _t(""), _t("")] if report.comparative_enabled else [])
        )
        _append_pnl_section(
            "Operating Expenses",
            report.operating_expense_items,
            "Total Operating Expenses",
            report.total_operating_expenses,
        )
        rows.append(
            [
                _t("Operating Profit", bold=True),
                _t(""),
                _t(""),
                _n(report.operating_profit, bold=True),
            ]
            + ([_t(""), _t(""), _t("")] if report.comparative_enabled else [])
        )
        if report.other_income_items:
            _append_pnl_section(
                "Other Income",
                report.other_income_items,
                "Total Other Income",
                report.total_other_income,
            )
        if report.other_expense_items:
            _append_pnl_section(
                "Other Expenses",
                report.other_expense_items,
                "Total Other Expenses",
                report.total_other_expenses,
            )
        if report.unclassified_income_items:
            _append_pnl_section(
                "Unclassified Income",
                report.unclassified_income_items,
                "Total Unclassified Income",
                report.total_unclassified_income,
            )
        if report.unclassified_expense_items:
            _append_pnl_section(
                "Unclassified Expenses",
                report.unclassified_expense_items,
                "Total Unclassified Expenses",
                report.total_unclassified_expenses,
            )
        net_row = [
            _t("NET PROFIT / (LOSS)", bold=True),
            _t(""),
            _t(""),
            _n(report.net_profit, bold=True),
        ]
        if report.comparative_enabled:
            net_row.extend(
                [
                    _n(report.prior_net_profit, bold=True),
                    _n(report.net_profit_variance, bold=True),
                    _t(""),
                ]
            )
        rows.append(net_row)
        return ExportDocument(
            title="Profit & Loss Statement",
            subtitle=f"Period: {_period_label(meta)}",
            organization_line=org_line,
            generated_line=gen_line,
            filename_stem=f"relay-profit-and-loss-{period_slug}",
            sheets=[
                ExportSheet(name="Profit & Loss", headers=headers, rows=rows),
                _metadata_sheet(meta, report.disclosures),
            ],
        )

    if isinstance(report, BalanceSheetReportOut):
        headers = ["Section", "Account Code", "Account Name", f"Balance ({meta.currency})"]
        rows = []

        def _append_bs(
            title: str, items: list[StatementLineItemOut], tot_label: str, total: Decimal
        ) -> None:
            rows.append([_t(title, bold=True), _t(""), _t(""), _t("")])
            for item in items:
                rows.append(
                    [_t(title), _t(item.account_code), _t(item.account_name), _n(item.amount)]
                )
            rows.append([_t(tot_label, bold=True), _t(""), _t(""), _n(total, bold=True)])

        _append_bs(
            "Current Assets",
            report.current_assets,
            "Total Current Assets",
            report.total_current_assets,
        )
        if report.non_current_assets:
            _append_bs(
                "Non-Current Assets",
                report.non_current_assets,
                "Total Non-Current Assets",
                report.total_non_current_assets,
            )
        if report.unclassified_assets:
            _append_bs(
                "Unclassified Assets",
                report.unclassified_assets,
                "Total Unclassified Assets",
                report.total_unclassified_assets,
            )
        rows.append(
            [_t("TOTAL ASSETS", bold=True), _t(""), _t(""), _n(report.total_assets, bold=True)]
        )

        _append_bs(
            "Current Liabilities",
            report.current_liabilities,
            "Total Current Liabilities",
            report.total_current_liabilities,
        )
        if report.non_current_liabilities:
            _append_bs(
                "Non-Current Liabilities",
                report.non_current_liabilities,
                "Total Non-Current Liabilities",
                report.total_non_current_liabilities,
            )
        if report.unclassified_liabilities:
            _append_bs(
                "Unclassified Liabilities",
                report.unclassified_liabilities,
                "Total Unclassified Liabilities",
                report.total_unclassified_liabilities,
            )
        rows.append(
            [
                _t("TOTAL LIABILITIES", bold=True),
                _t(""),
                _t(""),
                _n(report.total_liabilities, bold=True),
            ]
        )

        rows.append([_t("Equity", bold=True), _t(""), _t(""), _t("")])
        for item in report.equity_items:
            rows.append(
                [_t("Equity"), _t(item.account_code), _t(item.account_name), _n(item.amount)]
            )
        rows.append(
            [
                _t("Equity"),
                _t(""),
                _t("Prior FY Retained Earnings"),
                _n(report.prior_earnings_retained),
            ]
        )
        rows.append(
            [_t("Equity"), _t(""), _t("Current FY Earnings"), _n(report.current_period_earnings)]
        )
        rows.append(
            [_t("TOTAL EQUITY", bold=True), _t(""), _t(""), _n(report.total_equity, bold=True)]
        )
        rows.append(
            [
                _t("TOTAL LIABILITIES & EQUITY", bold=True),
                _t(""),
                _t(
                    "Balanced"
                    if report.is_balanced
                    else f"Imbalance: {report.imbalance_amount:.2f}"
                ),
                _n(report.total_liabilities_and_equity, bold=True),
            ]
        )
        return ExportDocument(
            title="Balance Sheet",
            subtitle=f"As of {(meta.as_of_date.isoformat() if meta.as_of_date else 'N/A')}",
            organization_line=org_line,
            generated_line=gen_line,
            filename_stem=f"relay-balance-sheet-{period_slug}",
            sheets=[
                ExportSheet(name="Balance Sheet", headers=headers, rows=rows),
                _metadata_sheet(
                    meta,
                    report.disclosures,
                    [
                        (
                            "Balance Check",
                            "Balanced"
                            if report.is_balanced
                            else f"Out of balance by {report.imbalance_amount:.2f}",
                        )
                    ],
                ),
            ],
        )

    if isinstance(report, ExtendedTrialBalanceReportOut):
        headers = [
            "Code",
            "Account Name",
            "Type",
            "Opening Dr",
            "Opening Cr",
            "Period Dr",
            "Period Cr",
            "Closing Dr",
            "Closing Cr",
        ]
        rows = [
            [
                _t(r.account_code),
                _t(r.account_name),
                _t(r.account_type.value),
                _n(r.opening_debit),
                _n(r.opening_credit),
                _n(r.period_debit),
                _n(r.period_credit),
                _n(r.closing_debit),
                _n(r.closing_credit),
            ]
            for r in report.rows
        ]
        rows.append(
            [
                _t("TOTAL", bold=True),
                _t(""),
                _t("Balanced" if report.closing_balanced else "Imbalanced", bold=True),
                _n(report.total_opening_debits, bold=True),
                _n(report.total_opening_credits, bold=True),
                _n(report.total_period_debits, bold=True),
                _n(report.total_period_credits, bold=True),
                _n(report.total_closing_debits, bold=True),
                _n(report.total_closing_credits, bold=True),
            ]
        )
        return ExportDocument(
            title="Trial Balance",
            subtitle=f"Period: {_period_label(meta)}",
            organization_line=org_line,
            generated_line=gen_line,
            filename_stem=f"relay-trial-balance-{period_slug}",
            sheets=[
                ExportSheet(name="Trial Balance", headers=headers, rows=rows),
                _metadata_sheet(meta, []),
            ],
        )

    if isinstance(report, CashFlowStatementOut):
        headers = [
            "Category",
            "Counterparty Code",
            "Counterparty Name",
            f"Cash Impact ({meta.currency})",
            "Note",
        ]
        rows = []
        for title, items, tot_label, tot_val in [
            (
                "Operating Activities",
                report.operating_activities,
                "Net Cash from Operating Activities",
                report.net_cash_from_operating,
            ),
            (
                "Investing Activities",
                report.investing_activities,
                "Net Cash from Investing Activities",
                report.net_cash_from_investing,
            ),
            (
                "Financing Activities",
                report.financing_activities,
                "Net Cash from Financing Activities",
                report.net_cash_from_financing,
            ),
            (
                "Unclassified Cash Movements",
                report.unclassified_cash_movements,
                "Net Unclassified Cash Movements",
                report.net_cash_unclassified,
            ),
        ]:
            rows.append([_t(title, bold=True), _t(""), _t(""), _t(""), _t("")])
            for item in items:
                rows.append(
                    [
                        _t(title),
                        _t(item.account_code),
                        _t(item.account_name),
                        _n(item.amount),
                        _t(item.note or ""),
                    ]
                )
            rows.append([_t(tot_label, bold=True), _t(""), _t(""), _n(tot_val, bold=True), _t("")])

        rows.append(
            [
                _t("Net Increase / (Decrease) in Cash", bold=True),
                _t(""),
                _t(""),
                _n(report.net_cash_change, bold=True),
                _t(""),
            ]
        )
        rows.append(
            [
                _t("Opening Cash & Bank Balance", bold=True),
                _t(""),
                _t(""),
                _n(report.opening_cash_balance, bold=True),
                _t(""),
            ]
        )
        rows.append(
            [
                _t("Closing Cash & Bank Balance", bold=True),
                _t(""),
                _t(""),
                _n(report.closing_cash_balance, bold=True),
                _t("Reconciles" if report.reconciles_to_cash_balance else "Check variance"),
            ]
        )
        disclosures = [*report.assumptions, *report.limitations]
        return ExportDocument(
            title="Cash Flow Statement",
            subtitle=f"Period: {_period_label(meta)}",
            organization_line=org_line,
            generated_line=gen_line,
            filename_stem=f"relay-cash-flow-{period_slug}",
            sheets=[
                ExportSheet(name="Cash Flow", headers=headers, rows=rows),
                _metadata_sheet(meta, disclosures),
            ],
        )

    if isinstance(report, GeneralLedgerReportOut):
        headers = [
            "Entry Date",
            "Journal #",
            "Account Code",
            "Account Name",
            "Source Type",
            "Memo",
            "Debit",
            "Credit",
            "Running Balance",
        ]
        rows = []
        if report.ledger.opening_balance is not None:
            rows.append(
                [
                    _t(""),
                    _t(""),
                    _t(""),
                    _t("Opening Balance", bold=True),
                    _t(""),
                    _t(""),
                    _t(""),
                    _t(""),
                    _n(report.ledger.opening_balance, bold=True),
                ]
            )
        for r in report.ledger.rows:
            rows.append(
                [
                    _d(r.entry_date),
                    _t(r.entry_number),
                    _t(r.account_code),
                    _t(r.account_name),
                    _t(r.source_type),
                    _t(r.memo),
                    _n(r.debit),
                    _n(r.credit),
                    _n(r.running_balance),
                ]
            )
        if report.closing_balance is not None:
            rows.append(
                [
                    _t(""),
                    _t(""),
                    _t(""),
                    _t("Closing Balance", bold=True),
                    _t(""),
                    _t(""),
                    _t(""),
                    _t(""),
                    _n(report.closing_balance, bold=True),
                ]
            )
        return ExportDocument(
            title="General Ledger Report",
            subtitle=f"Period: {_period_label(meta)}",
            organization_line=org_line,
            generated_line=gen_line,
            filename_stem=f"relay-general-ledger-{period_slug}",
            sheets=[
                ExportSheet(name="General Ledger", headers=headers, rows=rows),
                _metadata_sheet(meta, report.disclosures),
            ],
        )

    # GstSummaryReportOut
    assert isinstance(report, GstSummaryReportOut)
    headers = [
        "Section",
        "Docs",
        "Taxable Value",
        "CGST",
        "SGST",
        "IGST",
        "Cess",
        "Total Tax",
        "Invoice Total",
    ]
    rows = [
        [
            _t("Outward Supplies (Sales)"),
            _t(str(report.outward_supplies.document_count)),
            _n(report.outward_supplies.taxable_value),
            _n(report.outward_supplies.cgst),
            _n(report.outward_supplies.sgst),
            _n(report.outward_supplies.igst),
            _n(report.outward_supplies.cess),
            _n(report.outward_supplies.total_tax),
            _n(report.outward_supplies.invoice_value),
        ],
        [
            _t("Less: Outward Credit Notes"),
            _t(str(report.outward_credit_notes.document_count)),
            _n(report.outward_credit_notes.taxable_value),
            _n(report.outward_credit_notes.cgst),
            _n(report.outward_credit_notes.sgst),
            _n(report.outward_credit_notes.igst),
            _n(report.outward_credit_notes.cess),
            _n(report.outward_credit_notes.total_tax),
            _n(report.outward_credit_notes.invoice_value),
        ],
        [
            _t("Net Output GST Liability Summary", bold=True),
            _t(str(report.posted_sales_invoice_count), bold=True),
            _n(report.net_outward_taxable_sales, bold=True),
            _n(report.output_cgst, bold=True),
            _n(report.output_sgst, bold=True),
            _n(report.output_igst, bold=True),
            _n(report.output_cess, bold=True),
            _n(report.total_output_gst, bold=True),
            _t(""),
        ],
        [
            _t("Inward Purchase Bills"),
            _t(str(report.inward_invoice_purchases.document_count)),
            _n(report.inward_invoice_purchases.taxable_value),
            _n(report.inward_invoice_purchases.cgst),
            _n(report.inward_invoice_purchases.sgst),
            _n(report.inward_invoice_purchases.igst),
            _n(report.inward_invoice_purchases.cess),
            _n(report.inward_invoice_purchases.total_tax),
            _n(report.inward_invoice_purchases.invoice_value),
        ],
        [
            _t("Less: Inward Credit Notes"),
            _t(str(report.inward_credit_notes.document_count)),
            _n(report.inward_credit_notes.taxable_value),
            _n(report.inward_credit_notes.cgst),
            _n(report.inward_credit_notes.sgst),
            _n(report.inward_credit_notes.igst),
            _n(report.inward_credit_notes.cess),
            _n(report.inward_credit_notes.total_tax),
            _n(report.inward_credit_notes.invoice_value),
        ],
        [
            _t("Posted Business Expenses"),
            _t(str(report.posted_business_expenses.document_count)),
            _n(report.posted_business_expenses.taxable_value),
            _n(report.posted_business_expenses.cgst),
            _n(report.posted_business_expenses.sgst),
            _n(report.posted_business_expenses.igst),
            _n(report.posted_business_expenses.cess),
            _n(report.posted_business_expenses.total_tax),
            _n(report.posted_business_expenses.invoice_value),
        ],
        [
            _t("Eligible Input Tax Credit (ITC)", bold=True),
            _t(str(report.posted_purchase_invoice_count + report.posted_expense_count), bold=True),
            _n(report.net_taxable_purchases, bold=True),
            _n(report.input_cgst, bold=True),
            _n(report.input_sgst, bold=True),
            _n(report.input_igst, bold=True),
            _n(report.input_cess, bold=True),
            _n(report.eligible_itc_total, bold=True),
            _t(""),
        ],
        [
            _t("NET GST POSITION (Output - ITC)", bold=True),
            _t(""),
            _t(""),
            _n(report.net_cgst_position, bold=True),
            _n(report.net_sgst_position, bold=True),
            _n(report.net_igst_position, bold=True),
            _n(report.net_cess_position, bold=True),
            _n(report.net_gst_position, bold=True),
            _t(""),
        ],
    ]
    return ExportDocument(
        title="GST Management Summary",
        subtitle=f"Period: {_period_label(meta)} (Management Summary Only)",
        organization_line=org_line,
        generated_line=gen_line,
        filename_stem=f"relay-gst-summary-{period_slug}",
        sheets=[
            ExportSheet(name="GST Summary", headers=headers, rows=rows),
            _metadata_sheet(
                meta,
                [report.disclaimer, *report.disclosures],
                [
                    (
                        "Draft/Unposted Invoices Excluded",
                        str(report.draft_or_unposted_invoice_count),
                    ),
                    (
                        "Draft/Unposted Expenses Excluded",
                        str(report.draft_or_unposted_expense_count),
                    ),
                    (
                        "Non-Business Expenses Excluded",
                        str(report.non_business_expense_excluded_count),
                    ),
                ],
            ),
        ],
    )


def _render_csv(doc: ExportDocument) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([sanitize_spreadsheet_text(doc.title)])
    writer.writerow([sanitize_spreadsheet_text(doc.organization_line)])
    writer.writerow([sanitize_spreadsheet_text(doc.subtitle)])
    writer.writerow([sanitize_spreadsheet_text(doc.generated_line)])
    writer.writerow([])

    primary = doc.sheets[0]
    writer.writerow([sanitize_spreadsheet_text(h) for h in primary.headers])
    for row in primary.rows:
        writer.writerow([sanitize_spreadsheet_text(_format_cell_display(c)) for c in row])

    if len(doc.sheets) > 1:
        writer.writerow([])
        meta_sheet = doc.sheets[1]
        writer.writerow([sanitize_spreadsheet_text(h) for h in meta_sheet.headers])
        for row in meta_sheet.rows:
            writer.writerow([sanitize_spreadsheet_text(_format_cell_display(c)) for c in row])

    return buf.getvalue().encode("utf-8-sig")


def _col_letter(col_idx: int) -> str:
    result = ""
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def _clean_sheet_name(name: str, fallback: str) -> str:
    cleaned = re.sub(r"[\[\]:*?/\\]+", " ", name).strip()
    return (cleaned or fallback)[:31]


def _render_xlsx(doc: ExportDocument) -> bytes:
    """Build a valid multi-sheet OOXML .xlsx workbook with number formats & formula safety."""
    styles_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <numFmts count="2">
    <numFmt numFmtId="164" formatCode="#,##0.00;(#,##0.00);&quot;0.00&quot;"/>
    <numFmt numFmtId="165" formatCode="yyyy-mm-dd"/>
  </numFmts>
  <fonts count="2">
    <font><sz val="10"/><name val="Calibri"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/></font>
  </fonts>
  <fills count="3">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFEFECE6"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border><left/><right/><top style="thin"><color rgb="FFD5D0C5"/></top>
      <bottom style="thin"><color rgb="FFD5D0C5"/></bottom><diagonal/></border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="6">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
    <xf numFmtId="164" fontId="1" fillId="0" borderId="1" xfId="0" applyNumberFormat="1"/>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
  </cellXfs>
</styleSheet>"""

    sheet_entries: list[tuple[str, str]] = []
    for idx, sheet in enumerate(doc.sheets, start=1):
        sname = _clean_sheet_name(sheet.name, f"Sheet{idx}")
        col_widths = [max(len(h) + 4, 14) for h in sheet.headers]
        xml_rows: list[str] = []

        # Banner metadata rows on first sheet for standalone readability
        row_num = 1
        if idx == 1:
            for banner in (doc.title, doc.organization_line, doc.subtitle, doc.generated_line):
                safe_banner = xml_escape(sanitize_spreadsheet_text(banner))
                xml_rows.append(
                    f'<row r="{row_num}"><c r="A{row_num}" t="inlineStr" s="2">'
                    f'<is><t xml:space="preserve">{safe_banner}</t></is></c></row>'
                )
                row_num += 1
            row_num += 1  # blank spacer row

        header_cells: list[str] = []
        for c_idx, h in enumerate(sheet.headers, start=1):
            ref = f"{_col_letter(c_idx)}{row_num}"
            safe_h = xml_escape(sanitize_spreadsheet_text(h))
            header_cells.append(
                f'<c r="{ref}" t="inlineStr" s="1">'
                f'<is><t xml:space="preserve">{safe_h}</t></is></c>'
            )
        xml_rows.append(f'<row r="{row_num}">{"".join(header_cells)}</row>')
        row_num += 1

        for row in sheet.rows:
            c_xml: list[str] = []
            for c_idx, cell in enumerate(row, start=1):
                ref = f"{_col_letter(c_idx)}{row_num}"
                disp = _format_cell_display(cell)
                if c_idx - 1 < len(col_widths):
                    col_widths[c_idx - 1] = min(max(col_widths[c_idx - 1], len(disp) + 3), 48)
                if cell.kind == "number" and isinstance(cell.value, Decimal):
                    style_idx = 4 if cell.bold else 3
                    c_xml.append(f'<c r="{ref}" t="n" s="{style_idx}"><v>{cell.value:.2f}</v></c>')
                else:
                    style_idx = 2 if cell.bold else (5 if cell.kind == "date" else 0)
                    safe_txt = xml_escape(sanitize_spreadsheet_text(disp))
                    c_xml.append(
                        f'<c r="{ref}" t="inlineStr" s="{style_idx}">'
                        f'<is><t xml:space="preserve">{safe_txt}</t></is></c>'
                    )
            xml_rows.append(f'<row r="{row_num}">{"".join(c_xml)}</row>')
            row_num += 1

        cols_xml = "".join(
            f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
            for i, w in enumerate(col_widths, start=1)
        )
        ws_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<cols>{cols_xml}</cols>"
            f"<sheetData>{''.join(xml_rows)}</sheetData>"
            "</worksheet>"
        )
        sheet_entries.append((sname, ws_xml))

    sheets_decl = "".join(
        f'<sheet name="{xml_escape(sname)}" sheetId="{idx}" r:id="rId{idx}"/>'
        for idx, (sname, _) in enumerate(sheet_entries, start=1)
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheets_decl}</sheets>"
        "</workbook>"
    )
    wb_rels = "".join(
        f'<Relationship Id="rId{idx}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{idx}.xml"/>'
        for idx in range(1, len(sheet_entries) + 1)
    )
    style_rid = len(sheet_entries) + 1
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{wb_rels}"
        f'<Relationship Id="rId{style_rid}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        "</Relationships>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for idx in range(1, len(sheet_entries) + 1)
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        f"{overrides}"
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )

    out = io.BytesIO()
    with zipfile.ZipFile(out, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        for idx, (_, ws_xml) in enumerate(sheet_entries, start=1):
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", ws_xml)
    return out.getvalue()


def _pdf_escape(text: str) -> str:
    latin = text.encode("latin-1", errors="replace").decode("latin-1")
    return latin.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _pdf_wrap(text: str, width: int = 92) -> list[str]:
    clean = " ".join(text.split())
    if len(clean) <= width:
        return [clean]
    lines: list[str] = []
    words = clean.split(" ")
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word[:width]
    if current:
        lines.append(current)
    return lines or [""]


def _render_pdf(doc: ExportDocument) -> bytes:
    """Render clean multi-page A4 PDF with Helvetica/Helvetica-Bold & Page X of Y footers."""
    # Page geometry (A4 portrait 595 x 842 pt)
    lines: list[tuple[str, bool, int]] = []  # (text, bold, size)
    lines.append((doc.title, True, 14))
    lines.append((doc.organization_line, True, 10))
    lines.append((doc.subtitle, False, 10))
    lines.append((doc.generated_line, False, 8))
    lines.append(("-" * 96, False, 8))

    for sheet_idx, sheet in enumerate(doc.sheets):
        if sheet_idx > 0:
            lines.append(("", False, 8))
            lines.append((sheet.name.upper(), True, 10))
        header_line = " | ".join(sheet.headers)
        for wrapped in _pdf_wrap(header_line, width=95):
            lines.append((wrapped, True, 8))
        lines.append(("-" * 96, False, 8))
        for row in sheet.rows:
            is_bold = any(c.bold for c in row)
            formatted_parts: list[str] = []
            for cell in row:
                if cell.kind == "number" and isinstance(cell.value, Decimal):
                    formatted_parts.append(f"INR {_fmt_money(cell.value)}")
                else:
                    formatted_parts.append(_format_cell_display(cell))
            joined = " | ".join(p for p in formatted_parts if p != "")
            if not joined:
                continue
            for wrapped in _pdf_wrap(joined, width=95):
                lines.append((wrapped, is_bold, 8))

    lines_per_page = 52
    pages_content: list[list[tuple[str, bool, int]]] = [
        lines[i : i + lines_per_page] for i in range(0, len(lines), lines_per_page)
    ] or [[(doc.title, True, 12)]]

    total_pages = len(pages_content)
    content_streams: list[bytes] = []
    for page_idx, chunk in enumerate(pages_content, start=1):
        cmds: list[str] = ["BT"]
        y = 804
        for text, bold, size in chunk:
            font = "/F2" if bold else "/F1"
            cmds.append(f"{font} {size} Tf")
            cmds.append(f"1 0 0 1 42 {y} Tm ({_pdf_escape(text)}) Tj")
            y -= 14 if size <= 10 else 18
        footer = f"RELAY Financial Report  |  {doc.title}  |  Page {page_idx} of {total_pages}"
        cmds.append("/F1 8 Tf")
        cmds.append(f"1 0 0 1 42 28 Tm ({_pdf_escape(footer)}) Tj")
        cmds.append("ET")
        content_streams.append("\n".join(cmds).encode("latin-1"))

    # Object table:
    # 1: Catalog, 2: Pages, 3: Helvetica F1, 4: Helvetica-Bold F2, then pairs of (Page, Content)
    objects: list[bytes] = []
    page_obj_ids = [5 + i * 2 for i in range(total_pages)]
    kids_ref = " ".join(f"{pid} 0 R" for pid in page_obj_ids)

    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_ref}] /Count {total_pages} >>\nendobj\n".encode(
            "ascii"
        )
    )
    objects.append(
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 "
        b"/BaseFont /Helvetica /Encoding /WinAnsiEncoding >>\nendobj\n"
    )
    objects.append(
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 "
        b"/BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>\nendobj\n"
    )
    for idx, stream_bytes in enumerate(content_streams):
        page_id = 5 + idx * 2
        content_id = page_id + 1
        objects.append(
            (
                f"{page_id} 0 obj\n"
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>\n"
                "endobj\n"
            ).encode("ascii")
        )
        objects.append(
            f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )

    pdf_buf = io.BytesIO()
    pdf_buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(pdf_buf.tell())
        pdf_buf.write(obj)
    xref_start = pdf_buf.tell()
    pdf_buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    pdf_buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        pdf_buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf_buf.write(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_start}\n%%EOF\n"
        ).encode("ascii")
    )
    return pdf_buf.getvalue()


def export_report_document(
    *,
    report: ReportModel,
    export_format: ReportExportFormat,
) -> ExportPayload:
    """Serialize any Phase 8 report model to CSV, XLSX, or PDF bytes."""
    doc = _build_export_document(report)
    stem = sanitize_filename(doc.filename_stem)

    if export_format == ReportExportFormat.csv:
        return ExportPayload(
            content=_render_csv(doc),
            media_type="text/csv; charset=utf-8",
            filename=f"{stem}.csv",
        )
    if export_format == ReportExportFormat.xlsx:
        return ExportPayload(
            content=_render_xlsx(doc),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=f"{stem}.xlsx",
        )
    return ExportPayload(
        content=_render_pdf(doc),
        media_type="application/pdf",
        filename=f"{stem}.pdf",
    )
