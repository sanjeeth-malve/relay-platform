import type { ReactNode } from "react";

export interface PageHeaderProps {
  eyebrow: string;
  title: string;
  description?: string;
  badge?: ReactNode;
  actions?: ReactNode;
  className?: string;
}

/**
 * Standardized editorial page header across all authenticated RELAY views.
 */
export function PageHeader({
  eyebrow,
  title,
  description,
  badge,
  actions,
  className = "",
}: PageHeaderProps) {
  return (
    <header
      className={`flex flex-col justify-between gap-4 border-b border-border-default pb-5 lg:flex-row lg:items-end ${className}`.trim()}
    >
      <div className="min-w-0 max-w-3xl space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-brand-forest">
            {eyebrow}
          </span>
          {badge}
        </div>

        <h1 className="font-display text-[28px] font-medium leading-[1.15] tracking-[-0.02em] text-text-primary sm:text-[34px]">
          {title}
        </h1>

        {description && (
          <p className="max-w-2xl text-[13.5px] leading-relaxed text-text-secondary sm:text-[14px]">
            {description}
          </p>
        )}
      </div>

      {actions && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 self-start lg:self-auto">
          {actions}
        </div>
      )}
    </header>
  );
}
