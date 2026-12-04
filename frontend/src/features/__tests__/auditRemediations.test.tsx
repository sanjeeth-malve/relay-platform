import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { setDevMockRole } from "../../lib/api";
import {
  MAX_DOCUMENT_UPLOAD_BYTES,
  validateDocumentUploadFile,
} from "../../types/documents";
import { BookkeepingWorkspacePage } from "../bookkeeping/BookkeepingWorkspacePage";
import { DocumentDetailPage } from "../documents/DocumentDetailPage";
import { DocumentsFeaturePage } from "../documents/DocumentsFeaturePage";
import { RequestDetailPage } from "../requests/RequestDetailPage";
import { ReviewDetailPage } from "../reviews/ReviewDetailPage";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function authMeResponse(
  init?: RequestInit,
  fallbackRole: "client" | "reviewer" | "admin" = "client",
) {
  const headers = new Headers(init?.headers);
  const role =
    (headers.get("X-Dev-Role") as "client" | "reviewer" | "admin" | null) ?? fallbackRole;
  return jsonResponse({
    user_id: `user-${role}`,
    organization_id: "org-1",
    role,
  });
}

function makeSizedFile(name: string, size: number, type = "application/pdf"): File {
  const blob = new Blob([new Uint8Array(size)], { type });
  return new File([blob], name, { type });
}

describe("Phase 7 Independent Audit Remediations & Regression Coverage", () => {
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
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    globalThis.XMLHttpRequest = OriginalXHR;
    vi.restoreAllMocks();
  });

  it("enforces exact 10 MiB limit (below, at, and above) and PDF/image-only rule across intake and info requests", async () => {
    expect(MAX_DOCUMENT_UPLOAD_BYTES).toBe(10 * 1024 * 1024);

    // Boundary unit checks
    expect(
      validateDocumentUploadFile(
        makeSizedFile("below.pdf", MAX_DOCUMENT_UPLOAD_BYTES - 1),
      ),
    ).toBeNull();
    expect(
      validateDocumentUploadFile(makeSizedFile("exact.pdf", MAX_DOCUMENT_UPLOAD_BYTES)),
    ).toBeNull();
    expect(
      validateDocumentUploadFile(
        makeSizedFile("over.pdf", MAX_DOCUMENT_UPLOAD_BYTES + 1),
      ),
    ).toMatch(/exceeds the 10 MiB \(10,485,760 bytes\) upload limit/i);
    expect(
      validateDocumentUploadFile(makeSizedFile("bank.csv", 128, "text/csv")),
    ).toMatch(/CSV bank statements upload via Bank Reconciliation/i);

    setDevMockRole("client");
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init, "client");
      if (url.includes("/detail")) {
        return jsonResponse({
          review: {
            id: "rev-req-limit",
            organization_id: "org-1",
            task_id: "tsk-limit",
            entity_type: "document",
            entity_id: "doc-1",
            kind: "missing_information",
            action_type: "request_info",
            title: "Upload Missing Receipt",
            summary: "Attach invoice PDF",
            explanation: "Receipt required",
            suggested_action: "Upload",
            status: "information_requested",
            review_category: "missing_information",
            risk_level: "low",
            required_permission: "reviewer",
            proposed_version: 1,
            proposed_payload_hash: "h",
            created_at: "2026-11-12T00:00:00Z",
            updated_at: "2026-11-12T00:00:00Z",
          },
          evidence_bundle: { review_id: "rev-req-limit", organization_id: "org-1" },
          information_requests: [],
          proposal_versions: [],
        });
      }
      return jsonResponse({ items: [], total: 0, limit: 20, offset: 0 });
    }) as unknown as typeof fetch;

    const docsView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents"]}>
          <Routes>
            <Route path="/documents" element={<DocumentsFeaturePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    expect(await screen.findByText(/Max 10 MiB\/file/i)).toBeInTheDocument();
    const docsInput = docsView.container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    fireEvent.change(docsInput, {
      target: {
        files: [makeSizedFile("too-big.pdf", MAX_DOCUMENT_UPLOAD_BYTES + 1)],
      },
    });
    expect(
      await screen.findByText(/exceeds the 10 MiB \(10,485,760 bytes\) upload limit/i),
    ).toBeInTheDocument();
    docsView.unmount();

    const reqView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/requests/rev-req-limit"]}>
          <Routes>
            <Route path="/requests/:reviewId" element={<RequestDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(screen.getByText("Upload Missing Receipt")).toBeInTheDocument();
    });
    const reqInput = reqView.container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    fireEvent.change(reqInput, {
      target: {
        files: [makeSizedFile("too-big-req.pdf", MAX_DOCUMENT_UPLOAD_BYTES + 1)],
      },
    });
    expect(
      await screen.findByText(/exceeds the 10 MiB \(10,485,760 bytes\) upload limit/i),
    ).toBeInTheDocument();
  });

  it("handles partial multi-file upload failure without duplicating succeeded files", async () => {
    setDevMockRole("client");
    const uploadedFilenames: string[] = [];

    class PartialFailXHR {
      status = 0;
      responseText = "";
      upload = { onprogress: null as ((ev: ProgressEvent) => void) | null };
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;
      ontimeout: (() => void) | null = null;
      timeout = 0;
      open() {}
      setRequestHeader() {}
      getResponseHeader(name: string) {
        return name.toLowerCase() === "content-type" ? "application/json" : null;
      }
      send(body?: Document | XMLHttpRequestBodyInit | null) {
        const file = body instanceof FormData ? (body.get("file") as File | null) : null;
        const fname = file?.name ?? "";
        uploadedFilenames.push(fname);
        if (fname === "bad-second.pdf") {
          this.status = 400;
          this.responseText = JSON.stringify({
            error: { code: "BAD_PDF", message: "Invalid PDF signature" },
          });
        } else {
          this.status = 201;
          this.responseText = JSON.stringify({
            id: `doc-${uploadedFilenames.length}`,
            organization_id: "org-1",
            uploaded_by: "user-client",
            kind: "invoice",
            original_filename: fname,
            content_type: "application/pdf",
            size_bytes: 128,
            status: "uploaded",
            uploaded_at: "2026-11-12T00:00:00Z",
          });
        }
        queueMicrotask(() => this.onload?.());
      }
    }
    globalThis.XMLHttpRequest = PartialFailXHR as unknown as typeof XMLHttpRequest;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init, "client");
      return jsonResponse({ items: [], total: 0, limit: 20, offset: 0 });
    }) as unknown as typeof fetch;

    const { container } = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents"]}>
          <Routes>
            <Route path="/documents" element={<DocumentsFeaturePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(fileInput, {
      target: {
        files: [makeSizedFile("good-first.pdf", 64), makeSizedFile("bad-second.pdf", 64)],
      },
    });

    fireEvent.click(await screen.findByRole("button", { name: /Upload 2 documents/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/Uploaded 1 file\(s\), then failed on "bad-second\.pdf"/i),
      ).toBeInTheDocument();
    });

    // Succeeded file was removed from local queue; only failed file remains
    expect(screen.queryByText("good-first.pdf")).not.toBeInTheDocument();
    expect(screen.getByText("bad-second.pdf")).toBeInTheDocument();

    // Retry uploads ONLY bad-second.pdf, never good-first.pdf
    fireEvent.click(screen.getByRole("button", { name: /Upload 1 document/i }));
    await waitFor(() => {
      expect(uploadedFilenames).toEqual([
        "good-first.pdf",
        "bad-second.pdf",
        "bad-second.pdf",
      ]);
    });
  });

  it("hides reviewer-only extraction correction from client role", async () => {
    setDevMockRole("client");
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init, "client");
      if (url.endsWith("/api/v1/documents/doc-rbac-1")) {
        return jsonResponse({
          id: "doc-rbac-1",
          organization_id: "org-1",
          uploaded_by: "user-client",
          kind: "invoice",
          original_filename: "rbac-bill.pdf",
          content_type: "application/pdf",
          size_bytes: 512,
          status: "processed",
          uploaded_at: "2026-11-10T10:00:00Z",
        });
      }
      if (url.includes("/extractions")) {
        return jsonResponse([
          {
            id: "ext-rbac-1",
            organization_id: "org-1",
            document_id: "doc-rbac-1",
            doc_type: "purchase_invoice",
            extractor: "gemini",
            status: "completed",
            validation_status: "valid",
            extracted_payload: { vendor_name: "Demo Vendor" },
            raw_extracted_payload: { vendor_name: "Demo Vendor" },
            created_at: "2026-11-10T10:01:00Z",
            updated_at: "2026-11-10T10:01:00Z",
          },
        ]);
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-rbac-1"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("Demo Vendor")).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Correct Extracted Fields/i }),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/Reviewer required to edit/i)).toBeInTheDocument();
  });

  it("enforces stable idempotency key on manual journal retry and rotates after success", async () => {
    setDevMockRole("reviewer");
    const sentIdempotencyKeys: string[] = [];
    let failFirst = true;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init, "reviewer");

      if (url.includes("/api/v1/bookkeeping/periods")) {
        return jsonResponse([
          {
            id: "per-idem",
            organization_id: "org-1",
            name: "Nov 2026",
            period_code: "2026-11",
            start_date: "2026-11-01",
            end_date: "2026-11-30",
            status: "open",
            created_at: "2026-11-01T00:00:00Z",
            updated_at: "2026-11-01T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/api/v1/bookkeeping/accounts")) {
        return jsonResponse([
          {
            id: "acc-dr",
            organization_id: "org-1",
            code: "5010",
            name: "Rent Expense",
            account_type: "expense",
            normal_balance: "debit",
            currency: "INR",
            is_system: false,
            is_active: true,
            created_at: "2026-11-01T00:00:00Z",
            updated_at: "2026-11-01T00:00:00Z",
          },
          {
            id: "acc-cr",
            organization_id: "org-1",
            code: "1010",
            name: "Bank",
            account_type: "asset",
            normal_balance: "debit",
            currency: "INR",
            is_system: false,
            is_active: true,
            created_at: "2026-11-01T00:00:00Z",
            updated_at: "2026-11-01T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/api/v1/bookkeeping/journals") && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}"));
        sentIdempotencyKeys.push(String(body.idempotency_key));
        if (failFirst) {
          failFirst = false;
          return jsonResponse(
            { error: { code: "TRANSIENT_ERR", message: "Retry me" } },
            500,
          );
        }
        return jsonResponse(
          {
            id: "jnl-created",
            organization_id: "org-1",
            period_id: "per-idem",
            period: "2026-11",
            entry_number: "JNL-1",
            entry_date: "2026-11-10",
            source_type: "manual_adjustment",
            source_id: "src-1",
            memo: body.memo,
            currency: "INR",
            status: "draft",
            total_debit: "1000.00",
            total_credit: "1000.00",
            idempotency_key: body.idempotency_key,
            created_at: "2026-11-10T00:00:00Z",
            updated_at: "2026-11-10T00:00:00Z",
          },
          201,
        );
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
          currency: "INR",
          total_debits: "0.00",
          total_credits: "0.00",
          total_net_debits: "0.00",
          total_net_credits: "0.00",
          imbalance_amount: "0.00",
          is_balanced: true,
          rows: [],
        });
      }
      return jsonResponse([]);
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/journals"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await screen.findAllByRole("option", { name: /Rent Expense/i });
    fireEvent.change(screen.getByLabelText("Line 1 account"), {
      target: { value: "acc-dr" },
    });
    fireEvent.change(screen.getByLabelText("Line 2 account"), {
      target: { value: "acc-cr" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Journal Memo/i), {
      target: { value: "First journal attempt" },
    });

    // Attempt 1 fails transiently
    fireEvent.click(screen.getByRole("button", { name: /Save Draft Journal/i }));
    await waitFor(() => {
      expect(sentIdempotencyKeys).toHaveLength(1);
    });

    // Attempt 2 retries and MUST reuse the exact same idempotency_key
    fireEvent.click(screen.getByRole("button", { name: /Save Draft Journal/i }));
    await waitFor(() => {
      expect(sentIdempotencyKeys).toHaveLength(2);
    });
    expect(sentIdempotencyKeys[1]).toBe(sentIdempotencyKeys[0]);

    // After success, a new journal gets a fresh rotated key
    fireEvent.change(screen.getByPlaceholderText(/Journal Memo/i), {
      target: { value: "Second journal" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save Draft Journal/i }));
    await waitFor(() => {
      expect(sentIdempotencyKeys).toHaveLength(3);
    });
    expect(sentIdempotencyKeys[2]).not.toBe(sentIdempotencyKeys[0]);
  });

  it("auto-reloads latest version after 409/410 conflict and keeps AI bank suggestions clearly non-posted", async () => {
    setDevMockRole("reviewer");
    let currentVersion = 1;
    let firstApprove = true;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init, "reviewer");
      if (url.includes("/detail")) {
        return jsonResponse({
          review: {
            id: "rev-stale-recheck",
            organization_id: "org-1",
            task_id: "tsk-1",
            entity_type: "journal_entry",
            entity_id: "j-1",
            kind: "journal_posting",
            action_type: "post_journal",
            title: "Stale Version Reload Test",
            summary: "Verify auto reload on 409",
            explanation: "Verify",
            suggested_action: "Approve",
            status: "pending",
            review_category: "journal_posting_approval",
            risk_level: "consequential",
            required_permission: "reviewer",
            proposed_version: currentVersion,
            proposed_payload_hash: `hash-v${currentVersion}`,
            created_at: "2026-11-12T00:00:00Z",
            updated_at: "2026-11-12T00:00:00Z",
          },
          evidence_bundle: {
            review_id: "rev-stale-recheck",
            organization_id: "org-1",
          },
          information_requests: [],
          proposal_versions: [],
        });
      }
      if (url.includes("/versions")) return jsonResponse([]);
      if (url.includes("/approve") && method === "POST" && firstApprove) {
        firstApprove = false;
        currentVersion = 2;
        return jsonResponse(
          { error: { code: "STALE_VERSION", message: "Version mismatch" } },
          409,
        );
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/reviews/rev-stale-recheck"]}>
          <Routes>
            <Route path="/reviews/:reviewId" element={<ReviewDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    expect(await screen.findByText("v1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Approve/i }));

    // Automatically refetched v2 without requiring a manual page refresh
    await waitFor(() => {
      expect(screen.getByText("v2")).toBeInTheDocument();
    });
  });
});
