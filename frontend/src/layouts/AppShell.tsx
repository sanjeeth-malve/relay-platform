import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { Outlet, useLocation } from "react-router";
import { CommandPalette } from "../components/CommandPalette";
import { ContextualBar } from "../components/ContextualBar";
import { Topbar } from "../components/Topbar";
import { WorkspaceShellProvider } from "../context/WorkspaceShellContext";

export function AppShell() {
  const { pathname } = useLocation();
  const [isCommandPaletteOpen, setIsCommandPaletteOpen] = useState(false);
  const commandButtonRef = useRef<HTMLButtonElement>(null);
  const topbarRef = useRef<HTMLElement>(null);
  const contextBarRef = useRef<HTMLElement>(null);

  const [topbarHeight, setTopbarHeight] = useState(57);
  const [contextBarHeight, setContextBarHeight] = useState(45);

  useLayoutEffect(() => {
    const measureNavHeights = () => {
      if (topbarRef.current) {
        const nextTop = Math.round(
          topbarRef.current.getBoundingClientRect().height,
        );
        if (nextTop > 0) setTopbarHeight(nextTop);
      }
      if (contextBarRef.current) {
        const nextContext = Math.round(
          contextBarRef.current.getBoundingClientRect().height,
        );
        setContextBarHeight(nextContext);
      } else {
        setContextBarHeight(0);
      }
    };

    measureNavHeights();

    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measureNavHeights);
      return () => window.removeEventListener("resize", measureNavHeights);
    }

    const observer = new ResizeObserver(measureNavHeights);
    if (topbarRef.current) observer.observe(topbarRef.current);
    if (contextBarRef.current) observer.observe(contextBarRef.current);

    return () => observer.disconnect();
  }, [pathname]);

  useEffect(() => {
    const handleGlobalKeyDown = (event: KeyboardEvent) => {
      if (
        (event.ctrlKey || event.metaKey) &&
        !event.altKey &&
        event.key.toLowerCase() === "k"
      ) {
        event.preventDefault();
        setIsCommandPaletteOpen((prev) => !prev);
      }
    };

    window.addEventListener("keydown", handleGlobalKeyDown);
    return () => window.removeEventListener("keydown", handleGlobalKeyDown);
  }, []);

  const isFixedSplitRoute =
    pathname === "/approvals" || pathname === "/reviews";
  const stickyMetricsStyle = {
    "--relay-topbar-height": `${topbarHeight}px`,
    "--relay-contextbar-height": `${contextBarHeight}px`,
    "--relay-anchor-offset": `${topbarHeight + contextBarHeight + 16}px`,
  } as CSSProperties;

  return (
    <WorkspaceShellProvider>
      <div
        style={stickyMetricsStyle}
        className={`flex min-h-screen w-full flex-col overflow-x-clip bg-canvas text-text-primary ${
          isFixedSplitRoute ? "lg:h-screen lg:overflow-hidden" : ""
        }`}
      >
        <Topbar
          headerRef={topbarRef}
          onOpenCommandPalette={() => setIsCommandPaletteOpen(true)}
          commandButtonRef={commandButtonRef}
        />

        <ContextualBar
          navRef={contextBarRef}
          stickyTopOffsetPx={topbarHeight}
          anchorOffsetPx={topbarHeight + contextBarHeight + 16}
        />

        <main
          className={`min-w-0 flex-1 overflow-x-clip px-4 py-5 sm:px-6 lg:px-8 lg:py-6 ${
            isFixedSplitRoute ? "min-h-0 lg:overflow-y-auto" : ""
          }`}
        >
          <Outlet />
        </main>

        <CommandPalette
          isOpen={isCommandPaletteOpen}
          onClose={() => setIsCommandPaletteOpen(false)}
          restoreFocusRef={commandButtonRef}
        />
      </div>
    </WorkspaceShellProvider>
  );
}
