import { Link } from "react-router";
import { StatusBadge, type TaskStatus } from "./StatusBadge";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import type {
  ExecutionNodeStatus,
  ExecutionWorkerStage,
} from "../types/execution";
import type { TaskListItem } from "../types/tasks";

const STAGE_SHORT_LABELS: Record<ExecutionWorkerStage, string> = {
  supervisor: "Plan",
  discovery: "Discovery",
  enrichment: "Enrichment",
  research: "Research",
  analysis: "Analyst",
  verification: "Verify",
};

export interface WorkforceActivityPanelProps {
  items: readonly TaskListItem[];
  totalTasksCount: number;
  pausedCount: number;
  haltedCount: number;
}

const PROGRESS_BAR_CLASSES: Record<TaskStatus, string> = {
  queued: "bg-text-metadata",
  planning: "bg-info",
  running: "bg-info",
  waiting_input: "bg-warning",
  waiting_approval: "bg-warning",
  verifying: "bg-info",
  completed: "bg-success",
  failed: "bg-danger",
  cancelled: "bg-text-metadata",
};

function getStageChipStyle(status: ExecutionNodeStatus): {
  chipClass: string;
  marker: string;
} {
  switch (status) {
    case "completed":
      return {
        chipClass: "border-success/35 bg-success/10 text-success",
        marker: "✓",
      };
    case "running":
      return {
        chipClass: "border-info/45 bg-section-mist text-info font-medium",
        marker: "●",
      };
    case "waiting_approval":
      return {
        chipClass: "border-warning-border/45 bg-warning/10 text-warning",
        marker: "⏸",
      };
    case "failed":
      return {
        chipClass: "border-danger/40 bg-danger/10 text-danger",
        marker: "✕",
      };
    case "queued":
      return {
        chipClass: "border-border-default bg-surface-1 text-text-metadata",
        marker: "○",
      };
  }
}

/**
 * Section D — Work in Motion (`/`).
 * Execution-oriented feed displaying actively progressing tasks with real
 * multi-stage pipeline sequences from TASK_EXECUTION_MOCKS.
 */
export function WorkforceActivityPanel({
  items,
  totalTasksCount,
  pausedCount,
  haltedCount,
}: WorkforceActivityPanelProps) {
  return (
    <section
      aria-labelledby="work-in-motion-heading"
      className="min-w-0 overflow-hidden rounded-[var(--radius-panel)] border border-section-mist-border bg-surface-1 shadow-[var(--shadow-surface)]"
    >
      {/* Mist Blue Domain Header */}
      <div className="flex flex-wrap items-end justify-between gap-3 border-b border-section-mist-border bg-section-mist/65 px-4 py-3.5 sm:px-5">
        <div className="min-w-0">
          <p className="font-mono text-[10px] font-medium uppercase tracking-[0.12em] text-text-metadata">
            Execution Stream · {items.length} Active
          </p>
          <h2
            id="work-in-motion-heading"
            className="mt-0.5 font-serif text-[21px] leading-snug tracking-[-0.01em] text-text-primary"
          >
            Work in Motion
          </h2>
        </div>

        <Link
          to="/tasks"
          className="shrink-0 rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-accent-sage transition-colors hover:text-accent-sage-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
        >
          All activity ({totalTasksCount}) →
        </Link>
      </div>

      {/* Execution Cards */}
      <div className="p-3.5 sm:p-4">
        {items.length === 0 ? (
          <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-5 text-xs text-text-secondary">
            No actively running or verifying tasks in local prototype state.
          </div>
        ) : (
          <ul className="space-y-3">
            {items.map((task) => {
              const executionRecord = TASK_EXECUTION_MOCKS[task.id];
              const stageNodes = executionRecord
                ? executionRecord.nodes.filter((n) => n.role === "worker")
                : [];

              return (
                <li key={task.id}>
                  <Link
                    to={task.taskPath}
                    className="group block rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-4 shadow-[var(--shadow-control)] transition-[border-color,box-shadow] duration-150 hover:border-border-strong hover:shadow-[var(--shadow-surface)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-[11px] font-semibold text-accent-sage">
                          {task.id}
                        </span>
                        <StatusBadge
                          status={task.status}
                          showDot
                          className="px-1.5 py-0 text-[10px]"
                        />
                        <span className="font-mono text-[11px] text-text-metadata">
                          {task.stageSummary}
                        </span>
                      </div>

                      <span className="font-mono text-[10px] text-text-metadata tabular-nums whitespace-nowrap">
                        {task.timestampLabel}
                      </span>
                    </div>

                    <h3 className="mt-2 text-[15px] font-medium leading-snug text-text-primary transition-colors group-hover:text-accent-sage">
                      {task.title}
                    </h3>

                    <p className="mt-1 font-mono text-[11px] text-text-secondary">
                      <span>{task.workflowName}</span>
                      <span aria-hidden="true" className="mx-1.5 text-text-metadata">
                        ·
                      </span>
                      <span>Active: {task.activeWorkerLabel}</span>
                    </p>

                    {/* Grounded 5-Stage Pipeline Progression */}
                    {stageNodes.length > 0 && (
                      <ol
                        aria-label={`${task.id} stage pipeline`}
                        className="mt-3 grid grid-cols-2 gap-1.5 sm:grid-cols-5"
                      >
                        {stageNodes.map((node) => {
                          const stageStyle = getStageChipStyle(node.status);
                          const shortLabel = STAGE_SHORT_LABELS[node.id];
                          return (
                            <li
                              key={node.id}
                              className={`flex items-center justify-between gap-1 rounded-[var(--radius-badge)] border px-2 py-1 font-mono text-[10px] ${stageStyle.chipClass}`}
                            >
                              <span className="truncate">
                                <span aria-hidden="true">{stageStyle.marker} </span>
                                {node.stepBadge} {shortLabel}
                              </span>
                              <span className="shrink-0 tabular-nums">
                                {node.progress}%
                              </span>
                            </li>
                          );
                        })}
                      </ol>
                    )}

                    {/* Progress Bar & Action */}
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-border-default pt-2.5">
                      <div className="flex flex-1 items-center gap-2.5 min-w-[140px]">
                        <div
                          role="progressbar"
                          aria-label={`${task.id} execution progress`}
                          aria-valuenow={task.progress}
                          aria-valuemin={0}
                          aria-valuemax={100}
                          className="h-1.5 w-full max-w-[180px] overflow-hidden rounded-[2px] bg-surface-2"
                        >
                          <div
                            className={`h-full transition-[width] duration-300 motion-reduce:transition-none ${PROGRESS_BAR_CLASSES[task.status]}`}
                            style={{ width: `${task.progress}%` }}
                          />
                        </div>
                        <span className="font-mono text-[11px] font-medium text-text-secondary tabular-nums">
                          {task.progress}%
                        </span>
                      </div>

                      <span className="font-mono text-[11px] font-medium text-accent-sage transition-transform group-hover:translate-x-0.5 motion-reduce:transform-none whitespace-nowrap">
                        Inspect execution →
                      </span>
                    </div>
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {/* Grounded Queue Summary Footer */}
      {(pausedCount > 0 || haltedCount > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-default bg-surface-2/55 px-4 py-2.5 font-mono text-[11px] text-text-secondary sm:px-5">
          <div className="flex flex-wrap items-center gap-3">
            {pausedCount > 0 && (
              <Link
                to="/tasks?status=waiting_approval"
                className="rounded-[var(--radius-badge)] text-warning hover:underline focus-visible:outline-2 focus-visible:outline-focus-ring"
              >
                {pausedCount} waiting approval →
              </Link>
            )}
            {haltedCount > 0 && (
              <Link
                to="/tasks?status=failed"
                className="rounded-[var(--radius-badge)] text-danger hover:underline focus-visible:outline-2 focus-visible:outline-focus-ring"
              >
                {haltedCount} halted →
              </Link>
            )}
          </div>
          <Link
            to="/tasks"
            className="text-text-metadata transition-colors hover:text-text-primary focus-visible:outline-2 focus-visible:outline-focus-ring"
          >
            Full execution history →
          </Link>
        </div>
      )}
    </section>
  );
}
