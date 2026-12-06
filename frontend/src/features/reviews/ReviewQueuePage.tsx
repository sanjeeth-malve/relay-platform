import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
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
import { describeError, listAccountingInvoices, listReviewQueue } from "../../lib/api";
import { formatInr } from "../../utils/inr";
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

type WorkspaceTab =
  "all" | "pending" | "assignments" | "invoices" | "completed" | "organizations";

const WORKSPACE_TABS: ReadonlyArray<{ id: WorkspaceTab; label: string }> = [
  { id: "all", label: "All Queue" },
  { id: "pending", label: "Pending Reviews" },
  { id: "assignments", label: "My Assignments" },
  { id: "invoices", label: "Invoice Review" },
  { id: "completed", label: "Completed Reviews" },
  { id: "organizations", label: "Organization Access" },
];

export function ReviewQueuePage() {
  const {
    role,
    user,
    selectedOrganizationId,
    reviewerOrganizations,
    selectOrganization,
  } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;

  const [activeTab, setActiveTab] = useState<WorkspaceTab>("all");
  const [statusFilter, setStatusFilter] = useState<"all" | ReviewLifecycleStatus>("all");
  const [categoryFilter, setCategoryFilter] = useState<"all" | ReviewCategory>("all");
  const [riskFilter, setRiskFilter] = useState<"all" | ReviewRiskLevel>("all");
  const [assignedToMe, setAssignedToMe] = useState(false);
  const [claimedByMe, setClaimedByMe] = useState(false);
  const [completedOnly, setCompletedOnly] = useState(false);
  const [localSearch, setLocalSearch] = useState("");
  const searchInputId = useId();

  const isStaff = role === "reviewer" || role === "admin";

  const effectiveStatus =
    activeTab === "pending"
      ? "pending"
      : activeTab === "completed"
        ? undefined
        : statusFilter === "all"
          ? undefined
          : statusFilter;
  const effectiveAssigned = activeTab === "assignments" ? true : assignedToMe;
  const effectiveClaimed = activeTab === "assignments" ? true : claimedByMe;
  const effectiveCompleted = activeTab === "completed" ? true : completedOnly;

  // Task 6.2: Real backend summary queries for Review Dashboard
  const pendingSummaryQuery = useQuery({
    queryKey: ["reviews", "summary-pending", organizationId],
    enabled: isStaff,
    queryFn: () => listReviewQueue({ limit: 1, status: "pending" }, { organizationId }),
  });

  const assignedSummaryQuery = useQuery({
    queryKey: ["reviews", "summary-assigned", organizationId],
    enabled: isStaff,
    queryFn: () =>
      listReviewQueue({ limit: 1, assigned_to_me: true }, { organizationId }),
  });

  const completedSummaryQuery = useQuery({
    queryKey: ["reviews", "summary-completed", organizationId],
    enabled: isStaff,
    queryFn: () =>
      listReviewQueue({ limit: 1, completed_only: true }, { organizationId }),
  });

  const invoicesQuery = useQuery({
    queryKey: ["reviews", "invoices-list", organizationId],
    enabled: isStaff,
    queryFn: () => listAccountingInvoices({ limit: 20 }, { organizationId }),
  });

  const queueQuery = useInfiniteQuery({
    queryKey: [
      "reviews",
      "queue",
      organizationId,
      activeTab,
      effectiveStatus ?? "all",
      categoryFilter,
      riskFilter,
      effectiveAssigned,
      effectiveClaimed,
      effectiveCompleted,
    ],
    initialPageParam: undefined as string | undefined,
    enabled: isStaff && activeTab !== "invoices" && activeTab !== "organizations",
    queryFn: ({ pageParam }) =>
      listReviewQueue(
        {
          limit: 20,
          cursor: pageParam,
          status: effectiveStatus,
          category: categoryFilter === "all" ? undefined : categoryFilter,
          risk_level: riskFilter === "all" ? undefined : riskFilter,
          assigned_to_me: effectiveAssigned,
          claimed_by_me: effectiveClaimed,
          completed_only: effectiveCompleted,
        },
        { organizationId },
      ),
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

      {/* Task 6.2: Review Dashboard Summary Cards */}
      <div
        className="grid grid-cols-2 gap-3 lg:grid-cols-4"
        aria-label="Review dashboard summary"
      >
        <button
          type="button"
          onClick={() => setActiveTab("pending")}
          className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-4 text-left transition-colors hover:border-border-interactive hover:bg-surface-hover"
        >
          <p className="font-mono text-[10.5px] uppercase tracking-[0.06em] text-text-metadata">
            Pending Reviews
          </p>
          <p className="mt-1 text-xl font-semibold text-text-primary">
            {pendingSummaryQuery.data?.total ?? "—"}
          </p>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("assignments")}
          className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-4 text-left transition-colors hover:border-border-interactive hover:bg-surface-hover"
        >
          <p className="font-mono text-[10.5px] uppercase tracking-[0.06em] text-text-metadata">
            My Assignments
          </p>
          <p className="mt-1 text-xl font-semibold text-text-primary">
            {assignedSummaryQuery.data?.total ?? "—"}
          </p>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("invoices")}
          className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-4 text-left transition-colors hover:border-border-interactive hover:bg-surface-hover"
        >
          <p className="font-mono text-[10.5px] uppercase tracking-[0.06em] text-text-metadata">
            Organization Invoices
          </p>
          <p className="mt-1 text-xl font-semibold text-text-primary">
            {invoicesQuery.data?.total ?? "—"}
          </p>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("completed")}
          className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-4 text-left transition-colors hover:border-border-interactive hover:bg-surface-hover"
        >
          <p className="font-mono text-[10.5px] uppercase tracking-[0.06em] text-text-metadata">
            Completed Reviews
          </p>
          <p className="mt-1 text-xl font-semibold text-text-primary">
            {completedSummaryQuery.data?.total ?? "—"}
          </p>
        </button>
      </div>

      {/* Reviewer Workspace Tabs */}
      <div
        role="tablist"
        aria-label="Reviewer workspace views"
        className="flex flex-wrap items-center gap-1.5 border-b border-border-default pb-2"
      >
        {WORKSPACE_TABS.map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.id}
            onClick={() => setActiveTab(tab.id)}
            className={`rounded-[var(--radius-control)] border px-3 py-1.5 text-xs font-medium transition-colors ${
              activeTab === tab.id
                ? "border-brand-forest bg-brand-forest text-on-deep"
                : "border-border-default bg-surface-elevated text-text-secondary hover:bg-surface-hover hover:text-text-primary"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {activeTab === "invoices" ? (
        <Card
          title="Invoice Review"
          subtitle="Select an invoice to inspect evidence, correct, revalidate, or approve."
          surface={2}
        >
          {invoicesQuery.isLoading ? (
            <div className="flex items-center gap-2 py-8 text-xs text-text-secondary">
              <Spinner />
              <span>Loading organization invoices...</span>
            </div>
          ) : invoicesQuery.error ? (
            <ErrorBanner
              title="Failed to load invoices"
              {...describeError(invoicesQuery.error)}
            />
          ) : (invoicesQuery.data?.items ?? []).length === 0 ? (
            <EmptyState
              title="No invoices found"
              description="No accounting invoices exist for the selected organization yet."
            />
          ) : (
            <ul className="divide-y divide-border-subtle">
              {(invoicesQuery.data?.items ?? []).map((inv) => (
                <li
                  key={inv.id}
                  className="flex flex-col gap-3 py-3.5 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-text-primary">
                        {inv.invoice_number} · {inv.party_name}
                      </span>
                      <Badge
                        tone={
                          inv.workflow_status === "approved" ||
                          inv.workflow_status === "posted"
                            ? "success"
                            : "warning"
                        }
                        label={inv.workflow_status}
                      />
                      <Badge
                        tone={inv.validation_status === "valid" ? "success" : "danger"}
                        label={inv.validation_status}
                      />
                    </div>
                    <p className="font-mono text-xs text-text-secondary">
                      {inv.invoice_date} · Period {inv.period} · Total{" "}
                      {formatInr(inv.grand_total)}
                    </p>
                  </div>
                  <Link
                    to={`/reviews/invoices/${inv.id}`}
                    className="inline-flex h-9 shrink-0 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-3.5 text-xs font-medium text-text-primary hover:bg-surface-hover"
                  >
                    Open Invoice Review →
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Card>
      ) : activeTab === "organizations" ? (
        <Card
          title="Organization Access"
          subtitle="Organizations assigned to your Reviewer memberships. Client-only features remain separated in My Business."
          surface={2}
        >
          {reviewerOrganizations.length === 0 ? (
            <EmptyState
              title="No assigned Reviewer organizations"
              description="Accept an organization invitation from a Client owner to review their workspace."
            />
          ) : (
            <ul className="divide-y divide-border-subtle">
              {reviewerOrganizations.map((org) => {
                const mem = user?.memberships?.find(
                  (m) => m.organization_id === org.id && m.role === "reviewer",
                );
                const isSelected = organizationId === org.id;
                return (
                  <li
                    key={org.id}
                    className="flex flex-col gap-3 py-3.5 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-text-primary">
                          {org.name}
                        </span>
                        <Badge tone="info" label="reviewer" />
                        {mem && (
                          <Badge
                            tone={mem.status === "active" ? "success" : "danger"}
                            label={mem.status}
                          />
                        )}
                        {isSelected && <Badge tone="success" label="Active" />}
                      </div>
                      <p className="font-mono text-xs text-text-secondary">
                        GSTIN {org.gstin} · {org.filing_frequency} · State{" "}
                        {org.state_code}
                      </p>
                    </div>
                    <Button
                      type="button"
                      variant={isSelected ? "secondary" : "primary"}
                      size="sm"
                      disabled={
                        isSelected || (mem !== undefined && mem.status !== "active")
                      }
                      onClick={() => selectOrganization(org.id)}
                    >
                      {isSelected ? "Active Workspace" : "Switch to Organization"}
                    </Button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>
      ) : (
        <>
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
                onChange={(e) =>
                  setCategoryFilter(e.target.value as "all" | ReviewCategory)
                }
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
        </>
      )}
    </div>
  );
}
