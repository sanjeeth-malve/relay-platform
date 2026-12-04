import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { setDevMockRole } from "../../lib/api";
import { BookkeepingWorkspacePage } from "../bookkeeping/BookkeepingWorkspacePage";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function authMeResponse(init?: RequestInit) {
  const headers = new Headers(init?.headers);
  const role =
    (headers.get("X-Dev-Role") as "client" | "reviewer" | "admin" | null) ?? "reviewer";
  return jsonResponse({
    user_id: `user-${role}`,
    organization_id: "org-1",
    role,
  });
}

describe("WP-5 Complete Bookkeeping Workspace", () => {
  const originalFetch = globalThis.fetch;
  const OriginalXHR = globalThis.XMLHttpRequest;

  beforeEach(() => {
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: {
          VITE_USE_MOCKS?: string;
          VITE_API_BASE_URL?: string;
          DEV?: boolean;
        };
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_USE_MOCKS: "false",
      VITE_API_BASE_URL: "http://localhost:8000",
      DEV: true,
    };
    setDevMockRole("reviewer");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    globalThis.XMLHttpRequest = OriginalXHR;
    vi.restoreAllMocks();
  });

  it("renders periods & monthly close blockers and locks postings when period is closed", async () => {
    let periodStatus: "open" | "closed" = "open";
    let closeRunTriggered = false;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);

      if (
        url.includes("/api/v1/bookkeeping/periods") &&
        !url.includes("/close") &&
        !url.includes("/monthly-close") &&
        method === "GET"
      ) {
        return jsonResponse([
          {
            id: "per-1",
            organization_id: "org-1",
            name: "November 2026",
            period_code: "2026-11",
            start_date: "2026-11-01",
            end_date: "2026-11-30",
            status: periodStatus,
            created_at: "2026-11-01T00:00:00Z",
            updated_at: "2026-11-01T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/close-status")) {
        return jsonResponse({
          organization_id: "org-1",
          period: "2026-11",
          period_status: {
            client_id: "org-1",
            has_period_record: true,
            is_closed: periodStatus === "closed",
            is_verified_complete: false,
            pending_review_items: 1,
          },
          unposted_journals_count: 2,
          pending_review_count: 1,
          failed_documents_count: 0,
          failed_extractions_count: 0,
          deferred_other_period_documents_count: 0,
          trial_balance: {
            organization_id: "org-1",
            period: "2026-11",
            currency: "INR",
            total_debits: "118000.00",
            total_credits: "118000.00",
            total_net_debits: "118000.00",
            total_net_credits: "118000.00",
            imbalance_amount: "0.00",
            is_balanced: true,
            rows: [],
          },
        });
      }
      if (url.includes("/monthly-close") && method === "POST") {
        closeRunTriggered = true;
        return jsonResponse({
          blocking_reasons: ["Pending review rev-1 must be resolved before period close"],
          deferred_other_period_documents_count: 0,
          failed_documents_count: 0,
          failed_extractions_count: 0,
        });
      }
      if (url.includes("/close") && method === "POST") {
        periodStatus = "closed";
        return jsonResponse({
          id: "per-1",
          organization_id: "org-1",
          name: "November 2026",
          period_code: "2026-11",
          start_date: "2026-11-01",
          end_date: "2026-11-30",
          status: "closed",
          created_at: "2026-11-01T00:00:00Z",
          updated_at: "2026-11-30T00:00:00Z",
        });
      }
      if (url.includes("/api/v1/bookkeeping/invoices")) {
        return jsonResponse({
          items: [
            {
              id: "inv-1",
              organization_id: "org-1",
              direction: "purchase",
              document_kind: "invoice",
              invoice_number: "BILL-01",
              normalized_invoice_number: "BILL-01",
              invoice_date: "2026-11-12",
              party_name: "Apex Traders",
              period: "2026-11",
              currency: "INR",
              taxable_total: "1000.00",
              cgst_total: "90.00",
              sgst_total: "90.00",
              igst_total: "0.00",
              cess_total: "0.00",
              round_off: "0.00",
              tcs_amount: "0.00",
              grand_total: "1180.00",
              paid_amount: "0.00",
              remaining_amount: "1180.00",
              is_reverse_charge: false,
              reversal_count: 0,
              field_confidence: 0.99,
              validation_status: "valid",
              workflow_status: "approved",
              created_at: "2026-11-12T00:00:00Z",
              updated_at: "2026-11-12T00:00:00Z",
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }
      if (url.includes("/api/v1/bookkeeping/expenses")) {
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
      }
      return jsonResponse([]);
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/periods"]}>
          <Routes>
            <Route path="/bookkeeping" element={<BookkeepingWorkspacePage />} />
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText(/Unposted Journals/i)).toBeInTheDocument();
      expect(screen.getByText(/1,18,000\.00/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Run Monthly Close/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Run Close/i }));
    await waitFor(() => {
      expect(closeRunTriggered).toBe(true);
      expect(
        screen.getByText(/Pending review rev-1 must be resolved before period close/i),
      ).toBeInTheDocument();
    });

    // Close the period via ConfirmDialog
    fireEvent.click(screen.getByRole("button", { name: /Close Period/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Close Period/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Reopen Period/i })).toBeInTheDocument();
    });

    // Switch to Invoices tab and confirm closed-period lock disables Post to Ledger
    fireEvent.click(screen.getByRole("button", { name: /Invoices & Expenses/i }));
    const postBtn = await screen.findByRole("button", { name: /Post to Ledger/i });
    expect(postBtn).toBeDisabled();
  });

  it("renders Journals, Trial Balance totals, and Bank Reconciliation CSV import + session report", async () => {
    const csvCalls: string[] = [];
    class MockXMLHttpRequest {
      status = 0;
      responseText = "";
      upload = { onprogress: null as ((ev: ProgressEvent) => void) | null };
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;
      ontimeout: (() => void) | null = null;
      timeout = 0;
      open(_method: string, url: string) {
        csvCalls.push(url);
      }
      setRequestHeader() {}
      getResponseHeader(name: string) {
        return name.toLowerCase() === "content-type" ? "application/json" : null;
      }
      send() {
        this.status = 201;
        this.responseText = JSON.stringify({ imported_count: 5 });
        queueMicrotask(() => this.onload?.());
      }
    }
    globalThis.XMLHttpRequest = MockXMLHttpRequest as unknown as typeof XMLHttpRequest;

    let sessionCompleted = false;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);

      if (
        url.includes("/api/v1/bookkeeping/periods") &&
        !url.includes("/close") &&
        !url.includes("/monthly-close")
      ) {
        return jsonResponse([
          {
            id: "per-open-1",
            organization_id: "org-1",
            name: "October 2026",
            period_code: "2026-10",
            start_date: "2026-10-01",
            end_date: "2026-10-31",
            status: "open",
            created_at: "2026-10-01T00:00:00Z",
            updated_at: "2026-10-01T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/api/v1/bookkeeping/accounts")) {
        return jsonResponse([
          {
            id: "acc-1",
            organization_id: "org-1",
            code: "1010",
            name: "HDFC Bank",
            account_type: "asset",
            normal_balance: "debit",
            currency: "INR",
            is_system: false,
            is_active: true,
            created_at: "2026-10-01T00:00:00Z",
            updated_at: "2026-10-01T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/api/v1/bookkeeping/journals")) {
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
      }
      if (url.includes("/api/v1/bookkeeping/general-ledger")) {
        return jsonResponse({
          organization_id: "org-1",
          currency: "INR",
          limit: 50,
          offset: 0,
          total: 0,
          rows: [],
        });
      }
      if (url.includes("/api/v1/bookkeeping/trial-balance")) {
        return jsonResponse({
          organization_id: "org-1",
          period: "2026-10",
          currency: "INR",
          total_debits: "250000.00",
          total_credits: "250000.00",
          total_net_debits: "250000.00",
          total_net_credits: "250000.00",
          imbalance_amount: "0.00",
          is_balanced: true,
          rows: [
            {
              account_id: "acc-1",
              account_code: "1010",
              account_name: "HDFC Bank",
              account_type: "asset",
              normal_balance: "debit",
              currency: "INR",
              total_debit: "250000.00",
              total_credit: "0.00",
              net_debit: "250000.00",
              net_credit: "0.00",
            },
          ],
        });
      }
      if (url.includes("/api/v1/reconciliation/bank-accounts")) {
        return jsonResponse([
          {
            id: "bank-1",
            organization_id: "org-1",
            account_name: "HDFC Primary",
            bank_name: "HDFC Bank",
            account_number_last4: "4321",
            gl_account_id: "acc-1",
            currency: "INR",
            opening_balance: "0.00",
            is_active: true,
            created_at: "2026-10-01T00:00:00Z",
            updated_at: "2026-10-01T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/api/v1/reconciliation/transactions")) {
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
      }
      if (
        url.includes("/api/v1/reconciliation/sessions/sess-1/complete") &&
        method === "POST"
      ) {
        sessionCompleted = true;
        return jsonResponse({
          id: "sess-1",
          organization_id: "org-1",
          bank_account_id: "bank-1",
          period: "2026-10",
          period_id: "per-open-1",
          period_start: "2026-10-01",
          period_end: "2026-10-31",
          currency: "INR",
          statement_opening_balance: "0.00",
          statement_closing_balance: "250000.00",
          book_closing_balance: "250000.00",
          reconciled_book_balance: "250000.00",
          difference_amount: "0.00",
          status: "completed",
          created_at: "2026-10-31T00:00:00Z",
          updated_at: "2026-10-31T00:00:00Z",
        });
      }
      if (url.includes("/api/v1/reconciliation/sessions/sess-1/report")) {
        return jsonResponse({
          session: {
            id: "sess-1",
            organization_id: "org-1",
            bank_account_id: "bank-1",
            period: "2026-10",
            period_id: "per-open-1",
            period_start: "2026-10-01",
            period_end: "2026-10-31",
            currency: "INR",
            statement_opening_balance: "0.00",
            statement_closing_balance: "250000.00",
            book_closing_balance: "250000.00",
            reconciled_book_balance: "250000.00",
            difference_amount: "0.00",
            status: sessionCompleted ? "completed" : "open",
            created_at: "2026-10-31T00:00:00Z",
            updated_at: "2026-10-31T00:00:00Z",
          },
          matched_count: 4,
          unmatched_count: 0,
          partially_matched_count: 0,
          adjusted_count: 0,
          ambiguous_count: 0,
          pending_review_count: 0,
          total_statement_transactions: 4,
          matched_statement_total: "250000.00",
          unmatched_statement_total: "0.00",
          unmatched_book_gl_entries_count: 0,
          unmatched_book_gl_net_amount: "0.00",
          unexplained_difference: "0.00",
          ready_to_complete: true,
          blocking_reasons: [],
        });
      }
      if (url.includes("/api/v1/reconciliation/sessions")) {
        return jsonResponse([
          {
            id: "sess-1",
            organization_id: "org-1",
            bank_account_id: "bank-1",
            period: "2026-10",
            period_id: "per-open-1",
            period_start: "2026-10-01",
            period_end: "2026-10-31",
            currency: "INR",
            statement_opening_balance: "0.00",
            statement_closing_balance: "250000.00",
            book_closing_balance: "250000.00",
            reconciled_book_balance: "250000.00",
            difference_amount: "0.00",
            status: sessionCompleted ? "completed" : "open",
            created_at: "2026-10-31T00:00:00Z",
            updated_at: "2026-10-31T00:00:00Z",
          },
        ]);
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const { container } = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/journals"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText(/Balanced \(INR\)/i)).toBeInTheDocument();
      expect(screen.getByText("1010")).toBeInTheDocument();
    });

    // Switch to Bank Reconciliation tab
    fireEvent.click(screen.getByRole("button", { name: /Bank Reconciliation/i }));
    await waitFor(() => {
      expect(screen.getByText(/Ready to Complete/i)).toBeInTheDocument();
    });

    // CSV statement upload
    const csvInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const csvFile = new File(["date,amount\n2026-10-10,100.00"], "stmt.csv", {
      type: "text/csv",
    });
    fireEvent.change(csvInput, { target: { files: [csvFile] } });
    await waitFor(() => {
      expect(csvCalls.some((u) => u.includes("/bank-accounts/bank-1/import-csv"))).toBe(
        true,
      );
    });

    // Complete session via ConfirmDialog
    fireEvent.click(screen.getByRole("button", { name: /Complete Session/i }));
    fireEvent.click(
      await screen.findByRole("button", { name: /Confirm Complete Session/i }),
    );
    await waitFor(() => {
      expect(sessionCompleted).toBe(true);
    });
  });
});
