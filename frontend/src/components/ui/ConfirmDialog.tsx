import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  ARCHITECTURAL_EASE,
  OVERLAY_DURATION_SEC,
  useOptionalMotionPreference,
} from "../../context/MotionPreferenceContext";
import { useFocusTrapDialog } from "../../hooks/useFocusTrapDialog";
import { Button } from "./Button";

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: string;
  confirmLabel: string;
  confirmVariant?: "primary" | "danger";
  pendingLabel?: string;
  isPending?: boolean;
  reasonLabel?: string;
  reasonPlaceholder?: string;
  reasonRequired?: boolean;
  minReasonLength?: number;
  initialReason?: string;
  children?: ReactNode;
  onCancel: () => void;
  onConfirm: (reason: string) => void;
}

/**
 * Accessible focus-trapped confirmation dialog for consequential actions across
 * tasks, HITL approvals, period closes, and ledger postings.
 */
export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  confirmVariant = "primary",
  pendingLabel = "Submitting...",
  isPending = false,
  reasonLabel,
  reasonPlaceholder = "Enter notes or reason...",
  reasonRequired = false,
  minReasonLength = 3,
  initialReason = "",
  children,
  onCancel,
  onConfirm,
}: ConfirmDialogProps) {
  const motionPreference = useOptionalMotionPreference();
  const reducedMotion = motionPreference?.reducedMotion ?? false;
  const titleId = useId();
  const descId = useId();
  const reasonId = useId();

  const [reason, setReason] = useState(initialReason);
  const [validationError, setValidationError] = useState<string | null>(null);

  const dialogRef = useRef<HTMLDivElement>(null);
  const cancelBtnRef = useRef<HTMLButtonElement>(null);
  const reasonRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (!open) return;
    setReason(initialReason);
    setValidationError(null);
  }, [open, initialReason, title]);

  useFocusTrapDialog({
    isOpen: open,
    containerRef: dialogRef,
    initialFocusRef: reasonLabel ? reasonRef : cancelBtnRef,
    onClose: () => {
      if (!isPending) onCancel();
    },
  });

  const overlayDuration = reducedMotion ? 0 : OVERLAY_DURATION_SEC;

  const handleConfirm = () => {
    if (isPending) return;
    const trimmed = reason.trim();
    if (reasonRequired && trimmed.length < minReasonLength) {
      setValidationError(
        `Please enter at least ${minReasonLength} characters before confirming.`,
      );
      reasonRef.current?.focus();
      return;
    }
    setValidationError(null);
    onConfirm(trimmed);
  };

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          key="relay-confirm-dialog"
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          initial={false}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0, pointerEvents: "none" }}
          transition={{ duration: overlayDuration, ease: ARCHITECTURAL_EASE }}
        >
          <motion.div
            aria-hidden="true"
            onClick={() => {
              if (!isPending) onCancel();
            }}
            className="fixed inset-0 bg-scrim"
            initial={reducedMotion ? false : { opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: overlayDuration, ease: ARCHITECTURAL_EASE }}
          />
          <motion.div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
            aria-describedby={descId}
            tabIndex={-1}
            initial={reducedMotion ? false : { opacity: 0, y: 8, scale: 0.99 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 6, scale: 0.99 }}
            transition={{ duration: overlayDuration, ease: ARCHITECTURAL_EASE }}
            className="relay-subtle-scroll relative z-10 max-h-[calc(100vh-2rem)] w-full max-w-lg overflow-y-auto rounded-[var(--radius-panel)] border border-border-strong bg-surface-elevated p-5 shadow-xl"
          >
            <h2
              id={titleId}
              className="font-serif text-lg font-medium tracking-[-0.015em] text-text-primary"
            >
              {title}
            </h2>
            <p id={descId} className="mt-1.5 text-xs leading-relaxed text-text-secondary">
              {description}
            </p>

            {children && <div className="mt-3">{children}</div>}

            {reasonLabel && (
              <div className="mt-4 space-y-1.5">
                <label
                  htmlFor={reasonId}
                  className="block font-mono text-[11px] font-medium text-text-primary"
                >
                  {reasonLabel}
                  {reasonRequired && <span className="ml-1 text-danger">*</span>}
                </label>
                <textarea
                  ref={reasonRef}
                  id={reasonId}
                  rows={3}
                  value={reason}
                  onChange={(e) => {
                    setReason(e.target.value);
                    if (validationError) setValidationError(null);
                  }}
                  placeholder={reasonPlaceholder}
                  disabled={isPending}
                  className="w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 py-2 text-xs text-text-primary focus:border-brand-forest focus:outline-none"
                />
                {validationError && (
                  <p role="alert" className="text-[11px] text-danger">
                    {validationError}
                  </p>
                )}
              </div>
            )}

            <div className="mt-5 flex flex-wrap justify-end gap-2">
              <button
                ref={cancelBtnRef}
                type="button"
                disabled={isPending}
                onClick={onCancel}
                className="inline-flex h-9 items-center justify-center gap-1.5 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 text-[13px] font-medium whitespace-nowrap text-text-primary shadow-[var(--shadow-control)] transition-colors hover:border-border-strong hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring disabled:cursor-not-allowed disabled:border-border-default disabled:bg-surface-disabled disabled:text-text-disabled disabled:shadow-none motion-reduce:transition-none"
              >
                Cancel
              </button>
              <Button
                variant={confirmVariant}
                size="md"
                disabled={isPending}
                onClick={handleConfirm}
              >
                {isPending ? pendingLabel : confirmLabel}
              </Button>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
