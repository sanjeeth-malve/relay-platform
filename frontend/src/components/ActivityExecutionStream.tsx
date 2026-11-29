import { Link } from "react-router";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import type { ExecutionNodeItem, ExecutionNodeStatus } from "../types/execution";
import type { TaskListItem } from "../types/tasks";
import { StatusBadge, type TaskStatus } from "./StatusBadge";

export interface ActivityExecutionStreamProps {
  tasks: readonly TaskListItem[];
  totalCount: number;
  hasActiveFilters: boolean;
  onResetFilters: () => void;
}

const PROGRESS_BAR_CLASSES: Record<TaskStatus, string> = {
  queued: "bg-text-metadata",
  planning: "bg-info",
  running: "bg-info",
  waiting_input: "bg-warning",
  waiting_approval: "bg-warning",
  verifying: "bg-brand-forest",
  completed: "bg-success",
  failed: "bg-danger",
  cancelled: "bg-text-metadata",
};

function getStageChipStyle(status: ExecutionNodeStatus): string {
  switch (status) {
    case "completed":
      return "border-success/35 bg-section-sage/65 text-success";
    case "running":
      return "border-info/45 bg-section-mist text-info font-medium";
    case "waiting_approval":
      return "border-warning-border/50 bg-section-ochre/75 text-warning font-medium";
    case "failed":
      return "border-danger/45 bg-section-clay text-danger font-medium";
    case "queued":
      return "border-border-default bg-surface-1 text-text-metadata";
  }
}

function getStageMarker(status: ExecutionNodeStatus): string {
  switch (status) {
    case "completed":
      return "✓";
    case "running":
      return "▶";
    case "waiting_approval":
      return "⏸";
    case "failed":
      return "✕";
    case "queued":
      return "·";
  }
}

function isRunningLike(status: TaskStatus): boolean {
  return (
    status === "running" ||
    status === "verifying" ||
    status === "planning" ||
    status === "queued"
  );
}

/**
 * Primary Execution Stream (Section B) in Mist Blue (#DCE7EA).
 * Visually distinguishes in-flight running tasks from paused/waiting approvals and shows real stage progress
 * derived from TASK_EXECUTION_MOCKS without duplicating the full Task Execution Inspector.
 */
export function ActivityExecutionStream({
  tasks,
  hasActiveFilters,
  onResetFilters,
}: ActivityExecutionStreamProps) {
  return (
    <section
      aria-label="Live and active execution stream"
      className="rounded-[8px] border border-section-mist-border bg-section-mist p-4 shadow-[var(--shadow-surface)] sm:p-6"
    >
      <div className="flex flex-col justify-between gap-2 border-b border-section-mist-border pb-4 sm:flex-row sm:items-end">
        <div className="space-y-1">
          <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-info">
            Execution Stream · In-Flight &amp; Paused Pipelines
          </span>
          <h2 className="font-display text-[22px] font-medium leading-tight tracking-[-0.015em] text-text-primary sm:text-[25px]">
            Active Workflow Executions
          </h2>
          <p className="text-[13px] text-text-secondary">
            Real-time stage progression awaits authenticated SSE (
            <code className="rounded-[3px] bg-surface-elevated px-1 py-0.5 font-mono text-[10.5px] text-text-primary">
              GET /api/v1/tasks/{"{id}"}/events
            </code>
            ). Inspect any execution for the DAG graph, logs, and evidence.
          </p>
        </div>

        <span className="font-mono text-[11px] text-text-secondary tabular-nums">
          {tasks.length} {tasks.length === 1 ? "execution" : "executions"} in
          stream
        </span>
      </div>

      {tasks.length === 0 ? (
        <div className="mt-4 rounded-[8px] border border-section-mist-border bg-surface-elevated p-6 text-center shadow-[var(--shadow-control)]">
          <p className="font-display text-lg font-medium text-text-primary">
            No active or waiting executions match the current filter
          </p>
          <p className="mx-auto mt-1 max-w-md text-xs text-text-secondary">
            Switch status filters to All Tasks or clear search/workflow
            constraints to view in-flight runs.
          </p>
          {hasActiveFilters && (
            <button
              type="button"
              onClick={onResetFilters}
              className="mt-3 inline-flex h-8 items-center rounded-[6px] border border-border-interactive bg-surface-1 px-3 font-mono text-[11px] font-medium text-text-primary hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Reset stream filters
            </button>
          )}
        </div>
      ) : (
        <div className="mt-4 space-y-3.5">
          {tasks.map((task) => {
            const execRecord = TASK_EXECUTION_MOCKS[task.id];
            const nodes: readonly ExecutionNodeItem[] = execRecord?.nodes ?? [];
            const running = isRunningLike(task.status);
            const waiting =
              task.status === "waiting_approval" ||
              task.status === "waiting_input";
            const canViewCompletedReport =
              task.status === "completed" && Boolean(task.reportPath);

            const focusNode =
              nodes.find(
                (n) =>
                  n.role === "worker" &&
                  (n.status === "running" ||
                    n.status === "waiting_approval" ||
                    n.status === "failed"),
              ) ?? nodes[0];

            return (
              <article
                key={task.id}
                className={`rounded-[8px] border bg-surface-elevated p-4 shadow-[var(--shadow-surface)] transition-colors sm:p-5 ${
                  running
                    ? "border-brand-forest/35 border-l-[4px] border-l-brand-forest"
                    : waiting
                      ? "border-warning-border/45 border-l-[4px] border-l-warning bg-[#FFFBF2]"
                      : "border-section-mist-border"
                }`}
              >
                {/* Top Identity & Status Row */}
                <div className="flex flex-col justify-between gap-3 lg:flex-row lg:items-start">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link
                        to={task.taskPath}
                        className={`inline-flex items-center rounded-[4px] px-2 py-0.5 font-mono text-[11.5px] font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                          running
                            ? "bg-brand-forest text-on-deep hover:bg-accent-sage-hover"
                            : "border border-border-interactive bg-surface-1 text-text-primary hover:bg-surface-hover"
                        }`}
                      >
                        {task.id}
                      </Link>
                      <StatusBadge status={task.status} />
                      <span className="font-mono text-[11px] text-text-secondary">
                        {task.workflowName}
                      </span>
                      <span className="text-border-strong/60">·</span>
                      <span className="font-mono text-[10.5px] text-text-metadata">
                        {task.workerCount} workers
                      </span>
                    </div>

                    <h3 className="font-display text-[19px] font-medium leading-snug text-text-primary">
                      <Link
                        to={task.taskPath}
                        className="underline-offset-4 hover:text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                      >
                        {task.title}
                      </Link>
                    </h3>

                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-text-secondary">
                      <span>
                        <strong className="font-medium text-text-primary">
                          Stage:
                        </strong>{" "}
                        {task.stageSummary}
                      </span>
                      <span>
                        <strong className="font-medium text-text-primary">
                          Current Worker:
                        </strong>{" "}
                        {task.activeWorkerLabel}
                      </span>
                      {focusNode?.activitySummary && (
                        <span className="text-text-metadata">
                          — {focusNode.activitySummary}
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Right Telemetry & Actions */}
                  <div className="flex shrink-0 flex-col items-start gap-2 border-t border-border-default/80 pt-3 lg:w-64 lg:items-end lg:border-t-0 lg:pt-0">
                    <div className="flex flex-wrap items-center gap-2 font-mono text-[10.5px] text-text-metadata tabular-nums lg:justify-end">
                      <span>{task.timestampLabel}</span>
                      {execRecord?.elapsedLabel && (
                        <>
                          <span>·</span>
                          <span>Elapsed {execRecord.elapsedLabel}</span>
                        </>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-2 lg:justify-end">
                      {waiting && task.approvalPath && (
                        <Link
                          to={task.approvalPath}
                          className="inline-flex h-8 items-center rounded-[6px] border border-warning-border/50 bg-section-ochre/70 px-3 font-mono text-[11px] font-medium text-warning transition-colors hover:bg-section-ochre focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                        >
                          Review Approval
                        </Link>
                      )}

                      {canViewCompletedReport && (
                        <Link
                          to={task.reportPath!}
                          className="inline-flex h-8 items-center rounded-[6px] border border-section-sage-border bg-section-sage/60 px-3 font-mono text-[11px] font-medium text-brand-forest transition-colors hover:bg-section-sage focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                        >
                          Report
                        </Link>
                      )}

                      <Link
                        to={task.taskPath}
                        className="inline-flex h-8 items-center rounded-[6px] border border-brand-forest bg-brand-forest px-3.5 font-mono text-[11px] font-medium text-on-deep transition-colors hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                      >
                        Inspect Execution →
                      </Link>
                    </div>
                  </div>
                </div>

                {/* Progress Meter & Stage Progression Strip */}
                <div className="mt-4 space-y-2.5 border-t border-border-default/75 pt-3">
                  <div className="flex items-center gap-3">
                    <span className="font-mono text-[10px] uppercase tracking-[0.07em] text-text-metadata">
                      Overall Progress
                    </span>
                    <div
                      role="progressbar"
                      aria-label={`${task.id} progress`}
                      aria-valuenow={task.progress}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      className="h-1.5 flex-1 overflow-hidden rounded-[2px] bg-surface-2"
                    >
                      <div
                        className={`h-full transition-[width] ${PROGRESS_BAR_CLASSES[task.status]}`}
                        style={{ width: `${task.progress}%` }}
                      />
                    </div>
                    <span className="font-mono text-xs font-medium text-text-primary tabular-nums">
                      {task.progress}%
                    </span>
                  </div>

                  {nodes.length > 0 && (
                    <div
                      aria-label={`${task.id} stage pipeline`}
                      className="flex flex-wrap items-center gap-1.5"
                    >
                      {nodes.map((node) => (
                        <span
                          key={node.id}
                          title={`${node.name}: ${node.activitySummary}`}
                          className={`inline-flex items-center gap-1 rounded-[4px] border px-2 py-0.5 font-mono text-[10px] ${getStageChipStyle(
                            node.status,
                          )}`}
                        >
                          <span aria-hidden="true">
                            {getStageMarker(node.status)}
                          </span>
                          <span>
                            {node.role === "supervisor"
                              ? "SUP"
                              : node.stepBadge}{" "}
                            {node.name}
                          </span>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
