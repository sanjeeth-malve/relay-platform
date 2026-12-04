import { useInfiniteQuery } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";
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
import type {
  ReviewCategory,
  ReviewDetailOut,
  ReviewLifecycleStatus,
  ReviewRiskLevel,
} from "../../types/api";

const STATUS_OPTIONS: { value: "all" | ReviewLifecycleStatus; label: string }[] = [
  { value: "all", label: "All Statuses" },
  { value: "pending", label: "Pending" },
  { value: "claimed", label: "Claimed" },
  { value: "changes_requested", label: "Changes Requested" },
  { value: "information_requested", label: "Info Requested" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "consumed", label: "Consumed" },
  { value: "expired", label: "Expired" },
  { value: "invalidated", label: "Invalidated" },
];

const CATEGORY_OPTIONS: { value: "all" | ReviewCategory; label: string }[] = [
  { value: "all", label: "All Categories" },
  { value: "invoice_approval", label: "Invoice Approval" },
  { value: "expense_approval", label: "Expense Approval" },
  { value: "journal_posting_approval", label: "Journal Posting" },
  { value: "bank_reconciliation_approval", label: "Bank Reconciliation" },
  { value: "extraction_correction", label: "Extraction Correction" },
  { value: "missing_information", label: "Missing Information" },
  { value: "validation_exception", label: "Validation Exception" },
  { value: "duplicate_resolution", label: "Duplicate Resolution" },
  { value: "monthly_close_exception", label: "Monthly Close Exception" },
  { value: "accounting_adjustment", label: "Accounting Adjustment" },
  { value: "general_bookkeeping", label: "General Bookkeeping" },
];

const RISK_OPTIONS: { value: "all" | ReviewRiskLevel; label: string }[] = [
  { value: "all", label: "All Risk Levels" },
  { value: "consequential", label: "Consequential" },
  { value: "high", label: "High" },
  { value: "medium", label: "Medium" },
  { value: "low", label: "Low" },
];

function toneForReviewStatus(status: ReviewLifecycleStatus) {
  if (status === "approved" || status === "modified" || status === "consumed") {
    return "success" as const;
  }
  if (status === "rejected" || status === "expired" || status === "invalidated") {
    return "danger" as const;
  }
  if (status === "claimed" || status === "changes_requested") {
    return "info" as const;
  }
  return "warning" as const;
}

function toneForRisk(risk: ReviewRiskLevel) {
  if (risk === "consequential" || risk === "high") return "danger" as const;
  if (risk === "medium") return "warning" as const;
  return "neutral" as const;
}

export function ReviewQueuePage() {
  const { role, user } = useAuthRole();
  const organizationId = user?.organization_id ?? undefined;

  const [statusFilter, setStatusFilter] = useState<"all" | ReviewLifecycleStatus>("all");
  const [categoryFilter, setCategoryFilter] = useState<"all" | ReviewCategory>("all");
  const [riskFilter, setRiskFilter] = useState<"all" | ReviewRiskLevel>("all");
  const [assignedToMe, setAssignedToMe] = useState(false);
  const [claimedByMe, setClaimedByMe] = useState(false);
  const [completedOnly, setCompletedOnly] = useState(false);
  const [localSearch, setLocalSearch] = useState("");
  const searchInputId = useId();

  const isStaff = role === "reviewer" || role === "admin";

  const queueQuery = useInfiniteQuery({
    queryKey: [
      "reviews",
      "queue",
      organizationId,
      statusFilter,
      categoryFilter,
      riskFilter,
      assignedToMe,
      claimedByMe,
      completedOnly,
    ],
    initialPageParam: undefined as string | undefined,
    enabled: isStaff,
    queryFn: ({ pageParam }) =>
      listReviewQueue({
        limit: 20,
        cursor: pageParam,
        status: statusFilter === "all" ? undefined : statusFilter,
        category: categoryFilter === "all" ? undefined : categoryFilter,
        risk_level: riskFilter === "all" ? undefined : riskFilter,
        assigned_to_me: assignedToMe,
        claimed_by_me: claimedByMe,
        completed_only: completedOnly,
      }),
    getNextPageParam: (lastPage) =>
      lastPage.has_more && lastPage.next_cursor ? lastPage.next_cursor : undefined,
  });

  const allLoadedItems: readonly ReviewDetailOut[] = useMemo(
    () => queueQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [queueQuery.data],
  );

  const visibleItems = useMemo(() => {
    const q = localSearch.trim().toLowerCase();
    if (!q) return allLoadedItems;
    return allLoadedItems.filter((item) =>
      [item.id, item.title, item.summary, item.kind, item.task_id ?? ""].some((v) =>
        v.toLowerCase().includes(q),
      ),
    );
  }, [allLoadedItems, localSearch]);

  if (!isStaff) {
    return (
      <div className="space-y-4">
        <PageHeader
          eyebrow="Human Governance"
          title="Reviewer Queue Restricted"
          description="Reviewer & Administrator credentials are required to claim or decide consequential review items."
        />
        <Card title="Client Access Boundary" surface={2}>
          <p className="text-xs text-text-secondary">
            To reply to missing-document or clarification prompts for your organization,
            use the Customer Information Requests workspace.
          </p>
          <div className="mt-3">
            <Link
              to="/requests"
              className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs font-medium text-brand-forest hover:bg-surface-hover"
            >
              Open Customer Info Requests →
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  const totalCount = queueQuery.data?.pages[0]?.total ?? allLoadedItems.length;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Governance & Accountability"
        title="Canonical HITL Review Queue"
        description="Claim, verify evidence bundles, request changes or customer info, approve version-locked proposals, or reject consequential actions."
        badge={<Badge tone="info" label={`Staff Role: ${role}`} />}
        actions={
          <Button
            variant="secondary"
            size="sm"
            disabled={queueQuery.isFetching}
            onClick={() => void queueQuery.refetch()}
          >
            {queueQuery.isFetching ? "Refreshing..." : "Refresh Queue"}
          </Button>
        }
      />

      {queueQuery.error && (
        <ErrorBanner
          title="Failed to load review queue"
          {...describeError(queueQuery.error)}
        />
      )}

      {/* Filter Bar */}
      <Card
        title="Queue Filters"
        subtitle="Keyset cursor pagination via GET /api/v1/reviews/queue"
        surface={2}
      >
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <select
            aria-label="Filter by review status"
            value={statusFilter}
            onChange={(e) =>
              setStatusFilter(e.target.value as "all" | ReviewLifecycleStatus)
            }
            className="h-9 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs text-text-primary"
          >
            {STATUS_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>

          <select
            aria-label="Filter by review category"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value as "all" | ReviewCategory)}
            className="h-9 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs text-text-primary"
          >
            {CATEGORY_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>

          <select
            aria-label="Filter by risk level"
            value={riskFilter}
            onChange={(e) => setRiskFilter(e.target.value as "all" | ReviewRiskLevel)}
            className="h-9 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs text-text-primary"
          >
            {RISK_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>

          <input
            id={searchInputId}
            type="search"
            aria-label="Filter loaded items"
            value={localSearch}
            onChange={(e) => setLocalSearch(e.target.value)}
            placeholder="Filter loaded rows by title, ID, kind..."
            className="h-9 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs text-text-primary focus:border-border-focus focus:outline-none"
          />
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-4 border-t border-border-subtle pt-3 text-xs text-text-secondary">
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={assignedToMe}
              onChange={(e) => setAssignedToMe(e.target.checked)}
            />
            <span>Assigned to me</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={claimedByMe}
              onChange={(e) => setClaimedByMe(e.target.checked)}
            />
            <span>Claimed by me</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={completedOnly}
              onChange={(e) => setCompletedOnly(e.target.checked)}
            />
            <span>Completed / Decided only</span>
          </label>
        </div>
      </Card>

      {/* Queue List */}
      <Card
        title="Review Items"
        subtitle={`Showing ${visibleItems.length} loaded of ${totalCount} matching items`}
        surface={1}
      >
        {queueQuery.isLoading ? (
          <div className="py-10">
            <Spinner label="Loading HITL queue..." />
          </div>
        ) : visibleItems.length === 0 ? (
          <EmptyState
            title="No review items match current filters"
            description="Adjust status/category filters or clear loaded text search."
          />
        ) : (
          <div className="space-y-3">
            <ul className="space-y-3">
              {visibleItems.map((item) => (
                <li
                  key={item.id}
                  className="flex flex-col justify-between gap-3 rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-4 lg:flex-row lg:items-center"
                >
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[11px] text-text-muted">
                        {item.id}
                      </span>
                      <Badge
                        tone={toneForReviewStatus(item.status)}
                        label={item.status}
                      />
                      <Badge
                        tone={toneForRisk(item.risk_level)}
                        label={`risk: ${item.risk_level}`}
                        showDot={false}
                      />
                      <Badge
                        tone="neutral"
                        label={item.review_category}
                        showDot={false}
                      />
                      {item.required_permission === "admin" && (
                        <Badge tone="danger" label="admin required" showDot={false} />
                      )}
                      <Badge
                        tone="neutral"
                        label={`v${item.proposed_version}`}
                        showDot={false}
                      />
                    </div>
                    <Link
                      to={`/reviews/${item.id}`}
                      className="block text-sm font-semibold text-text-primary hover:text-brand-forest hover:underline"
                    >
                      {item.title}
                    </Link>
                    <p className="text-xs leading-relaxed text-text-secondary">
                      {item.summary}
                    </p>
                    <div className="flex flex-wrap items-center gap-3 font-mono text-[10.5px] text-text-muted">
                      <span>kind: {item.kind}</span>
                      {item.task_id && (
                        <Link
                          to={`/tasks/${item.task_id}`}
                          className="text-brand-forest hover:underline"
                        >
                          task: {item.task_id}
                        </Link>
                      )}
                      {item.claimed_by && (
                        <span className="text-text-primary">
                          claimed by {item.claimed_by.slice(0, 8)}
                          {item.claim_expires_at
                            ? ` until ${new Date(item.claim_expires_at).toLocaleTimeString("en-IN")}`
                            : ""}
                        </span>
                      )}
                      <span>
                        created {new Date(item.created_at).toLocaleString("en-IN")}
                      </span>
                    </div>
                  </div>
                  <div className="shrink-0">
                    <Link
                      to={`/reviews/${item.id}`}
                      className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-3.5 text-xs font-medium text-text-primary hover:bg-surface-hover"
                    >
                      Inspect & Decide →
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
