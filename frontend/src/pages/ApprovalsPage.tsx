import { useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { ApprovalDetailPanel } from "../components/ApprovalDetailPanel";
import { ApprovalQueueItem } from "../components/ApprovalQueueItem";
import {
  ApprovalsSummaryBand,
  type ApprovalsSummaryStats,
} from "../components/ApprovalsSummaryBand";
import { SelectDropdown } from "../components/SelectDropdown";
import { StatusBadge } from "../components/StatusBadge";
import { APPROVALS_INITIAL_MOCK } from "../data/approvalsMock";
import type {
  ApprovalActionFeedback,
  ApprovalFilterTab,
  ApprovalRecord,
  ApprovalRiskLevel,
  ApprovalSortOrder,
} from "../types/approvals";
import type { GovernanceRoleLens } from "../utils/approvalIntegrity";

const RISK_RANK: Record<ApprovalRiskLevel, number> = {
  high: 3,
  medium: 2,
  low: 1,
};

const SORT_OPTIONS: readonly ApprovalSortOrder[] = [
  "Latest",
  "Risk (High-Low)",
];

type RiskFilterOption = "all" | ApprovalRiskLevel;

const RISK_FILTER_PILLS: ReadonlyArray<{
  id: RiskFilterOption;
  label: string;
}> = [
  { id: "all", label: "All Risks" },
  { id: "high", label: "High" },
  { id: "medium", label: "Medium" },
  { id: "low", label: "Low" },
];

/**
 * Approvals & Human Governance Control Centre (/approvals — Stage 2.5).
 * Surfaces gated AI execution requests, task-state cross-checks, transparent RBAC boundaries,
 * execution context, and two-step local prototype confirmation flows.
 */
export function ApprovalsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [records, setRecords] = useState<readonly ApprovalRecord[]>(
    APPROVALS_INITIAL_MOCK,
  );

  const rawStatus = searchParams.get("status");
  const activeTab: ApprovalFilterTab =
    rawStatus === "all" ||
    rawStatus === "pending" ||
    rawStatus === "approved" ||
    rawStatus === "rejected"
      ? rawStatus
      : "pending";

  const searchQuery = searchParams.get("q") ?? "";
  const [riskFilter, setRiskFilter] = useState<RiskFilterOption>("all");
  const [sortOrder, setSortOrder] = useState<ApprovalSortOrder>("Latest");
  const [roleLens, setRoleLens] =
    useState<GovernanceRoleLens>("reviewer_admin");
  const [selectedId, setSelectedId] = useState<string>(
    APPROVALS_INITIAL_MOCK[0]?.id ?? "",
  );
  const [feedback, setFeedback] = useState<ApprovalActionFeedback | null>(null);

  const counts = useMemo(
    () => ({
      all: records.length,
      pending: records.filter((item) => item.status === "pending").length,
      approved: records.filter((item) => item.status === "approved").length,
      rejected: records.filter((item) => item.status === "rejected").length,
    }),
    [records],
  );

  const summaryStats = useMemo<ApprovalsSummaryStats>(
    () => ({
      pendingCount: counts.pending,
      highRiskPendingCount: records.filter(
        (item) => item.status === "pending" && item.riskLevel === "high",
      ).length,
      highRiskTotalCount: records.filter((item) => item.riskLevel === "high")
        .length,
      decidedCount: counts.approved + counts.rejected,
      approvedCount: counts.approved,
      rejectedCount: counts.rejected,
    }),
    [records, counts],
  );

  const filterTabs: readonly {
    id: ApprovalFilterTab;
    label: string;
    count: number;
  }[] = [
    { id: "pending", label: "Pending", count: counts.pending },
    { id: "all", label: "All", count: counts.all },
    { id: "approved", label: "Approved", count: counts.approved },
    { id: "rejected", label: "Rejected", count: counts.rejected },
  ];

  const visibleRecords = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();

    const filtered = records.filter((item) => {
      if (activeTab !== "all" && item.status !== activeTab) return false;
      if (riskFilter !== "all" && item.riskLevel !== riskFilter) return false;
      if (!query) return true;

      return (
        item.id.toLowerCase().includes(query) ||
        item.taskId.toLowerCase().includes(query) ||
        item.taskTitle.toLowerCase().includes(query) ||
        item.requestedAction.toLowerCase().includes(query) ||
        item.requestingWorker.toLowerCase().includes(query) ||
        item.authorizedTool.toLowerCase().includes(query) ||
        item.policyId.toLowerCase().includes(query)
      );
    });

    if (sortOrder === "Risk (High-Low)") {
      return [...filtered].sort(
        (a, b) => RISK_RANK[b.riskLevel] - RISK_RANK[a.riskLevel],
      );
    }
    return filtered;
  }, [records, activeTab, riskFilter, searchQuery, sortOrder]);

  const selectedRecord = useMemo(
    () =>
      visibleRecords.find((item) => item.id === selectedId) ??
      visibleRecords[0] ??
      null,
    [visibleRecords, selectedId],
  );

  const updateUrlParams = (updates: {
    status?: ApprovalFilterTab;
    q?: string;
  }) => {
    const next = new URLSearchParams(searchParams);
    if (updates.status !== undefined) {
      if (updates.status === "pending") next.delete("status");
      else next.set("status", updates.status);
    }
    if (updates.q !== undefined) {
      if (updates.q === "") next.delete("q");
      else next.set("q", updates.q);
    }
    setSearchParams(next);
  };

  const handleTabChange = (tab: ApprovalFilterTab) => {
    updateUrlParams({ status: tab });
    const nextList =
      tab === "all"
        ? records
        : records.filter((item) => item.status === tab);
    if (!nextList.some((item) => item.id === selectedId)) {
      setSelectedId(nextList[0]?.id ?? "");
    }
  };

  const handleResetFilters = () => {
    setSearchParams({});
    setRiskFilter("all");
    setSortOrder("Latest");
  };

  const applyDecision = (
    id: string,
    decision: "approved" | "rejected",
    note: string,
  ) => {
    if (roleLens !== "reviewer_admin") return;

    const existing = records.find((item) => item.id === id);
    if (!existing || existing.status !== "pending") {
      return;
    }

    const updated = records.map((item) =>
      item.id === id
        ? {
            ...item,
            status: decision,
            decisionNote:
              note ||
              (decision === "approved"
                ? "Approved locally in UI prototype session."
                : undefined),
            resolvedAtLabel: "Mock · Just now",
          }
        : item,
    );

    setRecords(updated);

    const remainingInTab =
      activeTab === "all"
        ? updated
        : updated.filter((item) => item.status === activeTab);

    if (activeTab === "pending") {
      setSelectedId(remainingInTab[0]?.id ?? "");
    }

    const actionWord = decision === "approved" ? "Approved" : "Rejected";
    const endpointAction = decision === "approved" ? "approve" : "reject";
    setFeedback({
      id,
      decision,
      message: `${actionWord} ${id} locally in UI prototype state only. Backend POST /api/v1/approvals/${id.toLowerCase()}/${endpointAction} is not connected.`,
    });
  };

  return (
    <div className="mx-auto flex w-full max-w-[1440px] min-w-0 flex-col gap-3.5 lg:h-full lg:min-h-0 lg:overflow-hidden">
      {/* A1. Editorial Governance Header Row */}
      <header className="shrink-0 rounded-[8px] border border-border-default bg-surface-1 px-4 py-3 shadow-[var(--shadow-control)]">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between lg:gap-4">
          <div className="flex min-w-0 flex-col gap-1">
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="font-display text-[22px] font-medium leading-tight tracking-[-0.015em] text-text-primary sm:text-[26px]">
                Approvals &amp; Governance
              </h1>
              <StatusBadge
                tone={counts.pending > 0 ? "amber" : "emerald"}
                label={`${counts.pending} Pending`}
                showDot
              />
              <span className="rounded-[4px] border border-border-default bg-canvas px-2 py-0.5 font-mono text-[10px] text-text-metadata">
                UI Prototype · Backend RBAC Pending
              </span>
            </div>
            <p className="text-xs text-text-secondary">
              Review paused autonomous worker requests, inspect policy and
              resource boundaries, and authorize or halt execution checkpoints.
            </p>
          </div>

          {/* Segmented Status Filter Tabs (Synced to URL ?status=) */}
          <div
            role="group"
            aria-label="Filter approvals by status"
            className="flex w-full min-w-0 flex-wrap items-center gap-1 rounded-[6px] border border-border-default bg-canvas p-1 lg:w-auto lg:shrink-0 lg:justify-start"
          >
            {filterTabs.map((tab) => {
              const isSelected = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  aria-pressed={isSelected}
                  onClick={() => handleTabChange(tab.id)}
                  className={`inline-flex h-7 shrink-0 items-center justify-center gap-1 rounded-[4px] border px-1.5 font-mono text-[10px] leading-none whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus-ring sm:gap-1.5 sm:px-2.5 sm:text-[11px] ${
                    isSelected
                      ? "border-brand-forest bg-brand-forest font-medium text-on-deep"
                      : "border-transparent text-text-secondary hover:text-text-primary"
                  }`}
                >
                  <span>{tab.label}</span>
                  <span
                    className={`inline-flex h-4 min-w-[16px] shrink-0 items-center justify-center rounded-[3px] px-1 text-[10px] leading-none tabular-nums ${
                      isSelected
                        ? "bg-surface-deep text-on-deep"
                        : tab.id === "pending" && tab.count > 0
                          ? "bg-section-ochre text-warning"
                          : "bg-surface-2 text-text-secondary"
                    }`}
                  >
                    {tab.count}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      </header>

      {/* A2. Verified Governance Summary Metrics + Authority Role Lens */}
      <ApprovalsSummaryBand
        stats={summaryStats}
        roleLens={roleLens}
        onRoleLensChange={setRoleLens}
      />

      {/* Local Prototype Action Feedback Banner */}
      {feedback && (
        <div
          role="status"
          aria-live="polite"
          className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-[6px] border border-border-interactive bg-surface-elevated px-3.5 py-2 text-xs shadow-[var(--shadow-control)]"
        >
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge
              tone={feedback.decision === "approved" ? "emerald" : "danger"}
              label={
                feedback.decision === "approved"
                  ? "Local Decision · Approved"
                  : "Local Decision · Rejected"
              }
              showDot={false}
            />
            <span className="text-text-secondary">{feedback.message}</span>
          </div>
          <div className="flex items-center gap-2 font-mono text-[11px]">
            <button
              type="button"
              onClick={() => handleTabChange(feedback.decision)}
              className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] px-1.5 font-medium text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
            >
              View {feedback.decision === "approved" ? "Approved" : "Rejected"}
            </button>
            <button
              type="button"
              onClick={() => setFeedback(null)}
              className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] px-1.5 text-text-metadata hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {/* B & C. Split Governance Inbox & Detail Review Workbench */}
      <div className="grid min-w-0 grid-cols-12 overflow-hidden rounded-[8px] border border-border-default bg-canvas shadow-[var(--shadow-surface)] lg:min-h-0 lg:flex-1 lg:grid-rows-[minmax(0,1fr)]">
        {/* Left Pane: Search, Risk Filter, Sort & Queue List */}
        <aside
          aria-label="Approval Queue"
          className="col-span-12 flex min-h-0 flex-col overflow-hidden border-b border-border-default bg-canvas lg:col-span-5 lg:h-full lg:border-r lg:border-b-0 xl:col-span-4"
        >
          {/* Queue Controls */}
          <div className="relative z-20 shrink-0 space-y-2.5 border-b border-border-default bg-surface-1 px-4 py-3">
            <div>
              <label htmlFor="approvals-search-input" className="sr-only">
                Search approvals by ID, task, worker, tool, or policy
              </label>
              <input
                id="approvals-search-input"
                type="search"
                value={searchQuery}
                onChange={(event) =>
                  updateUrlParams({ q: event.target.value })
                }
                placeholder="Search APR ID, task, worker, or policy..."
                className="h-8 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-2.5 text-xs text-text-primary placeholder:text-text-metadata transition-colors focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none"
              />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
              <div
                role="group"
                aria-label="Filter approvals by risk level"
                className="flex flex-wrap items-center gap-1"
              >
                {RISK_FILTER_PILLS.map((pill) => {
                  const isActive = riskFilter === pill.id;
                  return (
                    <button
                      key={pill.id}
                      type="button"
                      aria-pressed={isActive}
                      onClick={() => setRiskFilter(pill.id)}
                      className={`inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] border px-2 py-0.5 font-mono text-[10px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:min-h-[24px] ${
                        isActive
                          ? "border-brand-forest bg-section-sage font-medium text-brand-forest"
                          : "border-border-default bg-surface-elevated text-text-secondary hover:text-text-primary"
                      }`}
                    >
                      {pill.label}
                    </button>
                  );
                })}
              </div>

              <SelectDropdown<ApprovalSortOrder>
                id="approvals-sort-order"
                label="Sort approvals"
                inlineLabel="Sort"
                value={sortOrder}
                options={SORT_OPTIONS}
                onChange={setSortOrder}
                menuClassName="right-0 left-auto"
              />
            </div>
          </div>

          {visibleRecords.length === 0 ? (
            <div
              data-testid="approval-queue-scroll"
              className="relay-subtle-scroll flex min-h-0 flex-1 flex-col items-start justify-center gap-3 overflow-y-auto p-6 text-xs text-text-secondary"
            >
              <p className="font-mono text-[11px] uppercase tracking-wider text-text-metadata">
                No Matching Checkpoints
              </p>
              <p>
                No approvals match{" "}
                <span className="font-mono font-medium text-text-primary">
                  {searchQuery.trim() || `${activeTab} / ${riskFilter}`}
                </span>
                .
              </p>
              <button
                type="button"
                onClick={handleResetFilters}
                className="inline-flex min-h-[32px] items-center rounded-[var(--radius-badge)] border border-border-interactive bg-surface-elevated px-2.5 py-1 font-mono text-[11px] font-medium text-brand-forest hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Reset queue filters ({counts.pending} pending)
              </button>
            </div>
          ) : (
            <div
              data-testid="approval-queue-scroll"
              className="relay-subtle-scroll max-h-[380px] min-h-0 flex-1 divide-y divide-border-default overflow-y-auto lg:max-h-none"
            >
              {visibleRecords.map((item) => (
                <ApprovalQueueItem
                  key={item.id}
                  item={item}
                  selected={selectedRecord?.id === item.id}
                  onSelect={setSelectedId}
                />
              ))}
            </div>
          )}

          {/* Governance Queue Footer */}
          <div className="shrink-0 border-t border-border-default bg-surface-1 px-4 py-3 font-mono text-[10px]">
            <div className="flex items-center justify-between gap-2">
              <span className="uppercase tracking-wider text-text-metadata">
                Queue Coverage
              </span>
              <span className="font-medium text-brand-forest tabular-nums">
                {visibleRecords.length} shown · {counts.pending} pending ·{" "}
                {counts.approved + counts.rejected} decided
              </span>
            </div>
            <div className="mt-2 flex h-1.5 w-full overflow-hidden rounded-[2px] bg-surface-2">
              <div
                className="h-full bg-success"
                style={{
                  width: `${counts.all ? (counts.approved / counts.all) * 100 : 0}%`,
                }}
              />
              <div
                className="h-full bg-warning"
                style={{
                  width: `${counts.all ? (counts.pending / counts.all) * 100 : 0}%`,
                }}
              />
              <div
                className="h-full bg-danger"
                style={{
                  width: `${counts.all ? (counts.rejected / counts.all) * 100 : 0}%`,
                }}
              />
            </div>
          </div>
        </aside>

        {/* Right Pane: Selected Checkpoint Review Dossier */}
        <div className="col-span-12 flex min-h-0 min-w-0 flex-col overflow-hidden lg:col-span-7 lg:h-full xl:col-span-8">
          <ApprovalDetailPanel
            item={selectedRecord}
            roleLens={roleLens}
            onApprove={(id, note) => applyDecision(id, "approved", note)}
            onReject={(id, reason) => applyDecision(id, "rejected", reason)}
          />
        </div>
      </div>
    </div>
  );
}
