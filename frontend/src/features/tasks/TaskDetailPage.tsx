import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  Spinner,
} from "../../components/ui";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  cancelTask,
  decideReview,
  getTask,
  listReviews,
  useTaskEvents,
} from "../../lib/api";
import type { ReviewDecisionOutcome, TaskStatus } from "../../types/api";

const CANCELLABLE = new Set<TaskStatus>([
  "queued",
  "planning",
  "running",
  "waiting_input",
  "waiting_approval",
  "verifying",
]);

function formatIsoTime(ts: string): string {
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return ts;
  return date.toISOString().replace("T", " ").slice(0, 19) + " UTC";
}

export function TaskDetailPage() {
  const { taskId = "" } = useParams<{ taskId: string }>();
  const queryClient = useQueryClient();
  const [actionError, setActionError] = useState<string | null>(null);

  const taskQuery = useQuery({
    queryKey: ["task", taskId],
    enabled: Boolean(taskId),
    queryFn: () => getTask(taskId),
  });

  const reviewsQuery = useQuery({
    queryKey: ["reviews", { taskId }],
    enabled: Boolean(taskId),
    queryFn: () => listReviews({ task_id: taskId, limit: 50, offset: 0 }),
  });

  const {
    events,
    latestStatus,
    connectionState,
    reconnectCount,
    error: sseError,
  } = useTaskEvents(taskId, {
    enabled: Boolean(taskId) && !taskQuery.isError,
    onStatusTransition: () => {
      void queryClient.invalidateQueries({ queryKey: ["task", taskId] });
    },
    onReviewRequired: () => {
      void queryClient.invalidateQueries({ queryKey: ["reviews", { taskId }] });
    },
  });

  const cancelMutation = useMutation({
    mutationFn: () => cancelTask(taskId),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["task", taskId] });
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "Failed to cancel task.");
    },
  });

  const inlineDecideMutation = useMutation({
    mutationFn: ({
      reviewId,
      status,
    }: {
      reviewId: string;
      status: ReviewDecisionOutcome;
    }) => decideReview(reviewId, { status }),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["reviews", { taskId }] });
      void queryClient.invalidateQueries({ queryKey: ["reviews"] });
      void queryClient.invalidateQueries({ queryKey: ["task", taskId] });
    },
    onError: (err) => {
      setActionError(
        err instanceof Error ? err.message : "Could not record review decision.",
      );
    },
  });

  if (taskQuery.isLoading) {
    return (
      <div className="mx-auto flex w-full max-w-[1160px] items-center gap-2 py-8 text-xs text-text-secondary">
        <Spinner label="Loading task detail" />
        <span>Loading task {taskId}...</span>
      </div>
    );
  }

  if (taskQuery.isError || !taskQuery.data) {
    return (
      <div className="mx-auto w-full max-w-[960px] space-y-4">
        <Link
          to="/tasks"
          className="inline-flex items-center gap-1.5 font-mono text-xs text-text-secondary hover:text-text-primary"
        >
          ← Back to Tasks
        </Link>
        <ErrorBanner
          title={`Task ${taskId} could not be loaded`}
          message={
            taskQuery.error instanceof Error ? taskQuery.error.message : "Task not found."
          }
        />
      </div>
    );
  }

  const task = taskQuery.data;
  const effectiveStatus = latestStatus ?? task.status;
  const canCancel = CANCELLABLE.has(effectiveStatus);
  const taskReviews = reviewsQuery.data?.items ?? [];

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link
          to="/tasks"
          className="inline-flex items-center gap-1.5 font-mono text-xs text-text-secondary hover:text-text-primary"
        >
          ← Back to Tasks
        </Link>
        <div className="flex items-center gap-2 font-mono text-[11px] text-text-metadata">
          <span>SSE Stream:</span>
          <Badge
            tone={
              connectionState === "error"
                ? "danger"
                : connectionState === "reconnecting"
                  ? "warning"
                  : connectionState === "connected"
                    ? "success"
                    : "neutral"
            }
            label={
              reconnectCount > 0
                ? `${connectionState} (retries: ${reconnectCount})`
                : connectionState
            }
          />
        </div>
      </div>

      <PageHeader
        eyebrow={`Task · ${task.type}${task.period ? ` · ${task.period}` : ""}`}
        title={`Task ${task.id}`}
        description={task.summary ?? task.message ?? "Autonomous RELAY task execution"}
        badge={<Badge status={effectiveStatus} />}
        actions={
          canCancel ? (
            <Button
              variant="danger"
              size="md"
              disabled={cancelMutation.isPending}
              onClick={() => cancelMutation.mutate()}
            >
              {cancelMutation.isPending ? "Cancelling..." : "Cancel task"}
            </Button>
          ) : undefined
        }
      />

      {actionError && (
        <ErrorBanner
          title="Task action failed"
          message={actionError}
          onDismiss={() => setActionError(null)}
        />
      )}

      {sseError && (
        <ErrorBanner
          tone="warning"
          title="Live event stream interrupted"
          message={sseError.message}
        />
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start">
        {/* Live Agent Activity Timeline */}
        <section
          aria-labelledby="agent-activity-timeline-heading"
          className="lg:col-span-7"
        >
          <Card
            title="Agent Activity Timeline"
            subtitle="Live execution stream fed by authenticated fetch SSE (GET /api/v1/tasks/{id}/events)."
            surface="elevated"
          >
            <h2 id="agent-activity-timeline-heading" className="sr-only">
              Agent Activity Timeline
            </h2>

            {events.length === 0 ? (
              <EmptyState
                badgeLabel={connectionState}
                title="Waiting for task events"
                description="Events emitted by Supervisor, Intake, Bookkeeping, Tax, and Verifier will stream here in chronological order."
                className="py-8"
              />
            ) : (
              <ol className="relative space-y-3 border-l border-border-default pl-4">
                {events.map((evt) => (
                  <li
                    key={evt.id}
                    className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge tone="forest" label={evt.event} showDot={false} />
                        {evt.payload.agent_name && (
                          <Badge
                            tone="info"
                            label={`agent: ${evt.payload.agent_name}`}
                            showDot={false}
                          />
                        )}
                        {evt.payload.tool_name && (
                          <Badge
                            tone="neutral"
                            label={`tool: ${evt.payload.tool_name}`}
                            showDot={false}
                          />
                        )}
                        {evt.payload.status && <Badge status={evt.payload.status} />}
                      </div>
                      <time
                        dateTime={evt.payload.timestamp}
                        className="font-mono text-[11px] text-text-metadata"
                      >
                        {formatIsoTime(evt.payload.timestamp)}
                      </time>
                    </div>
                    <p className="mt-2 text-[13px] leading-relaxed text-text-primary">
                      {evt.payload.message}
                    </p>
                    {evt.payload.plan && evt.payload.plan.length > 0 && (
                      <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px] text-text-metadata">
                        <span>Plan:</span>
                        {evt.payload.plan.map((step) => (
                          <span
                            key={step}
                            className="rounded-[var(--radius-badge)] border border-border-default bg-surface-elevated px-1.5 py-0.5"
                          >
                            {step}
                          </span>
                        ))}
                      </div>
                    )}
                  </li>
                ))}
              </ol>
            )}
          </Card>
        </section>

        {/* Inline Review Items + Simulated Actions */}
        <div className="space-y-6 lg:col-span-5">
          <Card
            title="Inline Review Items"
            subtitle="Human judgment gates raised for this task."
            surface="clay"
          >
            {reviewsQuery.isLoading ? (
              <div className="flex items-center gap-2 py-4 text-xs text-text-secondary">
                <Spinner label="Loading reviews" />
                <span>Checking pending reviews...</span>
              </div>
            ) : taskReviews.length === 0 ? (
              <EmptyState
                badgeLabel="0 Review Items"
                title="No review items attached"
                description="When an agent triggers a human-approval threshold, its review dossier appears inline here."
                className="py-6"
              />
            ) : (
              <ul className="space-y-3">
                {taskReviews.map((review) => (
                  <li
                    key={review.id}
                    className="space-y-2.5 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-3.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono text-xs font-medium text-brand-forest">
                        {review.kind}
                      </span>
                      <Badge
                        tone={
                          review.status === "pending"
                            ? "warning"
                            : review.status === "approved" || review.status === "modified"
                              ? "success"
                              : "danger"
                        }
                        label={review.status}
                      />
                    </div>
                    <p className="text-xs leading-relaxed text-text-primary">
                      {review.summary}
                    </p>
                    <p className="rounded-[var(--radius-badge)] bg-surface-1 px-2.5 py-1.5 text-[11.5px] text-text-secondary">
                      Suggested: {review.suggested_action}
                    </p>

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <Link
                        to={`/reviews/${review.id}`}
                        className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-2.5 font-mono text-[11px] font-medium text-text-primary hover:bg-surface-hover"
                      >
                        Inspect evidence →
                      </Link>
                      {review.status === "pending" && (
                        <>
                          <Button
                            variant="primary"
                            size="sm"
                            disabled={inlineDecideMutation.isPending}
                            onClick={() =>
                              inlineDecideMutation.mutate({
                                reviewId: review.id,
                                status: "approved",
                              })
                            }
                          >
                            Approve
                          </Button>
                          <Button
                            variant="danger"
                            size="sm"
                            disabled={inlineDecideMutation.isPending}
                            onClick={() =>
                              inlineDecideMutation.mutate({
                                reviewId: review.id,
                                status: "rejected",
                              })
                            }
                          >
                            Reject
                          </Button>
                        </>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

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
    </div>
  );
}
