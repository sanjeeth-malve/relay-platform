import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { TabsBar } from "../../components/ui/FormPrimitives";
import { AppShell } from "../../layouts/AppShell";
import { setDevMockRole } from "../../lib/api";
import { resetMockStore } from "../../mocks/mockAdapter";

function renderShell(initialPath = "/app") {
  return render(
    <AppProviders>
      <MemoryRouter initialEntries={[initialPath]}>
        <Routes>
          <Route element={<AppShell />}>
            <Route path="/app" element={<div>Overview Panel</div>} />
            <Route path="/documents" element={<div>Documents Panel</div>} />
            <Route path="/tasks" element={<div>Tasks Panel</div>} />
            <Route path="/reviews" element={<div>Reviews Panel</div>} />
            <Route path="/admin" element={<div>Admin Panel</div>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </AppProviders>,
  );
}

describe("WP-1..WP-3 Icon-first expandable sidebar, tooltips, pinning, header & TabsBar", () => {
  beforeEach(() => {
    window.localStorage.removeItem("relay_sidebar_pinned");
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: { VITE_USE_MOCKS?: string; VITE_API_BASE_URL?: string };
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_USE_MOCKS: "true",
      VITE_API_BASE_URL: "http://localhost:8000",
    };
    setDevMockRole("client");
    resetMockStore();
  });

  afterEach(() => {
    vi.useRealTimers();
    window.localStorage.removeItem("relay_sidebar_pinned");
  });

  it("defaults to collapsed icon rail, shows tooltip on hover/focus, and marks active route", () => {
    renderShell("/documents");

    const sidebar = screen.getByLabelText("Primary sidebar");
    expect(sidebar).toHaveAttribute("data-sidebar-expanded", "false");
    expect(sidebar).toHaveAttribute("data-sidebar-pinned", "false");

    const docsLink = screen.getByRole("link", { name: "Documents" });
    expect(docsLink).toHaveAttribute("aria-current", "page");

    const dashboardLink = screen.getByRole("link", { name: "Dashboard" });
    expect(dashboardLink).not.toHaveAttribute("aria-current", "page");

    // Hover/focus on icon exposes accessible tooltip pill when collapsed
    fireEvent.focus(dashboardLink);
    expect(screen.getByRole("tooltip")).toHaveTextContent("Dashboard");
    fireEvent.blur(dashboardLink);
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  });

  it("expands on pointer hover after intent delay and collapses on leave or Escape", () => {
    vi.useFakeTimers();
    renderShell("/app");

    const sidebar = screen.getByLabelText("Primary sidebar");
    expect(sidebar).toHaveAttribute("data-sidebar-expanded", "false");
    expect(sidebar.className).toContain("lg:w-[68px]");

    fireEvent.mouseEnter(sidebar);
    act(() => {
      vi.advanceTimersByTime(100);
    });
    expect(sidebar).toHaveAttribute("data-sidebar-expanded", "true");
    expect(sidebar.className).toContain("lg:w-[256px]");
    expect(sidebar.className).not.toContain("lg:w-[68px]");
    expect(screen.getByText("Workspace")).toBeInTheDocument();
    expect(screen.getByText("Firm Services")).toBeInTheDocument();

    // Pressing Escape collapses unpinned hover expansion immediately
    fireEvent.keyDown(window, { key: "Escape" });
    expect(sidebar).toHaveAttribute("data-sidebar-expanded", "false");

    // Hover again then leave waits grace period before collapsing
    fireEvent.mouseEnter(sidebar);
    act(() => {
      vi.advanceTimersByTime(100);
    });
    expect(sidebar).toHaveAttribute("data-sidebar-expanded", "true");

    fireEvent.mouseLeave(sidebar);
    act(() => {
      vi.advanceTimersByTime(100);
    });
    expect(sidebar).toHaveAttribute("data-sidebar-expanded", "true");

    act(() => {
      vi.advanceTimersByTime(120);
    });
    expect(sidebar).toHaveAttribute("data-sidebar-expanded", "false");
  });

  it("pins open cleanly via toggle button, persists across remount, and suppresses tooltips while expanded", () => {
    const first = renderShell("/app");
    const pinBtn = screen.getByRole("button", { name: "Pin sidebar open" });
    fireEvent.click(pinBtn);

    const sidebar = screen.getByLabelText("Primary sidebar");
    expect(sidebar).toHaveAttribute("data-sidebar-pinned", "true");
    expect(sidebar).toHaveAttribute("data-sidebar-expanded", "true");
    expect(window.localStorage.getItem("relay_sidebar_pinned")).toBe("true");

    // Tooltips stay hidden while sidebar is expanded
    fireEvent.focus(screen.getByRole("link", { name: "Documents" }));
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    first.unmount();

    // Re-mounting restores pinned preference automatically
    renderShell("/app");
    const restoredSidebar = screen.getByLabelText("Primary sidebar");
    expect(restoredSidebar).toHaveAttribute("data-sidebar-pinned", "true");
    expect(restoredSidebar).toHaveAttribute("data-sidebar-expanded", "true");

    fireEvent.click(screen.getByRole("button", { name: "Collapse and unpin sidebar" }));
    expect(restoredSidebar).toHaveAttribute("data-sidebar-pinned", "false");
    expect(restoredSidebar).toHaveAttribute("data-sidebar-expanded", "false");
    expect(window.localStorage.getItem("relay_sidebar_pinned")).toBe("false");
  });

  it("enforces role visibility across client, reviewer, and admin and opens mobile drawer", () => {
    renderShell("/app");

    expect(screen.queryByRole("link", { name: /Review Queue/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Admin Ops/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "reviewer" }));
    expect(screen.getByRole("link", { name: /Review Queue/i })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Admin Ops/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "admin" }));
    expect(screen.getByRole("link", { name: /Admin Ops/i })).toBeInTheDocument();

    // Global header search & CTA intact
    expect(
      screen.getByRole("button", { name: /Open command search/i }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Upload Bills/i })).toHaveAttribute(
      "href",
      "/documents",
    );

    // Mobile drawer toggle opens dialog navigation
    fireEvent.click(
      screen.getByRole("button", { name: "Toggle workspace navigation menu" }),
    );
    expect(
      screen.getByRole("dialog", { name: "Workspace navigation" }),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Close workspace navigation menu" }),
    );
    expect(
      screen.queryByRole("dialog", { name: "Workspace navigation" }),
    ).not.toBeInTheDocument();
  });

  it("renders unified TabsBar with accessible tab state and badge counts", () => {
    const onChange = vi.fn();
    render(
      <TabsBar
        ariaLabel="Test tabs"
        tabs={[
          { id: "overview", label: "Overview" },
          { id: "gstr1", label: "GSTR-1", badgeCount: 2 },
        ]}
        activeTab="overview"
        onChange={onChange}
      />,
    );

    const overviewTab = screen.getByRole("tab", { name: "Overview" });
    const gstr1Tab = screen.getByRole("tab", { name: /GSTR-1/ });
    expect(overviewTab).toHaveAttribute("aria-selected", "true");
    expect(gstr1Tab).toHaveAttribute("aria-selected", "false");
    expect(gstr1Tab).toHaveTextContent("2");

    fireEvent.click(gstr1Tab);
    expect(onChange).toHaveBeenCalledWith("gstr1");
  });
});
