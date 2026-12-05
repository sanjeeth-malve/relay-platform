import type { AuthChangeEvent, Session } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider } from "../../app/roleContext";
import { MotionPreferenceProvider } from "../../context/MotionPreferenceContext";
import { WorkspaceShellProvider } from "../../context/WorkspaceShellContext";
import { UserPreferencesSync } from "../../hooks/useUserProfile";
import { ProfilePage } from "../../pages/ProfilePage";
import { SettingsPage } from "../../pages/SettingsPage";
import {
  registerSupabaseClientForTests,
  type SupabaseAuthClientLike,
} from "../../services/supabaseAuth";

const ORG_RELAY_DEMO = {
  id: "b1374282-bc9a-46e0-a223-b8950a889a26",
  name: "Relay Demo",
  gstin: "29AAACR1234A1Z5",
  state_code: "29",
  business_type: "pvt_ltd" as const,
  filing_frequency: "monthly" as const,
  is_active: true,
};

const ORG_VECTORS = {
  id: "22222222-0000-4000-8000-000000000002",
  name: "Vectors Pvt Ltd",
  gstin: "27AAACV5678B1Z2",
  state_code: "27",
  business_type: "pvt_ltd" as const,
  filing_frequency: "quarterly" as const,
  is_active: true,
};

class MockSupa {
  session: Session | null;
  signOutSpy = vi.fn(async () => ({ error: null }));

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
        signOut: this.signOutSpy,
        onAuthStateChange: (
          _cb: (event: AuthChangeEvent, session: Session | null) => void,
        ) => ({
          data: {
            subscription: {
              id: "sub-profile-test",
              callback: _cb,
              unsubscribe: () => {},
            },
          },
        }),
      },
    } as unknown as SupabaseAuthClientLike;
  }
}

function makeSession(sub: string, email: string, provider = "google"): Session {
  return {
    access_token: `tok-${sub}`,
    refresh_token: "ref-tok",
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    token_type: "bearer",
    user: {
      id: sub,
      aud: "authenticated",
      role: "authenticated",
      email,
      email_confirmed_at: "2026-12-01T10:00:00Z",
      last_sign_in_at: "2026-12-05T09:30:00Z",
      app_metadata: { provider },
      user_metadata: { email_verified: true },
      created_at: "2026-12-01T00:00:00Z",
    },
  } as Session;
}

function configureProdEnv() {
  (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: Record<string, unknown>;
    }
  ).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "http://localhost:8000",
    VITE_USE_MOCKS: "false",
    VITE_SUPABASE_URL: "https://relay-task2-profile.supabase.co",
    VITE_SUPABASE_ANON_KEY: "public-anon-key-test",
    DEV: false,
  };
}

function renderWithAppProviders(route = "/profile") {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MotionPreferenceProvider>
        <WorkspaceShellProvider>
          <AuthRoleProvider>
            <UserPreferencesSync />
            <MemoryRouter initialEntries={[route]}>
              <Routes>
                <Route path="/profile" element={<ProfilePage />} />
                <Route path="/settings" element={<SettingsPage />} />
              </Routes>
            </MemoryRouter>
          </AuthRoleProvider>
        </WorkspaceShellProvider>
      </MotionPreferenceProvider>
    </QueryClientProvider>,
  );
}

describe("Task 2 — Real Profile, Avatar Upload, Session Info, Tenant Resolution & Preferences", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    configureProdEnv();
    window.localStorage.clear();
    window.sessionStorage.clear();
    document.documentElement.removeAttribute("data-density");
    document.documentElement.removeAttribute("data-reduce-motion");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    registerSupabaseClientForTests(null);
    vi.restoreAllMocks();
  });

  it("loads authenticated profile, persists updates across reload, uploads/removes avatar, and triggers real sign-out", async () => {
    const supa = new MockSupa(
      makeSession("11111111-0000-4000-8000-000000000011", "meera@relaydemo.in"),
    );
    registerSupabaseClientForTests(supa.asClient());

    let serverProfile = {
      user_id: "11111111-0000-4000-8000-000000000011",
      email: "meera@relaydemo.in",
      display_name: "Meera Deshmukh",
      job_title: "Founder" as string | null,
      timezone: "Asia/Kolkata",
      role: "client",
      is_active: true,
      organization_id: ORG_RELAY_DEMO.id,
      client: ORG_RELAY_DEMO,
      authorized_organizations: [ORG_RELAY_DEMO],
      avatar_url: null as string | null,
      has_avatar: false,
      auth_mode: "prod",
      auth_provider: "google",
      email_verified: true,
      preferences: {
        default_period: null as string | null,
        default_document_kind: "invoice",
        default_report_export_format: "pdf",
        default_gst_return_view: "gstr1",
        notify_approval_required: true,
        notify_gst_filing_updates: true,
        auto_scroll_sse_logs: true,
        compact_data_density: false,
        reduce_ui_motion: false,
      },
      updated_at: "2026-12-05T10:00:00Z",
    };
    let lastPatchBody: Record<string, unknown> | undefined;

    globalThis.fetch = vi.fn(async (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: serverProfile.user_id,
            organization_id: serverProfile.organization_id,
            role: serverProfile.role,
            is_active: true,
            client: ORG_RELAY_DEMO,
            authorized_organizations: [ORG_RELAY_DEMO],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/profile") && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify(serverProfile), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/profile") && init?.method === "PATCH") {
        lastPatchBody = JSON.parse(String(init.body ?? "{}"));
        serverProfile = {
          ...serverProfile,
          display_name: String(lastPatchBody?.display_name ?? serverProfile.display_name),
          job_title:
            lastPatchBody?.job_title === null
              ? null
              : String(lastPatchBody?.job_title ?? serverProfile.job_title),
          timezone: String(lastPatchBody?.timezone ?? serverProfile.timezone),
          preferences: {
            ...serverProfile.preferences,
            ...((lastPatchBody?.preferences as Record<string, unknown>) ?? {}),
          } as typeof serverProfile.preferences,
        };
        return new Response(JSON.stringify(serverProfile), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/profile/avatar") && init?.method === "DELETE") {
        serverProfile = {
          ...serverProfile,
          avatar_url: null,
          has_avatar: false,
        };
        return new Response(null, { status: 204 });
      }
      return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
    }) as typeof globalThis.fetch;

    const firstMount = renderWithAppProviders("/profile");

    expect(await screen.findByDisplayValue("Meera Deshmukh")).toBeInTheDocument();
    expect(screen.getByDisplayValue("meera@relaydemo.in")).toBeInTheDocument();
    expect(screen.getByText("Relay Demo")).toBeInTheDocument();
    expect(screen.getByText(/Supabase Auth · Google OAuth/i)).toBeInTheDocument();
    expect(screen.getByText("Client Org Locked · Server Enforced")).toBeInTheDocument();

    // Ensure removed prototype strings never appear
    expect(screen.queryByText(/Alex Kumar/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Mock Profile/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Auth Not Connected/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Backend Enforced \(Planned\)/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Executive Comparison Report/i)).not.toBeInTheDocument();

    // Reject invalid SVG avatar upload cleanly on client before network
    const fileInput = screen.getByLabelText("Upload profile photo file");
    const badFile = new File(["<svg/>"], "bad.svg", { type: "image/svg+xml" });
    fireEvent.change(fileInput, { target: { files: [badFile] } });
    expect(
      await screen.findByText(/valid PNG, JPEG, or WebP image/i),
    ).toBeInTheDocument();

    // Validate period format before submitting PATCH
    fireEvent.change(screen.getByLabelText(/Default Accounting Period/i), {
      target: { value: "2026-13" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save Changes" }));
    expect(await screen.findByText(/YYYY-MM format/i)).toBeInTheDocument();
    expect(lastPatchBody).toBeUndefined();

    // Fix period + edit name and save -> persists via PATCH /api/v1/profile without protected fields
    fireEvent.change(screen.getByLabelText(/Full Name/i), {
      target: { value: "Meera Deshmukh-Patel" },
    });
    fireEvent.change(screen.getByLabelText(/Default Accounting Period/i), {
      target: { value: "2026-10" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save Changes" }));

    await waitFor(() => {
      expect(lastPatchBody).toBeDefined();
    });
    expect(lastPatchBody).not.toHaveProperty("role");
    expect(lastPatchBody).not.toHaveProperty("organization_id");
    expect(lastPatchBody).not.toHaveProperty("email");
    expect(lastPatchBody?.["display_name"]).toBe("Meera Deshmukh-Patel");

    // Simulate reload by unmounting and remounting -> sees persisted values
    firstMount.unmount();
    serverProfile = {
      ...serverProfile,
      avatar_url:
        "https://relay-task2-profile.supabase.co/storage/v1/object/sign/pic?token=t1",
      has_avatar: true,
    };

    renderWithAppProviders("/profile");
    expect(await screen.findByDisplayValue("Meera Deshmukh-Patel")).toBeInTheDocument();
    expect(await screen.findByDisplayValue("2026-10")).toBeInTheDocument();
    const avatarImg = screen.getByAltText(/Meera Deshmukh-Patel profile photo/i);
    expect(avatarImg).toHaveAttribute(
      "src",
      "https://relay-task2-profile.supabase.co/storage/v1/object/sign/pic?token=t1",
    );

    // Delete avatar -> DELETE /api/v1/profile/avatar
    fireEvent.click(screen.getByRole("button", { name: "Remove Photo" }));
    await waitFor(() => {
      expect(
        screen.queryByAltText(/Meera Deshmukh-Patel profile photo/i),
      ).not.toBeInTheDocument();
    });

    // Sign Out opens confirm dialog and invokes Supabase signOut
    fireEvent.click(screen.getByRole("button", { name: "Sign Out" }));
    const confirmBtn = await screen.findByRole("button", { name: "Sign out" });
    fireEvent.click(confirmBtn);
    await waitFor(() => {
      expect(supa.signOutSpy).toHaveBeenCalledTimes(1);
    });
  });

  it("supports staff multi-org switching and persists Settings Bookkeeping/GST preferences without mock banners", async () => {
    const supa = new MockSupa(
      makeSession("33333333-0000-4000-8000-000000000033", "ananya@relay.in", "email"),
    );
    registerSupabaseClientForTests(supa.asClient());

    const seenProfileOrgHeaders: (string | null)[] = [];
    let prefsState = {
      default_period: "2026-11" as string | null,
      default_document_kind: "invoice",
      default_report_export_format: "pdf",
      default_gst_return_view: "gstr1",
      notify_approval_required: true,
      notify_gst_filing_updates: true,
      auto_scroll_sse_logs: true,
      compact_data_density: false,
      reduce_ui_motion: false,
    };

    globalThis.fetch = vi.fn(async (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      const hdrs = new Headers(init?.headers);
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: "33333333-0000-4000-8000-000000000033",
            organization_id: null,
            role: "reviewer",
            is_active: true,
            client: null,
            authorized_organizations: [ORG_RELAY_DEMO, ORG_VECTORS],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/profile") && (!init?.method || init.method === "GET")) {
        const orgHdr = hdrs.get("X-Organization-Id");
        seenProfileOrgHeaders.push(orgHdr);
        const active = orgHdr === ORG_VECTORS.id ? ORG_VECTORS : ORG_RELAY_DEMO;
        return new Response(
          JSON.stringify({
            user_id: "33333333-0000-4000-8000-000000000033",
            email: "ananya@relay.in",
            display_name: "Ananya Rao",
            job_title: "Senior Reviewer",
            timezone: "Asia/Kolkata",
            role: "reviewer",
            is_active: true,
            organization_id: orgHdr ?? null,
            client: orgHdr ? active : null,
            authorized_organizations: [ORG_RELAY_DEMO, ORG_VECTORS],
            avatar_url: null,
            has_avatar: false,
            auth_mode: "prod",
            auth_provider: "email",
            email_verified: true,
            preferences: prefsState,
            updated_at: "2026-12-05T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/profile") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body ?? "{}"));
        prefsState = { ...prefsState, ...(body.preferences ?? {}) };
        return new Response(
          JSON.stringify({
            user_id: "33333333-0000-4000-8000-000000000033",
            email: "ananya@relay.in",
            display_name: "Ananya Rao",
            job_title: "Senior Reviewer",
            timezone: "Asia/Kolkata",
            role: "reviewer",
            is_active: true,
            organization_id: ORG_VECTORS.id,
            client: ORG_VECTORS,
            authorized_organizations: [ORG_RELAY_DEMO, ORG_VECTORS],
            avatar_url: null,
            has_avatar: false,
            auth_mode: "prod",
            auth_provider: "email",
            email_verified: true,
            preferences: prefsState,
            updated_at: "2026-12-05T10:05:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
    }) as typeof globalThis.fetch;

    window.sessionStorage.setItem(
      "relay_selected_org:33333333-0000-4000-8000-000000000033",
      ORG_RELAY_DEMO.id,
    );

    const profileView = renderWithAppProviders("/profile");
    expect(
      await screen.findByText("Staff Org Access · Server Verified"),
    ).toBeInTheDocument();
    expect(screen.getByText("Relay Demo")).toBeInTheDocument();

    // Switch active organization via staff dropdown -> sends Vectors Pvt Ltd header on next fetch
    fireEvent.click(screen.getByLabelText("Active client organization"));
    fireEvent.click(await screen.findByRole("option", { name: /Vectors Pvt Ltd/i }));
    await waitFor(() => {
      expect(seenProfileOrgHeaders).toContain(ORG_VECTORS.id);
    });
    profileView.unmount();

    // Render Settings page and verify zero mock labels + real preference persistence
    renderWithAppProviders("/settings");
    expect(await screen.findByText("Synced with Backend Profile")).toBeInTheDocument();
    expect(screen.queryByText(/Mock Settings/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/LOCAL PROTOTYPE/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("switch", { name: /Compact Data Density/i }));
    fireEvent.click(screen.getByRole("button", { name: "Save Preferences" }));
    await waitFor(() => {
      expect(document.documentElement.getAttribute("data-density")).toBe("compact");
    });
  });
});
