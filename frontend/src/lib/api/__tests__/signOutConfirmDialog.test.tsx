import type { Session } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createRef } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider } from "../../../app/roleContext";
import { AuthRouteGuard } from "../../../components/auth/AuthRouteGuard";
import { ExpandableSidebar } from "../../../components/shell/ExpandableSidebar";
import { WorkspaceHeader } from "../../../components/shell/WorkspaceHeader";
import { MotionPreferenceProvider } from "../../../context/MotionPreferenceContext";
import { WorkspaceShellProvider } from "../../../context/WorkspaceShellContext";
import { OnboardingPage } from "../../../pages/OnboardingPage";
import {
  registerSupabaseClientForTests,
  type SupabaseAuthClientLike,
} from "../../../services/supabaseAuth";
import { setVerifiedSessionState } from "../../../utils/authSession";

const ORG_VECTORS = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Vectors Pvt Ltd",
  gstin: "29AABCS1429B1ZS",
  state_code: "29",
  business_type: "pvt_ltd" as const,
  filing_frequency: "monthly" as const,
};

function makeFakeSession(
  token = "live-jwt",
  userId = "bbe9852b-e86e-4a2b-86a8-9ef6ed6d2f23",
): Session {
  return {
    access_token: token,
    refresh_token: "refresh-tok",
    expires_in: 3600,
    token_type: "bearer",
    user: {
      id: userId,
      aud: "authenticated",
      role: "authenticated",
      email: "owner@vectors.example",
      app_metadata: { provider: "google", providers: ["google"] },
      user_metadata: { full_name: "Sanjeeth", email_verified: true },
      created_at: "2026-12-04T09:45:00Z",
    },
  } as unknown as Session;
}

function createFakeSupabaseClient(signOutImpl?: () => Promise<{ error: null }>) {
  let currentSession: Session | null = makeFakeSession();
  const signOutMock = vi.fn(
    signOutImpl ??
      (async () => {
        currentSession = null;
        return { error: null };
      }),
  );

  const client = {
    auth: {
      getSession: async () => ({ data: { session: currentSession }, error: null }),
      signOut: signOutMock,
      onAuthStateChange: () => ({
        data: {
          subscription: {
            id: "sub-signout-test",
            unsubscribe: () => {},
          },
        },
      }),
    },
  } as unknown as SupabaseAuthClientLike;

  return {
    client,
    signOutMock,
    clearSession: () => {
      currentSession = null;
    },
  };
}

function setTestEnv() {
  (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: Record<string, unknown>;
    }
  ).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "http://localhost:8000",
    VITE_USE_MOCKS: "false",
    VITE_SUPABASE_URL: "https://relay-signout-test.supabase.co",
    VITE_SUPABASE_ANON_KEY: "public-anon-key-for-tests",
    DEV: false,
  };
}

function mockAuthenticatedMeFetch() {
  return vi.fn(async (input: RequestInfo | URL) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    if (url.includes("/api/v1/auth/me")) {
      return new Response(
        JSON.stringify({
          user_id: "bbe9852b-e86e-4a2b-86a8-9ef6ed6d2f23",
          organization_id: ORG_VECTORS.id,
          role: "client",
          is_active: true,
          client: ORG_VECTORS,
          authorized_organizations: [ORG_VECTORS],
          display_name: "Sanjeeth",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    return new Response(JSON.stringify({}), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as unknown as typeof fetch;
}

function AuthenticatedWorkspaceView() {
  const cmdRef = createRef<HTMLButtonElement>();
  return (
    <div data-testid="authenticated-workspace">
      <WorkspaceHeader
        isMobileDrawerOpen={false}
        onOpenMobileDrawer={() => {}}
        onOpenCommandPalette={() => {}}
        commandButtonRef={cmdRef}
      />
      <ExpandableSidebar navItems={[]} pathname="/app" />
    </div>
  );
}

function renderWithAppShell(ui: React.ReactNode, initialEntries: string[] = ["/app"]) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MotionPreferenceProvider>
        <WorkspaceShellProvider>
          <AuthRoleProvider>
            <MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter>
          </AuthRoleProvider>
        </WorkspaceShellProvider>
      </MotionPreferenceProvider>
    </QueryClientProvider>,
  );
}

describe("Sign-out confirmation dialog", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    window.sessionStorage.clear();
    setVerifiedSessionState(false);
    setTestEnv();
  });

  afterEach(() => {
    registerSupabaseClientForTests(null);
    globalThis.fetch = originalFetch;
    window.sessionStorage.clear();
    setVerifiedSessionState(false);
    vi.restoreAllMocks();
  });

  it("opens dialog on Sign out click and keeps user authenticated on Cancel, backdrop click, and Escape", async () => {
    const fakeSupa = createFakeSupabaseClient();
    registerSupabaseClientForTests(fakeSupa.client);
    globalThis.fetch = mockAuthenticatedMeFetch();

    renderWithAppShell(
      <Routes>
        <Route path="/login" element={<div data-testid="login-page">Login</div>} />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <AuthenticatedWorkspaceView />
            </AuthRouteGuard>
          }
        />
      </Routes>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("authenticated-workspace")).toBeInTheDocument();
    });

    const headerSignOutBtn = screen
      .getAllByRole("button", { name: /^sign out$/i })
      .find((el) => el.textContent?.trim() === "Sign out");
    expect(headerSignOutBtn).toBeDefined();

    // 1. Clicking Sign out opens dialog without terminating session
    fireEvent.click(headerSignOutBtn!);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(
      within(dialog).getByRole("heading", { name: "Sign out of RELAY?" }),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "Are you sure you want to sign out of your account? You can sign in again anytime.",
      ),
    ).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    const confirmBtn = within(dialog).getByRole("button", { name: "Sign out" });
    expect(confirmBtn).toHaveClass("text-danger");
    expect(fakeSupa.signOutMock).not.toHaveBeenCalled();
    expect(screen.getByTestId("authenticated-workspace")).toBeInTheDocument();

    // 2. Clicking Cancel closes dialog and keeps user authenticated
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(fakeSupa.signOutMock).not.toHaveBeenCalled();
    expect(screen.getByTestId("authenticated-workspace")).toBeInTheDocument();

    // 3. Re-open and click outside (backdrop) -> closes dialog, stays authenticated
    fireEvent.click(headerSignOutBtn!);
    const dialog2 = await screen.findByRole("dialog");
    const backdrop = dialog2.parentElement?.querySelector(".bg-scrim");
    expect(backdrop).not.toBeNull();
    fireEvent.click(backdrop!);
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(fakeSupa.signOutMock).not.toHaveBeenCalled();
    expect(screen.getByTestId("authenticated-workspace")).toBeInTheDocument();

    // 4. Re-open from sidebar Sign out button and press Escape -> closes dialog, stays authenticated
    const sidebarSignOutBtn = screen.getByLabelText("Sign out");
    fireEvent.click(sidebarSignOutBtn);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(fakeSupa.signOutMock).not.toHaveBeenCalled();
    expect(screen.getByTestId("authenticated-workspace")).toBeInTheDocument();
  });

  it("executes logout once on confirmation, blocks duplicate clicks while pending, and redirects to /login", async () => {
    let resolveSignOut!: (value: { error: null }) => void;
    const signOutDeferred = new Promise<{ error: null }>((resolve) => {
      resolveSignOut = resolve;
    });
    const fakeSupa = createFakeSupabaseClient(() => signOutDeferred);
    registerSupabaseClientForTests(fakeSupa.client);
    globalThis.fetch = mockAuthenticatedMeFetch();

    renderWithAppShell(
      <Routes>
        <Route path="/login" element={<div data-testid="login-page">Login Page</div>} />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <AuthenticatedWorkspaceView />
            </AuthRouteGuard>
          }
        />
      </Routes>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("authenticated-workspace")).toBeInTheDocument();
    });

    const headerSignOutBtn = screen
      .getAllByRole("button", { name: /^sign out$/i })
      .find((el) => el.textContent?.trim() === "Sign out")!;
    fireEvent.click(headerSignOutBtn);

    const dialog = await screen.findByRole("dialog");
    const confirmBtn = within(dialog).getByRole("button", { name: "Sign out" });
    const cancelBtn = within(dialog).getByRole("button", { name: "Cancel" });

    // Confirm and attempt repeated rapid clicks while signOut is in progress
    fireEvent.click(confirmBtn);
    await waitFor(() => {
      expect(fakeSupa.signOutMock).toHaveBeenCalledTimes(1);
    });
    const pendingBtn = within(dialog).getByRole("button", { name: "Signing out..." });
    expect(pendingBtn).toBeDisabled();
    expect(cancelBtn).toBeDisabled();

    fireEvent.click(pendingBtn);
    fireEvent.click(pendingBtn);
    expect(fakeSupa.signOutMock).toHaveBeenCalledTimes(1);

    // Resolve sign-out and verify clean redirect to /login
    await act(async () => {
      fakeSupa.clearSession();
      resolveSignOut({ error: null });
      await signOutDeferred;
    });

    await waitFor(() => {
      expect(screen.getByTestId("login-page")).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(fakeSupa.signOutMock).toHaveBeenCalledTimes(1);
  });

  it("opens confirmation dialog from AuthRouteGuard error card and OnboardingPage Sign out actions", async () => {
    const fakeSupa = createFakeSupabaseClient();
    registerSupabaseClientForTests(fakeSupa.client);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.toString()
            : input.url;
      if (url.includes("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({ detail: "Authenticated user profile is not provisioned." }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/onboarding/status")) {
        return new Response(
          JSON.stringify({
            lifecycle_state: "authenticated_unregistered",
            user_id: "bbe9852b-e86e-4a2b-86a8-9ef6ed6d2f23",
            verified_email: "owner@vectors.example",
            email_verified: true,
            suggested_full_name: "Sanjeeth",
            has_profile: false,
            role: null,
            is_active: true,
            organization_id: null,
            client: null,
            registration: null,
            can_register: true,
            recovery_available: false,
            redirect_to: "/onboarding",
            message: "Ready to register",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    }) as unknown as typeof fetch;

    renderWithAppShell(
      <Routes>
        <Route path="/login" element={<div data-testid="login-page">Login</div>} />
        <Route path="/onboarding" element={<OnboardingPage />} />
      </Routes>,
      ["/onboarding"],
    );

    const signOutBtn = await screen.findByRole("button", { name: /^sign out$/i });
    fireEvent.click(signOutBtn);
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByRole("heading", { name: "Sign out of RELAY?" }),
    ).toBeInTheDocument();
    expect(fakeSupa.signOutMock).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(screen.getByTestId("login-page")).toBeInTheDocument();
    });
    expect(fakeSupa.signOutMock).toHaveBeenCalledTimes(1);

    // Also verify AuthRouteGuard renders without crashing when AuthRoleProvider mounts without MotionPreferenceProvider
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const fakeSupa2 = createFakeSupabaseClient();
    registerSupabaseClientForTests(fakeSupa2.client);
    globalThis.fetch = vi.fn(
      async () =>
        new Response(JSON.stringify({ detail: "User profile is inactive." }), {
          status: 403,
          headers: { "Content-Type": "application/json" },
        }),
    ) as unknown as typeof fetch;

    render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MemoryRouter initialEntries={["/app"]}>
            <Routes>
              <Route path="/login" element={<div>Login Standalone</div>} />
              <Route
                path="/app"
                element={
                  <AuthRouteGuard>
                    <div>Blocked</div>
                  </AuthRouteGuard>
                }
              />
            </Routes>
          </MemoryRouter>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    const guardSignOut = await screen.findByRole("button", { name: /^sign out$/i });
    fireEvent.click(guardSignOut);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(fakeSupa2.signOutMock).not.toHaveBeenCalled();
  });
});
