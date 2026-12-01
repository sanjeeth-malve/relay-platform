/**
 * Stage 1 application shell & Overview fixture contracts.
 *
 * Aligns money/period/business primitives with `docs/DATA_CONTRACTS.md`
 * (INR strings for Decimal amounts, `"YYYY-MM"` periods, Indian state codes)
 * without inventing backend REST endpoints.
 */

export type AccountingPeriodId = "2026-11" | "2026-10" | "2026-09" | "2026-08";

export interface AccountingPeriodOption {
  id: AccountingPeriodId;
  label: string;
  shortLabel: string;
  fiscalQuarterLabel: string;
}

export interface BusinessDemoProfile {
  organizationName: string;
  legalTypeLabel: string;
  gstin: string;
  stateCode: string;
  stateName: string;
  filingFrequencyLabel: string;
  isDemoFixture: true;
}

export type MonthlyCloseStepState =
  | "completed"
  | "in_progress"
  | "waiting_review"
  | "pending";

export interface MonthlyCloseStep {
  id: string;
  label: string;
  detail: string;
  state: MonthlyCloseStepState;
}

export interface FinancialCardMetric {
  id: "revenue" | "expenses" | "net_profit" | "bank_balance";
  label: string;
  accountCodeLabel: string;
  /** Decimal string matching Postgres numeric(14,2), e.g., "1482500.00". */
  amountInr: string;
  supportingDetail: string;
  tone: "neutral" | "positive" | "negative" | "forest";
  targetPath: string;
}

export interface OverviewAttentionItem {
  id: string;
  kindLabel: string;
  title: string;
  explanation: string;
  amountInr?: string;
  severity: "warning" | "danger" | "info";
  actionLabel: string;
  targetPath: string;
}

export interface OverviewActivityEvent {
  id: string;
  timestampLabel: string;
  categoryLabel: string;
  description: string;
  status: "completed" | "waiting_approval" | "running" | "verifying";
}

export interface MonthlyCloseDemoSnapshot {
  periodId: AccountingPeriodId;
  periodDisplayName: string;
  hasData: boolean;
  closeStatus: "waiting_approval" | "completed" | "queued";
  closeStatusLabel: string;
  closeSummary: string;
  lastUpdatedLabel: string;
  documentsProcessedCount: number;
  documentsPendingCount: number;
  pendingReviewCount: number;
  steps: readonly MonthlyCloseStep[];
  metrics: readonly FinancialCardMetric[];
  attentionItems: readonly OverviewAttentionItem[];
  recentActivity: readonly OverviewActivityEvent[];
}
