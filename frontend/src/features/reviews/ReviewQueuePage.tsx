import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";
import {
  Badge,
  Card,
  PageHeader,
  Spinner,
  Table,
  type TableColumn,
} from "../../components/ui";
import { ErrorBanner } from "../../components/ErrorBanner";
import { listReviews } from "../../lib/api";
import type { ReviewItem, ReviewStatus } from "../../types/api";

const REVIEW_TONE: Record<ReviewStatus, "warning" | "success" | "danger" | "info"> = {
  pending: "warning",
  approved: "success",
  modified: "info",
  rejected: "danger",
};

export function ReviewQueuePage() {
  const navigate = useNavigate();
  const [statusFilter, setStatusFilter] = useState<"all" | ReviewStatus>("pending");

  const reviewsQuery = useQuery({
    queryKey: ["reviews", { status: statusFilter }],
    queryFn: () =>
      listReviews({
        limit: 50,
        offset: 0,
        status: statusFilter === "all" ? undefined : statusFilter,
      }),
  });

  const columns: readonly TableColumn<ReviewItem>[] = [
    {
      key: "id",
      header: "Review ID",
      render: (row) => (
        <span className="font-mono text-xs font-medium text-brand-forest">{row.id}</span>
      ),
    },
    {
      key: "kind",
      header: "Rule / Gate",
      render: (row) => (
        <span className="font-mono text-xs text-text-primary">{row.kind}</span>
      ),
    },
    {
      key: "status",
      header: "Status",
      render: (row) => <Badge tone={REVIEW_TONE[row.status]} label={row.status} />,
    },
    {
      key: "summary",
      header: "Summary",
      render: (row) => (
        <span className="line-clamp-1 max-w-lg text-xs text-text-secondary">
          {row.summary}
        </span>
      ),
    },
    {
      key: "task",
      header: "Task",
      render: (row) => (
        <span className="font-mono text-xs text-text-metadata">{row.task_id}</span>
      ),
    },
  ];

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10">
      <PageHeader
        eyebrow="Human-in-the-Loop Governance"
        title="Review Queue"
        description="Inspect agent evidence, review deterministic threshold escalations, and approve, reject, or edit-and-approve consequential actions."
      />

      <Card surface="elevated">
        <div className="space-y-4">
          <div className="flex flex-wrap gap-1.5" aria-label="Filter reviews">
            {(["pending", "all", "approved", "modified", "rejected"] as const).map(
              (status) => (
                <button
                  key={status}
                  type="button"
                  aria-pressed={statusFilter === status}
                  onClick={() => setStatusFilter(status)}
                  className={`rounded-[var(--radius-badge)] border px-2.5 py-1 font-mono text-[11px] capitalize ${
                    statusFilter === status
                      ? "border-brand-forest bg-brand-forest text-on-deep"
                      : "border-border-default bg-surface-1 text-text-secondary hover:bg-surface-hover"
                  }`}
                >
                  {status}
                </button>
              ),
            )}
          </div>

          {reviewsQuery.isLoading ? (
            <div className="flex items-center gap-2 py-6 text-xs text-text-secondary">
              <Spinner label="Loading review queue" />
              <span>Loading review items...</span>
            </div>
          ) : reviewsQuery.isError ? (
            <ErrorBanner
              title="Failed to load review queue"
              message={
                reviewsQuery.error instanceof Error
                  ? reviewsQuery.error.message
                  : "Unable to query GET /api/v1/reviews."
              }
              onRetry={() => void reviewsQuery.refetch()}
            />
          ) : (
            <Table
              ariaLabel="Review queue"
              columns={columns}
              rows={reviewsQuery.data?.items ?? []}
              getRowKey={(row) => row.id}
              onRowClick={(row) => navigate(`/reviews/${row.id}`)}
              emptyMessage="No review items match this filter."
            />
          )}
        </div>
      </Card>
    </div>
  );
}
