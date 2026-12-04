export interface LoadingSkeletonProps {
  className?: string;
}

/**
 * Single animated placeholder bar respecting `prefers-reduced-motion` and
 * RELAY's explicit reduced-motion toggle.
 */
export function SkeletonBlock({ className = "h-4 w-full" }: LoadingSkeletonProps) {
  return (
    <div
      aria-hidden="true"
      className={`animate-pulse motion-reduce:animate-none rounded-[var(--radius-badge)] bg-surface-2 ${className}`.trim()}
    />
  );
}

export interface SkeletonCardProps {
  lines?: number;
  label?: string;
  className?: string;
}

/**
 * Layout-preserving financial card loading skeleton with explicit `aria-busy`
 * status for assistive technologies.
 */
export function SkeletonCard({
  lines = 3,
  label = "Loading workspace section",
  className = "",
}: SkeletonCardProps) {
  return (
    <div
      role="status"
      aria-busy="true"
      aria-label={label}
      className={`rounded-[var(--radius-panel)] border border-border-default bg-surface-elevated p-4 shadow-[var(--shadow-surface)] ${className}`.trim()}
    >
      <SkeletonBlock className="h-3.5 w-28" />
      <SkeletonBlock className="mt-3 h-7 w-40" />
      <div className="mt-4 space-y-2 border-t border-border-default/70 pt-3">
        {Array.from({ length: lines }).map((_, idx) => (
          <SkeletonBlock
            key={idx}
            className={`h-3 ${idx === lines - 1 ? "w-2/3" : "w-full"}`}
          />
        ))}
      </div>
      <span className="sr-only">{label}...</span>
    </div>
  );
}

export interface SkeletonRowsProps {
  rows?: number;
  label?: string;
  className?: string;
}

/**
 * Compact multi-row skeleton matching ledger, document, or review queues.
 */
export function SkeletonRows({
  rows = 4,
  label = "Loading items",
  className = "",
}: SkeletonRowsProps) {
  return (
    <div
      role="status"
      aria-busy="true"
      aria-label={label}
      className={`divide-y divide-border-default rounded-[var(--radius-panel)] border border-border-default bg-surface-1 ${className}`.trim()}
    >
      {Array.from({ length: rows }).map((_, idx) => (
        <div key={idx} className="flex items-center justify-between gap-4 px-4 py-3">
          <div className="min-w-0 flex-1 space-y-2">
            <SkeletonBlock className="h-3.5 w-2/5" />
            <SkeletonBlock className="h-3 w-3/4" />
          </div>
          <SkeletonBlock className="h-5 w-20 shrink-0" />
        </div>
      ))}
      <span className="sr-only">{label}...</span>
    </div>
  );
}
