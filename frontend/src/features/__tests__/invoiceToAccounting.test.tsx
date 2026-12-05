import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { ContextualBar } from "../../components/ContextualBar";
import { setDevMockRole } from "../../lib/api";
import { BookkeepingWorkspacePage } from "../bookkeeping/BookkeepingWorkspacePage";
import { DocumentDetailPage } from "../documents/DocumentDetailPage";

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

function sampleExtraction(overrides: Record<string, unknown> = {}) {
  return {
    id: "ext-1",
    organization_id: "org-1",
    document_id: "doc-1",
    idempotency_key: "idem-1",
    content_sha256: "a".repeat(64),
    extractor_version: "bookkeeping_v1",
    llm_mode: "real",
    model_id: "gemini-4-hydrogen",
    prompt_version: "bookkeeping_extract_v1",
    status: "completed",
    doc_type: "purchase_invoice",
    extraction_method: "pdf_text",
    page_count: 1,
    ocr_used: false,
    classification_confidence: 0.99,
    overall_confidence: 0.99,
    extracted_payload: {
      direction: "purchase",
      invoice_number: "DOS/2026-27/0142",
      invoice_date: "2026-12-12",
      period: "2026-12",
      currency: "INR",
      supplier: {
        name: "Deccan Office Supplies Pvt Ltd",
        gstin: "29AAACD0000A1ZR",
        state_code: "29",
      },
      buyer: {
        name: "Relay Demo",
        gstin: "29AABCR0000D1Z6",
        state_code: "29",
      },
      lines: [
        {
          description: "A4 Copier Paper",
          hsn_code: "4802",
          quantity: "20",
          unit_price: "250.00",
          taxable_value: "5000.00",
          gst_rate: "12.00",
          cgst: "300.00",
          sgst: "300.00",
          igst: "0.00",
        },
      ],
      taxable_total: "5000.00",
      cgst_total: "300.00",
      sgst_total: "300.00",
      igst_total: "0.00",
      cess_total: "0.00",
      grand_total: "5600.00",
    },
    field_confidences: {},
    source_evidence: [
      {
        field_path: "invoice.invoice_number",
        confidence: 0.99,
        source_page: 1,
        source_method: "pdf_text",
        source_excerpt: "Invoice No: DOS/2026-27/0142",
      },
    ],
    validation_status: "valid",
    validation_errors: [],
    validation_warnings: [],
    attempt_count: 1,
    correction_history: [],
    created_at: "2026-12-05T14:00:00Z",
    updated_at: "2026-12-05T14:00:00Z",
    ...overrides,
  };
}

function sampleInvoice(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: "inv-1",
    organization_id: "org-1",
    direction: "purchase",
    document_kind: "invoice",
    document_id: "doc-1",
    extraction_id: "ext-1",
    party_id: "party-1",
    party_name: "Deccan Office Supplies Pvt Ltd",
    party_gstin: "29AAACD0000A1Z5",
    party_state_code: "29",
    place_of_supply: "29",
    invoice_number: "DOS/2026-27/0142",
    invoice_date: "2026-12-12",
    period: "2026-12",
    currency: "INR",
    is_reverse_charge: false,
    lines: [
      {
        description: "A4 Copier Paper",
        hsn_sac_code: "4802",
        quantity: "20",
        unit_price: "250.00",
        taxable_value: "5000.00",
        gst_rate: "12.00",
        cgst: "300.00",
        sgst: "300.00",
        igst: "0.00",
      },
    ],
    taxable_total: "5000.00",
    cgst_total: "300.00",
    sgst_total: "300.00",
    igst_total: "0.00",
    cess_total: "0.00",
    tcs_amount: "0.00",
    round_off: "0.00",
    grand_total: "5600.00",
    paid_amount: "0.00",
    field_confidence: 0.99,
    validation_status: "valid",
    validation_issues: [],
    workflow_status: "draft",
    posted_journal_id: null,
    reversal_count: 0,
    created_at: "2026-12-05T14:05:00Z",
    updated_at: "2026-12-05T14:05:00Z",
    ...overrides,
  };
}

describe("Invoice-to-Accounting End-to-End Frontend Workflow", () => {
  const originalFetch = globalThis.fetch;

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
    setDevMockRole("client");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("renders nested extraction payload, provenance, and converts valid purchase invoice into draft", async () => {
    let createdFromExtBody: Record<string, unknown> | null = null;
    const invoicesStore: Array<Record<string, unknown>> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/api/v1/documents/doc-1") && method === "GET") {
        return jsonResponse({
          id: "doc-1",
          organization_id: "org-1",
          original_filename: "synthetic.pdf",
          kind: "invoice",
          content_type: "application/pdf",
          size_bytes: 2416,
          status: "processed",
          created_at: "2026-12-05T14:00:00Z",
        });
      }
      if (url.includes("/api/v1/bookkeeping/documents/doc-1/extractions")) {
        return jsonResponse([sampleExtraction()]);
      }
      if (
        url.includes("/api/v1/bookkeeping/invoices/from-extraction") &&
        method === "POST"
      ) {
        createdFromExtBody = JSON.parse(String(init?.body ?? "{}"));
        const created = sampleInvoice();
        invoicesStore.push(created);
        return jsonResponse(created, 201);
      }
      if (url.includes("/api/v1/bookkeeping/invoices") && method === "GET") {
        return jsonResponse({
          items: invoicesStore,
          total: invoicesStore.length,
          limit: 100,
          offset: 0,
        });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-1"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("Deccan Office Supplies Pvt Ltd")).toBeInTheDocument();
      expect(screen.getByText("Relay Demo")).toBeInTheDocument();
      expect(screen.getByText("A4 Copier Paper")).toBeInTheDocument();
      expect(screen.getByText(/Field Provenance \(1 traces\)/i)).toBeInTheDocument();
    });

    const convertBtn = await screen.findByRole("button", {
      name: /Create Draft Invoice/i,
    });
    fireEvent.click(convertBtn);

    await waitFor(() => {
      expect(createdFromExtBody?.extraction_id).toBe("ext-1");
      expect(
        screen.getByRole("link", { name: /Open Draft Invoice in Books & Reports/i }),
      ).toBeInTheDocument();
    });
  });

  it("handles invalid extraction -> needs_review draft, existing draft detection, 409 conflicts, and unsupported doc types", async () => {
    let conflictMode = false;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/api/v1/documents/doc-invalid") && method === "GET") {
        return jsonResponse({
          id: "doc-invalid",
          organization_id: "org-1",
          original_filename: "bad-gstin.pdf",
          kind: "invoice",
          content_type: "application/pdf",
          size_bytes: 2416,
          status: "processed",
          created_at: "2026-12-05T14:00:00Z",
        });
      }
      if (url.includes("/api/v1/bookkeeping/documents/doc-invalid/extractions")) {
        return jsonResponse([
          sampleExtraction({
            id: "ext-bad",
            document_id: "doc-invalid",
            status: "needs_review",
            validation_status: "invalid",
            validation_errors: [
              {
                code: "GSTIN_INVALID_CHECKSUM",
                severity: "error",
                field_path: "supplier.gstin",
                message: "Checksum failed",
              },
            ],
            validation_warnings: [
              {
                code: "DOCUMENT_DATE_IN_FUTURE",
                severity: "warning",
                field_path: "invoice_date",
                message: "Date in future",
              },
            ],
          }),
        ]);
      }
      if (
        url.includes("/api/v1/bookkeeping/invoices/from-extraction") &&
        method === "POST"
      ) {
        if (conflictMode) {
          return jsonResponse(
            { error: { code: "CONFLICT", message: "Duplicate invoice exists" } },
            409,
          );
        }
        return jsonResponse(
          sampleInvoice({
            id: "inv-bad",
            extraction_id: "ext-bad",
            workflow_status: "needs_review",
            validation_status: "invalid",
          }),
          201,
        );
      }
      if (url.includes("/api/v1/bookkeeping/invoices") && method === "GET") {
        return jsonResponse({ items: [], total: 0, limit: 100, offset: 0 });
      }
      if (url.includes("/api/v1/documents/doc-bank") && method === "GET") {
        return jsonResponse({
          id: "doc-bank",
          organization_id: "org-1",
          original_filename: "stmt.pdf",
          kind: "bank_statement",
          content_type: "application/pdf",
          size_bytes: 1000,
          status: "processed",
          created_at: "2026-12-05T14:00:00Z",
        });
      }
      if (url.includes("/api/v1/bookkeeping/documents/doc-bank/extractions")) {
        return jsonResponse([
          sampleExtraction({
            id: "ext-bank",
            doc_type: "bank_statement",
            document_id: "doc-bank",
          }),
        ]);
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const first = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-invalid"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText(/GSTIN_INVALID_CHECKSUM/i)).toBeInTheDocument();
      expect(screen.getByText(/DOCUMENT_DATE_IN_FUTURE/i)).toBeInTheDocument();
    });

    conflictMode = true;
    fireEvent.click(screen.getByRole("button", { name: /Create Draft Invoice/i }));
    await waitFor(() => {
      const alerts = screen.getAllByRole("alert");
      expect(
        alerts.some((el) => /Duplicate invoice exists/i.test(el.textContent ?? "")),
      ).toBe(true);
    });
    first.unmount();

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-bank"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText(/cannot be converted directly/i)).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Create Draft/i }),
    ).not.toBeInTheDocument();
  });

  it("supports reviewer correction, approval, and explicit GL posting while blocking client actions", async () => {
    setDevMockRole("client");
    let currentInv = sampleInvoice({
      workflow_status: "needs_review",
      validation_status: "invalid",
      validation_issues: ["GSTIN_INVALID_CHECKSUM"],
    });

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/api/v1/bookkeeping/periods") && method === "GET") {
        return jsonResponse([
          {
            id: "per-1",
            organization_id: "org-1",
            name: "December 2026",
            period_code: "2026-12",
            start_date: "2026-12-01",
            end_date: "2026-12-31",
            status: "open",
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-01T00:00:00Z",
          },
        ]);
      }
      if (
        url.includes("/api/v1/bookkeeping/invoices/inv-1/correct") &&
        method === "PATCH"
      ) {
        currentInv = sampleInvoice({
          party_gstin: "29AAACD0000A1ZR",
          workflow_status: "draft",
          validation_status: "valid",
          validation_issues: [],
        });
        return jsonResponse(currentInv);
      }
      if (
        url.includes("/api/v1/bookkeeping/invoices/inv-1/approve") &&
        method === "POST"
      ) {
        currentInv = {
          ...currentInv,
          workflow_status: "approved",
          reviewed_by: "user-reviewer",
        };
        return jsonResponse(currentInv);
      }
      if (url.includes("/api/v1/bookkeeping/invoices/inv-1/post") && method === "POST") {
        currentInv = {
          ...currentInv,
          workflow_status: "posted",
          posted_journal_id: "jnl-99",
        };
        return jsonResponse({
          invoice: currentInv,
          journal_entry: { id: "jnl-99" },
        });
      }
      if (url.includes("/api/v1/bookkeeping/invoices") && method === "GET") {
        return jsonResponse({ items: [currentInv], total: 1, limit: 50, offset: 0 });
      }
      if (url.includes("/api/v1/bookkeeping/expenses") && method === "GET") {
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const clientView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/invoices"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("DOS/2026-27/0142")).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Correct & Revalidate/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Approve Invoice/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Post to Ledger/i }),
    ).not.toBeInTheDocument();
    clientView.unmount();

    // Now render as reviewer: invalid invoice cannot be approved until corrected.
    setDevMockRole("reviewer");
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/invoices"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Approve Invoice/i })).toBeDisabled();
    });
    expect(
      screen.queryByRole("button", { name: /Post to Ledger/i }),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Correct & Revalidate/i }));
    fireEvent.change(screen.getByLabelText("Correct party GSTIN"), {
      target: { value: "29AAACD0000A1ZR" },
    });
    fireEvent.change(screen.getByLabelText("Correction reason"), {
      target: { value: "Fixed Mod-36 checksum digit" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save & Revalidate/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Approve Invoice/i })).not.toBeDisabled();
    });

    fireEvent.click(screen.getByRole("button", { name: /Approve Invoice/i }));
    fireEvent.click(
      await screen.findByRole("button", { name: /Confirm Approve Invoice/i }),
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Post to Ledger/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Post to Ledger/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Post Invoice/i }));

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /Journal jnl-99/i })).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Post to Ledger/i }),
    ).not.toBeInTheDocument();

    // Status filter works
    fireEvent.change(screen.getByLabelText("Filter invoices by status"), {
      target: { value: "needs_review" },
    });
    expect(screen.getByText(/No matching accounting invoices/i)).toBeInTheDocument();
  });

  it("initializes period from ?period= query parameter safely across valid, missing, and invalid periods", async () => {
    setDevMockRole("reviewer");
    const requestedPeriods: string[] = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/api/v1/bookkeeping/periods") && method === "GET") {
        return jsonResponse([
          {
            id: "per-11",
            organization_id: "org-1",
            name: "November 2026",
            period_code: "2026-11",
            start_date: "2026-11-01",
            end_date: "2026-11-30",
            status: "open",
            created_at: "2026-11-01T00:00:00Z",
            updated_at: "2026-11-01T00:00:00Z",
          },
          {
            id: "per-12",
            organization_id: "org-1",
            name: "December 2026",
            period_code: "2026-12",
            start_date: "2026-12-01",
            end_date: "2026-12-31",
            status: "open",
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-01T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/api/v1/bookkeeping/invoices") && method === "GET") {
        const parsed = new URL(url);
        const p = parsed.searchParams.get("period") ?? "";
        requestedPeriods.push(p);
        if (p === "2026-12") {
          return jsonResponse({
            items: [
              sampleInvoice({
                id: "inv-dec",
                period: "2026-12",
                invoice_number: "DEC-01",
              }),
            ],
            total: 1,
            limit: 50,
            offset: 0,
          });
        }
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
      }
      if (url.includes("/api/v1/bookkeeping/expenses") && method === "GET") {
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    // 1. Valid ?period=2026-12 selects 2026-12 even though 2026-11 is first open period.
    const validView = render(
      <AppProviders>
        <MemoryRouter
          initialEntries={["/bookkeeping/invoices?invoiceId=inv-dec&period=2026-12"]}
        >
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(screen.getByText("DEC-01")).toBeInTheDocument();
      expect(screen.getByLabelText("Active financial period")).toHaveValue("2026-12");
    });
    validView.unmount();

    // 2. Invalid ?period=1999-01 falls back safely to first open period (2026-11).
    const invalidView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/invoices?period=1999-01"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(screen.getByLabelText("Active financial period")).toHaveValue("2026-11");
    });
    invalidView.unmount();

    // 3. Missing ?period= preserves default first open period (2026-11).
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/invoices"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(screen.getByLabelText("Active financial period")).toHaveValue("2026-11");
    });
    expect(requestedPeriods).toContain("2026-12");
    expect(requestedPeriods).toContain("2026-11");
  });

  it("clears stale success banners on subsequent failures and handles approval 409 conflict without marking approved", async () => {
    setDevMockRole("reviewer");
    let currentInv = sampleInvoice({
      workflow_status: "needs_review",
      validation_status: "invalid",
      validation_issues: ["GSTIN_INVALID_CHECKSUM"],
    });
    let approveShouldConflict = true;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/api/v1/bookkeeping/periods") && method === "GET") {
        return jsonResponse([
          {
            id: "per-12",
            organization_id: "org-1",
            name: "December 2026",
            period_code: "2026-12",
            start_date: "2026-12-01",
            end_date: "2026-12-31",
            status: "open",
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-01T00:00:00Z",
          },
        ]);
      }
      if (
        url.includes("/api/v1/bookkeeping/invoices/inv-1/correct") &&
        method === "PATCH"
      ) {
        currentInv = sampleInvoice({
          workflow_status: "draft",
          validation_status: "valid",
          validation_issues: [],
        });
        return jsonResponse(currentInv);
      }
      if (
        url.includes("/api/v1/bookkeeping/invoices/inv-1/approve") &&
        method === "POST"
      ) {
        if (approveShouldConflict) {
          return jsonResponse(
            {
              error: {
                code: "CONFLICT",
                message: "Cannot approve invoice while an active duplicate remains.",
              },
            },
            409,
          );
        }
        currentInv = { ...currentInv, workflow_status: "approved" };
        return jsonResponse(currentInv);
      }
      if (url.includes("/api/v1/bookkeeping/invoices/inv-1/post") && method === "POST") {
        return jsonResponse(
          {
            error: { code: "CONFLICT", message: "Default AP account 2010 is inactive." },
          },
          409,
        );
      }
      if (url.includes("/api/v1/bookkeeping/invoices") && method === "GET") {
        return jsonResponse({ items: [currentInv], total: 1, limit: 50, offset: 0 });
      }
      if (url.includes("/api/v1/bookkeeping/expenses") && method === "GET") {
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/invoices?period=2026-12"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("DOS/2026-27/0142")).toBeInTheDocument();
    });

    // Successful correction shows success banner
    fireEvent.click(screen.getByRole("button", { name: /Correct & Revalidate/i }));
    fireEvent.change(screen.getByLabelText("Correction reason"), {
      target: { value: "Fixed checksum" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save & Revalidate/i }));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/Corrected invoice/i);
    });

    // Subsequent 409 on approve clears the green correction banner and shows the 409 error
    fireEvent.click(screen.getByRole("button", { name: /Approve Invoice/i }));
    fireEvent.click(
      await screen.findByRole("button", { name: /Confirm Approve Invoice/i }),
    );
    await waitFor(() => {
      expect(screen.getByText(/active duplicate remains/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Corrected invoice/i)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Post to Ledger/i }),
    ).not.toBeInTheDocument();

    // Retry approval succeeds, then failed post clears the green approval banner
    approveShouldConflict = false;
    fireEvent.click(screen.getByRole("button", { name: /Approve Invoice/i }));
    fireEvent.click(
      await screen.findByRole("button", { name: /Confirm Approve Invoice/i }),
    );
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/Approved invoice/i);
    });

    fireEvent.click(screen.getByRole("button", { name: /Post to Ledger/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Post Invoice/i }));
    await waitFor(() => {
      expect(
        screen.getByText(/Default AP account 2010 is inactive/i),
      ).toBeInTheDocument();
    });
    expect(screen.queryByText(/Approved invoice/i)).not.toBeInTheDocument();
  });

  it("converts expense_receipt via createExpenseFromExtraction and handles timeout + idempotent retry on invoice conversion", async () => {
    setDevMockRole("client");
    let expensePayload: Record<string, unknown> | null = null;
    let invoiceConvertAttempts = 0;
    const invoicesStore: Array<Record<string, unknown>> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);

      if (url.includes("/api/v1/documents/doc-rec") && method === "GET") {
        return jsonResponse({
          id: "doc-rec",
          organization_id: "org-1",
          original_filename: "receipt.pdf",
          kind: "invoice",
          content_type: "application/pdf",
          size_bytes: 1200,
          status: "processed",
          created_at: "2026-12-05T14:00:00Z",
        });
      }
      if (url.includes("/api/v1/bookkeeping/documents/doc-rec/extractions")) {
        return jsonResponse([
          sampleExtraction({
            id: "ext-rec",
            document_id: "doc-rec",
            doc_type: "expense_receipt",
            extracted_payload: {
              vendor_name: "Metro Courier",
              total_amount: "450.00",
              currency: "INR",
            },
          }),
        ]);
      }
      if (
        url.includes("/api/v1/bookkeeping/expenses/from-extraction") &&
        method === "POST"
      ) {
        expensePayload = JSON.parse(String(init?.body ?? "{}"));
        return jsonResponse(
          {
            id: "exp-1",
            organization_id: "org-1",
            extraction_id: "ext-rec",
            vendor_name: "Metro Courier",
            expense_date: "2026-12-12",
            period: "2026-12",
            currency: "INR",
            taxable_amount: "450.00",
            cgst_amount: "0.00",
            sgst_amount: "0.00",
            igst_amount: "0.00",
            total_amount: "450.00",
            expense_classification: "business",
            is_business_expense: true,
            category_confidence: 0.99,
            workflow_status: "draft",
            reversal_count: 0,
            created_at: "2026-12-05T14:05:00Z",
            updated_at: "2026-12-05T14:05:00Z",
          },
          201,
        );
      }
      if (url.includes("/api/v1/bookkeeping/expenses") && method === "GET") {
        return jsonResponse({ items: [], total: 0, limit: 100, offset: 0 });
      }

      if (url.includes("/api/v1/documents/doc-timeout") && method === "GET") {
        return jsonResponse({
          id: "doc-timeout",
          organization_id: "org-1",
          original_filename: "timeout.pdf",
          kind: "invoice",
          content_type: "application/pdf",
          size_bytes: 2000,
          status: "processed",
          created_at: "2026-12-05T14:00:00Z",
        });
      }
      if (url.includes("/api/v1/bookkeeping/documents/doc-timeout/extractions")) {
        return jsonResponse([
          sampleExtraction({ id: "ext-timeout", document_id: "doc-timeout" }),
        ]);
      }
      if (
        url.includes("/api/v1/bookkeeping/invoices/from-extraction") &&
        method === "POST"
      ) {
        invoiceConvertAttempts += 1;
        if (invoiceConvertAttempts === 1) {
          throw new Error("Request timed out");
        }
        const existing = sampleInvoice({
          id: "inv-existing",
          extraction_id: "ext-timeout",
          period: "2026-12",
        });
        invoicesStore.splice(0, invoicesStore.length, existing);
        return jsonResponse(existing, 201);
      }
      if (url.includes("/api/v1/bookkeeping/invoices") && method === "GET") {
        return jsonResponse({
          items: invoicesStore,
          total: invoicesStore.length,
          limit: 100,
          offset: 0,
        });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    // 1. Expense receipt conversion
    const recView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-rec"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    const expBtn = await screen.findByRole("button", { name: /Create Draft Expense/i });
    fireEvent.click(expBtn);
    await waitFor(() => {
      expect(expensePayload?.extraction_id).toBe("ext-rec");
      expect(screen.getByText("exp-1")).toBeInTheDocument();
      expect(
        screen.getByRole("link", { name: /Open Expense in Books & Reports/i }),
      ).toBeInTheDocument();
    });
    recView.unmount();

    // 2. Timeout then safe single retry returning existing draft with &period=2026-12
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-timeout"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    const invBtn = await screen.findByRole("button", { name: /Create Draft Invoice/i });
    fireEvent.click(invBtn);
    await waitFor(() => {
      const alerts = screen.getAllByRole("alert");
      expect(
        alerts.some((el) =>
          /NETWORK_ERROR: Request timed out/i.test(el.textContent ?? ""),
        ),
      ).toBe(true);
    });
    expect(invoiceConvertAttempts).toBe(1);

    fireEvent.click(screen.getByRole("button", { name: /Create Draft Invoice/i }));
    await waitFor(() => {
      const link = screen.getByRole("link", {
        name: /Open Draft Invoice in Books & Reports/i,
      });
      expect(link).toHaveAttribute(
        "href",
        "/bookkeeping/invoices?invoiceId=inv-existing&period=2026-12",
      );
    });
    expect(invoiceConvertAttempts).toBe(2);
    expect(
      screen.queryByText(/NETWORK_ERROR: Request timed out/i),
    ).not.toBeInTheDocument();
  });

  it("shows inline loading state, blocks repeated clicks, surfaces errors in card, and detects existing drafts on reload", async () => {
    setDevMockRole("client");
    let resolvePending!: (value: Response) => void;
    let convertCalls = 0;
    const invoicesStore: Array<Record<string, unknown>> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/api/v1/documents/doc-ux") && method === "GET") {
        return jsonResponse({
          id: "doc-ux",
          organization_id: "org-1",
          original_filename: "ux-test.pdf",
          kind: "invoice",
          content_type: "application/pdf",
          size_bytes: 2416,
          status: "processed",
          created_at: "2026-12-05T14:00:00Z",
        });
      }
      if (url.includes("/api/v1/bookkeeping/documents/doc-ux/extractions")) {
        return jsonResponse([
          sampleExtraction({
            id: "ext-ux",
            document_id: "doc-ux",
            status: "needs_review",
            validation_status: "invalid",
          }),
        ]);
      }
      if (
        url.includes("/api/v1/bookkeeping/invoices/from-extraction") &&
        method === "POST"
      ) {
        convertCalls += 1;
        return await new Promise<Response>((resolve) => {
          resolvePending = resolve;
        });
      }
      if (url.includes("/api/v1/bookkeeping/invoices") && method === "GET") {
        return jsonResponse({
          items: invoicesStore,
          total: invoicesStore.length,
          limit: 100,
          offset: 0,
        });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const firstMount = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-ux"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    const btn = await screen.findByRole("button", { name: /Create Draft Invoice/i });
    fireEvent.click(btn);
    fireEvent.click(btn);

    await waitFor(() => {
      expect(
        screen.getAllByText(/Creating draft invoice\.\.\./i).length,
      ).toBeGreaterThanOrEqual(1);
    });
    expect(convertCalls).toBe(1);

    const staged = sampleInvoice({
      id: "inv-ux-1",
      extraction_id: "ext-ux",
      invoice_number: "DOS/2026-27/0142",
      period: "2026-12",
      workflow_status: "needs_review",
      validation_status: "invalid",
    });
    invoicesStore.push(staged);
    resolvePending(jsonResponse(staged, 201));

    await waitFor(() => {
      expect(screen.getByText("inv-ux-1")).toBeInTheDocument();
      expect(
        screen.getByText(/Draft invoice DOS\/2026-27\/0142 created/i),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("link", { name: /Open Draft Invoice in Books & Reports/i }),
      ).toHaveAttribute(
        "href",
        "/bookkeeping/invoices?invoiceId=inv-ux-1&period=2026-12",
      );
    });
    firstMount.unmount();

    // Simulate page reload: existing draft is detected and displayed without Create button.
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-ux"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("inv-ux-1")).toBeInTheDocument();
      expect(
        screen.getByRole("link", { name: /Open Draft Invoice in Books & Reports/i }),
      ).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Create Draft Invoice/i }),
    ).not.toBeInTheDocument();
  });

  it("synchronizes global ContextualBar PeriodSelector and BookkeepingWorkspacePage period across invoices and close readiness", async () => {
    setDevMockRole("reviewer");
    const closeStatusPeriods: string[] = [];
    const invoicePeriods: string[] = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/close-status")) {
        const match = url.match(/periods\/([^/]+)\/close-status/);
        const p = match?.[1] ?? new URL(url).searchParams.get("period") ?? "";
        closeStatusPeriods.push(p);
        return jsonResponse({
          organization_id: "org-1",
          period: p,
          period_status: {
            client_id: "org-1",
            has_period_record: true,
            is_closed: p === "2026-11",
            is_verified_complete: false,
            pending_review_items: 0,
          },
          unposted_journals_count: 0,
          pending_review_count: 0,
          failed_documents_count: 0,
          failed_extractions_count: 0,
          deferred_other_period_documents_count: 0,
          trial_balance: {
            organization_id: "org-1",
            period: p,
            currency: "INR",
            total_debits: "0.00",
            total_credits: "0.00",
            is_balanced: true,
            rows: [],
          },
          can_close: p === "2026-12",
          blockers: [],
        });
      }
      if (url.includes("/api/v1/bookkeeping/periods") && method === "GET") {
        return jsonResponse([
          {
            id: "per-11",
            organization_id: "org-1",
            name: "November 2026",
            period_code: "2026-11",
            start_date: "2026-11-01",
            end_date: "2026-11-30",
            status: "closed",
            created_at: "2026-11-01T00:00:00Z",
            updated_at: "2026-11-01T00:00:00Z",
          },
          {
            id: "per-12",
            organization_id: "org-1",
            name: "December 2026",
            period_code: "2026-12",
            start_date: "2026-12-01",
            end_date: "2026-12-31",
            status: "open",
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-01T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/api/v1/bookkeeping/invoices") && method === "GET") {
        const p = new URL(url).searchParams.get("period") ?? "";
        invoicePeriods.push(p);
        return jsonResponse({
          items:
            p === "2026-12"
              ? [
                  sampleInvoice({
                    id: "inv-dec-sync",
                    period: "2026-12",
                    invoice_number: "DEC-SYNC",
                  }),
                ]
              : [],
          total: p === "2026-12" ? 1 : 0,
          limit: 50,
          offset: 0,
        });
      }
      if (url.includes("/api/v1/bookkeeping/expenses") && method === "GET") {
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const bkView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/invoices"]}>
          <ContextualBar />
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    // 1. Initial open period (2026-12) syncs to BOTH global header and workspace selector.
    await waitFor(() => {
      expect(screen.getByLabelText("Active financial period")).toHaveValue("2026-12");
      expect(
        screen.getByRole("combobox", { name: /Accounting Period/i }),
      ).toHaveTextContent(/December 2026 \(2026-12\)/i);
      expect(screen.getByText("DEC-SYNC")).toBeInTheDocument();
    });
    expect(invoicePeriods).toContain("2026-12");

    // 2. Changing the global header PeriodSelector updates BookkeepingWorkspacePage and invoice query.
    fireEvent.click(screen.getByRole("combobox", { name: /Accounting Period/i }));
    fireEvent.click(
      await screen.findByRole("option", { name: /November 2026 \(2026-11\)/i }),
    );

    await waitFor(() => {
      expect(screen.getByLabelText("Active financial period")).toHaveValue("2026-11");
      expect(screen.getByText(/No matching accounting invoices/i)).toBeInTheDocument();
    });
    expect(invoicePeriods).toContain("2026-11");

    // 3. Changing the BookkeepingWorkspacePage selector updates the global header PeriodSelector.
    fireEvent.change(screen.getByLabelText("Active financial period"), {
      target: { value: "2026-12" },
    });
    await waitFor(() => {
      expect(
        screen.getByRole("combobox", { name: /Accounting Period/i }),
      ).toHaveTextContent(/December 2026 \(2026-12\)/i);
      expect(screen.getByText("DEC-SYNC")).toBeInTheDocument();
    });

    // 4. Switching to Periods & Close uses the synchronized 2026-12 period for close-status.
    fireEvent.click(screen.getByRole("button", { name: /Periods & Close/i }));
    await waitFor(() => {
      expect(closeStatusPeriods).toContain("2026-12");
    });
    bkView.unmount();

    // 5. Non-bookkeeping page preserves existing global ACCOUNTING_PERIOD_OPTIONS (Nov 2026).
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/dashboard"]}>
          <ContextualBar />
        </MemoryRouter>
      </AppProviders>,
    );
    expect(
      screen.getByRole("combobox", { name: /Accounting Period/i }),
    ).toHaveTextContent(/Nov 2026 \(2026-11\)/i);
  });
});
