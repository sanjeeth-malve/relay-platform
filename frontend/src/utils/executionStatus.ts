import type { BadgeTone, TaskStatus } from "../components/StatusBadge";
import type {
  ExecutionLogLevel,
  ExecutionNodeItem,
} from "../types/execution";

export interface NodeStatusVisual {
  label: string;
  shortHint: string;
  tone: BadgeTone;
  cardClass: string;
  selectedCardClass: string;
  supervisorCardClass: string;
  supervisorSelectedClass: string;
  progressBarClass: string;
  supervisorProgressClass: string;
  dotClass: string;
  pulseDot: boolean;
}

/**
 * Unified 9-state presentation system covering every documented TaskStatus while maintaining
 * strict semantic distinction:
 * - `running` (Slate-Blue info) vs `verifying` (Soft Sage / Deep Forest audit)
 * - `waiting_input` (Soft Ochre clarification) vs `waiting_approval` (Warm Clay governance gate)
 * - `completed` (Emerald verified) vs `failed` (Warm Clay / Danger halt)
 * - `queued` (stone waiting) vs `planning` (dashed Mist plan decomposition) vs `cancelled` (halted stone)
 */
export const NODE_STATUS_VISUALS: Record<TaskStatus, NodeStatusVisual> = {
  queued: {
    label: "Queued",
    shortHint: "Awaiting upstream pickup",
    tone: "neutral",
    cardClass:
      "border-border-default bg-surface-1 hover:border-border-interactive",
    selectedCardClass:
      "border-brand-forest bg-surface-elevated ring-2 ring-brand-forest/25 shadow-[var(--shadow-elevated)]",
    supervisorCardClass:
      "border-border-deep bg-surface-deep text-on-deep hover:border-on-deep-muted",
    supervisorSelectedClass:
      "border-on-deep bg-surface-deep text-on-deep ring-2 ring-on-deep/45 shadow-[var(--shadow-elevated)]",
    progressBarClass: "bg-text-metadata",
    supervisorProgressClass: "bg-on-deep-muted",
    dotClass: "bg-text-metadata",
    pulseDot: false,
  },
  planning: {
    label: "Planning",
    shortHint: "Supervisor decomposing DAG subtasks",
    tone: "planning",
    cardClass:
      "border-dashed border-info/55 bg-section-mist/45 hover:border-info",
    selectedCardClass:
      "border-info bg-section-mist/75 ring-2 ring-info/30 shadow-[var(--shadow-elevated)]",
    supervisorCardClass:
      "border-dashed border-section-mist bg-surface-deep text-on-deep hover:border-on-deep",
    supervisorSelectedClass:
      "border-on-deep bg-surface-deep text-on-deep ring-2 ring-section-mist/60 shadow-[var(--shadow-elevated)]",
    progressBarClass: "bg-info",
    supervisorProgressClass: "bg-section-mist",
    dotClass: "border-[1.5px] border-info bg-transparent",
    pulseDot: false,
  },
  running: {
    label: "Running",
    shortHint: "Worker actively executing tools",
    tone: "info",
    cardClass:
      "border-info/60 bg-surface-elevated shadow-[var(--shadow-surface)] hover:border-info",
    selectedCardClass:
      "border-info bg-section-mist/55 ring-2 ring-info/35 shadow-[var(--shadow-elevated)]",
    supervisorCardClass:
      "border-section-mist-border bg-surface-deep text-on-deep shadow-[var(--shadow-surface)] hover:border-on-deep",
    supervisorSelectedClass:
      "border-on-deep bg-surface-deep text-on-deep ring-2 ring-section-mist/75 shadow-[var(--shadow-elevated)]",
    progressBarClass: "bg-info",
    supervisorProgressClass: "bg-section-mist",
    dotClass: "bg-info",
    pulseDot: true,
  },
  waiting_input: {
    label: "Waiting Input",
    shortHint: "Paused pending user clarification",
    tone: "input",
    cardClass:
      "border-info/45 bg-section-ochre/65 hover:border-info",
    selectedCardClass:
      "border-info bg-section-ochre/90 ring-2 ring-info/30 shadow-[var(--shadow-elevated)]",
    supervisorCardClass:
      "border-section-ochre-border bg-surface-deep text-on-deep hover:border-section-ochre",
    supervisorSelectedClass:
      "border-section-ochre bg-surface-deep text-on-deep ring-2 ring-section-ochre/60 shadow-[var(--shadow-elevated)]",
    progressBarClass: "bg-info",
    supervisorProgressClass: "bg-section-ochre",
    dotClass: "bg-info",
    pulseDot: false,
  },
  waiting_approval: {
    label: "Waiting Approval",
    shortHint: "Governance gate awaiting manager review",
    tone: "amber",
    cardClass:
      "border-warning-border/65 bg-section-clay/50 hover:border-warning-border",
    selectedCardClass:
      "border-warning-border bg-section-clay/80 ring-2 ring-warning/30 shadow-[var(--shadow-elevated)]",
    supervisorCardClass:
      "border-warning-border bg-surface-deep text-on-deep ring-1 ring-warning-border/50 hover:border-section-ochre",
    supervisorSelectedClass:
      "border-section-ochre bg-surface-deep text-on-deep ring-2 ring-warning-border shadow-[var(--shadow-elevated)]",
    progressBarClass: "bg-warning",
    supervisorProgressClass: "bg-section-ochre",
    dotClass: "bg-warning",
    pulseDot: false,
  },
  verifying: {
    label: "Verifying",
    shortHint: "Auditing facts & citing open gaps",
    tone: "forest",
    cardClass:
      "border-brand-forest/60 bg-section-sage/45 shadow-[var(--shadow-surface)] hover:border-brand-forest",
    selectedCardClass:
      "border-brand-forest bg-section-sage/75 ring-2 ring-brand-forest/35 shadow-[var(--shadow-elevated)]",
    supervisorCardClass:
      "border-section-sage-border bg-surface-deep text-on-deep hover:border-section-sage",
    supervisorSelectedClass:
      "border-section-sage bg-surface-deep text-on-deep ring-2 ring-section-sage/65 shadow-[var(--shadow-elevated)]",
    progressBarClass: "bg-brand-forest",
    supervisorProgressClass: "bg-section-sage",
    dotClass: "bg-brand-forest",
    pulseDot: true,
  },
  completed: {
    label: "Completed",
    shortHint: "Verified output & evidence finalized",
    tone: "emerald",
    cardClass:
      "border-success/45 bg-surface-elevated hover:border-success",
    selectedCardClass:
      "border-success bg-section-sage/55 ring-2 ring-success/30 shadow-[var(--shadow-elevated)]",
    supervisorCardClass:
      "border-border-deep bg-surface-deep text-on-deep hover:border-section-sage-border",
    supervisorSelectedClass:
      "border-section-sage-border bg-surface-deep text-on-deep ring-2 ring-section-sage/55 shadow-[var(--shadow-elevated)]",
    progressBarClass: "bg-success",
    supervisorProgressClass: "bg-section-sage",
    dotClass: "bg-success",
    pulseDot: false,
  },
  failed: {
    label: "Failed",
    shortHint: "Subtask halted on error or quota guard",
    tone: "danger",
    cardClass:
      "border-danger/60 bg-section-clay/55 hover:border-danger",
    selectedCardClass:
      "border-danger bg-section-clay/85 ring-2 ring-danger/30 shadow-[var(--shadow-elevated)]",
    supervisorCardClass:
      "border-danger bg-[#321E1C] text-on-deep hover:border-danger",
    supervisorSelectedClass:
      "border-danger bg-[#321E1C] text-on-deep ring-2 ring-danger/60 shadow-[var(--shadow-elevated)]",
    progressBarClass: "bg-danger",
    supervisorProgressClass: "bg-danger",
    dotClass: "bg-danger",
    pulseDot: false,
  },
  cancelled: {
    label: "Cancelled",
    shortHint: "Execution stopped in local preview",
    tone: "cancelled",
    cardClass:
      "border-dashed border-border-interactive/70 bg-surface-2/85 opacity-85 hover:border-border-strong",
    selectedCardClass:
      "border-border-strong bg-surface-2 ring-2 ring-border-interactive/40 shadow-[var(--shadow-surface)]",
    supervisorCardClass:
      "border-dashed border-border-interactive bg-surface-2 text-text-primary hover:border-border-strong",
    supervisorSelectedClass:
      "border-border-strong bg-surface-2 text-text-primary ring-2 ring-border-interactive/50 shadow-[var(--shadow-surface)]",
    progressBarClass: "bg-text-disabled",
    supervisorProgressClass: "bg-text-disabled",
    dotClass: "bg-text-disabled",
    pulseDot: false,
  },
};

/**
 * Derives UI-level visual status for a DAG node without mutating underlying mock task records.
 * - Maps top-level `verifying` on the Verification stage (`RLY-103`) to explicit `verifying` identity.
 * - Converts non-completed stages to `cancelled` when a task execution is locally cancelled so
 *   cancelled runs never resemble active runs.
 */
export function resolveEffectiveNodeStatus(
  node: ExecutionNodeItem,
  taskStatus?: TaskStatus,
): TaskStatus {
  if (taskStatus === "cancelled") {
    return node.status === "completed" ? "completed" : "cancelled";
  }
  if (
    taskStatus === "verifying" &&
    node.id === "verification" &&
    node.status === "running"
  ) {
    return "verifying";
  }
  return node.status;
}

export interface LogLevelVisual {
  badgeLabel: string;
  rowClass: string;
  badgeClass: string;
  messageClass: string;
}

export const LOG_LEVEL_VISUALS: Record<ExecutionLogLevel, LogLevelVisual> = {
  info: {
    badgeLabel: "INFO",
    rowClass: "border-l-2 border-transparent pl-2.5",
    badgeClass: "text-info border-info/30 bg-section-mist/70",
    messageClass: "text-text-secondary",
  },
  warning: {
    badgeLabel: "WARN",
    rowClass:
      "border-l-2 border-warning-border bg-section-ochre/40 py-1.5 pl-2.5 pr-2 rounded-r-[4px]",
    badgeClass: "text-warning border-warning-border/45 bg-section-ochre",
    messageClass: "text-text-primary",
  },
  error: {
    badgeLabel: "ERROR",
    rowClass:
      "border-l-2 border-danger bg-section-clay/50 py-1.5 pl-2.5 pr-2 rounded-r-[4px]",
    badgeClass: "text-danger border-danger/40 bg-section-clay",
    messageClass: "text-text-primary",
  },
};

/**
 * Validates external URLs strictly before rendering clickable links.
 */
export function toSafeExternalUrl(rawUrl: string): string | null {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.toString();
    }
    return null;
  } catch {
    return null;
  }
}
