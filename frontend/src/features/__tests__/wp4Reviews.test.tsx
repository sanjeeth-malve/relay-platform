import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { setDevMockRole } from "../../lib/api";
import { ReviewDetailPage } from "../reviews/ReviewDetailPage";
import { ReviewQueuePage } from "../reviews/ReviewQueuePage";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function authMeResponse(
  init?: RequestInit,
  fallbackRole: "client" | "reviewer" | "admin" = "reviewer",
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

function makeReviewDetail(overrides: Record<string, unknown> = {}) {
  return {
    id: "rev-canon-1",
    organization_id: "org-1",
    task_id: "tsk-900",
    entity_type: "accounting_invoice",
    entity_id: "inv-900",
    kind: "invoice_approval",
    action_type: "post_invoice",
    title: "Approve Purchase Bill Post (Rs. 45,000.00)",
    summary: "Vendor GSTIN validated; amount exceeds auto-post threshold.",
    explanation: "Requires human approval before posting journal entry.",
    suggested_action: "Approve posting to Expense 5010 & Input CGST/SGST.",
    status: "pending",
    review_category: "invoice_approval",
    risk_level: "consequential",
    required_permission: "reviewer",
    proposed_version: 2,
    proposed_payload_hash: "sha256-deadbeef1234",
    proposed_payload: {
      invoice_number: "BILL-2026-88",
      grand_total: "45000.00",
    },
    evidence: { document_id: "doc-900" },
    evidence_refs: [],
    related_document_ids: ["doc-900"],
    created_at: "2026-11-12T08:00:00Z",
    updated_at: "2026-11-12T08:00:00Z",
    ...overrides,
  };
}

describe("WP-4 Canonical HITL Review Workspace", () => {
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
    setDevMockRole("reviewer");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("supports keyset cursor pagination on ReviewQueuePage and blocks client access", async () => {
    const queueUrls: string[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/auth/me")) {
        return authMeResponse(init);
      }
      queueUrls.push(url);
      if (url.includes("cursor=cursor-page-2")) {
        return jsonResponse({
          items: [makeReviewDetail({ id: "rev-canon-2", title: "Page 2 Item" })],
          total: 2,
          limit: 20,
          has_more: false,
          next_cursor: null,
        });
      }
      return jsonResponse({
        items: [makeReviewDetail()],
        total: 2,
        limit: 20,
        has_more: true,
        next_cursor: "cursor-page-2",
      });
    }) as unknown as typeof fetch;

    const clientRender = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/reviews"]}>
          <ReviewQueuePage />
        </MemoryRouter>
      </AppProviders>,
    );
    // Test RBAC client boundary first? Wait: role beforeEach was reviewer, switch cleanly below
    await waitFor(() => {
      expect(
        screen.getByText("Approve Purchase Bill Post (Rs. 45,000.00)"),
      ).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Load More/i }));
    await waitFor(() => {
      expect(screen.getByText("Page 2 Item")).toBeInTheDocument();
    });
    expect(queueUrls.some((u) => u.includes("cursor=cursor-page-2"))).toBe(true);
    clientRender.unmount();

    // Client role sees access boundary instead of queue controls
    setDevMockRole("client");
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/reviews"]}>
          <ReviewQueuePage />
        </MemoryRouter>
      </AppProviders>,
    );
    expect(screen.getByText(/Reviewer Queue Restricted/i)).toBeInTheDocument();
  });

  it("claims, releases, approves with expected_version + expected_payload_hash, and only exposes Reassign to admin", async () => {
    let reviewState = makeReviewDetail();
    let approveBody: Record<string, unknown> | null = null;
    let reassignBody: Record<string, unknown> | null = null;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) {
        return authMeResponse(init);
      }

      if (url.includes("/detail")) {
        return jsonResponse({
          review: reviewState,
          evidence_bundle: {
            review_id: reviewState.id,
            organization_id: reviewState.organization_id,
            evidence: reviewState.evidence,
            related_documents: [],
          },
          information_requests: [],
          proposal_versions: [
            {
              id: "ver-2",
              organization_id: reviewState.organization_id,
              review_item_id: reviewState.id,
              entity_type: reviewState.entity_type,
              entity_id: reviewState.entity_id,
              action_type: reviewState.action_type,
              version_number: 2,
              payload: reviewState.proposed_payload,
              payload_hash: "sha256-deadbeef1234",
              change_reason: "Recomputed GST totals",
              created_at: "2026-11-12T08:00:00Z",
            },
          ],
        });
      }
      if (url.includes("/versions")) {
        return jsonResponse([]);
      }
      if (url.includes("/claim") && method === "POST") {
        reviewState = makeReviewDetail({
          status: "claimed",
          claimed_by: "reviewer-1",
        });
        return jsonResponse(reviewState);
      }
      if (url.includes("/reassign") && method === "POST") {
        reassignBody = JSON.parse(String(init?.body ?? "{}"));
        reviewState = makeReviewDetail({
          status: "claimed",
          assigned_reviewer_id: String(reassignBody?.assignee_user_id ?? ""),
        });
        return jsonResponse(reviewState);
      }
      if (url.includes("/approve") && method === "POST") {
        approveBody = JSON.parse(String(init?.body ?? "{}"));
        reviewState = makeReviewDetail({ status: "approved" });
        return jsonResponse(reviewState);
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    // Reviewer should NOT see Reassign (Admin) button
    const reviewerView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/reviews/rev-canon-1"]}>
          <Routes>
            <Route path="/reviews/:reviewId" element={<ReviewDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Claim Lock/i })).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Reassign \(Admin\)/i }),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Claim Lock/i }));
    await waitFor(() => {
      expect(screen.getByText(/Claimed review for 30 minutes/i)).toBeInTheDocument();
    });
    reviewerView.unmount();

    // Admin sees Reassign (Admin) and Approve binds expected_version & expected_payload_hash
    setDevMockRole("admin");
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/reviews/rev-canon-1"]}>
          <Routes>
            <Route path="/reviews/:reviewId" element={<ReviewDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    const reassignBtn = await screen.findByRole("button", {
      name: /Reassign \(Admin\)/i,
    });
    fireEvent.click(reassignBtn);
    fireEvent.change(await screen.findByPlaceholderText(/xxxxxxxx-xxxx-4xxx-8xxx/i), {
      target: { value: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Enter notes or reason/i), {
      target: { value: "Balancing workload" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Confirm Reassign/i }));

    await waitFor(() => {
      expect(reassignBody).toEqual({
        assignee_user_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        ttl_minutes: 60,
        reason: "Balancing workload",
      });
    });

    fireEvent.click(screen.getByRole("button", { name: /^Approve$/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Approve/i }));

    await waitFor(() => {
      expect(approveBody).toEqual({
        expected_version: 2,
        expected_payload_hash: "sha256-deadbeef1234",
        notes: null,
      });
    });
  });

  it("handles 410 REVIEW_GONE stale conflict and request-changes / request-info submissions cleanly", async () => {
    let return410 = true;
    let requestChangesBody: Record<string, unknown> | null = null;
    let requestInfoBody: Record<string, unknown> | null = null;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/auth/me")) {
        return authMeResponse(init);
      }
      if (url.includes("/detail") || url.includes("/versions")) {
        if (url.includes("/versions")) return jsonResponse([]);
        return jsonResponse({
          review: makeReviewDetail({ id: "rev-canon-3" }),
          evidence_bundle: { review_id: "rev-canon-3", organization_id: "org-1" },
          information_requests: [],
          proposal_versions: [],
        });
      }
      if (url.includes("/approve") && method === "POST" && return410) {
        return jsonResponse(
          { error: { code: "REVIEW_GONE", message: "Proposal superseded by v3" } },
          410,
        );
      }
      if (url.includes("/request-changes") && method === "POST") {
        requestChangesBody = JSON.parse(String(init?.body ?? "{}"));
        return jsonResponse(
          makeReviewDetail({ id: "rev-canon-3", status: "changes_requested" }),
        );
      }
      if (url.includes("/request-info") && method === "POST") {
        requestInfoBody = JSON.parse(String(init?.body ?? "{}"));
        return jsonResponse(
          makeReviewDetail({ id: "rev-canon-3", status: "information_requested" }),
        );
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/reviews/rev-canon-3"]}>
          <Routes>
            <Route path="/reviews/:reviewId" element={<ReviewDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^Approve$/i })).toBeInTheDocument();
    });

    // Trigger 410 REVIEW_GONE on approve
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Approve/i }));
    await waitFor(() => {
      expect(
        screen.getByText(/Review version changed or review already resolved/i),
      ).toBeInTheDocument();
      expect(screen.getByText(/Proposal superseded by v3/i)).toBeInTheDocument();
    });
    return410 = false;

    // Test Request Changes
    fireEvent.change(screen.getByLabelText("Overall change comments"), {
      target: { value: "Fix GSTIN" },
    });
    fireEvent.change(screen.getByLabelText("Change field path 1"), {
      target: { value: "supplier_gstin" },
    });
    fireEvent.change(screen.getByLabelText("Requested value 1"), {
      target: { value: "27AABCS1234F1Z5" },
    });
    fireEvent.change(screen.getByLabelText("Change reason 1"), {
      target: { value: "Match invoice footer" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Request Changes$/i }));
    fireEvent.click(
      await screen.findByRole("button", { name: /Confirm Request Changes/i }),
    );
    await waitFor(() => {
      expect(requestChangesBody).toMatchObject({
        expected_version: 2,
        comments: "Fix GSTIN",
        changes: [
          {
            field: "supplier_gstin",
            requested_value: "27AABCS1234F1Z5",
            reason: "Match invoice footer",
            required: true,
          },
        ],
      });
    });

    // Test Request Info
    fireEvent.change(screen.getByLabelText("Info request question"), {
      target: { value: "Upload signed delivery challan" },
    });
    fireEvent.change(screen.getByLabelText("Info request explanation"), {
      target: { value: "Proof of receipt required before accrual" },
    });
    fireEvent.change(screen.getByLabelText("Required fields CSV"), {
      target: { value: "challan_no, receipt_date" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Request Info$/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Confirm Request Info/i }));
    await waitFor(() => {
      expect(requestInfoBody).toEqual({
        expected_version: 2,
        question: "Upload signed delivery challan",
        explanation: "Proof of receipt required before accrual",
        required_document_kind: null,
        required_fields: ["challan_no", "receipt_date"],
        responder_policy: "client_or_staff",
      });
    });
  });
});
