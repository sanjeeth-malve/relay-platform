import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink } from "react-router";
import {
  isFeatureNavVisibleForRole,
  type FeatureNavEntry,
  type FeatureNavGroup,
} from "../../app/featureRegistry";
import { useAuthRole } from "../../app/roleContext";
import { useMotionPreference } from "../../context/MotionPreferenceContext";
import { isMockModeEnabled } from "../../lib/api";
import { ALL_USER_ROLES } from "../../types/api";
import { RelayMark } from "../RelayMark";
import { StatusBadge } from "../StatusBadge";
import {
  CloseIcon,
  FeatureNavIcon,
  ProfileIcon,
  SettingsIcon,
  SidebarPinIcon,
} from "../ui/WorkspaceIcons";

const SIDEBAR_PIN_STORAGE_KEY = "relay_sidebar_pinned";

const GROUP_LABELS: Record<FeatureNavGroup, string> = {
  workspace: "Workspace",
  governance: "Human Review",
  services: "Firm Services",
};

const GROUP_ORDER: readonly FeatureNavGroup[] = ["workspace", "governance", "services"];

function navItemActive(itemPath: string, pathname: string): boolean {
  if (itemPath === "/app") {
    return pathname === "/app";
  }
  return pathname === itemPath || pathname.startsWith(`${itemPath}/`);
}

function readInitialPinnedState(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem(SIDEBAR_PIN_STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

interface TooltipState {
  label: string;
  badgeText?: string;
  top: number;
  left: number;
}

export interface ExpandableSidebarProps {
  navItems: readonly FeatureNavEntry[];
  pathname: string;
}

/**
 * Icon-first expandable desktop workspace sidebar (Studio 2.0 Warm Chalk rail).
 * Defaults to a compact 68px vertical icon rail and expands smoothly in-flow
 * to 256px on hover or click-to-pin, shifting the main workspace cleanly right
 * so header identity, titles, cards, and banners are never covered.
 */
export function ExpandableSidebar({ navItems, pathname }: ExpandableSidebarProps) {
  const {
    role,
    user,
    authStatus,
    selectedOrganization,
    isDevOrMockMode,
    switchDevRole,
    requestLogout,
  } = useAuthRole();
  const { reducedMotion } = useMotionPreference();
  const isMock = isMockModeEnabled();

  const [isPinned, setIsPinned] = useState<boolean>(readInitialPinnedState);
  const [hoverExpanded, setHoverExpanded] = useState(false);
  const [tooltip, setTooltip] = useState<TooltipState | null>(null);

  const asideRef = useRef<HTMLElement>(null);
  const enterTimerRef = useRef<number | null>(null);
  const leaveTimerRef = useRef<number | null>(null);

  const isExpanded = isPinned || hoverExpanded;

  const grouped = useMemo(() => {
    const visible = navItems.filter((item) => isFeatureNavVisibleForRole(item, role));
    return GROUP_ORDER.map((group) => ({
      group,
      label: GROUP_LABELS[group],
      items: visible.filter((item) => item.group === group),
    })).filter((section) => section.items.length > 0);
  }, [navItems, role]);

  const clearTimers = useCallback(() => {
    if (enterTimerRef.current !== null) {
      window.clearTimeout(enterTimerRef.current);
      enterTimerRef.current = null;
    }
    if (leaveTimerRef.current !== null) {
      window.clearTimeout(leaveTimerRef.current);
      leaveTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => clearTimers(), [clearTimers]);

  const handleTogglePin = useCallback(() => {
    clearTimers();
    setTooltip(null);
    setIsPinned((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(SIDEBAR_PIN_STORAGE_KEY, String(next));
      } catch {
        // Ignore storage write errors in restricted browsing contexts.
      }
      if (!next) {
        setHoverExpanded(false);
      }
      return next;
    });
  }, [clearTimers]);

  const handleMouseEnter = useCallback(() => {
    if (isPinned) return;
    if (leaveTimerRef.current !== null) {
      window.clearTimeout(leaveTimerRef.current);
      leaveTimerRef.current = null;
    }
    if (hoverExpanded) return;
    enterTimerRef.current = window.setTimeout(
      () => {
        setTooltip(null);
        setHoverExpanded(true);
      },
      reducedMotion ? 0 : 75,
    );
  }, [hoverExpanded, isPinned, reducedMotion]);

  const handleMouseLeave = useCallback(() => {
    if (enterTimerRef.current !== null) {
      window.clearTimeout(enterTimerRef.current);
      enterTimerRef.current = null;
    }
    setTooltip(null);
    if (isPinned) return;
    leaveTimerRef.current = window.setTimeout(
      () => {
        setHoverExpanded(false);
      },
      reducedMotion ? 0 : 180,
    );
  }, [isPinned, reducedMotion]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && hoverExpanded && !isPinned) {
        setHoverExpanded(false);
        setTooltip(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [hoverExpanded, isPinned]);

  const showItemTooltip = useCallback(
    (target: HTMLElement, label: string, badgeText?: string) => {
      if (isExpanded) {
        setTooltip(null);
        return;
      }
      const rect = target.getBoundingClientRect();
      setTooltip({
        label,
        badgeText,
        top: rect.top + rect.height / 2,
        left: rect.right + 10,
      });
    },
    [isExpanded],
  );

  const hideItemTooltip = useCallback(() => {
    setTooltip(null);
  }, []);

  const widthTransitionClass = reducedMotion
    ? ""
    : "transition-[width] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none";

  return (
    <aside
      ref={asideRef}
      aria-label="Primary sidebar"
      data-sidebar-expanded={isExpanded ? "true" : "false"}
      data-sidebar-pinned={isPinned ? "true" : "false"}
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
      className={`hidden lg:sticky lg:top-0 lg:z-30 lg:block lg:h-screen lg:shrink-0 ${widthTransitionClass} ${
        isExpanded ? "lg:w-[256px]" : "lg:w-[68px]"
      }`}
    >
      <div className="flex h-full w-full flex-col overflow-hidden border-r border-border-default bg-surface-1 shadow-[var(--shadow-control)]">
        {/* Top Brand Row & Pin / Expand Control */}
        <div
          className={`flex shrink-0 border-b border-border-default ${
            isExpanded
              ? "h-16 items-center justify-between gap-2 px-3.5"
              : "flex-col items-center gap-2 py-3"
          }`}
        >
          <Link
            to="/app"
            aria-label="RELAY Overview"
            onMouseEnter={(e) => showItemTooltip(e.currentTarget, "RELAY Overview")}
            onMouseLeave={hideItemTooltip}
            onFocus={(e) => showItemTooltip(e.currentTarget, "RELAY Overview")}
            onBlur={hideItemTooltip}
            className="inline-flex min-w-0 items-center gap-2 rounded-[var(--radius-control)] p-1 text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            <RelayMark showWordmark={isExpanded} />
          </Link>

          <button
            type="button"
            onClick={handleTogglePin}
            onMouseEnter={(e) =>
              showItemTooltip(
                e.currentTarget,
                isPinned ? "Collapse sidebar" : "Pin sidebar open",
              )
            }
            onMouseLeave={hideItemTooltip}
            onFocus={(e) =>
              showItemTooltip(
                e.currentTarget,
                isPinned ? "Collapse sidebar" : "Pin sidebar open",
              )
            }
            onBlur={hideItemTooltip}
            aria-label={isPinned ? "Collapse and unpin sidebar" : "Pin sidebar open"}
            aria-expanded={isExpanded}
            aria-pressed={isPinned}
            title={isPinned ? "Collapse sidebar" : "Pin sidebar open"}
            className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[var(--radius-control)] border text-text-secondary transition-colors hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none ${
              isPinned
                ? "border-brand-forest/35 bg-brand-forest/10 text-brand-forest"
                : "border-transparent bg-transparent"
            }`}
          >
            <SidebarPinIcon pinned={isPinned} size={16} />
          </button>
        </div>

        {/* Scrollable Navigation Groups */}
        <nav
          aria-label="Workspace sidebar navigation"
          className="relay-subtle-scroll flex-1 overflow-y-auto px-2.5 py-3"
        >
          <div className="space-y-4">
            {grouped.map((section, groupIndex) => (
              <div key={section.group} className="space-y-1">
                {isExpanded ? (
                  <div className="px-2.5 pb-1 font-mono text-[10px] font-semibold uppercase tracking-[0.08em] text-text-metadata whitespace-nowrap">
                    {section.label}
                  </div>
                ) : (
                  groupIndex > 0 && (
                    <div
                      aria-hidden="true"
                      className="mx-2 my-1.5 h-px bg-border-subtle"
                    />
                  )
                )}

                <ul className="space-y-0.5">
                  {section.items.map((item) => {
                    const isActive = navItemActive(item.path, pathname);
                    const isReviews = item.id === "reviews";

                    return (
                      <li key={item.id}>
                        <NavLink
                          to={item.path}
                          aria-label={item.label}
                          aria-current={isActive ? "page" : undefined}
                          onClick={() => {
                            setTooltip(null);
                            if (!isPinned) setHoverExpanded(false);
                          }}
                          onMouseEnter={(e) =>
                            showItemTooltip(
                              e.currentTarget,
                              item.label,
                              isReviews ? "HITL" : undefined,
                            )
                          }
                          onMouseLeave={hideItemTooltip}
                          onFocus={(e) =>
                            showItemTooltip(
                              e.currentTarget,
                              item.label,
                              isReviews ? "HITL" : undefined,
                            )
                          }
                          onBlur={hideItemTooltip}
                          className={`group relative flex h-10 items-center rounded-[var(--radius-control)] border text-[13px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring motion-reduce:transition-none ${
                            isExpanded ? "gap-3 px-2.5" : "justify-center px-0"
                          } ${
                            isActive
                              ? "border-brand-forest bg-brand-forest font-medium text-on-deep shadow-[var(--shadow-control)]"
                              : "border-transparent text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                          }`}
                        >
                          <span className="relative inline-flex shrink-0 items-center justify-center">
                            <FeatureNavIcon id={item.id} size={18} />
                            {!isExpanded && isReviews && (
                              <span
                                aria-hidden="true"
                                className="absolute -top-0.5 -right-1 h-2 w-2 rounded-full bg-warning-border ring-2 ring-surface-1"
                              />
                            )}
                          </span>

                          <span
                            className={isExpanded ? "min-w-0 flex-1 truncate" : "sr-only"}
                          >
                            {item.label}
                          </span>

                          {isExpanded && isReviews && (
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
          </div>
        </nav>

        {/* Bottom Footer: Role Switcher, Session & Quick Links */}
        <div className="shrink-0 space-y-2.5 border-t border-border-default bg-surface-1/90 px-2.5 py-3">
          {isDevOrMockMode && (
            <div
              aria-label="Dev mode role switcher"
              className={
                isExpanded
                  ? "rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-2.5"
                  : "flex flex-col items-center gap-1"
              }
            >
              {isExpanded && (
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.06em] text-text-metadata">
                    Dev Role Switcher
                  </span>
                  <span className="font-mono text-[10px] text-brand-forest">{role}</span>
                </div>
              )}

              <div
                role="group"
                aria-label="Active workspace role"
                className={
                  isExpanded
                    ? "grid grid-cols-3 gap-1"
                    : "flex w-full flex-col gap-1 rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-0.5"
                }
              >
                {ALL_USER_ROLES.map((option) => {
                  const selected = role === option;
                  return (
                    <button
                      key={option}
                      type="button"
                      aria-label={option}
                      aria-pressed={selected}
                      onClick={() => switchDevRole(option)}
                      onMouseEnter={(e) =>
                        showItemTooltip(e.currentTarget, `Role: ${option}`)
                      }
                      onMouseLeave={hideItemTooltip}
                      onFocus={(e) => showItemTooltip(e.currentTarget, `Role: ${option}`)}
                      onBlur={hideItemTooltip}
                      className={`flex items-center justify-center rounded-[var(--radius-badge)] border font-mono text-[11px] capitalize transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none ${
                        isExpanded ? "min-h-[30px] px-1.5" : "h-6 w-full text-[10.5px]"
                      } ${
                        selected
                          ? "border-brand-forest bg-brand-forest text-on-deep"
                          : "border-border-default bg-surface-1 text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                      }`}
                    >
                      {isExpanded ? option : option.slice(0, 1).toUpperCase()}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {isExpanded && (
            <div className="flex items-center justify-between gap-2 px-1">
              <div className="min-w-0">
                <div className="truncate text-xs font-medium text-text-primary">
                  {user?.display_name ??
                    user?.email ??
                    selectedOrganization?.name ??
                    user?.client?.name ??
                    (isDevOrMockMode ? "Dev Mode Session" : "Sign-in required")}
                </div>
                <div className="truncate font-mono text-[10px] uppercase tracking-[0.06em] text-text-metadata">
                  {role}
                </div>
              </div>
              <StatusBadge
                tone={isMock ? "info" : "success"}
                label={isMock ? "Mock" : "Live"}
                showDot
              />
            </div>
          )}

          <div
            className={
              isExpanded ? "grid grid-cols-2 gap-1.5" : "flex flex-col items-center gap-1"
            }
          >
            <Link
              to="/profile"
              aria-label="Profile"
              onMouseEnter={(e) => showItemTooltip(e.currentTarget, "Profile")}
              onMouseLeave={hideItemTooltip}
              onFocus={(e) => showItemTooltip(e.currentTarget, "Profile")}
              onBlur={hideItemTooltip}
              className={`flex h-9 items-center rounded-[var(--radius-control)] border text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none ${
                isExpanded ? "justify-center gap-1.5 px-2" : "w-10 justify-center"
              } ${
                pathname === "/profile"
                  ? "border-brand-forest/30 bg-brand-forest/10 text-brand-forest"
                  : "border-border-default bg-surface-elevated text-text-secondary hover:bg-surface-hover hover:text-text-primary"
              }`}
            >
              <ProfileIcon size={15} />
              <span className={isExpanded ? "" : "sr-only"}>Profile</span>
            </Link>

            <Link
              to="/settings"
              aria-label="Settings"
              onMouseEnter={(e) => showItemTooltip(e.currentTarget, "Settings")}
              onMouseLeave={hideItemTooltip}
              onFocus={(e) => showItemTooltip(e.currentTarget, "Settings")}
              onBlur={hideItemTooltip}
              className={`flex h-9 items-center rounded-[var(--radius-control)] border text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none ${
                isExpanded ? "justify-center gap-1.5 px-2" : "w-10 justify-center"
              } ${
                pathname === "/settings"
                  ? "border-brand-forest/30 bg-brand-forest/10 text-brand-forest"
                  : "border-border-default bg-surface-elevated text-text-secondary hover:bg-surface-hover hover:text-text-primary"
              }`}
            >
              <SettingsIcon size={15} />
              <span className={isExpanded ? "" : "sr-only"}>Settings</span>
            </Link>
          </div>

          {authStatus === "authenticated" && (
            <button
              type="button"
              onClick={requestLogout}
              aria-label="Sign out"
              onMouseEnter={(e) => showItemTooltip(e.currentTarget, "Sign out")}
              onMouseLeave={hideItemTooltip}
              onFocus={(e) => showItemTooltip(e.currentTarget, "Sign out")}
              onBlur={hideItemTooltip}
              className={`flex h-9 w-full items-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-xs font-medium text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none ${
                isExpanded ? "justify-center px-2" : "justify-center"
              }`}
            >
              <span className={isExpanded ? "" : "text-[11px]"}>
                {isExpanded ? "Sign out" : "Exit"}
              </span>
            </button>
          )}
        </div>
      </div>

      {/* Collapsed Rail Floating Tooltip */}
      {!isExpanded && tooltip && (
        <div
          role="tooltip"
          style={{ top: `${tooltip.top}px`, left: `${tooltip.left}px` }}
          className="pointer-events-none fixed z-50 flex -translate-y-1/2 items-center gap-2 rounded-[var(--radius-control)] border border-border-default bg-brand-forest px-2.5 py-1.5 text-xs font-medium text-on-deep shadow-[0_8px_20px_rgba(27,46,41,0.22)] whitespace-nowrap"
        >
          <span>{tooltip.label}</span>
          {tooltip.badgeText && (
            <span className="rounded-[var(--radius-badge)] bg-on-deep/20 px-1.5 py-0.5 font-mono text-[10px] leading-none tabular-nums">
              {tooltip.badgeText}
            </span>
          )}
        </div>
      )}
    </aside>
  );
}

export interface MobileSidebarDrawerProps {
  isOpen: boolean;
  navItems: readonly FeatureNavEntry[];
  pathname: string;
  drawerRef: React.RefObject<HTMLElement | null>;
  closeButtonRef: React.RefObject<HTMLButtonElement | null>;
  onClose: (restoreFocus?: boolean) => void;
}

/**
 * Full-label touch-friendly mobile navigation drawer with matching icons,
 * group headings, role switcher, and focus-trap close control.
 */
export function MobileSidebarDrawer({
  isOpen,
  navItems,
  pathname,
  drawerRef,
  closeButtonRef,
  onClose,
}: MobileSidebarDrawerProps) {
  const {
    role,
    user,
    authStatus,
    selectedOrganization,
    isDevOrMockMode,
    switchDevRole,
    requestLogout,
  } = useAuthRole();
  const isMock = isMockModeEnabled();

  const grouped = useMemo(() => {
    const visible = navItems.filter((item) => isFeatureNavVisibleForRole(item, role));
    return GROUP_ORDER.map((group) => ({
      group,
      label: GROUP_LABELS[group],
      items: visible.filter((item) => item.group === group),
    })).filter((section) => section.items.length > 0);
  }, [navItems, role]);

  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 z-50 flex lg:hidden">
      <button
        type="button"
        aria-label="Close workspace navigation overlay"
        onClick={() => onClose(true)}
        className="fixed inset-0 bg-scrim backdrop-blur-[1px]"
      />
      <aside
        ref={drawerRef}
        id="mobile-sidebar-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="Workspace navigation"
        className="relative z-10 flex h-full w-[280px] max-w-[85vw] flex-col border-r border-border-default bg-surface-1 shadow-[var(--shadow-overlay)]"
      >
        <div className="flex items-center justify-between border-b border-border-default px-4 py-3">
          <Link
            to="/app"
            aria-label="RELAY Overview"
            onClick={() => onClose(false)}
            className="inline-flex items-center gap-2 rounded-[var(--radius-control)] py-1 text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            <RelayMark />
          </Link>
          <button
            ref={closeButtonRef}
            type="button"
            aria-label="Close workspace navigation menu"
            onClick={() => onClose(true)}
            className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-text-primary hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            <CloseIcon size={15} />
          </button>
        </div>

        <div className="relay-subtle-scroll flex flex-1 flex-col justify-between gap-4 overflow-y-auto px-3 py-4">
          <nav aria-label="Mobile workspace sidebar navigation" className="space-y-4">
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
                          onClick={() => onClose(false)}
                          aria-current={isActive ? "page" : undefined}
                          className={`flex min-h-[38px] items-center justify-between gap-2.5 rounded-[var(--radius-control)] px-2.5 py-1.5 text-[13px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring ${
                            isActive
                              ? "bg-brand-forest font-medium text-on-deep shadow-[var(--shadow-control)]"
                              : "text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                          }`}
                        >
                          <span className="flex min-w-0 items-center gap-2.5">
                            <FeatureNavIcon id={item.id} size={17} />
                            <span className="truncate">{item.label}</span>
                          </span>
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

          <div className="space-y-3 border-t border-border-default pt-3">
            {isDevOrMockMode && (
              <div
                aria-label="Mobile dev role switcher"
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
                  aria-label="Mobile active workspace role"
                  className="mt-2 grid grid-cols-3 gap-1.5"
                >
                  {ALL_USER_ROLES.map((option) => {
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

            <div className="flex items-center justify-between gap-2 px-1">
              <div className="min-w-0">
                <div className="truncate text-xs font-medium text-text-primary">
                  {user?.display_name ??
                    user?.email ??
                    selectedOrganization?.name ??
                    user?.client?.name ??
                    (isDevOrMockMode ? "Dev Mode Session" : "Sign-in required")}
                </div>
                <div className="truncate font-mono text-[10px] uppercase tracking-[0.06em] text-text-metadata">
                  {role}
                </div>
              </div>
              <StatusBadge
                tone={isMock ? "info" : "success"}
                label={isMock ? "Mock" : "Live"}
                showDot
              />
            </div>

            <div className="grid grid-cols-2 gap-1.5">
              <Link
                to="/profile"
                onClick={() => onClose(false)}
                className="flex h-9 items-center justify-center gap-1.5 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-xs font-medium text-text-secondary hover:bg-surface-hover hover:text-text-primary"
              >
                <ProfileIcon size={14} />
                <span>Profile</span>
              </Link>
              <Link
                to="/settings"
                onClick={() => onClose(false)}
                className="flex h-9 items-center justify-center gap-1.5 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-xs font-medium text-text-secondary hover:bg-surface-hover hover:text-text-primary"
              >
                <SettingsIcon size={14} />
                <span>Settings</span>
              </Link>
            </div>

            {authStatus === "authenticated" && (
              <button
                type="button"
                onClick={() => {
                  onClose(false);
                  requestLogout();
                }}
                className="flex h-9 w-full items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-xs font-medium text-text-secondary hover:bg-surface-hover hover:text-text-primary"
              >
                Sign out
              </button>
            )}
          </div>
        </div>
      </aside>
    </div>
  );
}
