import type { ReactNode } from "react";

export type SurfaceCardTone =
  1 | 2 | "elevated" | "deep" | "sage" | "mist" | "clay" | "ochre";

export interface SurfaceCardProps {
  title?: string;
  subtitle?: string;
  /** Optional icon or mark rendered before the card title. */
  headerIcon?: ReactNode;
  /** Optional compact badge/tag displayed adjacent to the card title. */
  titleAddon?: ReactNode;
  action?: ReactNode;
  surface?: SurfaceCardTone;
  /** Override default body padding (e.g., "p-0" for full-bleed tables). */
  bodyClassName?: string;
  children: ReactNode;
  className?: string;
}

const SURFACE_TONE_CLASSES: Record<SurfaceCardTone, string> = {
  1: "border-border-default bg-surface-1 shadow-[var(--shadow-surface)]",
  2: "border-border-default bg-surface-2 shadow-none",
  elevated: "border-border-default bg-surface-elevated shadow-[var(--shadow-elevated)]",
  deep: "border-border-deep bg-surface-deep text-on-deep shadow-[var(--shadow-elevated)]",
  sage: "border-section-sage-border bg-section-sage text-text-primary shadow-[var(--shadow-control)]",
  mist: "border-section-mist-border bg-section-mist text-text-primary shadow-[var(--shadow-control)]",
  clay: "border-section-clay-border bg-section-clay text-text-primary shadow-[var(--shadow-control)]",
  ochre:
    "border-section-ochre-border bg-section-ochre text-text-primary shadow-[var(--shadow-control)]",
};

const HEADER_BORDER_CLASSES: Record<SurfaceCardTone, string> = {
  1: "border-border-default",
  2: "border-border-default",
  elevated: "border-border-default",
  deep: "border-border-deep",
  sage: "border-section-sage-border",
  mist: "border-section-mist-border",
  clay: "border-section-clay-border",
  ochre: "border-section-ochre-border",
};

export function SurfaceCard({
  title,
  subtitle,
  headerIcon,
  titleAddon,
  action,
  surface = 1,
  bodyClassName = "p-4",
  children,
  className = "",
}: SurfaceCardProps) {
  const isDeep = surface === "deep";

  return (
    <section
      className={`min-w-0 rounded-[var(--radius-panel)] border shadow-[0_1px_2px_rgba(27,46,41,0.035),0_4px_12px_rgba(27,46,41,0.02)] ${SURFACE_TONE_CLASSES[surface]} ${className}`}
    >
      {(title || subtitle || headerIcon || titleAddon || action) && (
        <header
          className={`flex items-start justify-between gap-3 border-b px-4 py-3 ${HEADER_BORDER_CLASSES[surface]}`}
        >
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
            {headerIcon && (
              <span
                aria-hidden="true"
                className={`shrink-0 ${
                  isDeep ? "text-on-deep-muted" : "text-brand-forest"
                }`}
              >
                {headerIcon}
              </span>
            )}
            {title && (
              <h2
                className={`text-[14px] font-semibold leading-5 ${
                  isDeep ? "text-on-deep" : "text-text-primary"
                }`}
              >
                {title}
              </h2>
            )}
            {titleAddon}
            {subtitle && (
              <p
                className={`w-full text-xs ${
                  isDeep ? "text-on-deep-muted" : "text-text-secondary"
                }`}
              >
                {subtitle}
              </p>
            )}
          </div>
          {action && <div className="shrink-0">{action}</div>}
        </header>
      )}
      <div className={bodyClassName}>{children}</div>
    </section>
  );
}
