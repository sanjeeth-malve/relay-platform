import { Link } from "react-router";
import type { SupervisorPlanStage } from "../types/workspace";
import {
  getWorkerIdentity,
  stepNumberToStageId,
} from "../utils/workerIdentity";
import { StatusBadge } from "./StatusBadge";
import { WorkerIdentityIcon } from "./TeamIcons";

export interface SupervisorPlanPreviewProps {
  estimatedDurationLabel: string;
  stages: SupervisorPlanStage[];
}

/**
 * 5-Stage Supervisor Execution Approach Preview (#supervisor-plan).
 * Dynamically reflects Depth & Authorized Data Sources choices on /workspace.
 */
export function SupervisorPlanPreview({
  estimatedDurationLabel,
  stages,
}: SupervisorPlanPreviewProps) {
  return (
    <section
      aria-label="Supervisor plan preview"
      className="rounded-[8px] border border-section-mist-border bg-section-mist/55 p-4 shadow-[var(--shadow-control)] sm:p-5"
    >
      {/* Header Row */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-section-mist-border pb-3 font-mono text-[11px]">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="inline-flex items-center gap-1.5 font-semibold uppercase tracking-wider text-text-primary">
            <WorkerIdentityIcon
              stageId="supervisor"
              className="h-3.5 w-3.5 text-brand-forest"
            />
            <span>Supervisor Plan Preview</span>
          </h2>
          <StatusBadge
            tone="neutral"
            label="Single LangGraph Blueprint"
            showDot={false}
          />
        </div>
        <div className="flex flex-wrap items-center gap-1.5 uppercase tracking-wider text-text-secondary">
          <span className="tabular-nums">{estimatedDurationLabel}</span>
          <span aria-hidden="true">·</span>
          <span>5 STAGES</span>
          <span aria-hidden="true">·</span>
          <span className="font-medium text-success">VERIFICATION ON</span>
        </div>
      </div>

      {/* 5 Pipeline Stage Cards */}
      <ol className="mt-4 grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
        {stages.map((stage) => {
          const isVerify = Boolean(stage.isVerification);
          const isSkipped = stage.workerName === "Queued Skip";
          const stageId = stepNumberToStageId(stage.stepNumber);
          const identity = stageId ? getWorkerIdentity(stageId) : null;
          const specialistTitle = isSkipped
            ? "Queued Skip"
            : identity?.canonicalName ?? stage.workerName;
          const channelMeta =
            !isSkipped && identity && identity.canonicalName !== stage.workerName
              ? `${stage.workerName} · ${stage.detail}`
              : stage.detail;

          return (
            <li
              key={stage.stepNumber}
              className={`flex min-w-0 flex-col justify-between gap-1.5 rounded-[6px] border p-3 transition-colors ${
                isVerify
                  ? "border-section-sage-border bg-section-sage/65"
                  : isSkipped
                    ? "border-border-default bg-surface-1/75 opacity-75"
                    : "border-border-default bg-surface-elevated"
              } ${!isSkipped && identity ? identity.topRuleClass : ""}`}
            >
              <div className="min-w-0">
                <div
                  className={`mb-1 flex items-center justify-between gap-1 font-mono text-[10px] uppercase tracking-wider ${
                    isVerify ? "text-success" : "text-info"
                  }`}
                >
                  <span className="inline-flex min-w-0 items-center gap-1 truncate font-semibold">
                    {stageId && (
                      <WorkerIdentityIcon
                        stageId={stageId}
                        className="h-3 w-3 shrink-0"
                      />
                    )}
                    <span className="truncate">{stage.stageLabel}</span>
                  </span>
                  {identity && !isSkipped && (
                    <span
                      className={`shrink-0 rounded-[3px] border px-1 py-0 text-[9px] font-semibold ${identity.categoryBadgeClass}`}
                    >
                      {identity.categoryLabel}
                    </span>
                  )}
                </div>
                <div className="text-[13px] font-semibold leading-snug text-text-primary">
                  {specialistTitle}
                </div>
              </div>
              <div
                className={`pt-1 font-mono text-[10px] leading-snug ${
                  isVerify ? "text-brand-forest" : "text-text-metadata"
                }`}
              >
                {channelMeta}
              </div>
            </li>
          );
        })}
      </ol>

      {/* Bottom Link Strip */}
      <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-section-mist-border pt-3 font-mono text-[11px] text-text-secondary">
        <div className="flex flex-wrap items-center gap-2 sm:gap-3">
          <span>
            ORCHESTRATION:{" "}
            <span className="font-medium text-text-primary">
              SUPERVISOR + 5 WORKER STAGES
            </span>
          </span>
        </div>

        <Link
          to="/tasks"
          className="inline-flex items-center gap-1.5 rounded-[4px] font-medium text-brand-forest underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
        >
          <span>View Activity &amp; Execution Queue →</span>
        </Link>
      </div>
    </section>
  );
}
