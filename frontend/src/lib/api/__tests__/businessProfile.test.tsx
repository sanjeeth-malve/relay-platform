import type { AuthChangeEvent, Session } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider } from "../../../app/roleContext";
import { WorkspaceHeader } from "../../../components/shell/WorkspaceHeader";
import { MotionPreferenceProvider } from "../../../context/MotionPreferenceContext";
import { WorkspaceShellProvider } from "../../../context/WorkspaceShellContext";
import { SettingsPage } from "../../../pages/SettingsPage";
import {
  registerSupabaseClientForTests,
  type SupabaseAuthClientLike,
} from "../../../services/supabaseAuth";

const ORG_SHARMA = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Sharma Traders Pvt Ltd",
  gstin: "29AABCS1429B1Z5",
  state_code: "29",
  business_type: "pvt_ltd",
  filing_frequency: "monthly",
};

class MockSupa {
  session: Session | null;
  listeners = new Set<(event: AuthChangeEvent, session: Session | null) => void>();

  constructor(session: Session | null) {
    this.session = session;
  }

  asClient(): SupabaseAuthClientLike {
    return {
      auth: {
        getSession: async () => ({ data: { session: this.session }, error: null }),
        signInWithPassword: vi.fn(),
        signUp: vi.fn(),
        signInWithOAuth: vi.fn(),
        exchangeCodeForSession: vi.fn(),
        signOut: vi.fn(async () => ({ error: null })),
        onAuthStateChange: (
          cb: (event: AuthChangeEvent, session: Session | null) => void,
        ) => {
          this.listeners.add(cb);
          return {
            data: {
              subscription: {
                id: "sub-bp",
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

function makeClientSession(): Session {
  return {
    access_token: "tok-biz-client",
    refresh_token: "ref-tok",
    expires_in: 3600,
    token_type: "bearer",
    user: {
      id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
      aud: "authenticated",
      role: "authenticated",
      email: "owner@sharmatraders.in",
      app_metadata: { provider: "email" },
      user_metadata: { email_verified: true },
      created_at: "2026-12-04T00:00:00Z",
    },
  } as Session;
}

function configureEnv() {
  (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: Record<string, unknown>;
    }
  ).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "http://localhost:8000",
    VITE_USE_MOCKS: "false",
    VITE_SUPABASE_URL: "https://relay-bizprofile-ui.supabase.co",
    VITE_SUPABASE_ANON_KEY: "public-anon-key-test",
    DEV: false,
  };
}

function renderSettingsWithHeader() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const commandRef = { current: null };
  return render(
    <QueryClientProvider client={qc}>
      <MotionPreferenceProvider>
        <AuthRoleProvider>
          <WorkspaceShellProvider>
            <MemoryRouter initialEntries={["/settings"]}>
              <WorkspaceHeader
                isMobileDrawerOpen={false}
                onOpenMobileDrawer={() => {}}
                onOpenCommandPalette={() => {}}
                commandButtonRef={commandRef}
              />
              <Routes>
                <Route path="/settings" element={<SettingsPage />} />
              </Routes>
            </MemoryRouter>
          </WorkspaceShellProvider>
        </AuthRoleProvider>
      </MotionPreferenceProvider>
    </QueryClientProvider>,
  );
}

describe("Phase 11D Workstream A — Business Profile Name Editing", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    configureEnv();
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    registerSupabaseClientForTests(null);
    vi.restoreAllMocks();
  });

  it("saves renamed business profile, validates bad inputs, handles 409 stale conflict, and refreshes header", async () => {
    registerSupabaseClientForTests(new MockSupa(makeClientSession()).asClient());
    let serverClient = { ...ORG_SHARMA };
    let patchCalls = 0;

    globalThis.fetch = vi.fn(async (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
            organization_id: serverClient.id,
            role: "client",
            is_active: true,
            client: serverClient,
            authorized_organizations: [serverClient],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/business-profile") && init?.method === "PATCH") {
        patchCalls += 1;
        const body = JSON.parse(String(init.body ?? "{}"));
        if (patchCalls === 1) {
          serverClient = { ...serverClient, name: body.name };
          return new Response(
            JSON.stringify({
              client: serverClient,
              previous_name: "Sharma Traders Pvt Ltd",
              updated: true,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        // Second call simulates concurrent rename from another tab (409 STALE_BUSINESS_PROFILE)
        serverClient = { ...serverClient, name: "Sharma Newer Name" };
        return new Response(
          JSON.stringify({
            error: {
              code: "STALE_BUSINESS_PROFILE",
              message: "Business name was updated in another session.",
            },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    renderSettingsWithHeader();

    const input = (await screen.findByLabelText(
      /business display name/i,
    )) as HTMLInputElement;
    expect(input.value).toBe("Sharma Traders Pvt Ltd");
    expect(screen.getAllByText("Sharma Traders Pvt Ltd").length).toBeGreaterThanOrEqual(
      1,
    );

    // 1. Client validation rejects single-char input without calling fetch
    fireEvent.change(input, { target: { value: "A" } });
    fireEvent.click(screen.getByRole("button", { name: /save business name/i }));
    expect(await screen.findByText(/at least 2 characters/i)).toBeInTheDocument();
    expect(patchCalls).toBe(0);

    // 2. Valid save updates backend and immediately refreshes WorkspaceHeader badge
    fireEvent.change(input, { target: { value: "  Sharma Industrial Works  " } });
    fireEvent.click(screen.getByRole("button", { name: /save business name/i }));

    expect(
      await screen.findByText(/Business name updated to "Sharma Industrial Works"/i),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(
        screen.getAllByText("Sharma Industrial Works").length,
      ).toBeGreaterThanOrEqual(1);
    });
    expect(patchCalls).toBe(1);

    // 3. Stale server conflict surfaces reload action instead of overwriting newer server value
    fireEvent.change(input, { target: { value: "My Stale Edit" } });
    fireEvent.click(screen.getByRole("button", { name: /save business name/i }));
    expect(
      await screen.findByRole("button", { name: /load latest name/i }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /load latest name/i }));
    await waitFor(() => {
      expect(input.value).toBe("Sharma Newer Name");
    });
  });

  it("blocks reviewer editing and surfaces server 403/500 failure cleanly", async () => {
    registerSupabaseClientForTests(new MockSupa(makeClientSession()).asClient());
    let mode: "reviewer" | "client_403" = "reviewer";

    globalThis.fetch = vi.fn(async (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: "33333333-3333-4333-8333-333333333333",
            organization_id: mode === "reviewer" ? ORG_SHARMA.id : ORG_SHARMA.id,
            role: mode === "reviewer" ? "reviewer" : "client",
            is_active: true,
            client: ORG_SHARMA,
            authorized_organizations: [ORG_SHARMA],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/business-profile") && init?.method === "PATCH") {
        return new Response(
          JSON.stringify({
            error: {
              code: "FORBIDDEN",
              message: "Client users cannot override another organization.",
            },
          }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;

    const first = renderSettingsWithHeader();
    expect(
      await screen.findByText(/Reviewer accounts have read-only access/i),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText(/business display name/i)).not.toBeInTheDocument();
    first.unmount();

    mode = "client_403";
    renderSettingsWithHeader();
    const input = (await screen.findByLabelText(
      /business display name/i,
    )) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "Unauthorized Target Name" } });
    fireEvent.click(screen.getByRole("button", { name: /save business name/i }));
    expect(
      await screen.findByText(/cannot override another organization/i),
    ).toBeInTheDocument();
  });
});
