import { AnimatePresence, motion } from "framer-motion";
import {
  useCallback,
  useEffect,
  useMemo,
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
import { APPROVALS_INITIAL_MOCK } from "../data/approvalsMock";
import { useFocusTrapDialog } from "../hooks/useFocusTrapDialog";
import {
  ACCOUNT_MENU_ITEMS,
  PRIMARY_NAV_ITEMS,
  isMobilePrimaryNavCurrent,
  isPrimaryNavActive,
} from "../utils/navigation";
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
  const { pathname } = useLocation();
  const navigate = useNavigate();

  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);
  const [isNotificationsOpen, setIsNotificationsOpen] = useState(false);
  const [isAccountOpen, setIsAccountOpen] = useState(false);

  const notificationsRef = useRef<HTMLDivElement>(null);
  const notificationsButtonRef = useRef<HTMLButtonElement>(null);
  const accountRef = useRef<HTMLDivElement>(null);
  const accountButtonRef = useRef<HTMLButtonElement>(null);
  const accountMenuItemsRef = useRef<(HTMLAnchorElement | null)[]>([]);
  const mobileNavRef = useRef<HTMLElement>(null);
  const mobileNavCloseRef = useRef<HTMLButtonElement>(null);
  const mobileNavButtonRef = useRef<HTMLButtonElement>(null);
  const suppressMobileRestoreRef = useRef(false);

  const menuDuration = reducedMotion ? 0 : MENU_DURATION_SEC;
  const drawerDuration = reducedMotion ? 0 : OVERLAY_DURATION_SEC;

  const pendingApprovals = useMemo(
    () => APPROVALS_INITIAL_MOCK.filter((item) => item.status === "pending"),
    [],
  );

  // Close menus on route navigation without stealing focus back to hamburger button
  useEffect(() => {
    suppressMobileRestoreRef.current = true;
    setIsMobileNavOpen(false);
    setIsNotificationsOpen(false);
    setIsAccountOpen(false);
  }, [pathname]);

  const closeNotifications = useCallback((restoreFocus = false) => {
    setIsNotificationsOpen(false);
    if (restoreFocus) {
      notificationsButtonRef.current?.focus();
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

  // Outside click and Escape handling for anchored popovers
  useEffect(() => {
    if (!isNotificationsOpen && !isAccountOpen) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (
        isNotificationsOpen &&
        notificationsRef.current &&
        !notificationsRef.current.contains(target)
      ) {
        closeNotifications(false);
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
      if (isNotificationsOpen) {
        event.preventDefault();
        closeNotifications(true);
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
  }, [isNotificationsOpen, isAccountOpen, closeNotifications, closeAccount]);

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

  const isDelegateActive = pathname === "/workspace";

  return (
    <>
      <header
        ref={headerRef}
        className="sticky top-0 z-40 shrink-0 border-b border-border-default bg-surface-elevated shadow-[var(--shadow-control)]"
      >
        <div className="mx-auto flex h-14 max-w-[1600px] items-center justify-between gap-3 px-4 sm:px-6 lg:px-8">
          {/* Left: Mobile Menu Button + Editorial Brand + Primary Navigation */}
          <div className="flex min-w-0 items-center gap-4 lg:gap-7">
            <div className="flex items-center gap-2.5">
              <button
                ref={mobileNavButtonRef}
                type="button"
                onClick={() => {
                  setIsNotificationsOpen(false);
                  setIsAccountOpen(false);
                  suppressMobileRestoreRef.current = false;
                  setIsMobileNavOpen((prev) => !prev);
                }}
                aria-label="Toggle workspace navigation menu"
                aria-expanded={isMobileNavOpen}
                aria-controls="mobile-workspace-nav"
                className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 text-text-secondary shadow-[var(--shadow-control)] transition-colors hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring md:hidden"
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

            {/* Desktop & Tablet Horizontal Primary Navigation */}
            <nav
              aria-label="Primary Navigation"
              className="hidden h-14 items-stretch gap-1 md:flex lg:gap-2"
            >
              {PRIMARY_NAV_ITEMS.map((item) => {
                const isActive = isPrimaryNavActive(item, pathname);
                return (
                  <Link
                    key={item.id}
                    to={item.path}
                    aria-current={isActive ? "page" : undefined}
                    className={`relative inline-flex items-center px-2.5 text-[13px] transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring lg:px-3 ${
                      isActive
                        ? "font-medium text-text-primary"
                        : "font-normal text-text-secondary hover:text-text-primary"
                    }`}
                  >
                    <span>{item.label}</span>
                    {isActive && (
                      <span
                        aria-hidden="true"
                        className="absolute right-2.5 bottom-0 left-2.5 h-[2px] bg-accent-sage lg:right-3 lg:left-3"
                      />
                    )}
                  </Link>
                );
              })}
            </nav>
          </div>

          {/* Right: Global Search, Notifications, Delegate CTA & Account Menu */}
          <div className="flex shrink-0 items-center gap-2">
            {/* Command Palette Trigger */}
            <button
              ref={commandButtonRef}
              type="button"
              onClick={onOpenCommandPalette}
              aria-label="Open command palette"
              aria-keyshortcuts="Control+k Meta+k"
              className="inline-flex h-8 items-center gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2 text-xs text-text-secondary shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring lg:px-2.5"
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
              <kbd className="hidden rounded-[var(--radius-badge)] border border-border-default bg-surface-elevated px-1 py-0.5 font-mono text-[10px] leading-none text-text-metadata lg:inline">
                Ctrl+K
              </kbd>
            </button>

            {/* Notifications Popover */}
            <div ref={notificationsRef} className="relative">
              <button
                ref={notificationsButtonRef}
                type="button"
                aria-label={`Notifications (${pendingApprovals.length} pending approvals)`}
                aria-haspopup="dialog"
                aria-expanded={isNotificationsOpen}
                onClick={() => {
                  setIsAccountOpen(false);
                  setIsMobileNavOpen(false);
                  setIsNotificationsOpen((prev) => !prev);
                }}
                className={`relative inline-flex h-8 items-center gap-1.5 rounded-[var(--radius-control)] border px-2 text-xs shadow-[var(--shadow-control)] transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                  isNotificationsOpen
                    ? "border-border-interactive bg-surface-hover text-text-primary"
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
                  <path d="M4.2 6.5a3.8 3.8 0 017.6 0c0 3 1.2 4.2 1.7 4.7H2.5c.5-.5 1.7-1.7 1.7-4.7z" />
                  <path d="M6.5 13a1.6 1.6 0 003 0" />
                </svg>
                {pendingApprovals.length > 0 && (
                  <span className="inline-flex h-4 min-w-[16px] items-center justify-center rounded-[3px] border border-warning-border/40 bg-warning/10 px-1 font-mono text-[10px] font-medium text-warning tabular-nums">
                    {pendingApprovals.length}
                  </span>
                )}
              </button>

              <AnimatePresence>
                {isNotificationsOpen && (
                  <motion.div
                    key="notifications-popover"
                    role="dialog"
                    aria-label="Prototype notifications"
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
                    className="fixed top-[60px] right-4 left-4 z-50 origin-top-right rounded-[var(--radius-panel)] border border-border-interactive bg-surface-overlay text-text-primary shadow-[var(--shadow-overlay)] sm:absolute sm:top-full sm:right-0 sm:left-auto sm:mt-2 sm:w-[340px]"
                  >
                    <div className="flex items-center justify-between gap-2 border-b border-border-default px-3.5 py-2.5">
                      <span className="text-xs font-semibold text-text-primary">
                        Notifications
                      </span>
                      <span className="rounded-[4px] border border-warning-border/40 bg-warning/10 px-1.5 py-0.5 font-mono text-[10px] text-warning">
                        Prototype · Mock Approvals
                      </span>
                    </div>

                    {pendingApprovals.length === 0 ? (
                      <div className="p-4 text-xs text-text-secondary">
                        No pending approvals in the local mock queue.
                      </div>
                    ) : (
                      <ul className="divide-y divide-border-default">
                        {pendingApprovals.map((approval) => (
                          <li key={approval.id}>
                            <button
                              type="button"
                              onClick={() => {
                                closeNotifications(false);
                                navigate("/approvals");
                              }}
                              className="flex w-full flex-col gap-1 px-3.5 py-2.5 text-left transition-colors hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring"
                            >
                              <div className="flex w-full items-center justify-between gap-2 font-mono text-[10px]">
                                <span className="font-semibold text-accent-sage">
                                  {approval.id} · {approval.taskId}
                                </span>
                                <span className="text-text-metadata">
                                  {approval.submittedAtLabel}
                                </span>
                              </div>
                              <p className="text-xs font-medium leading-snug text-text-primary">
                                {approval.requestedAction}
                              </p>
                              <div className="flex items-center justify-between gap-2 font-mono text-[10px] text-text-metadata">
                                <span>{approval.categoryLabel}</span>
                                <span className="text-warning">
                                  {approval.riskSummary}
                                </span>
                              </div>
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}

                    <div className="border-t border-border-default bg-surface-2/60 px-3.5 py-2">
                      <Link
                        to="/approvals"
                        onClick={() => closeNotifications(false)}
                        className="inline-flex min-h-[28px] items-center gap-1 rounded-[var(--radius-badge)] font-mono text-[11px] font-medium text-accent-sage hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                      >
                        <span>Open Approvals Queue</span>
                        <span aria-hidden="true">→</span>
                      </Link>
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            {/* Prominent Global Action: + Delegate task */}
            <Link
              to="/workspace"
              aria-current={isDelegateActive ? "page" : undefined}
              className={`hidden h-8 items-center gap-1.5 rounded-[6px] border px-3 text-xs font-medium transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:inline-flex ${
                isDelegateActive
                  ? "border-accent-sage-hover bg-accent-sage-hover text-on-accent"
                  : "border-accent-sage bg-accent-sage text-on-accent hover:bg-accent-sage-hover"
              }`}
            >
              <svg
                aria-hidden="true"
                className="h-3 w-3 shrink-0"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
              >
                <path d="M8 3v10M3 8h10" />
              </svg>
              <span>Delegate task</span>
            </Link>

            {/* Account Menu (Honest Pre-Auth State) */}
            <div ref={accountRef} className="relative">
              <button
                ref={accountButtonRef}
                type="button"
                aria-label="Account menu — Session Pending"
                aria-haspopup="menu"
                aria-expanded={isAccountOpen}
                onClick={() => {
                  setIsNotificationsOpen(false);
                  setIsMobileNavOpen(false);
                  setIsAccountOpen((prev) => !prev);
                }}
                className={`inline-flex h-8 items-center gap-2 rounded-[var(--radius-control)] border px-2 text-xs shadow-[var(--shadow-control)] transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                  isAccountOpen
                    ? "border-border-interactive bg-surface-hover text-text-primary"
                    : "border-border-default bg-surface-1 text-text-secondary hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary"
                }`}
              >
                <span
                  aria-hidden="true"
                  className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-border-interactive bg-surface-elevated font-mono text-[10px] text-text-secondary"
                >
                  --
                </span>
                <span className="hidden text-xs font-medium text-text-primary lg:inline">
                  Session Pending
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
                    className="absolute top-full right-0 z-50 mt-2 w-60 origin-top-right rounded-[var(--radius-panel)] border border-border-interactive bg-surface-overlay py-1 text-text-primary shadow-[var(--shadow-overlay)]"
                  >
                    <div className="border-b border-border-default px-3.5 py-2.5">
                      <p className="text-xs font-semibold text-text-primary">
                        Session Pending
                      </p>
                      <p className="mt-0.5 font-mono text-[10px] text-text-metadata">
                        Auth not connected · Supabase pending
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

      {/* Mobile Navigation Drawer / Popover (< 768px) */}
      <AnimatePresence>
        {isMobileNavOpen && (
          <motion.div
            key="mobile-workspace-nav-overlay"
            initial={false}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0, pointerEvents: "none" }}
            transition={{ duration: drawerDuration, ease: ARCHITECTURAL_EASE }}
            className="fixed inset-0 z-50 md:hidden"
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
              className="relative z-10 flex max-h-[85vh] flex-col border-b border-border-interactive bg-surface-overlay text-text-primary shadow-[var(--shadow-overlay)] focus:outline-none"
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
                className="inline-flex h-9 w-9 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-2 text-text-secondary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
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
              <Link
                to="/workspace"
                aria-current={isDelegateActive ? "page" : undefined}
                onClick={() => closeMobileNav(false)}
                className="flex h-10 w-full items-center justify-center gap-1.5 rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage text-sm font-medium text-on-accent hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-on-accent"
              >
                <svg
                  aria-hidden="true"
                  className="h-3.5 w-3.5"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <path d="M8 3v10M3 8h10" />
                </svg>
                <span>Delegate task</span>
              </Link>

              <div className="space-y-1">
                <p className="px-2 pb-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata">
                  Workspace
                </p>
                {PRIMARY_NAV_ITEMS.map((item) => {
                  const isActive = isPrimaryNavActive(item, pathname);
                  const isCurrentPage = isMobilePrimaryNavCurrent(
                    item,
                    pathname,
                  );
                  return (
                    <Link
                      key={item.id}
                      to={item.path}
                      aria-current={isCurrentPage ? "page" : undefined}
                      onClick={() => closeMobileNav(false)}
                      className={`flex min-h-[40px] items-center justify-between rounded-[var(--radius-control)] border px-3 py-2 text-sm transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring ${
                        isActive
                          ? "border-accent-sage/35 bg-surface-2 font-medium text-accent-sage"
                          : "border-transparent text-text-secondary hover:bg-surface-2 hover:text-text-primary"
                      }`}
                    >
                      <span>{item.label}</span>
                      {isActive && (
                        <span className="font-mono text-[10px] uppercase text-accent-sage">
                          Active
                        </span>
                      )}
                    </Link>
                  );
                })}

                <Link
                  to="/approvals"
                  aria-current={pathname === "/approvals" ? "page" : undefined}
                  onClick={() => closeMobileNav(false)}
                  className={`flex min-h-[40px] items-center justify-between rounded-[var(--radius-control)] border px-3 py-2 text-sm transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring ${
                    pathname === "/approvals"
                      ? "border-accent-sage/35 bg-surface-2 font-medium text-accent-sage"
                      : "border-transparent text-text-secondary hover:bg-surface-2 hover:text-text-primary"
                  }`}
                >
                  <span>Approvals</span>
                  <span className="rounded-[4px] border border-warning-border/40 bg-warning/10 px-1.5 py-0 font-mono text-[10px] text-warning tabular-nums">
                    {pendingApprovals.length} pending
                  </span>
                </Link>
              </div>

              <div className="space-y-1 border-t border-border-default pt-3">
                <div className="flex items-center justify-between px-2 pb-1">
                  <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata">
                    Account · Session Pending
                  </span>
                  <span className="font-mono text-[10px] text-text-metadata">
                    Auth not connected
                  </span>
                </div>
                {ACCOUNT_MENU_ITEMS.map((item) => (
                  <Link
                    key={item.id}
                    to={item.path}
                    aria-current={pathname === item.path ? "page" : undefined}
                    onClick={() => closeMobileNav(false)}
                    className="flex min-h-[40px] items-center rounded-[var(--radius-control)] px-3 py-2 text-sm text-text-secondary hover:bg-surface-2 hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring"
                  >
                    {item.label}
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
