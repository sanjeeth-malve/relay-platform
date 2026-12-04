import type { ReactNode } from "react";

export interface EmptyStateProps {
  title: string;
  description: string;
  badgeLabel?: string;
  icon?: ReactNode;
  actions?: ReactNode;
  className?: string;
}

/**
 * Calm Warm Chalk empty-state panel guiding business owners to their next step
 * cleanly without technical noise.
 */
export function EmptyState({
  title,
  description,
  badgeLabel,
  icon,
  actions,
  className = "",
}: EmptyStateProps) {
  return (
    <div
      className={`flex flex-col items-center justify-center rounded-[var(--radius-panel)] border border-dashed border-border-interactive/60 bg-surface-1 px-5 py-10 text-center sm:px-8 ${className}`.trim()}
    >
      <div
        aria-hidden="true"
        className="mb-3.5 inline-flex h-11 w-11 items-center justify-center rounded-[var(--radius-panel)] border border-border-default bg-surface-elevated text-brand-forest shadow-[var(--shadow-control)]"
      >
        {icon ?? (
          <svg
            className="h-5 w-5"
            viewBox="0 0 20 20"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
          >
            <path d="M5 3.5h6.5L15 7v9.5a1 1 0 01-1 1H5a1 1 0 01-1-1v-12a1 1 0 011-1z" />
            <path d="M11.5 3.5V7H15" />
            <path d="M7.5 10.5h5M7.5 13.5h3.5" />
          </svg>
        )}
      </div>

      {badgeLabel && (
        <span className="mb-2 rounded-[var(--radius-badge)] border border-border-default bg-surface-2 px-2 py-0.5 font-mono text-[10.5px] uppercase tracking-wider text-text-metadata">
          {badgeLabel}
        </span>
      )}

      <h3 className="font-display text-lg font-medium text-text-primary sm:text-xl">
        {title}
      </h3>
      <p className="mt-1.5 max-w-md text-[13.5px] leading-relaxed text-text-secondary">
        {description}
      </p>

      {actions && (
        <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
          {actions}
        </div>
      )}
    </div>
  );
}
