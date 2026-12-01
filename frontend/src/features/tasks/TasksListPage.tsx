import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router";
import {
  Badge,
  Button,
  Card,
  PageHeader,
  Spinner,
  Table,
  type TableColumn,
} from "../../components/ui";
import { ErrorBanner } from "../../components/ErrorBanner";
import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import { createTask, listTasks } from "../../lib/api";
import { ALL_TASK_STATUSES, type TaskRecord, type TaskStatus } from "../../types/api";

export function TasksListPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { activePeriodOption } = useWorkspaceShell();
  const [statusFilter, setStatusFilter] = useState<"all" | TaskStatus>("all");

  const tasksQuery = useQuery({
    queryKey: ["tasks", { status: statusFilter }],
    queryFn: () =>
      listTasks({
        limit: 50,
        offset: 0,
        status: statusFilter === "all" ? undefined : statusFilter,
      }),
  });

  const startMutation = useMutation({
    mutationFn: () =>
      createTask({
        type: "monthly_close",
        period: activePeriodOption.id,
        message: `Monthly close initiated from Tasks workspace (${activePeriodOption.label}).`,
        document_ids: [],
      }),
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
      navigate(`/tasks/${created.task_id}`);
    },
  });

  const columns: readonly TableColumn<TaskRecord>[] = useMemo(
    () => [
      {
        key: "id",
        header: "Task ID",
        render: (row) => (
          <span className="font-mono text-xs font-medium text-brand-forest">
            {row.id}
          </span>
        ),
      },
      {
        key: "type",
        header: "Task Type",
        render: (row) => (
          <span className="font-mono text-xs text-text-primary">{row.type}</span>
        ),
      },
      {
        key: "status",
        header: "Status",
        render: (row) => <Badge status={row.status} />,
      },
      {
        key: "period",
        header: "Period",
        render: (row) => (
          <span className="font-mono text-xs text-text-secondary">
            {row.period ?? "—"}
          </span>
        ),
      },
      {
        key: "message",
        header: "Summary",
        render: (row) => (
          <span className="line-clamp-1 max-w-md text-xs text-text-secondary">
            {row.summary ?? row.message ?? "—"}
          </span>
        ),
      },
    ],
    [],
  );

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10">
      <PageHeader
        eyebrow="Workflow Execution · Live SSE"
        title="Firm Tasks"
        description="Inspect agent workflows across all nine lifecycle statuses and open live Agent Activity timelines."
        actions={
          <Button
            variant="primary"
            size="md"
            disabled={startMutation.isPending}
            onClick={() => startMutation.mutate()}
          >
            {startMutation.isPending ? "Queueing..." : "Start monthly close"}
          </Button>
        }
      />

      <Card surface="elevated">
        <div className="space-y-4">
          <div className="flex flex-wrap gap-1.5" aria-label="Filter by task status">
            <button
              type="button"
              aria-pressed={statusFilter === "all"}
              onClick={() => setStatusFilter("all")}
              className={`rounded-[var(--radius-badge)] border px-2.5 py-1 font-mono text-[11px] ${
                statusFilter === "all"
                  ? "border-brand-forest bg-brand-forest text-on-deep"
                  : "border-border-default bg-surface-1 text-text-secondary hover:bg-surface-hover"
              }`}
            >
              all
            </button>
            {ALL_TASK_STATUSES.map((st) => (
              <button
                key={st}
                type="button"
                aria-pressed={statusFilter === st}
                onClick={() => setStatusFilter(st)}
                className={`rounded-[var(--radius-badge)] border px-2.5 py-1 font-mono text-[11px] ${
                  statusFilter === st
                    ? "border-brand-forest bg-brand-forest text-on-deep"
                    : "border-border-default bg-surface-1 text-text-secondary hover:bg-surface-hover"
                }`}
              >
                {st}
              </button>
            ))}
          </div>

          {tasksQuery.isLoading ? (
            <div className="flex items-center gap-2 py-6 text-xs text-text-secondary">
              <Spinner label="Loading tasks" />
              <span>Loading firm tasks...</span>
            </div>
          ) : tasksQuery.isError ? (
            <ErrorBanner
              title="Failed to load tasks"
              message={
                tasksQuery.error instanceof Error
                  ? tasksQuery.error.message
                  : "Unable to query GET /api/v1/tasks."
              }
              onRetry={() => void tasksQuery.refetch()}
            />
          ) : (
            <Table
              ariaLabel="All firm tasks"
              columns={columns}
              rows={tasksQuery.data?.items ?? []}
              getRowKey={(row) => row.id}
              onRowClick={(row) => navigate(`/tasks/${row.id}`)}
              emptyMessage="No tasks match this status filter."
            />
          )}
        </div>
      </Card>
    </div>
  );
}
