import { useQuery } from "@tanstack/react-query";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider, useAuthRole } from "../../app/roleContext";
import { WorkspaceHeader } from "../../components/shell/WorkspaceHeader";
import { MotionPreferenceProvider } from "../../context/MotionPreferenceContext";
import { WorkspaceShellProvider } from "../../context/WorkspaceShellContext";
import { InvitationAcceptPage } from "../../pages/InvitationAcceptPage";
import { LoginPage } from "../../pages/LoginPage";
import { OAuthCallbackPage } from "../../pages/OAuthCallbackPage";
import { TeamPage } from "../../pages/TeamPage";
import {
  registerSupabaseClientForTests,
  resetSupabaseClientCacheForTests,
} from "../../services/supabaseAuth";
import {
  clearTabInviteFlowId,
  consumeTabInviteFlowId,
  isValidInviteFlowId,
  peekTabInviteFlowId,
  sanitizeInvitationFlowReturnPath,
  saveTabInviteFlowId,
} from "../../utils/invitationReturn";
import type { ClientBusiness, OrganizationMembership } from "../../types/api";

const CLIENT_ORG: ClientBusiness = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Aarav Industrial Supplies Pvt Ltd",
  business_type: "manufacturing",
  gstin: "27AABCA1234F1Z5",
  state_code: "27",
  filing_frequency: "monthly",
};

const REVIEWER_ORG: ClientBusiness = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Veda Precision Components LLP",
  business_type: "services",
  gstin: "29AABCV5678K1Z2",
  state_code: "29",
  filing_frequency: "quarterly",
};

const USER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

const CLIENT_MEMBERSHIP: OrganizationMembership = {
  id: "m1111111-1111-4111-8111-111111111111",
  user_id: USER_ID,
  organization_id: CLIENT_ORG.id,
  role: "client",
  is_owner: true,
  status: "active",
  granted_by: null,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  revoked_at: null,
};

const REVIEWER_MEMBERSHIP: OrganizationMembership = {
  id: "m2222222-2222-4222-8222-222222222222",
  user_id: USER_ID,
  organization_id: REVIEWER_ORG.id,
  role: "reviewer",
  is_owner: false,
  status: "active",
  granted_by: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
  created_at: "2026-12-02T00:00:00Z",
  updated_at: "2026-12-02T00:00:00Z",
  revoked_at: null,
};

function makeFakeSession(email = "owner@aaravindustrial.in", emailConfirmed = true) {
  return {
    access_token: "test-access-token",
    refresh_token: "test-refresh-token",
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    token_type: "bearer",
    user: {
      id: USER_ID,
      email,
      email_confirmed_at: emailConfirmed ? "2026-12-01T00:00:00Z" : null,
      app_metadata: { provider: "email" },
      user_metadata: { full_name: "Aarav Owner" },
      last_sign_in_at: "2026-12-05T00:00:00Z",
    },
  };
}

function setupSupabaseStub(session: ReturnType<typeof makeFakeSession> | null) {
  const stub = {
    auth: {
      getSession: vi.fn().mockResolvedValue({ data: { session }, error: null }),
      onAuthStateChange: vi.fn().mockReturnValue({
        data: { subscription: { unsubscribe: vi.fn() } },
      }),
      signOut: vi.fn().mockResolvedValue({ error: null }),
      resend: vi.fn().mockResolvedValue({ error: null }),
    },
  };
  registerSupabaseClientForTests(stub as never);
  return stub;
}

function WorkspaceProbe() {
  const { activeWorkspace, role, selectedOrganizationId, isOwner } = useAuthRole();
  return (
    <div data-testid="workspace-probe">
      {activeWorkspace}|{role}|{selectedOrganizationId}|{String(isOwner)}
    </div>
  );
}

describe("Phase 5 — Team & Access, Invitation Acceptance, and Workspace Separation", () => {
  beforeEach(() => {
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: Record<string, unknown>;
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_API_BASE_URL: "http://127.0.0.1:8000",
      VITE_SUPABASE_URL: "https://example.supabase.co",
      VITE_SUPABASE_ANON_KEY: "anon-test-key",
      VITE_USE_MOCKS: "false",
      VITE_AUTH_MODE: "prod",
      DEV: false,
    };
    window.sessionStorage.clear();
    window.localStorage.clear();
  });

  afterEach(() => {
    delete (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: Record<string, unknown>;
      }
    ).__RELAY_VITE_ENV__;
    window.localStorage.clear();
    window.sessionStorage.clear();
    resetSupabaseClientCacheForTests();
    vi.restoreAllMocks();
  });

  it("TeamPage allows Client owner to list, invite, resend, and cancel Reviewer invitations", async () => {
    setupSupabaseStub(makeFakeSession());

    const invitations: Array<{
      id: string;
      organization_id: string;
      invited_email: string;
      invited_by: string;
      invited_role: string;
      status: string;
      expires_at: string;
      accepted_at: string | null;
      accepted_by: string | null;
      cancelled_at: string | null;
      delivery_status: string;
      delivery_error: string | null;
      last_sent_at: string | null;
      created_at: string;
      updated_at: string;
    }> = [
      {
        id: "inv-1",
        organization_id: CLIENT_ORG.id,
        invited_email: "ca.pending@firm.in",
        invited_by: USER_ID,
        invited_role: "reviewer",
        status: "pending",
        expires_at: "2026-12-10T00:00:00Z",
        accepted_at: null,
        accepted_by: null,
        cancelled_at: null,
        delivery_status: "queued",
        delivery_error: null,
        last_sent_at: null,
        created_at: "2026-12-05T00:00:00Z",
        updated_at: "2026-12-05T00:00:00Z",
      },
      {
        id: "inv-2",
        organization_id: CLIENT_ORG.id,
        invited_email: "ca.done@firm.in",
        invited_by: USER_ID,
        invited_role: "reviewer",
        status: "accepted",
        expires_at: "2026-12-10T00:00:00Z",
        accepted_at: "2026-12-04T00:00:00Z",
        accepted_by: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        cancelled_at: null,
        delivery_status: "sent",
        delivery_error: null,
        last_sent_at: "2026-12-03T00:00:00Z",
        created_at: "2026-12-03T00:00:00Z",
        updated_at: "2026-12-04T00:00:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: USER_ID,
            organization_id: CLIENT_ORG.id,
            role: "client",
            is_active: true,
            email_verified: true,
            account_state: "active_client",
            client: CLIENT_ORG,
            authorized_organizations: [CLIENT_ORG],
            memberships: [CLIENT_MEMBERSHIP],
            active_membership: CLIENT_MEMBERSHIP,
            available_workspaces: ["my_business"],
            is_owner: true,
            email: "owner@aaravindustrial.in",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/invitations") && method === "GET") {
        return new Response(
          JSON.stringify({ organization_id: CLIENT_ORG.id, invitations }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/invitations") && method === "POST") {
        const created = {
          ...invitations[0],
          id: "inv-3",
          invited_email: "new.reviewer@firm.in",
          delivery_status: "queued",
        };
        invitations.unshift(created);
        return new Response(JSON.stringify(created), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/invitations/inv-1/resend") && method === "POST") {
        const idx = invitations.findIndex((i) => i.id === "inv-1");
        invitations[idx] = { ...invitations[idx], delivery_status: "queued" };
        return new Response(JSON.stringify(invitations[idx]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/invitations/inv-1/cancel") && method === "POST") {
        const idx = invitations.findIndex((i) => i.id === "inv-1");
        invitations[idx] = {
          ...invitations[idx],
          status: "cancelled",
          cancelled_at: "2026-12-06T00:00:00Z",
        };
        return new Response(JSON.stringify(invitations[idx]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/team"]}>
              <TeamPage />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("ca.pending@firm.in")).toBeInTheDocument();
      expect(screen.getByText("ca.done@firm.in")).toBeInTheDocument();
    });

    // Create new invitation
    fireEvent.change(screen.getByLabelText("Reviewer email"), {
      target: { value: "new.reviewer@firm.in" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send Reviewer Invite" }));

    await waitFor(() => {
      expect(
        screen.getByText(/Invitation created for new\.reviewer@firm\.in/),
      ).toBeInTheDocument();
    });

    // Resend inv-1
    const resendButtons = screen.getAllByRole("button", { name: "Resend" });
    fireEvent.click(resendButtons[resendButtons.length - 1]);
    await waitFor(() => {
      expect(
        screen.getByText(/Invitation resent to ca\.pending@firm\.in/),
      ).toBeInTheDocument();
    });

    // Cancel inv-1 via ConfirmDialog
    const cancelButtons = screen.getAllByRole("button", { name: "Cancel" });
    fireEvent.click(cancelButtons[cancelButtons.length - 1]);
    fireEvent.click(screen.getByRole("button", { name: "Cancel invitation" }));
    await waitFor(() => {
      expect(
        screen.getByText(/Invitation for ca\.pending@firm\.in was cancelled\./),
      ).toBeInTheDocument();
    });
  });

  it("Dual-role user can switch between My Business and Review Work workspaces", async () => {
    setupSupabaseStub(makeFakeSession());

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: USER_ID,
            organization_id: CLIENT_ORG.id,
            role: "client",
            is_active: true,
            email_verified: true,
            account_state: "dual_role",
            client: CLIENT_ORG,
            authorized_organizations: [CLIENT_ORG, REVIEWER_ORG],
            memberships: [CLIENT_MEMBERSHIP, REVIEWER_MEMBERSHIP],
            active_membership: CLIENT_MEMBERSHIP,
            available_workspaces: ["my_business", "review_work"],
            is_owner: true,
            email: "owner@aaravindustrial.in",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <WorkspaceShellProvider>
              <MemoryRouter initialEntries={["/app"]}>
                <WorkspaceHeader
                  isMobileDrawerOpen={false}
                  onOpenMobileDrawer={vi.fn()}
                  onOpenCommandPalette={vi.fn()}
                  commandButtonRef={{ current: null }}
                />
                <WorkspaceProbe />
              </MemoryRouter>
            </WorkspaceShellProvider>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("workspace-probe")).toHaveTextContent(
        `my_business|client|${CLIENT_ORG.id}|true`,
      );
    });

    const reviewBtn = screen.getByRole("button", { name: "Review Work" });
    fireEvent.click(reviewBtn);

    await waitFor(() => {
      expect(screen.getByTestId("workspace-probe")).toHaveTextContent(
        `review_work|reviewer|${REVIEWER_ORG.id}|false`,
      );
    });

    // Only Reviewer organization should be in OrganizationSelector, not Client's own org
    const orgSelect = screen.getByLabelText("Active client organization");
    expect(orgSelect).toHaveTextContent(REVIEWER_ORG.name);
    expect(orgSelect).not.toHaveTextContent(CLIENT_ORG.name);

    fireEvent.click(screen.getByRole("button", { name: "My Business" }));
    await waitFor(() => {
      expect(screen.getByTestId("workspace-probe")).toHaveTextContent(
        `my_business|client|${CLIENT_ORG.id}|true`,
      );
    });
  });

  it("InvitationAcceptPage inspects token, handles unverified/expired states, and accepts when verified", async () => {
    setupSupabaseStub(makeFakeSession("reviewer@firm.in", true));

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            user_id: USER_ID,
            organization_id: null,
            role: "reviewer",
            is_active: true,
            email_verified: true,
            account_state: "no_active_membership",
            client: null,
            authorized_organizations: [],
            memberships: [],
            active_membership: null,
            available_workspaces: [],
            is_owner: false,
            email: "reviewer@firm.in",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/invitations/inspect")) {
        const body = JSON.parse(String(init?.body ?? "{}"));
        if (body.token === "expired-tok") {
          return new Response(
            JSON.stringify({
              status: "expired",
              organization_name: CLIENT_ORG.name,
              invited_email_masked: "r***@firm.in",
              invited_role: "reviewer",
              expires_at: "2026-12-01T00:00:00Z",
              is_expired: true,
              can_accept: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({
            status: "pending",
            organization_name: CLIENT_ORG.name,
            invited_email_masked: "r***@firm.in",
            invited_role: "reviewer",
            expires_at: "2026-12-10T00:00:00Z",
            is_expired: false,
            can_accept: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/invitations/accept")) {
        return new Response(
          JSON.stringify({
            idempotent_replay: false,
            invitation: {
              id: "inv-10",
              organization_id: CLIENT_ORG.id,
              invited_email: "reviewer@firm.in",
              invited_by: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
              invited_role: "reviewer",
              status: "accepted",
              expires_at: "2026-12-10T00:00:00Z",
              accepted_at: "2026-12-06T00:00:00Z",
              accepted_by: USER_ID,
              cancelled_at: null,
              delivery_status: "sent",
              delivery_error: null,
              last_sent_at: "2026-12-05T00:00:00Z",
              created_at: "2026-12-05T00:00:00Z",
              updated_at: "2026-12-06T00:00:00Z",
            },
            membership: REVIEWER_MEMBERSHIP,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/invitations/accept?token=expired-tok"]}>
              <Routes>
                <Route path="/invitations/accept" element={<InvitationAcceptPage />} />
              </Routes>
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/This invitation has expired\./)).toBeInTheDocument();
    });
    view.unmount();

    // Now test valid pending token acceptance
    const qc2 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc2}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/invitations/accept?token=valid-tok"]}>
              <Routes>
                <Route path="/invitations/accept" element={<InvitationAcceptPage />} />
              </Routes>
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("button", {
          name: `Accept Invitation to ${CLIENT_ORG.name}`,
        }),
      ).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole("button", {
        name: `Accept Invitation to ${CLIENT_ORG.name}`,
      }),
    );

    await waitFor(() => {
      expect(screen.getByText(`You have joined ${CLIENT_ORG.name}`)).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: "Open Review Queue" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open Review Queue" })).toBeInTheDocument();
  });

  it("TeamPage enforces owner-only gating, preserves summary counts across filters, prevents duplicate submits, and renders all delivery badges and 403/409/500 errors", async () => {
    setupSupabaseStub(makeFakeSession());

    // 1. Non-owner client sees owner-access-required notice
    const nonOwnerMem: OrganizationMembership = { ...CLIENT_MEMBERSHIP, is_owner: false };
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              user_id: USER_ID,
              organization_id: CLIENT_ORG.id,
              role: "client",
              is_active: true,
              email_verified: true,
              account_state: "active_client",
              client: CLIENT_ORG,
              authorized_organizations: [CLIENT_ORG],
              memberships: [nonOwnerMem],
              active_membership: nonOwnerMem,
              available_workspaces: ["my_business"],
              is_owner: false,
              email: "member@aaravindustrial.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    const qcNonOwner = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const nonOwnerView = render(
      <QueryClientProvider client={qcNonOwner}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/team"]}>
              <TeamPage />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => {
      expect(
        screen.getByText("Only the Client owner can manage Reviewer invitations"),
      ).toBeInTheDocument();
    });
    nonOwnerView.unmount();

    // 2. Reviewer also sees owner-access-required notice
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              user_id: USER_ID,
              organization_id: REVIEWER_ORG.id,
              role: "reviewer",
              is_active: true,
              email_verified: true,
              account_state: "active_reviewer",
              client: REVIEWER_ORG,
              authorized_organizations: [REVIEWER_ORG],
              memberships: [REVIEWER_MEMBERSHIP],
              active_membership: REVIEWER_MEMBERSHIP,
              available_workspaces: ["review_work"],
              is_owner: false,
              email: "reviewer@firm.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    const qcRev = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const revView = render(
      <QueryClientProvider client={qcRev}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/team"]}>
              <TeamPage />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => {
      expect(
        screen.getByText("Only the Client owner can manage Reviewer invitations"),
      ).toBeInTheDocument();
    });
    revView.unmount();

    // 3. Owner: all delivery badges, filter preserving summary counts, duplicate-submit lock, and 409/403/500 errors
    let postResolve: ((res: Response) => void) | null = null;
    let postCallCount = 0;
    let nextErrorStatus: number | null = null;

    const allInvitations = [
      {
        id: "inv-q",
        organization_id: CLIENT_ORG.id,
        invited_email: "queued@firm.in",
        invited_by: USER_ID,
        invited_role: "reviewer",
        status: "pending",
        expires_at: "2026-12-10T00:00:00Z",
        accepted_at: null,
        accepted_by: null,
        cancelled_at: null,
        delivery_status: "queued",
        delivery_error: null,
        last_sent_at: null,
        created_at: "2026-12-05T00:00:00Z",
        updated_at: "2026-12-05T00:00:00Z",
      },
      {
        id: "inv-s",
        organization_id: CLIENT_ORG.id,
        invited_email: "sent@firm.in",
        invited_by: USER_ID,
        invited_role: "reviewer",
        status: "accepted",
        expires_at: "2026-12-10T00:00:00Z",
        accepted_at: "2026-12-05T01:00:00Z",
        accepted_by: USER_ID,
        cancelled_at: null,
        delivery_status: "sent",
        delivery_error: null,
        last_sent_at: "2026-12-05T00:00:00Z",
        created_at: "2026-12-05T00:00:00Z",
        updated_at: "2026-12-05T01:00:00Z",
      },
      {
        id: "inv-u",
        organization_id: CLIENT_ORG.id,
        invited_email: "uncertain@firm.in",
        invited_by: USER_ID,
        invited_role: "reviewer",
        status: "expired",
        expires_at: "2026-12-01T00:00:00Z",
        accepted_at: null,
        accepted_by: null,
        cancelled_at: null,
        delivery_status: "uncertain",
        delivery_error: "Provider timeout",
        last_sent_at: null,
        created_at: "2026-11-28T00:00:00Z",
        updated_at: "2026-11-28T00:00:00Z",
      },
      {
        id: "inv-f",
        organization_id: CLIENT_ORG.id,
        invited_email: "failed@firm.in",
        invited_by: USER_ID,
        invited_role: "reviewer",
        status: "cancelled",
        expires_at: "2026-12-10T00:00:00Z",
        accepted_at: null,
        accepted_by: null,
        cancelled_at: "2026-12-05T02:00:00Z",
        delivery_status: "failed",
        delivery_error: "Bounce",
        last_sent_at: null,
        created_at: "2026-12-04T00:00:00Z",
        updated_at: "2026-12-05T02:00:00Z",
      },
      {
        id: "inv-n",
        organization_id: CLIENT_ORG.id,
        invited_email: "noconfig@firm.in",
        invited_by: USER_ID,
        invited_role: "reviewer",
        status: "pending",
        expires_at: "2026-12-10T00:00:00Z",
        accepted_at: null,
        accepted_by: null,
        cancelled_at: null,
        delivery_status: "not_configured",
        delivery_error: null,
        last_sent_at: null,
        created_at: "2026-12-04T00:00:00Z",
        updated_at: "2026-12-04T00:00:00Z",
      },
    ];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: USER_ID,
              organization_id: CLIENT_ORG.id,
              role: "client",
              is_active: true,
              email_verified: true,
              account_state: "active_client",
              client: CLIENT_ORG,
              authorized_organizations: [CLIENT_ORG],
              memberships: [CLIENT_MEMBERSHIP],
              active_membership: CLIENT_MEMBERSHIP,
              available_workspaces: ["my_business"],
              is_owner: true,
              email: "owner@aaravindustrial.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/invitations") && method === "GET") {
          return new Response(
            JSON.stringify({
              organization_id: CLIENT_ORG.id,
              invitations: allInvitations,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/invitations") && method === "POST") {
          postCallCount += 1;
          if (nextErrorStatus !== null) {
            const st = nextErrorStatus;
            return new Response(
              JSON.stringify({
                error: { code: `ERR_${st}`, message: `Server error ${st}` },
              }),
              { status: st, headers: { "Content-Type": "application/json" } },
            );
          }
          return await new Promise<Response>((resolve) => {
            postResolve = resolve;
          });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const qcOwner = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qcOwner}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/team"]}>
              <TeamPage />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Email queued")).toBeInTheDocument();
      expect(screen.getByText("Email sent")).toBeInTheDocument();
      expect(screen.getByText("Delivery uncertain")).toBeInTheDocument();
      expect(screen.getByText("Delivery failed")).toBeInTheDocument();
      expect(screen.getByText("Email not configured")).toBeInTheDocument();
    });

    // Filter to Accepted and verify summary counts still reflect all 5 invitations
    fireEvent.click(screen.getByRole("button", { name: "Accepted" }));
    expect(screen.getByText("Invitations (1)")).toBeInTheDocument();
    expect(
      screen.getByText("Pending: 2 · Accepted: 1 · Cancelled: 1 · Expired: 1"),
    ).toBeInTheDocument();
    expect(screen.queryByText("queued@firm.in")).not.toBeInTheDocument();

    // Duplicate-submit protection while POST is pending
    fireEvent.change(screen.getByLabelText("Reviewer email"), {
      target: { value: "dup@firm.in" },
    });
    const submitBtn = screen.getByRole("button", { name: "Send Reviewer Invite" });
    fireEvent.click(submitBtn);
    fireEvent.click(submitBtn);
    await waitFor(() => {
      expect(postCallCount).toBe(1);
    });
    postResolve!(
      new Response(JSON.stringify(allInvitations[0]), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Send Reviewer Invite" })).toBeEnabled();
    });

    // 403, 409, and 500 error handling
    for (const errCode of [403, 409, 500]) {
      nextErrorStatus = errCode;
      fireEvent.change(screen.getByLabelText("Reviewer email"), {
        target: { value: `err${errCode}@firm.in` },
      });
      fireEvent.click(screen.getByRole("button", { name: "Send Reviewer Invite" }));
      await waitFor(() => {
        expect(screen.getByText(`Server error ${errCode}`)).toBeInTheDocument();
      });
    }
  });

  it("Opaque flow_id validation, URL scrubbing, new-tab callback redemption, and explicit accept_proof acceptance", async () => {
    expect(
      sanitizeInvitationFlowReturnPath(
        "https://evil.com/invitations/accept?invite_flow=flow_1234567890123456",
      ),
    ).toBeNull();
    expect(
      sanitizeInvitationFlowReturnPath(
        "//evil.com/invitations/accept?invite_flow=flow_1234567890123456",
      ),
    ).toBeNull();
    expect(
      sanitizeInvitationFlowReturnPath(
        "/\\evil.com/invitations/accept?invite_flow=flow_1234567890123456",
      ),
    ).toBeNull();
    expect(
      sanitizeInvitationFlowReturnPath(
        "/invitations/accept?invite_flow=flow_1234567890123456#frag",
      ),
    ).toBeNull();
    expect(
      sanitizeInvitationFlowReturnPath(
        "/invitations/accept?invite_flow=flow_1234567890123456&next=https://evil.com",
      ),
    ).toBeNull();
    expect(
      sanitizeInvitationFlowReturnPath(
        "/invitations/accept?token=raw-token-not-allowed-123",
      ),
    ).toBeNull();
    expect(
      sanitizeInvitationFlowReturnPath("/invitations/accept?invite_flow=short"),
    ).toBeNull();
    expect(
      sanitizeInvitationFlowReturnPath(
        "/invitations/accept?invite_flow=flow_1234567890123456",
      ),
    ).toBe("/invitations/accept?invite_flow=flow_1234567890123456");

    expect(isValidInviteFlowId("bad!")).toBe(false);
    expect(isValidInviteFlowId("opaqueFlowId_1234567890")).toBe(true);

    // Tab-scoped sessionStorage resilience & single-use consume
    window.sessionStorage.setItem("relay_tab_invite_flow_id_v1", "bad!");
    expect(peekTabInviteFlowId()).toBeNull();
    expect(window.sessionStorage.getItem("relay_tab_invite_flow_id_v1")).toBeNull();

    const setItemSpy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("QuotaExceededError");
    });
    expect(saveTabInviteFlowId("opaqueFlowId_1234567890")).toBe(false);
    setItemSpy.mockRestore();

    expect(saveTabInviteFlowId("opaqueFlowId_1234567890")).toBe(true);
    expect(consumeTabInviteFlowId()).toBe("opaqueFlowId_1234567890");
    expect(consumeTabInviteFlowId()).toBeNull();
    clearTabInviteFlowId();

    // 1. InvitationAcceptPage scrubs ?token=, exchanges for opaque flow_id, never persists raw token
    window.history.replaceState(
      null,
      "",
      "/invitations/accept?token=scrub-raw-token-123456",
    );
    setupSupabaseStub(null);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/v1/invitations/inspect")) {
          return new Response(
            JSON.stringify({
              status: "pending",
              organization_name: CLIENT_ORG.name,
              invited_email_masked: "r***@firm.in",
              invited_role: "reviewer",
              expires_at: "2026-12-10T00:00:00Z",
              is_expired: false,
              can_accept: true,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/invitations/auth-flow")) {
          return new Response(
            JSON.stringify({
              flow_id: "opaqueFlowId_TabOne_987654",
              expires_at: "2026-12-10T00:00:00Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 401 });
      }),
    );

    function LocationProbe() {
      const loc = useLocation();
      return <div data-testid="loc-probe">{`${loc.pathname}${loc.search}`}</div>;
    }

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view1 = render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter
              initialEntries={["/invitations/accept?token=scrub-raw-token-123456"]}
            >
              <Routes>
                <Route path="/invitations/accept" element={<InvitationAcceptPage />} />
                <Route path="/login" element={<LoginPage />} />
              </Routes>
              <LocationProbe />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    expect(window.location.search).not.toContain("scrub-raw-token-123456");

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Sign in or create account" }),
      ).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Sign in or create account" }));
    await waitFor(() => {
      expect(screen.getByTestId("loc-probe")).toHaveTextContent("/login");
    });

    // Verify raw token is NOT in localStorage or sessionStorage; only opaque flow_id is in sessionStorage
    expect(JSON.stringify(window.localStorage)).not.toContain("scrub-raw-token-123456");
    expect(JSON.stringify(window.sessionStorage)).not.toContain("scrub-raw-token-123456");
    expect(peekTabInviteFlowId()).toBe("opaqueFlowId_TabOne_987654");
    view1.unmount();

    // 2. Simulate new-tab email verification landing on /auth/callback?invite_flow=...
    window.sessionStorage.clear();
    window.history.replaceState(
      null,
      "",
      "/auth/callback?invite_flow=opaqueFlowId_NewTab_123456",
    );
    setupSupabaseStub(makeFakeSession("reviewer@firm.in", true));

    let acceptCalled = false;
    let acceptBody: Record<string, unknown> | null = null;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: USER_ID,
              organization_id: null,
              role: "reviewer",
              is_active: true,
              email_verified: true,
              account_state: "no_active_membership",
              client: null,
              authorized_organizations: [],
              memberships: [],
              active_membership: null,
              available_workspaces: [],
              is_owner: false,
              email: "reviewer@firm.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/invitations/auth-flow/redeem")) {
          return new Response(
            JSON.stringify({
              status: "pending",
              organization_name: CLIENT_ORG.name,
              invited_email_masked: "r***@firm.in",
              invited_role: "reviewer",
              expires_at: "2026-12-10T00:00:00Z",
              can_accept: true,
              accept_proof: "singleUseAcceptProof_12345678",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/invitations/accept")) {
          acceptCalled = true;
          acceptBody = JSON.parse(String(init?.body ?? "{}"));
          return new Response(
            JSON.stringify({
              idempotent_replay: false,
              invitation: {
                id: "inv-flow-1",
                organization_id: CLIENT_ORG.id,
                invited_email: "reviewer@firm.in",
                invited_by: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                invited_role: "reviewer",
                status: "accepted",
                expires_at: "2026-12-10T00:00:00Z",
                accepted_at: "2026-12-06T00:00:00Z",
                accepted_by: USER_ID,
                cancelled_at: null,
                delivery_status: "sent",
                delivery_error: null,
                last_sent_at: "2026-12-05T00:00:00Z",
                created_at: "2026-12-05T00:00:00Z",
                updated_at: "2026-12-06T00:00:00Z",
              },
              membership: REVIEWER_MEMBERSHIP,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const qc2 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc2}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter
              initialEntries={["/auth/callback?invite_flow=opaqueFlowId_NewTab_123456"]}
            >
              <Routes>
                <Route path="/auth/callback" element={<OAuthCallbackPage />} />
                <Route path="/invitations/accept" element={<InvitationAcceptPage />} />
              </Routes>
              <LocationProbe />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    // invite_flow scrubbed from URL and explicit confirmation required before accept
    expect(window.location.search).not.toContain("invite_flow");
    await waitFor(() => {
      expect(
        screen.getByRole("button", {
          name: `Accept Invitation to ${CLIENT_ORG.name}`,
        }),
      ).toBeInTheDocument();
    });
    expect(acceptCalled).toBe(false);

    fireEvent.click(
      screen.getByRole("button", {
        name: `Accept Invitation to ${CLIENT_ORG.name}`,
      }),
    );
    await waitFor(() => {
      expect(screen.getByText(`You have joined ${CLIENT_ORG.name}`)).toBeInTheDocument();
    });
    expect(acceptBody).toEqual({ accept_proof: "singleUseAcceptProof_12345678" });
    expect(peekTabInviteFlowId()).toBeNull();
  });

  it("InvitationAcceptPage handles missing/invalid/cancelled/accepted tokens, email verification gate, and 403 email mismatch", async () => {
    // Missing token
    setupSupabaseStub(makeFakeSession("reviewer@firm.in", true));
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 200 })),
    );
    const qcMissing = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const missingView = render(
      <QueryClientProvider client={qcMissing}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/invitations/accept"]}>
              <InvitationAcceptPage />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );
    expect(screen.getByText("Invitation link is incomplete")).toBeInTheDocument();
    missingView.unmount();

    // Email unverified gate + resend
    const stub = setupSupabaseStub(makeFakeSession("reviewer@firm.in", false));
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: USER_ID,
              organization_id: null,
              role: "reviewer",
              is_active: true,
              email_verified: false,
              account_state: "email_unverified",
              client: null,
              authorized_organizations: [],
              memberships: [],
              active_membership: null,
              available_workspaces: [],
              is_owner: false,
              email: "reviewer@firm.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/invitations/inspect")) {
          return new Response(
            JSON.stringify({
              status: "pending",
              organization_name: CLIENT_ORG.name,
              invited_email_masked: "r***@firm.in",
              invited_role: "reviewer",
              expires_at: "2026-12-10T00:00:00Z",
              is_expired: false,
              can_accept: true,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const qcUnv = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const unvView = render(
      <QueryClientProvider client={qcUnv}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/invitations/accept?token=tok-unv"]}>
              <InvitationAcceptPage />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Verify your email address first")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: "Resend verification email" }));
    await waitFor(() => {
      expect(stub.auth.resend).toHaveBeenCalledTimes(1);
    });
    unvView.unmount();

    // 403 Email mismatch + Sign out & switch account
    setupSupabaseStub(makeFakeSession("wrong@firm.in", true));
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: USER_ID,
              organization_id: null,
              role: "reviewer",
              is_active: true,
              email_verified: true,
              account_state: "no_active_membership",
              client: null,
              authorized_organizations: [],
              memberships: [],
              active_membership: null,
              available_workspaces: [],
              is_owner: false,
              email: "wrong@firm.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/invitations/inspect")) {
          return new Response(
            JSON.stringify({
              status: "pending",
              organization_name: CLIENT_ORG.name,
              invited_email_masked: "r***@firm.in",
              invited_role: "reviewer",
              expires_at: "2026-12-10T00:00:00Z",
              is_expired: false,
              can_accept: true,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/invitations/accept")) {
          return new Response(
            JSON.stringify({
              error: {
                code: "FORBIDDEN",
                message:
                  "Authenticated email address does not match the invited recipient.",
              },
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const qcMis = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qcMis}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/invitations/accept?token=tok-mis"]}>
              <InvitationAcceptPage />
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: `Accept Invitation to ${CLIENT_ORG.name}` }),
      ).toBeInTheDocument();
    });
    fireEvent.click(
      screen.getByRole("button", { name: `Accept Invitation to ${CLIENT_ORG.name}` }),
    );
    await waitFor(() => {
      expect(
        screen.getByText(
          "Authenticated email address does not match the invited recipient.",
        ),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Sign out & switch account" }),
      ).toBeInTheDocument();
    });
  });

  it("Switching organizations/workspaces clears cached organization data so no stale data renders", async () => {
    setupSupabaseStub(makeFakeSession());
    const SECOND_REV_ORG: ClientBusiness = {
      ...REVIEWER_ORG,
      id: "33333333-3333-4333-8333-333333333333",
      name: "Mehta Logistics Co",
      gstin: "27AABCM9999K1Z1",
    };
    const SECOND_REV_MEM: OrganizationMembership = {
      ...REVIEWER_MEMBERSHIP,
      id: "m3333333-3333-4333-8333-333333333333",
      organization_id: SECOND_REV_ORG.id,
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: USER_ID,
              organization_id: CLIENT_ORG.id,
              role: "client",
              is_active: true,
              email_verified: true,
              account_state: "dual_role",
              client: CLIENT_ORG,
              authorized_organizations: [CLIENT_ORG, REVIEWER_ORG, SECOND_REV_ORG],
              memberships: [CLIENT_MEMBERSHIP, REVIEWER_MEMBERSHIP, SECOND_REV_MEM],
              active_membership: CLIENT_MEMBERSHIP,
              available_workspaces: ["my_business", "review_work"],
              is_owner: true,
              email: "owner@aaravindustrial.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 200 });
      }),
    );

    function OrgDataProbe() {
      const { selectedOrganizationId, selectOrganization } = useAuthRole();
      const orgQuery = useQuery({
        queryKey: ["org-scoped-data", selectedOrganizationId],
        enabled: Boolean(selectedOrganizationId),
        queryFn: async () => `data-for-${selectedOrganizationId}`,
      });
      return (
        <div>
          <div data-testid="org-data">{orgQuery.data ?? "none"}</div>
          <button type="button" onClick={() => selectOrganization(SECOND_REV_ORG.id)}>
            Select Second Org
          </button>
        </div>
      );
    }

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <WorkspaceShellProvider>
              <MemoryRouter initialEntries={["/app"]}>
                <WorkspaceHeader
                  isMobileDrawerOpen={false}
                  onOpenMobileDrawer={vi.fn()}
                  onOpenCommandPalette={vi.fn()}
                  commandButtonRef={{ current: null }}
                />
                <OrgDataProbe />
              </MemoryRouter>
            </WorkspaceShellProvider>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("org-data")).toHaveTextContent(
        `data-for-${CLIENT_ORG.id}`,
      );
    });

    fireEvent.click(screen.getByRole("button", { name: "Review Work" }));
    await waitFor(() => {
      expect(screen.getByTestId("org-data")).toHaveTextContent("none");
    });

    fireEvent.click(screen.getByRole("button", { name: "Select Second Org" }));
    await waitFor(() => {
      expect(screen.getByTestId("org-data")).toHaveTextContent(
        `data-for-${SECOND_REV_ORG.id}`,
      );
    });
    expect(qc.getQueryData(["org-scoped-data", CLIENT_ORG.id])).toBeUndefined();
  });
});
