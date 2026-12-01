import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { Badge, Button, Card, PageHeader, Spinner } from "../../components/ui";
import { ErrorBanner } from "../../components/ErrorBanner";
import { decideReview, getReview } from "../../lib/api";
import type { ReviewDecisionOutcome } from "../../types/api";

export function ReviewDetailPage() {
  const { reviewId = "" } = useParams<{ reviewId: string }>();
  const queryClient = useQueryClient();

  const [notes, setNotes] = useState("");
  const [editedAction, setEditedAction] = useState("");
  const [decisionError, setDecisionError] = useState<string | null>(null);

  const reviewQuery = useQuery({
    queryKey: ["review", reviewId],
    enabled: Boolean(reviewId),
    queryFn: () => getReview(reviewId),
  });

  const decideMutation = useMutation({
    mutationFn: (outcome: ReviewDecisionOutcome) =>
      decideReview(reviewId, {
        status: outcome,
        notes: notes.trim() || undefined,
        decision:
          outcome === "modified"
            ? {
                edited_instruction:
                  editedAction.trim() || reviewQuery.data?.suggested_action,
              }
            : undefined,
      }),
    onSuccess: () => {
      setDecisionError(null);
      void queryClient.invalidateQueries({ queryKey: ["review", reviewId] });
      void queryClient.invalidateQueries({ queryKey: ["reviews"] });
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
    },
    onError: (err) => {
      setDecisionError(
        err instanceof Error ? err.message : "Failed to record review decision.",
      );
    },
  });

  if (reviewQuery.isLoading) {
    return (
      <div className="mx-auto flex w-full max-w-[960px] items-center gap-2 py-8 text-xs text-text-secondary">
        <Spinner label="Loading review item" />
        <span>Loading review {reviewId}...</span>
      </div>
    );
  }

  if (reviewQuery.isError || !reviewQuery.data) {
    return (
      <div className="mx-auto w-full max-w-[960px] space-y-4">
        <Link
          to="/reviews"
          className="inline-flex items-center gap-1.5 font-mono text-xs text-text-secondary hover:text-text-primary"
        >
          ← Back to Review Queue
        </Link>
        <ErrorBanner
          title={`Review ${reviewId} unavailable`}
          message={
            reviewQuery.error instanceof Error
              ? reviewQuery.error.message
              : "Review item not found."
          }
        />
      </div>
    );
  }

  const review = reviewQuery.data;
  const isPending = review.status === "pending";

  return (
    <div className="mx-auto flex w-full max-w-[1040px] min-w-0 flex-col gap-6 pb-10">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link
          to="/reviews"
          className="inline-flex items-center gap-1.5 font-mono text-xs text-text-secondary hover:text-text-primary"
        >
          ← Back to Review Queue
        </Link>
        <Link
          to={`/tasks/${review.task_id}`}
          className="font-mono text-xs font-medium text-brand-forest hover:underline"
        >
          Open Task {review.task_id} →
        </Link>
      </div>

      <PageHeader
        eyebrow={`Review Item · ${review.kind}`}
        title={review.summary}
        description={
          review.client_name
            ? `Client business: ${review.client_name}`
            : `Linked task: ${review.task_id}`
        }
        badge={
          <Badge
            tone={
              review.status === "pending"
                ? "warning"
                : review.status === "rejected"
                  ? "danger"
                  : "success"
            }
            label={review.status}
          />
        }
      />

      {decisionError && (
        <ErrorBanner
          title="Could not submit decision"
          message={decisionError}
          onDismiss={() => setDecisionError(null)}
        />
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <div className="space-y-5 lg:col-span-7">
          <Card
            title="Evidence"
            subtitle="Structured verification payload captured from untrusted inputs."
            surface="elevated"
          >
            <pre className="overflow-x-auto rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3.5 font-mono text-xs leading-relaxed text-text-primary">
              {JSON.stringify(review.evidence, null, 2)}
            </pre>
          </Card>

          <Card
            title="Suggested Action"
            subtitle="Agent recommendation for human decision."
            surface="clay"
          >
            <p className="text-[13.5px] leading-relaxed text-text-primary">
              {review.suggested_action}
            </p>
          </Card>
        </div>

        <div className="lg:col-span-5">
          <Card
            title="Human Decision"
            subtitle="Submit decision via POST /api/v1/reviews/{id}/decide."
            surface="elevated"
          >
            {isPending ? (
              <div className="space-y-4">
                <div className="space-y-1.5">
                  <label
                    htmlFor="review-decision-notes"
                    className="block text-xs font-semibold text-text-primary"
                  >
                    Reviewer Notes
                  </label>
                  <textarea
                    id="review-decision-notes"
                    rows={3}
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    placeholder="Record reason or audit context..."
                    className="w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 p-2.5 text-xs text-text-primary placeholder:text-text-disabled focus:border-brand-forest focus:outline-none focus:ring-2 focus:ring-focus-ring/20"
                  />
                </div>

                <div className="space-y-1.5">
                  <label
                    htmlFor="review-modified-action"
                    className="block text-xs font-semibold text-text-primary"
                  >
                    Override / Edited Action (for Edit-and-Approve)
                  </label>
                  <textarea
                    id="review-modified-action"
                    rows={2}
                    value={editedAction}
                    onChange={(e) => setEditedAction(e.target.value)}
                    placeholder={review.suggested_action}
                    className="w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-2.5 text-xs text-text-primary placeholder:text-text-disabled focus:border-brand-forest focus:outline-none focus:ring-2 focus:ring-focus-ring/20"
                  />
                </div>

                <div className="flex flex-col gap-2 pt-2">
                  <Button
                    variant="primary"
                    size="md"
                    disabled={decideMutation.isPending}
                    onClick={() => decideMutation.mutate("approved")}
                  >
                    Approve
                  </Button>
                  <Button
                    variant="secondary"
                    size="md"
                    disabled={decideMutation.isPending}
                    onClick={() => decideMutation.mutate("modified")}
                  >
                    Edit and approve
                  </Button>
                  <Button
                    variant="danger"
                    size="md"
                    disabled={decideMutation.isPending}
                    onClick={() => decideMutation.mutate("rejected")}
                  >
                    Reject
                  </Button>
                </div>
              </div>
            ) : (
              <div className="space-y-3 text-xs">
                <p className="text-text-secondary">
                  This review item has already been decided as{" "}
                  <strong className="text-text-primary">{review.status}</strong>.
                </p>
                {review.decision && (
                  <pre className="overflow-x-auto rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 font-mono text-[11px] text-text-primary">
                    {JSON.stringify(review.decision, null, 2)}
                  </pre>
                )}
              </div>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}
