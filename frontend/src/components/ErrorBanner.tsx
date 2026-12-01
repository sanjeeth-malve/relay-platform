import type { ReactNode } from "react";
import { Button } from "./Button";

export interface ErrorBannerProps {
  title: string;
  message: string;
  /** Optional machine error code matching `{ error: { code, message } }`. */
  code?: string;
  tone?: "danger" | "warning";
  onRetry?: () => void;
  onDismiss?: () => void;
  actions?: ReactNode;
  className?: string;
}

const TONE_CLASSES = {
  danger: "border-danger/45 bg-danger/8 text-danger",
  warning: "border-warning-border/50 bg-section-clay/55 text-warning",
} as const;

/**
 * Accessible error message container aligned with RELAY's API error envelope
 * (`{ error: { code, message, details } }`).
 */
export function ErrorBanner({
  title,
  message,
  code,
  tone = "danger",
  onRetry,
  onDismiss,
  actions,
  className = "",
}: ErrorBannerProps) {
  return (
    <div
      role="alert"
      className={`flex flex-col justify-between gap-3 rounded-[var(--radius-panel)] border px-4 py-3.5 sm:flex-row sm:items-start ${TONE_CLASSES[tone]} ${className}`.trim()}
    >
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[13px] font-semibold text-text-primary">
            {title}
          </span>
          {code && (
            <span className="rounded-[var(--radius-badge)] border border-current/30 bg-surface-elevated/80 px-1.5 py-0.5 font-mono text-[10px]">
              {code}
            </span>
          )}
        </div>
        <p className="text-xs leading-relaxed text-text-secondary">{message}</p>
      </div>

      {(onRetry || onDismiss || actions) && (
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {actions}
          {onRetry && (
            <Button variant="secondary" size="sm" onClick={onRetry}>
              Retry
            </Button>
          )}
          {onDismiss && (
            <Button variant="ghost" size="sm" onClick={onDismiss}>
              Dismiss
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
