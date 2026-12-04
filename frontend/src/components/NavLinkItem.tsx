import { Link } from "react-router";

export interface NavLinkItemProps {
  to: string;
  label: string;
  isActive: boolean;
  /** Set separately when mobile drawer has sibling active states to avoid duplicate aria-current. */
  isCurrentPage?: boolean;
  badgeCount?: number;
  variant?: "topbar" | "drawer";
  onClick?: () => void;
}

/**
 * Shared accessible workspace navigation link used across both the desktop
 * topbar and the responsive mobile drawer.
 */
export function NavLinkItem({
  to,
  label,
  isActive,
  isCurrentPage = isActive,
  badgeCount,
  variant = "topbar",
  onClick,
}: NavLinkItemProps) {
  const hasCount = typeof badgeCount === "number" && badgeCount > 0;

  if (variant === "drawer") {
    return (
      <Link
        to={to}
        aria-current={isCurrentPage ? "page" : undefined}
        onClick={onClick}
        className={`flex min-h-[44px] items-center justify-between gap-2 rounded-[var(--radius-control)] border px-3 py-2 text-sm transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring ${
          isActive
            ? "border-brand-forest/30 bg-surface-2 font-medium text-brand-forest"
            : "border-transparent text-text-secondary hover:bg-surface-2 hover:text-text-primary"
        }`}
      >
        <span>{label}</span>
        <span className="flex items-center gap-2">
          {hasCount && (
            <span className="inline-flex h-5 min-w-[20px] items-center justify-center rounded-[var(--radius-badge)] border border-warning-border/45 bg-section-clay/70 px-1.5 font-mono text-[10.5px] font-medium text-warning tabular-nums">
              {badgeCount}
            </span>
          )}
          {isActive && (
            <span className="font-mono text-[10px] uppercase tracking-wider text-brand-forest">
              Active
            </span>
          )}
        </span>
      </Link>
    );
  }

  return (
    <Link
      to={to}
      aria-current={isCurrentPage ? "page" : undefined}
      onClick={onClick}
      className={`relative inline-flex items-center gap-1.5 px-2.5 text-[13px] transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring xl:px-3 ${
        isActive
          ? "font-medium text-text-primary"
          : "font-normal text-text-secondary hover:text-text-primary"
      }`}
    >
      <span>{label}</span>
      {hasCount && (
        <span className="inline-flex h-4 min-w-[16px] items-center justify-center rounded-[3px] border border-warning-border/45 bg-section-clay/70 px-1 font-mono text-[10px] font-medium text-warning tabular-nums">
          {badgeCount}
        </span>
      )}
      {isActive && (
        <span
          aria-hidden="true"
          className="absolute right-2.5 bottom-0 left-2.5 h-[2px] bg-brand-forest xl:right-3 xl:left-3"
        />
      )}
    </Link>
  );
}
