import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider, useAuthRole } from "../../app/roleContext";
import { CommandPalette } from "../../components/CommandPalette";
import { AuthRouteGuard } from "../../components/auth/AuthRouteGuard";
import { InvoicesAndExpensesTab } from "../bookkeeping/tabs/InvoicesAndExpensesTab";
import { JournalsAndReportsTab } from "../bookkeeping/tabs/JournalsAndReportsTab";
import { ReportsTab } from "../bookkeeping/tabs/ReportsTab";
import { TaxFilingWorkspacePage } from "../tax/TaxFilingWorkspacePage";
import { MotionPreferenceProvider } from "../../context/MotionPreferenceContext";
import { WorkspaceShellProvider } from "../../context/WorkspaceShellContext";
import { registerUnauthorizedHandler } from "../../lib/api";
import { subscribeToTaskEvents } from "../../lib/api/sse";
import { LoginPage } from "../../pages/LoginPage";
import { OAuthCallbackPage } from "../../pages/OAuthCallbackPage";
import {
  registerSupabaseClientForTests,
  resetSupabaseClientCacheForTests,
} from "../../services/supabaseAuth";
import type { ClientBusiness, OrganizationMembership } from "../../types/api";
import { getPeriodDateBounds } from "../../utils/periodUtils";

const ORG_A: ClientBusiness = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Alpha Traders Pvt Ltd",
  business_type: "trading",
  gstin: "27AABCA1111H1Z5",
  state_code: "27",
  filing_frequency: "monthly",
};

function setProdEnv() {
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
}

function makeProdSession(userId: string, email: string) {
  return {
    access_token: "tok-test",
    refresh_token: "ref-test",
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    token_type: "bearer",
    user: {
      id: userId,
      email,
      app_metadata: { provider: "email" },
      user_metadata: { full_name: "Test User" },
      last_sign_in_at: "2026-12-05T00:00:00Z",
    },
  };
}

function registerUnverifiedSupabaseClient(userId: string, email: string) {
  const resendSpy = vi.fn().mockResolvedValue({ error: null });
  const signOutSpy = vi.fn().mockResolvedValue({ error: null });
  const session = makeProdSession(userId, email);
  registerSupabaseClientForTests({
    auth: {
      getSession: vi.fn().mockResolvedValue({ data: { session }, error: null }),
      onAuthStateChange: vi.fn().mockReturnValue({
        data: { subscription: { unsubscribe: vi.fn() } },
      }),
      resend: resendSpy,
      signOut: signOutSpy,
    },
  } as never);
  return { resendSpy, signOutSpy };
}

function makeQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

afterEach(() => {
  delete (globalThis as unknown as { __RELAY_VITE_ENV__?: Record<string, unknown> })
    .__RELAY_VITE_ENV__;
  resetSupabaseClientCacheForTests();
  window.sessionStorage.clear();
  vi.restoreAllMocks();
});

// ---------------------------------------------------------------------------
// M5: Email verification required UX on OAuthCallbackPage & LoginPage
// ---------------------------------------------------------------------------

describe("M5 — Email verification required UX never spins forever", () => {
  it("OAuthCallbackPage renders actionable resend, refresh, and sign-out controls", async () => {
    setProdEnv();
    const uid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
    const { resendSpy, signOutSpy } = registerUnverifiedSupabaseClient(
      uid,
      "verifyme@alpha.in",
    );

    const authMeSpy = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/v1/auth/me")) {
          authMeSpy();
          return new Response(
            JSON.stringify({
              error_code: "PROFILE_INCOMPLETE",
              message: "Profile is not provisioned yet.",
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/onboarding/status")) {
          return new Response(
            JSON.stringify({
              lifecycle_state: "authenticated_unregistered",
              role: "client",
              can_register: false,
              can_accept_invitation: false,
              email_verified: false,
              email: "verifyme@alpha.in",
              message: "Verify your email address before continuing onboarding.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(
      <QueryClientProvider client={makeQueryClient()}>
        <MotionPreferenceProvider>
          <AuthRoleProvider>
            <MemoryRouter initialEntries={["/auth/callback"]}>
              <Routes>
                <Route path="/auth/callback" element={<OAuthCallbackPage />} />
                <Route path="/login" element={<div>Login Screen</div>} />
              </Routes>
            </MemoryRouter>
          </AuthRoleProvider>
        </MotionPreferenceProvider>
      </QueryClientProvider>,
    );

    await screen.findByRole("heading", { name: /Verify your email address/i });
    expect(screen.queryByText(/Completing sign-in/i)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Resend verification email/i }));
    await waitFor(() => expect(resendSpy).toHaveBeenCalledTimes(1));
    expect(resendSpy.mock.calls[0]?.[0]).toMatchObject({
      type: "signup",
      email: "verifyme@alpha.in",
    });

    const callsBefore = authMeSpy.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: /I have verified/i }));
    await waitFor(() => expect(authMeSpy.mock.calls.length).toBeGreaterThan(callsBefore));

    fireEvent.click(screen.getByRole("button", { name: /Sign out/i }));
    const confirmDialogButtons = await screen.findAllByRole("button", {
      name: /^Sign out$/i,
    });
    fireEvent.click(confirmDialogButtons[confirmDialogButtons.length - 1]);
    await waitFor(() => expect(signOutSpy).toHaveBeenCalled());
  });

  it("LoginPage shows verification recovery actions when already signed in unverified", async () => {
    setProdEnv();
    const uid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";
    const { resendSpy } = registerUnverifiedSupabaseClient(uid, "pending@alpha.in");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({ error_code: "PROFILE_INCOMPLETE", message: "Incomplete" }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/onboarding/status")) {
          return new Response(
            JSON.stringify({
              lifecycle_state: "authenticated_unregistered",
              role: "client",
              can_register: false,
              can_accept_invitation: false,
              email_verified: false,
              email: "pending@alpha.in",
              message: "Verify your email before onboarding.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(
      <QueryClientProvider client={makeQueryClient()}>
        <MotionPreferenceProvider>
          <AuthRoleProvider>
            <MemoryRouter initialEntries={["/login"]}>
              <Routes>
                <Route path="/login" element={<LoginPage />} />
              </Routes>
            </MemoryRouter>
          </AuthRoleProvider>
        </MotionPreferenceProvider>
      </QueryClientProvider>,
    );

    await screen.findByRole("button", { name: /Refresh verification status/i });
    const resendBtn = screen.getByRole("button", { name: /Resend verification/i });
    fireEvent.click(resendBtn);
    await waitFor(() => expect(resendSpy).toHaveBeenCalledTimes(1));
  });
});

// ---------------------------------------------------------------------------
// M6: reviewerPermissions fails closed when activeMembership missing/non-active
// ---------------------------------------------------------------------------

function PermissionsProbe() {
  const { authStatus, reviewerPermissions } = useAuthRole();
  return (
    <div>
      <span data-testid="auth-status">{authStatus}</span>
      <span data-testid="perms">{JSON.stringify(reviewerPermissions)}</span>
    </div>
  );
}

describe("M6 — reviewerPermissions fail-closed derivation", () => {
  async function renderWithMembership(
    membership: OrganizationMembership | null,
    expectedAuthStatus: string = "authenticated",
  ) {
    setProdEnv();
    const uid = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
    const session = makeProdSession(uid, "rev@firm.in");
    registerSupabaseClientForTests({
      auth: {
        getSession: vi.fn().mockResolvedValue({ data: { session }, error: null }),
        onAuthStateChange: vi.fn().mockReturnValue({
          data: { subscription: { unsubscribe: vi.fn() } },
        }),
        signOut: vi.fn().mockResolvedValue({ error: null }),
      },
    } as never);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(
          JSON.stringify({
            user_id: uid,
            organization_id: ORG_A.id,
            role: "reviewer",
            is_active: true,
            email_verified: true,
            account_state: "active_reviewer",
            client: ORG_A,
            authorized_organizations: [ORG_A],
            memberships: membership ? [membership] : [],
            active_membership: membership,
            available_workspaces: ["review_work"],
            is_owner: false,
            email: "rev@firm.in",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    window.sessionStorage.setItem(`relay_selected_org:${uid}`, ORG_A.id);
    render(
      <AuthRoleProvider>
        <PermissionsProbe />
      </AuthRoleProvider>,
    );
    await waitFor(() =>
      expect(screen.getByTestId("auth-status").textContent).toBe(expectedAuthStatus),
    );
    return JSON.parse(screen.getByTestId("perms").textContent || "null") as string[];
  }

  it("fails closed to [] when activeMembership is null or non-active", async () => {
    expect(await renderWithMembership(null)).toEqual([]);
  });

  it("fails closed to [] when activeMembership status is suspended", async () => {
    expect(
      await renderWithMembership(
        {
          id: "mem-1",
          user_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
          organization_id: ORG_A.id,
          role: "reviewer",
          is_owner: false,
          status: "suspended",
          granted_by: null,
          permissions: ["review.approve"],
          created_at: "2026-12-01T00:00:00Z",
          updated_at: "2026-12-01T00:00:00Z",
          revoked_at: null,
        },
        "no_organization_access",
      ),
    ).toEqual([]);
  });

  it("returns explicit valid permissions only when active reviewer membership exists", async () => {
    expect(
      await renderWithMembership({
        id: "mem-2",
        user_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
        organization_id: ORG_A.id,
        role: "reviewer",
        is_owner: false,
        status: "active",
        granted_by: null,
        permissions: ["review.correct"],
        created_at: "2026-12-01T00:00:00Z",
        updated_at: "2026-12-01T00:00:00Z",
        revoked_at: null,
      }),
    ).toEqual(["review.correct"]);
  });

  it("returns default review.* permissions when active membership has permissions === null", async () => {
    expect(
      await renderWithMembership({
        id: "mem-3",
        user_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
        organization_id: ORG_A.id,
        role: "reviewer",
        is_owner: false,
        status: "active",
        granted_by: null,
        permissions: null,
        created_at: "2026-12-01T00:00:00Z",
        updated_at: "2026-12-01T00:00:00Z",
        revoked_at: null,
      }),
    ).toEqual(["review.correct", "review.revalidate", "review.approve"]);
  });
});

// ---------------------------------------------------------------------------
// M7: CommandPalette role filtering & AuthRouteGuard recovery actions
// ---------------------------------------------------------------------------

describe("M7 — Role-filtered CommandPalette & AuthRouteGuard recovery", () => {
  it("hides /reviews from client users in CommandPalette and exposes recovery in AuthRouteGuard", async () => {
    setProdEnv();
    const uid = "ffffffff-ffff-4fff-8fff-ffffffffffff";
    const session = makeProdSession(uid, "owner@alpha.in");
    registerSupabaseClientForTests({
      auth: {
        getSession: vi.fn().mockResolvedValue({ data: { session }, error: null }),
        onAuthStateChange: vi.fn().mockReturnValue({
          data: { subscription: { unsubscribe: vi.fn() } },
        }),
        signOut: vi.fn().mockResolvedValue({ error: null }),
      },
    } as never);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(
          JSON.stringify({
            user_id: uid,
            organization_id: ORG_A.id,
            role: "client",
            is_active: true,
            email_verified: true,
            account_state: "active_client",
            client: ORG_A,
            authorized_organizations: [ORG_A],
            memberships: [],
            active_membership: {
              id: "mc-1",
              user_id: uid,
              organization_id: ORG_A.id,
              role: "client",
              is_owner: true,
              status: "active",
              granted_by: null,
              permissions: null,
              created_at: "2026-12-01T00:00:00Z",
              updated_at: "2026-12-01T00:00:00Z",
              revoked_at: null,
            },
            available_workspaces: ["my_business"],
            is_owner: true,
            email: "owner@alpha.in",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    render(
      <AuthRoleProvider>
        <MemoryRouter initialEntries={["/reviews"]}>
          <Routes>
            <Route
              path="/reviews"
              element={
                <>
                  <CommandPalette isOpen onClose={() => {}} />
                  <AuthRouteGuard>
                    <div>Reviewer Secret</div>
                  </AuthRouteGuard>
                </>
              }
            />
          </Routes>
        </MemoryRouter>
      </AuthRoleProvider>,
    );

    await screen.findByText(/requires reviewer or admin permissions/i);
    expect(screen.queryByText(/Reviewer Secret/i)).toBeNull();
    // Positive check: CommandPalette is actually open and lists client-allowed routes
    expect(screen.getAllByText(/Bookkeeping/i).length).toBeGreaterThan(0);
    // CommandPalette must hide "Review Queue" from client users
    expect(screen.queryByText(/Review Queue/i)).toBeNull();
    // AuthRouteGuard recovery controls must remain accessible
    expect(screen.getByRole("button", { name: /Retry/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Sign out/i })).toBeTruthy();
    expect(
      screen.getByRole("link", { name: /Return to Workspace/i }).getAttribute("href"),
    ).toBe("/app");
  });

  it("shows Review Queue in CommandPalette for active reviewers", async () => {
    setProdEnv();
    const uid = "12121212-1212-4121-8121-121212121212";
    const session = makeProdSession(uid, "rev@firm.in");
    registerSupabaseClientForTests({
      auth: {
        getSession: vi.fn().mockResolvedValue({ data: { session }, error: null }),
        onAuthStateChange: vi.fn().mockReturnValue({
          data: { subscription: { unsubscribe: vi.fn() } },
        }),
        signOut: vi.fn().mockResolvedValue({ error: null }),
      },
    } as never);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(
          JSON.stringify({
            user_id: uid,
            organization_id: ORG_A.id,
            role: "reviewer",
            is_active: true,
            email_verified: true,
            account_state: "active_reviewer",
            client: ORG_A,
            authorized_organizations: [ORG_A],
            memberships: [
              {
                id: "mr-1",
                user_id: uid,
                organization_id: ORG_A.id,
                role: "reviewer",
                is_owner: false,
                status: "active",
                granted_by: null,
                permissions: ["review.approve"],
                created_at: "2026-12-01T00:00:00Z",
                updated_at: "2026-12-01T00:00:00Z",
                revoked_at: null,
              },
            ],
            active_membership: {
              id: "mr-1",
              user_id: uid,
              organization_id: ORG_A.id,
              role: "reviewer",
              is_owner: false,
              status: "active",
              granted_by: null,
              permissions: ["review.approve"],
              created_at: "2026-12-01T00:00:00Z",
              updated_at: "2026-12-01T00:00:00Z",
              revoked_at: null,
            },
            available_workspaces: ["review_work"],
            is_owner: false,
            email: "rev@firm.in",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    render(
      <AuthRoleProvider>
        <MemoryRouter initialEntries={["/reviews"]}>
          <CommandPalette isOpen onClose={() => {}} />
        </MemoryRouter>
      </AuthRoleProvider>,
    );

    await screen.findByText(/Review Queue/i);
  });
});

// ---------------------------------------------------------------------------
// L2: SSE hadBearerToken accuracy & dynamic period-aware form/date defaults
// ---------------------------------------------------------------------------

describe("L2 — SSE hadBearerToken & dynamic period-aware dates", () => {
  it("computes accurate period bounds across months including leap years and empty fallback", () => {
    expect(getPeriodDateBounds("2026-12")).toEqual({
      periodCode: "2026-12",
      startDate: "2026-12-01",
      endDate: "2026-12-31",
      defaultDate: "2026-12-10",
    });
    expect(getPeriodDateBounds("2024-02")).toEqual({
      periodCode: "2024-02",
      startDate: "2024-02-01",
      endDate: "2024-02-29",
      defaultDate: "2024-02-10",
    });
    const fallback = getPeriodDateBounds("", new Date("2027-03-15T00:00:00Z"));
    expect(fallback).toEqual({
      periodCode: "2027-03",
      startDate: "2027-03-01",
      endDate: "2027-03-31",
      defaultDate: "2027-03-10",
    });
  });

  it("passes accurate hadBearerToken to notifyUnauthorizedResponse in dev mode", async () => {
    (
      globalThis as unknown as { __RELAY_VITE_ENV__?: Record<string, unknown> }
    ).__RELAY_VITE_ENV__ = {
      VITE_API_BASE_URL: "http://127.0.0.1:8000",
      VITE_USE_MOCKS: "false",
      VITE_AUTH_MODE: "dev",
      DEV: true,
    };
    const unauthorizedSpy = vi.fn();
    registerUnauthorizedHandler(unauthorizedSpy);
    try {
      const fakeFetch = vi.fn(async () => new Response("Unauthorized", { status: 401 }));
      const ctrl = new AbortController();

      // Case 1: dev mode without bearer token -> hadBearerToken is false -> handler NOT triggered
      await subscribeToTaskEvents({
        taskId: "task-1",
        useMocksOverride: false,
        accessToken: null,
        maxReconnectAttempts: 0,
        fetchFn: fakeFetch as unknown as typeof fetch,
        signal: ctrl.signal,
        onEvent: () => {},
      });
      expect(unauthorizedSpy).not.toHaveBeenCalled();

      // Case 2: explicit accessToken -> Authorization attached -> hadBearerToken is true -> handler triggers
      await subscribeToTaskEvents({
        taskId: "task-1",
        useMocksOverride: false,
        accessToken: "jwt-token-xyz",
        maxReconnectAttempts: 0,
        fetchFn: fakeFetch as unknown as typeof fetch,
        signal: ctrl.signal,
        onEvent: () => {},
      });
      expect(unauthorizedSpy).toHaveBeenCalledTimes(1);
    } finally {
      registerUnauthorizedHandler(null);
    }
  });

  it("initializes bookkeeping & tax dates dynamically for selected period 2026-12 (no 2026-11)", async () => {
    const qc = makeQueryClient();
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <InvoicesAndExpensesTab
            organizationId={ORG_A.id}
            selectedPeriodCode="2026-12"
            isPeriodClosed={false}
            isMockMode={true}
            isStaff={true}
          />
          <JournalsAndReportsTab
            organizationId={ORG_A.id}
            selectedPeriodCode="2026-12"
            isPeriodClosed={false}
            isMockMode={true}
            isStaff={true}
          />
          <ReportsTab
            organizationId={ORG_A.id}
            selectedPeriodCode="2026-12"
            isMockMode={true}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const invDateInput = screen.getByLabelText("Invoice date") as HTMLInputElement;
    const expDateInput = screen.getByLabelText("Expense date") as HTMLInputElement;
    const jnlDateInput = screen.getByLabelText("Journal entry date") as HTMLInputElement;
    expect(invDateInput.value).toBe("2026-12-10");
    expect(expDateInput.value).toBe("2026-12-10");
    expect(jnlDateInput.value).toBe("2026-12-10");

    // Switching selectedPeriodCode syncs unedited date inputs automatically
    rerender(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <InvoicesAndExpensesTab
            organizationId={ORG_A.id}
            selectedPeriodCode="2027-01"
            isPeriodClosed={false}
            isMockMode={true}
            isStaff={true}
          />
          <JournalsAndReportsTab
            organizationId={ORG_A.id}
            selectedPeriodCode="2027-01"
            isPeriodClosed={false}
            isMockMode={true}
            isStaff={true}
          />
          <ReportsTab
            organizationId={ORG_A.id}
            selectedPeriodCode="2027-01"
            isMockMode={true}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => {
      expect((screen.getByLabelText("Invoice date") as HTMLInputElement).value).toBe(
        "2027-01-10",
      );
      expect((screen.getByLabelText("Expense date") as HTMLInputElement).value).toBe(
        "2027-01-10",
      );
      expect(
        (screen.getByLabelText("Journal entry date") as HTMLInputElement).value,
      ).toBe("2027-01-10");
    });

    // Tax reconciliation placeholder also tracks selectedPeriod instead of 2026-11
    render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <WorkspaceShellProvider>
            <MemoryRouter>
              <TaxFilingWorkspacePage />
            </MemoryRouter>
          </WorkspaceShellProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("tab", { name: /Reconciliation/i }));
    const gstrInput = (await screen.findByLabelText(
      "GSTR-2B JSON input",
    )) as HTMLTextAreaElement;
    expect(gstrInput.placeholder).not.toContain("2026-11-10");
  });
});
