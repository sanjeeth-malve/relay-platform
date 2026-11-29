import type { TaskStatusFilterId } from "../types/tasks";

export interface ActivityOverviewCounts {
  total: number;
  running: number;
  waiting: number;
  completed: number;
  failed: number;
}

export interface ActivityExecutionOverviewProps {
  counts: ActivityOverviewCounts;
  activeFilter: TaskStatusFilterId;
  onSelectFilter: (next: TaskStatusFilterId) => void;
}

interface OverviewMetricDef {
  id: Exclude<TaskStatusFilterId, "all">;
  title: string;
  countKey: keyof Omit<ActivityOverviewCounts, "total">;
  subtitle: string;
  cardClass: string;
  activeClass: string;
  countClass: string;
  tagLabel: string;
}

const OVERVIEW_TILES: readonly OverviewMetricDef[] = [
  {
    id: "active",
    title: "Running Executions",
    countKey: "running",
    subtitle: "Queued, planning, active, or verifying stages",
    cardClass:
      "border-border-deep bg-surface-deep text-on-deep hover:border-section-mist",
    activeClass:
      "border-section-mist bg-surface-deep text-on-deep ring-2 ring-brand-forest/35",
    countClass: "text-on-deep",
    tagLabel: "Active Pipeline",
  },
  {
    id: "waiting_approval",
    title: "Waiting for Approval",
    countKey: "waiting",
    subtitle: "Paused cleanly at human-in-the-loop gate",
    cardClass:
      "border-warning-border/40 bg-section-ochre/45 text-text-primary hover:border-warning-border",
    activeClass:
      "border-warning-border bg-section-ochre/85 text-text-primary ring-2 ring-warning/30",
    countClass: "text-warning",
    tagLabel: "Attention Needed",
  },
  {
    id: "completed",
    title: "Completed",
    countKey: "completed",
    subtitle: "Verified outputs ready in Reports",
    cardClass:
      "border-section-sage-border bg-section-sage/60 text-text-primary hover:border-brand-forest/50",
    activeClass:
      "border-brand-forest bg-section-sage text-text-primary ring-2 ring-brand-forest/30",
    countClass: "text-success",
    tagLabel: "Verified Output",
  },
  {
    id: "failed",
    title: "Failed & Halted",
    countKey: "failed",
    subtitle: "Terminated runs with diagnostic trace",
    cardClass:
      "border-section-clay-border bg-section-clay/50 text-text-primary hover:border-danger/55",
    activeClass:
      "border-danger bg-section-clay/90 text-text-primary ring-2 ring-danger/30",
    countClass: "text-danger",
    tagLabel: "Requires Review",
  },
];

/**
 * Execution Overview Strip (Section A) for Stage 2.3 Activity Monitoring.
 * Surfaces verified status counts directly from MY_TASKS_LIST and acts as URL-synced filter toggles.
 */
export function ActivityExecutionOverview({
  counts,
  activeFilter,
  onSelectFilter,
}: ActivityExecutionOverviewProps) {
  return (
    <section aria-label="Execution overview counts">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {OVERVIEW_TILES.map((tile) => {
          const isSelected = activeFilter === tile.id;
          const isDarkTile = tile.id === "active";
          const value = counts[tile.countKey];

          return (
            <button
              key={tile.id}
              type="button"
              aria-pressed={isSelected}
              onClick={() =>
                onSelectFilter(isSelected ? "all" : tile.id)
              }
              className={`group flex flex-col justify-between rounded-[8px] border p-4 text-left shadow-[var(--shadow-control)] transition-[border-color,background-color,box-shadow] duration-150 motion-reduce:transition-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                isSelected ? tile.activeClass : tile.cardClass
              }`}
            >
              <div className="flex w-full items-center justify-between gap-2">
                <span
                  className={`font-mono text-[10px] font-medium uppercase tracking-[0.08em] ${
                    isDarkTile ? "text-on-deep-muted" : "text-text-metadata"
                  }`}
                >
                  {tile.tagLabel}
                </span>
                {isSelected && (
                  <span
                    className={`rounded-[4px] border px-1.5 py-0.5 font-mono text-[9.5px] uppercase tracking-wider ${
                      isDarkTile
                        ? "border-border-deep bg-[#1B2E29] text-on-deep"
                        : "border-border-interactive bg-surface-elevated text-text-primary"
                    }`}
                  >
                    Filtered
                  </span>
                )}
              </div>

              <div className="mt-2.5 flex items-baseline justify-between gap-2">
                <span
                  className={`font-display text-[30px] font-medium leading-none tabular-nums ${tile.countClass}`}
                >
                  {value}
                </span>
                <span
                  className={`text-xs font-semibold ${
                    isDarkTile ? "text-on-deep" : "text-text-primary"
                  }`}
                >
                  {tile.title}
                </span>
              </div>

              <p
                className={`mt-2 text-[11.5px] leading-snug ${
                  isDarkTile ? "text-on-deep-muted" : "text-text-secondary"
                }`}
              >
                {tile.subtitle}
              </p>
            </button>
          );
        })}
      </div>
    </section>
  );
}
