import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "../../app/providers";
import { setDevMockRole } from "../../lib/api";
import { AdminOperationsPage } from "../admin/AdminOperationsPage";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function authMeResponse(init?: RequestInit) {
  const headers = new Headers(init?.headers);
  const role =
    (headers.get("X-Dev-Role") as "client" | "reviewer" | "admin" | null) ?? "admin";
  return jsonResponse({
    user_id: `user-${role}`,
    organization_id: "org-1",
    role,
  });
}

describe("WP-6 Admin Operations & Agent Activity Visibility", () => {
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
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("blocks non-admin roles cleanly from Admin Operations", async () => {
    setDevMockRole("reviewer");
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      return jsonResponse({});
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
      expect(screen.getByText(/Admin Access Required/i)).toBeInTheDocument();
    });
  });

  it("renders live health, task orchestration trace, reviews, audit events, and honest missing-endpoint disclosure for admin", async () => {
    setDevMockRole("admin");
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/auth/me")) return authMeResponse(init);
      if (url.includes("/api/v1/health")) {
        return jsonResponse({ status: "ok", auth_mode: "dev", llm_mode: "fake" });
      }
      if (url.includes("/api/v1/tasks/tsk-adm-1/runs")) {
        return jsonResponse([
          {
            id: "run-a",
            task_id: "tsk-adm-1",
            organization_id: "org-1",
            agent_name: "bookkeeping",
            step_name: "extract_and_post",
            status: "completed",
            confidence: 0.92,
            llm_mode: "fake",
            needs_review: false,
            input_summary: {},
            started_at: "2026-11-12T10:00:00Z",
            created_at: "2026-11-12T10:00:00Z",
            updated_at: "2026-11-12T10:00:01Z",
          },
          {
            id: "run-v",
            task_id: "tsk-adm-1",
            organization_id: "org-1",
            agent_name: "verifier",
            step_name: "verify_outputs",
            status: "completed",
            confidence: 0.98,
            llm_mode: "fake",
            needs_review: false,
            input_summary: {},
            started_at: "2026-11-12T10:00:02Z",
            created_at: "2026-11-12T10:00:02Z",
            updated_at: "2026-11-12T10:00:03Z",
          },
        ]);
      }
      if (url.includes("/api/v1/tasks/tsk-adm-1/tools")) {
        return jsonResponse([
          {
            id: "tool-a",
            organization_id: "org-1",
            task_id: "tsk-adm-1",
            tool_name: "post_journal",
            agent_name: "bookkeeping",
            risk_level: "consequential",
            status: "succeeded",
            idempotent_replay: false,
            args_sanitized: {},
            started_at: "2026-11-12T10:00:01Z",
            created_at: "2026-11-12T10:00:01Z",
          },
        ]);
      }
      if (url.includes("/api/v1/tasks")) {
        return jsonResponse({
          items: [
            {
              id: "tsk-adm-1",
              organization_id: "org-1",
              type: "monthly_close",
              status: "completed",
              idempotency_key: "k-1",
              document_ids: [],
              attempt_count: 1,
              created_at: "2026-11-12T10:00:00Z",
            },
          ],
          total: 1,
          limit: 20,
          offset: 0,
        });
      }
      if (url.includes("/api/v1/reviews/queue")) {
        return jsonResponse({
          items: [
            {
              id: "rev-adm-1",
              organization_id: "org-1",
              task_id: "tsk-adm-1",
              entity_type: "journal_entry",
              entity_id: "jnl-1",
              kind: "journal_posting",
              action_type: "post_journal",
              title: "Post Close Entry",
              summary: "Monthly accrual",
              explanation: "Verified",
              suggested_action: "Approve",
              status: "approved",
              review_category: "journal_posting_approval",
              risk_level: "consequential",
              required_permission: "reviewer",
              proposed_version: 1,
              proposed_payload_hash: "h",
              created_at: "2026-11-12T10:00:00Z",
              updated_at: "2026-11-12T10:01:00Z",
            },
          ],
          total: 1,
          limit: 15,
          has_more: false,
        });
      }
      if (url.includes("/api/v1/bookkeeping/audit-events")) {
        return jsonResponse({
          items: [
            {
              id: "aud-1",
              organization_id: "org-1",
              entity_type: "journal_entry",
              entity_id: "11111111-1111-4111-8111-111111111111",
              event_type: "journal_posted",
              actor_role: "admin",
              created_at: "2026-11-12T10:02:00Z",
            },
          ],
          total: 1,
          limit: 25,
          offset: 0,
        });
      }
      if (url.includes("/api/v1/bookkeeping/reviews")) {
        return jsonResponse({ items: [], total: 0, limit: 15, offset: 0 });
      }
      return jsonResponse({});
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
      expect(screen.getByText(/API ok · auth=dev · llm=fake/i)).toBeInTheDocument();
      expect(screen.getByText("post_journal")).toBeInTheDocument();
      expect(screen.getByText("journal_posted")).toBeInTheDocument();
      expect(screen.getByText("Post Close Entry")).toBeInTheDocument();
      expect(
        screen.getByText(/Not Yet Exposed by Backend OpenAPI Contract/i),
      ).toBeInTheDocument();
    });
  });
});
