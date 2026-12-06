import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { Outlet, useLocation } from "react-router";
import { getRegisteredFeatures } from "../app/featureRegistry";
import { useAuthRole } from "../app/roleContext";
import { AuthRouteGuard } from "../components/auth/AuthRouteGuard";
import { CommandPalette } from "../components/CommandPalette";
import {
  ExpandableSidebar,
  MobileSidebarDrawer,
} from "../components/shell/ExpandableSidebar";
import { WorkspaceHeader } from "../components/shell/WorkspaceHeader";
import { WorkspacePeriodSync } from "../components/shell/WorkspacePeriodSync";
import { useFocusTrapDialog } from "../hooks/useFocusTrapDialog";

/**
 * Primary authenticated workspace shell (`AppShell`) serving all auto-discovered
 * domain features and system routes (`Studio 2.0 Warm Chalk`).
 *
 * - Desktop (`lg:`+): Icon-first expandable left sidebar (collapsed 68px icon rail by
 *   default, expands smoothly on hover or explicit pin toggle to 256px)
 * - Mobile/Tablet (`< lg`): Off-canvas accessible focus-trapped drawer
 * - Sticky top header with organization identity, GSTIN, period selector, search, and CTA
 */
export function AppShell() {
  const { pathname } = useLocation();
  const { selectedOrganizationId, sessionEpoch } = useAuthRole();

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
    "--relay-topbar-height": "64px",
    "--relay-contextbar-height": "0px",
    "--relay-anchor-offset": "80px",
  } as CSSProperties;

  return (
    <AuthRouteGuard>
      <WorkspacePeriodSync />
      <div
        style={stickyMetricsStyle}
        className="flex min-h-screen w-full overflow-x-clip bg-canvas text-text-primary"
      >
        <ExpandableSidebar navItems={discovered.navItems} pathname={pathname} />

        <div className="flex min-w-0 flex-1 flex-col">
          <WorkspaceHeader
            isMobileDrawerOpen={isMobileDrawerOpen}
            onOpenMobileDrawer={() => setIsMobileDrawerOpen((prev) => !prev)}
            onOpenCommandPalette={() => setIsCommandPaletteOpen(true)}
            commandButtonRef={commandButtonRef}
          />

          <main className="min-w-0 flex-1 overflow-x-clip px-3 py-5 sm:px-6 lg:px-8 lg:py-6">
            <div className="mx-auto w-full max-w-[1440px] min-w-0">
              <Outlet key={`${selectedOrganizationId ?? "none"}:${sessionEpoch}`} />
            </div>
          </main>
        </div>

        <MobileSidebarDrawer
          isOpen={isMobileDrawerOpen}
          navItems={discovered.navItems}
          pathname={pathname}
          drawerRef={mobileDrawerRef}
          closeButtonRef={mobileDrawerCloseRef}
          onClose={closeMobileDrawer}
        />

        <CommandPalette
          isOpen={isCommandPaletteOpen}
          onClose={() => setIsCommandPaletteOpen(false)}
          restoreFocusRef={commandButtonRef}
        />
      </div>
    </AuthRouteGuard>
  );
}
