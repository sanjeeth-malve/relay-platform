import type { ReactNode } from "react";

export interface TabBarItem<T extends string = string> {
  id: T;
  label: string;
  badgeCount?: number;
}

export interface TabsBarProps<T extends string = string> {
  tabs: readonly TabBarItem<T>[];
  activeTab: T;
  onChange: (tabId: T) => void;
  ariaLabel?: string;
  mode?: "tabs" | "buttons";
  className?: string;
}

/**
 * Unified editorial tab strip for multi-section workspaces (Bookkeeping, Tax, Review Detail).
 * Wraps cleanly on desktop and scrolls horizontally without clipping on small mobile screens.
 */
export function TabsBar<T extends string = string>({
  tabs,
  activeTab,
  onChange,
  ariaLabel = "Workspace sections",
  mode = "tabs",
  className = "",
}: TabsBarProps<T>) {
  const isTabRole = mode === "tabs";

  return (
    <div
      role={isTabRole ? "tablist" : "navigation"}
      aria-label={ariaLabel}
      className={`flex max-w-full items-center gap-1 overflow-x-auto rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-1 shadow-[var(--shadow-control)] ${className}`.trim()}
    >
      {tabs.map((tab) => {
        const selected = tab.id === activeTab;
        return (
          <button
            key={tab.id}
            type="button"
            role={isTabRole ? "tab" : undefined}
            aria-selected={isTabRole ? selected : undefined}
            aria-pressed={!isTabRole ? selected : undefined}
            onClick={() => onChange(tab.id)}
            className={`inline-flex shrink-0 items-center gap-2 rounded-[var(--radius-control)] px-3 py-1.5 text-[13px] font-medium whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none ${
              selected
                ? "bg-brand-forest text-white shadow-[var(--shadow-control)]"
                : "text-text-secondary hover:bg-surface-hover hover:text-text-primary"
            }`}
          >
            <span>{tab.label}</span>
            {typeof tab.badgeCount === "number" && tab.badgeCount > 0 && (
              <span
                className={`rounded-[var(--radius-badge)] px-1.5 py-0.5 font-mono text-[10px] leading-none tabular-nums ${
                  selected ? "bg-white/18 text-white" : "bg-surface-2 text-text-secondary"
                }`}
              >
                {tab.badgeCount}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

export const CONTROL_INPUT_CLASS =
  "h-9 w-full min-w-0 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3 text-[13px] text-text-primary placeholder:text-text-muted shadow-[inset_0_1px_1px_rgba(36,59,53,0.03)] transition-colors focus:border-brand-forest focus:outline-none focus:ring-2 focus:ring-brand-forest/20 disabled:cursor-not-allowed disabled:bg-surface-2/60 disabled:text-text-muted";

export const CONTROL_SELECT_CLASS =
  "h-9 w-full min-w-0 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3 text-[13px] text-text-primary shadow-[inset_0_1px_1px_rgba(36,59,53,0.03)] transition-colors focus:border-brand-forest focus:outline-none focus:ring-2 focus:ring-brand-forest/20 disabled:cursor-not-allowed disabled:bg-surface-2/60 disabled:text-text-muted";

export const CONTROL_TEXTAREA_CLASS =
  "w-full min-w-0 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3 py-2 text-[13px] leading-relaxed text-text-primary placeholder:text-text-muted shadow-[inset_0_1px_1px_rgba(36,59,53,0.03)] transition-colors focus:border-brand-forest focus:outline-none focus:ring-2 focus:ring-brand-forest/20 disabled:cursor-not-allowed disabled:bg-surface-2/60 disabled:text-text-muted";

export interface FormFieldProps {
  label: string;
  htmlFor?: string;
  required?: boolean;
  hint?: string;
  error?: string;
  children: ReactNode;
  className?: string;
}

/**
 * Consistent accessible field wrapper enforcing uniform label/hint/error hierarchy.
 */
export function FormField({
  label,
  htmlFor,
  required = false,
  hint,
  error,
  children,
  className = "",
}: FormFieldProps) {
  return (
    <div className={`flex min-w-0 flex-col gap-1.5 ${className}`.trim()}>
      <label
        htmlFor={htmlFor}
        className="flex items-center gap-1 text-[12px] font-medium text-text-secondary"
      >
        <span>{label}</span>
        {required && (
          <span aria-hidden="true" className="text-danger">
            *
          </span>
        )}
      </label>
      {children}
      {error ? (
        <p role="alert" className="text-[11.5px] font-medium text-danger">
          {error}
        </p>
      ) : (
        hint && <p className="text-[11.5px] text-text-muted">{hint}</p>
      )}
    </div>
  );
}
