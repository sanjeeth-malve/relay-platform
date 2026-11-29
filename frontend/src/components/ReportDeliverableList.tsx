import { Link } from "react-router";
import type { EnrichedReportEntry } from "../utils/reportIntegrity";
import { StatusBadge } from "./StatusBadge";

export interface ReportDeliverableListProps {
  entries: readonly EnrichedReportEntry[];
  hasActiveFilters: boolean;
  filterLabel: string;
  onResetFilters: () => void;
}

/**
 * Editorial Research Deliverable Cards (Section C) inside Warm Chalk + Soft Ochre studio framing.
 * Distinguishes clean verified deliverables, verified-with-gaps deliverables, and seed previews
 * linked to active running tasks without misrepresenting completion.
 */
export function ReportDeliverableList({
  entries,
  hasActiveFilters,
  filterLabel,
  onResetFilters,
}: ReportDeliverableListProps) {
  if (entries.length === 0) {
    return (
      <section
        aria-label="Research deliverables collection"
        className="rounded-[8px] border border-section-ochre-border bg-section-ochre/25 p-8 text-center shadow-[var(--shadow-control)]"
      >
        <p className="font-display text-lg font-medium text-text-primary">
          No research deliverables match the active filters
        </p>
        <p className="mx-auto mt-1.5 max-w-md text-xs text-text-secondary">
          No seeded reports match{" "}
          <span className="font-mono font-medium text-text-primary">
            {filterLabel}
          </span>
          . Reset filters to browse all completed and preview deliverables.
        </p>
        {hasActiveFilters && (
          <button
            type="button"
            onClick={onResetFilters}
            className="mt-4 inline-flex h-8 items-center rounded-[6px] border border-border-interactive bg-surface-elevated px-3 font-mono text-[11px] font-medium text-text-primary hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Reset library filters
          </button>
        )}
      </section>
    );
  }

  return (
    <section
      aria-label="Research deliverables collection"
      className="space-y-4 rounded-[8px] border border-section-ochre-border bg-section-ochre/30 p-4 shadow-[var(--shadow-surface)] sm:p-6"
    >
      <div className="flex flex-col justify-between gap-2 border-b border-section-ochre-border pb-4 sm:flex-row sm:items-end">
        <div className="space-y-1">
          <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
            Research Intelligence Library
          </span>
          <h2 className="font-display text-[22px] font-medium leading-tight tracking-[-0.015em] text-text-primary sm:text-[25px]">
            Audited Deliverables &amp; Source Dossiers
          </h2>
        </div>

        <span className="font-mono text-[11px] text-text-secondary tabular-nums">
          {entries.length} {entries.length === 1 ? "deliverable" : "deliverables"}{" "}
          shown
        </span>
      </div>

      <div className="space-y-4">
        {entries.map((entry) => {
          const { summary, detail } = entry;
          const isVerifiedClean =
            summary.publishStatus === "verified" && !entry.isLinkedTaskRunning;

          return (
            <article
              key={summary.id}
              className={`rounded-[8px] border bg-surface-elevated p-5 shadow-[var(--shadow-surface)] transition-colors ${
                entry.isLinkedTaskRunning
                  ? "border-info/45 border-l-[4px] border-l-info"
                  : isVerifiedClean
                    ? "border-section-sage-border border-l-[4px] border-l-brand-forest"
                    : "border-warning-border/50 border-l-[4px] border-l-warning"
              }`}
            >
              {/* Top Rail: IDs, Task Link, Audit Status */}
              <div className="flex flex-col justify-between gap-3 lg:flex-row lg:items-start">
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      to={`/reports/${summary.id}`}
                      className="rounded-[4px] border border-brand-forest/30 bg-section-ochre/65 px-2 py-0.5 font-mono text-[11.5px] font-semibold text-brand-forest hover:bg-section-ochre focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                    >
                      {summary.id}
                    </Link>

                    {entry.isLinkedTaskRunning ? (
                      <StatusBadge
                        tone="info"
                        label="Seed Preview · Task Running"
                        showDot
                      />
                    ) : isVerifiedClean ? (
                      <StatusBadge
                        tone="emerald"
                        label="Verified"
                        showDot={false}
                      />
                    ) : (
                      <StatusBadge
                        tone="amber"
                        label="Verified w/ Gaps"
                        showDot
                      />
                    )}

                    <span className="font-mono text-[11px] text-text-secondary">
                      {summary.workflowName}
                    </span>

                    <span className="text-border-strong/50">·</span>

                    <span className="font-mono text-[10.5px] text-text-metadata">
                      Task {summary.taskId}
                    </span>
                  </div>

                  {/* Editorial Deliverable Title */}
                  <h3 className="font-display text-[21px] font-medium leading-snug text-text-primary">
                    <Link
                      to={`/reports/${summary.id}`}
                      className="underline-offset-4 hover:text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                    >
                      {summary.title}
                    </Link>
                  </h3>

                  {/* Honest Baseline Excerpt from ReportDetailRecord */}
                  {detail?.executiveSummaryFacts && (
                    <p className="max-w-3xl text-[13px] leading-relaxed text-text-secondary">
                      {detail.executiveSummaryFacts}
                    </p>
                  )}

                  {/* Honest Task-Running Integrity Callout when originating task is still active */}
                  {entry.isLinkedTaskRunning && (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-info/35 bg-section-mist/60 px-3 py-2 text-xs text-text-primary">
                      <span>
                        Originating task{" "}
                        <strong className="font-mono">{summary.taskId}</strong>{" "}
                        is still{" "}
                        <strong className="font-mono text-info">
                          {entry.linkedTaskStatus}
                        </strong>
                        {entry.linkedTaskStage
                          ? ` (${entry.linkedTaskStage})`
                          : ""}
                        . Shown as a pre-completion prototype fixture, not a
                        finalized execution output.
                      </span>
                      <Link
                        to={`/tasks/${summary.taskId}`}
                        className="rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-info underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
                      >
                        Monitor Task →
                      </Link>
                    </div>
                  )}

                  {/* Profiled Entities Strip (grounded in REPORT_DETAILS_MOCK) */}
                  {entry.entityNames.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 pt-1">
                      <span className="font-mono text-[10px] uppercase tracking-[0.07em] text-text-metadata">
                        Entities:
                      </span>
                      {entry.entityNames.map((entityName) => (
                        <span
                          key={entityName}
                          className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 text-[11px] font-medium text-text-primary"
                        >
                          {entityName}
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                {/* Right Metadata & Primary Navigation Actions */}
                <div className="flex shrink-0 flex-col justify-between gap-3 border-t border-border-default/80 pt-3 lg:w-64 lg:items-end lg:border-t-0 lg:pt-0">
                  <div className="space-y-1 lg:text-right">
                    <div className="font-mono text-[10.5px] text-text-metadata">
                      {entry.isLinkedTaskRunning
                        ? `Seeded Preview · ${summary.completedLabel}`
                        : summary.completedLabel}
                    </div>
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[11px] text-text-primary tabular-nums lg:justify-end">
                      <span>{summary.entitiesCount} entities</span>
                      <span>·</span>
                      <span>{summary.sourcesCheckedCount} sources</span>
                    </div>
                    {typeof entry.verifiedCitationsCount === "number" && (
                      <div className="font-mono text-[10.5px] tabular-nums">
                        <span className="text-success">
                          {entry.verifiedCitationsCount} verified citations
                        </span>
                        {typeof entry.unverifiedGapsCount === "number" && (
                          <span
                            className={
                              entry.unverifiedGapsCount > 0
                                ? "text-warning"
                                : "text-text-metadata"
                            }
                          >
                            {" "}
                            · {entry.unverifiedGapsCount} unverified
                          </span>
                        )}
                      </div>
                    )}
                    <div className="font-mono text-[10.5px] text-text-secondary tabular-nums">
                      Coverage score:{" "}
                      <span className="font-semibold text-brand-forest">
                        {summary.confidenceScoreLabel}
                      </span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 lg:justify-end">
                    {entry.canLinkTaskExecution && (
                      <Link
                        to={`/tasks/${summary.taskId}`}
                        className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-3 font-mono text-[11px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:h-8"
                      >
                        Inspect Task {summary.taskId}
                      </Link>
                    )}

                    <Link
                      to={`/reports/${summary.id}`}
                      className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-brand-forest bg-brand-forest px-3.5 font-mono text-[11px] font-medium text-on-deep transition-colors hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:h-8"
                    >
                      Open Report →
                    </Link>
                  </div>
                </div>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
