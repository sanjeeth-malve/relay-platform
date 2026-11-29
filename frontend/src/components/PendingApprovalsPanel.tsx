import { Link } from "react-router";
import { StatusBadge } from "./StatusBadge";
import type { ApprovalRecord } from "../types/approvals";

export interface PendingApprovalsPanelProps {
  items: readonly ApprovalRecord[];
}

/**
 * Section E — Needs Your Attention (`/`).
 * Framed in Warm Clay (#EBD7C8) to surface pending human-in-the-loop
 * governance gates cleanly without false inline approve/reject actions.
 */
export function PendingApprovalsPanel({ items }: PendingApprovalsPanelProps) {
  return (
    <section
      aria-labelledby="needs-attention-heading"
      className="min-w-0 overflow-hidden rounded-[var(--radius-panel)] border border-section-clay-border bg-section-clay/35 shadow-[var(--shadow-surface)]"
    >
      {/* Warm Clay Domain Header */}
      <div className="flex flex-wrap items-end justify-between gap-2 border-b border-section-clay-border bg-section-clay/75 px-4 py-3.5 sm:px-5">
        <div className="min-w-0">
          <p className="font-mono text-[10px] font-medium uppercase tracking-[0.12em] text-text-metadata">
            Human Governance
          </p>
          <div className="mt-0.5 flex flex-wrap items-center gap-2">
            <h2
              id="needs-attention-heading"
              className="font-serif text-[21px] leading-snug tracking-[-0.01em] text-text-primary"
            >
              Needs Your Attention
            </h2>
            <StatusBadge
              tone={items.length > 0 ? "amber" : "neutral"}
              label={`${items.length} pending`}
              showDot={false}
              className="px-1.5 py-0 text-[10px]"
            />
          </div>
        </div>

        <Link
          to="/approvals"
          className="shrink-0 rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-accent-sage transition-colors hover:text-accent-sage-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
        >
          Review queue →
        </Link>
      </div>

      {/* Pending Decision Cards */}
      <div className="p-3.5 sm:p-4">
        {items.length === 0 ? (
          <div className="rounded-[var(--radius-control)] border border-section-clay-border bg-surface-elevated p-4 text-xs text-text-secondary">
            No pending human-in-the-loop approvals require your decision.
          </div>
        ) : (
          <ul className="space-y-3">
            {items.map((item) => (
              <li
                key={item.id}
                className="rounded-[var(--radius-control)] border border-section-clay-border border-l-[3px] border-l-warning bg-surface-elevated p-4 shadow-[var(--shadow-control)]"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                    <span className="font-semibold text-text-primary">
                      {item.id}
                    </span>
                    <span aria-hidden="true" className="text-text-metadata">
                      ·
                    </span>
                    <span className="text-text-secondary">{item.taskId}</span>
                    <StatusBadge
                      tone="amber"
                      label="Pending"
                      showDot
                      className="ml-1 px-1.5 py-0 text-[10px]"
                    />
                  </div>

                  <span className="font-mono text-[10px] text-text-metadata tabular-nums whitespace-nowrap">
                    {item.submittedAtLabel}
                  </span>
                </div>

                <h3 className="mt-2 text-[13px] font-semibold leading-snug text-text-primary">
                  {item.requestedAction}
                </h3>

                <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-text-secondary">
                  {item.reason}
                </p>

                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-border-default pt-2.5">
                  <div className="min-w-0 font-mono text-[10px] text-text-metadata">
                    <span className="truncate block text-text-secondary">
                      {item.requestingWorker}
                    </span>
                    <span>
                      {item.riskSummary} · {item.proposedScope}
                    </span>
                  </div>

                  <Link
                    to="/approvals"
                    className="shrink-0 rounded-[var(--radius-badge)] border border-border-interactive bg-surface-1 px-2.5 py-1 font-mono text-[11px] font-medium text-accent-sage transition-colors hover:border-accent-sage hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
                  >
                    Open in queue →
                  </Link>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
