import {
  getApprovalTaskContext,
} from "../utils/approvalIntegrity";
import { StatusBadge, type BadgeTone } from "./StatusBadge";
import type {
  ApprovalDecisionStatus,
  ApprovalRecord,
  ApprovalRiskLevel,
} from "../types/approvals";

export interface ApprovalQueueItemProps {
  item: ApprovalRecord;
  selected: boolean;
  onSelect: (id: string) => void;
}

const RISK_CLASSES: Record<ApprovalRiskLevel, string> = {
  high: "border-danger/40 bg-section-clay text-danger",
  medium: "border-warning-border/45 bg-section-ochre/80 text-warning",
  low: "border-border-interactive/50 bg-surface-2 text-text-secondary",
};

const STATUS_BADGE_MAP: Record<
  ApprovalDecisionStatus,
  { tone: BadgeTone; label: string }
> = {
  pending: { tone: "amber", label: "Pending" },
  approved: { tone: "emerald", label: "Approved" },
  rejected: { tone: "danger", label: "Rejected" },
};

export function ApprovalQueueItem({
  item,
  selected,
  onSelect,
}: ApprovalQueueItemProps) {
  const statusMeta = STATUS_BADGE_MAP[item.status];
  const taskCtx = getApprovalTaskContext(item);

  return (
    <button
      type="button"
      onClick={() => onSelect(item.id)}
      aria-pressed={selected}
      data-testid={`approval-queue-item-${item.id}`}
      className={`w-full border-l-[3px] p-4 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring ${
        selected
          ? item.status === "pending"
            ? "border-l-brand-forest bg-section-ochre/35"
            : "border-l-brand-forest bg-surface-2"
          : item.status === "pending"
            ? "border-l-transparent bg-surface-elevated hover:bg-section-ochre/20"
            : "border-l-transparent bg-canvas hover:bg-surface-1"
      }`}
    >
      {/* Top Meta Row */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
          <span className="rounded-[4px] border border-section-clay-border bg-section-clay/55 px-1.5 py-0.5 font-semibold text-text-primary">
            {item.id}
          </span>
          <span className="font-medium text-brand-forest">{item.taskId}</span>
          <span
            className={`rounded-[4px] border px-1.5 py-0 uppercase tracking-wider ${RISK_CLASSES[item.riskLevel]}`}
          >
            {item.categoryLabel}
          </span>
        </div>

        <time className="font-mono text-[10px] text-text-metadata tabular-nums whitespace-nowrap">
          {item.submittedAtLabel}
        </time>
      </div>

      {/* Requested Action Title */}
      <h2 className="mt-2 text-[13.5px] font-semibold leading-snug text-text-primary">
        {item.requestedAction}
      </h2>

      {/* Task Title, Worker & Resource Scope */}
      <p className="mt-1 truncate text-xs text-text-secondary">
        {item.taskTitle} · {item.requestingWorker}
      </p>
      <p className="mt-0.5 truncate font-mono text-[10.5px] text-text-metadata">
        Scope: {item.proposedScope} · {item.authorizedTool}
      </p>

      {/* Task State Conflict Indicator (grounded in TASK_EXECUTION_MOCKS) */}
      {taskCtx.stateConflictKind === "task_failed" && (
        <div className="mt-2 inline-flex items-center rounded-[4px] border border-danger/35 bg-section-clay/65 px-2 py-0.5 font-mono text-[10px] font-medium text-danger">
          Linked task {item.taskId} failed
        </div>
      )}
      {taskCtx.stateConflictKind === "task_not_paused" && (
        <div className="mt-2 inline-flex items-center rounded-[4px] border border-info/35 bg-section-mist px-2 py-0.5 font-mono text-[10px] font-medium text-info">
          Task {item.taskId} is {taskCtx.linkedTaskStatus}
        </div>
      )}

      {/* Bottom Risk & Status Row */}
      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-border-default/65 pt-2 font-mono text-[10px]">
        <span className="font-medium text-text-secondary">
          {item.riskSummary}
        </span>
        <StatusBadge
          tone={statusMeta.tone}
          label={statusMeta.label}
          showDot
          className="px-1.5 py-0 text-[10px]"
        />
      </div>
    </button>
  );
}
