import { Link } from "react-router";

export interface OperationalSummaryBandProps {
  activeRunsCount: number;
  waitingApprovalCount: number;
  pendingApprovalsCount: number;
  deliverablesCount: number;
  verifiedDeliverablesCount: number;
  withGapsDeliverablesCount: number;
}

/**
 * Section C — Integrated Operational Summary Ledger (`/`).
 * Grounded strictly in live derived counts across active tasks, pending
 * approvals, and reports registry with selective section tint separation.
 */
export function OperationalSummaryBand({
  activeRunsCount,
  waitingApprovalCount,
  pendingApprovalsCount,
  deliverablesCount,
  verifiedDeliverablesCount,
  withGapsDeliverablesCount,
}: OperationalSummaryBandProps) {
  return (
    <section aria-label="Operational summary" className="w-full">
      <div className="overflow-hidden rounded-[var(--radius-panel)] border border-border-default bg-surface-1 shadow-[var(--shadow-surface)]">
        <div className="grid grid-cols-1 divide-y divide-border-default md:grid-cols-3 md:divide-x md:divide-y-0">
          {/* 1. Active runs (Mist Blue domain wash) */}
          <div className="flex flex-col justify-between gap-2.5 bg-section-mist/40 px-4 py-4 sm:px-5">
            <div className="flex items-center justify-between gap-2">
              <p className="font-mono text-[10px] font-medium uppercase tracking-wide text-text-metadata whitespace-nowrap">
                Active Runs
              </p>
              <Link
                to="/tasks?status=active"
                className="shrink-0 rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-accent-sage transition-colors hover:text-accent-sage-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
              >
                Activity →
              </Link>
            </div>

            <div className="flex flex-wrap items-baseline gap-2.5">
              <span className="font-serif text-[32px] leading-none text-text-primary tabular-nums">
                {activeRunsCount}
              </span>
              <span className="text-xs text-text-secondary">
                active
                {waitingApprovalCount > 0
                  ? ` · ${waitingApprovalCount} paused`
                  : ""}
              </span>
            </div>
          </div>

          {/* 2. Pending approvals (Warm Clay domain wash) */}
          <div className="flex flex-col justify-between gap-2.5 bg-section-clay/40 px-4 py-4 sm:px-5">
            <div className="flex items-center justify-between gap-2">
              <p className="font-mono text-[10px] font-medium uppercase tracking-wide text-text-metadata whitespace-nowrap">
                Pending Approvals
              </p>
              <Link
                to="/approvals"
                className="shrink-0 rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-accent-sage transition-colors hover:text-accent-sage-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
              >
                Approvals →
              </Link>
            </div>

            <div className="flex flex-wrap items-baseline gap-2.5">
              <span className="font-serif text-[32px] leading-none text-text-primary tabular-nums">
                {pendingApprovalsCount}
              </span>
              <span
                className={`text-xs ${
                  pendingApprovalsCount > 0
                    ? "font-medium text-warning"
                    : "text-text-secondary"
                }`}
              >
                {pendingApprovalsCount === 1
                  ? "decision needed"
                  : "awaiting review"}
              </span>
            </div>
          </div>

          {/* 3. Completed deliverables (Soft Ochre domain wash) */}
          <div className="flex flex-col justify-between gap-2.5 bg-section-ochre/40 px-4 py-4 sm:px-5">
            <div className="flex items-center justify-between gap-2">
              <p className="font-mono text-[10px] font-medium uppercase tracking-wide text-text-metadata whitespace-nowrap">
                Completed Deliverables
              </p>
              <Link
                to="/reports"
                className="shrink-0 rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-accent-sage transition-colors hover:text-accent-sage-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
              >
                Reports →
              </Link>
            </div>

            <div className="flex flex-wrap items-baseline gap-2.5">
              <span className="font-serif text-[32px] leading-none text-text-primary tabular-nums">
                {deliverablesCount}
              </span>
              <span className="text-xs text-text-secondary">
                {verifiedDeliverablesCount} verified ·{" "}
                {withGapsDeliverablesCount} w/ gaps
              </span>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-default bg-surface-1 px-4 py-2 font-mono text-[10px] text-text-metadata sm:px-5">
          <span>
            Prototype counts derived directly from local mock task, approval &amp;
            report registries
          </span>
          <span>Live /api/v1 telemetry pending</span>
        </div>
      </div>
    </section>
  );
}
