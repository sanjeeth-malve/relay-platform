import { Link } from "react-router";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import type { TaskListItem } from "../types/tasks";
import { StatusBadge } from "./StatusBadge";

export interface ActivityExecutionHistoryProps {
  tasks: readonly TaskListItem[];
  hasActiveFilters: boolean;
  onResetFilters: () => void;
}

function getHistorySummaryNote(task: TaskListItem): string {
  const exec = TASK_EXECUTION_MOCKS[task.id];
  if (!exec) return task.stageSummary;

  if (task.status === "failed" || task.status === "cancelled") {
    const failedNode =
      exec.nodes.find((n) => n.role === "worker" && n.status === "failed") ??
      exec.nodes.find((n) => n.status === "failed");
    return failedNode?.activitySummary ?? task.stageSummary;
  }

  const verificationNode = exec.nodes.find((n) => n.id === "verification");
  return verificationNode?.activitySummary ?? task.stageSummary;
}

/**
 * Execution History Section (Section D) for Stage 2.3 Activity Monitoring.
 * Surfaces completed and failed historical executions without repeating active stream items.
 * Presents valid Report links ONLY when task.status === "completed" and reportPath exists.
 */
export function ActivityExecutionHistory({
  tasks,
  hasActiveFilters,
  onResetFilters,
}: ActivityExecutionHistoryProps) {
  return (
    <section
      aria-label="Completed and failed execution history"
      className="rounded-[8px] border border-border-default bg-surface-1 p-4 shadow-[var(--shadow-control)] sm:p-6"
    >
      <div className="flex flex-col justify-between gap-2 border-b border-border-default pb-4 sm:flex-row sm:items-end">
        <div className="space-y-1">
          <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
            Execution History · Completed &amp; Terminated Runs
          </span>
          <h2 className="font-display text-[21px] font-medium leading-tight tracking-[-0.015em] text-text-primary sm:text-[23px]">
            Previous Execution Outcomes
          </h2>
        </div>

        <span className="font-mono text-[11px] text-text-metadata tabular-nums">
          {tasks.length} historical {tasks.length === 1 ? "run" : "runs"}
        </span>
      </div>

      {tasks.length === 0 ? (
        <div className="mt-4 rounded-[8px] border border-border-default bg-surface-elevated p-6 text-center">
          <p className="font-display text-base font-medium text-text-primary">
            No historical runs match the active filters
          </p>
          {hasActiveFilters && (
            <button
              type="button"
              onClick={onResetFilters}
              className="mt-3 inline-flex h-8 items-center rounded-[6px] border border-border-interactive bg-surface-1 px-3 font-mono text-[11px] font-medium text-text-primary hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Reset filters
            </button>
          )}
        </div>
      ) : (
        <div className="mt-4">
          {/* Desktop Editorial History Table (>= 1024px) */}
          <div className="hidden overflow-hidden rounded-[8px] border border-border-default bg-surface-elevated lg:block">
            <div className="overflow-x-auto">
              <table className="w-full min-w-[760px] border-collapse text-left">
                <thead>
                  <tr className="border-b border-border-default bg-surface-1 font-mono text-[10px] uppercase tracking-[0.07em] text-text-metadata">
                    <th scope="col" className="px-4 py-3 font-medium">
                      Task ID
                    </th>
                    <th scope="col" className="px-3.5 py-3 font-medium">
                      Task &amp; Outcome Summary
                    </th>
                    <th scope="col" className="px-3.5 py-3 font-medium">
                      Workflow
                    </th>
                    <th scope="col" className="px-3.5 py-3 font-medium">
                      Status &amp; Stage
                    </th>
                    <th scope="col" className="px-3.5 py-3 font-medium">
                      Timing
                    </th>
                    <th
                      scope="col"
                      className="px-4 py-3 text-right font-medium"
                    >
                      Actions
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-default/80 text-xs">
                  {tasks.map((task) => {
                    const exec = TASK_EXECUTION_MOCKS[task.id];
                    const canOpenReport =
                      task.status === "completed" && Boolean(task.reportPath);
                    const outcomeNote = getHistorySummaryNote(task);

                    return (
                      <tr
                        key={task.id}
                        className="transition-colors hover:bg-surface-1/80"
                      >
                        <td className="px-4 py-3.5 align-top font-mono whitespace-nowrap">
                          <Link
                            to={task.taskPath}
                            className="font-semibold text-brand-forest underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                          >
                            {task.id}
                          </Link>
                        </td>

                        <td className="px-3.5 py-3.5 align-top">
                          <Link
                            to={task.taskPath}
                            className="font-semibold text-text-primary hover:text-brand-forest hover:underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                          >
                            {task.title}
                          </Link>
                          <p className="mt-1 max-w-md text-[11.5px] leading-relaxed text-text-secondary">
                            {outcomeNote}
                          </p>
                        </td>

                        <td className="px-3.5 py-3.5 align-top font-mono text-[11px] text-text-secondary">
                          {task.workflowName}
                        </td>

                        <td className="px-3.5 py-3.5 align-top">
                          <div className="flex flex-col items-start gap-1">
                            <StatusBadge status={task.status} />
                            <span className="font-mono text-[10px] text-text-metadata">
                              {task.stageSummary} ({task.progress}%)
                            </span>
                          </div>
                        </td>

                        <td className="px-3.5 py-3.5 align-top font-mono text-[10.5px] text-text-metadata whitespace-nowrap tabular-nums">
                          <div>{task.timestampLabel}</div>
                          {exec?.elapsedLabel && (
                            <div className="mt-0.5">
                              Elapsed {exec.elapsedLabel}
                            </div>
                          )}
                        </td>

                        <td className="px-4 py-3.5 text-right align-top whitespace-nowrap">
                          <div className="inline-flex items-center justify-end gap-1.5">
                            {canOpenReport && (
                              <Link
                                to={task.reportPath!}
                                className="inline-flex h-7 items-center rounded-[4px] border border-section-sage-border bg-section-sage/65 px-2.5 font-mono text-[10.5px] font-medium text-brand-forest transition-colors hover:bg-section-sage focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                              >
                                View Report
                              </Link>
                            )}
                            <Link
                              to={task.taskPath}
                              className="inline-flex h-7 items-center rounded-[4px] border border-border-interactive bg-surface-1 px-2.5 font-mono text-[10.5px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                            >
                              Inspect →
                            </Link>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Tablet & Mobile History Cards (< 1024px) */}
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:hidden">
            {tasks.map((task) => {
              const exec = TASK_EXECUTION_MOCKS[task.id];
              const canOpenReport =
                task.status === "completed" && Boolean(task.reportPath);
              const outcomeNote = getHistorySummaryNote(task);

              return (
                <article
                  key={task.id}
                  className="flex flex-col justify-between rounded-[8px] border border-border-default bg-surface-elevated p-4 shadow-[var(--shadow-control)]"
                >
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <Link
                        to={task.taskPath}
                        className="font-mono text-xs font-semibold text-brand-forest hover:underline"
                      >
                        {task.id}
                      </Link>
                      <StatusBadge status={task.status} />
                    </div>

                    <h3 className="mt-2 text-[14px] font-semibold leading-snug text-text-primary">
                      <Link to={task.taskPath} className="hover:text-brand-forest">
                        {task.title}
                      </Link>
                    </h3>

                    <p className="mt-1 font-mono text-[10.5px] text-text-metadata">
                      {task.workflowName} · {task.stageSummary} ({task.progress}%)
                    </p>

                    <p className="mt-2 text-xs leading-relaxed text-text-secondary">
                      {outcomeNote}
                    </p>
                  </div>

                  <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 border-t border-border-default/80 pt-3">
                    <span className="font-mono text-[10px] text-text-metadata">
                      {task.timestampLabel}
                      {exec?.elapsedLabel ? ` · ${exec.elapsedLabel}` : ""}
                    </span>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {canOpenReport && (
                        <Link
                          to={task.reportPath!}
                          className="inline-flex h-8 items-center rounded-[6px] border border-section-sage-border bg-section-sage/65 px-2.5 font-mono text-[11px] font-medium text-brand-forest hover:bg-section-sage"
                        >
                          View Report
                        </Link>
                      )}
                      <Link
                        to={task.taskPath}
                        className="inline-flex h-8 items-center rounded-[6px] border border-border-interactive bg-surface-1 px-3 font-mono text-[11px] font-medium text-text-primary hover:bg-surface-hover"
                      >
                        Inspect →
                      </Link>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
