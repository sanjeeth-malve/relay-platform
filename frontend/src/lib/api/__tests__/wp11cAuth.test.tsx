import type { AuthChangeEvent, Session } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider, useAuthRole } from "../../../app/roleContext";
import { AuthRouteGuard } from "../../../components/auth/AuthRouteGuard";
import { OrganizationSelector } from "../../../components/auth/OrganizationSelector";
import { LoginPage } from "../../../pages/LoginPage";
import { OAuthCallbackPage } from "../../../pages/OAuthCallbackPage";
import {
  buildSafeOAuthRedirectUrl,
  registerSupabaseClientForTests,
  type SupabaseAuthClientLike,
} from "../../../services/supabaseAuth";
import { setVerifiedSessionState } from "../../../utils/authSession";
import {
  apiFetchJson,
  apiUploadMultipart,
  buildAuthHeaders,
  downloadFinancialReport,
  downloadGstReturnJson,
  listDocuments,
  subscribeToTaskEvents,
} from "../index";

const ORG_A = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Sharma Traders Pvt Ltd",
  gstin: "29AABCS1429B1Z5",
  state_code: "29",
  business_type: "pvt_ltd" as const,
  filing_frequency: "monthly" as const,
};

const ORG_B = {
  id: "22222222-2222-4222-8222-222222222299",
  name: "Mehta Exports LLP",
  gstin: "27AABCM9999B1Z5",
  state_code: "27",
  business_type: "llp" as const,
  filing_frequency: "quarterly" as const,
};

const SUPABASE_URL = "https://relay-wp11c-test.supabase.co";

function makeFakeSession(
  token: string,
  userId = "11111111-1111-4111-8111-111111111111",
  userMetadata: Record<string, unknown> = {},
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
      email: "user@relay.in",
      app_metadata: userMetadata,
      user_metadata: userMetadata,
      created_at: "2026-12-01T00:00:00Z",
    },
  } as Session;
}

class FakeSupabaseAuthClient {
  currentSession: Session | null = null;
  listeners = new Set<(event: AuthChangeEvent, session: Session | null) => void>();
  signInWithPasswordMock = vi.fn();
  signInWithOAuthMock = vi.fn();
  signOutMock = vi.fn();
  exchangeCodeMock = vi.fn();
  getSessionError: Error | null = null;

  constructor(initialSession: Session | null = null) {
    this.currentSession = initialSession;
    this.signOutMock.mockImplementation(async () => {
      this.currentSession = null;
      this.emit("SIGNED_OUT", null);
      return { error: null };
    });
  }

  emit(event: AuthChangeEvent, session: Session | null) {
    this.currentSession = session;
    for (const listener of this.listeners) {
      listener(event, session);
    }
  }

  asClient(): SupabaseAuthClientLike {
    return {
      auth: {
        getSession: async () => {
          if (this.getSessionError) {
            return { data: { session: null }, error: this.getSessionError };
          }
          return { data: { session: this.currentSession }, error: null };
        },
        signInWithPassword: this.signInWithPasswordMock,
        signInWithOAuth: this.signInWithOAuthMock,
        signOut: this.signOutMock,
        exchangeCodeForSession: this.exchangeCodeMock,
        onAuthStateChange: (
          cb: (event: AuthChangeEvent, session: Session | null) => void,
        ) => {
          this.listeners.add(cb);
          return {
            data: {
              subscription: {
                id: "sub-1",
                callback: cb,
                unsubscribe: () => {
                  this.listeners.delete(cb);
                },
              },
            },
          };
        },
      },
    } as unknown as SupabaseAuthClientLike;
  }
}

function setTestViteEnv(overrides: Record<string, unknown> = {}) {
  (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: Record<string, unknown>;
    }
  ).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "http://localhost:8000",
    VITE_USE_MOCKS: "false",
    VITE_SUPABASE_URL: SUPABASE_URL,
    VITE_SUPABASE_ANON_KEY: "public-anon-key-for-tests",
    DEV: false,
    ...overrides,
  };
}

function renderWithRouterAndProviders(
  ui: React.ReactNode,
  initialEntries: Array<string | { pathname: string; state?: unknown }> = ["/app"],
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthRoleProvider>
        <MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter>
      </AuthRoleProvider>
    </QueryClientProvider>,
  );
}

describe("WP-11C Frontend Authentication: Email/Password, Google OAuth, Tokens, Org Selector & Guards", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    window.sessionStorage.clear();
    setVerifiedSessionState(false);
    setTestViteEnv();
  });

  afterEach(() => {
    registerSupabaseClientForTests(null);
    globalThis.fetch = originalFetch;
    window.sessionStorage.clear();
    setVerifiedSessionState(false);
  });

  it("handles email/password login, validation errors, invalid credentials, and session persistence across refresh", async () => {
    const fakeSupa = new FakeSupabaseAuthClient(null);
    registerSupabaseClientForTests(fakeSupa.asClient());

    fakeSupa.signInWithPasswordMock
      .mockResolvedValueOnce({
        data: { user: null, session: null },
        error: { message: "Invalid login credentials", status: 400 },
      })
      .mockImplementationOnce(async () => {
        const sess = makeFakeSession("jwt-access-1");
        fakeSupa.currentSession = sess;
        return { data: { session: sess, user: sess.user }, error: null };
      });

    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "11111111-1111-4111-8111-111111111111",
            organization_id: ORG_A.id,
            role: "client",
            is_active: true,
            client: ORG_A,
            authorized_organizations: [ORG_A],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    const firstRender = renderWithRouterAndProviders(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <div data-testid="workspace-ok">Workspace Ready</div>
            </AuthRouteGuard>
          }
        />
      </Routes>,
      ["/login"],
    );

    // 1. Validation error blocks empty / invalid submit before Supabase call
    fireEvent.submit(screen.getByRole("button", { name: /^sign in$/i }).closest("form")!);
    expect(await screen.findByText("Work email is required.")).toBeInTheDocument();
    expect(fakeSupa.signInWithPasswordMock).not.toHaveBeenCalled();

    // 2. Invalid credentials feedback
    fireEvent.change(screen.getByLabelText(/work email/i), {
      target: { value: "client@sharma.in" },
    });
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "wrong-password" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^sign in$/i }));
    expect(await screen.findByText(/incorrect email or password/i)).toBeInTheDocument();

    // 3. Successful login authenticates via /auth/me and routes to /app
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "correct-password" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^sign in$/i }));

    await waitFor(() => {
      expect(screen.getByTestId("workspace-ok")).toBeInTheDocument();
    });

    // 4. Simulate browser refresh: new mount restores session from supabase.auth.getSession()
    firstRender.unmount();
    renderWithRouterAndProviders(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <div data-testid="workspace-restored">Restored Session</div>
            </AuthRouteGuard>
          }
        />
      </Routes>,
      ["/app"],
    );

    await waitFor(() => {
      expect(screen.getByTestId("workspace-restored")).toBeInTheDocument();
    });
  });

  it("initiates Google OAuth with safe callback URL, handles cancellation/errors, and ignores untrusted Google metadata", async () => {
    // Reject unsafe non-http redirect origins cleanly
    expect(buildSafeOAuthRedirectUrl("javascript:alert(1)")).toBe("/auth/callback");
    expect(buildSafeOAuthRedirectUrl("https://app.relay.in")).toBe(
      "https://app.relay.in/auth/callback",
    );

    const fakeSupa = new FakeSupabaseAuthClient(null);
    registerSupabaseClientForTests(fakeSupa.asClient());

    fakeSupa.signInWithOAuthMock
      .mockResolvedValueOnce({
        data: { provider: "google", url: null },
        error: { message: "Unsupported provider: provider is not enabled" },
      })
      .mockResolvedValueOnce({
        data: { provider: "google", url: "https://accounts.google.com/o/oauth2/v2/auth" },
        error: null,
      });

    renderWithRouterAndProviders(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
      </Routes>,
      ["/login"],
    );

    // 1. OAuth error feedback (e.g. Google provider disabled)
    const googleBtn = screen.getByRole("button", { name: /continue with google/i });
    fireEvent.click(googleBtn);
    expect(
      await screen.findByText(
        /google sign-in is not enabled on the identity provider yet/i,
      ),
    ).toBeInTheDocument();

    // 2. Successful OAuth initiation passes strict same-origin /auth/callback
    fireEvent.click(googleBtn);
    await waitFor(() => {
      expect(fakeSupa.signInWithOAuthMock).toHaveBeenCalledTimes(2);
    });
    const oauthCall = fakeSupa.signInWithOAuthMock.mock.calls[1][0];
    expect(oauthCall.provider).toBe("google");
    expect(oauthCall.options.redirectTo.endsWith("/auth/callback")).toBe(true);

    // 3. Cancelled OAuth callback (?error=access_denied) shows friendly cancellation error
    renderWithRouterAndProviders(
      <Routes>
        <Route path="/auth/callback" element={<OAuthCallbackPage />} />
        <Route path="/login" element={<LoginPage />} />
      </Routes>,
      ["/auth/callback?error=access_denied"],
    );
    expect(await screen.findByText(/google sign-in was cancelled/i)).toBeInTheDocument();

    // 4. Successful PKCE callback (?code=abc) restores session, but NEVER elevates role from Google claims!
    const oauthClientSession = makeFakeSession(
      "google-jwt-1",
      "11111111-1111-4111-8111-111111111111",
      { role: "admin", organization_id: ORG_B.id }, // malicious client/Google metadata
    );
    fakeSupa.exchangeCodeMock.mockImplementation(async () => {
      fakeSupa.currentSession = oauthClientSession;
      return { data: { session: oauthClientSession }, error: null };
    });

    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "11111111-1111-4111-8111-111111111111",
            organization_id: ORG_A.id,
            role: "client", // Backend authoritative role
            is_active: true,
            client: ORG_A,
            authorized_organizations: [ORG_A],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    function RoleCheckProbe() {
      const { role, selectedOrganizationId } = useAuthRole();
      return (
        <div data-testid="oauth-resolved">
          {role}:{selectedOrganizationId}
        </div>
      );
    }

    renderWithRouterAndProviders(
      <Routes>
        <Route path="/auth/callback" element={<OAuthCallbackPage />} />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <RoleCheckProbe />
            </AuthRouteGuard>
          }
        />
      </Routes>,
      ["/auth/callback?code=oauth-pkce-code"],
    );

    await waitFor(() => {
      expect(screen.getByTestId("oauth-resolved")).toHaveTextContent(
        `client:${ORG_A.id}`,
      );
    });
  });

  it("injects latest Bearer token after TOKEN_REFRESHED and X-Organization-Id across JSON, upload, export, and SSE", async () => {
    const fakeSupa = new FakeSupabaseAuthClient(
      makeFakeSession("jwt-v1", "reviewer-uid"),
    );
    registerSupabaseClientForTests(fakeSupa.asClient());

    const capturedHeaders: Array<{
      url: string;
      auth: string | null;
      org: string | null;
      dev: string | null;
    }> = [];
    globalThis.fetch = vi.fn(async (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      const h = new Headers(init?.headers);
      capturedHeaders.push({
        url,
        auth: h.get("Authorization"),
        org: h.get("X-Organization-Id"),
        dev: h.get("X-Dev-Role"),
      });
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: "reviewer-uid",
            organization_id: null,
            role: "reviewer",
            is_active: true,
            client: null,
            authorized_organizations: [ORG_A],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/export")) {
        return new Response("csv,data", {
          status: 200,
          headers: { "Content-Type": "text/csv" },
        });
      }
      if (url.includes("/events")) {
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(
              new TextEncoder().encode(
                'id: 1\nevent: task.status\ndata: {"id":1,"task_id":"t1","type":"task.status","data":{"status":"completed"},"created_at":"2026-12-04T00:00:00Z"}\n\n',
              ),
            );
            controller.close();
          },
        });
        return new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      return new Response(JSON.stringify({ items: [], total: 0, limit: 50, offset: 0 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    renderWithRouterAndProviders(
      <AuthRouteGuard>
        <div data-testid="staff-ready">Staff Ready</div>
      </AuthRouteGuard>,
      ["/app"],
    );

    await waitFor(() => {
      expect(screen.getByTestId("staff-ready")).toBeInTheDocument();
    });

    // 1. JSON request receives Bearer jwt-v1 + X-Organization-Id ORG_A (and never X-Dev-Role)
    await listDocuments();

    // 2. Refresh token in place via TOKEN_REFRESHED
    fakeSupa.emit("TOKEN_REFRESHED", makeFakeSession("jwt-v2", "reviewer-uid"));

    // 3. Multipart upload via XHR receives jwt-v2 + X-Organization-Id ORG_A without Content-Type override
    const sentXhrHeaders: Record<string, string> = {};
    const fakeXhr = {
      status: 201,
      responseText: JSON.stringify({ id: "doc-1" }),
      upload: {},
      open: vi.fn(),
      setRequestHeader: vi.fn((k: string, v: string) => {
        sentXhrHeaders[k.toLowerCase()] = v;
      }),
      send: vi.fn(() => {
        setTimeout(
          () =>
            fakeXhr.onload?.(new Event("load") as unknown as ProgressEvent<EventTarget>),
          0,
        );
      }),
      onload: null as (() => void) | null,
      onerror: null,
      ontimeout: null,
      onabort: null,
    } as unknown as XMLHttpRequest;

    const fd = new FormData();
    fd.append("file", new Blob(["ok"], { type: "application/pdf" }), "inv.pdf");
    await apiUploadMultipart({
      path: "/api/v1/documents",
      formData: fd,
      createXhr: () => fakeXhr,
    });
    expect(sentXhrHeaders["authorization"]).toBe("Bearer jwt-v2");
    expect(sentXhrHeaders["x-organization-id"]).toBe(ORG_A.id);
    expect(sentXhrHeaders["content-type"]).toBeUndefined();
    expect(sentXhrHeaders["x-dev-role"]).toBeUndefined();

    // 4. Report & GST exports receive jwt-v2 + X-Organization-Id ORG_A
    await downloadFinancialReport("profit-and-loss", "csv");
    await downloadGstReturnJson("draft-1");

    // 5. SSE fetch stream receives jwt-v2 + X-Organization-Id ORG_A
    const sseController = new AbortController();
    await subscribeToTaskEvents({
      taskId: "t1",
      signal: sseController.signal,
      onEvent: () => {},
    });

    const jsonCall = capturedHeaders.find((c) => c.url.includes("/api/v1/documents"));
    expect(jsonCall?.auth).toBe("Bearer jwt-v1");
    expect(jsonCall?.org).toBe(ORG_A.id);
    expect(jsonCall?.dev).toBeNull();

    const exportCalls = capturedHeaders.filter((c) => c.url.includes("/export"));
    expect(exportCalls.length).toBe(2);
    for (const c of exportCalls) {
      expect(c.auth).toBe("Bearer jwt-v2");
      expect(c.org).toBe(ORG_A.id);
      expect(c.dev).toBeNull();
    }

    const sseCall = capturedHeaders.find((c) => c.url.includes("/events"));
    expect(sseCall?.auth).toBe("Bearer jwt-v2");
    expect(sseCall?.org).toBe(ORG_A.id);
    expect(sseCall?.dev).toBeNull();
  });

  it("handles missing profile, inactive profile, 503 auth misconfiguration, and 401 expiry cleanup", async () => {
    const fakeSupa = new FakeSupabaseAuthClient(
      makeFakeSession("jwt-user", "uid-missing"),
    );
    registerSupabaseClientForTests(fakeSupa.asClient());

    // Case A: Missing RELAY profile (403)
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            error: {
              code: "FORBIDDEN",
              message: "Authenticated user profile is not provisioned.",
            },
          }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    const r1 = renderWithRouterAndProviders(
      <AuthRouteGuard>
        <div>Should Not Render</div>
      </AuthRouteGuard>,
      ["/app"],
    );
    expect(await screen.findByText(/relay profile not provisioned/i)).toBeInTheDocument();
    expect(screen.queryByText("Should Not Render")).not.toBeInTheDocument();
    r1.unmount();

    // Case B: Inactive user profile (is_active: false)
    fakeSupa.currentSession = makeFakeSession("jwt-inactive", "uid-inactive");
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "uid-inactive",
            organization_id: null,
            role: "reviewer",
            is_active: false,
            client: null,
            authorized_organizations: [ORG_A],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    const r2 = renderWithRouterAndProviders(
      <AuthRouteGuard>
        <div>Should Not Render</div>
      </AuthRouteGuard>,
      ["/app"],
    );
    expect(
      await screen.findByText(/your relay account is deactivated/i),
    ).toBeInTheDocument();
    r2.unmount();

    // Case C: 503 backend production auth unavailable does NOT treat user as logged out silently
    fakeSupa.currentSession = makeFakeSession("jwt-503", "uid-503");
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            error: {
              code: "SERVICE_UNAVAILABLE",
              message: "Supabase JWKS unavailable.",
            },
          }),
          { status: 503, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    const r3 = renderWithRouterAndProviders(
      <AuthRouteGuard>
        <div>Should Not Render</div>
      </AuthRouteGuard>,
      ["/app"],
    );
    expect(await screen.findByText(/service unavailable \(503\)/i)).toBeInTheDocument();
    expect(fakeSupa.signOutMock).not.toHaveBeenCalled();
    r3.unmount();

    // Case D: Live 401 on domain API request triggers clean logout + invalidation without loops
    fakeSupa.currentSession = makeFakeSession("jwt-exp", "uid-exp");
    globalThis.fetch = vi.fn(async (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: "uid-exp",
            organization_id: ORG_A.id,
            role: "client",
            is_active: true,
            client: ORG_A,
            authorized_organizations: [ORG_A],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          error: { code: "UNAUTHORIZED", message: "Authentication token has expired." },
        }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      );
    }) as typeof fetch;

    renderWithRouterAndProviders(
      <Routes>
        <Route path="/login" element={<div data-testid="back-to-login">Login</div>} />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <div>Active App</div>
            </AuthRouteGuard>
          }
        />
      </Routes>,
      ["/app"],
    );
    await waitFor(() => {
      expect(screen.getByText("Active App")).toBeInTheDocument();
    });

    await expect(apiFetchJson({ path: "/api/v1/tasks" })).rejects.toMatchObject({
      status: 401,
    });

    await waitFor(() => {
      expect(screen.getByTestId("back-to-login")).toBeInTheDocument();
    });
    expect(fakeSupa.signOutMock).toHaveBeenCalledTimes(1);
  });

  it("enforces org selector rules, clears unauthorized persisted org, invalidates query cache on switch, and guards role routes", async () => {
    const fakeSupa = new FakeSupabaseAuthClient(
      makeFakeSession("admin-jwt", "admin-multi-uid"),
    );
    registerSupabaseClientForTests(fakeSupa.asClient());

    // Seed unauthorized stale persisted org selection before load
    window.sessionStorage.setItem(
      "relay_selected_org:admin-multi-uid",
      "99999999-9999-4999-8999-999999999999",
    );

    globalThis.fetch = vi.fn(async (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: "admin-multi-uid",
            organization_id: null,
            role: "admin",
            is_active: true,
            client: null,
            authorized_organizations: [ORG_A, ORG_B],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }) as typeof fetch;

    function TenantDataProbe() {
      const { selectedOrganizationId, logout } = useAuthRole();
      const { data } = useQuery({
        queryKey: ["tenant-data", selectedOrganizationId],
        queryFn: async () => `data-for-${selectedOrganizationId}`,
        enabled: Boolean(selectedOrganizationId),
      });
      return (
        <div>
          <OrganizationSelector variant="header" />
          <div data-testid="tenant-payload">{data ?? "loading"}</div>
          <button type="button" onClick={() => void logout()}>
            Trigger Logout
          </button>
        </div>
      );
    }

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithRouterAndProviders(
      <Routes>
        <Route path="/login" element={<div data-testid="logged-out">Logged Out</div>} />
        <Route
          path="/admin"
          element={
            <AuthRouteGuard>
              <TenantDataProbe />
            </AuthRouteGuard>
          }
        />
      </Routes>,
      ["/admin"],
      qc,
    );

    // 1. Unauthorized persisted org cleared -> explicit multi-org picker shown first!
    expect(
      await screen.findByText(/select a client organization to continue/i),
    ).toBeInTheDocument();
    expect(
      window.sessionStorage.getItem("relay_selected_org:admin-multi-uid"),
    ).toBeNull();

    // 2. Selecting ORG_A unlocks /admin and sends X-Organization-Id: ORG_A
    fireEvent.click(screen.getByText("Sharma Traders Pvt Ltd"));
    await waitFor(() => {
      expect(screen.getByTestId("tenant-payload")).toHaveTextContent(
        `data-for-${ORG_A.id}`,
      );
    });
    expect((await buildAuthHeaders()).get("X-Organization-Id")).toBe(ORG_A.id);

    // 3. Switching to ORG_B clears prior tenant cache and updates X-Organization-Id to ORG_B
    fireEvent.change(screen.getByLabelText("Active client organization"), {
      target: { value: ORG_B.id },
    });
    await waitFor(() => {
      expect(screen.getByTestId("tenant-payload")).toHaveTextContent(
        `data-for-${ORG_B.id}`,
      );
    });
    expect(qc.getQueryData(["tenant-data", ORG_A.id])).toBeUndefined();
    expect((await buildAuthHeaders()).get("X-Organization-Id")).toBe(ORG_B.id);

    // 4. Logout clears org selection, QueryClient caches, and redirects to /login
    fireEvent.click(screen.getByRole("button", { name: "Trigger Logout" }));
    await waitFor(() => {
      expect(screen.getByTestId("logged-out")).toBeInTheDocument();
    });
    expect(
      window.sessionStorage.getItem("relay_selected_org:admin-multi-uid"),
    ).toBeNull();
    expect(qc.getQueryData(["tenant-data", ORG_B.id])).toBeUndefined();

    // 5. Role guard blocks client on /reviews & /admin and zero org memberships -> pending screen
    const revZeroSupa = new FakeSupabaseAuthClient(
      makeFakeSession("rev0-jwt", "rev-zero-uid"),
    );
    registerSupabaseClientForTests(revZeroSupa.asClient());
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "rev-zero-uid",
            organization_id: null,
            role: "reviewer",
            is_active: true,
            client: null,
            authorized_organizations: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    renderWithRouterAndProviders(
      <AuthRouteGuard>
        <div>No Access Expected</div>
      </AuthRouteGuard>,
      ["/reviews"],
    );
    expect(
      await screen.findByText(/no active organization membership assigned/i),
    ).toBeInTheDocument();
  });

  it("blocks client role from /reviews and hides staff org selector", async () => {
    const cliSupa = new FakeSupabaseAuthClient(makeFakeSession("cli-jwt", "cli-uid"));
    registerSupabaseClientForTests(cliSupa.asClient());

    window.sessionStorage.setItem("relay_selected_org:cli-uid", ORG_B.id);
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "cli-uid",
            organization_id: ORG_A.id,
            role: "client",
            is_active: true,
            client: ORG_A,
            authorized_organizations: [ORG_A],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    renderWithRouterAndProviders(
      <Routes>
        <Route
          path="/reviews"
          element={
            <AuthRouteGuard>
              <div>Reviews Should Be Blocked</div>
            </AuthRouteGuard>
          }
        />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <div>
                <OrganizationSelector variant="header" />
                <span data-testid="client-app">Client App</span>
              </div>
            </AuthRouteGuard>
          }
        />
      </Routes>,
      ["/reviews"],
    );

    expect(
      await screen.findByText(/you do not have access to this workspace area/i),
    ).toBeInTheDocument();
    expect(screen.queryByText("Reviews Should Be Blocked")).not.toBeInTheDocument();

    renderWithRouterAndProviders(
      <AuthRouteGuard>
        <div>
          <OrganizationSelector variant="header" />
          <span data-testid="client-app">Client App</span>
        </div>
      </AuthRouteGuard>,
      ["/app"],
    );
    await waitFor(() => {
      expect(screen.getByTestId("client-app")).toBeInTheDocument();
    });
    expect(screen.queryByLabelText("Active client organization")).not.toBeInTheDocument();
    // Clients never send X-Organization-Id override headers even if sessionStorage had ORG_B
    expect((await buildAuthHeaders()).get("X-Organization-Id")).toBeNull();
  });

  it("blocks unauthenticated / initializing renders, sanitizes open-redirect state, and enforces reviewer vs admin routes", async () => {
    const fakeSupa = new FakeSupabaseAuthClient(null);
    registerSupabaseClientForTests(fakeSupa.asClient());

    // 1. Unauthenticated /app redirects to /login without firing domain queries or rendering protected content
    const domainProbeCalled = vi.fn();
    function ProtectedDomainPage() {
      domainProbeCalled();
      return <div>Secret Domain</div>;
    }

    const r1 = renderWithRouterAndProviders(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <ProtectedDomainPage />
            </AuthRouteGuard>
          }
        />
      </Routes>,
      ["/app"],
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^sign in$/i })).toBeInTheDocument();
    });
    expect(domainProbeCalled).not.toHaveBeenCalled();
    expect(screen.queryByText("Secret Domain")).not.toBeInTheDocument();
    r1.unmount();

    // 2. Open-redirect probe in location.state.from ("https://evil.com" / "//evil.com") resolves safely to "/app"
    fakeSupa.signInWithPasswordMock.mockImplementationOnce(async () => {
      const s = makeFakeSession("rev-tok", "rev-uid");
      fakeSupa.currentSession = s;
      return { data: { session: s, user: s.user }, error: null };
    });
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "rev-uid",
            organization_id: null,
            role: "reviewer",
            is_active: true,
            client: null,
            authorized_organizations: [ORG_A],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    const r2 = renderWithRouterAndProviders(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/app"
          element={
            <AuthRouteGuard>
              <div data-testid="safe-redirect-app">Safe Workspace</div>
            </AuthRouteGuard>
          }
        />
      </Routes>,
      [{ pathname: "/login", state: { from: "//evil.com/steal" } }],
    );

    fireEvent.change(screen.getByLabelText(/work email/i), {
      target: { value: "rev@relay.in" },
    });
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "valid-pass" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^sign in$/i }));

    await waitFor(() => {
      expect(screen.getByTestId("safe-redirect-app")).toBeInTheDocument();
    });
    r2.unmount();

    // 3. Reviewer can view /reviews but is blocked from /admin
    const r3 = renderWithRouterAndProviders(
      <Routes>
        <Route
          path="/reviews"
          element={
            <AuthRouteGuard>
              <div data-testid="reviews-ok">Reviews Permitted</div>
            </AuthRouteGuard>
          }
        />
        <Route
          path="/admin"
          element={
            <AuthRouteGuard>
              <div>Admin Blocked</div>
            </AuthRouteGuard>
          }
        />
      </Routes>,
      ["/reviews"],
    );
    await waitFor(() => {
      expect(screen.getByTestId("reviews-ok")).toBeInTheDocument();
    });
    r3.unmount();

    renderWithRouterAndProviders(
      <AuthRouteGuard>
        <div>Admin Should Not Render</div>
      </AuthRouteGuard>,
      ["/admin"],
    );
    expect(
      await screen.findByText(/you do not have access to this workspace area/i),
    ).toBeInTheDocument();
    expect(screen.queryByText("Admin Should Not Render")).not.toBeInTheDocument();
  });
});
