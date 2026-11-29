import { Link } from "react-router";
import { StatusBadge } from "./StatusBadge";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import type { ReportSummaryItem } from "../types/reports";

export interface RecentDeliverablesPanelProps {
  items: readonly ReportSummaryItem[];
}

/**
 * Section F — Recent Deliverables (`/`).
 * Framed in Soft Ochre (#F0E3B9) presenting structured research deliverables
 * with explicit verification separation and honest RLY-104 task-state note.
 */
export function RecentDeliverablesPanel({ items }: RecentDeliverablesPanelProps) {
  return (
    <section
      aria-labelledby="recent-deliverables-heading"
      className="min-w-0 overflow-hidden rounded-[var(--radius-panel)] border border-section-ochre-border bg-section-ochre/25 shadow-[var(--shadow-surface)]"
    >
      {/* Soft Ochre Domain Header */}
      <div className="flex flex-wrap items-end justify-between gap-2 border-b border-section-ochre-border bg-section-ochre/70 px-4 py-3.5 sm:px-5">
        <div className="min-w-0">
          <p className="font-mono text-[10px] font-medium uppercase tracking-[0.12em] text-text-metadata">
            Research Briefs &amp; Audit Posture
          </p>
          <h2
            id="recent-deliverables-heading"
            className="mt-0.5 font-serif text-[21px] leading-snug tracking-[-0.01em] text-text-primary"
          >
            Recent Deliverables
          </h2>
        </div>

        <Link
          to="/reports"
          className="shrink-0 rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-accent-sage transition-colors hover:text-accent-sage-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
        >
          All reports ({items.length}) →
        </Link>
      </div>

      {/* Deliverable Briefs */}
      <div className="p-3.5 sm:p-4">
        {items.length === 0 ? (
          <div className="rounded-[var(--radius-control)] border border-section-ochre-border bg-surface-elevated p-4 text-xs text-text-secondary">
            No deliverables are recorded in the prototype registry.
          </div>
        ) : (
          <ul className="space-y-2.5">
            {items.map((report) => {
              const isVerified = report.publishStatus === "verified";
              const linkedTask = TASK_EXECUTION_MOCKS[report.taskId];
              const hasActiveLinkedTaskGap =
                Boolean(linkedTask) && linkedTask?.status !== "completed";

              return (
                <li key={report.id}>
                  <Link
                    to={`/reports/${report.id}`}
                    className={`group block rounded-[var(--radius-control)] border bg-surface-elevated p-3.5 shadow-[var(--shadow-control)] transition-[border-color,box-shadow] duration-150 hover:border-border-strong hover:shadow-[var(--shadow-surface)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none ${
                      isVerified
                        ? "border-section-ochre-border border-l-[3px] border-l-success"
                        : "border-section-ochre-border border-l-[3px] border-l-warning-border"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 font-mono text-[10px] text-text-metadata">
                        <span className="font-semibold text-text-secondary">
                          {report.taskId}
                        </span>
                        <span aria-hidden="true">·</span>
                        <span>{report.workflowName}</span>
                      </div>

                      <StatusBadge
                        tone={isVerified ? "emerald" : "amber"}
                        label={isVerified ? "Verified ✓" : "Verified w/ Gaps"}
                        showDot={false}
                        className="px-1.5 py-0 text-[10px]"
                      />
                    </div>

                    <h3 className="mt-1.5 font-serif text-[17px] leading-snug font-medium text-text-primary transition-colors group-hover:text-accent-sage">
                      {report.title}
                    </h3>

                    <div className="mt-2 flex flex-wrap items-center justify-between gap-2 font-mono text-[10px] text-text-metadata">
                      <span className="tabular-nums">
                        {report.entitiesCount} entities ·{" "}
                        {report.sourcesCheckedCount} sources ·{" "}
                        {report.completedLabel}
                      </span>
                      <span className="font-medium text-success tabular-nums">
                        {report.confidenceScoreLabel}
                      </span>
                    </div>

                    {hasActiveLinkedTaskGap && linkedTask && (
                      <p className="mt-2 rounded-[var(--radius-badge)] border border-warning-border/35 bg-section-ochre/45 px-2 py-1 font-mono text-[10px] text-warning">
                        Prototype note: linked task {report.taskId} is still{" "}
                        {linkedTask.status} ({linkedTask.stageSummary}); do not
                        treat as finished run completion.
                      </p>
                    )}
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </section>
  );
}
