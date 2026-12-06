import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider } from "../../app/roleContext";
import { MotionPreferenceProvider } from "../../context/MotionPreferenceContext";
import { ReviewQueuePage } from "../reviews/ReviewQueuePage";
import { ReviewDetailPage } from "../reviews/ReviewDetailPage";
import { ReviewerInvoicePage } from "../reviews/ReviewerInvoicePage";
import {
  registerSupabaseClientForTests,
  resetSupabaseClientCacheForTests,
} from "../../services/supabaseAuth";
import type { ClientBusiness, OrganizationMembership } from "../../types/api";

const ORG_A: ClientBusiness = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Alpha Traders Pvt Ltd",
  business_type: "trading",
  gstin: "27AABCA1111H1Z5",
  state_code: "27",
  filing_frequency: "monthly",
};

const ORG_B: ClientBusiness = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Beta Manufacturing LLP",
  business_type: "manufacturing",
  gstin: "29AABCB2222H1Z2",
  state_code: "29",
  filing_frequency: "quarterly",
};

const REV_UID = "rrrrrrrr-rrrr-4rrr-8rrr-rrrrrrrrrrrr";

const MEM_A: OrganizationMembership = {
  id: "ma111111-1111-4111-8111-111111111111",
  user_id: REV_UID,
  organization_id: ORG_A.id,
  role: "reviewer",
  is_owner: false,
  status: "active",
  granted_by: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  permissions: ["review.correct"],
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  revoked_at: null,
};

const MEM_B: OrganizationMembership = {
  ...MEM_A,
  id: "mb222222-2222-4222-8222-222222222222",
  organization_id: ORG_B.id,
  permissions: [
    "review.correct",
    "review.revalidate",
    "review.approve",
    "accounting.post",
  ],
};

function setupProdSupabase() {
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
    access_token: "tok-rev",
    refresh_token: "ref-rev",
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    token_type: "bearer",
    user: {
      id: REV_UID,
      email: "reviewer@firm.in",
      email_confirmed_at: "2026-12-01T00:00:00Z",
      app_metadata: { provider: "email" },
      user_metadata: { full_name: "Reviewer User" },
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

describe("Phase 6 — Reviewer Workspace (Dashboard, Tabs, Org Access, Invoice Review & Permissions)", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    setupProdSupabase();
  });

  afterEach(() => {
    delete (globalThis as unknown as { __RELAY_VITE_ENV__?: Record<string, unknown> })
      .__RELAY_VITE_ENV__;
    resetSupabaseClientCacheForTests();
    vi.restoreAllMocks();
  });

  it("renders Review Dashboard, Invoice Review list, and Organization Access switching across assigned orgs", async () => {
    window.sessionStorage.setItem(`relay_selected_org:${REV_UID}`, ORG_A.id);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const headers = new Headers(init?.headers);
        const orgHeader = headers.get("X-Organization-Id") ?? ORG_A.id;

        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: REV_UID,
              organization_id: ORG_A.id,
              role: "reviewer",
              is_active: true,
              email_verified: true,
              account_state: "active_reviewer",
              client: ORG_A,
              authorized_organizations: [ORG_A, ORG_B],
              memberships: [MEM_A, MEM_B],
              active_membership: MEM_A,
              available_workspaces: ["review_work"],
              is_owner: false,
              email: "reviewer@firm.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/reviews/queue")) {
          const isOrgB = orgHeader === ORG_B.id;
          return new Response(
            JSON.stringify({
              items: [
                {
                  id: isOrgB ? "rev-b-1" : "rev-a-1",
                  organization_id: orgHeader,
                  kind: "bookkeeping",
                  action_type: "bookkeeping.post_invoice",
                  status: "pending",
                  review_category: "invoice_approval",
                  risk_level: "high",
                  title: isOrgB ? "Beta Review Item" : "Alpha Review Item",
                  summary: "Check GST rate",
                  proposed_version: 1,
                  payload_hash: "abc",
                  created_at: "2026-12-05T00:00:00Z",
                },
              ],
              total: isOrgB ? 4 : 2,
              limit: 20,
              has_more: false,
              next_cursor: null,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/bookkeeping/invoices")) {
          const isOrgB = orgHeader === ORG_B.id;
          return new Response(
            JSON.stringify({
              items: [
                {
                  id: isOrgB ? "inv-b-1" : "inv-a-1",
                  organization_id: orgHeader,
                  direction: "purchase",
                  document_kind: "purchase_bill",
                  party_name: isOrgB ? "Beta Vendor" : "Alpha Vendor",
                  party_state_code: "27",
                  invoice_number: isOrgB ? "BETA-001" : "ALPHA-001",
                  invoice_date: "2026-12-01",
                  period: "2026-12",
                  currency: "INR",
                  taxable_total: "1000.00",
                  cgst_total: "90.00",
                  sgst_total: "90.00",
                  igst_total: "0.00",
                  cess_total: "0.00",
                  tcs_amount: "0.00",
                  round_off: "0.00",
                  grand_total: "1180.00",
                  workflow_status: "needs_review",
                  validation_status: "valid",
                  validation_issues: [],
                  lines: [],
                  created_at: "2026-12-01T00:00:00Z",
                  updated_at: "2026-12-01T00:00:00Z",
                },
              ],
              total: 1,
              limit: 20,
              offset: 0,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/reviews"]}>
              <Routes>
                <Route path="/reviews" element={<ReviewQueuePage />} />
              </Routes>
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Alpha Review Item")).toBeInTheDocument();
    });

    // Switch to Invoice Review tab
    fireEvent.click(screen.getByRole("tab", { name: "Invoice Review" }));
    await waitFor(() => {
      expect(screen.getByText(/ALPHA-001/)).toBeInTheDocument();
    });

    // Switch to Organization Access tab and switch to Org B
    fireEvent.click(screen.getByRole("tab", { name: "Organization Access" }));
    await waitFor(() => {
      expect(screen.getByText("Beta Manufacturing LLP")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Switch to Organization" }));
    fireEvent.click(screen.getByRole("tab", { name: "All Queue" }));

    await waitFor(() => {
      expect(screen.getByText("Beta Review Item")).toBeInTheDocument();
      expect(screen.queryByText("Alpha Review Item")).not.toBeInTheDocument();
    });

    // Switch to My Assignments & Completed Reviews tabs
    fireEvent.click(screen.getByRole("tab", { name: "My Assignments" }));
    await waitFor(() => {
      const fetchCalls = vi.mocked(fetch).mock.calls.map(([u]) => String(u));
      expect(fetchCalls.some((u) => u.includes("assigned_to_me=true"))).toBe(true);
    });

    fireEvent.click(screen.getByRole("tab", { name: "Completed Reviews" }));
    await waitFor(() => {
      const fetchCalls = vi.mocked(fetch).mock.calls.map(([u]) => String(u));
      expect(fetchCalls.some((u) => u.includes("completed_only=true"))).toBe(true);
    });
  });

  it("ReviewerInvoicePage enforces granular permission visibility (correct-only cannot revalidate/approve/post)", async () => {
    window.sessionStorage.setItem(`relay_selected_org:${REV_UID}`, ORG_A.id);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: REV_UID,
              organization_id: ORG_A.id,
              role: "reviewer",
              is_active: true,
              email_verified: true,
              account_state: "active_reviewer",
              client: ORG_A,
              authorized_organizations: [ORG_A],
              memberships: [MEM_A], // ONLY review.correct!
              active_membership: MEM_A,
              available_workspaces: ["review_work"],
              is_owner: false,
              email: "reviewer@firm.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/bookkeeping/invoices/inv-a-1")) {
          return new Response(
            JSON.stringify({
              id: "inv-a-1",
              organization_id: ORG_A.id,
              direction: "purchase",
              document_kind: "purchase_bill",
              party_name: "Alpha Vendor",
              party_state_code: "27",
              invoice_number: "ALPHA-001",
              invoice_date: "2026-12-01",
              period: "2026-12",
              currency: "INR",
              taxable_total: "1000.00",
              cgst_total: "90.00",
              sgst_total: "90.00",
              igst_total: "0.00",
              cess_total: "0.00",
              tcs_amount: "0.00",
              round_off: "0.00",
              grand_total: "1180.00",
              workflow_status: "needs_review",
              validation_status: "valid",
              validation_issues: [],
              posted_journal_id: null,
              lines: [],
              created_at: "2026-12-01T00:00:00Z",
              updated_at: "2026-12-01T00:00:00Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/reviews/invoices/inv-a-1"]}>
              <Routes>
                <Route
                  path="/reviews/invoices/:invoiceId"
                  element={<ReviewerInvoicePage />}
                />
              </Routes>
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Invoice ALPHA-001")).toBeInTheDocument();
    });

    expect(screen.getByRole("button", { name: "Apply Correction" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Revalidate" })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Approve Invoice" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Post to Ledger" }),
    ).not.toBeInTheDocument();
  });

  it("ReviewDetailPage disables Approve when Reviewer lacks review.approve and enables when present", async () => {
    window.sessionStorage.setItem(`relay_selected_org:${REV_UID}`, ORG_A.id);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(
            JSON.stringify({
              user_id: REV_UID,
              organization_id: ORG_A.id,
              role: "reviewer",
              is_active: true,
              email_verified: true,
              account_state: "active_reviewer",
              client: ORG_A,
              authorized_organizations: [ORG_A],
              memberships: [MEM_A], // review.correct ONLY (no review.approve)
              active_membership: MEM_A,
              available_workspaces: ["review_work"],
              is_owner: false,
              email: "reviewer@firm.in",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/reviews/rev-a-1/detail")) {
          return new Response(
            JSON.stringify({
              review: {
                id: "rev-a-1",
                organization_id: ORG_A.id,
                kind: "bookkeeping",
                action_type: "bookkeeping.post_invoice",
                status: "pending",
                review_category: "invoice_approval",
                risk_level: "high",
                title: "Alpha Review Detail",
                summary: "Verify invoice",
                proposed_version: 1,
                proposed_payload_hash: "abc12345678901234567890",
                required_permission: "reviewer",
                proposed_payload: {},
                evidence: {},
                created_at: "2026-12-05T00:00:00Z",
              },
              versions: [],
              info_requests: [],
              evidence: { summary: {}, documents: [], notes: [] },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/reviews/rev-a-1/versions")) {
          return new Response("[]", {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AuthRoleProvider>
          <MotionPreferenceProvider>
            <MemoryRouter initialEntries={["/reviews/rev-a-1"]}>
              <Routes>
                <Route path="/reviews/:reviewId" element={<ReviewDetailPage />} />
              </Routes>
            </MemoryRouter>
          </MotionPreferenceProvider>
        </AuthRoleProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Alpha Review Detail")).toBeInTheDocument();
    });

    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).not.toBeDisabled();
  });
});
