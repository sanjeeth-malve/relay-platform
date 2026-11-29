import { WORKSPACE_ACCESS_TIERS } from "../data/teamMock";
import type { GovernanceRoleLens } from "../utils/approvalIntegrity";

export interface ApprovalsSummaryStats {
  pendingCount: number;
  highRiskPendingCount: number;
  highRiskTotalCount: number;
  decidedCount: number;
  approvedCount: number;
  rejectedCount: number;
}

export interface ApprovalsSummaryBandProps {
  stats: ApprovalsSummaryStats;
  roleLens: GovernanceRoleLens;
  onRoleLensChange: (next: GovernanceRoleLens) => void;
}

/**
 * Editorial Governance Overview & RBAC Role Lens Strip (Section 4A & Section 5).
 * Displays verified approval metrics and transparently distinguishes UI prototype review
 * from authoritative backend JWT / RBAC enforcement.
 */
export function ApprovalsSummaryBand({
  stats,
  roleLens,
  onRoleLensChange,
}: ApprovalsSummaryBandProps) {
  const isAuthorizedLens = roleLens === "reviewer_admin";
  const adminTier = WORKSPACE_ACCESS_TIERS.find((t) => t.id === "admin");
  const analystTier = WORKSPACE_ACCESS_TIERS.find((t) => t.id === "analyst");

  return (
    <section
      aria-label="Approval governance summary and authorization lens"
      className="grid shrink-0 grid-cols-1 gap-3 lg:grid-cols-12"
    >
      {/* Left 7 Columns: Verified Queue Metrics */}
      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3 lg:col-span-7">
        <div className="rounded-[8px] border border-warning-border/45 bg-section-ochre/45 px-3.5 py-2.5 shadow-[var(--shadow-control)]">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-warning">
            Pending Decisions
          </span>
          <div className="mt-1 flex items-baseline gap-2">
            <span className="font-display text-[24px] font-medium leading-none text-text-primary tabular-nums">
              {stats.pendingCount}
            </span>
            <span className="text-[11px] text-text-secondary">
              awaiting human gate
            </span>
          </div>
        </div>

        <div className="rounded-[8px] border border-section-clay-border bg-section-clay/50 px-3.5 py-2.5 shadow-[var(--shadow-control)]">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-danger">
            High-Impact Requests
          </span>
          <div className="mt-1 flex items-baseline gap-2">
            <span className="font-display text-[24px] font-medium leading-none text-danger tabular-nums">
              {stats.highRiskPendingCount}
            </span>
            <span className="font-mono text-[10.5px] text-text-secondary tabular-nums">
              pending ({stats.highRiskTotalCount} total high-risk)
            </span>
          </div>
        </div>

        <div className="rounded-[8px] border border-section-sage-border bg-section-sage/55 px-3.5 py-2.5 shadow-[var(--shadow-control)]">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-brand-forest">
            Decided in Registry
          </span>
          <div className="mt-1 flex items-baseline gap-2">
            <span className="font-display text-[24px] font-medium leading-none text-success tabular-nums">
              {stats.decidedCount}
            </span>
            <span className="font-mono text-[10.5px] text-text-secondary tabular-nums">
              {stats.approvedCount} approved · {stats.rejectedCount} rejected
            </span>
          </div>
        </div>
      </div>

      {/* Right 5 Columns: Honest RBAC & Authority Lens Switcher */}
      <div className="flex flex-col justify-between rounded-[8px] border border-border-default bg-surface-1 px-3.5 py-2.5 shadow-[var(--shadow-control)] lg:col-span-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata">
            Authorization Boundary · Auth Pending
          </span>

          <div
            role="group"
            aria-label="Preview RBAC authority role"
            className="inline-flex rounded-[6px] border border-border-default bg-canvas p-0.5 font-mono text-[10px]"
          >
            <button
              type="button"
              aria-pressed={isAuthorizedLens}
              onClick={() => onRoleLensChange("reviewer_admin")}
              className={`rounded-[4px] px-2 py-1 transition-colors focus-visible:outline-2 focus-visible:outline-focus-ring ${
                isAuthorizedLens
                  ? "bg-brand-forest font-medium text-on-deep"
                  : "text-text-secondary hover:text-text-primary"
              }`}
            >
              Reviewer ({adminTier?.tierBadge ?? "TIER 0"})
            </button>
            <button
              type="button"
              aria-pressed={!isAuthorizedLens}
              onClick={() => onRoleLensChange("viewer_analyst")}
              className={`rounded-[4px] px-2 py-1 transition-colors focus-visible:outline-2 focus-visible:outline-focus-ring ${
                !isAuthorizedLens
                  ? "bg-section-clay font-semibold text-danger"
                  : "text-text-secondary hover:text-text-primary"
              }`}
            >
              Analyst ({analystTier?.tierBadge ?? "TIER 2"})
            </button>
          </div>
        </div>

        <p className="mt-1.5 text-[11px] leading-snug text-text-secondary">
          {isAuthorizedLens ? (
            <>
              <strong className="font-medium text-brand-forest">
                Prototype Reviewer Mode:
              </strong>{" "}
              Simulates Tier 0/1 approval confirmation locally. Real decision
              eligibility requires backend Supabase JWT + RBAC enforcement.
            </>
          ) : (
            <>
              <strong className="font-medium text-danger">
                Read-Only Tier 2 View (Cannot Decide):
              </strong>{" "}
              Analysts can inspect requests and evidence, but decision controls
              are locked. Authoritative RBAC enforcement runs in FastAPI.
            </>
          )}
        </p>
      </div>
    </section>
  );
}
