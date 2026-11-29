import { Link } from "react-router";
import { AI_WORKFORCE_UNITS } from "../data/teamMock";
import type {
  DelegationBriefConfig,
  SupervisorPlanStage,
} from "../types/workspace";
import {
  getWorkerIdentity,
  stepNumberToStageId,
} from "../utils/workerIdentity";
import { WorkerIdentityIcon } from "./TeamIcons";

export interface WorkspaceWorkforceAwarenessProps {
  config: DelegationBriefConfig;
  stages: readonly SupervisorPlanStage[];
  estimatedDurationLabel: string;
}

/**
 * Right-hand studio panel on /workspace (Section 3: Workforce & Execution Awareness).
 * Explains dynamically which specialists activate, which allowlisted tools are scoped,
 * and which policy thresholds require human approval, strictly from existing data.
 */
export function WorkspaceWorkforceAwareness({
  config,
  stages,
  estimatedDurationLabel,
}: WorkspaceWorkforceAwarenessProps) {
  const usesCrustdata = config.sources !== "Olostep Only";
  const usesOlostep = config.sources !== "Crustdata Only";
  const supervisorUnit = AI_WORKFORCE_UNITS.find(
    (unit) => unit.id === "agent-supervisor",
  );

  const scopedTools: readonly string[] = [
    ...(usesCrustdata
      ? ["crustdata_search_companies", "crustdata_enrich_company"]
      : []),
    ...(usesOlostep ? ["olostep_search_web", "olostep_scrape_page"] : []),
  ];

  return (
    <aside
      aria-label="Workforce and execution awareness"
      className="flex flex-col gap-4"
    >
      {/* 1. Deep Forest Supervisor & Execution Boundaries Card */}
      <div className="rounded-[8px] border border-border-deep bg-surface-deep p-5 text-on-deep shadow-[var(--shadow-surface)]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-deep pb-3">
          <span className="inline-flex items-center gap-1.5 font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-on-deep-muted">
            <WorkerIdentityIcon stageId="supervisor" className="h-3 w-3" />
            <span>Orchestration &amp; Controls</span>
          </span>
          <span className="rounded-[4px] border border-border-deep bg-[#1B2E29] px-2 py-0.5 font-mono text-[10px] text-on-deep tabular-nums">
            {estimatedDurationLabel}
          </span>
        </div>

        <h2 className="font-display mt-3 text-[20px] font-medium leading-snug text-on-deep">
          Supervisor Coordination Scope
        </h2>

        <p className="mt-1.5 text-xs leading-relaxed text-on-deep-muted">
          {supervisorUnit?.architectureRole ??
            "Central orchestrator — plans subtasks and manages checkpoint boundaries without holding direct external API credentials."}
        </p>

        {/* Active Specialist Flow Derived From Brief Parameters */}
        <div className="mt-4 space-y-2 border-t border-border-deep pt-3.5">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-on-deep-muted">
            Planned Execution Path ({stages.length} stages)
          </span>
          <ol className="space-y-1.5">
            {stages.map((stage) => {
              const isSkipped = stage.workerName === "Queued Skip";
              const stageId = stepNumberToStageId(stage.stepNumber);
              const identity = stageId ? getWorkerIdentity(stageId) : null;
              const specialistTitle = isSkipped
                ? "Queued Skip"
                : identity?.canonicalName ?? stage.workerName;
              const detailText =
                !isSkipped &&
                identity &&
                identity.canonicalName !== stage.workerName
                  ? stage.workerName
                  : stage.detail;
              return (
                <li
                  key={stage.stepNumber}
                  className={`flex items-center justify-between gap-2 rounded-[6px] border px-3 py-2 text-xs ${
                    isSkipped
                      ? "border-border-deep/60 bg-[#1B2E29]/60 text-on-deep-muted opacity-75"
                      : stage.isVerification
                        ? "border-section-sage-border/40 bg-[#1B2E29] text-on-deep"
                        : "border-border-deep bg-[#1B2E29] text-on-deep"
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    {stageId && (
                      <WorkerIdentityIcon
                        stageId={stageId}
                        className="h-3.5 w-3.5 shrink-0 text-on-deep-muted"
                      />
                    )}
                    <div className="min-w-0">
                      <div className="font-mono text-[10px] uppercase tracking-wider text-on-deep-muted">
                        {stage.stageLabel}
                        {identity ? ` · ${identity.categoryLabel}` : ""}
                      </div>
                      <div className="truncate font-medium text-on-deep">
                        {specialistTitle}
                      </div>
                    </div>
                  </div>
                  <span className="shrink-0 font-mono text-[10px] text-on-deep-muted">
                    {detailText}
                  </span>
                </li>
              );
            })}
          </ol>
        </div>

        {/* Scoped Tool Allowlist */}
        <div className="mt-4 space-y-2 border-t border-border-deep pt-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-on-deep-muted">
              Tool Executor Allowlist
            </span>
            <span className="font-mono text-[9.5px] text-on-deep-muted">
              Read-only MVP
            </span>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {scopedTools.map((toolName) => (
              <span
                key={toolName}
                className="rounded-[4px] border border-border-deep bg-[#1B2E29] px-2 py-0.5 font-mono text-[10.5px] text-on-deep"
              >
                {toolName}
              </span>
            ))}
          </div>
          <p className="text-[11px] leading-relaxed text-on-deep-muted">
            Workers invoke tools solely via the centralized backend{" "}
            <code className="rounded-[3px] bg-[#1B2E29] px-1 font-mono text-[10px] text-on-deep">
              backend/tools/
            </code>{" "}
            gatekeeper.
          </p>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-border-deep pt-3 font-mono text-[10.5px]">
          <Link
            to="/team#ai-workforce-units"
            className="text-on-deep underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-on-deep"
          >
            Inspect AI Workforce →
          </Link>
          <Link
            to="/tasks"
            className="text-on-deep-muted underline-offset-4 hover:text-on-deep hover:underline focus-visible:outline-2 focus-visible:outline-on-deep"
          >
            Activity Queue →
          </Link>
        </div>
      </div>

      {/* 2. Human Approval Gates & Expected Deliverable Card */}
      <div className="rounded-[8px] border border-section-ochre-border bg-section-ochre/35 p-4 shadow-[var(--shadow-control)]">
        <div className="flex items-center justify-between gap-2">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-warning">
            Human Governance Gates
          </span>
          <Link
            to="/approvals"
            className="font-mono text-[10.5px] font-medium text-brand-forest underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-focus-ring"
          >
            Approvals Queue →
          </Link>
        </div>

        <p className="mt-2 text-xs leading-relaxed text-text-secondary">
          Execution automatically pauses (
          <code className="rounded-[3px] bg-surface-elevated px-1 font-mono text-[10.5px] text-text-primary">
            waiting_approval
          </code>
          ) if a subtask exceeds default crawl caps (e.g. &gt;10 domains) or
          organization quota limits.
        </p>

        <div className="mt-3 rounded-[6px] border border-section-ochre-border bg-surface-elevated p-3 text-xs">
          <span className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
            Expected Output Deliverable
          </span>
          <p className="mt-1 font-medium text-text-primary">
            9-Section Comparison Dossier ({config.entities} accounts ·{" "}
            {config.region})
          </p>
          <p className="mt-0.5 text-[11.5px] text-text-secondary">
            Separates verified Crustdata/Olostep facts, AI fit assessments, and
            open information gaps ({config.depth} analysis).
          </p>
        </div>
      </div>
    </aside>
  );
}
