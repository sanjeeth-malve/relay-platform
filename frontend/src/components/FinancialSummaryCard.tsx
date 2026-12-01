import { Link } from "react-router";
import type { FinancialCardMetric } from "../types/shell";
import { MoneyAmount } from "./MoneyAmount";

export interface FinancialSummaryCardProps {
  metric: FinancialCardMetric;
  className?: string;
}

const ACCENT_STRIPE_CLASS: Record<FinancialCardMetric["tone"], string> = {
  neutral: "border-t-2 border-t-border-strong",
  positive: "border-t-2 border-t-success",
  negative: "border-t-2 border-t-danger",
  forest: "border-t-2 border-t-brand-forest",
};

/**
 * Tactile editorial KPI card presenting an INR monetary headline using tabular
 * numerals, ledger account hint, and plain-English explanation.
 */
export function FinancialSummaryCard({
  metric,
  className = "",
}: FinancialSummaryCardProps) {
  return (
    <article
      className={`flex min-w-0 flex-col justify-between gap-3 rounded-[var(--radius-panel)] border border-border-default bg-surface-elevated p-4 shadow-[var(--shadow-surface)] ${ACCENT_STRIPE_CLASS[metric.tone]} ${className}`.trim()}
    >
      <div className="min-w-0 space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-xs font-semibold tracking-[0.01em] text-text-secondary">
            {metric.label}
          </h3>
          <span className="rounded-[var(--radius-badge)] border border-border-default bg-surface-1 px-1.5 py-0.5 font-mono text-[10px] text-text-metadata">
            {metric.accountCodeLabel}
          </span>
        </div>

        <div className="pt-0.5">
          <MoneyAmount
            amount={metric.amountInr}
            tone={metric.tone}
            variant="mono"
            className="text-[22px] font-semibold leading-tight sm:text-[24px]"
          />
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 border-t border-border-default/80 pt-2.5 text-xs">
        <p className="min-w-0 truncate text-text-secondary">
          {metric.supportingDetail}
        </p>
        <Link
          to={metric.targetPath}
          className="shrink-0 font-mono text-[11px] font-medium text-brand-forest hover:underline focus-visible:rounded-[3px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
        >
          View →
        </Link>
      </div>
    </article>
  );
}
