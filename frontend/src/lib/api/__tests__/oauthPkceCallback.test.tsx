import type { Session } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider, useAuthRole } from "../../../app/roleContext";
import { AuthRouteGuard } from "../../../components/auth/AuthRouteGuard";
import { OAuthCallbackPage } from "../../../pages/OAuthCallbackPage";
import {
  deriveSupabaseStorageKey,
  exchangeOAuthCodeOnce,
  inspectPkceVerifierPresence,
  resetSupabaseClientCacheForTests,
  signInWithSupabaseGoogle,
  signInWithSupabasePassword,
  signOutSupabaseSession,
} from "../../../services/supabaseAuth";
import { setVerifiedSessionState } from "../../../utils/authSession";

const ORG_A = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Sharma Traders Pvt Ltd",
  gstin: "29AABCS1429B1Z5",
  state_code: "29",
  business_type: "pvt_ltd" as const,
  filing_frequency: "monthly" as const,
};

const SUPABASE_URL = "https://relaypkcetest.supabase.co";
const STORAGE_KEY = deriveSupabaseStorageKey(SUPABASE_URL);

function makeSupabaseSession(token: string, userId = "oauth-user-1"): Session {
  const nowSec = Math.floor(Date.now() / 1000);
  return {
    access_token: token,
    refresh_token: `refresh-${token}`,
    expires_in: 3600,
    expires_at: nowSec + 3600,
    token_type: "bearer",
    user: {
      id: userId,
      aud: "authenticated",
      role: "authenticated",
      email: "owner@sharmatraders.in",
      app_metadata: { provider: "google" },
      user_metadata: { full_name: "Aarav Sharma" },
      created_at: "2026-12-01T00:00:00Z",
    },
  } as Session;
}

function setPublicSupabaseEnv() {
  (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: Record<string, unknown>;
    }
  ).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "http://localhost:8000",
    VITE_USE_MOCKS: "false",
    VITE_SUPABASE_URL: SUPABASE_URL,
    VITE_SUPABASE_PUBLISHABLE_KEY: "sb_publishable_relay_test_key",
    DEV: false,
  };
}

function renderCallbackApp({
  initialEntry,
  strict = false,
}: {
  initialEntry: string;
  strict?: boolean;
}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  function AppProbe() {
    const { authStatus, role, selectedOrganizationId, sessionEmail } = useAuthRole();
    return (
      <div data-testid="pkce-app-probe">
        {authStatus}:{role}:{selectedOrganizationId}:{sessionEmail}
      </div>
    );
  }

  const tree = (
    <QueryClientProvider client={queryClient}>
      <AuthRoleProvider>
        <MemoryRouter initialEntries={[initialEntry]}>
          <Routes>
            <Route path="/auth/callback" element={<OAuthCallbackPage />} />
            <Route path="/login" element={<div>Login Route</div>} />
            <Route
              path="/app"
              element={
                <AuthRouteGuard>
                  <AppProbe />
                </AuthRouteGuard>
              }
            />
          </Routes>
        </MemoryRouter>
      </AuthRoleProvider>
    </QueryClientProvider>
  );

  return render(strict ? <StrictMode>{tree}</StrictMode> : tree);
}

describe("WP-11C PKCE Google OAuth Regression Suite (Real Supabase SDK Storage & Single-Flight Exchange)", () => {
  const originalFetch = globalThis.fetch;
  const originalLocation = window.location;

  beforeEach(() => {
    resetSupabaseClientCacheForTests();
    window.localStorage.clear();
    window.sessionStorage.clear();
    setVerifiedSessionState(false);
    setPublicSupabaseEnv();
  });

  afterEach(() => {
    resetSupabaseClientCacheForTests();
    globalThis.fetch = originalFetch;
    Object.defineProperty(window, "location", {
      configurable: true,
      value: originalLocation,
    });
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

  it("stores the PKCE verifier before redirect, uses identical storage after reload, exchanges once under StrictMode, and restores session", async () => {
    const assignMock = vi.fn();
    Object.defineProperty(window, "location", {
      configurable: true,
      value: {
        origin: "http://localhost:5173",
        href: "http://localhost:5173/login",
        pathname: "/login",
        search: "",
        hash: "",
        assign: assignMock,
      } as unknown as Location,
    });

    // Step 1: Initiate Google OAuth via real @supabase/supabase-js client.
    const startOutcome = await signInWithSupabaseGoogle();
    expect(startOutcome.ok).toBe(true);
    expect(assignMock).toHaveBeenCalledTimes(1);

    const authorizeUrl = new URL(String(assignMock.mock.calls[0][0]));
    expect(authorizeUrl.searchParams.get("provider")).toBe("google");
    expect(authorizeUrl.searchParams.get("redirect_to")).toBe(
      "http://localhost:5173/auth/callback",
    );
    expect(authorizeUrl.searchParams.get("code_challenge_method")).toBe("s256");
    expect(Boolean(authorizeUrl.searchParams.get("code_challenge"))).toBe(true);

    // Verifier MUST be stored in localStorage under canonical key before leaving the page.
    const preRedirectDiag = inspectPkceVerifierPresence();
    expect(preRedirectDiag.storageAvailable).toBe(true);
    expect(preRedirectDiag.storageKey).toBe(STORAGE_KEY);
    expect(preRedirectDiag.hasAnyVerifier).toBe(true);
    expect(window.localStorage.getItem(`${STORAGE_KEY}-code-verifier`)).not.toBeNull();

    // Step 2: Simulate full-page browser navigation back to /auth/callback?code=...
    // Reset client singleton cache (simulating fresh JS load), while localStorage persists.
    resetSupabaseClientCacheForTests();

    const replaceStateSpy = vi.fn();
    Object.defineProperty(window, "location", {
      configurable: true,
      value: {
        origin: "http://localhost:5173",
        href: "http://localhost:5173/auth/callback?code=google-auth-code-001",
        pathname: "/auth/callback",
        search: "?code=google-auth-code-001",
        hash: "",
        assign: assignMock,
      } as unknown as Location,
    });
    const origReplaceState = window.history.replaceState;
    window.history.replaceState = replaceStateSpy;

    const tokenSession = makeSupabaseSession("pkce-access-jwt-1", "oauth-user-1");
    let pkceTokenExchangeCalls = 0;

    globalThis.fetch = vi.fn(async (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.includes("/auth/v1/token") && url.includes("grant_type=pkce")) {
        pkceTokenExchangeCalls += 1;
        const parsedBody = JSON.parse(String(init?.body ?? "{}")) as {
          auth_code?: string;
          code_verifier?: string;
        };
        expect(parsedBody.auth_code).toBe("google-auth-code-001");
        expect(typeof parsedBody.code_verifier).toBe("string");
        expect((parsedBody.code_verifier ?? "").length).toBeGreaterThan(20);
        return new Response(JSON.stringify(tokenSession), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        const headers = new Headers(init?.headers);
        expect(headers.get("Authorization")).toBe("Bearer pkce-access-jwt-1");
        return new Response(
          JSON.stringify({
            user_id: "oauth-user-1",
            organization_id: ORG_A.id,
            role: "client",
            is_active: true,
            client: ORG_A,
            authorized_organizations: [ORG_A],
            email: "owner@sharmatraders.in",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    try {
      renderCallbackApp({
        initialEntry: "/auth/callback?code=google-auth-code-001",
        strict: true,
      });

      await waitFor(() => {
        expect(screen.getByTestId("pkce-app-probe")).toHaveTextContent(
          `authenticated:client:${ORG_A.id}:owner@sharmatraders.in`,
        );
      });
    } finally {
      window.history.replaceState = origReplaceState;
    }

    // Even under React StrictMode + AuthRoleProvider startup, code was exchanged ONCE.
    expect(pkceTokenExchangeCalls).toBe(1);

    // URL parameters are cleaned only after successful exchange.
    expect(replaceStateSpy).toHaveBeenCalled();

    // Real session persisted in localStorage; PKCE verifier consumed and cleaned up.
    expect(window.localStorage.getItem(STORAGE_KEY)).not.toBeNull();
    expect(window.localStorage.getItem(`${STORAGE_KEY}-code-verifier`)).toBeNull();
  });

  it("cannot exchange the same authorization code twice and resets replay cache on sign-out", async () => {
    // Store verifier first via OAuth initiation
    Object.defineProperty(window, "location", {
      configurable: true,
      value: {
        origin: "http://localhost:5173",
        href: "http://localhost:5173/login",
        pathname: "/login",
        search: "",
        hash: "",
        assign: vi.fn(),
      } as unknown as Location,
    });
    await signInWithSupabaseGoogle();

    const tokenSession = makeSupabaseSession("single-use-jwt", "oauth-user-2");
    let pkceTokenExchangeCalls = 0;

    globalThis.fetch = vi.fn(async (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.includes("/auth/v1/token") && url.includes("grant_type=pkce")) {
        pkceTokenExchangeCalls += 1;
        return new Response(JSON.stringify(tokenSession), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/auth/v1/logout")) {
        return new Response(null, { status: 204 });
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    // Concurrent calls share the exact same single-flight exchange.
    const [first, second] = await Promise.all([
      exchangeOAuthCodeOnce("single-use-code"),
      exchangeOAuthCodeOnce("single-use-code"),
    ]);
    expect(first.ok).toBe(true);
    expect(second.ok).toBe(true);
    expect(pkceTokenExchangeCalls).toBe(1);

    // Subsequent duplicate attempt does NOT re-call /token?grant_type=pkce.
    const third = await exchangeOAuthCodeOnce("single-use-code");
    expect(third.ok).toBe(true);
    if (third.ok) {
      expect(third.alreadyExchanged).toBe(true);
    }
    expect(pkceTokenExchangeCalls).toBe(1);

    // After sign-out, replay cache is cleared and verifier was removed -> cannot replay old code.
    await signOutSupabaseSession();
    const afterLogout = await exchangeOAuthCodeOnce("single-use-code");
    expect(afterLogout.ok).toBe(false);
    if (!afterLogout.ok) {
      expect(afterLogout.kind).toBe("pkce_verifier_missing");
    }
    expect(pkceTokenExchangeCalls).toBe(1);
  });

  it("shows a helpful recovery error without crashing when the PKCE verifier is missing from storage", async () => {
    window.localStorage.clear();
    let tokenCalls = 0;
    globalThis.fetch = vi.fn(async () => {
      tokenCalls += 1;
      return new Response("{}", { status: 500 });
    }) as typeof fetch;

    renderCallbackApp({
      initialEntry: "/auth/callback?code=orphan-code-without-verifier",
      strict: true,
    });

    expect(
      await screen.findByText(/Unable to complete Google sign-in/i),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(/PKCE security token in storage/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Back to sign in/i })).toHaveAttribute(
      "href",
      "/login",
    );
    expect(tokenCalls).toBe(0);
  });

  it("does not clear a pending PKCE verifier during /auth/callback startup even if an old session is in storage", async () => {
    Object.defineProperty(window, "location", {
      configurable: true,
      value: {
        origin: "http://localhost:5173",
        href: "http://localhost:5173/login",
        pathname: "/login",
        search: "",
        hash: "",
        assign: vi.fn(),
      } as unknown as Location,
    });

    await signInWithSupabaseGoogle();
    expect(inspectPkceVerifierPresence().hasAnyVerifier).toBe(true);

    // Seed an expired/revoked prior session alongside the in-flight PKCE verifier.
    const staleSession = makeSupabaseSession("stale-expired-jwt", "old-user");
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(staleSession));
    resetSupabaseClientCacheForTests();

    Object.defineProperty(window, "location", {
      configurable: true,
      value: {
        origin: "http://localhost:5173",
        href: "http://localhost:5173/auth/callback?code=fresh-code-over-stale-session",
        pathname: "/auth/callback",
        search: "?code=fresh-code-over-stale-session",
        hash: "",
        assign: vi.fn(),
      } as unknown as Location,
    });

    const freshSession = makeSupabaseSession("fresh-google-jwt", "oauth-user-3");
    let pkceExchangeCount = 0;
    let authMeCount = 0;

    globalThis.fetch = vi.fn(async (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.includes("/auth/v1/token") && url.includes("grant_type=pkce")) {
        pkceExchangeCount += 1;
        return new Response(JSON.stringify(freshSession), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        authMeCount += 1;
        const headers = new Headers(init?.headers);
        expect(headers.get("Authorization")).toBe("Bearer fresh-google-jwt");
        return new Response(
          JSON.stringify({
            user_id: "oauth-user-3",
            organization_id: ORG_A.id,
            role: "client",
            is_active: true,
            client: ORG_A,
            authorized_organizations: [ORG_A],
            email: "owner@sharmatraders.in",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    renderCallbackApp({
      initialEntry: "/auth/callback?code=fresh-code-over-stale-session",
      strict: true,
    });

    await waitFor(() => {
      expect(screen.getByTestId("pkce-app-probe")).toHaveTextContent(
        `authenticated:client:${ORG_A.id}:owner@sharmatraders.in`,
      );
    });
    expect(pkceExchangeCount).toBe(1);
    expect(authMeCount).toBeGreaterThanOrEqual(1);
  });

  it("preserves email/password login, session persistence, and sign-out behavior with real SDK configuration", async () => {
    const pwSession = makeSupabaseSession("password-jwt-1", "pw-user-1");
    globalThis.fetch = vi.fn(async (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.includes("/auth/v1/token") && url.includes("grant_type=password")) {
        return new Response(JSON.stringify(pwSession), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/auth/v1/logout")) {
        return new Response(null, { status: 204 });
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    const signInOutcome = await signInWithSupabasePassword(
      "owner@sharmatraders.in",
      "StrongPass123!",
    );
    expect(signInOutcome.ok).toBe(true);
    expect(window.localStorage.getItem(STORAGE_KEY)).not.toBeNull();

    await signOutSupabaseSession();
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
  });
});
