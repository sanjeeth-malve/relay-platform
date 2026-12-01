import type { BusinessDemoProfile } from "../types/shell";
import { StatusBadge } from "./StatusBadge";

export interface BusinessIdentityBadgeProps {
  profile: BusinessDemoProfile;
  variant?: "compact" | "detailed";
  className?: string;
}

/**
 * Displays the active small business identity (trade name, GSTIN, state code)
 * along with an honest demonstration-fixture indicator until auth & `/api/v1/auth/me`
 * are connected.
 */
export function BusinessIdentityBadge({
  profile,
  variant = "compact",
  className = "",
}: BusinessIdentityBadgeProps) {
  if (variant === "detailed") {
    return (
      <div
        className={`flex flex-wrap items-center gap-2.5 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 py-2 ${className}`.trim()}
      >
        <span
          aria-hidden="true"
          className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-section-sage-border bg-section-sage font-serif text-sm font-semibold text-brand-forest"
        >
          {profile.organizationName.slice(0, 1).toUpperCase()}
        </span>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="truncate text-[13.5px] font-semibold text-text-primary">
              {profile.organizationName}
            </span>
            {profile.isDemoFixture && (
              <StatusBadge
                label="Demo Fixture"
                tone="neutral"
                showDot={false}
              />
            )}
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-[11px] text-text-metadata">
            <span>GSTIN {profile.gstin}</span>
            <span aria-hidden="true">·</span>
            <span>
              {profile.stateName} ({profile.stateCode})
            </span>
            <span aria-hidden="true">·</span>
            <span>{profile.filingFrequencyLabel}</span>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      className={`flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 ${className}`.trim()}
    >
      <span
        aria-hidden="true"
        className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-[var(--radius-badge)] border border-section-sage-border bg-section-sage font-serif text-xs font-semibold text-brand-forest"
      >
        {profile.organizationName.slice(0, 1).toUpperCase()}
      </span>
      <span className="truncate text-xs font-semibold text-text-primary sm:text-[12.5px]">
        {profile.organizationName}
      </span>
      <span className="hidden rounded-[var(--radius-badge)] border border-border-default bg-surface-elevated px-1.5 py-0.5 font-mono text-[10.5px] text-text-metadata sm:inline-block">
        GSTIN {profile.gstin}
      </span>
      {profile.isDemoFixture && (
        <span className="rounded-[var(--radius-badge)] border border-border-default bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-metadata">
          Demo Data
        </span>
      )}
    </div>
  );
}
