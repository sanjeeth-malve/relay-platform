import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { AuthRoleProvider } from "../../app/roleContext";
import { MotionPreferenceProvider } from "../../context/MotionPreferenceContext";
import { WorkspaceShellProvider } from "../../context/WorkspaceShellContext";
import { setDevMockRole } from "../../lib/api";
import { TaxFilingWorkspacePage } from "../tax/TaxFilingWorkspacePage";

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

describe("WP-10 Tax Preparation & GST Compliance Workspace", () => {
  const originalFetch = globalThis.fetch;
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;

  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:http://localhost/fake-gst");
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    vi.restoreAllMocks();
  });

  it("shows honest non-fabricated empty state in Mock Mode", () => {
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: { VITE_USE_MOCKS?: string; VITE_API_BASE_URL?: string };
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_USE_MOCKS: "true",
      VITE_API_BASE_URL: "http://localhost:8000",
    };
    setDevMockRole("reviewer");

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tax"]}>
          <TaxFilingWorkspacePage />
        </MemoryRouter>
      </AppProviders>,
    );

    expect(screen.getByText("Tax Preparation & GST Returns")).toBeInTheDocument();
    expect(
      screen.getByText(/Live Backend Required for Statutory GST Calculations/i),
    ).toBeInTheDocument();
  });

  it("drives GST return preparation, GSTR-2B reconciliation, HITL filing, status polling, and export", async () => {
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

    let g1Status = "draft";
    let attemptStatus = "uncertain";
    let ackNum: string | null = null;
    let discStatus = "open";

    const g1Payload = {
      schema_version: "in-gstr1-v1",
      rule_version: "in-gst-cbic-2026.1",
      gstin: "29AABCS1429B1ZS",
      fp: "112026",
      b2b: [
        {
          ctin: "27AABCC1234A1Z5",
          inv: [
            {
              source_invoice_id: "inv-1",
              inum: "INV-2026-001",
              idt: "2026-11-05",
              val: "11800.00",
              pos: "27",
              rchrg: "N",
              inv_typ: "R",
              itms: [],
            },
          ],
        },
      ],
      b2cl: [],
      b2cs: [],
      cdnr: [],
      cdnur: [],
      exports: [],
      nil_exempt_taxable_total: "0.00",
      hsn_summary: [
        {
          hsn_sc: "998314",
          qty: "1.00",
          txval: "10000.00",
          camt: "0.00",
          samt: "0.00",
          iamt: "1800.00",
          csamt: "0.00",
        },
      ],
      total_taxable_value: "10000.00",
      total_igst: "1800.00",
      total_cgst: "0.00",
      total_sgst: "0.00",
      total_cess: "0.00",
      total_invoice_value: "11800.00",
      source_invoice_ids: ["inv-1"],
    };

    const g3bPayload = {
      schema_version: "in-gstr3b-v1",
      rule_version: "in-gst-cbic-2026.1",
      gstin: "29AABCS1429B1ZS",
      ret_period: "112026",
      table_3_1_a_outward_taxable: {
        taxable_value: "10000.00",
        igst: "1800.00",
        cgst: "0.00",
        sgst: "0.00",
        cess: "0.00",
      },
      table_3_1_b_zero_rated: {
        taxable_value: "0.00",
        igst: "0.00",
        cgst: "0.00",
        sgst: "0.00",
        cess: "0.00",
      },
      table_3_1_c_nil_exempt: {
        taxable_value: "0.00",
        igst: "0.00",
        cgst: "0.00",
        sgst: "0.00",
        cess: "0.00",
      },
      table_3_1_d_inward_rcm: {
        taxable_value: "0.00",
        igst: "0.00",
        cgst: "0.00",
        sgst: "0.00",
        cess: "0.00",
      },
      table_4_a_3_inward_rcm_itc: {
        taxable_value: "0.00",
        igst: "0.00",
        cgst: "0.00",
        sgst: "0.00",
        cess: "0.00",
      },
      table_4_a_5_all_other_itc: {
        taxable_value: "5000.00",
        igst: "0.00",
        cgst: "450.00",
        sgst: "450.00",
        cess: "0.00",
      },
      table_4_b_ineligible_itc: {
        taxable_value: "1000.00",
        igst: "0.00",
        cgst: "90.00",
        sgst: "90.00",
        cess: "0.00",
      },
      net_itc_available: {
        taxable_value: "5000.00",
        igst: "0.00",
        cgst: "450.00",
        sgst: "450.00",
        cess: "0.00",
      },
      blocked_itc_items: [
        {
          invoice_id: "inv-blocked",
          reason: "Section 17(5) motor car repair",
          amount: "180.00",
        },
      ],
      regular_tax_payable_after_itc: {
        cgst: "0.00",
        sgst: "0.00",
        igst: "900.00",
        total: "900.00",
      },
      rcm_cash_tax_payable: { cgst: "0.00", sgst: "0.00", igst: "0.00", total: "0.00" },
      total_cess_payable: "0.00",
      total_cash_liability: {
        cgst: "0.00",
        sgst: "0.00",
        igst: "900.00",
        total: "900.00",
      },
      excess_itc_carryforward: {
        cgst: "0.00",
        sgst: "0.00",
        igst: "0.00",
        total: "0.00",
      },
      manual_verification_notes: [],
      gstr1_cross_check_diff: "0.00",
      gl_output_tax_diff: "0.00",
      gl_input_tax_diff: "0.00",
      source_invoice_ids: ["inv-1"],
      source_expense_ids: [],
      gst_return_draft_compat: {
        id: "draft-g3b",
        client_id: "org-1",
        period: "2026-11",
        return_type: "gstr_3b",
        output_tax: { cgst: "0.00", sgst: "0.00", igst: "1800.00", total: "1800.00" },
        itc_claimed: { cgst: "450.00", sgst: "450.00", igst: "0.00", total: "900.00" },
        blocked_itc: [
          {
            invoice_id: "inv-blocked",
            reason: "Section 17(5) motor car repair",
            amount: "180.00",
          },
        ],
        tax_payable: { cgst: "0.00", sgst: "0.00", igst: "900.00", total: "900.00" },
        status: "draft",
        explanation: "Deterministic Rule 88A offset",
      },
    };

    const buildDraftG1 = () => ({
      id: "draft-g1",
      organization_id: "org-1",
      tax_period_id: "tp-1",
      period: "2026-11",
      return_type: "gstr_1",
      status: g1Status,
      current_version: 1,
      payload_hash: "a".repeat(64),
      rule_version: "in-gst-cbic-2026.1",
      payload: g1Payload,
      validation_report: {
        rule_version: "in-gst-cbic-2026.1",
        is_ready_for_filing: true,
        blocking_error_count: 0,
        warning_count: 0,
        missing_fields: [],
        issues: [],
      },
      calculation_trace: {},
      review_item_id: "rev-tax-1",
      filed_acknowledgement_number: ackNum,
      filed_at: ackNum ? "2026-12-03T12:00:00Z" : null,
      provider_name: "deterministic_mock_gsp",
      created_at: "2026-12-03T10:00:00Z",
      updated_at: "2026-12-03T10:00:00Z",
    });

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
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
      if (url.includes("/api/v1/tax/gst/summary")) {
        return jsonResponse({
          period: "2026-11",
          tax_period: {
            id: "tp-1",
            organization_id: "org-1",
            period: "2026-11",
            financial_period_id: "per-1",
            filing_frequency: "monthly",
            status: g1Status,
            gstin_snapshot: "29AABCS1429B1ZS",
            readiness_snapshot: {},
            created_at: "2026-12-03T10:00:00Z",
            updated_at: "2026-12-03T10:00:00Z",
          },
          readiness: {
            organization_id: "org-1",
            period: "2026-11",
            organization_gstin: "29AABCS1429B1ZS",
            state_code: "29",
            filing_frequency: "monthly",
            bookkeeping_period_status: "open",
            reconciliation_completed_count: 1,
            posted_sales_count: 1,
            posted_purchase_count: 1,
            posted_expense_count: 0,
            draft_or_unposted_invoice_count: 0,
            draft_or_unposted_expense_count: 0,
            open_critical_discrepancies: discStatus === "open" ? 1 : 0,
            is_ready_for_preparation: true,
            ready_to_approve: discStatus !== "open",
            blockers: [],
            warnings: [],
          },
          gstr1_draft: buildDraftG1(),
          gstr3b_draft: {
            ...buildDraftG1(),
            id: "draft-g3b",
            return_type: "gstr_3b",
            payload: g3bPayload,
          },
          gstr1_payload: g1Payload,
          gstr3b_payload: g3bPayload,
          latest_reconciliation: {
            id: "recon-1",
            organization_id: "org-1",
            period: "2026-11",
            status: "completed",
            source_type: "gstr2b_import",
            rule_version: "in-gst-cbic-2026.1",
            summary: {},
            discrepancy_count: 1,
            critical_discrepancy_count: 1,
            discrepancies: [
              {
                id: "disc-1",
                organization_id: "org-1",
                reconciliation_id: "recon-1",
                period: "2026-11",
                source_record_type: "accounting_invoice",
                source_record_id: "pinv-1",
                category: "GSTR2B_TAX_AMOUNT_MISMATCH",
                expected_value: "800.00",
                actual_value: "900.00",
                difference_amount: "100.00",
                severity: "critical",
                explanation: "GSTR-2B supplier tax differs from purchase register.",
                suggested_resolution: "Verify supplier invoice.",
                resolution_status: discStatus,
                resolution_notes: null,
                created_at: "2026-12-03T10:00:00Z",
                updated_at: "2026-12-03T10:00:00Z",
              },
            ],
            created_at: "2026-12-03T10:00:00Z",
            updated_at: "2026-12-03T10:00:00Z",
          },
          filing_attempts: [
            {
              id: "att-1",
              organization_id: "org-1",
              tax_return_draft_id: "draft-g1",
              version_number: 1,
              idempotency_key: "idem-g1",
              provider_name: "deterministic_mock_gsp",
              status: attemptStatus,
              request_payload_hash: "a".repeat(64),
              provider_reference_id: "MOCK-REF-1",
              provider_response: {},
              acknowledgement_number: ackNum,
              acknowledged_at: ackNum ? "2026-12-03T12:00:00Z" : null,
              error_code: null,
              error_message: null,
              review_item_id: "rev-tax-1",
              initiated_by: "user-reviewer",
              created_at: "2026-12-03T10:00:00Z",
              updated_at: "2026-12-03T10:00:00Z",
            },
          ],
        });
      }
      if (url.includes("/api/v1/tax/gst/discrepancies/disc-1/resolve")) {
        discStatus = "resolved";
        return jsonResponse({
          id: "disc-1",
          organization_id: "org-1",
          reconciliation_id: "recon-1",
          period: "2026-11",
          source_record_type: "accounting_invoice",
          source_record_id: "pinv-1",
          category: "GSTR2B_TAX_AMOUNT_MISMATCH",
          expected_value: "800.00",
          actual_value: "900.00",
          difference_amount: "100.00",
          severity: "critical",
          explanation: "GSTR-2B supplier tax differs from purchase register.",
          suggested_resolution: "Verify supplier invoice.",
          resolution_status: "resolved",
          resolution_notes: "Resolved by test",
          created_at: "2026-12-03T10:00:00Z",
          updated_at: "2026-12-03T10:05:00Z",
        });
      }
      if (url.includes("/api/v1/tax/gst/filing-attempts/att-1/poll")) {
        attemptStatus = "acknowledged";
        g1Status = "filed_and_acknowledged";
        ackNum = "MOCK-ARN-999";
        return jsonResponse({
          attempt: {
            id: "att-1",
            organization_id: "org-1",
            tax_return_draft_id: "draft-g1",
            version_number: 1,
            idempotency_key: "idem-g1",
            provider_name: "deterministic_mock_gsp",
            status: "acknowledged",
            request_payload_hash: "a".repeat(64),
            provider_reference_id: "MOCK-REF-1",
            provider_response: {},
            acknowledgement_number: "MOCK-ARN-999",
            acknowledged_at: "2026-12-03T12:00:00Z",
            error_code: null,
            error_message: null,
            review_item_id: "rev-tax-1",
            initiated_by: "user-reviewer",
            created_at: "2026-12-03T10:00:00Z",
            updated_at: "2026-12-03T12:00:00Z",
          },
          draft: buildDraftG1(),
        });
      }
      if (url.includes("/api/v1/tax/gst/returns/draft-g1/export")) {
        return new Response('{"period":"2026-11"}', {
          status: 200,
          headers: {
            "Content-Type": "application/json",
            "Content-Disposition": 'attachment; filename="gstr_1_2026-11_v1.json"',
          },
        });
      }
      return jsonResponse({});
    }) as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tax"]}>
          <TaxFilingWorkspacePage />
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(
        screen.getByText(/Period Filing Readiness \(2026-11\)/i),
      ).toBeInTheDocument();
    });
    expect(screen.getByText(/Total Cash Payable: INR 900.00/i)).toBeInTheDocument();

    // Check GSTR-1 tab & Export JSON
    fireEvent.click(screen.getByRole("tab", { name: "GSTR-1" }));
    expect(screen.getByText(/INV-2026-001/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Export GSTR-1 JSON" }));
    await waitFor(() => {
      expect(screen.getByText(/Downloaded gstr_1_2026-11_v1\.json/i)).toBeInTheDocument();
    });

    // Check GSTR-3B tab & Sec 17(5) Blocked ITC
    fireEvent.click(screen.getByRole("tab", { name: "GSTR-3B" }));
    expect(screen.getByText(/Section 17\(5\) motor car repair/i)).toBeInTheDocument();

    // Check Reconciliation tab & resolve critical discrepancy
    fireEvent.click(screen.getByRole("tab", { name: "Reconciliation & GSTR-2B" }));
    expect(screen.getByText("GSTR2B_TAX_AMOUNT_MISMATCH")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Mark Resolved" }));
    await waitFor(() => {
      expect(screen.getByText(/Updated discrepancy .* to resolved/i)).toBeInTheDocument();
    });

    // Check Approvals & Filings tab & Poll uncertain attempt
    fireEvent.click(screen.getByRole("tab", { name: "Approvals & Filings" }));
    expect(
      screen.getByRole("button", { name: "Poll Filing Status" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Poll Filing Status" }));
    await waitFor(() => {
      expect(screen.getByText(/ARN MOCK-ARN-999/i)).toBeInTheDocument();
    });
  });

  it("enforces AUD10-07 provenance badge, AUD10-08 audit disclosure, and AUD10-09 status-gated HITL button", async () => {
    setDevMockRole("reviewer");
    let draftStatus = "draft";
    let readyToApprove = false;
    let activePeriod = "2026-12";

    const summaryBase = () => ({
      period: activePeriod,
      tax_period: {
        id: "tp-1",
        organization_id: "org-1",
        period: activePeriod,
        gstin_snapshot: "29AABCS1429B1ZS",
        filing_frequency: "monthly",
        status: draftStatus,
        readiness_snapshot: {},
        created_at: "2026-12-03T10:00:00Z",
        updated_at: "2026-12-03T10:00:00Z",
      },
      readiness: {
        period: activePeriod,
        organization_gstin: "29AABCS1429B1ZS",
        state_code: "29",
        filing_frequency: "monthly",
        bookkeeping_period_status: "open",
        reconciliation_completed_count: 1,
        posted_sales_count: 1,
        posted_purchase_count: 0,
        posted_expense_count: 0,
        draft_or_unposted_invoice_count: 0,
        draft_or_unposted_expense_count: 0,
        open_critical_discrepancies: readyToApprove ? 0 : 1,
        is_ready_for_preparation: true,
        ready_to_approve: readyToApprove,
        blockers: readyToApprove ? [] : ["Unresolved critical discrepancy."],
        warnings: [],
        checked_at: "2026-12-03T10:00:00Z",
      },
      gstr1_draft: {
        id: "draft-g1",
        organization_id: "org-1",
        tax_period_id: "tp-1",
        period: activePeriod,
        return_type: "gstr_1",
        status: draftStatus,
        current_version: 1,
        payload_hash: "a".repeat(64),
        rule_version: "in-gst-cbic-2026.1",
        payload: {
          gstin: "29AABCS1429B1ZS",
          period: activePeriod,
          rule_version: "in-gst-cbic-2026.1",
          total_invoices: 1,
          total_taxable_value: "10000.00",
          total_tax_amount: "1800.00",
          b2b: [],
          b2c_large: [],
          b2c_small: [],
          credit_debit_notes: [],
          exports: [],
          nil_exempt_non_gst: { nil_rated: "0.00", exempted: "0.00", non_gst: "0.00" },
          hsn_summary: [],
        },
        calculation_trace: {},
        validation_report: {
          is_ready_for_filing: readyToApprove,
          blocking_error_count: readyToApprove ? 0 : 1,
          warning_count: 0,
          issues: [],
        },
        review_item_id: draftStatus === "draft" ? null : "rev-1",
        filed_acknowledgement_number: null,
        filed_at: null,
        provider_name: null,
        is_live_statutory_filing: false,
        prepared_by: "rev-1",
        created_at: "2026-12-03T10:00:00Z",
        updated_at: "2026-12-03T10:00:00Z",
      },
      gstr3b_draft: null,
      gstr1_payload: null,
      gstr3b_payload: null,
      latest_reconciliation: null,
      filing_attempts: [
        {
          id: "att-spoof",
          organization_id: "org-1",
          tax_return_draft_id: "draft-g1",
          version_number: 1,
          idempotency_key: "spoof-1",
          provider_name: "gstn_live_production",
          status: "failed",
          dispatch_state: "provider_rejected",
          dispatch_intent_at: "2026-12-03T10:00:00Z",
          dispatched_at: "2026-12-03T10:00:01Z",
          request_metadata: {},
          is_live_statutory_filing: false,
          request_payload_hash: "a".repeat(64),
          provider_reference_id: null,
          provider_response: {},
          acknowledgement_number: null,
          acknowledged_at: null,
          error_code: "TEST_ERR",
          error_message: "Simulated failure",
          review_item_id: "rev-1",
          initiated_by: "rev-2",
          created_at: "2026-12-03T10:00:00Z",
          updated_at: "2026-12-03T10:00:00Z",
        },
      ],
    });

    (globalThis as unknown as { fetch: typeof fetch }).fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
        if (url.includes("/api/v1/bookkeeping/periods")) {
          return jsonResponse({
            items: [
              {
                id: `fp-${activePeriod}`,
                organization_id: "org-1",
                period_code: activePeriod,
                start_date: `${activePeriod}-01`,
                end_date: `${activePeriod}-28`,
                status: "open",
                closed_at: null,
                reopened_at: null,
              },
            ],
            total: 1,
          });
        }
        if (url.includes("/api/v1/tax/gst/summary")) {
          return jsonResponse(summaryBase());
        }
        if (url.includes("/api/v1/tax/gst/returns/draft-g1/request-approval")) {
          draftStatus = "awaiting_approval";
          return jsonResponse({
            draft: summaryBase().gstr1_draft,
            review_item_id: "rev-1",
            review_status: "pending",
          });
        }
        return jsonResponse({ error: { message: `Unhandled ${url}` } }, 404);
      },
    );

    const view = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tax"]}>
          <TaxFilingWorkspacePage />
        </MemoryRouter>
      </AppProviders>,
    );
    fireEvent.change(screen.getByLabelText("Custom GST period"), {
      target: { value: activePeriod },
    });

    await waitFor(() => {
      expect(
        screen.getByText(new RegExp(`GST Period ${activePeriod}: draft`)),
      ).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("tab", { name: "Approvals & Filings" }));

    // AUD10-08 accurate disclosure (wait for async query resolution on period change)
    await waitFor(() => {
      expect(
        screen.getByText(/persist durable filing attempts and/i),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText(/when executed via an agent\/task workflow/i),
    ).toBeInTheDocument();

    // AUD10-07: spoofed provider_name with is_live_statutory_filing=false MUST show Simulated Mock!
    expect(screen.getByText("gstn_live_production")).toBeInTheDocument();
    expect(screen.getByText("Simulated Mock")).toBeInTheDocument();
    expect(screen.queryByText("Live GSTN")).not.toBeInTheDocument();

    // AUD10-09: disabled when readyToApprove is false
    const reqBtnBlocked = screen.getByRole("button", { name: "Request HITL Approval" });
    expect(reqBtnBlocked).toBeDisabled();

    // Remount with distinct cache key & readyToApprove = true -> button enabled -> transitions to awaiting_approval
    readyToApprove = true;
    activePeriod = "2026-10";
    view.unmount();

    const readyView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tax"]}>
          <TaxFilingWorkspacePage />
        </MemoryRouter>
      </AppProviders>,
    );
    fireEvent.change(screen.getByLabelText("Custom GST period"), {
      target: { value: activePeriod },
    });
    await waitFor(() => {
      expect(
        screen.getByText(new RegExp(`GST Period ${activePeriod}: draft`)),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("tab", { name: "Approvals & Filings" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Request HITL Approval" })).toBeEnabled();
    });
    const reqBtnReady = screen.getByRole("button", { name: "Request HITL Approval" });
    fireEvent.click(reqBtnReady);
    await waitFor(() => {
      expect(screen.getByText(/Awaiting HITL Review Decision/i)).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: "Request HITL Approval" }),
    ).not.toBeInTheDocument();
    readyView.unmount();

    // Verify validating, approved, submission_pending, submitted, filed_and_acknowledged hide Request HITL Approval
    const lockedCases: Array<[string, string]> = [
      ["validating", "2026-09"],
      ["approved", "2026-08"],
      ["submission_pending", "2026-07"],
      ["submitted", "2026-06"],
      ["filed_and_acknowledged", "2026-05"],
    ];
    for (const [lockedStatus, periodCode] of lockedCases) {
      draftStatus = lockedStatus;
      activePeriod = periodCode;
      const lockedView = render(
        <AppProviders>
          <MemoryRouter initialEntries={["/tax"]}>
            <TaxFilingWorkspacePage />
          </MemoryRouter>
        </AppProviders>,
      );
      fireEvent.change(screen.getByLabelText("Custom GST period"), {
        target: { value: periodCode },
      });
      await waitFor(() => {
        expect(
          screen.getByText(new RegExp(`GST Period ${periodCode}: ${lockedStatus}`)),
        ).toBeInTheDocument();
      });
      fireEvent.click(screen.getByRole("tab", { name: "Approvals & Filings" }));
      await waitFor(() => {
        expect(
          screen.getByText(/persist durable filing attempts and/i),
        ).toBeInTheDocument();
      });
      expect(
        screen.queryByRole("button", { name: "Request HITL Approval" }),
      ).not.toBeInTheDocument();
      lockedView.unmount();
    }
  });

  it("merges tax_periods into period selector, hides staff actions for client role, and surfaces backend errors", async () => {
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
    setDevMockRole("client");

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/api/v1/bookkeeping/periods")) return jsonResponse([]);
      if (url.includes("/api/v1/tax/gst/periods")) {
        return jsonResponse({
          items: [
            {
              id: "tp-only",
              organization_id: "org-1",
              period: "2026-04",
              financial_period_id: null,
              filing_frequency: "monthly",
              status: "draft",
              gstin_snapshot: "29AABCS1429B1ZS",
              readiness_snapshot: {},
              created_at: "2026-12-03T10:00:00Z",
              updated_at: "2026-12-03T10:00:00Z",
            },
          ],
          total: 1,
        });
      }
      if (url.includes("/api/v1/tax/gst/summary")) {
        return jsonResponse(
          { error: { code: "BAD_REQUEST", message: "Simulated GST API failure" } },
          400,
        );
      }
      return jsonResponse({ error: { message: `Unhandled ${url}` } }, 404);
    });

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tax"]}>
          <TaxFilingWorkspacePage />
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(
      () => {
        expect(screen.getByText(/Unable to Load GST Workspace/i)).toBeInTheDocument();
        expect(screen.getByText(/Simulated GST API failure/i)).toBeInTheDocument();
      },
      { timeout: 3500 },
    );
    const periodSelect = screen.getByLabelText("Tax Period") as HTMLSelectElement;
    expect(Array.from(periodSelect.options).some((opt) => opt.value === "2026-04")).toBe(
      true,
    );

    expect(screen.getByRole("button", { name: /Prepare GSTR-1/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Prepare GSTR-3B/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Run Reconciliation/i })).toBeDisabled();
  });

  it("renders quarterly (QRMP), composition, and non-GST (none) schemes safely without errors", async () => {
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

    for (const [freq, expectedBadge, expectsDisabled] of [
      ["quarterly", /Scheme: Quarterly \(QRMP\)/i, false],
      ["composition", /Scheme: Composition Scheme \(CMP-08 \/ GSTR-4\)/i, true],
      ["none", /Scheme: Non-GST Registered/i, true],
    ] as const) {
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
        if (url.includes("/api/v1/bookkeeping/periods")) {
          return jsonResponse([
            {
              id: "fp-2026-12",
              organization_id: "org-1",
              period_code: "2026-12",
              name: "December 2026",
              start_date: "2026-12-01",
              end_date: "2026-12-31",
              status: "open",
            },
          ]);
        }
        if (url.includes("/api/v1/tax/gst/periods")) {
          return jsonResponse({ items: [], total: 0 });
        }
        if (url.includes("/api/v1/tax/gst/summary")) {
          return jsonResponse({
            period: "2026-12",
            tax_period: null,
            readiness: {
              organization_id: "org-1",
              period: "2026-12",
              organization_gstin: freq === "none" ? null : "29AABCS1429B1ZS",
              state_code: "29",
              filing_frequency: freq,
              bookkeeping_period_status: "open",
              reconciliation_completed_count: 0,
              posted_sales_count: 0,
              posted_purchase_count: 0,
              posted_expense_count: 0,
              draft_or_unposted_invoice_count: 0,
              draft_or_unposted_expense_count: 0,
              open_critical_discrepancies: 0,
              is_ready_for_preparation: !expectsDisabled,
              ready_to_approve: !expectsDisabled,
              blockers: expectsDisabled
                ? [`GSTR-1 and GSTR-3B do not apply for scheme ${freq}.`]
                : [],
              warnings: [],
            },
            gstr1_draft: null,
            gstr3b_draft: null,
            gstr1_payload: null,
            gstr3b_payload: null,
            latest_reconciliation: null,
            filing_attempts: [],
          });
        }
        return jsonResponse({ error: { message: `Unhandled ${url}` } }, 404);
      });

      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const view = render(
        <QueryClientProvider client={qc}>
          <MotionPreferenceProvider>
            <WorkspaceShellProvider>
              <AuthRoleProvider>
                <MemoryRouter initialEntries={["/tax"]}>
                  <TaxFilingWorkspacePage />
                </MemoryRouter>
              </AuthRoleProvider>
            </WorkspaceShellProvider>
          </MotionPreferenceProvider>
        </QueryClientProvider>,
      );

      await waitFor(() => {
        expect(screen.getByText(expectedBadge)).toBeInTheDocument();
      });
      await waitFor(() => {
        expect(
          screen.queryByText(/Unable to Load GST Workspace/i),
        ).not.toBeInTheDocument();
      });

      const g1Btn = screen.getByRole("button", { name: /Prepare GSTR-1/i });
      const g3bBtn = screen.getByRole("button", { name: /Prepare GSTR-3B/i });
      if (expectsDisabled) {
        expect(g1Btn).toBeDisabled();
        expect(g3bBtn).toBeDisabled();
      } else {
        expect(g1Btn).not.toBeDisabled();
        expect(g3bBtn).not.toBeDisabled();
      }
      view.unmount();
    }
  });
});
