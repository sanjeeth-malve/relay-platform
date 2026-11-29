import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { ActivityAttentionPanel } from "../components/ActivityAttentionPanel";
import { ActivityExecutionHistory } from "../components/ActivityExecutionHistory";
import {
  ActivityExecutionOverview,
  type ActivityOverviewCounts,
} from "../components/ActivityExecutionOverview";
import { ActivityExecutionStream } from "../components/ActivityExecutionStream";
import { Button } from "../components/Button";
import { SelectDropdown } from "../components/SelectDropdown";
import { type TaskStatus } from "../components/StatusBadge";
import { APPROVALS_INITIAL_MOCK } from "../data/approvalsMock";
import { MY_TASKS_LIST } from "../data/tasksList";
import type { TaskSortOrder, TaskStatusFilterId } from "../types/tasks";

const WORKFLOW_FILTER_OPTIONS = [
  "All Workflows",
  "Sales Prospect Research",
  "Pricing Matrix (Demo)",
  "Due Diligence (Demo)",
  "Compliance Audit (Demo)",
] as const;

const SORT_OPTIONS: readonly TaskSortOrder[] = [
  "Recent",
  "Progress (High-Low)",
  "ID (Asc)",
];

const STATUS_PILL_DEFS: ReadonlyArray<{
  id: TaskStatusFilterId;
  label: string;
}> = [
  { id: "all", label: "All Tasks" },
  { id: "active", label: "Running" },
  { id: "waiting_approval", label: "Waiting" },
  { id: "completed", label: "Completed" },
  { id: "failed", label: "Failed" },
];

function matchesStatusFilter(
  status: TaskStatus,
  filter: TaskStatusFilterId,
): boolean {
  switch (filter) {
    case "all":
      return true;
    case "active":
      return (
        status === "running" ||
        status === "verifying" ||
        status === "planning" ||
        status === "queued"
      );
    case "waiting_approval":
      return status === "waiting_approval" || status === "waiting_input";
    case "completed":
      return status === "completed";
    case "failed":
      return status === "failed" || status === "cancelled";
  }
}

/**
 * Activity & Execution Monitoring Page (/tasks — Stage 2.3).
 * Answers: what is running, what needs human attention, current workflow stage, and execution history.
 * Reuses MY_TASKS_LIST + TASK_EXECUTION_MOCKS without inventing metrics or showing reports on incomplete runs.
 */
export function MyTasksPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const rawStatus = searchParams.get("status");
  const statusFilter: TaskStatusFilterId =
    rawStatus === "active" ||
    rawStatus === "waiting_approval" ||
    rawStatus === "completed" ||
    rawStatus === "failed"
      ? rawStatus
      : "all";

  const [workflowFilter, setWorkflowFilter] =
    useState<(typeof WORKFLOW_FILTER_OPTIONS)[number]>("All Workflows");
  const [sortOrder, setSortOrder] = useState<TaskSortOrder>("Recent");
  const [searchQuery, setSearchQuery] = useState("");

  const pendingApprovalsCount = useMemo(
    () =>
      APPROVALS_INITIAL_MOCK.filter((item) => item.status === "pending").length,
    [],
  );

  const overviewCounts = useMemo<ActivityOverviewCounts>(
    () => ({
      total: MY_TASKS_LIST.length,
      running: MY_TASKS_LIST.filter((t) =>
        matchesStatusFilter(t.status, "active"),
      ).length,
      waiting: MY_TASKS_LIST.filter((t) =>
        matchesStatusFilter(t.status, "waiting_approval"),
      ).length,
      completed: MY_TASKS_LIST.filter((t) =>
        matchesStatusFilter(t.status, "completed"),
      ).length,
      failed: MY_TASKS_LIST.filter((t) =>
        matchesStatusFilter(t.status, "failed"),
      ).length,
    }),
    [],
  );

  const handleStatusFilterChange = (nextStatus: TaskStatusFilterId) => {
    if (nextStatus === "all") {
      setSearchParams({});
    } else {
      setSearchParams({ status: nextStatus });
    }
  };

  const hasActiveFilters =
    statusFilter !== "all" ||
    workflowFilter !== "All Workflows" ||
    searchQuery.trim().length > 0;

  const activeFilterSummary = useMemo(() => {
    const parts: string[] = [];
    if (statusFilter !== "all") {
      const matched = STATUS_PILL_DEFS.find((pill) => pill.id === statusFilter);
      parts.push(matched?.label ?? statusFilter);
    }
    if (workflowFilter !== "All Workflows") {
      parts.push(workflowFilter);
    }
    if (searchQuery.trim()) {
      parts.push(`"${searchQuery.trim()}"`);
    }
    return parts.join(" · ");
  }, [statusFilter, workflowFilter, searchQuery]);

  const filteredTasks = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();

    const filtered = MY_TASKS_LIST.filter((task) => {
      if (!matchesStatusFilter(task.status, statusFilter)) return false;
      if (
        workflowFilter !== "All Workflows" &&
        task.workflowName !== workflowFilter
      ) {
        return false;
      }
      if (!query) return true;
      return (
        task.id.toLowerCase().includes(query) ||
        task.title.toLowerCase().includes(query) ||
        task.workflowName.toLowerCase().includes(query) ||
        task.activeWorkerLabel.toLowerCase().includes(query)
      );
    });

    const sorted = [...filtered];
    if (sortOrder === "Progress (High-Low)") {
      sorted.sort((a, b) => b.progress - a.progress);
    } else if (sortOrder === "ID (Asc)") {
      sorted.sort((a, b) => a.id.localeCompare(b.id));
    }
    return sorted;
  }, [statusFilter, workflowFilter, searchQuery, sortOrder]);

  const handleResetFilters = () => {
    setSearchParams({});
    setWorkflowFilter("All Workflows");
    setSearchQuery("");
  };

  // Non-overlapping operational views derived directly from filteredTasks
  const streamTasks = useMemo(
    () =>
      filteredTasks.filter(
        (task) =>
          matchesStatusFilter(task.status, "active") ||
          matchesStatusFilter(task.status, "waiting_approval"),
      ),
    [filteredTasks],
  );

  const attentionTasks = useMemo(
    () =>
      filteredTasks.filter(
        (task) =>
          matchesStatusFilter(task.status, "waiting_approval") ||
          matchesStatusFilter(task.status, "failed"),
      ),
    [filteredTasks],
  );

  const historyTasks = useMemo(
    () =>
      filteredTasks.filter(
        (task) =>
          matchesStatusFilter(task.status, "completed") ||
          matchesStatusFilter(task.status, "failed"),
      ),
    [filteredTasks],
  );

  const countForPill = (id: TaskStatusFilterId): number => {
    switch (id) {
      case "all":
        return overviewCounts.total;
      case "active":
        return overviewCounts.running;
      case "waiting_approval":
        return overviewCounts.waiting;
      case "completed":
        return overviewCounts.completed;
      case "failed":
        return overviewCounts.failed;
    }
  };

  const showStreamSection =
    filteredTasks.length > 0 &&
    (statusFilter === "all" ||
      statusFilter === "active" ||
      statusFilter === "waiting_approval");

  const showAttentionSection =
    attentionTasks.length > 0 &&
    (statusFilter === "all" ||
      statusFilter === "waiting_approval" ||
      statusFilter === "failed");

  const showHistorySection =
    filteredTasks.length > 0 &&
    (statusFilter === "all" ||
      statusFilter === "completed" ||
      statusFilter === "failed");

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6">
      {/* Editorial Execution Monitoring Header */}
      <header className="flex flex-col justify-between gap-4 border-b border-border-default pb-5 sm:flex-row sm:items-end">
        <div className="min-w-0 max-w-2xl space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-info">
              Execution Monitor · Orchestration Telemetry
            </span>
            <span className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10px] text-text-metadata">
              Mock Snapshot Data · GET /api/v1/tasks pending
            </span>
          </div>

          <h1 className="font-display text-[30px] font-medium leading-[1.15] tracking-[-0.02em] text-text-primary sm:text-[34px]">
            Activity &amp; Executions
          </h1>

          <p className="text-[13.5px] leading-relaxed text-text-secondary">
            Track running Supervisor pipelines, inspect paused approvals and
            terminated runs, verify workflow stage progression, and review
            historical task outcomes.
          </p>
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2 self-start sm:self-auto">
          <Link
            to="/approvals"
            className="inline-flex h-9 items-center rounded-[6px] border border-border-interactive bg-surface-elevated px-3.5 font-mono text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Approvals ({pendingApprovalsCount})
          </Link>
          <Button
            variant="primary"
            size="md"
            onClick={() => navigate("/workspace")}
          >
            + Delegate Task
          </Button>
        </div>
      </header>

      {/* Section A: Execution Overview Counts */}
      <ActivityExecutionOverview
        counts={overviewCounts}
        activeFilter={statusFilter}
        onSelectFilter={handleStatusFilterChange}
      />

      {/* Unified Filter, Search, Workflow & Sort Controls */}
      <section
        aria-label="Filter and sort task executions"
        className="rounded-[8px] border border-border-default bg-surface-1 p-4 shadow-[var(--shadow-control)]"
      >
        <div className="flex flex-col gap-3">
          {/* Status Filter Strip (Synced to URL ?status=...) */}
          <div className="flex flex-wrap items-center justify-between gap-2.5">
            <div
              role="group"
              aria-label="Filter executions by status"
              className="flex flex-wrap items-center gap-1.5"
            >
              {STATUS_PILL_DEFS.map((pill) => {
                const isSelected = statusFilter === pill.id;
                return (
                  <button
                    key={pill.id}
                    type="button"
                    aria-pressed={isSelected}
                    onClick={() => handleStatusFilterChange(pill.id)}
                    className={`inline-flex h-8 items-center gap-1.5 rounded-[6px] border px-3 font-mono text-[11px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                      isSelected
                        ? "border-brand-forest bg-brand-forest font-medium text-on-deep"
                        : "border-border-default bg-surface-elevated text-text-secondary hover:border-border-interactive hover:text-text-primary"
                    }`}
                  >
                    <span>{pill.label}</span>
                    <span
                      className={`text-[10px] tabular-nums ${
                        isSelected ? "text-on-deep-muted" : "text-text-metadata"
                      }`}
                    >
                      ({countForPill(pill.id)})
                    </span>
                  </button>
                );
              })}
            </div>

            <span className="font-mono text-[10.5px] text-text-metadata tabular-nums">
              Showing {filteredTasks.length} of {overviewCounts.total} snapshots
            </span>
          </div>

          {/* Search, Workflow & Sort Inputs */}
          <div className="flex flex-col gap-2.5 sm:flex-row sm:flex-wrap sm:items-center">
            <div className="min-w-0 flex-1 sm:min-w-[240px]">
              <label htmlFor="my-tasks-search-input" className="sr-only">
                Search tasks by ID, title, workflow, or active worker
              </label>
              <input
                id="my-tasks-search-input"
                type="search"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                placeholder="Search by task ID, title, workflow, or worker..."
                className="h-9 w-full min-w-0 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-xs text-text-primary placeholder:text-text-metadata transition-colors focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none"
              />
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <SelectDropdown<(typeof WORKFLOW_FILTER_OPTIONS)[number]>
                id="tasks-workflow-filter"
                label="Workflow filter"
                inlineLabel="Workflow"
                value={workflowFilter}
                options={WORKFLOW_FILTER_OPTIONS}
                onChange={setWorkflowFilter}
              />

              <SelectDropdown<TaskSortOrder>
                id="tasks-sort-order"
                label="Sort tasks"
                inlineLabel="Sort"
                value={sortOrder}
                options={SORT_OPTIONS}
                onChange={setSortOrder}
              />
            </div>
          </div>
        </div>

        {/* Active Filter Indicator Strip */}
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-border-default pt-2.5 font-mono text-[10.5px]">
          <div className="flex flex-wrap items-center gap-2 text-text-secondary">
            {hasActiveFilters ? (
              <>
                <span className="font-medium text-brand-forest">
                  Active filter: {activeFilterSummary}
                </span>
                <button
                  type="button"
                  onClick={handleResetFilters}
                  className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] border border-border-interactive bg-surface-elevated px-2.5 py-0.5 text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  Clear all
                </button>
              </>
            ) : (
              <span className="text-text-metadata">
                Showing all execution categories across local workflow snapshots
              </span>
            )}
          </div>

          <span className="text-text-metadata">
            Live SSE stream (
            <code className="rounded-[3px] bg-surface-elevated px-1 py-0.5 text-[10px]">
              /api/v1/tasks/{"{id}"}/events
            </code>
            ) pending backend
          </span>
        </div>
      </section>

      {/* Global Empty Match State (when filters return 0 tasks across all sections) */}
      {MY_TASKS_LIST.length === 0 ? (
        <section className="rounded-[8px] border border-border-default bg-surface-elevated p-8 text-center">
          <p className="font-display text-lg font-medium text-text-primary">
            No delegated tasks exist yet in this workspace
          </p>
          <p className="mx-auto mt-1 max-w-md text-xs text-text-secondary">
            Submit a research brief in the AI Workspace to launch a new
            Supervisor-orchestrated execution.
          </p>
          <div className="mt-4">
            <Button
              size="sm"
              variant="primary"
              onClick={() => navigate("/workspace")}
            >
              + Delegate Task
            </Button>
          </div>
        </section>
      ) : filteredTasks.length === 0 ? (
        <section className="rounded-[8px] border border-border-default bg-surface-elevated p-8 text-center shadow-[var(--shadow-control)]">
          <p className="font-display text-lg font-medium text-text-primary">
            No executions match the current filters
          </p>
          <p className="mx-auto mt-1 max-w-md text-xs text-text-secondary">
            No tasks match{" "}
            <span className="font-mono font-medium text-text-primary">
              {activeFilterSummary || "active filters"}
            </span>
            . Clear active constraints to restore all seeded executions.
          </p>
          <div className="mt-4">
            <Button size="sm" variant="secondary" onClick={handleResetFilters}>
              Reset all filters
            </Button>
          </div>
        </section>
      ) : (
        <div className="space-y-6">
          {/* When focused specifically on Waiting or Completed/Failed, lead cleanly with the primary filtered view */}
          {statusFilter === "waiting_approval" && showAttentionSection && (
            <ActivityAttentionPanel attentionTasks={attentionTasks} />
          )}

          {/* Section B: Execution Stream (Primary Monitoring View) */}
          {showStreamSection && (
            <ActivityExecutionStream
              tasks={streamTasks}
              totalCount={overviewCounts.total}
              hasActiveFilters={hasActiveFilters}
              onResetFilters={handleResetFilters}
            />
          )}

          {/* Section C: Attention Required (for All Tasks or Failed filter) */}
          {statusFilter !== "waiting_approval" && showAttentionSection && (
            <ActivityAttentionPanel attentionTasks={attentionTasks} />
          )}

          {/* Section D: Execution History (Completed & Failed Runs) */}
          {showHistorySection && (
            <ActivityExecutionHistory
              tasks={historyTasks}
              hasActiveFilters={hasActiveFilters}
              onResetFilters={handleResetFilters}
            />
          )}
        </div>
      )}
    </div>
  );
}
