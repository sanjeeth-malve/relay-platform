import { Link } from "react-router";
import { APPROVALS_INITIAL_MOCK } from "../data/approvalsMock";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import type { TaskListItem } from "../types/tasks";
import { StatusBadge } from "./StatusBadge";

export interface ActivityAttentionPanelProps {
  attentionTasks: readonly TaskListItem[];
}

function getAttentionContext(task: TaskListItem): {
  headline: string;
  detail: string;
} {
  const exec = TASK_EXECUTION_MOCKS[task.id];

  if (task.status === "waiting_approval" || task.status === "waiting_input") {
    const linkedApproval = APPROVALS_INITIAL_MOCK.find(
      (apr) => apr.taskId === task.id && apr.status === "pending",
    );
    return {
      headline:
        exec?.approvalPrompt?.title ??
        linkedApproval?.requestedAction ??
        "Human Authorization Required",
      detail:
        exec?.approvalPrompt?.summary ??
        linkedApproval?.reason ??
        "Execution is paused cleanly pending decision in Approvals.",
    };
  }

  const failedNode =
    exec?.nodes.find((node) => node.role === "worker" && node.status === "failed") ??
    exec?.nodes.find((node) => node.status === "failed");

  return {
    headline: `Halted at ${task.activeWorkerLabel}`,
    detail:
      failedNode?.activitySummary ??
      "Subtask terminated before verification. Inspect execution graph and logs for error details.",
  };
}

/**
 * Attention Required Section (Section C) for Stage 2.3 Activity Monitoring.
 * Surfaces blocked/approval-waiting and failed executions with direct navigation to Approvals and Task Execution.
 * Deliberately excludes fake approve/retry action buttons.
 */
export function ActivityAttentionPanel({
  attentionTasks,
}: ActivityAttentionPanelProps) {
  if (attentionTasks.length === 0) {
    return null;
  }

  return (
    <section
      aria-label="Executions requiring human attention"
      className="rounded-[8px] border border-section-clay-border bg-section-clay/35 p-4 shadow-[var(--shadow-control)] sm:p-5"
    >
      <div className="flex flex-col justify-between gap-2 border-b border-section-clay-border/80 pb-3 sm:flex-row sm:items-center">
        <div className="space-y-0.5">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-warning">
            Intervention &amp; Failure Queue
          </span>
          <h2 className="font-display text-[20px] font-medium leading-tight text-text-primary">
            Attention Required ({attentionTasks.length})
          </h2>
        </div>

        <Link
          to="/approvals"
          className="inline-flex h-8 shrink-0 items-center self-start rounded-[6px] border border-border-interactive bg-surface-elevated px-3 font-mono text-[11px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:self-auto"
        >
          Open Approvals Queue →
        </Link>
      </div>

      <div className="mt-3.5 grid grid-cols-1 gap-3 lg:grid-cols-2">
        {attentionTasks.map((task) => {
          const isWaiting =
            task.status === "waiting_approval" || task.status === "waiting_input";
          const context = getAttentionContext(task);

          return (
            <article
              key={task.id}
              className={`flex flex-col justify-between rounded-[8px] border bg-surface-elevated p-4 shadow-[var(--shadow-control)] ${
                isWaiting
                  ? "border-warning-border/55 border-l-[4px] border-l-warning"
                  : "border-danger/45 border-l-[4px] border-l-danger"
              }`}
            >
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      to={task.taskPath}
                      className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[11px] font-semibold text-brand-forest hover:border-border-interactive focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                    >
                      {task.id}
                    </Link>
                    <span className="font-mono text-[10.5px] text-text-metadata">
                      {task.workflowName}
                    </span>
                  </div>
                  <StatusBadge status={task.status} />
                </div>

                <h3 className="mt-2 text-[14px] font-semibold leading-snug text-text-primary">
                  <Link
                    to={task.taskPath}
                    className="hover:text-brand-forest hover:underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                  >
                    {task.title}
                  </Link>
                </h3>

                <div className="mt-2 rounded-[6px] border border-border-default bg-surface-1 px-3 py-2">
                  <p
                    className={`font-mono text-[10.5px] font-medium ${
                      isWaiting ? "text-warning" : "text-danger"
                    }`}
                  >
                    {context.headline}
                  </p>
                  <p className="mt-0.5 text-xs leading-relaxed text-text-secondary">
                    {context.detail}
                  </p>
                </div>
              </div>

              <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-border-default/80 pt-2.5">
                <span className="font-mono text-[10.5px] text-text-metadata">
                  {task.stageSummary} · {task.timestampLabel}
                </span>

                <div className="flex flex-wrap items-center gap-2">
                  {isWaiting && task.approvalPath && (
                    <Link
                      to={task.approvalPath}
                      className="inline-flex h-7 items-center rounded-[4px] border border-warning-border/50 bg-section-ochre/70 px-2.5 font-mono text-[10.5px] font-medium text-warning transition-colors hover:bg-section-ochre focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                    >
                      Review Approval
                    </Link>
                  )}
                  <Link
                    to={task.taskPath}
                    className="inline-flex h-7 items-center rounded-[4px] border border-border-interactive bg-surface-1 px-2.5 font-mono text-[10.5px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                  >
                    Inspect Execution →
                  </Link>
                </div>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
