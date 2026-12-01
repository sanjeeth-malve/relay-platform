import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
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
import { FinancialSummaryCard } from "../../components/FinancialSummaryCard";
import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import { createTask, listTasks } from "../../lib/api";
import type { TaskRecord } from "../../types/api";

const TASK_TYPE_LABELS: Record<TaskRecord["type"], string> = {
  monthly_close: "Monthly Close",
  gst_return_prep: "GST Return Prep",
  compliance_check: "Compliance Check",
  insurance_claim: "Insurance Claim",
  hiring_shortlist: "Hiring Shortlist",
  support_chat: "Support Escalation",
};

export function DashboardFeaturePage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { businessProfile, activePeriodOption, snapshot } = useWorkspaceShell();
  const [actionError, setActionError] = useState<string | null>(null);

  const tasksQuery = useQuery({
    queryKey: ["tasks", { limit: 20, offset: 0 }],
    queryFn: () => listTasks({ limit: 20, offset: 0 }),
  });

  const startMonthlyCloseMutation = useMutation({
    mutationFn: () =>
      createTask({
        type: "monthly_close",
        period: activePeriodOption.id,
        message: `Run Monthly Close and GST preparation for ${activePeriodOption.label}.`,
        document_ids: [],
      }),
    onSuccess: (created) => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
      navigate(`/tasks/${created.task_id}`);
    },
    onError: (err) => {
      setActionError(
        err instanceof Error ? err.message : "Failed to start Monthly Close task.",
      );
    },
  });

  const columns: readonly TableColumn<TaskRecord>[] = [
    {
      key: "id",
      header: "Task ID",
      render: (task) => (
        <span className="font-mono text-xs font-medium text-brand-forest">{task.id}</span>
      ),
    },
    {
      key: "type",
      header: "Workflow",
      render: (task) => (
        <span className="font-medium text-text-primary">
          {TASK_TYPE_LABELS[task.type]}
        </span>
      ),
    },
    {
      key: "period",
      header: "Period",
      render: (task) => (
        <span className="font-mono text-xs text-text-secondary">
          {task.period ?? "—"}
        </span>
      ),
    },
    {
      key: "status",
      header: "Status",
      render: (task) => <Badge status={task.status} />,
    },
    {
      key: "summary",
      header: "Details",
      render: (task) => (
        <span className="line-clamp-1 max-w-md text-xs text-text-secondary">
          {task.summary ?? task.message ?? "Queued for firm processing"}
        </span>
      ),
    },
  ];

  const tasks = tasksQuery.data?.items ?? [];

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10">
      <PageHeader
        eyebrow={`Firm Operations · ${activePeriodOption.label}`}
        title={`${snapshot.periodDisplayName} Dashboard`}
        description={`Manage documents, Monthly Close workflows, and human approvals for ${businessProfile.organizationName.replace(/\.+$/, "")}.`}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/documents"
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Upload Documents
            </Link>
            <Button
              variant="primary"
              size="md"
              disabled={startMonthlyCloseMutation.isPending}
              onClick={() => startMonthlyCloseMutation.mutate()}
            >
              {startMonthlyCloseMutation.isPending
                ? "Starting monthly close..."
                : "Start monthly close"}
            </Button>
          </div>
        }
      />

      {actionError && (
        <ErrorBanner
          title="Could not start Monthly Close"
          message={actionError}
          onDismiss={() => setActionError(null)}
        />
      )}

      {snapshot.hasData && (
        <section aria-label="Financial summary">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {snapshot.metrics.map((metric) => (
              <FinancialSummaryCard key={metric.id} metric={metric} />
            ))}
          </div>
        </section>
      )}

      <Card
        title="Active & Recent Firm Tasks"
        subtitle="Real-time or mock-backed tasks queried from GET /api/v1/tasks across all nine lifecycle states."
        surface="elevated"
        action={
          <Link
            to="/tasks"
            className="font-mono text-xs font-medium text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            View all tasks →
          </Link>
        }
      >
        {tasksQuery.isLoading ? (
          <div className="flex items-center gap-2 py-6 text-xs text-text-secondary">
            <Spinner label="Loading tasks" />
            <span>Loading firm tasks...</span>
          </div>
        ) : tasksQuery.isError ? (
          <ErrorBanner
            title="Unable to load task list"
            message={
              tasksQuery.error instanceof Error
                ? tasksQuery.error.message
                : "Failed to load tasks."
            }
            onRetry={() => void tasksQuery.refetch()}
          />
        ) : (
          <Table
            ariaLabel="Firm tasks"
            columns={columns}
            rows={tasks}
            getRowKey={(task) => task.id}
            onRowClick={(task) => navigate(`/tasks/${task.id}`)}
            emptyMessage="No firm tasks yet. Click 'Start monthly close' above to queue a workflow."
          />
        )}
      </Card>
    </div>
  );
}
