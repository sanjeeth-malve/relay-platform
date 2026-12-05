import type { CSSProperties } from "react";
import { Link, useLocation } from "react-router";
import { useWorkspaceShell } from "../context/WorkspaceShellContext";
import { BusinessIdentityBadge } from "./BusinessIdentityBadge";
import { PeriodSelector } from "./PeriodSelector";
import { StatusBadge } from "./StatusBadge";

export interface ContextualBarProps {
  navRef?: React.RefObject<HTMLElement | null>;
  stickyTopOffsetPx?: number;
  anchorOffsetPx?: number;
}

/**
 * Persistent authenticated context bar below the Topbar surfacing the active
 * business identity, global `"YYYY-MM"` accounting period selector, and quick
 * Monthly Close status / Activity & Audit access across all workspace screens.
 */
export function ContextualBar({ navRef, stickyTopOffsetPx }: ContextualBarProps = {}) {
  const { pathname } = useLocation();
  const { businessProfile, selectedPeriod, setSelectedPeriod, periodOptions, snapshot } =
    useWorkspaceShell();

  if (pathname === "/" || pathname === "/login" || pathname === "/silk-preview") {
    return null;
  }

  const stickyStyle: CSSProperties = {
    top:
      stickyTopOffsetPx !== undefined
        ? `${stickyTopOffsetPx}px`
        : "var(--relay-topbar-height, 57px)",
  };

  const closeTone =
    snapshot.closeStatus === "completed"
      ? "success"
      : snapshot.closeStatus === "waiting_approval"
        ? "warning"
        : "neutral";

  return (
    <section
      ref={navRef}
      style={stickyStyle}
      aria-label="Business context and accounting period"
      className="sticky z-30 shrink-0 border-b border-border-default bg-surface-1/95 backdrop-blur-none shadow-[var(--shadow-control)]"
    >
      <div className="mx-auto flex max-w-[1440px] flex-col gap-2.5 px-4 py-2.5 sm:flex-row sm:items-center sm:justify-between sm:px-6 lg:px-8">
        {/* Left: Registered Business Identity */}
        <BusinessIdentityBadge
          profile={businessProfile}
          variant="compact"
          className="min-w-0"
        />

        {/* Right: Monthly Close Status Link + Global Accounting Period Selector */}
        <div className="flex flex-wrap items-center justify-between gap-2 sm:justify-end">
          <Link
            to="/activity"
            className="inline-flex min-h-[32px] items-center gap-1.5 rounded-[var(--radius-badge)] border border-border-default bg-surface-elevated px-2 py-1 text-xs text-text-secondary transition-colors hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            <StatusBadge
              tone={closeTone}
              label={snapshot.closeStatusLabel}
              className="border-0 bg-transparent px-0 py-0"
            />
            <span aria-hidden="true" className="text-border-interactive">
              ·
            </span>
            <span className="font-mono text-[10.5px] font-medium text-brand-forest">
              Audit Log
            </span>
          </Link>

          <PeriodSelector
            id="shell-accounting-period"
            value={selectedPeriod}
            options={periodOptions}
            onChange={setSelectedPeriod}
            className="w-full sm:w-auto"
          />
        </div>
      </div>
    </section>
  );
}
