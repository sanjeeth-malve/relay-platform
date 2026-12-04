import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useId, useRef, useState } from "react";
import {
  ARCHITECTURAL_EASE,
  OVERLAY_DURATION_SEC,
  useMotionPreference,
} from "../context/MotionPreferenceContext";
import { useFocusTrapDialog } from "../hooks/useFocusTrapDialog";
import type { ApprovalRecord } from "../types/approvals";
import type { ApprovalTaskContext } from "../utils/approvalIntegrity";
import { Button } from "./Button";

export interface ApprovalDecisionModalProps {
  mode: "approve" | "reject" | null;
  record: ApprovalRecord | null;
  taskContext: ApprovalTaskContext | null;
  initialNote: string;
  onCancel: () => void;
  onConfirmApprove: (note: string) => void;
  onConfirmReject: (reason: string) => void;
}

/**
 * Accessible focus-managed Two-Step Confirmation Dialog for consequential governance actions.
 * Prevents accidental single-click approval/rejection, traps focus inside dialog cleanly,
 * closes on Escape/backdrop, restores trigger focus, and fits mobile/tablet/desktop viewports.
 */
export function ApprovalDecisionModal({
  mode,
  record,
  taskContext,
  initialNote,
  onCancel,
  onConfirmApprove,
  onConfirmReject,
}: ApprovalDecisionModalProps) {
  const { reducedMotion } = useMotionPreference();
  const titleId = useId();
  const [noteOrReason, setNoteOrReason] = useState(initialNote);
  const [error, setError] = useState<string | null>(null);

  const dialogRef = useRef<HTMLDivElement>(null);
  const cancelButtonRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const isOpen = Boolean(mode && record);
  const overlayDuration = reducedMotion ? 0 : OVERLAY_DURATION_SEC;

  useEffect(() => {
    if (!isOpen) return;
    setNoteOrReason(initialNote);
    setError(null);
  }, [isOpen, record?.id, initialNote]);

  useFocusTrapDialog({
    isOpen,
    containerRef: dialogRef,
    initialFocusRef: mode === "reject" ? inputRef : cancelButtonRef,
    onClose: onCancel,
  });

  const isApprove = mode === "approve";
  const hasConflict = taskContext && taskContext.stateConflictKind !== "none";

  const handleSubmit = () => {
    if (!record) return;
    const trimmed = noteOrReason.trim();
    if (!isApprove && trimmed.length < 6) {
      setError(
        "Enter a clear rejection reason (minimum 6 characters) for the local audit note.",
      );
      inputRef.current?.focus();
      return;
    }
    if (isApprove) {
      onConfirmApprove(trimmed);
    } else {
      onConfirmReject(trimmed);
    }
  };

  return (
    <AnimatePresence>
      {isOpen && record && (
        <motion.div
          key="approval-decision-modal"
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          initial={false}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0, pointerEvents: "none" }}
          transition={{ duration: overlayDuration, ease: ARCHITECTURAL_EASE }}
        >
          <motion.div
            aria-hidden="true"
            onClick={onCancel}
            className="fixed inset-0 bg-scrim"
            initial={reducedMotion ? false : { opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: overlayDuration, ease: ARCHITECTURAL_EASE }}
          />

          <motion.div
            ref={dialogRef}
            tabIndex={-1}
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
            initial={reducedMotion ? false : { opacity: 0, y: 10, scale: 0.985 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={
              reducedMotion
                ? { opacity: 0, transition: { duration: 0 } }
                : { opacity: 0, y: 8, scale: 0.985 }
            }
            transition={{ duration: overlayDuration, ease: ARCHITECTURAL_EASE }}
            className="relay-subtle-scroll relative z-10 max-h-[90vh] w-full max-w-[520px] overflow-y-auto rounded-[8px] border border-border-interactive bg-surface-overlay p-5 text-text-primary shadow-[var(--shadow-overlay)] focus:outline-none sm:p-6"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-default pb-3">
              <span
                className={`rounded-[4px] border px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.07em] ${
                  isApprove
                    ? "border-section-sage-border bg-section-sage text-brand-forest"
                    : "border-danger/40 bg-section-clay text-danger"
                }`}
              >
                {isApprove
                  ? `Confirm Local Approval · ${record.id}`
                  : `Confirm Local Rejection · ${record.id}`}
              </span>
              <span className="font-mono text-[10px] text-text-metadata">
                UI Prototype Confirmation
              </span>
            </div>

            <h3
              id={titleId}
              className="font-display mt-3 text-[21px] font-medium leading-snug text-text-primary"
            >
              {record.requestedAction}
            </h3>

            <dl className="mt-3 space-y-1.5 rounded-[6px] border border-border-default bg-surface-1 p-3 text-xs">
              <div className="flex flex-wrap justify-between gap-2">
                <dt className="text-text-metadata">Originating Task</dt>
                <dd className="font-mono font-medium text-text-primary">
                  {record.taskId} · {record.requestingWorker}
                </dd>
              </div>
              <div className="flex flex-wrap justify-between gap-2">
                <dt className="text-text-metadata">Requested Scope</dt>
                <dd className="font-mono text-text-primary">
                  {record.proposedScope} ({record.authorizedTool})
                </dd>
              </div>
              <div className="flex flex-wrap justify-between gap-2">
                <dt className="text-text-metadata">Risk / Policy</dt>
                <dd className="font-mono text-text-primary">
                  {record.riskSummary} · {record.policyId}
                </dd>
              </div>
            </dl>

            {hasConflict && taskContext?.stateConflictNote && (
              <div
                role="note"
                className="mt-3 rounded-[6px] border border-danger/40 bg-section-clay/65 px-3 py-2 text-xs leading-relaxed text-danger"
              >
                <strong className="font-semibold">Task State Warning:</strong>{" "}
                {taskContext.stateConflictNote}
              </div>
            )}

            <div className="mt-3 rounded-[6px] border border-border-default bg-surface-1 px-3 py-2.5 text-xs leading-relaxed text-text-secondary">
              {isApprove ? (
                <>
                  <strong className="font-medium text-text-primary">
                    Effect of Approval:
                  </strong>{" "}
                  Permits{" "}
                  <code className="rounded-[3px] bg-surface-2 px-1 font-mono text-[11px]">
                    {record.authorizedTool}
                  </code>{" "}
                  within declared scope ({record.proposedScope}) in local session preview.
                  Live backend execution resume awaits{" "}
                  <code className="rounded-[3px] bg-surface-2 px-1 font-mono text-[11px]">
                    POST /api/v1/approvals/{record.id.toLowerCase()}/approve
                  </code>
                  .
                </>
              ) : (
                <>
                  <strong className="font-medium text-text-primary">
                    Effect of Rejection:
                  </strong>{" "}
                  Denies the requested scope escalation and halts this branch unless
                  revised. Recorded only in local session state until{" "}
                  <code className="rounded-[3px] bg-surface-2 px-1 font-mono text-[11px]">
                    POST /api/v1/approvals/{record.id.toLowerCase()}/reject
                  </code>{" "}
                  is connected.
                </>
              )}
            </div>

            <div className="mt-4">
              <label
                htmlFor="approval-confirmation-input"
                className="mb-1.5 block text-xs font-medium text-text-secondary"
              >
                {isApprove
                  ? "Audit note (optional · local session only)"
                  : "Rejection reason (required · local audit log only)"}
              </label>
              <textarea
                ref={inputRef}
                id="approval-confirmation-input"
                rows={2}
                value={noteOrReason}
                onChange={(event) => {
                  setNoteOrReason(event.target.value);
                  if (error) setError(null);
                }}
                placeholder={
                  isApprove
                    ? "Optional sign-off rationale..."
                    : "Explain policy, scope, or risk reason for rejecting..."
                }
                aria-invalid={Boolean(error)}
                className="w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 py-2 text-xs text-text-primary placeholder:text-text-metadata focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none"
              />
              {error && (
                <p role="alert" className="mt-1.5 text-xs font-medium text-danger">
                  {error}
                </p>
              )}
            </div>

            <div className="mt-5 flex flex-wrap items-center justify-end gap-2 border-t border-border-default pt-4">
              <button
                ref={cancelButtonRef}
                type="button"
                onClick={onCancel}
                className="inline-flex h-8 items-center justify-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Cancel
              </button>
              {isApprove ? (
                <Button size="sm" variant="primary" onClick={handleSubmit}>
                  Confirm Approve (Prototype)
                </Button>
              ) : (
                <Button size="sm" variant="danger" onClick={handleSubmit}>
                  Confirm Reject (Prototype)
                </Button>
              )}
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
