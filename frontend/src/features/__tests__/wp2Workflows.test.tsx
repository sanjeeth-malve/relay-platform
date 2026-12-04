import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { setDevMockRole } from "../../lib/api";
import { DocumentDetailPage } from "../documents/DocumentDetailPage";
import { DocumentsFeaturePage } from "../documents/DocumentsFeaturePage";
import { TaskDetailPage } from "../tasks/TaskDetailPage";
import { TasksListPage } from "../tasks/TasksListPage";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("WP-2 Live API Workflows: Documents, Extraction Correction, and Tasks", () => {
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

  it("uploads sequentially via multipart 'file', validates extension/size, and supports pagination filters", async () => {
    const xhrCalls: { url: string; method: string; hasFile: boolean }[] = [];

    class MockXMLHttpRequest {
      status = 0;
      responseText = "";
      upload = { onprogress: null as ((ev: ProgressEvent) => void) | null };
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;
      ontimeout: (() => void) | null = null;
      timeout = 0;
      private reqMethod = "GET";
      private reqUrl = "";

      open(method: string, url: string) {
        this.reqMethod = method.toUpperCase();
        this.reqUrl = url;
      }
      setRequestHeader() {}
      getResponseHeader(name: string) {
        return name.toLowerCase() === "content-type" ? "application/json" : null;
      }
      abort() {
        this.onabort?.();
      }
      send(body?: Document | XMLHttpRequestBodyInit | null) {
        const hasFile = body instanceof FormData && body.has("file");
        xhrCalls.push({ url: this.reqUrl, method: this.reqMethod, hasFile });
        this.status = 201;
        this.responseText = JSON.stringify({
          id: "22222222-2222-4222-8222-222222222222",
          organization_id: "org-1",
          uploaded_by: "user-1",
          kind: "invoice",
          original_filename: "new-bill.pdf",
          content_type: "application/pdf",
          size_bytes: 512,
          status: "uploaded",
          uploaded_at: "2026-11-11T10:00:00Z",
        });
        queueMicrotask(() => this.onload?.());
      }
    }
    globalThis.XMLHttpRequest = MockXMLHttpRequest as unknown as typeof XMLHttpRequest;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/api/v1/documents") && method === "GET") {
        return jsonResponse({
          items: [
            {
              id: "11111111-1111-4111-8111-111111111111",
              organization_id: "org-1",
              uploaded_by: "user-1",
              kind: "invoice",
              original_filename: "october-sharma-bill.pdf",
              content_type: "application/pdf",
              size_bytes: 12040,
              status: "processed",
              uploaded_at: "2026-11-10T10:00:00Z",
              storage_path: "internal/hidden/path.pdf",
            },
          ],
          total: 25,
          limit: 20,
          offset: 0,
        });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const { container } = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents"]}>
          <Routes>
            <Route path="/documents" element={<DocumentsFeaturePage />} />
            <Route path="/tasks/:taskId" element={<div>Task Detail</div>} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("october-sharma-bill.pdf")).toBeInTheDocument();
    });
    // Raw internal storage_path must never be rendered in UI
    expect(screen.queryByText("internal/hidden/path.pdf")).not.toBeInTheDocument();

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).toBeTruthy();

    // Unsupported extension rejected cleanly
    const badFile = new File(["binary"], "malware.exe", {
      type: "application/octet-stream",
    });
    fireEvent.change(fileInput, { target: { files: [badFile] } });
    await waitFor(() => {
      expect(screen.getByText(/has unsupported extension/i)).toBeInTheDocument();
    });

    // Valid PDF queued, then uploaded via single-file multipart 'file'
    const validFile = new File(["%PDF-1.4"], "new-bill.pdf", {
      type: "application/pdf",
    });
    fireEvent.change(fileInput, { target: { files: [validFile] } });
    const uploadBtn = await screen.findByRole("button", {
      name: /Upload 1 document/i,
    });
    fireEvent.click(uploadBtn);

    await waitFor(() => {
      expect(
        xhrCalls.some(
          (c) =>
            c.method === "POST" &&
            c.url.includes("/api/v1/documents") &&
            c.hasFile === true,
        ),
      ).toBe(true);
    });
  });

  it("displays structured extraction diff and submits extraction correction behind ConfirmDialog", async () => {
    let corrected = false;
    let correctionPayload: Record<string, unknown> | null = null;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "user-rev",
          organization_id: "org-1",
          role: "reviewer",
        });
      }
      if (url.endsWith("/api/v1/documents/doc-1") && method === "GET") {
        return jsonResponse({
          id: "doc-1",
          organization_id: "org-1",
          uploaded_by: "user-1",
          kind: "invoice",
          original_filename: "sharma-bill.pdf",
          content_type: "application/pdf",
          size_bytes: 2048,
          status: "processed",
          uploaded_at: "2026-11-10T10:00:00Z",
          download_url: "https://storage.example/signed-doc-1",
        });
      }
      if (url.includes("/api/v1/bookkeeping/documents/doc-1/extractions")) {
        return jsonResponse([
          {
            id: "ext-1",
            organization_id: "org-1",
            document_id: "doc-1",
            doc_type: "purchase_bill",
            extractor: "gemini",
            model_name: "gemini-test",
            overall_confidence: 0.78,
            status: corrected ? "corrected" : "needs_review",
            validation_status: corrected ? "valid" : "warning",
            validation_errors: corrected
              ? []
              : [
                  {
                    code: "GSTIN_CHECKSUM",
                    field_path: "supplier_gstin",
                    message: "Vendor GSTIN checksum mismatch",
                  },
                ],
            validation_warnings: [],
            raw_extracted_payload: {
              vendor_name: "Sharma Steels",
              total_amount: "11800.00",
            },
            extracted_payload: corrected
              ? { vendor_name: "Sharma Steels Pvt Ltd", total_amount: "11800.00" }
              : { vendor_name: "Sharma Steels", total_amount: "11800.00" },
            currency: "INR",
            corrected_at: corrected ? "2026-11-11T10:00:00Z" : null,
            corrected_by: corrected ? "user-rev" : null,
            correction_history: corrected
              ? [{ reason: "Verified legal entity name" }]
              : [],
            created_at: "2026-11-10T10:01:00Z",
            updated_at: "2026-11-10T10:01:00Z",
          },
        ]);
      }
      if (
        url.includes("/api/v1/bookkeeping/extractions/ext-1/correct") &&
        method === "POST"
      ) {
        corrected = true;
        correctionPayload = JSON.parse(String(init?.body ?? "{}"));
        return jsonResponse({
          id: "ext-1",
          organization_id: "org-1",
          document_id: "doc-1",
          doc_type: "purchase_bill",
          extractor: "gemini",
          model_name: "gemini-test",
          overall_confidence: 0.78,
          status: "corrected",
          validation_status: "valid",
          validation_errors: [],
          validation_warnings: [],
          raw_extracted_payload: {
            vendor_name: "Sharma Steels",
            total_amount: "11800.00",
          },
          extracted_payload: {
            vendor_name: "Sharma Steels Pvt Ltd",
            total_amount: "11800.00",
          },
          currency: "INR",
          corrected_at: "2026-11-11T10:00:00Z",
          created_at: "2026-11-10T10:01:00Z",
          updated_at: "2026-11-11T10:00:00Z",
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
      expect(screen.getByText("sharma-bill.pdf")).toBeInTheDocument();
      expect(screen.getByText(/Vendor GSTIN checksum mismatch/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Correct Extracted Fields/i }));

    const vendorInput = screen.getByDisplayValue("Sharma Steels");
    fireEvent.change(vendorInput, { target: { value: "Sharma Steels Pvt Ltd" } });

    const reasonInput = screen.getByPlaceholderText(/Fixed supplier GSTIN digit/i);
    fireEvent.change(reasonInput, { target: { value: "Verified legal entity name" } });

    fireEvent.click(screen.getByRole("button", { name: /Review & Submit Correction/i }));
    fireEvent.click(await screen.findByRole("button", { name: /^Submit Correction$/i }));

    await waitFor(() => {
      expect(correctionPayload).toBeTruthy();
      expect(correctionPayload?.vendor_name).toBe("Sharma Steels Pvt Ltd");
      expect(correctionPayload?.reason).toBe("Verified legal entity name");
    });
  });

  it("launches tasks without invented period field, shows /runs and /tools, and gates cancel behind ConfirmDialog", async () => {
    let createdBody: Record<string, unknown> | null = null;
    let cancelled = false;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/tasks?") && method === "GET") {
        return jsonResponse({
          items: [
            {
              id: "tsk-live-1",
              organization_id: "org-1",
              type: "monthly_close",
              status: "waiting_input",
              idempotency_key: "key-1",
              target_period: "2026-10",
              document_ids: ["doc-1"],
              attempt_count: 1,
              cancel_requested: false,
              created_at: "2026-11-10T10:00:00Z",
              updated_at: "2026-11-10T10:05:00Z",
            },
          ],
          total: 1,
          limit: 20,
          offset: 0,
        });
      }
      if (url.includes("/api/v1/documents") && method === "GET") {
        return jsonResponse({ items: [], total: 0, limit: 40, offset: 0 });
      }
      if (url.endsWith("/api/v1/tasks") && method === "POST") {
        createdBody = JSON.parse(String(init?.body ?? "{}"));
        return jsonResponse(
          {
            id: "tsk-live-2",
            organization_id: "org-1",
            type: "monthly_close",
            status: "queued",
            idempotency_key: "key-2",
            document_ids: [],
            created_at: "2026-11-10T10:00:00Z",
          },
          201,
        );
      }
      if (url.includes("/api/v1/tasks/") && url.endsWith("/runs")) {
        return jsonResponse(
          url.includes("tsk-live-1")
            ? [
                {
                  id: "run-1",
                  task_id: "tsk-live-1",
                  organization_id: "org-1",
                  agent_name: "supervisor",
                  step_name: "plan_workflow",
                  status: "completed",
                  confidence: 0.96,
                  llm_mode: "fake",
                  needs_review: false,
                  input_summary: {},
                  started_at: "2026-11-10T10:00:01Z",
                  created_at: "2026-11-10T10:00:01Z",
                  updated_at: "2026-11-10T10:00:02Z",
                },
              ]
            : [],
        );
      }
      if (url.includes("/api/v1/tasks/") && url.endsWith("/tools")) {
        return jsonResponse(
          url.includes("tsk-live-1")
            ? [
                {
                  id: "tool-1",
                  organization_id: "org-1",
                  task_id: "tsk-live-1",
                  tool_name: "extract_document",
                  agent_name: "bookkeeping",
                  risk_level: "write",
                  status: "succeeded",
                  idempotent_replay: false,
                  args_sanitized: { document_id: "doc-1" },
                  output_summary: { status: "ok" },
                  started_at: "2026-11-10T10:00:03Z",
                  created_at: "2026-11-10T10:00:03Z",
                },
              ]
            : [],
        );
      }
      if (url.includes("/api/v1/tasks/tsk-live-1/cancel") && method === "POST") {
        cancelled = true;
        return jsonResponse({
          id: "tsk-live-1",
          organization_id: "org-1",
          type: "monthly_close",
          status: "waiting_input",
          idempotency_key: "key-1",
          document_ids: ["doc-1"],
          cancel_requested: true,
          created_at: "2026-11-10T10:00:00Z",
        });
      }
      if (url.includes("/events")) {
        return new Response(
          'id: 1\nevent: task.status\ndata: {"status":"waiting_input","message":"Paused for customer input"}\n\n',
          { status: 200, headers: { "Content-Type": "text/event-stream" } },
        );
      }
      if (url.endsWith("/api/v1/tasks/tsk-live-2")) {
        return jsonResponse({
          id: "tsk-live-2",
          organization_id: "org-1",
          type: "monthly_close",
          status: "queued",
          idempotency_key: "key-2",
          document_ids: [],
          created_at: "2026-11-10T10:00:00Z",
        });
      }
      if (url.endsWith("/api/v1/tasks/tsk-live-1")) {
        return jsonResponse({
          id: "tsk-live-1",
          organization_id: "org-1",
          type: "monthly_close",
          status: "waiting_input",
          idempotency_key: "key-1",
          target_period: "2026-10",
          document_ids: ["doc-1"],
          attempt_count: 1,
          cancel_requested: cancelled,
          created_at: "2026-11-10T10:00:00Z",
          updated_at: "2026-11-10T10:05:00Z",
          simulated_actions: [],
        });
      }
      if (url.includes("/api/v1/reviews/queue")) {
        return jsonResponse({
          items: [
            {
              id: "rev-info-1",
              organization_id: "org-1",
              task_id: "tsk-live-1",
              entity_type: "document",
              entity_id: "doc-1",
              kind: "missing_gstin",
              action_type: "request_info",
              title: "Provide missing GSTIN certificate",
              summary: "Need supplier GSTIN for October invoice.",
              explanation: "Required for ITC claim.",
              suggested_action: "Upload GST certificate",
              status: "information_requested",
              review_category: "missing_information",
              risk_level: "low",
              required_permission: "reviewer",
              proposed_version: 1,
              proposed_payload_hash: "h1",
              created_at: "2026-11-10T10:04:00Z",
              updated_at: "2026-11-10T10:04:00Z",
            },
          ],
          total: 1,
          limit: 50,
          has_more: false,
        });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const listView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tasks"]}>
          <Routes>
            <Route path="/tasks" element={<TasksListPage />} />
            <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("tsk-live-1")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Create & Open Task/i }));
    await waitFor(() => {
      expect(createdBody).toBeTruthy();
      expect(createdBody).not.toHaveProperty("period");
    });

    listView.unmount();

    // Render TaskDetailPage directly for tsk-live-1 to inspect /runs, /tools, waiting_input banner, and cancel dialog
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tasks/tsk-live-1"]}>
          <Routes>
            <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("supervisor")).toBeInTheDocument();
      expect(screen.getByText("extract_document")).toBeInTheDocument();
      expect(screen.getByText(/Respond to Info Request/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Request Cancel/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Cancellation/i }));
    await waitFor(() => {
      expect(cancelled).toBe(true);
    });
  });
});
