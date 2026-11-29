import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import type {
  ApprovalDecisionStatus,
  ApprovalRecord,
  ApprovalRiskLevel,
} from "../types/approvals";
import {
  getApprovalTaskContext,
  type GovernanceRoleLens,
} from "../utils/approvalIntegrity";
import { ApprovalDecisionModal } from "./ApprovalDecisionModal";
import { Button } from "./Button";
import { StatusBadge, type BadgeTone } from "./StatusBadge";

export interface ApprovalDetailPanelProps {
  item: ApprovalRecord | null;
  roleLens: GovernanceRoleLens;
  onApprove: (id: string, note: string) => void;
  onReject: (id: string, reason: string) => void;
}

const RISK_TONE: Record<ApprovalRiskLevel, BadgeTone> = {
  high: "danger",
  medium: "amber",
  low: "neutral",
};

const DECISION_BADGE: Record<
  ApprovalDecisionStatus,
  { tone: BadgeTone; label: string }
> = {
  pending: { tone: "amber", label: "Awaiting Human Gate" },
  approved: { tone: "emerald", label: "Approved (Local Prototype)" },
  rejected: { tone: "danger", label: "Rejected (Local Prototype)" },
};

/**
 * Governance Decision Dossier Panel (Section 4C & 4D).
 * Explains requested action, task cross-reference context, logs/evidence, consequences,
 * role authorization lock state, and enforces two-step confirmation for decisions.
 */
export function ApprovalDetailPanel({
  item,
  roleLens,
  onApprove,
  onReject,
}: ApprovalDetailPanelProps) {
  const bodyScrollRef = useRef<HTMLDivElement>(null);
  const [auditNote, setAuditNote] = useState("");
  const [pendingModalMode, setPendingModalMode] = useState<
    "approve" | "reject" | null
  >(null);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">(
    "idle",
  );

  useEffect(() => {
    setAuditNote("");
    setPendingModalMode(null);
    setCopyState("idle");
  }, [item?.id, item?.status]);

  useEffect(() => {
    if (bodyScrollRef.current) {
      bodyScrollRef.current.scrollTop = 0;
    }
  }, [item?.id]);

  useEffect(() => {
    if (copyState === "idle") return;
    const timer = window.setTimeout(() => setCopyState("idle"), 2000);
    return () => window.clearTimeout(timer);
  }, [copyState]);

  const formattedPayload = useMemo(
    () => (item ? JSON.stringify(item.payloadPreview, null, 2) : ""),
    [item],
  );

  const taskContext = useMemo(
    () => (item ? getApprovalTaskContext(item) : null),
    [item],
  );

  if (!item) {
    return (
      <section
        aria-label="Approval Detail"
        className="flex min-h-[340px] min-w-0 flex-1 flex-col items-center justify-center overflow-hidden bg-canvas p-6 text-center lg:min-h-0"
      >
        <p className="font-mono text-xs uppercase tracking-wider text-text-metadata">
          No Approval Selected
        </p>
        <p className="mt-1.5 max-w-md text-xs leading-relaxed text-text-secondary">
          Select an approval item from the governance queue or adjust your
          search and status filters.
        </p>
      </section>
    );
  }

  const badge = DECISION_BADGE[item.status];
  const isPending = item.status === "pending";
  const isAuthorizedReviewer = roleLens === "reviewer_admin";

  const handleCopyPayload = async () => {
    try {
      await navigator.clipboard.writeText(formattedPayload);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  };

  return (
    <section
      aria-label="Approval Detail"
      className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-canvas lg:h-full"
    >
      {/* Scrollable Decision Context Body */}
      <div
        ref={bodyScrollRef}
        data-testid="approval-detail-scroll"
        className="relay-subtle-scroll space-y-4 p-4 sm:p-5 lg:min-h-0 lg:flex-1 lg:overflow-y-auto"
      >
        {/* 1. Request Header & Cross-Reference Link */}
        <div className="space-y-2 border-b border-border-default pb-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-[4px] border border-section-clay-border bg-section-clay/65 px-2 py-0.5 font-mono text-xs font-semibold text-text-primary">
                {item.id}
              </span>
              <span className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-xs font-medium text-brand-forest">
                {item.taskId}
              </span>
              <StatusBadge tone={badge.tone} label={badge.label} showDot />
              <StatusBadge
                tone={RISK_TONE[item.riskLevel]}
                label={item.riskSummary}
                showDot={false}
              />
            </div>

            {item.taskPath && (
              <Link
                to={item.taskPath}
                className="inline-flex h-7 items-center gap-1 rounded-[4px] border border-border-interactive bg-surface-elevated px-2.5 font-mono text-[11px] font-medium text-brand-forest transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
              >
                <span>Inspect Execution Graph</span>
                <span aria-hidden="true">→</span>
              </Link>
            )}
          </div>

          <h2 className="font-display text-[21px] font-medium leading-snug text-text-primary sm:text-[23px]">
            {item.requestedAction}
          </h2>

          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-[11px] text-text-secondary">
            <span>Task: {item.taskTitle}</span>
            <span aria-hidden="true">·</span>
            <span>Initiated by {item.requestingWorker}</span>
            {taskContext?.linkedTaskStage && (
              <>
                <span aria-hidden="true">·</span>
                <span>Task Stage: {taskContext.linkedTaskStage}</span>
              </>
            )}
          </div>
        </div>

        {/* 2. Honest Task-Approval Consistency Callout (e.g. APR-098 / APR-094) */}
        {taskContext && taskContext.stateConflictKind !== "none" && (
          <div
            role="note"
            className={`flex flex-col justify-between gap-2 rounded-[6px] border px-3.5 py-2.5 text-xs sm:flex-row sm:items-center ${
              taskContext.stateConflictKind === "task_failed"
                ? "border-danger/40 bg-section-clay/60 text-danger"
                : "border-info/35 bg-section-mist/65 text-text-primary"
            }`}
          >
            <div>
              <span className="font-mono text-[10.5px] font-semibold uppercase tracking-wider">
                {taskContext.stateConflictKind === "task_failed"
                  ? "Task State Conflict:"
                  : "Task Sync Notice:"}
              </span>{" "}
              <span>{taskContext.stateConflictNote}</span>
            </div>
            {item.taskPath && (
              <Link
                to={item.taskPath}
                className="shrink-0 font-mono text-[11px] font-semibold underline-offset-4 hover:underline whitespace-nowrap"
              >
                Inspect {item.taskId} →
              </Link>
            )}
          </div>
        )}

        {/* 3. Tool, Resource Scope & Impact Breakdown */}
        <div className="grid grid-cols-1 divide-y divide-border-default rounded-[8px] border border-border-default bg-surface-1 md:grid-cols-3 md:divide-x md:divide-y-0">
          <div className="min-w-0 p-3.5">
            <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
              Authorized Tool / Boundary
            </span>
            <p className="mt-1 text-[13.5px] font-semibold text-text-primary [overflow-wrap:anywhere]">
              {item.authorizedTool}
            </p>
            <p className="mt-0.5 font-mono text-[10.5px] text-text-metadata [overflow-wrap:anywhere]">
              {item.toolVersion}
            </p>
          </div>

          <div className="min-w-0 p-3.5">
            <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
              Requested Resource Scope
            </span>
            <p className="mt-1 font-mono text-[13px] font-semibold text-text-primary [overflow-wrap:anywhere]">
              {item.proposedScope}
            </p>
            <p className="mt-0.5 font-mono text-[10.5px] text-text-metadata [overflow-wrap:anywhere]">
              {item.scopeDetail}
            </p>
          </div>

          <div className="min-w-0 p-3.5">
            <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
              Estimated Cost &amp; Risk Impact
            </span>
            <p className="mt-1 font-mono text-[13px] font-semibold text-brand-forest [overflow-wrap:anywhere]">
              {item.estimatedImpact}
            </p>
            <p className="mt-0.5 font-mono text-[10.5px] text-text-metadata [overflow-wrap:anywhere]">
              {item.impactDetail}
            </p>
          </div>
        </div>

        {/* 4. Trigger Rationale & Policy Safeguards */}
        <div className="space-y-2.5 rounded-[8px] border border-border-default bg-surface-elevated p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.07em] text-text-metadata">
              Why This Approval Gate Triggered
            </span>
            <span className="font-mono text-[10.5px] text-text-secondary tabular-nums">
              {item.policyId} · {item.confidenceLabel}
            </span>
          </div>

          <p className="text-[13px] leading-relaxed text-text-primary">
            {item.reason}
          </p>

          <ul className="flex flex-wrap items-center gap-1.5 pt-1 font-mono text-[10px] text-text-secondary">
            {item.supportingContext.map((note) => (
              <li
                key={note}
                className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5"
              >
                {note}
              </li>
            ))}
          </ul>
        </div>

        {/* 5. Consequences of Decision (Before Controls) */}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <div className="rounded-[8px] border border-section-sage-border bg-section-sage/45 p-3.5">
            <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.07em] text-brand-forest">
              If Approved
            </span>
            <p className="mt-1 text-xs leading-relaxed text-text-secondary">
              Authorizes{" "}
              <strong className="font-medium text-text-primary">
                {item.authorizedTool}
              </strong>{" "}
              for {item.proposedScope} via centralized backend Tool Executor
              within policy{" "}
              <span className="font-mono text-text-primary">
                {item.policyId}
              </span>
              .
            </p>
          </div>

          <div className="rounded-[8px] border border-section-clay-border bg-section-clay/45 p-3.5">
            <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.07em] text-danger">
              If Rejected
            </span>
            <p className="mt-1 text-xs leading-relaxed text-text-secondary">
              Blocks this scope or quota expansion. Execution cannot invoke the
              gated call and must either reroute under existing caps or surface
              an explicit gap.
            </p>
          </div>
        </div>

        {/* 6. Related Stage Logs & Evidence Excerpt (Grounded in TASK_EXECUTION_MOCKS) */}
        {taskContext &&
          (taskContext.recentLogs.length > 0 ||
            taskContext.evidenceItems.length > 0) && (
            <div className="space-y-3 rounded-[8px] border border-border-default bg-surface-1 p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.07em] text-text-metadata">
                  Related Task Execution Telemetry ({item.taskId})
                </span>
                {taskContext.matchingStageNode && (
                  <span className="rounded-[4px] border border-border-default bg-surface-elevated px-2 py-0.5 font-mono text-[10px] text-text-secondary">
                    Node: {taskContext.matchingStageNode.name} (
                    {taskContext.matchingStageNode.status})
                  </span>
                )}
              </div>

              {taskContext.matchingStageNode && (
                <p className="text-xs text-text-primary">
                  <strong className="font-medium">Stage Status Note:</strong>{" "}
                  {taskContext.matchingStageNode.activitySummary}
                </p>
              )}

              {taskContext.recentLogs.length > 0 && (
                <div className="space-y-1.5 rounded-[6px] border border-border-default bg-canvas p-2.5 font-mono text-[10.5px]">
                  {taskContext.recentLogs.map((log) => (
                    <div
                      key={log.id}
                      className="flex flex-wrap items-baseline gap-2 leading-relaxed"
                    >
                      <span className="text-text-metadata tabular-nums">
                        [{log.timestamp}]
                      </span>
                      <span
                        className={
                          log.level === "error"
                            ? "font-semibold text-danger"
                            : log.level === "warning"
                              ? "font-semibold text-warning"
                              : "text-brand-forest"
                        }
                      >
                        {log.workerTag}
                      </span>
                      <span className="text-text-primary">{log.message}</span>
                    </div>
                  ))}
                </div>
              )}

              {taskContext.evidenceItems.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-text-secondary">
                  <span className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
                    Observed Sources:
                  </span>
                  {taskContext.evidenceItems.map((ev) => (
                    <span
                      key={ev.id}
                      className="rounded-[4px] border border-border-default bg-surface-elevated px-2 py-0.5 font-mono text-[10px] text-text-primary"
                    >
                      {ev.sourceName} ({ev.verificationStatus})
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}

        {/* 7. Read-Only Action Payload Preview */}
        <div className="overflow-hidden rounded-[8px] border border-border-default bg-surface-1">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-default bg-surface-2/60 px-4 py-2">
            <span className="font-mono text-[10.5px] uppercase tracking-wider text-text-metadata">
              Proposed Action Payload (Read-Only)
            </span>
            <button
              type="button"
              onClick={() => void handleCopyPayload()}
              className="rounded-[4px] border border-border-default bg-surface-elevated px-2 py-0.5 font-mono text-[10px] text-text-secondary transition-colors hover:border-border-interactive hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              {copyState === "copied"
                ? "Copied ✓"
                : copyState === "failed"
                  ? "Copy failed"
                  : "Copy JSON"}
            </button>
          </div>

          <pre className="relay-subtle-scroll overflow-x-auto bg-canvas p-3.5 font-mono text-[11px] leading-relaxed text-text-primary">
            <code>{formattedPayload}</code>
          </pre>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[10.5px] text-text-metadata">
          <span>Triggered at {item.submittedUtcLabel} ({item.submittedAtLabel})</span>
          <span>Backend audit event logging pending</span>
        </div>
      </div>

      {/* Bottom Governance Action Footer */}
      <footer className="shrink-0 border-t border-border-default bg-surface-1 p-4 sm:px-5">
        {isPending ? (
          isAuthorizedReviewer ? (
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="min-w-0 flex-1">
                <label htmlFor="approval-audit-note" className="sr-only">
                  Optional audit note before confirming decision
                </label>
                <input
                  id="approval-audit-note"
                  type="text"
                  value={auditNote}
                  onChange={(event) => setAuditNote(event.target.value)}
                  placeholder="Optional rationale before confirming approve or reject..."
                  className="h-9 w-full rounded-[6px] border border-border-default bg-surface-elevated px-3 text-xs text-text-primary placeholder:text-text-metadata focus:border-focus-ring focus:outline-none"
                />
              </div>

              <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
                <Button
                  variant="danger"
                  size="md"
                  onClick={() => setPendingModalMode("reject")}
                >
                  Reject Request
                </Button>
                <Button
                  variant="primary"
                  size="md"
                  onClick={() => setPendingModalMode("approve")}
                  className="font-semibold"
                >
                  Approve &amp; Resume
                </Button>
              </div>
            </div>
          ) : (
            <div
              role="status"
              className="flex flex-col justify-between gap-2 rounded-[6px] border border-section-clay-border bg-section-clay/50 px-3.5 py-2.5 text-xs sm:flex-row sm:items-center"
            >
              <div>
                <span className="font-mono text-[10.5px] font-semibold uppercase tracking-wider text-danger">
                  Decision Controls Locked · View Only (Tier 2 Analyst)
                </span>
                <p className="mt-0.5 text-text-secondary">
                  Analysts can inspect checkpoints and payloads, but cannot
                  authorize approvals. Switch role preview above or sign in as
                  Admin / Lead Ops once backend Auth &amp; RBAC are connected.
                </p>
              </div>
              <span className="shrink-0 rounded-[4px] border border-danger/35 bg-surface-elevated px-2.5 py-1 font-mono text-[10px] font-medium text-danger">
                Cannot Approve
              </span>
            </div>
          )
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge tone={badge.tone} label={badge.label} showDot />
                {item.resolvedAtLabel && (
                  <span className="font-mono text-[11px] text-text-metadata">
                    Updated {item.resolvedAtLabel}
                  </span>
                )}
              </div>
              {item.decisionNote && (
                <p className="text-text-secondary">
                  Decision note:{" "}
                  <span className="text-text-primary">{item.decisionNote}</span>
                </p>
              )}
            </div>
            <span className="font-mono text-[10px] text-text-metadata">
              Decision recorded locally · duplicate submission locked
            </span>
          </div>
        )}
      </footer>

      {/* Two-Step Consequential Decision Confirmation Dialog */}
      <ApprovalDecisionModal
        mode={pendingModalMode}
        record={item}
        taskContext={taskContext}
        initialNote={auditNote}
        onCancel={() => setPendingModalMode(null)}
        onConfirmApprove={(note) => {
          onApprove(item.id, note);
          setPendingModalMode(null);
        }}
        onConfirmReject={(reason) => {
          onReject(item.id, reason);
          setPendingModalMode(null);
        }}
      />
    </section>
  );
}
