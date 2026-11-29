export interface ReportsLibraryStats {
  totalDeliverables: number;
  completedVerifiedCount: number;
  completedWithGapsCount: number;
  inProgressPreviewCount: number;
  totalSourcesChecked: number;
  totalEntitiesProfiled: number;
}

export interface ReportsOverviewBandProps {
  stats: ReportsLibraryStats;
}

/**
 * Section A: Compact Editorial Library Summary using verified counts strictly from existing report & task mock data.
 * Distinguishes finalized verified reports from deliverables with gaps and seed previews linked to active running tasks.
 */
export function ReportsOverviewBand({ stats }: ReportsOverviewBandProps) {
  return (
    <section
      aria-label="Research library verified summary"
      className="rounded-[8px] border border-section-ochre-border bg-section-ochre/40 p-4 shadow-[var(--shadow-control)] sm:p-5"
    >
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-[8px] border border-section-ochre-border bg-surface-elevated p-4">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-text-metadata">
            Library Deliverables
          </span>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="font-display text-[28px] font-medium leading-none text-text-primary tabular-nums">
              {stats.totalDeliverables}
            </span>
            <span className="text-xs text-text-secondary">
              seeded reports
            </span>
          </div>
          <p className="mt-1.5 text-[11.5px] text-text-metadata">
            Complete multi-entity briefs in local registry
          </p>
        </div>

        <div className="rounded-[8px] border border-section-sage-border bg-section-sage/65 p-4">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-brand-forest">
            Fully Verified (Completed)
          </span>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="font-display text-[28px] font-medium leading-none text-success tabular-nums">
              {stats.completedVerifiedCount}
            </span>
            <span className="text-xs font-medium text-brand-forest">
              0 unverified citations
            </span>
          </div>
          <p className="mt-1.5 text-[11.5px] text-text-secondary">
            Passed verification with no active task conflicts
          </p>
        </div>

        <div className="rounded-[8px] border border-warning-border/40 bg-surface-elevated p-4">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-warning">
            Gaps &amp; In-Progress Previews
          </span>
          <div className="mt-2 flex flex-wrap items-baseline gap-2">
            <span className="font-display text-[28px] font-medium leading-none text-warning tabular-nums">
              {stats.completedWithGapsCount + stats.inProgressPreviewCount}
            </span>
            <span className="font-mono text-[10.5px] text-text-secondary">
              {stats.completedWithGapsCount} w/ gaps ·{" "}
              {stats.inProgressPreviewCount} running{" "}
              {stats.inProgressPreviewCount === 1 ? "task" : "tasks"}
            </span>
          </div>
          <p className="mt-1.5 text-[11.5px] text-text-secondary">
            Unverified claims or preview records isolated cleanly
          </p>
        </div>

        <div className="rounded-[8px] border border-border-deep bg-surface-deep p-4 text-on-deep">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-on-deep-muted">
            Evidence &amp; Entity Scope
          </span>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="font-display text-[28px] font-medium leading-none text-on-deep tabular-nums">
              {stats.totalSourcesChecked}
            </span>
            <span className="text-xs text-on-deep-muted">
              sources · {stats.totalEntitiesProfiled} entities
            </span>
          </div>
          <p className="mt-1.5 text-[11.5px] text-on-deep-muted">
            Traceable citations across audited workflows
          </p>
        </div>
      </div>
    </section>
  );
}
