import type { AuthChangeEvent, Session } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider, useAuthRole } from "../../../app/roleContext";
import { AuthRouteGuard } from "../../../components/auth/AuthRouteGuard";
import { OrganizationSelector } from "../../../components/auth/OrganizationSelector";
import { DashboardPage } from "../../../pages/DashboardPage";
import { LoginPage } from "../../../pages/LoginPage";
import { OAuthCallbackPage } from "../../../pages/OAuthCallbackPage";
import { OnboardingPage } from "../../../pages/OnboardingPage";
import {
  registerSupabaseClientForTests,
  type SupabaseAuthClientLike,
} from "../../../services/supabaseAuth";
import { setVerifiedSessionState } from "../../../utils/authSession";

const ORG_EXISTING = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Sharma Traders Pvt Ltd",
  gstin: "29AABCS1429B1Z5",
  state_code: "29",
  business_type: "pvt_ltd",
  filing_frequency: "monthly",
};

const ORG_NEW = {
  id: "33333333-3333-4333-8333-333333333333",
  name: "Kaveri Retail Enterprises",
  gstin: null,
  state_code: "29",
  business_type: "retail_shop",
  filing_frequency: "none",
};

class MockSupabaseAuth {
  currentSession: Session | null = null;
  listeners = new Set<(event: AuthChangeEvent, session: Session | null) => void>();
  signInWithPasswordMock = vi.fn();
  signUpMock = vi.fn();
  signInWithOAuthMock = vi.fn();
  exchangeCodeMock = vi.fn();
  signOutMock = vi.fn(async () => {
    this.currentSession = null;
    for (const cb of this.listeners) cb("SIGNED_OUT", null);
    return { error: null };
  });

  constructor(initial: Session | null = null) {
    this.currentSession = initial;
  }

  asClient(): SupabaseAuthClientLike {
    return {
      auth: {
        getSession: async () => ({ data: { session: this.currentSession }, error: null }),
        signInWithPassword: this.signInWithPasswordMock,
        signUp: this.signUpMock,
        signInWithOAuth: this.signInWithOAuthMock,
        exchangeCodeForSession: this.exchangeCodeMock,
        signOut: this.signOutMock,
        onAuthStateChange: (cb: (e: AuthChangeEvent, s: Session | null) => void) => {
          this.listeners.add(cb);
          return {
            data: {
              subscription: {
                id: "sub-p11d",
                callback: cb,
                unsubscribe: () => this.listeners.delete(cb),
              },
            },
          };
        },
      },
    } as unknown as SupabaseAuthClientLike;
  }
}

function makeSession(token: string, uid: string, email = "newowner@biz.in"): Session {
  return {
    access_token: token,
    refresh_token: "ref-tok",
    expires_in: 3600,
    token_type: "bearer",
    user: {
      id: uid,
      aud: "authenticated",
      role: "authenticated",
      email,
      app_metadata: { provider: "google" },
      user_metadata: { full_name: "Ananya Deshmukh", email_verified: true },
      created_at: "2026-12-04T00:00:00Z",
    },
  } as Session;
}

function setPublicSupabaseTestEnv() {
  (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: Record<string, unknown>;
    }
  ).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "http://localhost:8000",
    VITE_USE_MOCKS: "false",
    VITE_SUPABASE_URL: "https://relay-phase11d-ui.supabase.co",
    VITE_SUPABASE_ANON_KEY: "public-anon-key-for-tests",
    DEV: false,
  };
}

function renderOnboardingApp(
  initialEntries: string[],
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthRoleProvider>
        <MemoryRouter initialEntries={initialEntries}>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/auth/callback" element={<OAuthCallbackPage />} />
            <Route path="/onboarding" element={<OnboardingPage />} />
            <Route
              path="/app"
              element={
                <AuthRouteGuard>
                  <DashboardPage />
                </AuthRouteGuard>
              }
            />
            <Route
              path="/bookkeeping"
              element={
                <AuthRouteGuard>
                  <div data-testid="bookkeeping-page">Bookkeeping Allowed</div>
                </AuthRouteGuard>
              }
            />
          </Routes>
        </MemoryRouter>
      </AuthRoleProvider>
    </QueryClientProvider>,
  );
}

describe("Phase 11D Self-Service Business Onboarding UI & State Machine", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    setVerifiedSessionState(false);
    setPublicSupabaseTestEnv();
  });

  afterEach(() => {
    registerSupabaseClientForTests(null);
    globalThis.fetch = originalFetch;
    window.localStorage.clear();
    window.sessionStorage.clear();
    setVerifiedSessionState(false);
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: Record<string, unknown>;
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_USE_MOCKS: "true",
      VITE_API_BASE_URL: "http://localhost:8000",
      DEV: true,
    };
  });

  it("redirects unauthenticated visitors from /onboarding to /login and blocks unregistered users from /bookkeeping", async () => {
    const supa = new MockSupabaseAuth(null);
    registerSupabaseClientForTests(supa.asClient());

    const r1 = renderOnboardingApp(["/onboarding"]);
    expect(await screen.findByRole("button", { name: /^sign in$/i })).toBeInTheDocument();
    r1.unmount();

    // Authenticated unregistered user attempting /bookkeeping -> forced into /onboarding
    supa.currentSession = makeSession("tok-unreg", "uid-unreg");
    globalThis.fetch = vi.fn(async (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            error: {
              code: "FORBIDDEN",
              message: "Authenticated user profile is not provisioned.",
            },
          }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/onboarding/status")) {
        return new Response(
          JSON.stringify({
            lifecycle_state: "authenticated_unregistered",
            user_id: "uid-unreg",
            verified_email: "newowner@biz.in",
            email_verified: true,
            suggested_full_name: "Ananya Deshmukh",
            has_profile: false,
            role: null,
            is_active: true,
            organization_id: null,
            client: null,
            registration: null,
            can_register: true,
            recovery_available: false,
            redirect_to: "/onboarding",
            message: "Complete registration.",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    renderOnboardingApp(["/bookkeeping"]);
    expect(
      await screen.findByText(/Register your business workspace/i),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("bookkeeping-page")).not.toBeInTheDocument();
  });

  it("supports Google OAuth -> prefilled locked verified email -> multi-step navigation -> draft save -> Non-GST submit -> honest workspace", async () => {
    const supa = new MockSupabaseAuth(null);
    registerSupabaseClientForTests(supa.asClient());

    const newSess = makeSession("tok-google-new", "uid-new-1", "verified-owner@biz.in");
    supa.exchangeCodeMock.mockImplementation(async () => {
      supa.currentSession = newSess;
      return { data: { session: newSess }, error: null };
    });

    let provisioned = false;
    const savedDraftPayloads: unknown[] = [];
    const submitIdempotencyKeys: string[] = [];

    globalThis.fetch = vi.fn(async (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        if (!provisioned) {
          return new Response(
            JSON.stringify({
              error: {
                code: "FORBIDDEN",
                message: "Authenticated user profile is not provisioned.",
              },
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({
            user_id: "uid-new-1",
            organization_id: ORG_NEW.id,
            role: "client",
            is_active: true,
            client: ORG_NEW,
            authorized_organizations: [ORG_NEW],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/onboarding/status")) {
        return new Response(
          JSON.stringify({
            lifecycle_state: provisioned
              ? "onboarding_completed"
              : "authenticated_unregistered",
            user_id: "uid-new-1",
            verified_email: "verified-owner@biz.in",
            email_verified: true,
            suggested_full_name: "Ananya Deshmukh",
            has_profile: provisioned,
            role: provisioned ? "client" : null,
            is_active: true,
            organization_id: provisioned ? ORG_NEW.id : null,
            client: provisioned ? ORG_NEW : null,
            registration: null,
            can_register: !provisioned,
            recovery_available: false,
            redirect_to: provisioned ? "/app" : "/onboarding",
            message: "Ready",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/onboarding/draft")) {
        savedDraftPayloads.push(JSON.parse(String(init?.body ?? "{}")));
        return new Response(
          JSON.stringify({
            id: "reg-1",
            user_id: "uid-new-1",
            organization_id: null,
            status: "draft",
            lifecycle_state: "onboarding_in_progress",
            owner_full_name: "Ananya Deshmukh",
            owner_email: "verified-owner@biz.in",
            owner_email_verified: true,
            composition_scheme: false,
            gst_format_validated_only: true,
            pan_provided: false,
            billing_same_as_principal: true,
            base_currency: "INR",
            accuracy_confirmed: false,
            terms_accepted: false,
            privacy_acknowledged: false,
            created_at: "2026-12-04T00:00:00Z",
            updated_at: "2026-12-04T00:00:01Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/onboarding/submit")) {
        const body = JSON.parse(String(init?.body ?? "{}"));
        submitIdempotencyKeys.push(String(body.idempotency_key));
        // Fail once cleanly to verify retry keeps identical idempotency key!
        if (submitIdempotencyKeys.length === 1) {
          return new Response(
            JSON.stringify({
              error: { code: "SERVICE_UNAVAILABLE", message: "Temporary timeout" },
            }),
            { status: 503, headers: { "Content-Type": "application/json" } },
          );
        }
        provisioned = true;
        return new Response(
          JSON.stringify({
            lifecycle_state: "onboarding_completed",
            registration: {
              id: "reg-1",
              user_id: "uid-new-1",
              organization_id: ORG_NEW.id,
              status: "completed",
              lifecycle_state: "onboarding_completed",
              owner_email_verified: true,
              composition_scheme: false,
              gst_format_validated_only: true,
              pan_provided: false,
              billing_same_as_principal: true,
              base_currency: "INR",
              accuracy_confirmed: true,
              terms_accepted: true,
              privacy_acknowledged: true,
              created_at: "2026-12-04T00:00:00Z",
              updated_at: "2026-12-04T00:00:02Z",
            },
            client: ORG_NEW,
            organization_id: ORG_NEW.id,
            auth_me_refresh_required: true,
            idempotent_replay: false,
            welcome_message:
              "Welcome to Kaveri Retail Enterprises. Your RELAY workspace is ready.",
            redirect_to: "/app",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(["stale-key"], "stale-data");

    renderOnboardingApp(["/auth/callback?code=google-new-owner-code"], qc);

    // Lands automatically on /onboarding with verified email locked
    const emailInput = (await screen.findByLabelText(
      /contact email/i,
    )) as HTMLInputElement;
    expect(emailInput.value).toBe("verified-owner@biz.in");
    expect(emailInput.readOnly).toBe(true);

    // Step 1 validation fails on empty mobile, then succeeds when filled
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));
    expect(await screen.findByText(/10-digit Indian mobile number/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/mobile number/i), {
      target: { value: "9876543210" },
    });
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));

    // Step 2 Business identity + Back navigation check
    expect(
      await screen.findByLabelText(/shop \/ business display name/i),
    ).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/shop \/ business display name/i), {
      target: { value: "Kaveri Retail Enterprises" },
    });
    fireEvent.change(screen.getByLabelText(/industry \/ category/i), {
      target: { value: "Retail" },
    });
    fireEvent.click(screen.getByRole("button", { name: /back/i }));
    expect((screen.getByLabelText(/mobile number/i) as HTMLInputElement).value).toBe(
      "9876543210",
    );
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));
    fireEvent.click(await screen.findByRole("button", { name: /continue/i }));

    // Step 3 Non-GST selection (unregistered business supported cleanly without GSTIN)
    fireEvent.click(
      await screen.findByLabelText(/No, unregistered \/ Non-GST business/i),
    );
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));

    // Step 4 Business Address
    fireEvent.change(await screen.findByLabelText(/^address line 1/i), {
      target: { value: "42 MG Road" },
    });
    fireEvent.change(screen.getByLabelText(/^city \/ town/i), {
      target: { value: "Bengaluru" },
    });
    fireEvent.change(screen.getByLabelText(/^pin code/i), {
      target: { value: "560001" },
    });
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));

    // Step 5 Bookkeeping Setup
    await screen.findByLabelText(/financial year/i);
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));

    // Step 6 Review & Consent
    fireEvent.click(
      await screen.findByLabelText(/confirm the business and tax details/i),
    );
    fireEvent.click(screen.getByLabelText(/Terms of Service/i));
    fireEvent.click(screen.getByLabelText(/Privacy Policy/i));

    // First submit returns 503 -> retry uses EXACT same idempotency key and succeeds!
    fireEvent.click(screen.getByRole("button", { name: /Create Business Workspace/i }));
    expect(await screen.findByText(/Temporary timeout/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Create Business Workspace/i }));

    // Redirects to honest zero-activity client dashboard with welcome message & cleared stale cache
    expect(
      await screen.findByText(/Welcome to Kaveri Retail Enterprises/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/No invoices or bank transactions recorded yet/i),
    ).toBeInTheDocument();
    expect(submitIdempotencyKeys.length).toBe(2);
    expect(submitIdempotencyKeys[0]).toBe(submitIdempotencyKeys[1]);
    expect(savedDraftPayloads.length).toBeGreaterThanOrEqual(4);
    expect(qc.getQueryData(["stale-key"])).toBeUndefined();
  });

  it("resumes saved draft and handles recovery reconciliation, email/password sign-up, and returning client/staff bypass", async () => {
    const supa = new MockSupabaseAuth(null);
    registerSupabaseClientForTests(supa.asClient());

    // 1. Email/password Create Account confirmation message
    supa.signUpMock.mockResolvedValueOnce({
      data: { user: { id: "u-signup" }, session: null },
      error: null,
    });
    const rLogin = renderOnboardingApp(["/login"]);
    fireEvent.click(screen.getByRole("tab", { name: /create account/i }));
    fireEvent.change(screen.getByLabelText(/full name/i), {
      target: { value: "Founder NewCo" },
    });
    fireEvent.change(screen.getByLabelText(/work email/i), {
      target: { value: "founder@newco.in" },
    });
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "StrongPassword!123" },
    });
    fireEvent.change(screen.getByLabelText(/confirm password/i), {
      target: { value: "StrongPassword!123" },
    });
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: /^create account$/i }));
    expect(
      await screen.findByText(/Check your inbox for a confirmation link/i),
    ).toBeInTheDocument();
    rLogin.unmount();

    // 2. Returning user with saved draft resumes on /onboarding with saved values
    supa.currentSession = makeSession("tok-draft", "uid-draft", "draft@biz.in");
    globalThis.fetch = vi.fn(async (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            error: {
              code: "FORBIDDEN",
              message: "Authenticated user profile is not provisioned.",
            },
          }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/onboarding/status")) {
        return new Response(
          JSON.stringify({
            lifecycle_state: "onboarding_in_progress",
            user_id: "uid-draft",
            verified_email: "draft@biz.in",
            email_verified: true,
            has_profile: false,
            role: null,
            is_active: true,
            organization_id: null,
            client: null,
            registration: {
              id: "reg-draft",
              user_id: "uid-draft",
              organization_id: null,
              status: "draft",
              lifecycle_state: "onboarding_in_progress",
              owner_full_name: "Meera Nair",
              owner_email: "draft@biz.in",
              owner_email_verified: true,
              owner_mobile: "+919988776655",
              business_display_name: "Nair Spices",
              composition_scheme: false,
              gst_format_validated_only: true,
              pan_provided: false,
              billing_same_as_principal: true,
              base_currency: "INR",
              accuracy_confirmed: false,
              terms_accepted: false,
              privacy_acknowledged: false,
              created_at: "2026-12-04T00:00:00Z",
              updated_at: "2026-12-04T00:00:00Z",
            },
            can_register: true,
            recovery_available: false,
            redirect_to: "/onboarding",
            message: "Resume draft.",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    const rDraft = renderOnboardingApp(["/onboarding"]);
    expect(
      ((await screen.findByLabelText(/full legal name/i)) as HTMLInputElement).value,
    ).toBe("Meera Nair");
    expect((screen.getByLabelText(/mobile number/i) as HTMLInputElement).value).toBe(
      "+919988776655",
    );
    rDraft.unmount();

    // 3. Recovery state reconciles completed org and sends user cleanly to /app
    let recoveredCompleted = false;
    globalThis.fetch = vi.fn(async (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        if (!recoveredCompleted) {
          return new Response(
            JSON.stringify({
              error: {
                code: "FORBIDDEN",
                message: "Authenticated user profile is not provisioned.",
              },
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({
            user_id: "uid-draft",
            organization_id: ORG_EXISTING.id,
            role: "client",
            is_active: true,
            client: ORG_EXISTING,
            authorized_organizations: [ORG_EXISTING],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/onboarding/status")) {
        return new Response(
          JSON.stringify({
            lifecycle_state: recoveredCompleted
              ? "onboarding_completed"
              : "onboarding_recovery_required",
            user_id: "uid-draft",
            verified_email: "draft@biz.in",
            email_verified: true,
            has_profile: recoveredCompleted,
            role: recoveredCompleted ? "client" : null,
            is_active: true,
            organization_id: recoveredCompleted ? ORG_EXISTING.id : null,
            client: recoveredCompleted ? ORG_EXISTING : null,
            registration: null,
            can_register: false,
            recovery_available: !recoveredCompleted,
            redirect_to: recoveredCompleted ? "/app" : "/onboarding",
            message: "Interrupted registration requires check.",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/onboarding/recover")) {
        recoveredCompleted = true;
        return new Response(
          JSON.stringify({
            lifecycle_state: "onboarding_completed",
            recovered: true,
            client: ORG_EXISTING,
            organization_id: ORG_EXISTING.id,
            registration: null,
            message: "Recovered workspace.",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    const rRecover = renderOnboardingApp(["/onboarding"]);
    fireEvent.click(
      await screen.findByRole("button", { name: /Check & Resume Registration/i }),
    );
    expect(
      await screen.findByRole("heading", { level: 1, name: /Sharma Traders Pvt Ltd/i }),
    ).toBeInTheDocument();
    rRecover.unmount();

    // 4. Existing staff visiting /onboarding redirects back to staff /app org selector flow
    globalThis.fetch = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            user_id: "rev-uid",
            organization_id: null,
            role: "reviewer",
            is_active: true,
            client: null,
            authorized_organizations: [ORG_EXISTING],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ) as typeof fetch;

    function StaffProbe() {
      const { role, selectedOrganizationId } = useAuthRole();
      return (
        <div data-testid="staff-probe">
          <OrganizationSelector variant="header" />
          {role}:{selectedOrganizationId}
        </div>
      );
    }

    const rStaff = render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthRoleProvider>
          <MemoryRouter initialEntries={["/onboarding"]}>
            <Routes>
              <Route path="/onboarding" element={<OnboardingPage />} />
              <Route
                path="/app"
                element={
                  <AuthRouteGuard>
                    <StaffProbe />
                  </AuthRouteGuard>
                }
              />
            </Routes>
          </MemoryRouter>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("staff-probe")).toHaveTextContent(
        `reviewer:${ORG_EXISTING.id}`,
      );
    });
    rStaff.unmount();
  });
});
