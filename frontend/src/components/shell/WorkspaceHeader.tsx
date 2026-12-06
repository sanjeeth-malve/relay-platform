import { Link, useLocation, useNavigate } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { resolvePostWorkspaceSwitchPath } from "../../app/workspaceNavigation";
import type { WorkspaceType } from "../../types/api";
import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import { isMockModeEnabled } from "../../lib/api";
import { findStateByCode } from "../../utils/onboardingValidation";
import { OrganizationSelector } from "../auth/OrganizationSelector";
import { BusinessIdentityBadge } from "../BusinessIdentityBadge";
import { PeriodSelector } from "../PeriodSelector";
import { StatusBadge } from "../StatusBadge";
import { MenuIcon, PlusUploadIcon, SearchIcon } from "../ui/WorkspaceIcons";

export interface WorkspaceHeaderProps {
  isMobileDrawerOpen: boolean;
  onOpenMobileDrawer: () => void;
  onOpenCommandPalette: () => void;
  commandButtonRef: React.RefObject<HTMLButtonElement | null>;
}

/**
 * Sticky global workspace header bar (Studio 2.0 Warm Chalk).
 * Displays business identity + GSTIN, Monthly Close status pill, accounting period selector,
 * Command Palette search (Ctrl+K), and prominent "+ Upload Bills" primary CTA.
 */
export function WorkspaceHeader({
  isMobileDrawerOpen,
  onOpenMobileDrawer,
  onOpenCommandPalette,
  commandButtonRef,
}: WorkspaceHeaderProps) {
  const {
    user,
    role,
    authStatus,
    authorizedOrganizations,
    reviewerOrganizations,
    selectedOrganization,
    activeWorkspace,
    availableWorkspaces,
    switchWorkspace,
    requestLogout,
  } = useAuthRole();
  const {
    businessProfile,
    selectedPeriod,
    setSelectedPeriod,
    periodOptions,
    periodsStatus,
    hasMultipleOpenPeriods,
    snapshot,
  } = useWorkspaceShell();
  const location = useLocation();
  const navigate = useNavigate();
  const isMock = isMockModeEnabled();

  const handleSwitchWorkspace = (nextWorkspace: WorkspaceType) => {
    if (!switchWorkspace(nextWorkspace)) {
      return;
    }
    const redirectTo = resolvePostWorkspaceSwitchPath(location.pathname, nextWorkspace);
    if (redirectTo) {
      navigate(redirectTo);
    }
  };

  const resolvedProfile = useMemoProfile(
    businessProfile,
    selectedOrganization ?? user?.client ?? undefined,
  );
  const staffOrgCount =
    user?.role === "admin"
      ? authorizedOrganizations.length
      : reviewerOrganizations.length > 0
        ? reviewerOrganizations.length
        : authorizedOrganizations.length;
  const showStaffOrgSelector = role !== "client" && staffOrgCount > 0;
  const showWorkspaceSwitcher = availableWorkspaces.length > 1;

  return (
    <header className="sticky top-0 z-20 border-b border-border-default bg-surface-elevated/92 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1440px] flex-col gap-2 px-3 py-2 sm:px-5 lg:h-16 lg:flex-row lg:items-center lg:justify-between lg:gap-4 lg:px-6 lg:py-0 xl:px-8">
        {/* Top/Left Identity Cluster */}
        <div className="flex w-full min-w-0 items-center justify-between gap-2 lg:w-auto lg:flex-1 lg:justify-start lg:gap-2.5">
          <div className="flex min-w-0 flex-1 items-center gap-2.5">
            <button
              type="button"
              aria-label="Toggle workspace navigation menu"
              aria-expanded={isMobileDrawerOpen}
              aria-controls="mobile-sidebar-drawer"
              onClick={onOpenMobileDrawer}
              className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 text-text-primary shadow-[var(--shadow-control)] hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring lg:hidden"
            >
              <MenuIcon size={17} />
            </button>

            <BusinessIdentityBadge
              profile={resolvedProfile}
              variant="compact"
              className="min-w-0 flex-1 lg:flex-initial"
            />

            {!isMock &&
              (role === "client" || role === "admin") &&
              (selectedOrganization ?? user?.client) && (
                <Link
                  to="/settings#business-profile"
                  aria-label="Edit business name in Settings"
                  title="Edit business name in Settings"
                  className={`hidden shrink-0 items-center rounded-[var(--radius-badge)] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10px] font-medium text-text-secondary transition-colors hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                    showStaffOrgSelector
                      ? "sm:inline-flex lg:hidden xl:inline-flex"
                      : "sm:inline-flex"
                  }`}
                >
                  Edit name
                </Link>
              )}
          </div>

          {showWorkspaceSwitcher && (
            <div
              role="group"
              aria-label="Workspace switcher"
              className="inline-flex shrink-0 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-0.5 shadow-[var(--shadow-control)]"
            >
              <button
                type="button"
                aria-pressed={activeWorkspace === "my_business"}
                onClick={() => handleSwitchWorkspace("my_business")}
                className={`rounded-[calc(var(--radius-control)-2px)] px-2.5 py-1 text-xs font-medium transition-colors ${
                  activeWorkspace === "my_business"
                    ? "bg-brand-forest text-on-deep"
                    : "text-text-secondary hover:text-text-primary"
                }`}
              >
                My Business
              </button>
              <button
                type="button"
                aria-pressed={activeWorkspace === "review_work"}
                onClick={() => handleSwitchWorkspace("review_work")}
                className={`rounded-[calc(var(--radius-control)-2px)] px-2.5 py-1 text-xs font-medium transition-colors ${
                  activeWorkspace === "review_work"
                    ? "bg-brand-forest text-on-deep"
                    : "text-text-secondary hover:text-text-primary"
                }`}
              >
                Review Work
              </button>
            </div>
          )}

          {showStaffOrgSelector && <OrganizationSelector variant="header" />}
        </div>

        {/* Right / Bottom Action Cluster (single row >= lg to avoid header height shifts) */}
        <div className="flex w-full shrink-0 items-center justify-between gap-2 lg:w-auto lg:justify-end">
          <div className="flex min-w-0 items-center gap-2">
            <span
              className={`hidden items-center gap-1.5 rounded-[var(--radius-badge)] border px-2 py-1 font-mono text-[10.5px] font-medium 2xl:inline-flex ${
                isMock
                  ? "border-info/30 bg-info/10 text-info"
                  : "border-success/30 bg-success/10 text-success"
              }`}
            >
              <span
                aria-hidden="true"
                className={`h-1.5 w-1.5 rounded-full ${isMock ? "bg-info" : "bg-success"}`}
              />
              {isMock ? "Mock Data" : "Live API"}
            </span>

            <Link
              to="/tasks"
              className="hidden items-center gap-1.5 rounded-[var(--radius-badge)] border border-border-default bg-surface-1 px-2.5 py-1 text-xs text-text-secondary transition-colors hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring 2xl:inline-flex motion-reduce:transition-none"
            >
              <StatusBadge
                tone={
                  snapshot.closeStatus === "completed"
                    ? "success"
                    : snapshot.closeStatus === "waiting_approval"
                      ? "warning"
                      : "neutral"
                }
                label={snapshot.closeStatusLabel}
                className="border-0 bg-transparent px-0 py-0"
              />
            </Link>

            <span
              aria-hidden="true"
              className="hidden h-4 w-px bg-border-default 2xl:inline-block"
            />

            <PeriodSelector
              id="shell-accounting-period"
              value={selectedPeriod}
              options={periodOptions}
              status={periodsStatus}
              onChange={setSelectedPeriod}
              size="header"
            />
            {hasMultipleOpenPeriods && (
              <span
                role="status"
                title="Multiple open accounting periods exist for this organization; showing most recent open period."
                className="inline-flex shrink-0 items-center rounded-[var(--radius-badge)] border border-warning/40 bg-warning/10 px-2 py-0.5 font-mono text-[10px] font-medium text-warning"
              >
                Multiple open
              </span>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
            <button
              ref={commandButtonRef}
              type="button"
              onClick={onOpenCommandPalette}
              aria-label="Open command search (Ctrl+K)"
              className="inline-flex h-9 items-center gap-1.5 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs text-text-secondary shadow-[var(--shadow-control)] transition-colors hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:px-3 motion-reduce:transition-none"
            >
              <SearchIcon size={14} className="text-text-muted" />
              <span className="hidden sm:inline">Search</span>
              <kbd className="hidden rounded-[var(--radius-badge)] border border-border-default bg-surface-elevated px-1.5 py-0.5 font-mono text-[10px] text-text-metadata xl:inline">
                Ctrl K
              </kbd>
            </button>

            {(role === "client" || role === "admin") && (
              <Link
                to="/documents"
                aria-label="Upload Bills"
                className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage px-2.5 text-xs font-medium text-on-accent shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:border-accent-sage-hover hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:px-3.5 motion-reduce:transition-none"
              >
                <PlusUploadIcon size={14} />
                <span>
                  Upload<span className="sr-only sm:not-sr-only"> Bills</span>
                </span>
              </Link>
            )}

            {authStatus === "authenticated" && (
              <button
                type="button"
                onClick={requestLogout}
                className="hidden h-9 shrink-0 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs font-medium text-text-secondary transition-colors whitespace-nowrap hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:inline-flex motion-reduce:transition-none"
              >
                Sign out
              </button>
            )}
          </div>
        </div>
      </div>
    </header>
  );
}

function useMemoProfile(
  fallback: ReturnType<typeof useWorkspaceShell>["businessProfile"],
  client:
    | {
        name?: string | null;
        gstin?: string | null;
        state_code?: string | null;
        business_type?: string | null;
        filing_frequency?: string | null;
      }
    | undefined,
) {
  if (!client) return fallback;
  const stateName = findStateByCode(client.state_code)?.name;
  const freqLabel =
    client.filing_frequency === "none"
      ? "Non-GST"
      : client.filing_frequency === "composition"
        ? "Composition GST"
        : client.filing_frequency === "quarterly"
          ? "Quarterly GST"
          : client.filing_frequency === "monthly"
            ? "Monthly GST"
            : fallback.filingFrequencyLabel;
  return {
    ...fallback,
    organizationName: client.name || fallback.organizationName,
    gstin: client.gstin ?? "Non-GST Business",
    stateCode: client.state_code || fallback.stateCode,
    stateName: stateName || fallback.stateName,
    legalTypeLabel: client.business_type || fallback.legalTypeLabel,
    filingFrequencyLabel: freqLabel,
    isDemoFixture: false,
  };
}
