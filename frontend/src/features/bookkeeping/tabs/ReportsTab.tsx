import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ErrorBanner } from "../../../components/ErrorBanner";
import { Badge, Button, Card, EmptyState, Spinner } from "../../../components/ui";
import { useUserProfile } from "../../../hooks/useUserProfile";
import {
  describeError,
  downloadFinancialReport,
  getBalanceSheetReport,
  getCashFlowReport,
  getExtendedTrialBalanceReport,
  getGeneralLedgerReport,
  getGstSummaryReport,
  getProfitAndLossReport,
  listAccounts,
} from "../../../lib/api";
import type {
  FinancialReportType,
  ReportBasisMetadata,
  ReportExportFormat,
  StatementLineItemOut,
} from "../../../types/api";
import { formatInr } from "../../../utils/inr";
import { getPeriodDateBounds } from "../../../utils/periodUtils";

export interface ReportsTabProps {
  organizationId?: string;
  selectedPeriodCode: string;
  isMockMode: boolean;
}

const REPORT_TYPES: { id: FinancialReportType; label: string }[] = [
  { id: "profit-and-loss", label: "Profit & Loss" },
  { id: "balance-sheet", label: "Balance Sheet" },
  { id: "trial-balance", label: "Trial Balance" },
  { id: "cash-flow", label: "Cash Flow" },
  { id: "general-ledger", label: "General Ledger" },
  { id: "gst-summary", label: "GST Summary" },
];

function triggerBlobDownload(blob: Blob, filename: string) {
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function MetadataBadges({ metadata }: { metadata: ReportBasisMetadata }) {
  const draftExcluded = metadata.draft_journals_excluded_count ?? 0;
  const reconCompleted = metadata.reconciliation_completed_count ?? 0;
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <Badge tone="success" label="Posted Entries Only" />
      {metadata.period && (
        <Badge
          tone={metadata.period_status === "closed" ? "neutral" : "info"}
          label={`Period ${metadata.period} (${metadata.period_status ?? "open"})`}
        />
      )}
      {draftExcluded > 0 && (
        <Badge tone="warning" label={`Drafts Excluded: ${draftExcluded}`} />
      )}
      <Badge
        tone={reconCompleted > 0 ? "success" : "neutral"}
        label={`Reconciled Sessions: ${reconCompleted}`}
      />
      <span className="font-mono text-[11px] text-text-muted">
        {metadata.organization_name}
        {metadata.organization_gstin ? ` · GSTIN ${metadata.organization_gstin}` : ""}
      </span>
    </div>
  );
}

export function ReportsTab({
  organizationId,
  selectedPeriodCode,
  isMockMode,
}: ReportsTabProps) {
  const { preferences } = useUserProfile();
  const preferredExportFmt = preferences.default_report_export_format;
  const periodBounds = getPeriodDateBounds(selectedPeriodCode);
  const [reportType, setReportType] = useState<FinancialReportType>("profit-and-loss");
  const [useCustomDates, setUseCustomDates] = useState(false);
  const [startDate, setStartDate] = useState(periodBounds.startDate);
  const [endDate, setEndDate] = useState(periodBounds.endDate);
  const [customDatesDirty, setCustomDatesDirty] = useState(false);

  useEffect(() => {
    if (!customDatesDirty) {
      setStartDate(periodBounds.startDate);
      setEndDate(periodBounds.endDate);
    }
  }, [customDatesDirty, periodBounds.endDate, periodBounds.startDate]);
  const [asOfDate, setAsOfDate] = useState("");
  const [comparePriorPeriod, setComparePriorPeriod] = useState(true);
  const [includeZeroBalance, setIncludeZeroBalance] = useState(false);
  const [glAccountId, setGlAccountId] = useState("");
  const [downloadingFmt, setDownloadingFmt] = useState<ReportExportFormat | null>(null);
  const [downloadError, setDownloadError] = useState<unknown>(null);

  const periodFilter = !useCustomDates ? selectedPeriodCode || undefined : undefined;
  const startFilter = useCustomDates && startDate ? startDate : undefined;
  const endFilter = useCustomDates && endDate ? endDate : undefined;
  const asOfFilter = useCustomDates && asOfDate ? asOfDate : undefined;

  const accountsQuery = useQuery({
    queryKey: ["bookkeeping", "accounts", "for-reports", organizationId],
    queryFn: () => listAccounts({ active_only: false }, { organizationId }),
    enabled: !isMockMode,
  });

  const pnlQuery = useQuery({
    queryKey: [
      "bookkeeping",
      "reports",
      "profit-and-loss",
      periodFilter,
      startFilter,
      endFilter,
      comparePriorPeriod,
      organizationId,
    ],
    queryFn: () =>
      getProfitAndLossReport(
        {
          period: periodFilter,
          start_date: startFilter,
          end_date: endFilter,
          compare_prior_period: comparePriorPeriod,
        },
        { organizationId },
      ),
    enabled: !isMockMode && reportType === "profit-and-loss",
  });

  const bsQuery = useQuery({
    queryKey: [
      "bookkeeping",
      "reports",
      "balance-sheet",
      periodFilter,
      asOfFilter,
      organizationId,
    ],
    queryFn: () =>
      getBalanceSheetReport(
        { period: asOfFilter ? undefined : periodFilter, as_of_date: asOfFilter },
        { organizationId },
      ),
    enabled: !isMockMode && reportType === "balance-sheet",
  });

  const tbQuery = useQuery({
    queryKey: [
      "bookkeeping",
      "reports",
      "trial-balance",
      periodFilter,
      startFilter,
      endFilter,
      includeZeroBalance,
      organizationId,
    ],
    queryFn: () =>
      getExtendedTrialBalanceReport(
        {
          period: periodFilter,
          start_date: startFilter,
          end_date: endFilter,
          include_zero_balance: includeZeroBalance,
        },
        { organizationId },
      ),
    enabled: !isMockMode && reportType === "trial-balance",
  });

  const cfQuery = useQuery({
    queryKey: [
      "bookkeeping",
      "reports",
      "cash-flow",
      periodFilter,
      startFilter,
      endFilter,
      organizationId,
    ],
    queryFn: () =>
      getCashFlowReport(
        {
          period: periodFilter,
          start_date: startFilter,
          end_date: endFilter,
        },
        { organizationId },
      ),
    enabled: !isMockMode && reportType === "cash-flow",
  });

  const glQuery = useQuery({
    queryKey: [
      "bookkeeping",
      "reports",
      "general-ledger",
      periodFilter,
      startFilter,
      endFilter,
      glAccountId,
      organizationId,
    ],
    queryFn: () =>
      getGeneralLedgerReport(
        {
          period: periodFilter,
          start_date: startFilter,
          end_date: endFilter,
          account_id: glAccountId || undefined,
          limit: 200,
        },
        { organizationId },
      ),
    enabled: !isMockMode && reportType === "general-ledger",
  });

  const gstQuery = useQuery({
    queryKey: [
      "bookkeeping",
      "reports",
      "gst-summary",
      periodFilter,
      startFilter,
      endFilter,
      organizationId,
    ],
    queryFn: () =>
      getGstSummaryReport(
        {
          period: periodFilter,
          start_date: startFilter,
          end_date: endFilter,
        },
        { organizationId },
      ),
    enabled: !isMockMode && reportType === "gst-summary",
  });

  const activeQuery =
    reportType === "profit-and-loss"
      ? pnlQuery
      : reportType === "balance-sheet"
        ? bsQuery
        : reportType === "trial-balance"
          ? tbQuery
          : reportType === "cash-flow"
            ? cfQuery
            : reportType === "general-ledger"
              ? glQuery
              : gstQuery;

  const handleExport = async (fmt: ReportExportFormat) => {
    setDownloadError(null);
    setDownloadingFmt(fmt);
    try {
      const file = await downloadFinancialReport(
        reportType,
        fmt,
        {
          period: reportType === "balance-sheet" && asOfFilter ? undefined : periodFilter,
          start_date: reportType !== "balance-sheet" ? startFilter : undefined,
          end_date: reportType !== "balance-sheet" ? endFilter : undefined,
          as_of_date: reportType === "balance-sheet" ? asOfFilter : undefined,
          compare_prior_period:
            reportType === "profit-and-loss" ? comparePriorPeriod : undefined,
          include_zero_balance:
            reportType === "trial-balance" ? includeZeroBalance : undefined,
          account_id:
            reportType === "general-ledger" && glAccountId ? glAccountId : undefined,
        },
        { organizationId },
      );
      triggerBlobDownload(file.blob, file.filename);
    } catch (err) {
      setDownloadError(err);
    } finally {
      setDownloadingFmt(null);
    }
  };

  const drillDownToAccount = (accountId: string) => {
    setGlAccountId(accountId);
    setReportType("general-ledger");
  };

  const renderStatementRows = (
    items: StatementLineItemOut[] = [],
    showComparative = false,
  ) => {
    if (items.length === 0) {
      return (
        <tr>
          <td
            colSpan={showComparative ? 5 : 2}
            className="py-2 text-xs text-text-muted italic"
          >
            No posted entries in this section.
          </td>
        </tr>
      );
    }
    return items.map((item) => (
      <tr
        key={item.account_id}
        className="border-t border-border-default/60 hover:bg-surface-2/60"
      >
        <td className="py-1.5 pr-3">
          <button
            type="button"
            onClick={() => drillDownToAccount(item.account_id)}
            className="text-left text-xs text-accent-primary hover:underline"
            title="Inspect entries in General Ledger"
          >
            <span className="font-mono text-text-muted mr-2">{item.account_code}</span>
            {item.account_name}
          </button>
        </td>
        <td className="py-1.5 text-right font-mono text-xs text-text-primary">
          {formatInr(item.amount)}
        </td>
        {showComparative && (
          <>
            <td className="py-1.5 text-right font-mono text-xs text-text-muted">
              {formatInr(item.prior_amount ?? "0.00")}
            </td>
            <td className="py-1.5 text-right font-mono text-xs text-text-primary">
              {formatInr(item.variance_amount ?? "0.00")}
            </td>
            <td className="py-1.5 text-right font-mono text-xs text-text-muted">
              {item.variance_pct ? `${item.variance_pct}%` : "—"}
            </td>
          </>
        )}
      </tr>
    ));
  };

  const pnlData = pnlQuery.data;
  const pnlComp = Boolean(pnlData?.comparative_enabled);
  const pnlUnclassifiedIncome = pnlData?.unclassified_income_items ?? [];
  const pnlUnclassifiedExpense = pnlData?.unclassified_expense_items ?? [];
  const pnlDisclosures = pnlData?.disclosures ?? [];

  const bsData = bsQuery.data;
  const bsDisclosures = bsData?.disclosures ?? [];

  const tbData = tbQuery.data;
  const tbRows = tbData?.rows ?? [];

  const cfData = cfQuery.data;
  const glData = glQuery.data;
  const glRows = glData?.ledger.rows ?? [];
  const gstData = gstQuery.data;

  return (
    <div className="space-y-4">
      <Card
        title="Financial Statements & Statutory-Ready Exports"
        subtitle="Authoritative statements computed strictly from posted ledger entries and posted GST documents."
        action={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="secondary"
              disabled={isMockMode || activeQuery.isFetching}
              onClick={() => void activeQuery.refetch()}
            >
              {activeQuery.isFetching ? "Refreshing..." : "Refresh"}
            </Button>
            {(["csv", "xlsx", "pdf"] as ReportExportFormat[]).map((fmt) => (
              <Button
                key={fmt}
                size="sm"
                variant={fmt === preferredExportFmt ? "primary" : "secondary"}
                title={
                  fmt === preferredExportFmt
                    ? "Default report export format from your Profile settings"
                    : undefined
                }
                disabled={isMockMode || downloadingFmt !== null}
                onClick={() => void handleExport(fmt)}
              >
                {downloadingFmt === fmt
                  ? `Exporting ${fmt.toUpperCase()}...`
                  : `Export ${fmt.toUpperCase()}`}
              </Button>
            ))}
          </div>
        }
      >
        <div className="flex flex-wrap gap-2 pb-4 border-b border-border-default">
          {REPORT_TYPES.map((rt) => (
            <Button
              key={rt.id}
              size="sm"
              variant={reportType === rt.id ? "primary" : "secondary"}
              onClick={() => setReportType(rt.id)}
            >
              {rt.label}
            </Button>
          ))}
        </div>

        <div className="mt-4 flex flex-wrap items-end gap-4 text-xs">
          <label className="flex items-center gap-2 text-text-secondary">
            <input
              type="checkbox"
              checked={useCustomDates}
              onChange={(e) => setUseCustomDates(e.target.checked)}
            />
            <span>Use custom date filter</span>
          </label>

          {useCustomDates && reportType === "balance-sheet" && (
            <label className="flex flex-col gap-1">
              <span className="text-text-muted">As of Date</span>
              <input
                type="date"
                aria-label="Balance sheet as of date"
                value={asOfDate}
                onChange={(e) => setAsOfDate(e.target.value)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono text-xs"
              />
            </label>
          )}

          {useCustomDates && reportType !== "balance-sheet" && (
            <>
              <label className="flex flex-col gap-1">
                <span className="text-text-muted">Start Date</span>
                <input
                  type="date"
                  aria-label="Report start date"
                  value={startDate}
                  onChange={(e) => {
                    setCustomDatesDirty(true);
                    setStartDate(e.target.value);
                  }}
                  className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono text-xs"
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-text-muted">End Date</span>
                <input
                  type="date"
                  aria-label="Report end date"
                  value={endDate}
                  onChange={(e) => {
                    setCustomDatesDirty(true);
                    setEndDate(e.target.value);
                  }}
                  className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono text-xs"
                />
              </label>
            </>
          )}

          {reportType === "profit-and-loss" && (
            <label className="flex items-center gap-2 text-text-secondary">
              <input
                type="checkbox"
                checked={comparePriorPeriod}
                onChange={(e) => setComparePriorPeriod(e.target.checked)}
              />
              <span>Compare Prior Period</span>
            </label>
          )}

          {reportType === "trial-balance" && (
            <label className="flex items-center gap-2 text-text-secondary">
              <input
                type="checkbox"
                checked={includeZeroBalance}
                onChange={(e) => setIncludeZeroBalance(e.target.checked)}
              />
              <span>Include Zero-Balance Accounts</span>
            </label>
          )}

          {reportType === "general-ledger" && (
            <label className="flex flex-col gap-1">
              <span className="text-text-muted">Account Filter</span>
              <select
                aria-label="General Ledger account filter"
                value={glAccountId}
                onChange={(e) => setGlAccountId(e.target.value)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 text-xs"
              >
                <option value="">All Accounts</option>
                {(accountsQuery.data ?? []).map((acc) => (
                  <option key={acc.id} value={acc.id}>
                    {acc.code} · {acc.name}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      </Card>

      {downloadError !== null && (
        <ErrorBanner title="Export Download Failed" {...describeError(downloadError)} />
      )}

      {isMockMode && (
        <EmptyState
          title="Financial Reports Require Live Backend"
          description="Turn off VITE_USE_MOCKS to generate real financial statements and CSV/XLSX/PDF exports from persisted PostgreSQL records."
        />
      )}

      {!isMockMode && activeQuery.isLoading && (
        <Card>
          <div className="flex items-center gap-3 py-8 justify-center text-sm text-text-muted">
            <Spinner />
            <span>Computing authoritative ledger report...</span>
          </div>
        </Card>
      )}

      {!isMockMode && activeQuery.error && (
        <ErrorBanner
          title="Failed to Generate Report"
          {...describeError(activeQuery.error)}
        />
      )}

      {/* 1. PROFIT & LOSS */}
      {!isMockMode && reportType === "profit-and-loss" && pnlData && (
        <Card
          title="Profit & Loss Statement"
          subtitle={`Range: ${pnlData.metadata.start_date} to ${pnlData.metadata.end_date}${pnlComp && pnlData.compare_start_date ? ` · Prior: ${pnlData.compare_start_date} to ${pnlData.compare_end_date}` : ""}`}
        >
          <div className="space-y-4">
            <MetadataBadges metadata={pnlData.metadata} />
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-border-default text-[11px] uppercase text-text-muted">
                    <th className="py-2">Account</th>
                    <th className="py-2 text-right">Current (INR)</th>
                    {pnlComp && (
                      <>
                        <th className="py-2 text-right">Prior (INR)</th>
                        <th className="py-2 text-right">Variance (INR)</th>
                        <th className="py-2 text-right">Var %</th>
                      </>
                    )}
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td
                      colSpan={pnlComp ? 5 : 2}
                      className="pt-3 pb-1 text-xs font-semibold text-text-primary"
                    >
                      Operating Revenue
                    </td>
                  </tr>
                  {renderStatementRows(pnlData.revenue_items, pnlComp)}
                  <tr className="border-t border-border-default bg-surface-2/40 font-semibold text-xs">
                    <td className="py-1.5">Total Operating Revenue</td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(pnlData.total_operating_revenue)}
                    </td>
                    {pnlComp && <td colSpan={3} />}
                  </tr>

                  <tr>
                    <td
                      colSpan={pnlComp ? 5 : 2}
                      className="pt-3 pb-1 text-xs font-semibold text-text-primary"
                    >
                      Cost of Goods Sold (COGS)
                    </td>
                  </tr>
                  {renderStatementRows(pnlData.cogs_items, pnlComp)}
                  <tr className="border-t border-border-default bg-surface-2/40 font-semibold text-xs">
                    <td className="py-1.5">Gross Profit</td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(pnlData.gross_profit)}
                    </td>
                    {pnlComp && <td colSpan={3} />}
                  </tr>

                  <tr>
                    <td
                      colSpan={pnlComp ? 5 : 2}
                      className="pt-3 pb-1 text-xs font-semibold text-text-primary"
                    >
                      Operating Expenses
                    </td>
                  </tr>
                  {renderStatementRows(pnlData.operating_expense_items, pnlComp)}
                  {(pnlData.other_income_items ?? []).length > 0 && (
                    <>
                      <tr>
                        <td
                          colSpan={pnlComp ? 5 : 2}
                          className="pt-3 pb-1 text-xs font-semibold text-text-primary"
                        >
                          Other Income
                        </td>
                      </tr>
                      {renderStatementRows(pnlData.other_income_items, pnlComp)}
                    </>
                  )}
                  {(pnlData.other_expense_items ?? []).length > 0 && (
                    <>
                      <tr>
                        <td
                          colSpan={pnlComp ? 5 : 2}
                          className="pt-3 pb-1 text-xs font-semibold text-text-primary"
                        >
                          Other Expenses
                        </td>
                      </tr>
                      {renderStatementRows(pnlData.other_expense_items, pnlComp)}
                    </>
                  )}
                  {(pnlUnclassifiedIncome.length > 0 ||
                    pnlUnclassifiedExpense.length > 0) && (
                    <>
                      <tr>
                        <td
                          colSpan={pnlComp ? 5 : 2}
                          className="pt-3 pb-1 text-xs font-semibold text-amber-700"
                        >
                          Unclassified Income / Expenses
                        </td>
                      </tr>
                      {renderStatementRows(
                        [...pnlUnclassifiedIncome, ...pnlUnclassifiedExpense],
                        pnlComp,
                      )}
                    </>
                  )}

                  <tr className="border-t-2 border-border-strong bg-surface-2 font-bold text-sm">
                    <td className="py-2">Net Profit / (Loss)</td>
                    <td className="py-2 text-right font-mono">
                      {formatInr(pnlData.net_profit)}
                    </td>
                    {pnlComp && (
                      <>
                        <td className="py-2 text-right font-mono">
                          {formatInr(pnlData.prior_net_profit ?? "0.00")}
                        </td>
                        <td className="py-2 text-right font-mono">
                          {formatInr(pnlData.net_profit_variance ?? "0.00")}
                        </td>
                        <td />
                      </>
                    )}
                  </tr>
                </tbody>
              </table>
            </div>
            {pnlDisclosures.length > 0 && (
              <ul className="list-disc pl-5 text-xs text-text-muted space-y-1">
                {pnlDisclosures.map((d) => (
                  <li key={d}>{d}</li>
                ))}
              </ul>
            )}
          </div>
        </Card>
      )}

      {/* 2. BALANCE SHEET */}
      {!isMockMode && reportType === "balance-sheet" && bsData && (
        <Card
          title="Balance Sheet"
          subtitle={`Cumulative financial position as of ${bsData.metadata.as_of_date}`}
          action={
            <Badge
              tone={bsData.is_balanced ? "success" : "danger"}
              label={
                bsData.is_balanced
                  ? "Balanced (Assets = L + E)"
                  : `Out of Balance: ${formatInr(bsData.imbalance_amount)}`
              }
            />
          }
        >
          <div className="space-y-4">
            <MetadataBadges metadata={bsData.metadata} />
            {!bsData.is_balanced && (
              <ErrorBanner
                tone="danger"
                title="Balance Sheet Out of Balance"
                message={`Assets differ from Liabilities + Equity by ${formatInr(bsData.imbalance_amount)}. Inspect unposted/corrupted ledger postings immediately.`}
              />
            )}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div className="min-w-0">
                <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-text-muted">
                  Assets
                </h4>
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[320px] border-collapse text-left">
                    <tbody>
                      <tr>
                        <td
                          colSpan={2}
                          className="pb-1 text-xs font-semibold text-text-primary"
                        >
                          Current Assets
                        </td>
                      </tr>
                      {renderStatementRows(bsData.current_assets)}
                      {(bsData.unclassified_assets ?? []).length > 0 && (
                        <>
                          <tr>
                            <td
                              colSpan={2}
                              className="pt-3 pb-1 text-xs font-semibold text-amber-700"
                            >
                              Unclassified Assets (COA classification pending)
                            </td>
                          </tr>
                          {renderStatementRows(bsData.unclassified_assets)}
                        </>
                      )}
                      <tr className="border-t-2 border-border-strong bg-surface-2 font-bold text-sm">
                        <td className="py-2">Total Assets</td>
                        <td className="py-2 text-right font-mono">
                          {formatInr(bsData.total_assets)}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="min-w-0">
                <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-text-muted">
                  Liabilities & Equity
                </h4>
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[320px] border-collapse text-left">
                    <tbody>
                      <tr>
                        <td
                          colSpan={2}
                          className="pb-1 text-xs font-semibold text-text-primary"
                        >
                          Current Liabilities
                        </td>
                      </tr>
                      {renderStatementRows(bsData.current_liabilities)}
                      {(bsData.unclassified_liabilities ?? []).length > 0 && (
                        <>
                          <tr>
                            <td
                              colSpan={2}
                              className="pt-3 pb-1 text-xs font-semibold text-amber-700"
                            >
                              Unclassified Liabilities
                            </td>
                          </tr>
                          {renderStatementRows(bsData.unclassified_liabilities)}
                        </>
                      )}
                      <tr className="border-t border-border-default bg-surface-2/40 font-semibold text-xs">
                        <td className="py-1.5">Total Liabilities</td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(bsData.total_liabilities)}
                        </td>
                      </tr>
                      <tr>
                        <td
                          colSpan={2}
                          className="pt-3 pb-1 text-xs font-semibold text-text-primary"
                        >
                          Equity & Retained Earnings
                        </td>
                      </tr>
                      {renderStatementRows(bsData.equity_items)}
                      <tr className="border-t border-border-default/60 text-xs">
                        <td className="py-1.5 text-text-secondary">
                          Prior FY Retained Earnings
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(bsData.prior_earnings_retained)}
                        </td>
                      </tr>
                      <tr className="border-t border-border-default/60 text-xs">
                        <td className="py-1.5 text-text-secondary">
                          Current FY Earnings
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(bsData.current_period_earnings)}
                        </td>
                      </tr>
                      <tr className="border-t border-border-default bg-surface-2/40 font-semibold text-xs">
                        <td className="py-1.5">Total Equity</td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(bsData.total_equity)}
                        </td>
                      </tr>
                      <tr className="border-t-2 border-border-strong bg-surface-2 font-bold text-sm">
                        <td className="py-2">Total Liabilities & Equity</td>
                        <td className="py-2 text-right font-mono">
                          {formatInr(bsData.total_liabilities_and_equity)}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
            {bsDisclosures.length > 0 && (
              <ul className="list-disc pl-5 text-xs text-text-muted space-y-1">
                {bsDisclosures.map((d) => (
                  <li key={d}>{d}</li>
                ))}
              </ul>
            )}
          </div>
        </Card>
      )}

      {/* 3. EXTENDED TRIAL BALANCE */}
      {!isMockMode && reportType === "trial-balance" && tbData && (
        <Card
          title="Extended Trial Balance"
          subtitle={`Opening as of prior cutoff · Period activity ${tbData.metadata.start_date} to ${tbData.metadata.end_date}`}
          action={
            <Badge
              tone={tbData.closing_balanced ? "success" : "danger"}
              label={
                tbData.closing_balanced
                  ? "Debits = Credits"
                  : `Imbalance: ${formatInr(tbData.closing_imbalance_amount)}`
              }
            />
          }
        >
          <div className="space-y-4">
            <MetadataBadges metadata={tbData.metadata} />
            {tbRows.length === 0 ? (
              <EmptyState
                title="No Trial Balance Activity"
                description="No posted ledger balances exist for the selected range."
              />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-xs">
                  <thead>
                    <tr className="border-b border-border-default text-[11px] uppercase text-text-muted">
                      <th className="py-2">Account</th>
                      <th className="py-2">Type</th>
                      <th className="py-2 text-right">Opening Dr</th>
                      <th className="py-2 text-right">Opening Cr</th>
                      <th className="py-2 text-right">Period Dr</th>
                      <th className="py-2 text-right">Period Cr</th>
                      <th className="py-2 text-right">Closing Dr</th>
                      <th className="py-2 text-right">Closing Cr</th>
                    </tr>
                  </thead>
                  <tbody>
                    {tbRows.map((r) => (
                      <tr
                        key={r.account_id}
                        className="border-t border-border-default/60 hover:bg-surface-2/60"
                      >
                        <td className="py-1.5">
                          <button
                            type="button"
                            onClick={() => drillDownToAccount(r.account_id)}
                            className="text-left text-accent-primary hover:underline"
                          >
                            <span className="font-mono text-text-muted mr-2">
                              {r.account_code}
                            </span>
                            {r.account_name}
                          </button>
                        </td>
                        <td className="py-1.5 capitalize text-text-muted">
                          {r.account_type}
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(r.opening_debit)}
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(r.opening_credit)}
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(r.period_debit)}
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(r.period_credit)}
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(r.closing_debit)}
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(r.closing_credit)}
                        </td>
                      </tr>
                    ))}
                    <tr className="border-t-2 border-border-strong bg-surface-2 font-bold">
                      <td colSpan={2} className="py-2">
                        Totals
                      </td>
                      <td className="py-2 text-right font-mono">
                        {formatInr(tbData.total_opening_debits)}
                      </td>
                      <td className="py-2 text-right font-mono">
                        {formatInr(tbData.total_opening_credits)}
                      </td>
                      <td className="py-2 text-right font-mono">
                        {formatInr(tbData.total_period_debits)}
                      </td>
                      <td className="py-2 text-right font-mono">
                        {formatInr(tbData.total_period_credits)}
                      </td>
                      <td className="py-2 text-right font-mono">
                        {formatInr(tbData.total_closing_debits)}
                      </td>
                      <td className="py-2 text-right font-mono">
                        {formatInr(tbData.total_closing_credits)}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </Card>
      )}

      {/* 4. CASH FLOW STATEMENT */}
      {!isMockMode && reportType === "cash-flow" && cfData && (
        <Card
          title="Cash Flow Statement"
          subtitle={`Direct Cash/Bank Attribution · ${cfData.metadata.start_date} to ${cfData.metadata.end_date}`}
          action={
            <Badge
              tone={cfData.reconciles_to_cash_balance ? "success" : "danger"}
              label={
                cfData.reconciles_to_cash_balance
                  ? "Reconciles to Cash/Bank GL"
                  : "Cash Variance Detected"
              }
            />
          }
        >
          <div className="space-y-4">
            <MetadataBadges metadata={cfData.metadata} />
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
              <div className="rounded border border-border-default p-3">
                <div className="text-text-muted">Opening Cash & Bank</div>
                <div className="font-mono text-base font-semibold mt-1">
                  {formatInr(cfData.opening_cash_balance)}
                </div>
              </div>
              <div className="rounded border border-border-default p-3">
                <div className="text-text-muted">Net Cash Change</div>
                <div className="font-mono text-base font-semibold mt-1">
                  {formatInr(cfData.net_cash_change)}
                </div>
              </div>
              <div className="rounded border border-border-default p-3">
                <div className="text-text-muted">Closing Cash & Bank</div>
                <div className="font-mono text-base font-semibold mt-1">
                  {formatInr(cfData.closing_cash_balance)}
                </div>
              </div>
            </div>

            {[
              {
                label: "Operating Activities",
                items: cfData.operating_activities ?? [],
                total: cfData.net_cash_from_operating,
              },
              {
                label: "Investing Activities",
                items: cfData.investing_activities ?? [],
                total: cfData.net_cash_from_investing,
              },
              {
                label: "Financing Activities",
                items: cfData.financing_activities ?? [],
                total: cfData.net_cash_from_financing,
              },
              {
                label: "Unclassified Cash Movements",
                items: cfData.unclassified_cash_movements ?? [],
                total: cfData.net_cash_unclassified,
              },
            ].map((section) => (
              <div key={section.label} className="border-t border-border-default pt-3">
                <div className="flex justify-between text-xs font-semibold mb-1.5">
                  <span>{section.label}</span>
                  <span className="font-mono">{formatInr(section.total)}</span>
                </div>
                {section.items.length === 0 ? (
                  <p className="text-xs text-text-muted italic">
                    No cash movements in this category.
                  </p>
                ) : (
                  <ul className="space-y-1 text-xs">
                    {section.items.map((item) => (
                      <li
                        key={item.account_id}
                        className="flex items-center justify-between text-text-secondary"
                      >
                        <button
                          type="button"
                          onClick={() => drillDownToAccount(item.account_id)}
                          className="text-left text-accent-primary hover:underline"
                        >
                          <span className="font-mono text-text-muted mr-2">
                            {item.account_code}
                          </span>
                          {item.account_name}
                        </button>
                        <span className="font-mono">{formatInr(item.amount)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ))}

            <div className="rounded border border-border-default bg-surface-2/40 p-3 text-xs space-y-1">
              <div className="font-semibold text-text-primary">
                Assumptions & Scope Limitations
              </div>
              <ul className="list-disc pl-5 text-text-muted space-y-0.5">
                {(cfData.assumptions ?? []).map((a) => (
                  <li key={a}>{a}</li>
                ))}
                {(cfData.limitations ?? []).map((lim) => (
                  <li key={lim}>{lim}</li>
                ))}
              </ul>
            </div>
          </div>
        </Card>
      )}

      {/* 5. GENERAL LEDGER REPORT */}
      {!isMockMode && reportType === "general-ledger" && glData && (
        <Card
          title="General Ledger Report"
          subtitle={`Total matching lines: ${glData.ledger.total}`}
          action={
            glData.ledger.opening_balance !== null &&
            glData.ledger.opening_balance !== undefined ? (
              <Badge
                tone="info"
                label={`Opening: ${formatInr(glData.ledger.opening_balance)} · Closing: ${formatInr(glData.closing_balance ?? "0.00")}`}
              />
            ) : undefined
          }
        >
          <div className="space-y-4">
            <MetadataBadges metadata={glData.metadata} />
            {glRows.length === 0 ? (
              <EmptyState
                title="No General Ledger Entries"
                description="No posted ledger lines match the selected account or date filter."
              />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-xs">
                  <thead>
                    <tr className="border-b border-border-default text-[11px] uppercase text-text-muted">
                      <th className="py-2">Date</th>
                      <th className="py-2">Journal #</th>
                      <th className="py-2">Account</th>
                      <th className="py-2">Memo</th>
                      <th className="py-2 text-right">Debit</th>
                      <th className="py-2 text-right">Credit</th>
                      <th className="py-2 text-right">Running Bal</th>
                    </tr>
                  </thead>
                  <tbody>
                    {glRows.map((r) => (
                      <tr key={r.line_id} className="border-t border-border-default/60">
                        <td className="py-1.5 font-mono">{r.entry_date}</td>
                        <td className="py-1.5 font-mono">{r.entry_number}</td>
                        <td className="py-1.5">
                          <span className="font-mono text-text-muted mr-1.5">
                            {r.account_code}
                          </span>
                          {r.account_name}
                        </td>
                        <td className="py-1.5 max-w-[260px] truncate" title={r.memo}>
                          {r.memo}
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(r.debit)}
                        </td>
                        <td className="py-1.5 text-right font-mono">
                          {formatInr(r.credit)}
                        </td>
                        <td className="py-1.5 text-right font-mono font-semibold">
                          {formatInr(r.running_balance)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </Card>
      )}

      {/* 6. GST MANAGEMENT SUMMARY */}
      {!isMockMode && reportType === "gst-summary" && gstData && (
        <Card
          title="GST Management Summary"
          subtitle={`Range: ${gstData.metadata.start_date} to ${gstData.metadata.end_date}`}
          action={<Badge tone="warning" label="Management Summary Only" />}
        >
          <div className="space-y-4">
            <MetadataBadges metadata={gstData.metadata} />
            <ErrorBanner
              tone="warning"
              title="Non-Statutory Disclaimer"
              message={gstData.disclaimer}
            />
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-border-default text-[11px] uppercase text-text-muted">
                    <th className="py-2">GST Component Summary</th>
                    <th className="py-2 text-right">Taxable</th>
                    <th className="py-2 text-right">CGST</th>
                    <th className="py-2 text-right">SGST</th>
                    <th className="py-2 text-right">IGST</th>
                    <th className="py-2 text-right">Cess</th>
                    <th className="py-2 text-right">Total Tax</th>
                  </tr>
                </thead>
                <tbody>
                  <tr className="border-t border-border-default/60">
                    <td className="py-1.5 font-medium">
                      Net Outward Supplies ({gstData.posted_sales_invoice_count ?? 0}{" "}
                      docs)
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.net_outward_taxable_sales)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.output_cgst)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.output_sgst)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.output_igst)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.output_cess)}
                    </td>
                    <td className="py-1.5 text-right font-mono font-semibold">
                      {formatInr(gstData.total_output_gst)}
                    </td>
                  </tr>
                  <tr className="border-t border-border-default/60">
                    <td className="py-1.5 font-medium">
                      Eligible Input Tax Credit (
                      {gstData.posted_purchase_invoice_count ?? 0} bills +{" "}
                      {gstData.posted_expense_count ?? 0} expenses)
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.net_taxable_purchases)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.input_cgst)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.input_sgst)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.input_igst)}
                    </td>
                    <td className="py-1.5 text-right font-mono">
                      {formatInr(gstData.input_cess)}
                    </td>
                    <td className="py-1.5 text-right font-mono font-semibold">
                      {formatInr(gstData.eligible_itc_total)}
                    </td>
                  </tr>
                  <tr className="border-t-2 border-border-strong bg-surface-2 font-bold text-sm">
                    <td className="py-2" colSpan={2}>
                      Net GST Position (Output - Eligible ITC)
                    </td>
                    <td className="py-2 text-right font-mono">
                      {formatInr(gstData.net_cgst_position)}
                    </td>
                    <td className="py-2 text-right font-mono">
                      {formatInr(gstData.net_sgst_position)}
                    </td>
                    <td className="py-2 text-right font-mono">
                      {formatInr(gstData.net_igst_position)}
                    </td>
                    <td className="py-2 text-right font-mono">
                      {formatInr(gstData.net_cess_position)}
                    </td>
                    <td className="py-2 text-right font-mono">
                      {formatInr(gstData.net_gst_position)}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            {(gstData.disclosures ?? []).length > 0 && (
              <ul className="list-disc pl-5 text-xs text-text-muted space-y-1">
                {(gstData.disclosures ?? []).map((d) => (
                  <li key={d}>{d}</li>
                ))}
              </ul>
            )}
          </div>
        </Card>
      )}
    </div>
  );
}
