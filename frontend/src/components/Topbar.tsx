import { AnimatePresence, motion } from "framer-motion";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { Link, useLocation, useNavigate } from "react-router";
import {
  ARCHITECTURAL_EASE,
  MENU_DURATION_SEC,
  OVERLAY_DURATION_SEC,
  useMotionPreference,
} from "../context/MotionPreferenceContext";
import { useWorkspaceShell } from "../context/WorkspaceShellContext";
import { useFocusTrapDialog } from "../hooks/useFocusTrapDialog";
import {
  ACCOUNT_MENU_ITEMS,
  PRIMARY_NAV_ITEMS,
  isMobilePrimaryNavCurrent,
  isPrimaryNavActive,
} from "../utils/navigation";
import { BusinessIdentityBadge } from "./BusinessIdentityBadge";
import { NavLinkItem } from "./NavLinkItem";
import { RelayMark } from "./RelayMark";

export interface TopbarProps {
  onOpenCommandPalette: () => void;
  commandButtonRef?: React.RefObject<HTMLButtonElement | null>;
  headerRef?: React.RefObject<HTMLElement | null>;
}

export function Topbar({
  onOpenCommandPalette,
  commandButtonRef,
  headerRef,
}: TopbarProps) {
  const { reducedMotion } = useMotionPreference();
  const { businessProfile, snapshot } = useWorkspaceShell();
  const { pathname } = useLocation();
  const navigate = useNavigate();

  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);
  const [isActivityOpen, setIsActivityOpen] = useState(false);
  const [isAccountOpen, setIsAccountOpen] = useState(false);

  const activityRef = useRef<HTMLDivElement>(null);
  const activityButtonRef = useRef<HTMLButtonElement>(null);
  const accountRef = useRef<HTMLDivElement>(null);
  const accountButtonRef = useRef<HTMLButtonElement>(null);
  const accountMenuItemsRef = useRef<(HTMLAnchorElement | null)[]>([]);
  const mobileNavRef = useRef<HTMLElement>(null);
  const mobileNavCloseRef = useRef<HTMLButtonElement>(null);
  const mobileNavButtonRef = useRef<HTMLButtonElement>(null);
  const suppressMobileRestoreRef = useRef(false);

  const menuDuration = reducedMotion ? 0 : MENU_DURATION_SEC;
  const drawerDuration = reducedMotion ? 0 : OVERLAY_DURATION_SEC;

  const pendingReviewsCount = snapshot.pendingReviewCount;
  const recentActivity = snapshot.recentActivity;
  const isUploadActive = pathname === "/documents";
  const isActivityRoute =
    pathname === "/activity" || pathname.startsWith("/activity/");

  useEffect(() => {
    suppressMobileRestoreRef.current = true;
    setIsMobileNavOpen(false);
    setIsActivityOpen(false);
    setIsAccountOpen(false);
  }, [pathname]);

  const closeActivity = useCallback((restoreFocus = false) => {
    setIsActivityOpen(false);
    if (restoreFocus) {
      activityButtonRef.current?.focus();
    }
  }, []);

  const closeAccount = useCallback((restoreFocus = false) => {
    setIsAccountOpen(false);
    if (restoreFocus) {
      accountButtonRef.current?.focus();
    }
  }, []);

  const closeMobileNav = useCallback((restoreFocus = false) => {
    suppressMobileRestoreRef.current = !restoreFocus;
    setIsMobileNavOpen(false);
  }, []);

  useFocusTrapDialog({
    isOpen: isMobileNavOpen,
    containerRef: mobileNavRef,
    initialFocusRef: mobileNavCloseRef,
    onClose: () => closeMobileNav(true),
    suppressRestoreFocusRef: suppressMobileRestoreRef,
  });

  useEffect(() => {
    if (!isActivityOpen && !isAccountOpen) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (
        isActivityOpen &&
        activityRef.current &&
        !activityRef.current.contains(target)
      ) {
        closeActivity(false);
      }
      if (
        isAccountOpen &&
        accountRef.current &&
        !accountRef.current.contains(target)
      ) {
        closeAccount(false);
      }
    };

    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (isActivityOpen) {
        event.preventDefault();
        closeActivity(true);
      } else if (isAccountOpen) {
        event.preventDefault();
        closeAccount(true);
      }
    };

    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [isActivityOpen, isAccountOpen, closeActivity, closeAccount]);

  useEffect(() => {
    if (isAccountOpen) {
      const id = window.requestAnimationFrame(() => {
        accountMenuItemsRef.current[0]?.focus();
      });
      return () => window.cancelAnimationFrame(id);
    }
  }, [isAccountOpen]);

  const handleAccountMenuKeyDown = (
    event: KeyboardEvent<HTMLAnchorElement>,
    index: number,
  ) => {
    const count = ACCOUNT_MENU_ITEMS.length;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      accountMenuItemsRef.current[(index + 1) % count]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      accountMenuItemsRef.current[(index - 1 + count) % count]?.focus();
    } else if (event.key === "Home") {
      event.preventDefault();
      accountMenuItemsRef.current[0]?.focus();
    } else if (event.key === "End") {
      event.preventDefault();
      accountMenuItemsRef.current[count - 1]?.focus();
    } else if (event.key === "Tab") {
      closeAccount(false);
    }
  };

  return (
    <>
      <header
        ref={headerRef}
        className="sticky top-0 z-40 shrink-0 border-b border-border-default bg-surface-elevated shadow-[var(--shadow-control)]"
      >
        <div className="mx-auto flex h-14 max-w-[1440px] items-center justify-between gap-3 px-4 sm:px-6 lg:px-8">
          {/* Left: Mobile Drawer Toggle + RELAY Logo + Primary Business Navigation */}
          <div className="flex min-w-0 items-center gap-3 lg:gap-6">
            <div className="flex items-center gap-2.5">
              <button
                ref={mobileNavButtonRef}
                type="button"
                onClick={() => {
                  setIsActivityOpen(false);
                  setIsAccountOpen(false);
                  suppressMobileRestoreRef.current = false;
                  setIsMobileNavOpen((prev) => !prev);
                }}
                aria-label="Toggle workspace navigation menu"
                aria-expanded={isMobileNavOpen}
                aria-controls="mobile-workspace-nav"
                className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 text-text-secondary shadow-[var(--shadow-control)] transition-colors hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring lg:hidden"
              >
                <svg
                  aria-hidden="true"
                  className="h-4 w-4"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                >
                  <path d="M2.5 4h11M2.5 8h11M2.5 12h11" />
                </svg>
              </button>

              <Link
                to="/app"
                aria-label="RELAY Overview"
                className="inline-flex items-center rounded-[4px] py-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                <RelayMark />
              </Link>
            </div>

            {/* Desktop Primary Navigation (>= 1024px) */}
            <nav
              aria-label="Primary Navigation"
              className="hidden h-14 items-stretch gap-0.5 lg:flex xl:gap-1"
            >
              {PRIMARY_NAV_ITEMS.map((item) => {
                const isActive = isPrimaryNavActive(item, pathname);
                return (
                  <NavLinkItem
                    key={item.id}
                    to={item.path}
                    label={item.label}
                    isActive={isActive}
                    badgeCount={
                      item.id === "reviews" ? pendingReviewsCount : undefined
                    }
                    variant="topbar"
                  />
                );
              })}
            </nav>
          </div>

          {/* Right: Search, Activity & Audit Popover, Primary Upload CTA, Account Menu */}
          <div className="flex shrink-0 items-center gap-2">
            {/* Command Palette Trigger */}
            <button
              ref={commandButtonRef}
              type="button"
              onClick={onOpenCommandPalette}
              aria-label="Search workspace pages"
              aria-keyshortcuts="Control+k Meta+k"
              className="inline-flex h-9 items-center gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs text-text-secondary shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:h-8"
            >
              <svg
                aria-hidden="true"
                className="h-3.5 w-3.5 shrink-0"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
              >
                <circle cx="7" cy="7" r="4.5" />
                <path d="M10.5 10.5L14 14" />
              </svg>
              <span className="hidden xl:inline">Search</span>
              <kbd className="hidden rounded-[var(--radius-badge)] border border-border-default bg-surface-elevated px-1 py-0.5 font-mono text-[10px] leading-none text-text-metadata xl:inline">
                Ctrl+K
              </kbd>
            </button>

            {/* Activity & Audit Access */}
            <div ref={activityRef} className="relative">
              <button
                ref={activityButtonRef}
                type="button"
                aria-label={`Activity and audit updates (${pendingReviewsCount} pending review items)`}
                aria-haspopup="dialog"
                aria-expanded={isActivityOpen}
                onClick={() => {
                  setIsAccountOpen(false);
                  setIsMobileNavOpen(false);
                  setIsActivityOpen((prev) => !prev);
                }}
                className={`relative inline-flex h-9 items-center gap-1.5 rounded-[var(--radius-control)] border px-2.5 text-xs shadow-[var(--shadow-control)] transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:h-8 ${
                  isActivityOpen || isActivityRoute
                    ? "border-border-interactive bg-surface-hover font-medium text-text-primary"
                    : "border-border-default bg-surface-1 text-text-secondary hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary"
                }`}
              >
                <svg
                  aria-hidden="true"
                  className="h-3.5 w-3.5 shrink-0"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                >
                  <circle cx="8" cy="8" r="5.5" />
                  <path d="M8 5v3.2l2.1 1.3" />
                </svg>
                <span className="hidden sm:inline">Activity</span>
                {pendingReviewsCount > 0 && (
                  <span
                    aria-hidden="true"
                    className="h-1.5 w-1.5 rounded-full bg-warning"
                  />
                )}
              </button>

              <AnimatePresence>
                {isActivityOpen && (
                  <motion.div
                    key="activity-popover"
                    role="dialog"
                    aria-label="Recent close activity and audit"
                    initial={
                      reducedMotion
                        ? false
                        : { opacity: 0, y: -6, scale: 0.985 }
                    }
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={
                      reducedMotion
                        ? { opacity: 0, transition: { duration: 0 } }
                        : {
                            opacity: 0,
                            y: -4,
                            scale: 0.985,
                            pointerEvents: "none",
                          }
                    }
                    transition={{
                      duration: menuDuration,
                      ease: ARCHITECTURAL_EASE,
                    }}
                    className="fixed top-[60px] right-4 left-4 z-50 origin-top-right rounded-[var(--radius-panel)] border border-border-interactive bg-surface-overlay text-text-primary shadow-[var(--shadow-overlay)] sm:absolute sm:top-full sm:right-0 sm:left-auto sm:mt-2 sm:w-[356px]"
                  >
                    <div className="flex items-center justify-between gap-2 border-b border-border-default px-3.5 py-2.5">
                      <span className="text-xs font-semibold text-text-primary">
                        Activity &amp; Audit · {snapshot.periodDisplayName}
                      </span>
                      <span className="rounded-[var(--radius-badge)] border border-border-default bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-metadata">
                        Demo Log
                      </span>
                    </div>

                    {recentActivity.length === 0 ? (
                      <div className="p-4 text-xs text-text-secondary">
                        No recorded close activity for {snapshot.periodDisplayName}.
                      </div>
                    ) : (
                      <ul className="divide-y divide-border-default">
                        {recentActivity.slice(0, 3).map((event) => (
                          <li key={event.id}>
                            <button
                              type="button"
                              onClick={() => {
                                closeActivity(false);
                                navigate("/activity");
                              }}
                              className="flex w-full flex-col gap-1 px-3.5 py-2.5 text-left transition-colors hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring"
                            >
                              <div className="flex w-full items-center justify-between gap-2 font-mono text-[10px]">
                                <span className="font-semibold text-brand-forest">
                                  {event.categoryLabel}
                                </span>
                                <span className="text-text-metadata">
                                  {event.timestampLabel}
                                </span>
                              </div>
                              <p className="text-xs leading-snug text-text-primary">
                                {event.description}
                              </p>
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}

                    <div className="flex items-center justify-between gap-2 border-t border-border-default bg-surface-2/60 px-3.5 py-2">
                      <Link
                        to="/activity"
                        onClick={() => closeActivity(false)}
                        className="inline-flex min-h-[28px] items-center gap-1 rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                      >
                        <span>Full Activity &amp; Audit</span>
                        <span aria-hidden="true">→</span>
                      </Link>
                      {pendingReviewsCount > 0 && (
                        <Link
                          to="/reviews"
                          onClick={() => closeActivity(false)}
                          className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-warning hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                        >
                          {pendingReviewsCount} to review
                        </Link>
                      )}
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            {/* Primary Global Action: Upload Bills */}
            <Link
              to="/documents"
              aria-current={isUploadActive ? "page" : undefined}
              className={`hidden h-8 items-center gap-1.5 rounded-[var(--radius-control)] border px-3 text-xs font-medium shadow-[var(--shadow-control)] transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:inline-flex ${
                isUploadActive
                  ? "border-accent-sage-hover bg-accent-sage-hover text-on-accent"
                  : "border-accent-sage bg-accent-sage text-on-accent hover:border-accent-sage-hover hover:bg-accent-sage-hover"
              }`}
            >
              <svg
                aria-hidden="true"
                className="h-3.5 w-3.5 shrink-0"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.75"
              >
                <path d="M8 10.5V3" />
                <path d="M5 5.8L8 2.8l3 3" />
                <path d="M2.5 11.5v1.2A1.3 1.3 0 003.8 14h8.4a1.3 1.3 0 001.3-1.3v-1.2" />
              </svg>
              <span>Upload Bills</span>
            </Link>

            {/* User Profile & Settings Menu */}
            <div ref={accountRef} className="relative">
              <button
                ref={accountButtonRef}
                type="button"
                aria-label="Account, business profile, and settings menu"
                aria-haspopup="menu"
                aria-expanded={isAccountOpen}
                onClick={() => {
                  setIsActivityOpen(false);
                  setIsMobileNavOpen(false);
                  setIsAccountOpen((prev) => !prev);
                }}
                className={`inline-flex h-9 items-center gap-2 rounded-[var(--radius-control)] border px-2 text-xs shadow-[var(--shadow-control)] transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:h-8 ${
                  isAccountOpen
                    ? "border-border-interactive bg-surface-hover text-text-primary"
                    : "border-border-default bg-surface-1 text-text-secondary hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary"
                }`}
              >
                <span
                  aria-hidden="true"
                  className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-section-sage-border bg-section-sage font-mono text-[10px] font-semibold text-brand-forest"
                >
                  AS
                </span>
                <span className="hidden max-w-[120px] truncate text-xs font-medium text-text-primary md:inline">
                  Demo Owner
                </span>
                <svg
                  aria-hidden="true"
                  className="hidden h-3 w-3 shrink-0 text-text-metadata sm:block"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.75"
                >
                  <path d="M4 6l4 4 4-4" />
                </svg>
              </button>

              <AnimatePresence>
                {isAccountOpen && (
                  <motion.div
                    key="account-menu-popover"
                    role="menu"
                    aria-label="Account navigation"
                    initial={
                      reducedMotion
                        ? false
                        : { opacity: 0, y: -6, scale: 0.985 }
                    }
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={
                      reducedMotion
                        ? { opacity: 0, transition: { duration: 0 } }
                        : {
                            opacity: 0,
                            y: -4,
                            scale: 0.985,
                            pointerEvents: "none",
                          }
                    }
                    transition={{
                      duration: menuDuration,
                      ease: ARCHITECTURAL_EASE,
                    }}
                    className="absolute top-full right-0 z-50 mt-2 w-64 origin-top-right rounded-[var(--radius-panel)] border border-border-interactive bg-surface-overlay py-1 text-text-primary shadow-[var(--shadow-overlay)]"
                  >
                    <div className="border-b border-border-default px-3.5 py-2.5">
                      <p className="truncate text-xs font-semibold text-text-primary">
                        {businessProfile.organizationName}
                      </p>
                      <p className="mt-0.5 font-mono text-[10px] text-text-metadata">
                        Demo Shell · Auth not connected yet
                      </p>
                    </div>

                    <div className="py-1">
                      {ACCOUNT_MENU_ITEMS.map((item, idx) => (
                        <div key={item.id}>
                          {item.id === "login" && (
                            <div className="my-1 border-t border-border-default" />
                          )}
                          <Link
                            ref={(el) => {
                              accountMenuItemsRef.current[idx] = el;
                            }}
                            to={item.path}
                            role="menuitem"
                            onClick={() => closeAccount(false)}
                            onKeyDown={(event) =>
                              handleAccountMenuKeyDown(event, idx)
                            }
                            className="flex flex-col px-3.5 py-2 text-left text-[13px] text-text-secondary transition-colors hover:bg-surface-2 hover:text-text-primary focus-visible:bg-surface-2 focus-visible:text-text-primary focus-visible:outline-none"
                          >
                            <span className="font-medium text-text-primary">
                              {item.label}
                            </span>
                            {item.description && (
                              <span className="font-mono text-[10px] text-text-metadata">
                                {item.description}
                              </span>
                            )}
                          </Link>
                        </div>
                      ))}
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </div>
        </div>
      </header>

      {/* Mobile & Tablet Navigation Drawer (< 1024px) */}
      <AnimatePresence>
        {isMobileNavOpen && (
          <motion.div
            key="mobile-workspace-nav-overlay"
            initial={false}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0, pointerEvents: "none" }}
            transition={{ duration: drawerDuration, ease: ARCHITECTURAL_EASE }}
            className="fixed inset-0 z-50 lg:hidden"
          >
            <motion.div
              aria-hidden="true"
              onClick={() => closeMobileNav(true)}
              initial={reducedMotion ? false : { opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{
                duration: drawerDuration,
                ease: ARCHITECTURAL_EASE,
              }}
              className="fixed inset-0 bg-scrim"
            />

            <motion.nav
              ref={mobileNavRef}
              tabIndex={-1}
              id="mobile-workspace-nav"
              role="dialog"
              aria-modal="true"
              aria-label="Mobile workspace navigation"
              initial={reducedMotion ? false : { opacity: 0, y: -12 }}
              animate={{ opacity: 1, y: 0 }}
              exit={
                reducedMotion
                  ? { opacity: 0, transition: { duration: 0 } }
                  : { opacity: 0, y: -8 }
              }
              transition={{
                duration: drawerDuration,
                ease: ARCHITECTURAL_EASE,
              }}
              className="relative z-10 flex max-h-[88vh] flex-col border-b border-border-interactive bg-surface-overlay text-text-primary shadow-[var(--shadow-overlay)] focus:outline-none"
            >
              <div className="flex h-14 items-center justify-between border-b border-border-default px-4">
                <Link
                  to="/app"
                  onClick={() => closeMobileNav(false)}
                  aria-label="RELAY Overview"
                  className="inline-flex items-center rounded-[4px] py-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  <RelayMark />
                </Link>
                <button
                  ref={mobileNavCloseRef}
                  type="button"
                  onClick={() => closeMobileNav(true)}
                  aria-label="Close workspace navigation menu"
                  className="inline-flex h-10 w-10 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-2 text-text-secondary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  <svg
                    aria-hidden="true"
                    className="h-4 w-4"
                    viewBox="0 0 16 16"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                  >
                    <path d="M4 4l8 8M12 4l-8 8" />
                  </svg>
                </button>
              </div>

              <div className="relay-subtle-scroll space-y-4 overflow-y-auto p-4">
                <BusinessIdentityBadge
                  profile={businessProfile}
                  variant="detailed"
                />

                <Link
                  to="/documents"
                  aria-current={isUploadActive ? "page" : undefined}
                  onClick={() => closeMobileNav(false)}
                  className="flex h-11 w-full items-center justify-center gap-2 rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage text-sm font-medium text-on-accent hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  <svg
                    aria-hidden="true"
                    className="h-4 w-4 shrink-0"
                    viewBox="0 0 16 16"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.75"
                  >
                    <path d="M8 10.5V3" />
                    <path d="M5 5.8L8 2.8l3 3" />
                    <path d="M2.5 11.5v1.2A1.3 1.3 0 003.8 14h8.4a1.3 1.3 0 001.3-1.3v-1.2" />
                  </svg>
                  <span>Upload Bills</span>
                </Link>

                <div className="space-y-1">
                  <p className="px-2 pb-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata">
                    Firm Workspace
                  </p>
                  {PRIMARY_NAV_ITEMS.map((item) => {
                    const isActive = isPrimaryNavActive(item, pathname);
                    const isCurrentPage = isMobilePrimaryNavCurrent(
                      item,
                      pathname,
                    );
                    return (
                      <NavLinkItem
                        key={item.id}
                        to={item.path}
                        label={item.label}
                        isActive={isActive}
                        isCurrentPage={isCurrentPage}
                        badgeCount={
                          item.id === "reviews" ? pendingReviewsCount : undefined
                        }
                        variant="drawer"
                        onClick={() => closeMobileNav(false)}
                      />
                    );
                  })}
                </div>

                <div className="space-y-1 border-t border-border-default pt-3">
                  <div className="flex items-center justify-between px-2 pb-1">
                    <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata">
                      Account &amp; Audit
                    </span>
                    <span className="font-mono text-[10px] text-text-metadata">
                      Auth Pending
                    </span>
                  </div>
                  {ACCOUNT_MENU_ITEMS.map((item) => (
                    <Link
                      key={item.id}
                      to={item.path}
                      aria-current={pathname === item.path ? "page" : undefined}
                      onClick={() => closeMobileNav(false)}
                      className="flex min-h-[44px] items-center justify-between rounded-[var(--radius-control)] px-3 py-2 text-sm text-text-secondary hover:bg-surface-2 hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring"
                    >
                      <span>{item.label}</span>
                      {pathname === item.path && (
                        <span className="font-mono text-[10px] uppercase text-brand-forest">
                          Active
                        </span>
                      )}
                    </Link>
                  ))}
                </div>
              </div>
            </motion.nav>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  );
}
