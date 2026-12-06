import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  getRegisteredFeatures,
  registerDiscoveredFeatureModules,
} from "../../app/featureRegistry";
import { AuthRoleProvider, useAuthRole } from "../../app/roleContext";
import { AuthRouteGuard } from "../../components/auth/AuthRouteGuard";
import { ExpandableSidebar } from "../../components/shell/ExpandableSidebar";
import { WorkspaceHeader } from "../../components/shell/WorkspaceHeader";
import { MotionPreferenceProvider } from "../../context/MotionPreferenceContext";
import { WorkspaceShellProvider } from "../../context/WorkspaceShellContext";
import {
  registerSupabaseClientForTests,
  resetSupabaseClientCacheForTests,
} from "../../services/supabaseAuth";
import type { ClientBusiness, OrganizationMembership } from "../../types/api";

const UID = "uuuuuuuu-uuuu-4uuu-8uuu-uuuuuuuuuuuu";

const CLIENT_ORG: ClientBusiness = {
  id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
  name: "Client Own Co",
  business_type: "trading",
  gstin: "27AABCC1111H1Z5",
  state_code: "27",
  filing_frequency: "monthly",
};

const REV_ORG_1: ClientBusiness = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Alpha Client LLP",
  business_type: "trading",
  gstin: "27AABCA1111H1Z5",
  state_code: "27",
  filing_frequency: "monthly",
};

const REV_ORG_2: ClientBusiness = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Beta Client Pvt Ltd",
  business_type: "manufacturing",
  gstin: "29AABCB2222H1Z2",
  state_code: "29",
  filing_frequency: "quarterly",
};

const CLIENT_MEM: OrganizationMembership = {
  id: "mc111111-1111-4111-8111-111111111111",
  user_id: UID,
  organization_id: CLIENT_ORG.id,
  role: "client",
  is_owner: true,
  status: "active",
  granted_by: null,
  permissions: null,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  revoked_at: null,
};

const REV_MEM_1: OrganizationMembership = {
  id: "mr111111-1111-4111-8111-111111111111",
  user_id: UID,
  organization_id: REV_ORG_1.id,
  role: "reviewer",
  is_owner: false,
  status: "active",
  granted_by: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  permissions: ["review.correct", "review.revalidate", "review.approve"],
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  revoked_at: null,
};

const REV_MEM_2: OrganizationMembership = {
  ...REV_MEM_1,
  id: "mr222222-2222-4222-8222-222222222222",
  organization_id: REV_ORG_2.id,
};

function setupSupabase() {
  (
    globalThis as unknown as { __RELAY_VITE_ENV__?: Record<string, unknown> }
  ).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "http://127.0.0.1:8000",
    VITE_SUPABASE_URL: "https://example.supabase.co",
    VITE_SUPABASE_ANON_KEY: "anon-test-key",
    VITE_USE_MOCKS: "false",
    VITE_AUTH_MODE: "prod",
    DEV: false,
  };
  const session = {
    access_token: "tok-p7",
    refresh_token: "ref-p7",
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    token_type: "bearer",
    user: {
      id: UID,
      email: "user@relay.in",
      email_confirmed_at: "2026-12-01T00:00:00Z",
      app_metadata: { provider: "email" },
      user_metadata: { full_name: "Relay User" },
      last_sign_in_at: "2026-12-05T00:00:00Z",
    },
  };
  registerSupabaseClientForTests({
    auth: {
      getSession: vi.fn().mockResolvedValue({ data: { session }, error: null }),
      onAuthStateChange: vi.fn().mockReturnValue({
        data: { subscription: { unsubscribe: vi.fn() } },
      }),
      signOut: vi.fn().mockResolvedValue({ error: null }),
    },
  } as never);
}

function registerNavFeatures() {
  registerDiscoveredFeatureModules({
    "./features/dashboard/routes.tsx": {
      featureNav: {
        id: "dashboard",
        label: "Dashboard",
        path: "/app",
        group: "workspace",
        order: 1,
        allowedRoles: ["client", "reviewer", "admin"],
      },
      featureRoutes: [{ path: "/app", element: <div>Client Home App</div> }],
    },
    "./features/team/routes.tsx": {
      featureNav: {
        id: "team",
        label: "Team & Access",
        path: "/team",
        group: "governance",
        order: 7,
        allowedRoles: ["client"],
      },
      featureRoutes: [{ path: "/team", element: <div>Client Team Page</div> }],
    },
    "./features/reviews/routes.tsx": {
      featureNav: {
        id: "reviews",
        label: "Review Queue",
        path: "/reviews",
        group: "governance",
        order: 4,
        allowedRoles: ["reviewer", "admin"],
      },
      featureRoutes: [{ path: "/reviews", element: <div>Reviewer Home Queue</div> }],
    },
  });
}

function ShellHarness() {
  const location = useLocation();
  const navigate = useNavigate();
  const { selectedOrganizationId, activeWorkspace, role } = useAuthRole();
  return (
    <div>
      <div data-testid="nav-state">
        {`${location.pathname}|${activeWorkspace}|${role}|${selectedOrganizationId ?? "none"}`}
      </div>
      <button type="button" onClick={() => navigate(-1)}>
        Browser Back
      </button>
      <Routes>
        <Route path="/invitations/accept" element={<div>Invitation Accept Public</div>} />
        <Route path="/auth/callback" element={<div>OAuth Callback Public</div>} />
        <Route
          path="*"
          element={
            <AuthRouteGuard>
              <WorkspaceShellProvider>
                <WorkspaceHeader
                  isMobileDrawerOpen={false}
                  onOpenMobileDrawer={() => {}}
                  onOpenCommandPalette={() => {}}
                  commandButtonRef={{ current: null }}
                />
                <ExpandableSidebar
                  navItems={getRegisteredFeatures().navItems}
                  pathname={location.pathname}
                />
                <Routes>
                  <Route path="/app" element={<div>Client Home App</div>} />
                  <Route path="/team" element={<div>Client Team Page</div>} />
                  <Route path="/reviews" element={<div>Reviewer Home Queue</div>} />
                </Routes>
              </WorkspaceShellProvider>
            </AuthRouteGuard>
          }
        />
      </Routes>
    </div>
  );
}

function renderHarness(initialEntry: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <AuthRoleProvider>
        <MotionPreferenceProvider>
          <MemoryRouter initialEntries={[initialEntry]}>
            <ShellHarness />
          </MemoryRouter>
        </MotionPreferenceProvider>
      </AuthRoleProvider>
    </QueryClientProvider>,
  );
}

describe("Phase 7 — Unified Navigation & Workspace Switching", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    setupSupabase();
    registerNavFeatures();
  });

  afterEach(() => {
    delete (globalThis as unknown as { __RELAY_VITE_ENV__?: Record<string, unknown> })
      .__RELAY_VITE_ENV__;
    resetSupabaseClientCacheForTests();
    vi.restoreAllMocks();
  });

  it("redirects dual-role switch from /reviews -> /app and /team -> /reviews, supports Browser Back recovery, and hides workspace-incompatible chrome", async () => {
    window.sessionStorage.setItem(`relay_selected_workspace:${UID}`, "review_work");
    window.sessionStorage.setItem(`relay_selected_org:${UID}`, REV_ORG_1.id);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: UID,
              organization_id: CLIENT_ORG.id,
              role: "client",
              is_active: true,
              email_verified: true,
              account_state: "dual_role",
              client: CLIENT_ORG,
              authorized_organizations: [CLIENT_ORG, REV_ORG_1],
              memberships: [CLIENT_MEM, REV_MEM_1],
              available_workspaces: ["my_business", "review_work"],
              is_owner: true,
              email: "dual@relay.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    renderHarness("/reviews");

    await waitFor(() => {
      expect(screen.getByText("Reviewer Home Queue")).toBeInTheDocument();
    });

    // In Review Work: Client-only Upload Bills & Team & Access are absent
    expect(screen.queryByRole("link", { name: "Upload Bills" })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /Team & Access/i }),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText("Active client organization")).toBeInTheDocument();

    // Switch to My Business from /reviews -> redirects to /app
    fireEvent.click(screen.getByRole("button", { name: "My Business" }));
    await waitFor(() => {
      expect(screen.getByText("Client Home App")).toBeInTheDocument();
      expect(screen.getByTestId("nav-state").textContent).toContain(
        "/app|my_business|client",
      );
    });

    // In My Business: Upload Bills & Team & Access appear; Review Queue & Org selector absent
    expect(screen.getByRole("link", { name: "Upload Bills" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Team & Access/i })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Review Queue/i })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Active client organization")).not.toBeInTheDocument();

    // Browser Back returns to /reviews -> Role Restricted with dual-role recovery CTA
    fireEvent.click(screen.getByRole("button", { name: "Browser Back" }));
    await waitFor(() => {
      expect(
        screen.getByText("You do not have access to this workspace area"),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: "Switch to Review Work" }));
    await waitFor(() => {
      expect(screen.getByText("Reviewer Home Queue")).toBeInTheDocument();
    });

    // Navigate to /team via direct switch test: switch to My Business, go to /team, switch to Review Work -> /reviews
    fireEvent.click(screen.getByRole("button", { name: "My Business" }));
    await waitFor(() => {
      expect(screen.getByText("Client Home App")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("link", { name: /Team & Access/i }));
    await waitFor(() => {
      expect(screen.getByText("Client Team Page")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: "Review Work" }));
    await waitFor(() => {
      expect(screen.getByText("Reviewer Home Queue")).toBeInTheDocument();
    });
  });

  it("shows organization picker when switching to Review Work with multiple Reviewer orgs and no prior selection, and restores persisted org on refresh", async () => {
    window.sessionStorage.setItem(`relay_selected_workspace:${UID}`, "my_business");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: UID,
              organization_id: CLIENT_ORG.id,
              role: "client",
              is_active: true,
              email_verified: true,
              account_state: "dual_role",
              client: CLIENT_ORG,
              authorized_organizations: [CLIENT_ORG, REV_ORG_1, REV_ORG_2],
              memberships: [CLIENT_MEM, REV_MEM_1, REV_MEM_2],
              available_workspaces: ["my_business", "review_work"],
              is_owner: true,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const firstRender = renderHarness("/app");
    await waitFor(() => {
      expect(screen.getByText("Client Home App")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Review Work" }));
    await waitFor(() => {
      expect(
        screen.getByText("Select a client organization to continue"),
      ).toBeInTheDocument();
    });

    // Pick Beta Client Pvt Ltd
    fireEvent.click(screen.getByRole("button", { name: /Beta Client Pvt Ltd/i }));
    await waitFor(() => {
      expect(screen.getByText("Client Home App")).toBeInTheDocument();
      expect(screen.getByTestId("nav-state").textContent).toContain(
        `review_work|reviewer|${REV_ORG_2.id}`,
      );
    });

    // Simulated refresh restores Review Work + REV_ORG_2
    firstRender.unmount();
    renderHarness("/reviews");
    await waitFor(() => {
      expect(screen.getByText("Reviewer Home Queue")).toBeInTheDocument();
      expect(screen.getByTestId("nav-state").textContent).toBe(
        `/reviews|review_work|reviewer|${REV_ORG_2.id}`,
      );
    });
  });

  it("blocks single-role Client from switching to Review Work and hides recovery CTA on /reviews", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: UID,
              organization_id: CLIENT_ORG.id,
              role: "client",
              is_active: true,
              email_verified: true,
              account_state: "active_client",
              client: CLIENT_ORG,
              authorized_organizations: [CLIENT_ORG],
              memberships: [CLIENT_MEM],
              available_workspaces: ["my_business"],
              is_owner: true,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    renderHarness("/reviews");
    await waitFor(() => {
      expect(
        screen.getByText("You do not have access to this workspace area"),
      ).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Switch to Review Work/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("group", { name: "Workspace switcher" }),
    ).not.toBeInTheDocument();
  });

  it("blocks single-role Reviewer from switching to My Business and hides recovery CTA on /team", async () => {
    window.sessionStorage.setItem(`relay_selected_org:${UID}`, REV_ORG_1.id);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: UID,
              organization_id: REV_ORG_1.id,
              role: "reviewer",
              is_active: true,
              email_verified: true,
              account_state: "active_reviewer",
              client: REV_ORG_1,
              authorized_organizations: [REV_ORG_1],
              memberships: [REV_MEM_1],
              available_workspaces: ["review_work"],
              is_owner: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    renderHarness("/team");
    await waitFor(() => {
      expect(
        screen.getByText("You do not have access to this workspace area"),
      ).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Switch to My Business/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("group", { name: "Workspace switcher" }),
    ).not.toBeInTheDocument();
  });

  it("keeps /invitations/accept and /auth/callback public without workspace redirects", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 401 })),
    );
    const first = renderHarness("/invitations/accept");
    expect(screen.getByText("Invitation Accept Public")).toBeInTheDocument();
    first.unmount();

    renderHarness("/auth/callback");
    expect(screen.getByText("OAuth Callback Public")).toBeInTheDocument();
  });
});
