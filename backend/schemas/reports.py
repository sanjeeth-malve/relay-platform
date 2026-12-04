"""Pydantic v2 schemas for Phase 8 Financial Statements, Reports & Exports."""

from __future__ import annotations

from datetime import date as date_type
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from backend.schemas.accounting import (
    AccountType,
    CurrencyCode,
    GeneralLedgerOut,
    NormalBalance,
)
from backend.schemas.shared.primitives import Money, Period, UtcDatetime


class FinancialReportType(StrEnum):
    profit_and_loss = "profit-and-loss"
    balance_sheet = "balance-sheet"
    trial_balance = "trial-balance"
    cash_flow = "cash-flow"
    general_ledger = "general-ledger"
    gst_summary = "gst-summary"


class ReportExportFormat(StrEnum):
    csv = "csv"
    xlsx = "xlsx"
    pdf = "pdf"


class ReportBasisMetadata(BaseModel):
    organization_id: UUID
    organization_name: str
    organization_gstin: str | None = None
    currency: CurrencyCode = "INR"
    period: Period | None = None
    period_status: str | None = None
    start_date: date_type | None = None
    end_date: date_type | None = None
    as_of_date: date_type | None = None
    generated_at: UtcDatetime
    posted_only: bool = True
    draft_journals_excluded_count: int = Field(default=0, ge=0)
    reconciliation_completed_count: int = Field(default=0, ge=0)


class UnclassifiedAccountDisclosure(BaseModel):
    account_id: UUID
    account_code: str
    account_name: str
    account_type: AccountType
    amount: Money
    reason: str


class StatementLineItemOut(BaseModel):
    account_id: UUID
    account_code: str
    account_name: str
    account_type: AccountType
    normal_balance: NormalBalance
    classification: str
    amount: Money
    prior_amount: Money | None = None
    variance_amount: Money | None = None
    variance_pct: str | None = None


class ProfitAndLossReportOut(BaseModel):
    metadata: ReportBasisMetadata
    comparative_enabled: bool = False
    compare_start_date: date_type | None = None
    compare_end_date: date_type | None = None
    revenue_items: list[StatementLineItemOut] = Field(default_factory=list)
    cogs_items: list[StatementLineItemOut] = Field(default_factory=list)
    operating_expense_items: list[StatementLineItemOut] = Field(default_factory=list)
    other_income_items: list[StatementLineItemOut] = Field(default_factory=list)
    other_expense_items: list[StatementLineItemOut] = Field(default_factory=list)
    unclassified_income_items: list[StatementLineItemOut] = Field(default_factory=list)
    unclassified_expense_items: list[StatementLineItemOut] = Field(default_factory=list)
    total_operating_revenue: Money
    total_cogs: Money
    gross_profit: Money
    total_operating_expenses: Money
    operating_profit: Money
    total_other_income: Money
    total_other_expenses: Money
    total_unclassified_income: Money
    total_unclassified_expenses: Money
    total_income: Money
    total_expenses: Money
    net_profit: Money
    prior_total_income: Money | None = None
    prior_total_expenses: Money | None = None
    prior_net_profit: Money | None = None
    net_profit_variance: Money | None = None
    unclassified_accounts: list[UnclassifiedAccountDisclosure] = Field(default_factory=list)
    disclosures: list[str] = Field(default_factory=list)


class BalanceSheetReportOut(BaseModel):
    metadata: ReportBasisMetadata
    current_assets: list[StatementLineItemOut] = Field(default_factory=list)
    non_current_assets: list[StatementLineItemOut] = Field(default_factory=list)
    unclassified_assets: list[StatementLineItemOut] = Field(default_factory=list)
    total_current_assets: Money
    total_non_current_assets: Money
    total_unclassified_assets: Money
    total_assets: Money
    current_liabilities: list[StatementLineItemOut] = Field(default_factory=list)
    non_current_liabilities: list[StatementLineItemOut] = Field(default_factory=list)
    unclassified_liabilities: list[StatementLineItemOut] = Field(default_factory=list)
    total_current_liabilities: Money
    total_non_current_liabilities: Money
    total_unclassified_liabilities: Money
    total_liabilities: Money
    equity_items: list[StatementLineItemOut] = Field(default_factory=list)
    prior_earnings_retained: Money
    current_period_earnings: Money
    total_equity: Money
    total_liabilities_and_equity: Money
    is_balanced: bool
    imbalance_amount: Money
    unclassified_accounts: list[UnclassifiedAccountDisclosure] = Field(default_factory=list)
    disclosures: list[str] = Field(default_factory=list)


class ExtendedTrialBalanceRowOut(BaseModel):
    account_id: UUID
    account_code: str
    account_name: str
    account_type: AccountType
    normal_balance: NormalBalance
    currency: CurrencyCode
    opening_debit: Money
    opening_credit: Money
    period_debit: Money
    period_credit: Money
    closing_debit: Money
    closing_credit: Money


class ExtendedTrialBalanceReportOut(BaseModel):
    metadata: ReportBasisMetadata
    rows: list[ExtendedTrialBalanceRowOut] = Field(default_factory=list)
    total_opening_debits: Money
    total_opening_credits: Money
    total_period_debits: Money
    total_period_credits: Money
    total_closing_debits: Money
    total_closing_credits: Money
    opening_balanced: bool
    period_balanced: bool
    closing_balanced: bool
    closing_imbalance_amount: Money


class CashFlowItemOut(BaseModel):
    account_id: UUID
    account_code: str
    account_name: str
    account_type: AccountType
    category: str
    amount: Money
    note: str | None = None


class CashFlowStatementOut(BaseModel):
    metadata: ReportBasisMetadata
    method: str = "direct_cash_journal_attribution"
    cash_account_codes: list[str] = Field(default_factory=list)
    operating_activities: list[CashFlowItemOut] = Field(default_factory=list)
    investing_activities: list[CashFlowItemOut] = Field(default_factory=list)
    financing_activities: list[CashFlowItemOut] = Field(default_factory=list)
    unclassified_cash_movements: list[CashFlowItemOut] = Field(default_factory=list)
    net_cash_from_operating: Money
    net_cash_from_investing: Money
    net_cash_from_financing: Money
    net_cash_unclassified: Money
    net_cash_change: Money
    opening_cash_balance: Money
    closing_cash_balance: Money
    ledger_closing_cash_balance: Money
    reconciles_to_cash_balance: bool
    internal_cash_transfers_excluded: Money
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class GeneralLedgerReportOut(BaseModel):
    metadata: ReportBasisMetadata
    ledger: GeneralLedgerOut
    closing_balance: Money | None = None
    truncated_for_limit: bool = False
    disclosures: list[str] = Field(default_factory=list)


class GstPartySummaryOut(BaseModel):
    document_count: int = Field(default=0, ge=0)
    taxable_value: Money
    cgst: Money
    sgst: Money
    igst: Money
    cess: Money
    total_tax: Money
    invoice_value: Money


class GstSummaryReportOut(BaseModel):
    metadata: ReportBasisMetadata
    outward_supplies: GstPartySummaryOut
    outward_credit_notes: GstPartySummaryOut
    net_outward_taxable_sales: Money
    output_cgst: Money
    output_sgst: Money
    output_igst: Money
    output_cess: Money
    total_output_gst: Money
    inward_invoice_purchases: GstPartySummaryOut
    inward_credit_notes: GstPartySummaryOut
    posted_business_expenses: GstPartySummaryOut
    net_taxable_purchases: Money
    input_cgst: Money
    input_sgst: Money
    input_igst: Money
    input_cess: Money
    eligible_itc_total: Money
    reverse_charge_purchase_taxable: Money
    reverse_charge_purchase_tax: Money
    net_cgst_position: Money
    net_sgst_position: Money
    net_igst_position: Money
    net_cess_position: Money
    net_gst_position: Money
    posted_sales_invoice_count: int = Field(default=0, ge=0)
    posted_purchase_invoice_count: int = Field(default=0, ge=0)
    posted_expense_count: int = Field(default=0, ge=0)
    draft_or_unposted_invoice_count: int = Field(default=0, ge=0)
    draft_or_unposted_expense_count: int = Field(default=0, ge=0)
    non_business_expense_excluded_count: int = Field(default=0, ge=0)
    disclaimer: str
    disclosures: list[str] = Field(default_factory=list)
