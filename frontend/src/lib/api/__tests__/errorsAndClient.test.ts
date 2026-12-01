import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  apiFetchJson,
  cancelTask,
  createIdempotencyKey,
  createTask,
  decideReview,
  listTasks,
  normalizePaginatedResponse,
  parseApiErrorEnvelope,
  registerAuthTokenProvider,
} from "../index";
import { resetMockStore } from "../../../mocks/mockAdapter";

describe("API error parsing & HTTP client", () => {
  beforeEach(() => {
    resetMockStore();
    registerAuthTokenProvider(() => null);
  });

  it("parses standard error envelopes { error: { code, message, details } } into ApiError", () => {
    const err = parseApiErrorEnvelope(
      422,
      JSON.stringify({
        error: {
          code: "INVALID_PERIOD",
          message: "Period must use YYYY-MM format.",
          details: { field: "period" },
        },
      }),
    );

    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(422);
    expect(err.code).toBe("INVALID_PERIOD");
    expect(err.message).toBe("Period must use YYYY-MM format.");
    expect(err.details).toEqual({ field: "period" });

    const fallback = parseApiErrorEnvelope(503, "Gateway unavailable");
    expect(fallback.code).toBe("SERVICE_UNAVAILABLE");
    expect(fallback.status).toBe(503);
  });

  it("attaches Bearer token header, pagination params, and normalizes array vs enveloped lists", async () => {
    registerAuthTokenProvider(() => "bearer-dev-jwt");
    let capturedUrl = "";
    let capturedAuth = "";

    const mockFetch: typeof fetch = async (input, init) => {
      capturedUrl = String(input);
      capturedAuth = new Headers(init?.headers).get("Authorization") ?? "";
      return new Response(
        JSON.stringify([
          {
            id: "tsk-1",
            client_id: "org-1",
            type: "monthly_close",
            status: "queued",
            document_ids: [],
            created_at: "2026-12-01T10:00:00Z",
          },
        ]),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const result = await listTasks(
      { limit: 200, offset: -5, status: "queued" },
      {
        useMocksOverride: false,
        baseUrlOverride: "http://localhost:8000",
        fetchFn: mockFetch,
      },
    );

    expect(capturedUrl).toBe(
      "http://localhost:8000/api/v1/tasks?limit=100&offset=0&status=queued",
    );
    expect(capturedAuth).toBe("Bearer bearer-dev-jwt");
    expect(result.items).toHaveLength(1);
    expect(result.limit).toBe(100);
    expect(result.offset).toBe(0);

    const normalized = normalizePaginatedResponse({
      items: ["a", "b"],
      total: 10,
      limit: 2,
      offset: 4,
    });
    expect(normalized).toEqual({
      items: ["a", "b"],
      total: 10,
      limit: 2,
      offset: 4,
    });
  });

  it("injects idempotency_key on task creation and parses JSON fetch errors", async () => {
    const spy = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: {
            code: "CONFLICT",
            message: "Duplicate request.",
            details: {},
          },
        }),
        { status: 409 },
      ),
    );

    await expect(
      apiFetchJson({
        path: "/api/v1/tasks",
        method: "POST",
        body: { idempotency_key: createIdempotencyKey("monthly_close") },
        baseUrlOverride: "http://localhost:8000",
        fetchFn: spy,
      }),
    ).rejects.toMatchObject({
      status: 409,
      code: "CONFLICT",
    });

    const key = createIdempotencyKey("monthly_close");
    const first = await createTask(
      {
        type: "monthly_close",
        document_ids: [],
        idempotency_key: key,
      },
      { useMocksOverride: true },
    );
    const second = await createTask(
      {
        type: "monthly_close",
        document_ids: [],
        idempotency_key: key,
      },
      { useMocksOverride: true },
    );
    expect(second.task_id).toBe(first.task_id);
  });

  it("mock adapter rejects cancelling completed tasks with 409 and resumes task after final review approval", async () => {
    await expect(
      cancelTask("tsk-2026-10-close", { useMocksOverride: true }),
    ).rejects.toMatchObject({ status: 409, code: "INVALID_STATE_TRANSITION" });

    await decideReview("rev-001", { status: "approved" }, { useMocksOverride: true });
    await decideReview(
      "rev-002",
      { status: "modified", decision: { account_code: "5900" } },
      { useMocksOverride: true },
    );

    const tasks = await listTasks({}, { useMocksOverride: true });
    const closeTask = tasks.items.find((t) => t.id === "tsk-2026-11-close");
    expect(closeTask?.status).toBe("completed");
  });
});
