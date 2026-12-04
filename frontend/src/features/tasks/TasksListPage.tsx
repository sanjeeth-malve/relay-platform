import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  Spinner,
  Table,
  type TableColumn,
} from "../../components/ui";
import { createTask, describeError, listDocuments, listTasks } from "../../lib/api";
import type { TaskRecord, TaskStatus, TaskType } from "../../types/api";

const PAGE_LIMIT = 20;

const TASK_TYPE_OPTIONS: { value: TaskType; label: string }[] = [
  { value: "monthly_close", label: "Monthly Close" },
  { value: "gst_return_prep", label: "GST Return Prep" },
  { value: "compliance_check", label: "Compliance Check" },
  { value: "insurance_claim", label: "Insurance Claim" },
  { value: "hiring_shortlist", label: "Hiring Shortlist" },
  { value: "support_chat", label: "Support Triage" },
];

const TASK_STATUS_OPTIONS: { value: "all" | TaskStatus; label: string }[] = [
  { value: "all", label: "All Statuses" },
  { value: "queued", label: "Queued" },
  { value: "planning", label: "Planning" },
  { value: "running", label: "Running" },
  { value: "waiting_input", label: "Waiting Input" },
  { value: "waiting_approval", label: "Waiting Approval" },
  { value: "verifying", label: "Verifying" },
  { value: "completed", label: "Completed" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];

export function TasksListPage() {
  const { user } = useAuthRole();
  const organizationId = user?.organization_id ?? undefined;
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [launchType, setLaunchType] = useState<TaskType>("monthly_close");
  const [launchMessage, setLaunchMessage] = useState("");
  const [selectedDocumentIds, setSelectedDocumentIds] = useState<string[]>([]);
  const [typeFilter, setTypeFilter] = useState<"all" | TaskType>("all");
  const [statusFilter, setStatusFilter] = useState<"all" | TaskStatus>("all");
  const [offset, setOffset] = useState(0);
  const typeSelectId = useId();
  const messageInputId = useId();
  const filterTypeId = useId();
  const filterStatusId = useId();

  const tasksQuery = useQuery({
    queryKey: ["tasks", "list", organizationId, typeFilter, statusFilter, offset],
    queryFn: () =>
      listTasks({
        limit: PAGE_LIMIT,
        offset,
        type: typeFilter === "all" ? undefined : typeFilter,
        status: statusFilter === "all" ? undefined : statusFilter,
      }),
  });

  const documentsQuery = useQuery({
    queryKey: ["documents", "for-task-launch", organizationId],
    queryFn: () => listDocuments({ limit: 40 }),
  });

  const createMutation = useMutation({
    mutationFn: () =>
      createTask({
        type: launchType,
        message: launchMessage.trim() || undefined,
        document_ids: selectedDocumentIds.length > 0 ? selectedDocumentIds : undefined,
      }),
    onSuccess: (created) => {
      setLaunchMessage("");
      setSelectedDocumentIds([]);
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
      navigate(`/tasks/${created.id}`);
    },
  });

  const tasks = tasksQuery.data?.items ?? [];
  const total = tasksQuery.data?.total ?? tasks.length;
  const hasPrev = offset > 0;
  const hasNext = offset + tasks.length < total;
  const availableDocuments = documentsQuery.data?.items ?? [];

  const toggleDocSelection = (docId: string) => {
    setSelectedDocumentIds((prev) =>
      prev.includes(docId) ? prev.filter((id) => id !== docId) : [...prev, docId],
    );
  };

  const columns: TableColumn<TaskRecord>[] = useMemo(
    () => [
      {
        key: "type",
        header: "Workflow",
        render: (task) => (
          <div className="space-y-0.5">
            <Link
              to={`/tasks/${task.id}`}
              className="font-semibold text-text-primary hover:text-brand-forest hover:underline"
            >
              {task.type}
            </Link>
            <div className="font-mono text-[10.5px] text-text-muted">{task.id}</div>
          </div>
        ),
      },
      {
        key: "target_period",
        header: "Period / Docs",
        render: (task) => (
          <div className="space-y-0.5 text-xs">
            <span className="font-mono text-text-primary">
              {task.target_period ?? "—"}
            </span>
            <div className="text-[11px] text-text-muted">
              {task.document_ids.length} document
              {task.document_ids.length === 1 ? "" : "s"}
            </div>
          </div>
        ),
      },
      {
        key: "status",
        header: "Status",
        render: (task) => (
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge status={task.status} />
            {task.cancel_requested && <Badge tone="cancelled" label="cancel requested" />}
          </div>
        ),
      },
      {
        key: "attempts",
        header: "Attempts",
        align: "right",
        render: (task) => (
          <span className="font-mono text-xs tabular-nums text-text-secondary">
            {task.attempt_count ?? 0}
          </span>
        ),
      },
      {
        key: "summary",
        header: "Summary / Error",
        render: (task) => (
          <p className="max-w-xs truncate text-xs text-text-secondary">
            {task.error_message
              ? `${task.error_code ?? "ERROR"}: ${task.error_message}`
              : (task.summary ?? task.message ?? "Queued for supervisor planning")}
          </p>
        ),
      },
      {
        key: "action",
        header: "",
        align: "right",
        render: (task) => (
          <Link
            to={`/tasks/${task.id}`}
            className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 font-mono text-[11px] font-medium text-text-primary hover:bg-surface-hover"
          >
            Inspect →
          </Link>
        ),
      },
    ],
    [],
  );

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Workflow Execution"
        title="Tasks & Agent Runs"
        description="Launch persisted AI workflows linked to uploaded documents, filter by execution status, and inspect live timelines, agent runs, and tool calls."
        actions={
          <Button
            variant="secondary"
            size="sm"
            disabled={tasksQuery.isFetching}
            onClick={() => void tasksQuery.refetch()}
          >
            {tasksQuery.isFetching ? "Refreshing..." : "Refresh List"}
          </Button>
        }
      />

      {createMutation.error && (
        <ErrorBanner
          title="Task launch failed"
          {...describeError(createMutation.error)}
        />
      )}
      {tasksQuery.error && (
        <ErrorBanner title="Could not load tasks" {...describeError(tasksQuery.error)} />
      )}

      {/* Create Task Card */}
      <Card
        title="Launch New Task"
        subtitle="Creates a queued job processed by the persistent Supervisor worker."
        surface={2}
      >
        <div className="grid gap-4 lg:grid-cols-3">
          <div>
            <label
              htmlFor={typeSelectId}
              className="mb-1.5 block font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-muted"
            >
              Workflow Type
            </label>
            <select
              id={typeSelectId}
              value={launchType}
              onChange={(e) => setLaunchType(e.target.value as TaskType)}
              className="h-9 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs text-text-primary focus:border-border-focus focus:outline-none"
            >
              {TASK_TYPE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          <div className="lg:col-span-2">
            <label
              htmlFor={messageInputId}
              className="mb-1.5 block font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-muted"
            >
              Instructions / Notes (optional)
            </label>
            <input
              id={messageInputId}
              type="text"
              value={launchMessage}
              onChange={(e) => setLaunchMessage(e.target.value)}
              placeholder="e.g. Run monthly close for October bills and bank statement"
              className="h-9 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs text-text-primary focus:border-border-focus focus:outline-none"
            />
          </div>
        </div>

        <div className="mt-4 border-t border-border-subtle pt-4">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-muted">
              Attach Uploaded Documents ({selectedDocumentIds.length} selected)
            </span>
            <Link
              to="/documents"
              className="text-xs font-medium text-brand-forest hover:underline"
            >
              Upload more files →
            </Link>
          </div>
          {availableDocuments.length === 0 ? (
            <p className="text-xs text-text-secondary">
              No documents available yet. You can still start a task without pre-attached
              documents.
            </p>
          ) : (
            <div className="grid max-h-40 gap-2 overflow-y-auto rounded-[var(--radius-control)] border border-border-subtle bg-surface-1 p-2.5 sm:grid-cols-2 lg:grid-cols-3">
              {availableDocuments.map((doc) => {
                const checked = selectedDocumentIds.includes(doc.id);
                return (
                  <label
                    key={doc.id}
                    className={`flex cursor-pointer items-center gap-2 rounded-[var(--radius-badge)] border px-2.5 py-1.5 text-xs ${
                      checked
                        ? "border-brand-forest bg-surface-2 font-medium text-text-primary"
                        : "border-transparent text-text-secondary hover:bg-surface-hover"
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleDocSelection(doc.id)}
                      className="rounded border-border-default"
                    />
                    <span className="truncate">
                      {doc.original_filename ?? doc.filename ?? doc.id.slice(0, 12)}
                    </span>
                    <span className="ml-auto font-mono text-[10px] text-text-muted">
                      {doc.kind}
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </div>

        <div className="mt-4 flex justify-end">
          <Button
            variant="primary"
            disabled={createMutation.isPending}
            onClick={() => createMutation.mutate()}
          >
            {createMutation.isPending ? "Launching..." : "Create & Open Task"}
          </Button>
        </div>
      </Card>

      {/* Filter Bar + Table */}
      <Card
        title="Workflow History"
        subtitle={`Showing ${tasks.length} of ${total} persisted tasks`}
        surface={1}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <select
              id={filterTypeId}
              aria-label="Filter by task type"
              value={typeFilter}
              onChange={(e) => {
                setTypeFilter(e.target.value as "all" | TaskType);
                setOffset(0);
              }}
              className="h-8 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2 text-xs text-text-primary"
            >
              <option value="all">All Types</option>
              {TASK_TYPE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
            <select
              id={filterStatusId}
              aria-label="Filter by task status"
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value as "all" | TaskStatus);
                setOffset(0);
              }}
              className="h-8 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2 text-xs text-text-primary"
            >
              {TASK_STATUS_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        }
      >
        {tasksQuery.isLoading ? (
          <div className="py-10">
            <Spinner label="Loading tasks..." />
          </div>
        ) : tasks.length === 0 ? (
          <EmptyState
            title="No matching tasks found"
            description="Adjust filters above or launch a new task to see live workflow execution."
          />
        ) : (
          <div className="space-y-4">
            <Table
              columns={columns}
              rows={tasks}
              getRowKey={(task) => task.id}
              onRowClick={(task) => navigate(`/tasks/${task.id}`)}
            />
            <div className="flex items-center justify-between border-t border-border-subtle pt-3 text-xs text-text-secondary">
              <span>
                Range {total === 0 ? 0 : offset + 1}–{offset + tasks.length} of {total}
              </span>
              <div className="flex items-center gap-2">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={!hasPrev}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_LIMIT))}
                >
                  Previous
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={!hasNext}
                  onClick={() => setOffset(offset + PAGE_LIMIT)}
                >
                  Next
                </Button>
              </div>
            </div>
          </div>
        )}
      </Card>
    </div>
  );
}
