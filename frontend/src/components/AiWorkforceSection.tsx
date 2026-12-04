import { useRef, type KeyboardEvent } from "react";
import { Link } from "react-router";
import type { AiWorkerFilter, AiWorkerUnit } from "../types/team";
import { getWorkerIdentity } from "../utils/workerIdentity";
import { LockIcon, ShieldCheckIcon, WorkerIdentityIcon, WrenchIcon } from "./TeamIcons";

export interface AiWorkforceSectionProps {
  units: readonly AiWorkerUnit[];
  filter: AiWorkerFilter;
  onFilterChange: (next: AiWorkerFilter) => void;
  searchQuery: string;
  onSearchChange: (next: string) => void;
  selectedWorkerId: string | null;
  onSelectWorker: (worker: AiWorkerUnit) => void;
}

const AI_FILTER_TABS: ReadonlyArray<{
  id: AiWorkerFilter;
  label: string;
}> = [
  { id: "all", label: "All Units" },
  { id: "active", label: "Active Snapshots" },
  { id: "tools", label: "Tool-Enabled" },
  { id: "analysis", label: "No External Tools" },
];

function getObservedStatusPill(worker: AiWorkerUnit): {
  label: string;
  className: string;
} {
  if (worker.hasWaitingApproval) {
    return {
      label: worker.statusLabel,
      className: "border-warning-border/45 bg-section-ochre text-warning",
    };
  }
  if (worker.isActiveNow) {
    return {
      label: worker.statusLabel,
      className: "border-success/35 bg-section-sage text-success",
    };
  }
  return {
    label: worker.statusLabel,
    className: "border-border-default bg-surface-2 text-text-secondary",
  };
}

/**
 * Controlled AI Workforce Section (Stage 2.2) in Deep Forest (#243B35).
 * Separates Supervisor orchestration from specialized worker units and emphasizes Tool Executor governance.
 */
export function AiWorkforceSection({
  units,
  filter,
  onFilterChange,
  searchQuery,
  onSearchChange,
  selectedWorkerId,
  onSelectWorker,
}: AiWorkforceSectionProps) {
  const supervisorUnit = units.find((u) => u.id === "agent-supervisor") ?? null;
  const specialistUnits = units.filter((u) => u.id !== "agent-supervisor");
  const filterTabRefs = useRef<Partial<Record<AiWorkerFilter, HTMLButtonElement | null>>>(
    {},
  );

  const handleFilterTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    currentIndex: number,
  ) => {
    let nextIndex: number;
    if (event.key === "ArrowRight") {
      nextIndex = (currentIndex + 1) % AI_FILTER_TABS.length;
    } else if (event.key === "ArrowLeft") {
      nextIndex = (currentIndex - 1 + AI_FILTER_TABS.length) % AI_FILTER_TABS.length;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = AI_FILTER_TABS.length - 1;
    } else {
      return;
    }
    event.preventDefault();
    const targetId = AI_FILTER_TABS[nextIndex]?.id;
    if (!targetId) return;
    onFilterChange(targetId);
    filterTabRefs.current[targetId]?.focus();
  };

  return (
    <section
      aria-label="Controlled AI Workforce Units"
      className="rounded-[8px] border border-border-deep bg-surface-deep p-5 text-on-deep shadow-[var(--shadow-surface)] sm:p-6"
    >
      {/* Header & Architectural Context */}
      <div className="flex flex-col gap-4 border-b border-border-deep/90 pb-5 lg:flex-row lg:items-end lg:justify-between">
        <div className="max-w-2xl min-w-0 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 rounded-[4px] border border-border-deep bg-[#1B2E29] px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-on-deep">
              <WorkerIdentityIcon
                stageId="supervisor"
                className="h-3 w-3 text-on-deep-muted"
              />
              AI Workforce · Non-Human Execution
            </span>
            <span className="font-mono text-[10.5px] uppercase tracking-[0.07em] text-on-deep-muted">
              Single LangGraph StateGraph
            </span>
          </div>

          <h2 className="font-display text-[22px] font-medium leading-[1.2] tracking-[-0.015em] text-on-deep sm:text-[26px]">
            Supervisor &amp; Specialized Execution Units
          </h2>

          <p className="text-[13.5px] leading-relaxed text-on-deep-muted">
            Autonomous agents do not hold user privileges or direct provider keys. Every
            external search, crawl, or enrichment request is routed and verified by the
            backend Tool Executor allowlist.
          </p>
        </div>

        {/* Orchestration Architecture Flow Legend */}
        <div className="rounded-[6px] border border-border-deep bg-[#1B2E29] px-3.5 py-2.5 lg:max-w-[360px]">
          <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.07em] text-on-deep-muted">
            <LockIcon className="h-3 w-3 shrink-0" />
            <span>Controlled Delegation Boundary</span>
          </div>
          <p className="mt-1 font-mono text-[11px] leading-relaxed text-on-deep">
            Supervisor → Discovery → Enrichment || Research → Analysis → Verification
          </p>
          <p className="mt-0.5 text-[11px] text-on-deep-muted">
            Read-only inspection · Runtime controls run only inside delegated tasks
          </p>
        </div>
      </div>

      {/* Filter & Search Bar inside Deep Forest */}
      <div className="mt-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div
          role="tablist"
          aria-label="Filter AI workforce units"
          className="flex flex-wrap items-center gap-1.5"
        >
          {AI_FILTER_TABS.map((tab, index) => {
            const isActive = filter === tab.id;
            return (
              <button
                key={tab.id}
                ref={(el) => {
                  filterTabRefs.current[tab.id] = el;
                }}
                type="button"
                role="tab"
                aria-selected={isActive}
                tabIndex={isActive ? 0 : -1}
                onClick={() => onFilterChange(tab.id)}
                onKeyDown={(e) => handleFilterTabKeyDown(e, index)}
                className={`inline-flex h-8 items-center rounded-[6px] border px-3 font-mono text-[11px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-on-deep ${
                  isActive
                    ? "border-surface-elevated bg-surface-elevated font-semibold text-text-primary shadow-[var(--shadow-control)]"
                    : "border-border-deep bg-[#1B2E29] text-on-deep-muted hover:border-on-deep-muted/60 hover:text-on-deep"
                }`}
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        <div className="w-full sm:w-64">
          <label htmlFor="ai-worker-search" className="sr-only">
            Search AI workers by name, specialization, or allowed tool
          </label>
          <input
            id="ai-worker-search"
            type="text"
            value={searchQuery}
            onChange={(event) => onSearchChange(event.target.value)}
            placeholder="Search unit, tool, or stage..."
            className="h-8 w-full rounded-[6px] border border-border-deep bg-[#1B2E29] px-3 text-xs text-on-deep placeholder:text-on-deep-muted/80 focus:border-on-deep focus:outline-none"
          />
        </div>
      </div>

      {/* Units Content */}
      {units.length === 0 ? (
        <div className="mt-5 rounded-[8px] border border-border-deep bg-[#1B2E29] px-6 py-9 text-center">
          <p className="font-display text-lg font-medium text-on-deep">
            No AI execution units match your current filter
          </p>
          <p className="mx-auto mt-1 max-w-md text-xs text-on-deep-muted">
            Clear the unit filter or tool search query to view the Supervisor and
            specialized workers.
          </p>
          <button
            type="button"
            onClick={() => {
              onFilterChange("all");
              onSearchChange("");
            }}
            className="mt-4 inline-flex h-8 items-center rounded-[6px] border border-surface-elevated bg-surface-elevated px-3 font-mono text-[11px] font-medium text-text-primary transition-colors hover:bg-section-sage focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-on-deep"
          >
            Reset AI unit filters
          </button>
        </div>
      ) : (
        <div className="mt-5 space-y-4">
          {/* Featured Supervisor & Planner Card (Orchestrator Distinct from Workers) */}
          {supervisorUnit &&
            (() => {
              const supervisorIdentity = getWorkerIdentity(supervisorUnit.stageId);
              return (
                <article
                  className={`rounded-[8px] border p-4 transition-colors sm:p-5 ${
                    selectedWorkerId === supervisorUnit.id
                      ? "border-on-deep bg-[#172824] ring-1 ring-on-deep/40"
                      : "border-border-deep bg-[#1B2E29]"
                  }`}
                >
                  <div className="flex flex-col justify-between gap-4 lg:flex-row lg:items-start">
                    <div className="min-w-0 flex-1 space-y-2.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="inline-flex items-center gap-1.5 rounded-[4px] border border-border-deep bg-surface-deep px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-on-deep">
                          <WorkerIdentityIcon
                            stageId={supervisorUnit.stageId}
                            className="h-3.5 w-3.5 text-on-deep-muted"
                          />
                          {supervisorIdentity.stageHeaderLabel}
                        </span>
                        <span className="rounded-[4px] border border-border-deep bg-surface-deep/75 px-2 py-0.5 font-mono text-[10px] font-medium text-on-deep">
                          {supervisorIdentity.categoryLabel} · Governance Control
                        </span>
                        <span className="rounded-[4px] bg-section-sage px-2 py-0.5 font-mono text-[10px] font-medium text-brand-forest">
                          {supervisorUnit.statusLabel}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-start gap-3">
                        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[6px] border border-border-deep bg-surface-deep text-on-deep">
                          <WorkerIdentityIcon
                            stageId={supervisorUnit.stageId}
                            className="h-5 w-5"
                          />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-baseline justify-between gap-2">
                            <h3 className="font-display text-[19px] font-medium text-on-deep">
                              {supervisorUnit.name}
                            </h3>
                            <span className="font-mono text-[10.5px] text-on-deep-muted">
                              {supervisorUnit.completedRunsCount} completed snapshot runs
                            </span>
                          </div>
                          <p className="mt-0.5 text-[13px] font-medium text-on-deep">
                            {supervisorUnit.specialization}
                          </p>
                        </div>
                      </div>

                      <p className="text-xs leading-relaxed text-on-deep-muted">
                        {supervisorUnit.architectureRole}
                      </p>

                      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-0.5">
                        <div className="inline-flex items-center gap-1.5 text-[11.5px] text-on-deep-muted">
                          <ShieldCheckIcon className="h-3.5 w-3.5 shrink-0 text-on-deep" />
                          <span>{supervisorUnit.guardrailNote}</span>
                        </div>
                      </div>
                    </div>

                    {/* Linked Tasks & Inspect Trigger */}
                    <div className="flex shrink-0 flex-col items-start gap-2.5 border-t border-border-deep/70 pt-3 lg:w-64 lg:items-end lg:border-t-0 lg:pt-0">
                      {supervisorUnit.linkedTasks.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5 lg:justify-end">
                          <span className="font-mono text-[10px] uppercase tracking-wider text-on-deep-muted">
                            Linked:
                          </span>
                          {supervisorUnit.linkedTasks.map((task) => (
                            <Link
                              key={task.id}
                              to={task.taskPath}
                              title={task.title}
                              className="rounded-[4px] border border-border-deep bg-surface-deep px-2 py-0.5 font-mono text-[10.5px] font-medium text-on-deep transition-colors hover:border-on-deep-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-on-deep"
                            >
                              {task.id}
                            </Link>
                          ))}
                        </div>
                      )}

                      <button
                        type="button"
                        onClick={() => onSelectWorker(supervisorUnit)}
                        className={`inline-flex h-8 items-center justify-center rounded-[6px] border px-3.5 font-mono text-[11px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-on-deep ${
                          selectedWorkerId === supervisorUnit.id
                            ? "border-on-deep bg-section-sage text-brand-forest"
                            : "border-surface-elevated bg-surface-elevated text-text-primary hover:bg-section-sage"
                        }`}
                      >
                        {selectedWorkerId === supervisorUnit.id
                          ? "Inspecting Supervisor"
                          : "Inspect Supervisor"}
                      </button>
                    </div>
                  </div>
                </article>
              );
            })()}

          {/* Specialized Execution Workers Grid (Restrained Domain-Differentiated Cards) */}
          {specialistUnits.length > 0 && (
            <div className="grid grid-cols-1 gap-3.5 lg:grid-cols-2">
              {specialistUnits.map((worker) => {
                const isSelected = selectedWorkerId === worker.id;
                const identity = getWorkerIdentity(worker.stageId);
                const statusPill = getObservedStatusPill(worker);
                const hasTools = worker.allowedTools.length > 0;

                return (
                  <article
                    key={worker.id}
                    className={`flex flex-col justify-between overflow-hidden rounded-[8px] border bg-surface-elevated text-text-primary shadow-[var(--shadow-control)] transition-[border-color,box-shadow] duration-150 motion-reduce:transition-none ${
                      identity.cardAccentRuleClass
                    } ${
                      isSelected
                        ? "border-section-sage ring-2 ring-section-sage"
                        : "border-border-deep hover:border-on-deep-muted"
                    }`}
                  >
                    <div>
                      {/* Domain-Coded Stage & Role Header Strip */}
                      <div
                        className={`flex flex-wrap items-center justify-between gap-2 border-b border-border-default px-4 py-2.5 ${identity.headerSurfaceClass}`}
                      >
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.07em] text-text-primary">
                            {identity.stageHeaderLabel}
                          </span>
                          <span
                            className={`rounded-[4px] border px-1.5 py-0.5 font-mono text-[9.5px] font-semibold uppercase tracking-wider ${identity.categoryBadgeClass}`}
                          >
                            {identity.categoryLabel}
                          </span>
                        </div>
                        <span
                          className={`inline-flex items-center rounded-[4px] border px-2 py-0.5 font-mono text-[10px] font-medium ${statusPill.className}`}
                        >
                          {statusPill.label}
                        </span>
                      </div>

                      {/* Card Body */}
                      <div className="space-y-3 p-4">
                        <div className="flex items-start justify-between gap-3">
                          <div className="flex min-w-0 items-start gap-2.5">
                            <div
                              className={`mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-[6px] border ${identity.iconContainerClass}`}
                            >
                              <WorkerIdentityIcon
                                stageId={worker.stageId}
                                className="h-[17px] w-[17px]"
                              />
                            </div>
                            <div className="min-w-0">
                              <h3 className="font-display text-[17.5px] font-medium leading-snug text-text-primary">
                                {worker.name}
                              </h3>
                              <p className="mt-0.5 font-mono text-[10.5px] text-text-metadata">
                                {identity.boundaryRole}
                              </p>
                            </div>
                          </div>
                          <span className="shrink-0 rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10px] text-text-metadata tabular-nums">
                            {worker.completedRunsCount} runs
                          </span>
                        </div>

                        <div className="space-y-1">
                          <p className="text-[12.5px] font-medium leading-snug text-text-primary">
                            {worker.specialization}
                          </p>
                          <p className="text-xs leading-relaxed text-text-secondary">
                            {worker.architectureRole}
                          </p>
                        </div>

                        {/* Tool Allowlist Section */}
                        <div className="rounded-[6px] border border-border-default bg-surface-1 px-3 py-2.5">
                          <div className="flex items-center justify-between gap-2">
                            <span className="inline-flex items-center gap-1 font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata">
                              <WrenchIcon className="h-3 w-3" />
                              Authorized Tool Allowlist
                            </span>
                            <span className="font-mono text-[9.5px] text-text-metadata">
                              Tool Executor gated
                            </span>
                          </div>

                          {hasTools ? (
                            <div className="mt-2 flex flex-wrap gap-1.5">
                              {worker.allowedTools.map((toolName) => (
                                <span
                                  key={toolName}
                                  className="rounded-[4px] border border-section-sage-border bg-surface-elevated px-2 py-0.5 font-mono text-[10.5px] text-brand-forest"
                                >
                                  {toolName}
                                </span>
                              ))}
                            </div>
                          ) : (
                            <p className="mt-1.5 font-mono text-[10.5px] text-text-secondary">
                              No external tools — operates strictly on collected workspace
                              artifacts.
                            </p>
                          )}
                        </div>

                        {/* Guardrail Notice */}
                        <div className="flex items-start gap-1.5 text-[11.5px] leading-snug text-text-metadata">
                          <ShieldCheckIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" />
                          <span>{worker.guardrailNote}</span>
                        </div>
                      </div>
                    </div>

                    {/* Card Footer */}
                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-default bg-surface-1/80 px-4 py-2.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {worker.linkedTasks.length > 0 ? (
                          <>
                            <span className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
                              Tasks:
                            </span>
                            {worker.linkedTasks.map((task) => (
                              <Link
                                key={task.id}
                                to={task.taskPath}
                                title={task.title}
                                className="rounded-[4px] border border-border-default bg-surface-elevated px-1.5 py-0.5 font-mono text-[10px] font-medium text-brand-forest transition-colors hover:border-border-interactive hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                              >
                                {task.id}
                              </Link>
                            ))}
                          </>
                        ) : (
                          <span className="font-mono text-[10px] text-text-metadata">
                            No active linked tasks
                          </span>
                        )}
                      </div>

                      <button
                        type="button"
                        onClick={() => onSelectWorker(worker)}
                        aria-label={`Inspect ${worker.name}`}
                        className={`inline-flex h-7 items-center rounded-[4px] border px-2.5 font-mono text-[10.5px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                          isSelected
                            ? "border-brand-forest bg-brand-forest text-on-deep"
                            : "border-border-interactive bg-surface-elevated text-text-primary hover:bg-surface-hover"
                        }`}
                      >
                        {isSelected ? "Inspecting" : "Inspect Unit"}
                      </button>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
