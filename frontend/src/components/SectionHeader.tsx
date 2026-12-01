import type { ReactNode } from "react";

export interface SectionHeaderProps {
  title: string;
  description?: string;
  countLabel?: string;
  action?: ReactNode;
  className?: string;
}

/**
 * Consistent section heading row separating content blocks without visual noise.
 */
export function SectionHeader({
  title,
  description,
  countLabel,
  action,
  className = "",
}: SectionHeaderProps) {
  return (
    <div
      className={`flex flex-wrap items-start justify-between gap-3 ${className}`.trim()}
    >
      <div className="min-w-0 space-y-0.5">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[14.5px] font-semibold leading-5 text-text-primary">
            {title}
          </h2>
          {countLabel && (
            <span className="rounded-[var(--radius-badge)] border border-border-default bg-surface-2 px-1.5 py-0.5 font-mono text-[10.5px] text-text-metadata tabular-nums">
              {countLabel}
            </span>
          )}
        </div>
        {description && (
          <p className="text-xs leading-relaxed text-text-secondary">
            {description}
          </p>
        )}
      </div>

      {action && <div className="shrink-0">{action}</div>}
    </div>
  );
}
