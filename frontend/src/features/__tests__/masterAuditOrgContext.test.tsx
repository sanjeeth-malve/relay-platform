import { render, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import {
  setDevMockRole,
  uploadDocument,
  listDocuments,
  getDocument,
  createTask,
  listTasks,
  getTask,
  cancelTask,
  listTaskAgentRuns,
  listTaskToolExecutions,
  listReviews,
  getReview,
  decideReview,
  importBankCsvStatement,
} from "../../lib/api";
import { AdminOperationsPage } from "../admin/AdminOperationsPage";
import { BookkeepingWorkspacePage } from "../bookkeeping/BookkeepingWorkspacePage";
import { DocumentDetailPage } from "../documents/DocumentDetailPage";
import { RequestDetailPage } from "../requests/RequestDetailPage";
import { RequestsListPage } from "../requests/RequestsListPage";
import { TaskDetailPage } from "../tasks/TaskDetailPage";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Master Audit H7 & H8: selectedOrganizationId & ApiCallOverrides Forwarding", () => {
  const originalFetch = globalThis.fetch;
  const OriginalXHR = globalThis.XMLHttpRequest;

  beforeEach(() => {
    window.localStorage.clear();
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: Record<string, unknown>;
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_USE_MOCKS: "false",
      VITE_API_BASE_URL: "http://localhost:8000",
      DEV: true,
    };
  });

  afterEach(() => {
    window.localStorage.clear();
    globalThis.fetch = originalFetch;
    globalThis.XMLHttpRequest = OriginalXHR;
    vi.restoreAllMocks();
  });

  it("forwards explicit organizationId and skipUnauthorizedHandler across endpoints & CSV import", async () => {
    const captured: Array<{
      url: string;
      orgHeader: string | null;
    }> = [];

    const fakeFetch: typeof fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        const headers = new Headers(init?.headers);
        captured.push({ url, orgHeader: headers.get("X-Organization-Id") });
        if (url.includes("/runs") || url.includes("/tools")) {
          return jsonResponse([]);
        }
        if (
          url.endsWith("/api/v1/documents") ||
          url.endsWith("/api/v1/tasks") ||
          url.endsWith("/api/v1/reviews") ||
          url.includes("/api/v1/documents?") ||
          url.includes("/api/v1/tasks?") ||
          url.includes("/api/v1/reviews?")
        ) {
          return jsonResponse({
            items: [],
            total: 0,
            limit: 20,
            offset: 0,
            has_more: false,
          });
        }
        return jsonResponse({
          id: "res-1",
          status: "queued",
          kind: "invoice",
          created_at: "2026-12-01T00:00:00Z",
        });
      },
    ) as unknown as typeof fetch;

    const xhrHeaders: Array<Record<string, string>> = [];
    class MockXhr {
      status = 200;
      responseText = JSON.stringify({
        id: "up-1",
        status: "uploaded",
        kind: "invoice",
        created_at: "2026-12-01T00:00:00Z",
      });
      upload = { onprogress: null as null | ((e: ProgressEvent) => void) };
      onload: null | (() => void) = null;
      onerror: null | (() => void) = null;
      ontimeout: null | (() => void) = null;
      onabort: null | (() => void) = null;
      headers: Record<string, string> = {};
      open() {}
      setRequestHeader(k: string, v: string) {
        this.headers[k.toLowerCase()] = v;
      }
      send() {
        xhrHeaders.push({ ...this.headers });
        this.onload?.();
      }
    }
    globalThis.XMLHttpRequest = MockXhr as unknown as typeof XMLHttpRequest;

    const targetOrg = "org-explicit-override";
    const baseOpts = {
      organizationId: targetOrg,
      skipUnauthorizedHandler: true,
      fetchFn: fakeFetch,
      devRole: "reviewer" as const,
      includeDevRole: true,
    };

    await uploadDocument({
      file: new File(["pdf"], "a.pdf", { type: "application/pdf" }),
      kind: "invoice",
      ...baseOpts,
    });
    await listDocuments({}, baseOpts);
    await getDocument("doc-1", baseOpts);
    await createTask({ type: "monthly_close", message: "Close" }, baseOpts);
    await listTasks({}, baseOpts);
    await getTask("task-1", baseOpts);
    await cancelTask("task-1", baseOpts);
    await listTaskAgentRuns("task-1", baseOpts);
    await listTaskToolExecutions("task-1", baseOpts);
    await listReviews({}, baseOpts);
    await getReview("rev-1", baseOpts);
    await decideReview("rev-1", { status: "approved" }, baseOpts);

    await importBankCsvStatement(
      "bank-1",
      new File(["date,amount\n"], "stmt.csv", { type: "text/csv" }),
      undefined,
      baseOpts,
    );

    expect(captured.length).toBe(11);
    for (const entry of captured) {
      expect(entry.orgHeader).toBe(targetOrg);
    }
    expect(xhrHeaders).toHaveLength(2);
    for (const h of xhrHeaders) {
      expect(h["x-organization-id"]).toBe(targetOrg);
    }
  });

  it("uses selectedOrganizationId instead of user.organization_id across Reviewer & Admin pages", async () => {
    const selectedOrg = "22222222-2222-4222-8222-222222222299";
    setDevMockRole("reviewer");
    window.sessionStorage.setItem(`relay_selected_org:rev-user-1`, selectedOrg);

    const orgHeadersByPath: Record<string, string | null> = {};

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const headers = new Headers(init?.headers);
      const sentOrg = headers.get("X-Organization-Id");

      if (url.includes("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "rev-user-1",
          organization_id: null,
          role: "reviewer",
          authorized_organizations: [
            {
              id: "22222222-2222-4222-8222-222222222211",
              name: "Org One",
              state_code: "29",
              business_type: "pvt_ltd",
              filing_frequency: "monthly",
              is_active: true,
            },
            {
              id: selectedOrg,
              name: "Org Two Selected",
              state_code: "27",
              business_type: "pvt_ltd",
              filing_frequency: "monthly",
              is_active: true,
            },
          ],
        });
      }
      if (url.includes("/api/v1/profile/me")) {
        return jsonResponse({
          profile: {
            user_id: "rev-user-1",
            organization_id: null,
            role: "reviewer",
            display_name: "Reviewer",
            email: "rev@example.com",
            has_avatar: false,
          },
          preferences: { default_period: "2026-12" },
        });
      }
      if (url.includes("/api/v1/bookkeeping/periods")) {
        orgHeadersByPath.periods = sentOrg;
        return jsonResponse([]);
      }
      if (url.includes("/api/v1/bookkeeping/documents/doc-42/extractions")) {
        orgHeadersByPath.docExtractions = sentOrg;
        return jsonResponse([]);
      }
      if (url.includes("/api/v1/documents/doc-42")) {
        orgHeadersByPath.docDetail = sentOrg;
        return jsonResponse({
          id: "doc-42",
          organization_id: selectedOrg,
          kind: "invoice",
          status: "uploaded",
          original_filename: "inv.pdf",
          mime_type: "application/pdf",
          file_size_bytes: 120,
          created_at: "2026-12-01T00:00:00Z",
          updated_at: "2026-12-01T00:00:00Z",
        });
      }
      if (url.includes("/api/v1/documents")) {
        orgHeadersByPath.documentsList = sentOrg;
        return jsonResponse({
          items: [],
          total: 0,
          limit: 40,
          offset: 0,
          has_more: false,
        });
      }
      if (url.includes("/api/v1/reviews/rev-42/detail")) {
        orgHeadersByPath.reviewDetail = sentOrg;
        return jsonResponse({
          review: {
            id: "rev-42",
            organization_id: selectedOrg,
            task_id: "task-42",
            entity_type: "document",
            entity_id: "doc-42",
            kind: "missing_information",
            action_type: "request_missing_info",
            title: "Need clarity",
            summary: "Clarify GSTIN",
            explanation: "Clarify",
            suggested_action: "Respond",
            status: "information_requested",
            review_category: "missing_information",
            risk_level: "medium",
            required_permission: "reviewer",
            proposed_version: 1,
            proposed_payload_hash: "h1",
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-01T00:00:00Z",
          },
          evidence_bundle: { review_id: "rev-42", organization_id: selectedOrg },
          information_requests: [],
          proposal_versions: [],
        });
      }
      if (url.includes("/api/v1/reviews/queue")) {
        orgHeadersByPath.reviewsQueue = sentOrg;
        return jsonResponse({ items: [], total: 0, limit: 20, has_more: false });
      }
      if (url.includes("/api/v1/tasks/task-42/events")) {
        return new Response("", {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      if (url.includes("/api/v1/tasks/task-42/runs")) {
        orgHeadersByPath.taskRuns = sentOrg;
        return jsonResponse([]);
      }
      if (url.includes("/api/v1/tasks/task-42/tools")) {
        orgHeadersByPath.taskTools = sentOrg;
        return jsonResponse([]);
      }
      if (url.includes("/api/v1/tasks/task-42")) {
        orgHeadersByPath.taskDetail = sentOrg;
        return jsonResponse({
          id: "task-42",
          organization_id: selectedOrg,
          type: "monthly_close",
          status: "completed",
          created_by: "rev-user-1",
          idempotency_key: "k-42",
          created_at: "2026-12-01T00:00:00Z",
          updated_at: "2026-12-01T00:00:00Z",
        });
      }
      return jsonResponse({});
    }) as unknown as typeof fetch;

    const { unmount } = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/bookkeeping/periods"]}>
          <Routes>
            <Route path="/bookkeeping/:tab" element={<BookkeepingWorkspacePage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => expect(orgHeadersByPath.periods).toBe(selectedOrg));
    unmount();

    const rDoc = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents/doc-42"]}>
          <Routes>
            <Route path="/documents/:documentId" element={<DocumentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(orgHeadersByPath.docDetail).toBe(selectedOrg);
      expect(orgHeadersByPath.docExtractions).toBe(selectedOrg);
    });
    rDoc.unmount();

    const rReqList = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/requests"]}>
          <Routes>
            <Route path="/requests" element={<RequestsListPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => expect(orgHeadersByPath.reviewsQueue).toBe(selectedOrg));
    rReqList.unmount();

    const rReqDetail = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/requests/rev-42"]}>
          <Routes>
            <Route path="/requests/:reviewId" element={<RequestDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(orgHeadersByPath.documentsList).toBe(selectedOrg);
      expect(orgHeadersByPath.reviewDetail).toBe(selectedOrg);
    });
    rReqDetail.unmount();

    const rTask = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tasks/task-42"]}>
          <Routes>
            <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(orgHeadersByPath.taskDetail).toBe(selectedOrg);
      expect(orgHeadersByPath.taskRuns).toBe(selectedOrg);
      expect(orgHeadersByPath.taskTools).toBe(selectedOrg);
    });
    rTask.unmount();

    // AdminOperationsPage smoke check
    setDevMockRole("admin");
    window.sessionStorage.setItem(`relay_selected_org:admin-1`, selectedOrg);
    const adminPaths: Record<string, string | null> = {};
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const headers = new Headers(init?.headers);
      const sentOrg = headers.get("X-Organization-Id");
      if (url.includes("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "admin-1",
          organization_id: null,
          role: "admin",
          authorized_organizations: [
            {
              id: selectedOrg,
              name: "Org Two Selected",
              state_code: "27",
              business_type: "pvt_ltd",
              filing_frequency: "monthly",
              is_active: true,
            },
          ],
        });
      }
      if (url.includes("/api/v1/profile/me")) {
        return jsonResponse({
          profile: {
            user_id: "admin-1",
            organization_id: null,
            role: "admin",
            display_name: "Admin",
            email: "admin@example.com",
            has_avatar: false,
          },
          preferences: {},
        });
      }
      if (url.includes("/api/v1/tasks")) {
        adminPaths.tasks = sentOrg;
        return jsonResponse({
          items: [],
          total: 0,
          limit: 20,
          offset: 0,
          has_more: false,
        });
      }
      if (url.includes("/api/v1/reviews/queue")) {
        adminPaths.reviews = sentOrg;
        return jsonResponse({ items: [], total: 0, limit: 15, has_more: false });
      }
      if (url.includes("/api/v1/bookkeeping/")) {
        return jsonResponse({ items: [], total: 0, limit: 25, has_more: false });
      }
      return jsonResponse({ status: "ok" });
    }) as unknown as typeof fetch;

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/admin"]}>
          <Routes>
            <Route path="/admin" element={<AdminOperationsPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(adminPaths.tasks).toBe(selectedOrg);
      expect(adminPaths.reviews).toBe(selectedOrg);
    });
  });
});
