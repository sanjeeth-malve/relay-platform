import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { setDevMockRole } from "../../lib/api";
import { RequestDetailPage } from "../requests/RequestDetailPage";
import { RequestsListPage } from "../requests/RequestsListPage";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("WP-3 Customer Information Request Workflow", () => {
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
    setDevMockRole("client");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    globalThis.XMLHttpRequest = OriginalXHR;
    vi.restoreAllMocks();
  });

  it("lists information_requested items, uploads required doc, submits respond-info, and locks duplicate submission", async () => {
    let submittedPayload: Record<string, unknown> | null = null;
    let responded = false;

    class MockXMLHttpRequest {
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
      send() {
        this.status = 201;
        this.responseText = JSON.stringify({
          id: "doc-uploaded-99",
          organization_id: "org-1",
          uploaded_by: "user-client",
          kind: "invoice",
          original_filename: "gstin-certificate.pdf",
          content_type: "application/pdf",
          size_bytes: 1024,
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

      if (url.includes("/api/v1/reviews/queue")) {
        return jsonResponse({
          items: [
            {
              id: "rev-info-100",
              organization_id: "org-1",
              task_id: "tsk-100",
              entity_type: "document",
              entity_id: "doc-1",
              kind: "missing_information",
              action_type: "request_info",
              title: "Confirm Supplier GSTIN & Upload Tax Invoice",
              summary: "OCR could not read the 15-character supplier GSTIN.",
              explanation: "Required for input tax credit verification.",
              suggested_action: "Provide GSTIN and upload clear invoice PDF",
              status: "information_requested",
              review_category: "missing_information",
              risk_level: "low",
              required_permission: "reviewer",
              proposed_version: 1,
              proposed_payload_hash: "hash-100",
              created_at: "2026-11-10T10:00:00Z",
              updated_at: "2026-11-10T10:00:00Z",
            },
          ],
          total: 1,
          limit: 20,
          has_more: false,
        });
      }
      if (url.includes("/api/v1/reviews/rev-info-100/detail")) {
        return jsonResponse({
          review: {
            id: "rev-info-100",
            organization_id: "org-1",
            task_id: "tsk-100",
            entity_type: "document",
            entity_id: "doc-1",
            kind: "missing_information",
            action_type: "request_info",
            title: "Confirm Supplier GSTIN & Upload Tax Invoice",
            summary: "OCR could not read the 15-character supplier GSTIN.",
            explanation: "Required for input tax credit verification.",
            suggested_action: "Provide GSTIN and upload clear invoice PDF",
            status: responded ? "pending" : "information_requested",
            review_category: "missing_information",
            risk_level: "low",
            required_permission: "reviewer",
            proposed_version: 1,
            proposed_payload_hash: "hash-100",
            created_at: "2026-11-10T10:00:00Z",
            updated_at: "2026-11-10T10:00:00Z",
          },
          evidence_bundle: {
            review_id: "rev-info-100",
            organization_id: "org-1",
            evidence: { invoice_no: "INV-998" },
            related_documents: [],
          },
          information_requests: [
            {
              id: "inforeq-1",
              review_item_id: "rev-info-100",
              organization_id: "org-1",
              requested_by: "user-rev",
              requested_by_role: "reviewer",
              question: "Please confirm the supplier GSTIN for INV-998.",
              explanation: "Bottom corner of scan was cropped.",
              required_document_kind: "invoice",
              required_fields: ["supplier_gstin"],
              responder_policy: "client_only",
              created_at: "2026-11-10T10:01:00Z",
              responded_at: responded ? "2026-11-11T10:05:00Z" : null,
              response_text: responded ? "GSTIN confirmed." : null,
            },
          ],
          proposal_versions: [],
        });
      }
      if (url.includes("/api/v1/documents") && method === "GET") {
        return jsonResponse({ items: [], total: 0, limit: 40, offset: 0 });
      }
      if (
        url.includes("/api/v1/reviews/rev-info-100/respond-info") &&
        method === "POST"
      ) {
        responded = true;
        submittedPayload = JSON.parse(String(init?.body ?? "{}"));
        return jsonResponse({
          id: "rev-info-100",
          organization_id: "org-1",
          task_id: "tsk-100",
          entity_type: "document",
          entity_id: "doc-1",
          kind: "missing_information",
          action_type: "request_info",
          title: "Confirm Supplier GSTIN & Upload Tax Invoice",
          summary: "OCR could not read the 15-character supplier GSTIN.",
          explanation: "Required for input tax credit verification.",
          suggested_action: "Provide GSTIN and upload clear invoice PDF",
          status: "pending",
          review_category: "missing_information",
          risk_level: "low",
          required_permission: "reviewer",
          proposed_version: 1,
          proposed_payload_hash: "hash-100",
          created_at: "2026-11-10T10:00:00Z",
          updated_at: "2026-11-11T10:05:00Z",
        });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const listRender = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/requests"]}>
          <Routes>
            <Route path="/requests" element={<RequestsListPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(
        screen.getByText("Confirm Supplier GSTIN & Upload Tax Invoice"),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: /^Approve$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Reject$/i })).not.toBeInTheDocument();
    listRender.unmount();

    const { container } = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/requests/rev-info-100"]}>
          <Routes>
            <Route path="/requests/:reviewId" element={<RequestDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(
        screen.getByText(/Please confirm the supplier GSTIN for INV-998/i),
      ).toBeInTheDocument();
    });
    // Never show reviewer controls to client role
    expect(screen.queryByRole("button", { name: /^Approve$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Reject$/i })).not.toBeInTheDocument();

    // Upload a supporting file
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const certFile = new File(["%PDF"], "gstin-certificate.pdf", {
      type: "application/pdf",
    });
    fireEvent.change(fileInput, { target: { files: [certFile] } });
    await waitFor(() => {
      expect(screen.getByText(/Attached "gstin-certificate.pdf"/i)).toBeInTheDocument();
    });

    // Fill response_text and requested field
    fireEvent.change(screen.getByLabelText(/Explanation \/ Clarification/i), {
      target: { value: "Confirmed GSTIN from supplier portal." },
    });
    fireEvent.change(screen.getByLabelText("supplier_gstin"), {
      target: { value: "27AABCS1234F1Z5" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Submit Information/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Submission/i }));

    await waitFor(() => {
      expect(submittedPayload).toEqual({
        response_text: "Confirmed GSTIN from supplier portal.",
        response_data: { supplier_gstin: "27AABCS1234F1Z5" },
        linked_document_ids: ["doc-uploaded-99"],
      });
      expect(screen.getByText(/Duplicate submissions are locked/i)).toBeInTheDocument();
    });

    // Response form is now locked and hidden
    expect(
      screen.queryByRole("button", { name: /Submit Information/i }),
    ).not.toBeInTheDocument();
  });

  it("blocks submission UI when request is expired or already closed", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/detail")) {
        return jsonResponse({
          review: {
            id: "rev-exp-1",
            organization_id: "org-1",
            task_id: "tsk-101",
            entity_type: "document",
            entity_id: "doc-2",
            kind: "missing_information",
            action_type: "request_info",
            title: "Expired Request",
            summary: "Window elapsed.",
            explanation: "Timed out.",
            suggested_action: "None",
            status: "expired",
            review_category: "missing_information",
            risk_level: "low",
            required_permission: "reviewer",
            proposed_version: 1,
            proposed_payload_hash: "h",
            created_at: "2026-11-01T10:00:00Z",
            updated_at: "2026-11-05T10:00:00Z",
          },
          evidence_bundle: { review_id: "rev-exp-1", organization_id: "org-1" },
          information_requests: [],
          proposal_versions: [],
        });
      }
      return jsonResponse({ items: [], total: 0, limit: 40, offset: 0 });
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/requests/rev-exp-1"]}>
          <Routes>
            <Route path="/requests/:reviewId" element={<RequestDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByText("Expired Request")).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Submit Information/i }),
    ).not.toBeInTheDocument();
  });
});
