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

const BASE_META = {
  organization_id: "org-1",
  organization_name: "Sharma Traders Pvt Ltd",
  organization_gstin: "29AABCS1429B1ZS",
  currency: "INR",
  period: "2026-11",
  period_status: "open",
  start_date: "2026-11-01",
  end_date: "2026-11-30",
  as_of_date: null,
  generated_at: "2026-12-03T10:00:00Z",
  posted_only: true,
  draft_journals_excluded_count: 1,
  reconciliation_completed_count: 1,
};

describe("WP-8 Financial Statements, Reports & Exports", () => {
  const originalFetch = globalThis.fetch;
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;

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
    URL.createObjectURL = vi.fn(() => "blob:http://localhost/fake-report");
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    vi.restoreAllMocks();
  });

  it("renders all 6 reports, drills down to GL, and downloads authenticated exports", async () => {
    const requestedUrls: string[] = [];
    let exportHeaderChecked = false;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      requestedUrls.push(url);
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);

      if (url.includes("/api/v1/bookkeeping/periods")) {
        return jsonResponse([
          {
            id: "per-1",
            organization_id: "org-1",
            period_code: "2026-11",
            name: "November 2026",
            start_date: "2026-11-01",
            end_date: "2026-11-30",
            status: "open",
            closed_at: null,
            reopened_at: null,
          },
        ]);
      }

      if (url.includes("/api/v1/bookkeeping/accounts")) {
        return jsonResponse([
          {
            id: "acc-4010",
            organization_id: "org-1",
            code: "4010",
            name: "Sales",
            account_type: "income",
            normal_balance: "credit",
            currency: "INR",
            is_system: true,
            is_active: true,
          },
        ]);
      }

      if (url.includes("/reports/profit-and-loss/export")) {
        const hdrs = new Headers(init?.headers);
        exportHeaderChecked =
          hdrs.get("X-Dev-Role") === "reviewer" && !url.includes("token=");
        return new Response("csv,data\nNET,12500.00\n", {
          status: 200,
          headers: {
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition":
              'attachment; filename="relay-profit-and-loss-2026-11.csv"',
          },
        });
      }

      if (url.includes("/reports/profit-and-loss")) {
        return jsonResponse({
          metadata: BASE_META,
          comparative_enabled: true,
          compare_start_date: "2026-10-01",
          compare_end_date: "2026-10-31",
          revenue_items: [
            {
              account_id: "acc-4010",
              account_code: "4010",
              account_name: "Sales",
              account_type: "income",
              normal_balance: "credit",
              classification: "operating_revenue",
              amount: "10000.00",
              prior_amount: "4000.00",
              variance_amount: "6000.00",
              variance_pct: "150.00",
            },
          ],
          cogs_items: [],
          operating_expense_items: [],
          other_income_items: [],
          other_expense_items: [],
          unclassified_income_items: [],
          unclassified_expense_items: [],
          total_operating_revenue: "10000.00",
          total_cogs: "0.00",
          gross_profit: "10000.00",
          total_operating_expenses: "0.00",
          operating_profit: "10000.00",
          total_other_income: "0.00",
          total_other_expenses: "0.00",
          total_unclassified_income: "0.00",
          total_unclassified_expenses: "0.00",
          total_income: "10000.00",
          total_expenses: "0.00",
          net_profit: "10000.00",
          prior_total_income: "4000.00",
          prior_total_expenses: "0.00",
          prior_net_profit: "4000.00",
          net_profit_variance: "6000.00",
          unclassified_accounts: [],
          disclosures: ["1 draft journal(s) in range were excluded."],
        });
      }

      if (url.includes("/reports/balance-sheet")) {
        return jsonResponse({
          metadata: {
            ...BASE_META,
            start_date: null,
            end_date: null,
            as_of_date: "2026-11-30",
          },
          current_assets: [],
          non_current_assets: [],
          unclassified_assets: [],
          total_current_assets: "57160.00",
          total_non_current_assets: "0.00",
          total_unclassified_assets: "0.00",
          total_assets: "57160.00",
          current_liabilities: [],
          non_current_liabilities: [],
          unclassified_liabilities: [],
          total_current_liabilities: "5160.00",
          total_non_current_liabilities: "0.00",
          total_unclassified_liabilities: "0.00",
          total_liabilities: "5160.00",
          equity_items: [],
          prior_earnings_retained: "0.00",
          current_period_earnings: "10000.00",
          total_equity: "52000.00",
          total_liabilities_and_equity: "57160.00",
          is_balanced: true,
          imbalance_amount: "0.00",
          unclassified_accounts: [],
          disclosures: [],
        });
      }

      if (url.includes("/reports/gst-summary")) {
        return jsonResponse({
          metadata: BASE_META,
          outward_supplies: {
            document_count: 1,
            taxable_value: "10000.00",
            cgst: "900.00",
            sgst: "900.00",
            igst: "0.00",
            cess: "0.00",
            total_tax: "1800.00",
            invoice_value: "11800.00",
          },
          outward_credit_notes: {
            document_count: 0,
            taxable_value: "0.00",
            cgst: "0.00",
            sgst: "0.00",
            igst: "0.00",
            cess: "0.00",
            total_tax: "0.00",
            invoice_value: "0.00",
          },
          net_outward_taxable_sales: "10000.00",
          output_cgst: "900.00",
          output_sgst: "900.00",
          output_igst: "0.00",
          output_cess: "0.00",
          total_output_gst: "1800.00",
          inward_invoice_purchases: {
            document_count: 0,
            taxable_value: "0.00",
            cgst: "0.00",
            sgst: "0.00",
            igst: "0.00",
            cess: "0.00",
            total_tax: "0.00",
            invoice_value: "0.00",
          },
          inward_credit_notes: {
            document_count: 0,
            taxable_value: "0.00",
            cgst: "0.00",
            sgst: "0.00",
            igst: "0.00",
            cess: "0.00",
            total_tax: "0.00",
            invoice_value: "0.00",
          },
          posted_business_expenses: {
            document_count: 0,
            taxable_value: "0.00",
            cgst: "0.00",
            sgst: "0.00",
            igst: "0.00",
            cess: "0.00",
            total_tax: "0.00",
            invoice_value: "0.00",
          },
          net_taxable_purchases: "0.00",
          input_cgst: "0.00",
          input_sgst: "0.00",
          input_igst: "0.00",
          input_cess: "0.00",
          eligible_itc_total: "0.00",
          reverse_charge_purchase_taxable: "0.00",
          reverse_charge_purchase_tax: "0.00",
          net_cgst_position: "900.00",
          net_sgst_position: "900.00",
          net_igst_position: "0.00",
          net_cess_position: "0.00",
          net_gst_position: "1800.00",
          posted_sales_invoice_count: 1,
          posted_purchase_invoice_count: 0,
          posted_expense_count: 0,
          draft_or_unposted_invoice_count: 1,
          draft_or_unposted_expense_count: 0,
          non_business_expense_excluded_count: 0,
          disclaimer:
            "Management GST Summary compiled from posted RELAY accounting records. Not a statutory GST return.",
          disclosures: [],
        });
      }

      if (url.includes("/reports/general-ledger")) {
        return jsonResponse({
          metadata: BASE_META,
          ledger: {
            organization_id: "org-1",
            currency: "INR",
            account_id: "acc-4010",
            period: "2026-11",
            date_from: "2026-11-01",
            date_to: "2026-11-30",
            opening_balance: "4000.00",
            rows: [
              {
                line_id: "line-1",
                journal_id: "j-1",
                entry_number: "JE-0001",
                entry_date: "2026-11-05",
                period: "2026-11",
                account_id: "acc-4010",
                account_code: "4010",
                account_name: "Sales",
                account_type: "income",
                normal_balance: "credit",
                party_id: null,
                currency: "INR",
                debit: "0.00",
                credit: "10000.00",
                running_balance: "14000.00",
                source_type: "invoice",
                source_id: "inv-1",
                memo: "INV-101 Sales",
                journal_status: "posted",
              },
            ],
            total: 1,
            limit: 200,
            offset: 0,
          },
          closing_balance: "14000.00",
          truncated_for_limit: false,
          disclosures: [],
        });
      }

      return jsonResponse({});
    });

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/reports"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("Profit & Loss Statement")).toBeInTheDocument();
      expect(screen.getByText("Drafts Excluded: 1")).toBeInTheDocument();
      expect(screen.getByText("150.00%")).toBeInTheDocument();
    });

    // Export CSV using authenticated header fetch (not token query param)
    fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    await waitFor(() => {
      expect(exportHeaderChecked).toBe(true);
    });

    // Switch to Balance Sheet
    fireEvent.click(screen.getByRole("button", { name: "Balance Sheet" }));
    await waitFor(() => {
      expect(screen.getByText("Balanced (Assets = L + E)")).toBeInTheDocument();
    });

    // Switch to GST Summary & check Non-Statutory Disclaimer
    fireEvent.click(screen.getByRole("button", { name: "GST Summary" }));
    await waitFor(() => {
      expect(screen.getByText("Management Summary Only")).toBeInTheDocument();
      expect(screen.getByText(/Not a statutory GST return/i)).toBeInTheDocument();
    });

    // Back to P&L and click account row to drill down into General Ledger
    fireEvent.click(screen.getByRole("button", { name: "Profit & Loss" }));
    await waitFor(() => {
      expect(screen.getByText("Sales")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByText("Sales"));
    await waitFor(() => {
      expect(screen.getByText("General Ledger Report")).toBeInTheDocument();
      expect(
        requestedUrls.some(
          (u) =>
            u.includes("/reports/general-ledger") && u.includes("account_id=acc-4010"),
        ),
      ).toBe(true);
    });
  });

  it("shows honest empty state in mock mode without fabricating numbers", () => {
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: {
          VITE_USE_MOCKS?: string;
          VITE_API_BASE_URL?: string;
          DEV?: boolean;
        };
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_USE_MOCKS: "true",
      VITE_API_BASE_URL: "",
      DEV: true,
    };

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/reports"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    expect(
      screen.getByText("Financial Reports Require Live Backend"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export PDF" })).toBeDisabled();
  });
});
