import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  DOCUMENT_UPLOAD_FIELD,
  apiFetchJson,
  cancelTask,
  createIdempotencyKey,
  createTask,
  decideReview,
  getDocument,
  listTasks,
  normalizePaginatedResponse,
  parseApiErrorEnvelope,
  registerAuthTokenProvider,
  setDevRole,
  uploadDocuments,
} from "../index";
import { resetMockStore } from "../../../mocks/mockAdapter";

function resetEnv(overrides: { VITE_USE_MOCKS?: string; DEV?: boolean } = {}) {
  (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: {
        VITE_API_BASE_URL?: string;
        VITE_USE_MOCKS?: string;
        DEV?: boolean;
      };
    }
  ).__RELAY_VITE_ENV__ = {
    VITE_API_BASE_URL: "http://localhost:8000",
    VITE_USE_MOCKS: overrides.VITE_USE_MOCKS ?? "false",
    DEV: overrides.DEV ?? false,
  };
}

describe("Canonical API error parsing, JSON, and multipart HTTP client", () => {
  beforeEach(() => {
    resetMockStore();
    registerAuthTokenProvider(() => null);
    setDevRole("client");
    resetEnv();
  });

  it("parses backend { error }, FastAPI detail string/array, 501 prod error, and HTTP fallbacks", () => {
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

    const pydanticArr = parseApiErrorEnvelope(
      422,
      JSON.stringify({
        detail: [{ msg: "Field required", loc: ["body", "file"] }],
      }),
    );
    expect(pydanticArr.code).toBe("VALIDATION_ERROR");
    expect(pydanticArr.message).toContain("Field required");

    const prodNotImpl = parseApiErrorEnvelope(
      501,
      JSON.stringify({
        error: {
          code: "NOT_IMPLEMENTED",
          message: "JWT verification is not implemented in Phase 0B.",
          details: {},
        },
      }),
    );
    expect(prodNotImpl.status).toBe(501);
    expect(prodNotImpl.code).toBe("NOT_IMPLEMENTED");

    const fallback = parseApiErrorEnvelope(503, "Gateway unavailable");
    expect(fallback.code).toBe("SERVICE_UNAVAILABLE");
    expect(fallback.status).toBe(503);
  });

  it("handles empty 204 responses, rejects non-JSON 200 responses, and surfaces timeouts/aborts", async () => {
    const noContentFetch: typeof fetch = async () => new Response(null, { status: 204 });
    const emptyRes = await apiFetchJson<null>({
      path: "/api/v1/health",
      baseUrlOverride: "http://localhost:8000",
      fetchFn: noContentFetch,
    });
    expect(emptyRes).toBeNull();

    const htmlFetch: typeof fetch = async () =>
      new Response("<html>error</html>", {
        status: 200,
        headers: { "Content-Type": "text/html" },
      });
    await expect(
      apiFetchJson({
        path: "/api/v1/health",
        baseUrlOverride: "http://localhost:8000",
        fetchFn: htmlFetch,
      }),
    ).rejects.toMatchObject({ code: "UNSUPPORTED_CONTENT_TYPE" });

    const abortController = new AbortController();
    abortController.abort();
    await expect(
      apiFetchJson({
        path: "/api/v1/health",
        signal: abortController.signal,
        baseUrlOverride: "http://localhost:8000",
      }),
    ).rejects.toMatchObject({ status: 0, code: "REQUEST_ABORTED" });

    const slowFetch: typeof fetch = (_input, init) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("Aborted", "AbortError"));
        });
      });

    await expect(
      apiFetchJson({
        path: "/api/v1/health",
        timeoutMs: 10,
        baseUrlOverride: "http://localhost:8000",
        fetchFn: slowFetch,
      }),
    ).rejects.toMatchObject({ status: 408, code: "REQUEST_TIMEOUT" });
  });

  it("attaches Bearer or X-Dev-Role header cleanly and normalizes paginated lists", async () => {
    registerAuthTokenProvider(() => "bearer-dev-jwt");
    let capturedUrl = "";
    let capturedAuth = "";
    let capturedDevRole: string | null = null;

    const mockFetch: typeof fetch = async (input, init) => {
      const headers = new Headers(init?.headers);
      capturedUrl = String(input);
      capturedAuth = headers.get("Authorization") ?? "";
      capturedDevRole = headers.get("X-Dev-Role");
      return new Response(
        JSON.stringify([
          {
            id: "tsk-1",
            organization_id: "org-1",
            type: "monthly_close",
            status: "queued",
            idempotency_key: "k-1",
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
    expect(capturedDevRole).toBeNull();
    expect(result.items).toHaveLength(1);
    expect(result.items[0].client_id).toBe("org-1");
    expect(result.items[0].task_id).toBe("tsk-1");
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

  it("uploads documents individually using OpenAPI `file` multipart field, normalizes DocumentOut, and supports X-Dev-Role", async () => {
    expect(DOCUMENT_UPLOAD_FIELD).toBe("file");
    resetEnv({ DEV: true, VITE_USE_MOCKS: "false" });
    setDevRole("reviewer");

    const recorded: Array<{
      url: string;
      headers: Record<string, string>;
      body: FormData;
    }> = [];
    const progressValues: number[] = [];

    const createXhr = () => {
      const xhr = {
        method: "",
        url: "",
        headers: {} as Record<string, string>,
        status: 201,
        responseText: "",
        upload: { onprogress: null as ((ev: ProgressEvent) => void) | null },
        onload: null as (() => void) | null,
        onerror: null as (() => void) | null,
        ontimeout: null as (() => void) | null,
        onabort: null as (() => void) | null,
        open(method: string, url: string) {
          xhr.method = method;
          xhr.url = url;
        },
        setRequestHeader(k: string, v: string) {
          xhr.headers[k.toLowerCase()] = v;
        },
        send(body: FormData) {
          const idx = recorded.length + 1;
          xhr.responseText = JSON.stringify({
            id: `doc-${idx}`,
            client_id: "22222222-2222-4222-8222-222222222222",
            kind: "invoice",
            storage_path: `relay_sanjeet/org/doc-${idx}/file${idx}.pdf`,
            status: "uploaded",
            original_filename: `inv-${idx}.pdf`,
            uploaded_at: "2026-12-03T12:00:00Z",
          });
          recorded.push({ url: xhr.url, headers: { ...xhr.headers }, body });
          xhr.upload.onprogress?.({
            lengthComputable: true,
            loaded: 50,
            total: 100,
          } as ProgressEvent);
          xhr.onload?.();
        },
      };
      return xhr as unknown as XMLHttpRequest;
    };

    const docs = await uploadDocuments({
      files: [
        new File(["a"], "inv-1.pdf", { type: "application/pdf" }),
        new File(["b"], "inv-2.pdf", { type: "application/pdf" }),
      ],
      kind: "invoice",
      useMocksOverride: false,
      baseUrlOverride: "http://localhost:8000",
      onProgress: (pct) => progressValues.push(pct),
      createXhr,
    });

    expect(recorded).toHaveLength(2);
    expect(recorded[0].headers["x-dev-role"]).toBe("reviewer");
    expect(recorded[0].headers["content-type"]).toBeUndefined();
    expect(recorded[0].body.get("kind")).toBe("invoice");
    expect(recorded[0].body.getAll("file")).toHaveLength(1);
    expect(docs[0].original_filename).toBe("inv-1.pdf");
    expect(docs[0].filename).toBe("inv-1.pdf");
    expect(docs[1].uploaded_at).toBe("2026-12-03T12:00:00Z");
    expect(progressValues).toEqual([25, 50, 75, 100]);

    const detailFetch: typeof fetch = async () =>
      new Response(
        JSON.stringify({
          id: "doc-1",
          client_id: "22222222-2222-4222-8222-222222222222",
          kind: "invoice",
          storage_path: "relay_sanjeet/org/doc-1/inv-1.pdf",
          status: "processed",
          original_filename: "inv-1.pdf",
          download_url: "https://storage.local/signed",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );

    const detail = await getDocument("doc-1", {
      useMocksOverride: false,
      baseUrlOverride: "http://localhost:8000",
      fetchFn: detailFetch,
    });
    expect(detail.download_url).toBe("https://storage.local/signed");
    expect(detail.signed_url).toBe("https://storage.local/signed");
  });

  it("sends OpenAPI-compliant createTask and decideReview payloads and maps response IDs", async () => {
    const requests: Array<{ path: string; body: unknown }> = [];
    const mockFetch: typeof fetch = async (input, init) => {
      const url = String(input);
      const parsedBody = init?.body ? JSON.parse(String(init.body)) : null;
      requests.push({ path: url, body: parsedBody });

      if (url.endsWith("/api/v1/tasks")) {
        return new Response(
          JSON.stringify({
            id: "11111111-2222-4333-8444-555555555555",
            organization_id: "22222222-2222-4222-8222-222222222222",
            type: "monthly_close",
            status: "queued",
            idempotency_key: parsedBody.idempotency_key,
            document_ids: [],
            created_at: "2026-12-03T12:00:00Z",
          }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      }

      return new Response(
        JSON.stringify({
          id: "rev-1",
          task_id: "11111111-2222-4333-8444-555555555555",
          kind: "low_confidence_invoice",
          summary: "Check",
          evidence: {},
          suggested_action: "Approve",
          status: "modified",
          decision: parsedBody.decision,
          decided_by: "11111111-1111-4111-8111-111111111112",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const created = await createTask(
      {
        type: "monthly_close",
        period: "2026-11",
        message: "Close books",
        document_ids: [],
        idempotency_key: "idem-close-1",
      },
      {
        useMocksOverride: false,
        baseUrlOverride: "http://localhost:8000",
        fetchFn: mockFetch,
      },
    );

    expect(created.id).toBe("11111111-2222-4333-8444-555555555555");
    expect(created.task_id).toBe("11111111-2222-4333-8444-555555555555");
    expect(requests[0].body).toEqual({
      type: "monthly_close",
      document_ids: [],
      idempotency_key: "idem-close-1",
      message: "Close books [period 2026-11]",
    });

    await decideReview(
      "rev-1",
      {
        status: "modified",
        notes: "Verified vendor GSTIN",
        decision: { account_code: "5210" },
      },
      {
        useMocksOverride: false,
        baseUrlOverride: "http://localhost:8000",
        fetchFn: mockFetch,
      },
    );

    expect(requests[1].body).toEqual({
      status: "modified",
      decision: { account_code: "5210", notes: "Verified vendor GSTIN" },
    });
  });

  it("rejects cancelling completed mock tasks with 409 and handles real JSON 409 envelopes", async () => {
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

    await expect(
      cancelTask("tsk-2026-10-close", { useMocksOverride: true }),
    ).rejects.toMatchObject({ status: 409, code: "INVALID_STATE_TRANSITION" });
  });
});
