import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  PageHeader,
  Spinner,
} from "../../components/ui";
import { useUserProfile } from "../../hooks/useUserProfile";
import {
  cancelTask,
  describeError,
  getTask,
  listReviewQueue,
  listTaskAgentRuns,
  listTaskToolExecutions,
  useTaskEvents,
} from "../../lib/api";
import type { TaskStatus } from "../../types/api";

const TERMINAL = new Set<TaskStatus>(["completed", "failed", "cancelled"]);
const CANCELLABLE = new Set<TaskStatus>([
  "queued",
  "planning",
  "running",
  "waiting_input",
  "waiting_approval",
  "verifying",
]);

export function TaskDetailPage() {
  const { taskId = "" } = useParams();
  const { role, user, selectedOrganizationId } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const { preferences } = useUserProfile();
  const queryClient = useQueryClient();
  const [confirmCancelOpen, setConfirmCancelOpen] = useState(false);
  const timelineEndRef = useRef<HTMLDivElement>(null);

  const taskQuery = useQuery({
    queryKey: ["tasks", "detail", taskId, organizationId],
    queryFn: () => getTask(taskId, { organizationId }),
    enabled: Boolean(taskId),
  });

  const agentRunsQuery = useQuery({
    queryKey: ["tasks", "runs", taskId, organizationId],
    queryFn: () => listTaskAgentRuns(taskId, { organizationId }),
    enabled: Boolean(taskId),
  });

  const toolExecutionsQuery = useQuery({
    queryKey: ["tasks", "tools", taskId, organizationId],
    queryFn: () => listTaskToolExecutions(taskId, { organizationId }),
    enabled: Boolean(taskId),
  });

  const reviewsQuery = useQuery({
    queryKey: ["reviews", "by-task", taskId, organizationId],
    queryFn: () =>
      listReviewQueue(
        { task_id: taskId, limit: 50, organization_id: organizationId },
        { organizationId },
      ),
    enabled: Boolean(taskId),
  });

  const task = taskQuery.data;
  const isTerminal = task ? TERMINAL.has(task.status) : false;

  const {
    events,
    latestStatus,
    connectionState,
    reconnectCount,
    error: sseError,
  } = useTaskEvents(taskId, {
    enabled: Boolean(taskId),
    follow: !isTerminal,
    organizationId,
    onStatusTransition: () => {
      void queryClient.invalidateQueries({ queryKey: ["tasks", "detail", taskId] });
      void queryClient.invalidateQueries({ queryKey: ["tasks", "runs", taskId] });
      void queryClient.invalidateQueries({ queryKey: ["tasks", "tools", taskId] });
      void queryClient.invalidateQueries({ queryKey: ["reviews", "by-task", taskId] });
    },
    onReviewRequired: () => {
      void queryClient.invalidateQueries({ queryKey: ["reviews", "by-task", taskId] });
      void queryClient.invalidateQueries({ queryKey: ["tasks", "detail", taskId] });
    },
  });

  useEffect(() => {
    if (!preferences.auto_scroll_sse_logs || events.length === 0) return;
    const node = timelineEndRef.current;
    if (node && typeof node.scrollIntoView === "function") {
      node.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }, [events.length, preferences.auto_scroll_sse_logs]);

  const cancelMutation = useMutation({
    mutationFn: () => cancelTask(taskId, { organizationId }),
    onSuccess: () => {
      setConfirmCancelOpen(false);
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
      void queryClient.invalidateQueries({ queryKey: ["tasks", "detail", taskId] });
    },
  });

  if (taskQuery.isLoading) {
    return <Spinner size="lg" label="Loading task execution details..." />;
  }

  if (taskQuery.error || !task) {
    return (
      <div className="space-y-4">
        <PageHeader
          eyebrow="Workflow Run"
          title="Task Not Found"
          actions={
            <Link
              to="/tasks"
              className="text-xs font-medium text-brand-forest hover:underline"
            >
              ← Back to Tasks
            </Link>
          }
        />
        <ErrorBanner
          title="Failed to load task"
          {...describeError(taskQuery.error ?? new Error("Task could not be loaded"))}
        />
      </div>
    );
  }

  const effectiveStatus = latestStatus ?? task.status;
  const reviews = Array.isArray(reviewsQuery.data?.items) ? reviewsQuery.data.items : [];
  const agentRuns = Array.isArray(agentRunsQuery.data) ? agentRunsQuery.data : [];
  const toolExecutions = Array.isArray(toolExecutionsQuery.data)
    ? toolExecutionsQuery.data
    : [];

  const openInfoRequest = reviews.find((r) => r.status === "information_requested");
  const pendingApprovalReview = reviews.find(
    (r) => r.status === "pending" || r.status === "claimed",
  );

  const canRequestCancel = CANCELLABLE.has(effectiveStatus) && !task.cancel_requested;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Workflow Run"
        title={task.type}
        description={task.summary ?? task.message ?? "Live AI task execution timeline"}
        badge={
          <div className="flex flex-wrap items-center gap-2">
            <Badge status={effectiveStatus} />
            {task.cancel_requested && <Badge tone="cancelled" label="cancel_requested" />}
            <Badge
              tone={
                connectionState === "connected"
                  ? "success"
                  : connectionState === "reconnecting" || connectionState === "paused"
                    ? "warning"
                    : "neutral"
              }
              label={`SSE: ${connectionState}${reconnectCount > 0 ? ` (${reconnectCount})` : ""}`}
            />
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                void taskQuery.refetch();
                void agentRunsQuery.refetch();
                void toolExecutionsQuery.refetch();
                void reviewsQuery.refetch();
              }}
            >
              Refresh
            </Button>
            {canRequestCancel && (
              <Button
                variant="danger"
                size="sm"
                disabled={cancelMutation.isPending}
                onClick={() => setConfirmCancelOpen(true)}
              >
                {cancelMutation.isPending ? "Cancelling..." : "Request Cancel"}
              </Button>
            )}
          </div>
        }
      />

      {cancelMutation.error && (
        <ErrorBanner
          title="Task cancellation failed"
          {...describeError(cancelMutation.error)}
        />
      )}
      {sseError && <ErrorBanner title="SSE stream notice" {...describeError(sseError)} />}

      {/* Pause / Terminal Status Banners */}
      {effectiveStatus === "waiting_input" && (
        <div
          role="region"
          aria-label="Customer information requested"
          className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-panel)] border border-warning-border bg-section-ochre/65 px-4 py-3 text-xs text-text-primary"
        >
          <span>
            This workflow is paused (<code>waiting_input</code>) awaiting customer
            clarification or missing documents.
          </span>
          <Link
            to={openInfoRequest ? `/requests/${openInfoRequest.id}` : "/requests"}
            className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-warning-border bg-surface-1 px-3 font-medium text-text-primary hover:bg-surface-hover"
          >
            Respond to Info Request →
          </Link>
        </div>
      )}

      {effectiveStatus === "waiting_approval" && (
        <div
          role="region"
          aria-label="Human approval required"
          className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-panel)] border border-border-default bg-section-mist/70 px-4 py-3 text-xs text-text-primary"
        >
          <span>
            This workflow is paused (<code>waiting_approval</code>) awaiting human
            reviewer sign-off on consequential actions.
          </span>
          {role !== "client" && (
            <Link
              to={
                pendingApprovalReview
                  ? `/reviews/${pendingApprovalReview.id}`
                  : "/reviews"
              }
              className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 font-medium text-text-primary hover:bg-surface-hover"
            >
              Open Review Workspace →
            </Link>
          )}
        </div>
      )}

      {effectiveStatus === "failed" && (
        <div
          role="alert"
          className="rounded-[var(--radius-panel)] border border-danger/45 bg-danger/8 px-4 py-3 text-xs text-danger"
        >
          <div className="font-semibold">
            Workflow Failed {task.error_code ? `(${task.error_code})` : ""}
          </div>
          <p className="mt-1">
            {task.error_message ??
              "The worker encountered an unrecoverable error during execution."}
          </p>
        </div>
      )}

      {/* Metadata Strip */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card title="Task ID" surface={2}>
          <p className="break-all font-mono text-[11px] text-text-primary">{task.id}</p>
        </Card>
        <Card title="Target Period" surface={2}>
          <p className="font-mono text-sm font-semibold text-text-primary">
            {task.target_period ?? "Auto-detected / N/A"}
          </p>
        </Card>
        <Card title="Attempts" surface={2}>
          <p className="font-mono text-sm font-semibold tabular-nums text-text-primary">
            {task.attempt_count ?? 0}
          </p>
        </Card>
        <Card title="Linked Documents" surface={2}>
          {task.document_ids.length === 0 ? (
            <p className="text-xs text-text-muted">None attached</p>
          ) : (
            <div className="flex flex-wrap gap-1.5">
              {task.document_ids.map((docId) => (
                <Link
                  key={docId}
                  to={`/documents/${docId}`}
                  className="inline-flex items-center rounded-[var(--radius-badge)] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10.5px] text-brand-forest hover:underline"
                >
                  {docId.slice(0, 8)}
                </Link>
              ))}
            </div>
          )}
        </Card>
      </div>

      {/* Main Content Grid */}
      <div className="grid gap-6 lg:grid-cols-3">
        {/* Timeline + Agent Runs + Tool Executions */}
        <div className="min-w-0 space-y-6 lg:col-span-2">
          <Card
            title="Live SSE Execution Timeline"
            subtitle="Authenticated fetch stream with cursor replay (`Last-Event-ID`)."
            surface={1}
          >
            {events.length === 0 ? (
              <EmptyState
                title={
                  isTerminal ? "No stored stream events" : "Waiting for worker events..."
                }
                description="Events emitted by the persistent worker and domain agents appear chronologically here."
              />
            ) : (
              <ol className="space-y-2.5">
                {events.map((evt) => (
                  <li
                    key={evt.id}
                    className="rounded-[var(--radius-control)] border border-border-subtle bg-surface-2 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Badge tone="info" label={evt.event} />
                        {evt.payload.agent_name && (
                          <span className="font-mono text-[11px] font-medium text-text-primary">
                            {evt.payload.agent_name}
                          </span>
                        )}
                        {evt.payload.tool_name && (
                          <span className="font-mono text-[11px] text-brand-forest">
                            → {evt.payload.tool_name}
                          </span>
                        )}
                      </div>
                      <span className="font-mono text-[10.5px] text-text-muted">
                        #{evt.id} · {new Date(evt.created_at).toLocaleTimeString("en-IN")}
                      </span>
                    </div>
                    <p className="mt-1.5 break-words text-text-secondary">
                      {evt.payload.message || JSON.stringify(evt.data)}
                    </p>
                  </li>
                ))}
              </ol>
            )}
            <div ref={timelineEndRef} aria-hidden="true" />
          </Card>

          {/* Agent Runs */}
          <Card
            title="Agent Runs"
            subtitle="Recorded execution steps from Supervisor, domain agents, and Verifier."
            surface={1}
          >
            {agentRunsQuery.isLoading ? (
              <Spinner size="sm" label="Loading agent runs..." />
            ) : agentRuns.length === 0 ? (
              <p className="text-xs text-text-secondary">
                No agent runs recorded yet for this task.
              </p>
            ) : (
              <ul className="space-y-3">
                {agentRuns.map((run) => (
                  <li
                    key={run.id}
                    className="rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-semibold text-text-primary">
                          {run.agent_name}
                        </span>
                        {run.step_name && (
                          <span className="text-text-muted">({run.step_name})</span>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Badge
                          tone={
                            run.status === "completed"
                              ? "success"
                              : run.status === "failed"
                                ? "danger"
                                : "info"
                          }
                          label={run.status}
                        />
                        <Badge
                          tone="neutral"
                          label={`conf: ${(run.confidence * 100).toFixed(0)}%`}
                        />
                        <Badge tone="neutral" label={run.llm_mode} />
                      </div>
                    </div>
                    {run.error_message && (
                      <p className="mt-1.5 text-danger">
                        {run.error_code ?? "ERR"}: {run.error_message}
                      </p>
                    )}
                    {run.output_result && (
                      <pre className="mt-2 max-h-40 overflow-auto rounded bg-surface-1 p-2 font-mono text-[10.5px] text-text-secondary">
                        {JSON.stringify(run.output_result, null, 2)}
                      </pre>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Card>

          {/* Tool Executions */}
          <Card
            title="Tool Executions"
            subtitle="Every tool call routed through the centralized Tool Executor."
            surface={1}
          >
            {toolExecutionsQuery.isLoading ? (
              <Spinner size="sm" label="Loading tool executions..." />
            ) : toolExecutions.length === 0 ? (
              <p className="text-xs text-text-secondary">
                No tool executions recorded yet.
              </p>
            ) : (
              <ul className="space-y-3">
                {toolExecutions.map((tool) => (
                  <li
                    key={tool.id}
                    className="rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-semibold text-text-primary">
                          {tool.tool_name}
                        </span>
                        {tool.agent_name && (
                          <span className="text-text-muted">by {tool.agent_name}</span>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Badge
                          tone={
                            tool.risk_level === "consequential"
                              ? "warning"
                              : tool.risk_level === "write"
                                ? "info"
                                : "neutral"
                          }
                          label={tool.risk_level}
                        />
                        <Badge
                          tone={
                            tool.status === "succeeded" || tool.status === "completed"
                              ? "success"
                              : tool.status === "failed"
                                ? "danger"
                                : "info"
                          }
                          label={tool.status}
                        />
                        {tool.idempotent_replay && (
                          <Badge tone="neutral" label="replay" />
                        )}
                      </div>
                    </div>
                    {tool.error_message && (
                      <p className="mt-1.5 text-danger">
                        {tool.error_code ?? "ERR"}: {tool.error_message}
                      </p>
                    )}
                    {tool.output_summary && (
                      <pre className="mt-2 max-h-36 overflow-auto rounded bg-surface-1 p-2 font-mono text-[10.5px] text-text-secondary">
                        {JSON.stringify(tool.output_summary, null, 2)}
                      </pre>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>

        {/* Right sidebar: Reviews + Plan + Summary Output + Simulated Actions */}
        <div className="min-w-0 space-y-6">
          <Card
            title="Human Reviews & Info Requests"
            subtitle="Canonical HITL gates tied to this task."
            surface={2}
          >
            {reviewsQuery.isLoading ? (
              <Spinner size="sm" label="Checking review gates..." />
            ) : reviews.length === 0 ? (
              <p className="text-xs text-text-secondary">
                No human review gates triggered for this task yet.
              </p>
            ) : (
              <ul className="space-y-3">
                {reviews.map((review) => (
                  <li
                    key={review.id}
                    className="space-y-2 rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <span className="text-xs font-semibold text-text-primary">
                          {review.title}
                        </span>
                        <div className="font-mono text-[10.5px] text-text-muted">
                          {review.kind}
                        </div>
                      </div>
                      <Badge
                        tone={
                          review.status === "pending" ||
                          review.status === "information_requested"
                            ? "warning"
                            : review.status === "approved" ||
                                review.status === "modified" ||
                                review.status === "consumed"
                              ? "success"
                              : "danger"
                        }
                        label={review.status}
                      />
                    </div>
                    <p className="text-xs leading-relaxed text-text-secondary">
                      {review.summary}
                    </p>
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      {review.status === "information_requested" ? (
                        <Link
                          to={`/requests/${review.id}`}
                          className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-warning-border bg-section-ochre/65 px-2.5 font-mono text-[11px] font-medium text-text-primary hover:opacity-90"
                        >
                          Open Customer Request →
                        </Link>
                      ) : role !== "client" ? (
                        <Link
                          to={`/reviews/${review.id}`}
                          className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-2 px-2.5 font-mono text-[11px] font-medium text-text-primary hover:bg-surface-hover"
                        >
                          Inspect in Review Workspace →
                        </Link>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          {task.plan && (
            <Card title="Supervisor Plan" surface={2}>
              <pre className="max-h-60 overflow-auto font-mono text-[11px] text-text-secondary">
                {JSON.stringify(task.plan, null, 2)}
              </pre>
            </Card>
          )}

          {task.summary_output && (
            <Card title="Structured Output Summary" surface={2}>
              <pre className="max-h-60 overflow-auto font-mono text-[11px] text-text-secondary">
                {JSON.stringify(task.summary_output, null, 2)}
              </pre>
            </Card>
          )}

          {task.simulated_actions && task.simulated_actions.length > 0 && (
            <Card
              title="Simulated External Actions"
              subtitle="Recorded side effects (no live filing or messaging)."
              surface={2}
            >
              <ul className="space-y-2 text-xs">
                {task.simulated_actions.map((action) => (
                  <li
                    key={action.id}
                    className="rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-3"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono font-medium text-text-primary">
                        {action.kind}
                      </span>
                      <Badge tone="success" label={action.status} />
                    </div>
                    <pre className="mt-2 overflow-x-auto font-mono text-[11px] text-text-secondary">
                      {JSON.stringify(action.payload, null, 2)}
                    </pre>
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={confirmCancelOpen}
        title="Request Task Cancellation?"
        description="This marks the persistent task as cancel_requested so the worker halts cleanly at the next safe checkpoint."
        confirmLabel="Confirm Cancellation"
        confirmVariant="danger"
        isPending={cancelMutation.isPending}
        onCancel={() => setConfirmCancelOpen(false)}
        onConfirm={() => cancelMutation.mutate()}
      />
    </div>
  );
}
