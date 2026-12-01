import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router";
import {
  getRegisteredFeatures,
  isFeatureNavVisibleForRole,
  type FeatureNavEntry,
  type FeatureNavGroup,
} from "../app/featureRegistry";
import { useAuthRole } from "../app/roleContext";
import { BusinessIdentityBadge } from "../components/BusinessIdentityBadge";
import { CommandPalette } from "../components/CommandPalette";
import { PeriodSelector } from "../components/PeriodSelector";
import { RelayMark } from "../components/RelayMark";
import { StatusBadge } from "../components/StatusBadge";
import { useWorkspaceShell } from "../context/WorkspaceShellContext";
import { useFocusTrapDialog } from "../hooks/useFocusTrapDialog";
import { isMockModeEnabled } from "../lib/api";

const GROUP_LABELS: Record<FeatureNavGroup, string> = {
  workspace: "Workspace",
  governance: "Human Review",
  services: "Firm Services",
};

const GROUP_ORDER: readonly FeatureNavGroup[] = ["workspace", "governance", "services"];

function navItemActive(itemPath: string, pathname: string): boolean {
  if (itemPath === "/app") {
    return pathname === "/app" || pathname === "/dashboard";
  }
  return pathname === itemPath || pathname.startsWith(`${itemPath}/`);
}

function SidebarNavContent({
  navItems,
  pathname,
  onNavigate,
}: {
  navItems: readonly FeatureNavEntry[];
  pathname: string;
  onNavigate?: () => void;
}) {
  const { role, user, isDevOrMockMode, switchDevRole } = useAuthRole();
  const isMock = isMockModeEnabled();

  const grouped = useMemo(() => {
    const visible = navItems.filter((item) => isFeatureNavVisibleForRole(item, role));
    return GROUP_ORDER.map((group) => ({
      group,
      label: GROUP_LABELS[group],
      items: visible.filter((item) => item.group === group),
    })).filter((section) => section.items.length > 0);
  }, [navItems, role]);

  return (
    <div className="flex h-full flex-col justify-between gap-4 overflow-y-auto px-3 py-4">
      <div className="space-y-5">
        <div className="flex items-center justify-between gap-2 px-2">
          <Link
            to="/app"
            aria-label="RELAY Overview"
            onClick={onNavigate}
            className="inline-flex items-center gap-2 rounded-[var(--radius-control)] py-1 text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            <RelayMark />
          </Link>
          <StatusBadge
            tone={isMock ? "info" : "success"}
            label={isMock ? "Mock" : "Live"}
            showDot
          />
        </div>

        <nav aria-label="Workspace sidebar navigation" className="space-y-4">
          {grouped.map((section) => (
            <div key={section.group} className="space-y-1">
              <div className="px-2.5 font-mono text-[10px] font-semibold uppercase tracking-[0.08em] text-text-metadata">
                {section.label}
              </div>
              <ul className="space-y-0.5">
                {section.items.map((item) => {
                  const isActive = navItemActive(item.path, pathname);
                  return (
                    <li key={item.id}>
                      <NavLink
                        to={item.path}
                        onClick={onNavigate}
                        aria-current={isActive ? "page" : undefined}
                        className={`flex min-h-[36px] items-center justify-between gap-2 rounded-[var(--radius-control)] px-2.5 py-1.5 text-[13px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring ${
                          isActive
                            ? "bg-brand-forest font-medium text-on-deep shadow-[var(--shadow-control)]"
                            : "text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                        }`}
                      >
                        <span className="truncate">{item.label}</span>
                        {item.id === "reviews" && (
                          <span
                            className={`rounded-[var(--radius-badge)] px-1.5 py-0.5 font-mono text-[10px] ${
                              isActive
                                ? "bg-on-deep/15 text-on-deep"
                                : "border border-border-default bg-surface-elevated text-text-metadata"
                            }`}
                          >
                            HITL
                          </span>
                        )}
                      </NavLink>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>
      </div>

      <div className="space-y-3 border-t border-border-default pt-3">
        {isDevOrMockMode && (
          <div
            aria-label="Dev mode role switcher"
            className="rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-2.5"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.06em] text-text-metadata">
                Dev Role Switcher
              </span>
              <span className="font-mono text-[10px] text-brand-forest">{role}</span>
            </div>
            <div
              role="group"
              aria-label="Active workspace role"
              className="mt-2 grid grid-cols-2 gap-1.5"
            >
              {(["client", "reviewer"] as const).map((option) => {
                const selected = role === option;
                return (
                  <button
                    key={option}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => switchDevRole(option)}
                    className={`min-h-[30px] rounded-[var(--radius-badge)] border px-2 font-mono text-[11px] capitalize transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                      selected
                        ? "border-brand-forest bg-brand-forest text-on-deep"
                        : "border-border-default bg-surface-1 text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                    }`}
                  >
                    {option}
                  </button>
                );
              })}
            </div>
          </div>
        )}

        <div className="space-y-1.5 px-1">
          <div className="truncate text-xs font-medium text-text-primary">
            {user?.display_name ?? "Workspace Member"}
          </div>
          <div className="flex items-center gap-3 font-mono text-[11px] text-text-metadata">
            <Link
              to="/profile"
              onClick={onNavigate}
              className="hover:text-text-primary hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Profile
            </Link>
            <span aria-hidden="true">·</span>
            <Link
              to="/settings"
              onClick={onNavigate}
              className="hover:text-text-primary hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Settings
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}

export function AppShell() {
  const { pathname } = useLocation();
  const { businessProfile, selectedPeriod, setSelectedPeriod, snapshot } =
    useWorkspaceShell();

  const [isCommandPaletteOpen, setIsCommandPaletteOpen] = useState(false);
  const [isMobileDrawerOpen, setIsMobileDrawerOpen] = useState(false);

  const commandButtonRef = useRef<HTMLButtonElement>(null);
  const mobileDrawerRef = useRef<HTMLElement>(null);
  const mobileDrawerCloseRef = useRef<HTMLButtonElement>(null);
  const suppressRestoreRef = useRef(false);

  const discovered = useMemo(() => getRegisteredFeatures(), []);

  useEffect(() => {
    suppressRestoreRef.current = true;
    setIsMobileDrawerOpen(false);
  }, [pathname]);

  const closeMobileDrawer = useCallback((restoreFocus = false) => {
    suppressRestoreRef.current = !restoreFocus;
    setIsMobileDrawerOpen(false);
  }, []);

  useFocusTrapDialog({
    isOpen: isMobileDrawerOpen,
    containerRef: mobileDrawerRef,
    initialFocusRef: mobileDrawerCloseRef,
    onClose: () => closeMobileDrawer(true),
    suppressRestoreFocusRef: suppressRestoreRef,
  });

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (
        (event.ctrlKey || event.metaKey) &&
        !event.altKey &&
        event.key.toLowerCase() === "k"
      ) {
        event.preventDefault();
        setIsCommandPaletteOpen((prev) => !prev);
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const stickyMetricsStyle = {
    "--relay-topbar-height": "57px",
    "--relay-contextbar-height": "0px",
    "--relay-anchor-offset": "73px",
  } as CSSProperties;

  return (
    <div
      style={stickyMetricsStyle}
      className="flex min-h-screen w-full overflow-x-clip bg-canvas text-text-primary"
    >
      {/* Desktop Sidebar Navigation */}
      <aside
        aria-label="Primary sidebar"
        className="hidden lg:sticky lg:top-0 lg:flex lg:h-screen lg:w-[248px] lg:shrink-0 lg:flex-col lg:border-r lg:border-border-default lg:bg-surface-1"
      >
        <SidebarNavContent navItems={discovered.navItems} pathname={pathname} />
      </aside>

      {/* Main Content Column */}
      <div className="flex min-w-0 flex-1 flex-col overflow-x-clip">
        <header className="sticky top-0 z-30 border-b border-border-default bg-surface-1/95">
          <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-3 px-4 py-2.5 sm:px-6 lg:px-8">
            <div className="flex min-w-0 items-center gap-2.5">
              <button
                type="button"
                aria-label="Toggle workspace navigation menu"
                aria-expanded={isMobileDrawerOpen}
                aria-controls="mobile-sidebar-drawer"
                onClick={() => setIsMobileDrawerOpen((prev) => !prev)}
                className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated text-text-primary shadow-[var(--shadow-control)] hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring lg:hidden"
              >
                <svg
                  aria-hidden="true"
                  className="h-4 w-4"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.6"
                >
                  <path d="M2.5 4h11M2.5 8h11M2.5 12h11" />
                </svg>
              </button>

              <BusinessIdentityBadge
                profile={businessProfile}
                variant="compact"
                className="min-w-0"
              />
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Link
                to="/tasks"
                className="hidden items-center gap-1.5 rounded-[var(--radius-badge)] border border-border-default bg-surface-elevated px-2.5 py-1 text-xs text-text-secondary hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring xl:inline-flex"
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

              <PeriodSelector
                id="shell-accounting-period"
                value={selectedPeriod}
                onChange={setSelectedPeriod}
              />

              <button
                ref={commandButtonRef}
                type="button"
                onClick={() => setIsCommandPaletteOpen(true)}
                className="hidden h-8 items-center gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-2.5 text-xs text-text-secondary shadow-[var(--shadow-control)] hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:inline-flex"
              >
                <span>Search</span>
                <kbd className="rounded-[var(--radius-badge)] border border-border-default bg-surface-1 px-1.5 py-0.5 font-mono text-[10px] text-text-metadata">
                  Ctrl K
                </kbd>
              </button>

              <Link
                to="/documents"
                className="inline-flex h-8 items-center gap-1.5 rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage px-3 text-xs font-medium text-on-accent shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:border-accent-sage-hover hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                <span>+ Upload Bills</span>
              </Link>
            </div>
          </div>
        </header>

        <main className="min-w-0 flex-1 overflow-x-clip px-4 py-5 sm:px-6 lg:px-8 lg:py-6">
          <Outlet />
        </main>
      </div>

      {/* Mobile Sidebar Drawer */}
      {isMobileDrawerOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <button
            type="button"
            aria-label="Close workspace navigation overlay"
            onClick={() => closeMobileDrawer(true)}
            className="fixed inset-0 bg-scrim"
          />
          <aside
            ref={mobileDrawerRef}
            id="mobile-sidebar-drawer"
            role="dialog"
            aria-modal="true"
            aria-label="Workspace navigation"
            className="relative z-10 flex h-full w-[272px] max-w-[85vw] flex-col border-r border-border-default bg-surface-1 shadow-[var(--shadow-overlay)]"
          >
            <div className="flex items-center justify-between border-b border-border-default px-4 py-3">
              <span className="font-mono text-[11px] font-semibold uppercase tracking-[0.06em] text-text-metadata">
                Navigation
              </span>
              <button
                ref={mobileDrawerCloseRef}
                type="button"
                aria-label="Close workspace navigation menu"
                onClick={() => closeMobileDrawer(true)}
                className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                ✕
              </button>
            </div>
            <SidebarNavContent
              navItems={discovered.navItems}
              pathname={pathname}
              onNavigate={() => closeMobileDrawer(false)}
            />
          </aside>
        </div>
      )}

      <CommandPalette
        isOpen={isCommandPaletteOpen}
        onClose={() => setIsCommandPaletteOpen(false)}
        restoreFocusRef={commandButtonRef}
      />
    </div>
  );
}
