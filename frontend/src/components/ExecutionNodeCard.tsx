import { useMotionPreference } from "../context/MotionPreferenceContext";
import {
  NODE_STATUS_VISUALS,
  resolveEffectiveNodeStatus,
} from "../utils/executionStatus";
import type { ExecutionNodeItem } from "../types/execution";
import { getWorkerIdentity } from "../utils/workerIdentity";
import { StatusBadge, type TaskStatus } from "./StatusBadge";
import { WorkerIdentityIcon } from "./TeamIcons";

export interface ExecutionNodeCardProps {
  node: ExecutionNodeItem;
  taskStatus?: TaskStatus;
  selected: boolean;
  disableActivePulse?: boolean;
}

const DARK_SUPERVISOR_BADGE_OVERRIDES: Partial<Record<TaskStatus, string>> = {
  queued: "!bg-surface-elevated !text-text-primary !border-border-default",
  planning: "!bg-section-mist !text-info !border-section-mist-border",
  running: "!bg-section-mist !text-info !border-section-mist-border",
  verifying: "!bg-section-sage !text-brand-forest !border-section-sage-border",
  waiting_input: "!bg-section-ochre !text-text-primary !border-info",
  waiting_approval:
    "!bg-section-ochre !text-warning !border-section-ochre-border",
  completed: "!bg-section-sage !text-success !border-success/45",
  failed: "!bg-section-clay !text-danger !border-danger/45",
};

export function StageIdentityIcon({
  node,
  className = "h-3.5 w-3.5 shrink-0",
}: {
  node: ExecutionNodeItem;
  className?: string;
}) {
  return <WorkerIdentityIcon stageId={node.id} className={className} />;
}

/**
 * Shared visual node card for Supervisor (orchestrator identity) and bounded Worker stages
 * in React Flow, keeping exact 240px footprint within the DAG topology.
 */
export function ExecutionNodeCard({
  node,
  taskStatus,
  selected,
  disableActivePulse = false,
}: ExecutionNodeCardProps) {
  const { reducedMotion } = useMotionPreference();
  const effectiveStatus = resolveEffectiveNodeStatus(node, taskStatus);
  const visual = NODE_STATUS_VISUALS[effectiveStatus];
  const identity = getWorkerIdentity(node.id);
  const isSupervisor = node.role === "supervisor" || identity.isOrchestrator;
  const isDarkSupervisor = isSupervisor && effectiveStatus !== "cancelled";

  const kicker = identity.compactKicker;
  const footerMeta = isSupervisor
    ? "LangGraph Router"
    : node.allowedTools.length > 0
      ? `${node.allowedTools.length} ${node.allowedTools.length === 1 ? "tool" : "tools"}`
      : node.id === "verification"
        ? "Fact audit · Report"
        : "Analysis · No tools";

  const cardSurfaceClasses = isSupervisor
    ? selected
      ? visual.supervisorSelectedClass
      : visual.supervisorCardClass
    : selected
      ? visual.selectedCardClass
      : visual.cardClass;

  const progressBarClass = isDarkSupervisor
    ? visual.supervisorProgressClass
    : visual.progressBarClass;

  const badgeOverrideClass = isDarkSupervisor
    ? DARK_SUPERVISOR_BADGE_OVERRIDES[effectiveStatus] ?? ""
    : "";

  const shouldPulse = visual.pulseDot && !disableActivePulse && !reducedMotion;

  return (
    <div
      data-testid={`execution-node-${node.id}`}
      data-node-status={effectiveStatus}
      data-node-role={node.role}
      className={`w-[240px] rounded-[8px] border p-3 text-left transition-[border-color,box-shadow,background-color] duration-150 motion-reduce:transition-none ${cardSurfaceClasses}`}
    >
      {/* Top Kicker + Identity Icon + Explicit Status Pill */}
      <div className="flex items-center justify-between gap-1.5">
        <span
          className={`inline-flex min-w-0 items-center gap-1 font-mono text-[9.5px] font-semibold uppercase tracking-[0.02em] whitespace-nowrap ${
            isDarkSupervisor ? "text-on-deep-muted" : "text-text-metadata"
          }`}
        >
          <StageIdentityIcon node={node} className="h-3 w-3 shrink-0" />
          <span data-kicker-text className="truncate">
            {kicker}
          </span>
        </span>

        <StatusBadge
          tone={visual.tone}
          label={visual.label}
          showDot
          className={`shrink-0 !gap-1 !px-1.5 !py-0 !text-[9.5px] !leading-3.5 ${badgeOverrideClass}`}
        />
      </div>

      {/* Node Title & Specialization Subtitle */}
      <div className="mt-1.5 min-w-0">
        <div className="flex items-center gap-1.5">
          {shouldPulse && (
            <span
              aria-hidden="true"
              className={`h-1.5 w-1.5 shrink-0 rounded-full animate-pulse motion-reduce:animate-none ${
                isDarkSupervisor ? "bg-section-mist" : visual.dotClass
              }`}
            />
          )}
          <h3
            className={`truncate text-[13.5px] font-semibold leading-snug ${
              isDarkSupervisor ? "text-on-deep" : "text-text-primary"
            }`}
          >
            {node.name}
          </h3>
        </div>
        <p
          className={`truncate font-mono text-[10px] ${
            isDarkSupervisor ? "text-on-deep-muted" : "text-text-metadata"
          }`}
        >
          {node.workerSubtitle}
        </p>
      </div>

      {/* Concise Activity Summary */}
      <p
        className={`mt-1.5 line-clamp-2 min-h-[30px] text-[11px] leading-[15px] ${
          isDarkSupervisor ? "text-on-deep/90" : "text-text-secondary"
        }`}
      >
        {effectiveStatus === "cancelled" && node.status !== "completed"
          ? "Execution stopped before completion (local preview)."
          : node.activitySummary}
      </p>

      {/* Tool Scope / Progress Bar & Timing Telemetry */}
      <div
        className={`mt-2 border-t pt-1.5 ${
          isDarkSupervisor ? "border-border-deep" : "border-border-default"
        }`}
      >
        <div
          className={`flex items-center justify-between gap-2 font-mono text-[10px] ${
            isDarkSupervisor ? "text-on-deep-muted" : "text-text-metadata"
          }`}
        >
          <span className="truncate">{footerMeta}</span>
          <span className="shrink-0 tabular-nums">
            {node.progress}% ·{" "}
            {effectiveStatus === "cancelled" ? "Halted" : node.elapsedLabel}
          </span>
        </div>
        <div
          role="progressbar"
          aria-label={`${node.name} progress (${visual.label})`}
          aria-valuenow={node.progress}
          aria-valuemin={0}
          aria-valuemax={100}
          className={`mt-1 h-1.5 w-full overflow-hidden rounded-[2px] ${
            isDarkSupervisor ? "bg-[#1B2E29]" : "bg-canvas"
          }`}
        >
          <div
            className={`h-full transition-[width] duration-150 motion-reduce:transition-none ${progressBarClass}`}
            style={{ width: `${node.progress}%` }}
          />
        </div>
      </div>
    </div>
  );
}
