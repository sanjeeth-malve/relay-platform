import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  Spinner,
} from "../../components/ui";
import { describeError, listReviewQueue } from "../../lib/api";
import type { ReviewLifecycleStatus } from "../../types/api";

type RequestViewFilter = "open" | "all";

export function RequestsListPage() {
  const { user, role, selectedOrganizationId } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const [filterMode, setFilterMode] = useState<RequestViewFilter>("open");

  const queueQuery = useInfiniteQuery({
    queryKey: ["reviews", "customer-requests", organizationId, filterMode],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      listReviewQueue(
        {
          limit: 20,
          cursor: pageParam,
          organization_id: organizationId,
          status: filterMode === "open" ? "information_requested" : undefined,
          category: filterMode === "all" ? "missing_information" : undefined,
        },
        { organizationId },
      ),
    getNextPageParam: (lastPage) =>
      lastPage.has_more && lastPage.next_cursor ? lastPage.next_cursor : undefined,
  });

  const items = queueQuery.data?.pages.flatMap((page) => page.items) ?? [];
  const totalCount = queueQuery.data?.pages[0]?.total ?? items.length;

  const badgeToneForStatus = (status: ReviewLifecycleStatus) => {
    if (status === "information_requested") return "warning";
    if (status === "approved" || status === "consumed" || status === "modified") {
      return "success";
    }
    if (status === "expired" || status === "rejected" || status === "invalidated") {
      return "danger";
    }
    return "info";
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Customer Clarification"
        title="Information Requests"
        description="Respond to workflow requests for missing invoices, GST details, or clarifications so paused tasks can resume safely."
        badge={<Badge tone="info" label={`Role: ${role}`} />}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant={filterMode === "open" ? "primary" : "secondary"}
              size="sm"
              onClick={() => setFilterMode("open")}
            >
              Open Requests
            </Button>
            <Button
              variant={filterMode === "all" ? "primary" : "secondary"}
              size="sm"
              onClick={() => setFilterMode("all")}
            >
              All Info History
            </Button>
            <Button
              variant="secondary"
              size="sm"
              disabled={queueQuery.isFetching}
              onClick={() => void queueQuery.refetch()}
            >
              {queueQuery.isFetching ? "Refreshing..." : "Refresh"}
            </Button>
          </div>
        }
      />

      {queueQuery.error && (
        <ErrorBanner
          title="Could not load information requests"
          {...describeError(queueQuery.error)}
        />
      )}

      <Card
        title={
          filterMode === "open"
            ? "Awaiting Your Response"
            : "All Missing-Information Requests"
        }
        subtitle={`Showing ${items.length} of ${totalCount} request${totalCount === 1 ? "" : "s"}`}
        surface={1}
      >
        {queueQuery.isLoading ? (
          <div className="py-10">
            <Spinner label="Loading information requests..." />
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            title={
              filterMode === "open"
                ? "No open information requests"
                : "No information requests recorded yet"
            }
            description={
              filterMode === "open"
                ? "All clarification requests for your organization have been answered or resolved."
                : "When agents or reviewers pause a workflow for missing details, requests appear here."
            }
            actions={
              <Link
                to="/tasks"
                className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 text-xs font-medium text-text-primary hover:bg-surface-hover"
              >
                View Tasks
              </Link>
            }
          />
        ) : (
          <div className="space-y-3">
            <ul className="space-y-3">
              {items.map((item) => (
                <li
                  key={item.id}
                  className="flex flex-col justify-between gap-3 rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-4 sm:flex-row sm:items-center"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link
                        to={`/requests/${item.id}`}
                        className="text-sm font-semibold text-text-primary hover:text-brand-forest hover:underline"
                      >
                        {item.title}
                      </Link>
                      <Badge tone={badgeToneForStatus(item.status)} label={item.status} />
                      <Badge tone="neutral" label={item.kind} showDot={false} />
                    </div>
                    <p className="text-xs leading-relaxed text-text-secondary">
                      {item.summary}
                    </p>
                    <div className="flex flex-wrap items-center gap-3 font-mono text-[10.5px] text-text-muted">
                      {item.task_id && (
                        <Link
                          to={`/tasks/${item.task_id}`}
                          className="text-brand-forest hover:underline"
                        >
                          Task {item.task_id.slice(0, 8)}
                        </Link>
                      )}
                      <span>
                        Requested {new Date(item.created_at).toLocaleString("en-IN")}
                      </span>
                      {item.expires_at && (
                        <span>
                          Expires {new Date(item.expires_at).toLocaleString("en-IN")}
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="shrink-0">
                    <Link
                      to={`/requests/${item.id}`}
                      className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-3.5 text-xs font-medium text-text-primary hover:bg-surface-hover"
                    >
                      {item.status === "information_requested"
                        ? "Provide Information →"
                        : "View Details →"}
                    </Link>
                  </div>
                </li>
              ))}
            </ul>

            {queueQuery.hasNextPage && (
              <div className="flex justify-center pt-2">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={queueQuery.isFetchingNextPage}
                  onClick={() => void queueQuery.fetchNextPage()}
                >
                  {queueQuery.isFetchingNextPage ? "Loading more..." : "Load More"}
                </Button>
              </div>
            )}
          </div>
        )}
      </Card>
    </div>
  );
}
