import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthRoleProvider } from "../../app/roleContext";
import { WorkspaceHeader } from "../../components/shell/WorkspaceHeader";
import { WorkspacePeriodSync } from "../../components/shell/WorkspacePeriodSync";
import { MotionPreferenceProvider } from "../../context/MotionPreferenceContext";
import {
  useWorkspaceShell,
  WorkspaceShellProvider,
} from "../../context/WorkspaceShellContext";
import { UserPreferencesSync } from "../../hooks/useUserProfile";
import { BookkeepingWorkspacePage } from "../bookkeeping/BookkeepingWorkspacePage";
import { DashboardFeaturePage } from "../dashboard/DashboardFeaturePage";
import { TaxFilingWorkspacePage } from "../tax/TaxFilingWorkspacePage";
import {
  registerSupabaseClientForTests,
  resetSupabaseClientCacheForTests,
} from "../../services/supabaseAuth";
import type {
  ClientBusiness,
  FinancialPeriodOut,
  OrganizationMembership,
} from "../../types/api";
import {
  formatIndianFiscalQuarter,
  getCurrentCalendarPeriodCode,
  resolveInitialAccountingPeriod,
} from "../../utils/periodUtils";

const REV_UID = "rrrrrrrr-rrrr-4rrr-8rrr-rrrrrrrrrrrr";

const ORG_A: ClientBusiness = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Alpha Trading LLP",
  business_type: "trading",
  gstin: "27AABCA1111H1Z5",
  state_code: "27",
  filing_frequency: "monthly",
};

const ORG_B: ClientBusiness = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Beta Exports Pvt Ltd",
  business_type: "manufacturing",
  gstin: "29AABCB2222H1Z2",
  state_code: "29",
  filing_frequency: "monthly",
};

const MEM_A: OrganizationMembership = {
  id: "ma111111-1111-4111-8111-111111111111",
  user_id: REV_UID,
  organization_id: ORG_A.id,
  role: "reviewer",
  is_owner: false,
  status: "active",
  granted_by: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  permissions: ["review.correct", "review.revalidate", "review.approve"],
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  revoked_at: null,
};

const MEM_B: OrganizationMembership = {
  ...MEM_A,
  id: "mb222222-2222-4222-8222-222222222222",
  organization_id: ORG_B.id,
};

function makePeriod(
  orgId: string,
  code: string,
  name: string,
  status: "open" | "closed",
): FinancialPeriodOut {
  const [y, m] = code.split("-");
  const lastDay = new Date(Date.UTC(Number(y), Number(m), 0)).getUTCDate();
  return {
    id: `per-${orgId.slice(0, 4)}-${code}`,
    organization_id: orgId,
    period_code: code,
    name,
    start_date: `${code}-01`,
    end_date: `${code}-${String(lastDay).padStart(2, "0")}`,
    status,
    closed_at: status === "closed" ? `${code}-28T18:00:00Z` : null,
    closed_by: null,
    reopened_at: null,
    reopened_by: null,
    reopen_reason: null,
    created_at: `${code}-01T00:00:00Z`,
    updated_at: `${code}-01T00:00:00Z`,
  };
}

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
    access_token: "tok-p8",
    refresh_token: "ref-p8",
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    token_type: "bearer",
    user: {
      id: REV_UID,
      email: "rev@relay.in",
      email_confirmed_at: "2026-12-01T00:00:00Z",
      app_metadata: { provider: "email" },
      user_metadata: { full_name: "Reviewer P8" },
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

function PeriodObserver() {
  const { selectedPeriod, periodsStatus, hasMultipleOpenPeriods, periodOptions } =
    useWorkspaceShell();
  return (
    <div data-testid="period-observer">
      {`${selectedPeriod}|${periodsStatus}|${hasMultipleOpenPeriods}|${periodOptions.map((o) => o.id).join(",")}`}
    </div>
  );
}

function renderShellWithPeriods(initialEntry = "/app") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MotionPreferenceProvider>
        <WorkspaceShellProvider>
          <AuthRoleProvider>
            <UserPreferencesSync />
            <MemoryRouter initialEntries={[initialEntry]}>
              <WorkspacePeriodSync />
              <WorkspaceHeader
                isMobileDrawerOpen={false}
                onOpenMobileDrawer={() => {}}
                onOpenCommandPalette={() => {}}
                commandButtonRef={{ current: null }}
              />
              <Routes>
                <Route path="*" element={<PeriodObserver />} />
              </Routes>
            </MemoryRouter>
          </AuthRoleProvider>
        </WorkspaceShellProvider>
      </MotionPreferenceProvider>
    </QueryClientProvider>,
  );
}

describe("Phase 8 — Dynamic Accounting Period State & Calendar Boundaries", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    setupProdSupabase();
  });

  afterEach(() => {
    vi.useRealTimers();
    delete (globalThis as unknown as { __RELAY_VITE_ENV__?: Record<string, unknown> })
      .__RELAY_VITE_ENV__;
    resetSupabaseClientCacheForTests();
    vi.restoreAllMocks();
  });

  it("handles deterministic month, Dec->Jan, and UTC vs Asia/Kolkata timezone boundaries", () => {
    expect(getCurrentCalendarPeriodCode(new Date("2026-12-31T23:59:59Z"), "UTC")).toBe(
      "2026-12",
    );
    expect(getCurrentCalendarPeriodCode(new Date("2027-01-01T00:00:01Z"), "UTC")).toBe(
      "2027-01",
    );
    // 2027-01-31 19:00 UTC is 2027-02-01 00:30 IST
    const boundary = new Date("2027-01-31T19:00:00Z");
    expect(getCurrentCalendarPeriodCode(boundary, "UTC")).toBe("2027-01");
    expect(getCurrentCalendarPeriodCode(boundary, "Asia/Kolkata")).toBe("2027-02");

    expect(formatIndianFiscalQuarter("2027-04")).toBe("FY 2027–28 · Q1");
    expect(formatIndianFiscalQuarter("2027-01")).toBe("FY 2026–27 · Q4");
  });

  it("enforces selection priority (URL > open > preference when no open > available > calendar fallback) and flags multiple open periods", () => {
    const periods = [
      makePeriod(ORG_A.id, "2027-01", "January 2027", "closed"),
      makePeriod(ORG_A.id, "2027-02", "February 2027", "open"),
      makePeriod(ORG_A.id, "2027-03", "March 2027", "open"),
    ];

    // 1. Valid URL wins over open & preference
    const byUrl = resolveInitialAccountingPeriod({
      periods,
      urlPeriod: "2027-01",
      preferredPeriod: "2027-02",
    });
    expect(byUrl.period).toBe("2027-01");
    expect(byUrl.source).toBe("url");
    expect(byUrl.hasMultipleOpenPeriods).toBe(true);

    // 2. Open period beats closed user preference (cannot override org's open period)
    const closedPrefPeriods = [
      makePeriod(ORG_A.id, "2027-01", "January 2027", "closed"),
      makePeriod(ORG_A.id, "2027-02", "February 2027", "open"),
    ];
    const openBeatsPref = resolveInitialAccountingPeriod({
      periods: closedPrefPeriods,
      urlPeriod: "1999-99",
      preferredPeriod: "2027-01",
    });
    expect(openBeatsPref.period).toBe("2027-02");
    expect(openBeatsPref.source).toBe("open");
    expect(openBeatsPref.invalidUrlPeriod).toBe("1999-99");

    // 3. Valid preference applies when no open period exists
    const allClosedPeriods = [
      makePeriod(ORG_A.id, "2027-01", "January 2027", "closed"),
      makePeriod(ORG_A.id, "2027-02", "February 2027", "closed"),
    ];
    const byPref = resolveInitialAccountingPeriod({
      periods: allClosedPeriods,
      urlPeriod: null,
      preferredPeriod: "2027-01",
    });
    expect(byPref.period).toBe("2027-01");
    expect(byPref.source).toBe("preference");

    // 4. All-closed with invalid preference falls back to most recent available
    const allClosedFallback = resolveInitialAccountingPeriod({
      periods: allClosedPeriods,
      preferredPeriod: "2025-05",
    });
    expect(allClosedFallback.period).toBe("2027-02");
    expect(allClosedFallback.source).toBe("available");
    expect(allClosedFallback.invalidPreferredPeriod).toBe("2025-05");

    // 5. No periods falls back to current calendar month
    const empty = resolveInitialAccountingPeriod({
      periods: [],
      now: new Date("2027-06-15T10:00:00Z"),
    });
    expect(empty.period).toBe("2027-06");
    expect(empty.source).toBe("calendar_fallback");
  });

  it("populates live periods in Header, validates post-2026 preference, flags multiple open periods, and resets on org switch", async () => {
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
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/profile")) {
          return new Response(
            JSON.stringify({
              user_id: REV_UID,
              email: "rev@relay.in",
              display_name: "Reviewer P8",
              preferences: {
                default_period: "2027-02",
                default_document_kind: "invoice",
                default_report_export_format: "pdf",
                default_gst_return_view: "gstr1",
                notify_approval_required: true,
                notify_gst_filing_updates: true,
                auto_scroll_sse_logs: true,
                compact_data_density: false,
                reduce_ui_motion: false,
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/bookkeeping/periods")) {
          if (orgHeader === ORG_B.id) {
            return new Response(
              JSON.stringify([makePeriod(ORG_B.id, "2027-04", "April 2027", "open")]),
              { status: 200, headers: { "Content-Type": "application/json" } },
            );
          }
          return new Response(
            JSON.stringify([
              makePeriod(ORG_A.id, "2027-02", "February 2027", "open"),
              makePeriod(ORG_A.id, "2027-03", "March 2027", "open"),
            ]),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    renderShellWithPeriods("/app");

    // Open period 2027-03 wins over closed/older preference 2027-02; multiple open badge is visible
    await waitFor(() => {
      expect(screen.getByTestId("period-observer").textContent).toBe(
        "2027-03|ready|true|2027-03,2027-02",
      );
    });
    expect(screen.getByText("Multiple open")).toBeInTheDocument();
    expect(screen.queryByText(/2026-11/)).not.toBeInTheDocument();

    // Switch to ORG_B -> 2027-02 is invalid in ORG_B, so period switches cleanly to 2027-04
    fireEvent.change(screen.getByLabelText("Active client organization"), {
      target: { value: ORG_B.id },
    });

    await waitFor(() => {
      expect(screen.getByTestId("period-observer").textContent).toBe(
        "2027-04|ready|false|2027-04",
      );
    });
    expect(screen.queryByText("Multiple open")).not.toBeInTheDocument();
  });

  it("handles empty periods without creating backend periods and never shows 2026 demo fixtures on API error", async () => {
    window.sessionStorage.setItem(`relay_selected_org:${REV_UID}`, ORG_A.id);
    let failPeriods = false;
    const postCalls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (method === "POST" && url.includes("/periods")) {
          postCalls.push(url);
        }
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
              memberships: [MEM_A],
              active_membership: MEM_A,
              available_workspaces: ["review_work"],
              is_owner: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/bookkeeping/periods")) {
          if (failPeriods) {
            return new Response(
              JSON.stringify({ error: { code: "INTERNAL", message: "DB offline" } }),
              { status: 500, headers: { "Content-Type": "application/json" } },
            );
          }
          return new Response("[]", {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const first = renderShellWithPeriods("/app");
    await waitFor(() => {
      expect(screen.getByTestId("period-observer").textContent).toContain(
        "|empty|false|",
      );
    });
    expect(screen.queryByText(/2026-11/)).not.toBeInTheDocument();
    expect(postCalls).toHaveLength(0);
    first.unmount();

    failPeriods = true;
    renderShellWithPeriods("/app");
    await waitFor(() => {
      expect(screen.getByText("Periods unavailable")).toBeInTheDocument();
    });
    expect(screen.queryByText(/2026-11/)).not.toBeInTheDocument();
  });

  it("A. preserves live global PeriodSelector options when navigating /bookkeeping -> /app", async () => {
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
              memberships: [MEM_A],
              active_membership: MEM_A,
              available_workspaces: ["review_work"],
              is_owner: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (
          url.includes("/api/v1/bookkeeping/periods") &&
          !url.includes("close-status")
        ) {
          return new Response(
            JSON.stringify([
              makePeriod(ORG_A.id, "2027-02", "February 2027", "closed"),
              makePeriod(ORG_A.id, "2027-03", "March 2027", "open"),
            ]),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MotionPreferenceProvider>
          <WorkspaceShellProvider>
            <AuthRoleProvider>
              <MemoryRouter initialEntries={["/bookkeeping"]}>
                <WorkspacePeriodSync />
                <WorkspaceHeader
                  isMobileDrawerOpen={false}
                  onOpenMobileDrawer={() => {}}
                  onOpenCommandPalette={() => {}}
                  commandButtonRef={{ current: null }}
                />
                <Link to="/app">Go App</Link>
                <PeriodObserver />
                <Routes>
                  <Route path="/bookkeeping" element={<BookkeepingWorkspacePage />} />
                  <Route path="/app" element={<div>App Home</div>} />
                </Routes>
              </MemoryRouter>
            </AuthRoleProvider>
          </WorkspaceShellProvider>
        </MotionPreferenceProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("period-observer").textContent).toBe(
        "2027-03|ready|false|2027-03,2027-02",
      );
    });

    fireEvent.click(screen.getByRole("link", { name: "Go App" }));
    await waitFor(() => {
      expect(screen.getByText("App Home")).toBeInTheDocument();
    });

    // Header PeriodSelector must retain live periods after BookkeepingWorkspacePage unmounts
    expect(screen.getByTestId("period-observer").textContent).toBe(
      "2027-03|ready|false|2027-03,2027-02",
    );
    expect(screen.queryByText(/No periods/)).not.toBeInTheDocument();
  });

  it("B. ignores delayed ORG_A period response after switching to ORG_B", async () => {
    window.sessionStorage.setItem(`relay_selected_org:${REV_UID}`, ORG_A.id);
    let resolveOrgA!: (res: Response) => void;
    const orgAPromise = new Promise<Response>((resolve) => {
      resolveOrgA = resolve;
    });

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
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/bookkeeping/periods")) {
          if (orgHeader === ORG_A.id) {
            return orgAPromise;
          }
          return new Response(
            JSON.stringify([makePeriod(ORG_B.id, "2027-04", "April 2027", "open")]),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    renderShellWithPeriods("/app");
    await waitFor(() => {
      expect(screen.getByLabelText("Active client organization")).toBeInTheDocument();
    });

    // Switch to ORG_B while ORG_A periods request is still in-flight
    fireEvent.change(screen.getByLabelText("Active client organization"), {
      target: { value: ORG_B.id },
    });
    await waitFor(() => {
      expect(screen.getByTestId("period-observer").textContent).toBe(
        "2027-04|ready|false|2027-04",
      );
    });

    // Now resolve delayed ORG_A response -> must NOT overwrite ORG_B state
    resolveOrgA(
      new Response(
        JSON.stringify([makePeriod(ORG_A.id, "2027-01", "January 2027", "open")]),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    await waitFor(() => {
      expect(screen.getByTestId("period-observer").textContent).toBe(
        "2027-04|ready|false|2027-04",
      );
    });
  });

  it("C. updates Dashboard and Tax queries when global PeriodSelector changes", async () => {
    window.sessionStorage.setItem(`relay_selected_org:${REV_UID}`, ORG_A.id);
    const closeStatusPeriods: string[] = [];
    const taxSummaryPeriods: string[] = [];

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
              memberships: [MEM_A],
              active_membership: MEM_A,
              available_workspaces: ["review_work"],
              is_owner: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (
          url.includes("/api/v1/bookkeeping/periods") &&
          !url.includes("close-status")
        ) {
          return new Response(
            JSON.stringify([
              makePeriod(ORG_A.id, "2027-02", "February 2027", "closed"),
              makePeriod(ORG_A.id, "2027-03", "March 2027", "open"),
            ]),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/close-status")) {
          const match = url.match(/periods\/([^/]+)\/close-status/);
          if (match?.[1]) closeStatusPeriods.push(match[1]);
          return new Response(
            JSON.stringify({
              organization_id: ORG_A.id,
              period: match?.[1] ?? "2027-03",
              period_status: {
                client_id: ORG_A.id,
                has_period_record: true,
                is_closed: match?.[1] === "2027-02",
                is_verified_complete: false,
                pending_review_items: 0,
              },
              unposted_journals_count: 0,
              pending_review_count: 0,
              failed_documents_count: 0,
              failed_extractions_count: 0,
              deferred_other_period_documents_count: 0,
              trial_balance: {
                organization_id: ORG_A.id,
                period: match?.[1] ?? "2027-03",
                currency: "INR",
                total_debits: "0.00",
                total_credits: "0.00",
                is_balanced: true,
                rows: [],
              },
              can_close: false,
              blockers: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/tax/gst/summary")) {
          const p = new URL(url).searchParams.get("period") ?? "";
          taxSummaryPeriods.push(p);
          return new Response(
            JSON.stringify({
              organization_id: ORG_A.id,
              period: p,
              tax_period: null,
              gstr1: null,
              gstr3b: null,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/tax/gst/periods")) {
          return new Response(JSON.stringify({ items: [], total: 0 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify({ items: [], total: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MotionPreferenceProvider>
          <WorkspaceShellProvider>
            <AuthRoleProvider>
              <MemoryRouter initialEntries={["/app"]}>
                <WorkspacePeriodSync />
                <WorkspaceHeader
                  isMobileDrawerOpen={false}
                  onOpenMobileDrawer={() => {}}
                  onOpenCommandPalette={() => {}}
                  commandButtonRef={{ current: null }}
                />
                <DashboardFeaturePage />
                <TaxFilingWorkspacePage />
              </MemoryRouter>
            </AuthRoleProvider>
          </WorkspaceShellProvider>
        </MotionPreferenceProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(closeStatusPeriods).toContain("2027-03");
      expect(taxSummaryPeriods).toContain("2027-03");
    });

    // Change global header PeriodSelector -> February 2027 (2027-02)
    fireEvent.click(screen.getByRole("combobox", { name: "Accounting Period" }));
    fireEvent.click(screen.getByRole("option", { name: "February 2027 (2027-02)" }));

    await waitFor(() => {
      expect(closeStatusPeriods).toContain("2027-02");
      expect(taxSummaryPeriods).toContain("2027-02");
    });
  });

  it("Dashboard reconciles HITL approval queue count and period bookkeeping review count without hiding work", async () => {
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
              role: "client",
              is_active: true,
              email_verified: true,
              is_owner: true,
              profile_completed: true,
              client: ORG_A,
              authorized_organizations: [ORG_A],
              available_workspaces: ["my_business"],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (
          url.includes("/api/v1/bookkeeping/periods") &&
          !url.includes("/close-status")
        ) {
          return new Response(
            JSON.stringify([makePeriod(ORG_A.id, "2026-12", "December 2026", "open")]),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/close-status")) {
          return new Response(
            JSON.stringify({
              organization_id: ORG_A.id,
              period: "2026-12",
              period_status: {
                client_id: ORG_A.id,
                has_period_record: true,
                is_closed: false,
                is_verified_complete: false,
                pending_review_items: 1,
              },
              unposted_journals_count: 0,
              pending_review_count: 1,
              failed_documents_count: 0,
              failed_extractions_count: 0,
              deferred_other_period_documents_count: 0,
              trial_balance: {
                organization_id: ORG_A.id,
                period: "2026-12",
                currency: "INR",
                total_debits: "0.00",
                total_credits: "0.00",
                is_balanced: true,
                rows: [],
              },
              can_close: false,
              blockers: ["Pending bookkeeping review"],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({ items: [], total: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MotionPreferenceProvider>
          <WorkspaceShellProvider>
            <AuthRoleProvider>
              <MemoryRouter initialEntries={["/app"]}>
                <DashboardFeaturePage />
              </MemoryRouter>
            </AuthRoleProvider>
          </WorkspaceShellProvider>
        </MotionPreferenceProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/0 HITL approvals · 0 awaiting info/i)).toBeInTheDocument();
      expect(screen.getAllByText(/1 bookkeeping review/i).length).toBeGreaterThanOrEqual(
        2,
      );
      expect(screen.getByText(/1 bookkeeping review · TB Debits/i)).toBeInTheDocument();
    });
  });
});
