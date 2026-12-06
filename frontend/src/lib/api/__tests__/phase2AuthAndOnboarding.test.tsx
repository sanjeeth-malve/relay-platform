import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider, useAuthRole } from "../../../app/roleContext";
import { AuthRouteGuard } from "../../../components/auth/AuthRouteGuard";
import { LoginPage } from "../../../pages/LoginPage";
import { registerSupabaseClientForTests } from "../../../services/supabaseAuth";

function setGlobalEnv(overrides: Record<string, unknown>) {
  (globalThis as Record<string, unknown>).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "https://api.relay.test",
    VITE_USE_MOCKS: "false",
    VITE_SUPABASE_URL: "https://relay-test.supabase.co",
    VITE_SUPABASE_ANON_KEY: "anon-public-key",
    DEV: false,
    ...overrides,
  };
}

function makeSession(token: string, userId: string, email: string, emailVerified = true) {
  return {
    access_token: token,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    user: {
      id: userId,
      email,
      email_confirmed_at: emailVerified ? "2026-12-05T00:00:00Z" : null,
      user_metadata: { email_verified: emailVerified, full_name: "Phase2 User" },
      app_metadata: { provider: "email" },
    },
  };
}

function ProtectedMarker() {
  const { user } = useAuthRole();
  return (
    <div>
      <span>Protected Workspace</span>
      <span>{user?.account_state}</span>
    </div>
  );
}

function renderAuthApp(initialEntries: string[]) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={initialEntries}>
        <AuthRoleProvider>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/onboarding" element={<div>Client Onboarding Route</div>} />
            <Route
              path="/app"
              element={
                <AuthRouteGuard>
                  <ProtectedMarker />
                </AuthRouteGuard>
              }
            />
          </Routes>
        </AuthRoleProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Phase 2 Frontend Authentication, Verification & Routing", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    setGlobalEnv({});
    window.sessionStorage.clear();
  });

  afterEach(() => {
    registerSupabaseClientForTests(null);
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("blocks unverified email accounts from protected workspaces and supports resend & reset", async () => {
    const signUpMock = vi.fn().mockResolvedValue({
      data: { user: { id: "u-1" }, session: null },
      error: null,
    });
    const resendMock = vi.fn().mockResolvedValue({ error: null });
    const resetMock = vi.fn().mockResolvedValue({ error: null });
    const getSessionMock = vi
      .fn()
      .mockResolvedValue({ data: { session: null }, error: null });

    registerSupabaseClientForTests({
      auth: {
        getSession: getSessionMock,
        onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => {} } } }),
        signUp: signUpMock,
        resend: resendMock,
        resetPasswordForEmail: resetMock,
        signInWithPassword: vi.fn(),
        signInWithOAuth: vi.fn(),
        exchangeCodeForSession: vi.fn(),
        signOut: vi.fn().mockResolvedValue({ error: null }),
      },
    } as never);

    const rLogin = renderAuthApp(["/login"]);
    fireEvent.click(screen.getByRole("tab", { name: /create account/i }));

    // Public registration never exposes a Reviewer role selector
    expect(screen.queryByText(/reviewer/i)).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/full name/i), { target: { value: "Meera" } });
    fireEvent.change(screen.getByLabelText(/work email/i), {
      target: { value: "m@biz.in" },
    });
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "StrongPass!123" },
    });
    fireEvent.change(screen.getByLabelText(/confirm password/i), {
      target: { value: "WrongPass!123" },
    });
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: /^create account$/i }));
    expect(await screen.findByText(/Passwords do not match/i)).toBeInTheDocument();
    expect(signUpMock).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText(/confirm password/i), {
      target: { value: "StrongPass!123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^create account$/i }));
    expect(
      await screen.findByText(/Check your inbox for a confirmation link/i),
    ).toBeInTheDocument();

    // Resend verification email
    fireEvent.click(screen.getByRole("button", { name: /resend verification email/i }));
    expect(await screen.findByText(/Verification email sent/i)).toBeInTheDocument();
    expect(resendMock).toHaveBeenCalledTimes(1);

    // Forgot password returns anti-enumeration message
    fireEvent.click(screen.getByRole("button", { name: /forgot password\?/i }));
    expect(
      await screen.findByText(/If an account exists for that email address/i),
    ).toBeInTheDocument();
    rLogin.unmount();

    // Unverified session attempting /app is blocked by AuthRouteGuard
    getSessionMock.mockResolvedValue({
      data: { session: makeSession("tok-unv", "u-1", "m@biz.in", false) },
      error: null,
    });
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "u-1",
            organization_id: null,
            role: "client",
            is_active: true,
            email_verified: false,
            account_state: "email_unverified",
            is_owner: false,
            profile_completed: true,
            client: null,
            authorized_organizations: [],
            available_workspaces: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );

    const rApp = renderAuthApp(["/app"]);
    expect(
      await screen.findByRole("heading", { name: /Verify your email address/i }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Protected Workspace/i)).not.toBeInTheDocument();
    rApp.unmount();
  });

  it("never routes reviewer-only users to Client onboarding and supports dual-role workspace metadata", async () => {
    const revSession = makeSession("tok-rev", "u-rev", "rev@firm.in", true);
    registerSupabaseClientForTests({
      auth: {
        getSession: vi
          .fn()
          .mockResolvedValue({ data: { session: revSession }, error: null }),
        onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => {} } } }),
        signOut: vi.fn().mockResolvedValue({ error: null }),
      },
    } as never);

    // Reviewer with zero orgs sees access pending, NOT /onboarding
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "u-rev",
            organization_id: null,
            role: "reviewer",
            is_active: true,
            email_verified: true,
            account_state: "no_active_membership",
            is_owner: false,
            profile_completed: true,
            client: null,
            authorized_organizations: [],
            available_workspaces: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );
    const rRev = renderAuthApp(["/app"]);
    expect(
      await screen.findByText(/No active organization membership assigned/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Client Onboarding Route/i)).not.toBeInTheDocument();
    rRev.unmount();

    // Dual-role user enters workspace cleanly with dual_role state
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "u-dual",
            organization_id: "org-a",
            role: "client",
            is_active: true,
            email_verified: true,
            account_state: "dual_role",
            is_owner: true,
            profile_completed: true,
            client: {
              id: "org-a",
              name: "Org A",
              state_code: "29",
              business_type: "pvt_ltd",
              filing_frequency: "monthly",
            },
            authorized_organizations: [
              {
                id: "org-a",
                name: "Org A",
                state_code: "29",
                business_type: "pvt_ltd",
                filing_frequency: "monthly",
              },
              {
                id: "org-b",
                name: "Org B",
                state_code: "29",
                business_type: "pvt_ltd",
                filing_frequency: "monthly",
              },
            ],
            available_workspaces: ["my_business", "review_work"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );
    const rDual = renderAuthApp(["/app"]);
    expect(await screen.findByText(/Protected Workspace/i)).toBeInTheDocument();
    expect(screen.getByText(/dual_role/i)).toBeInTheDocument();
    rDual.unmount();
  });
});
