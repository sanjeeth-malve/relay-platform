import { useMemo } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { Button } from "../components/Button";
import {
  ReportDeliverableList,
} from "../components/ReportDeliverableList";
import {
  ReportsOverviewBand,
  type ReportsLibraryStats,
} from "../components/ReportsOverviewBand";
import { ReportVerificationLegend } from "../components/ReportVerificationLegend";
import { SelectDropdown } from "../components/SelectDropdown";
import { REPORTS_LIST_MOCK } from "../data/reportsMock";
import type { ReportPublishStatus } from "../types/reports";
import { enrichReportSummary } from "../utils/reportIntegrity";

type ReportStatusFilter = "all" | ReportPublishStatus;

type ReportSortOrder =
  | "Recent (Snapshot)"
  | "Sources (High-Low)"
  | "Entities (High-Low)"
  | "Coverage Score (High-Low)";

const STATUS_FILTER_OPTIONS: ReadonlyArray<{
  id: ReportStatusFilter;
  label: string;
}> = [
  { id: "all", label: "All Deliverables" },
  { id: "verified", label: "Verified" },
  { id: "verified_with_gaps", label: "Verified w/ Gaps" },
];

const SORT_OPTIONS: readonly ReportSortOrder[] = [
  "Recent (Snapshot)",
  "Sources (High-Low)",
  "Entities (High-Low)",
  "Coverage Score (High-Low)",
];

/**
 * Reports & Deliverables Page (/reports — Stage 2.4).
 * Enterprise Research Intelligence Library uniting Warm Chalk, Soft Ochre, and Deep Forest accents.
 * Preserves honest report/task association integrity without inventing metrics or mutating mock data.
 */
export function ReportsPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const rawStatus = searchParams.get("status");
  const statusFilter: ReportStatusFilter =
    rawStatus === "verified" || rawStatus === "verified_with_gaps"
      ? rawStatus
      : "all";

  const searchQuery = searchParams.get("q") ?? "";

  const allEnriched = useMemo(
    () => REPORTS_LIST_MOCK.map(enrichReportSummary),
    [],
  );

  const workflowOptions = useMemo(() => {
    const unique = Array.from(
      new Set(allEnriched.map((entry) => entry.summary.workflowName)),
    );
    return ["All Workflows", ...unique] as const;
  }, [allEnriched]);

  const rawWorkflow = searchParams.get("workflow") ?? "All Workflows";
  const workflowFilter = workflowOptions.includes(rawWorkflow)
    ? rawWorkflow
    : "All Workflows";

  const rawSort = searchParams.get("sort");
  const sortOrder: ReportSortOrder = SORT_OPTIONS.includes(
    rawSort as ReportSortOrder,
  )
    ? (rawSort as ReportSortOrder)
    : "Recent (Snapshot)";

  const stats = useMemo<ReportsLibraryStats>(() => {
    let completedVerifiedCount = 0;
    let completedWithGapsCount = 0;
    let inProgressPreviewCount = 0;
    let totalSourcesChecked = 0;
    let totalEntitiesProfiled = 0;

    for (const entry of allEnriched) {
      totalSourcesChecked += entry.summary.sourcesCheckedCount;
      totalEntitiesProfiled += entry.summary.entitiesCount;

      if (entry.isLinkedTaskRunning) {
        inProgressPreviewCount += 1;
      } else if (entry.summary.publishStatus === "verified") {
        completedVerifiedCount += 1;
      } else {
        completedWithGapsCount += 1;
      }
    }

    return {
      totalDeliverables: allEnriched.length,
      completedVerifiedCount,
      completedWithGapsCount,
      inProgressPreviewCount,
      totalSourcesChecked,
      totalEntitiesProfiled,
    };
  }, [allEnriched]);

  const updateParams = (updates: {
    status?: ReportStatusFilter;
    q?: string;
    workflow?: string;
    sort?: ReportSortOrder;
  }) => {
    const next = new URLSearchParams(searchParams);

    if (updates.status !== undefined) {
      if (updates.status === "all") next.delete("status");
      else next.set("status", updates.status);
    }
    if (updates.q !== undefined) {
      if (updates.q === "") next.delete("q");
      else next.set("q", updates.q);
    }
    if (updates.workflow !== undefined) {
      if (updates.workflow === "All Workflows") next.delete("workflow");
      else next.set("workflow", updates.workflow);
    }
    if (updates.sort !== undefined) {
      if (updates.sort === "Recent (Snapshot)") next.delete("sort");
      else next.set("sort", updates.sort);
    }

    setSearchParams(next);
  };

  const handleResetFilters = () => {
    setSearchParams({});
  };

  const filteredEntries = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();

    const filtered = allEnriched.filter((entry) => {
      const { summary, entityNames } = entry;

      if (statusFilter !== "all" && summary.publishStatus !== statusFilter) {
        return false;
      }
      if (
        workflowFilter !== "All Workflows" &&
        summary.workflowName !== workflowFilter
      ) {
        return false;
      }
      if (!query) return true;

      return (
        summary.id.toLowerCase().includes(query) ||
        summary.taskId.toLowerCase().includes(query) ||
        summary.title.toLowerCase().includes(query) ||
        summary.workflowName.toLowerCase().includes(query) ||
        entityNames.some((name) => name.toLowerCase().includes(query))
      );
    });

    const sorted = [...filtered];
    if (sortOrder === "Sources (High-Low)") {
      sorted.sort(
        (a, b) =>
          b.summary.sourcesCheckedCount - a.summary.sourcesCheckedCount,
      );
    } else if (sortOrder === "Entities (High-Low)") {
      sorted.sort(
        (a, b) => b.summary.entitiesCount - a.summary.entitiesCount,
      );
    } else if (sortOrder === "Coverage Score (High-Low)") {
      sorted.sort((a, b) => b.numericConfidence - a.numericConfidence);
    }
    return sorted;
  }, [allEnriched, statusFilter, workflowFilter, searchQuery, sortOrder]);

  const hasActiveFilters =
    statusFilter !== "all" ||
    workflowFilter !== "All Workflows" ||
    searchQuery.trim().length > 0 ||
    sortOrder !== "Recent (Snapshot)";

  const activeFilterSummary = useMemo(() => {
    const parts: string[] = [];
    if (statusFilter !== "all") {
      const matched = STATUS_FILTER_OPTIONS.find(
        (opt) => opt.id === statusFilter,
      );
      parts.push(matched?.label ?? statusFilter);
    }
    if (workflowFilter !== "All Workflows") {
      parts.push(workflowFilter);
    }
    if (sortOrder !== "Recent (Snapshot)") {
      parts.push(sortOrder);
    }
    if (searchQuery.trim()) {
      parts.push(`"${searchQuery.trim()}"`);
    }
    return parts.join(" · ");
  }, [statusFilter, workflowFilter, sortOrder, searchQuery]);

  const countForStatus = (status: ReportStatusFilter): number => {
    if (status === "all") return allEnriched.length;
    return allEnriched.filter((e) => e.summary.publishStatus === status).length;
  };

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6">
      {/* A1. Editorial Research Library Header */}
      <header className="flex flex-col justify-between gap-4 border-b border-border-default pb-5 sm:flex-row sm:items-end">
        <div className="min-w-0 max-w-2xl space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
              Research Intelligence Library · Verified Deliverables
            </span>
            <span className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10px] text-text-metadata">
              Mock Registry · GET /api/v1/reports pending
            </span>
          </div>

          <h1 className="font-display text-[30px] font-medium leading-[1.15] tracking-[-0.02em] text-text-primary sm:text-[34px]">
            Reports &amp; Deliverables
          </h1>

          <p className="text-[13.5px] leading-relaxed text-text-secondary">
            Browse audited AI research deliverables separating verified company
            facts from analytical assessments and open information gaps, with
            direct links back to originating executions.
          </p>
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2 self-start sm:self-auto">
          <Link
            to="/tasks"
            className="inline-flex h-9 items-center rounded-[6px] border border-border-interactive bg-surface-elevated px-3.5 font-mono text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Activity Queue
          </Link>
          <Button
            variant="primary"
            size="md"
            onClick={() => navigate("/workspace")}
          >
            + Delegate Research
          </Button>
        </div>
      </header>

      {/* A2. Verified Library Summary Band */}
      <ReportsOverviewBand stats={stats} />

      {/* B. Search, Verification Filter, Workflow & Sort Studio Bar */}
      <section
        aria-label="Filter and sort research reports"
        className="rounded-[8px] border border-border-default bg-surface-1 p-4 shadow-[var(--shadow-control)]"
      >
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-2.5">
            <div
              role="group"
              aria-label="Filter reports by verification status"
              className="flex flex-wrap items-center gap-1.5"
            >
              {STATUS_FILTER_OPTIONS.map((option) => {
                const isActive = statusFilter === option.id;
                return (
                  <button
                    key={option.id}
                    type="button"
                    aria-pressed={isActive}
                    onClick={() => updateParams({ status: option.id })}
                    className={`inline-flex h-8 items-center gap-1.5 rounded-[6px] border px-3 font-mono text-[11px] whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                      isActive
                        ? "border-brand-forest bg-brand-forest font-medium text-on-deep"
                        : "border-border-default bg-surface-elevated text-text-secondary hover:border-border-interactive hover:text-text-primary"
                    }`}
                  >
                    <span>{option.label}</span>
                    <span
                      className={`text-[10px] tabular-nums ${
                        isActive ? "text-on-deep-muted" : "text-text-metadata"
                      }`}
                    >
                      ({countForStatus(option.id)})
                    </span>
                  </button>
                );
              })}
            </div>

            <span className="font-mono text-[10.5px] text-text-metadata tabular-nums">
              Showing {filteredEntries.length} of {allEnriched.length} reports
            </span>
          </div>

          <div className="flex flex-col gap-2.5 sm:flex-row sm:flex-wrap sm:items-center">
            <div className="min-w-0 flex-1 sm:min-w-[240px]">
              <label htmlFor="reports-search-input" className="sr-only">
                Search reports by report ID, task ID, title, or profiled entity
              </label>
              <input
                id="reports-search-input"
                type="search"
                value={searchQuery}
                onChange={(event) =>
                  updateParams({ q: event.target.value })
                }
                placeholder="Search by report ID, task ID, title, or entity (e.g. Atlan, CloudSek)..."
                className="h-9 w-full min-w-0 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-xs text-text-primary placeholder:text-text-metadata transition-colors focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none"
              />
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <SelectDropdown<string>
                id="reports-workflow-filter"
                label="Workflow filter"
                inlineLabel="Workflow"
                value={workflowFilter}
                options={workflowOptions}
                onChange={(nextWorkflow) =>
                  updateParams({ workflow: nextWorkflow })
                }
              />

              <SelectDropdown<ReportSortOrder>
                id="reports-sort-order"
                label="Sort reports"
                inlineLabel="Sort"
                value={sortOrder}
                options={SORT_OPTIONS}
                onChange={(nextSort) => updateParams({ sort: nextSort })}
              />
            </div>
          </div>
        </div>

        {/* Active Filter / Prototype Context Footer */}
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-border-default pt-2.5 font-mono text-[10.5px]">
          <div className="flex flex-wrap items-center gap-2 text-text-secondary">
            {hasActiveFilters ? (
              <>
                <span className="font-medium text-brand-forest">
                  Active filter: {activeFilterSummary}
                </span>
                <button
                  type="button"
                  onClick={handleResetFilters}
                  className="inline-flex min-h-[30px] items-center rounded-[var(--radius-badge)] border border-border-interactive bg-surface-elevated px-2.5 py-0.5 text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  Clear all
                </button>
              </>
            ) : (
              <span className="text-text-metadata">
                Search matches IDs, titles, workflows, and profiled entity names
              </span>
            )}
          </div>

          <span className="text-text-metadata">
            Server persistence via{" "}
            <code className="rounded-[3px] bg-surface-elevated px-1 py-0.5 text-[10px]">
              /api/v1/reports
            </code>{" "}
            pending
          </span>
        </div>
      </section>

      {/* C. Research Deliverables Collection */}
      <ReportDeliverableList
        entries={filteredEntries}
        hasActiveFilters={hasActiveFilters}
        filterLabel={activeFilterSummary || "active filters"}
        onResetFilters={handleResetFilters}
      />

      {/* D. Evidence Quality & Epistemic Verification Guide */}
      <ReportVerificationLegend />
    </div>
  );
}
