import {
  mockAuthMe,
  mockCancelTask,
  mockCreateTask,
  mockDecideReview,
  mockGetDocument,
  mockGetReview,
  mockGetTask,
  mockListDocuments,
  mockListReviews,
  mockListTasks,
  mockUploadDocuments,
} from "../../mocks/mockAdapter";
import type {
  AuthMeResponse,
  BusinessProfileUpdateOut,
  BusinessProfileUpdateRequest,
  CancelTaskResponse,
  CreateTaskRequest,
  CreateTaskResponse,
  DecideReviewRequest,
  DocumentDetailResponse,
  DocumentKind,
  DocumentOut,
  DocumentResource,
  HealthResponse,
  ListDocumentsQuery,
  ListReviewsQuery,
  ListTasksQuery,
  PaginatedResponse,
  ReviewDecisionWireRequest,
  ReviewItem,
  TaskAgentRunOut,
  TaskCreateWireRequest,
  TaskDetailOut,
  TaskOut,
  TaskRecord,
  TaskToolExecutionOut,
  UserRole,
} from "../../types/api";
import { isAuthServiceConfigured } from "../../utils/authSession";
import { apiFetchJson, apiUploadMultipart } from "./client";
import {
  isBackendApiConfigured,
  isDevAuthModeEnabled,
  isMockModeEnabled,
} from "./config";
import {
  ApiError,
  createIdempotencyKey,
  normalizePaginatedResponse,
  normalizePaginationParams,
} from "./errors";

/**
 * Matches backend OpenAPI `Body_upload_document_api_v1_documents_post` (`file: UploadFile = File(...)`).
 */
export const DOCUMENT_UPLOAD_FIELD = "file";

export interface ApiCallOverrides {
  accessToken?: string | null;
  organizationId?: string | null;
  skipUnauthorizedHandler?: boolean;
  devRole?: UserRole | null;
  includeDevRole?: boolean;
  baseUrlOverride?: string;
  useMocksOverride?: boolean;
  signal?: AbortSignal;
  timeoutMs?: number;
  fetchFn?: typeof fetch;
}

export interface DocumentsServiceAvailability {
  available: boolean;
  apiConfigured: boolean;
  authConfigured: boolean;
  reasonCode: "ready" | "api_not_configured" | "auth_not_configured";
  message: string;
}

/**
 * Honest document-service readiness check used by both prototype and feature views.
 * Never fabricates a session when backend URL or dev/JWT auth is absent.
 */
export function getDocumentsServiceAvailability({
  baseUrlOverride,
  authConfiguredOverride,
  accessToken,
  useMocksOverride,
  devAuthOverride,
}: {
  baseUrlOverride?: string;
  authConfiguredOverride?: boolean;
  accessToken?: string | null;
  useMocksOverride?: boolean;
  devAuthOverride?: boolean;
} = {}): DocumentsServiceAvailability {
  if (isMockModeEnabled(useMocksOverride)) {
    return {
      available: true,
      apiConfigured: true,
      authConfigured: true,
      reasonCode: "ready",
      message: "Document service running in mock mode.",
    };
  }

  const apiConfigured = isBackendApiConfigured(baseUrlOverride);
  const authConfigured =
    authConfiguredOverride ??
    (isAuthServiceConfigured() ||
      Boolean(accessToken) ||
      isDevAuthModeEnabled(devAuthOverride));

  if (!apiConfigured) {
    return {
      available: false,
      apiConfigured: false,
      authConfigured,
      reasonCode: "api_not_configured",
      message:
        "Document upload API is not configured yet (set VITE_API_BASE_URL before calling POST /api/v1/documents).",
    };
  }

  if (!authConfigured) {
    return {
      available: false,
      apiConfigured: true,
      authConfigured: false,
      reasonCode: "auth_not_configured",
      message:
        "Authentication is not connected yet. Sign in or enable local AUTH_MODE=dev before uploading documents.",
    };
  }

  return {
    available: true,
    apiConfigured: true,
    authConfigured: true,
    reasonCode: "ready",
    message: "Document upload API configured.",
  };
}

export function normalizeDocumentOut(
  raw: DocumentOut | DocumentResource,
): DocumentResource {
  const legacy = raw as DocumentResource;
  const filename = raw.original_filename ?? legacy.filename ?? undefined;
  const createdAt = raw.uploaded_at ?? legacy.created_at ?? undefined;
  return {
    ...raw,
    original_filename: raw.original_filename ?? filename ?? null,
    filename,
    uploaded_at: raw.uploaded_at ?? createdAt ?? null,
    created_at: createdAt,
  };
}

export function normalizeDocumentDetailOut(
  raw: DocumentOut | DocumentDetailResponse,
): DocumentDetailResponse {
  const normalized = normalizeDocumentOut(raw);
  const legacy = raw as DocumentDetailResponse;
  const downloadUrl = raw.download_url ?? legacy.signed_url ?? undefined;
  return {
    ...normalized,
    download_url: raw.download_url ?? downloadUrl ?? null,
    signed_url: downloadUrl,
  };
}

export function normalizeTaskOut(raw: TaskOut | TaskDetailOut | TaskRecord): TaskRecord {
  const detail = raw as Partial<TaskDetailOut> & Partial<TaskRecord>;
  const summaryFromOutput =
    detail.summary_output && typeof detail.summary_output.summary === "string"
      ? detail.summary_output.summary
      : null;

  return {
    id: raw.id,
    task_id: detail.task_id ?? raw.id,
    organization_id: raw.organization_id,
    client_id: detail.client_id ?? raw.organization_id,
    type: raw.type,
    status: raw.status,
    message: raw.message ?? null,
    idempotency_key: raw.idempotency_key,
    target_period: detail.target_period ?? detail.period ?? null,
    period: detail.period ?? detail.target_period ?? null,
    document_ids: Array.isArray(raw.document_ids) ? raw.document_ids : [],
    summary: detail.summary ?? summaryFromOutput ?? raw.message ?? null,
    plan: detail.plan ?? null,
    summary_output: detail.summary_output ?? null,
    output: detail.output ?? detail.summary_output ?? null,
    error_code: detail.error_code ?? null,
    error_message: detail.error_message ?? null,
    attempt_count: detail.attempt_count ?? 0,
    cancel_requested: detail.cancel_requested ?? false,
    created_at: raw.created_at,
    updated_at: raw.updated_at ?? null,
    simulated_actions: Array.isArray(detail.simulated_actions)
      ? (detail.simulated_actions as TaskRecord["simulated_actions"])
      : undefined,
  };
}

export async function getHealth(
  overrides: ApiCallOverrides = {},
): Promise<HealthResponse> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return { status: "ok", auth_mode: "dev", llm_mode: "fake" };
  }
  return apiFetchJson<HealthResponse>({
    path: "/api/v1/health",
    method: "GET",
    accessToken: null,
    organizationId: null,
    skipUnauthorizedHandler: true,
    devRole: null,
    includeDevRole: false,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function getAuthMe(
  overrides: ApiCallOverrides = {},
): Promise<AuthMeResponse> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockAuthMe();
  }
  return apiFetchJson<AuthMeResponse>({
    path: "/api/v1/auth/me",
    method: "GET",
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId ?? null,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler ?? true,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function updateBusinessProfile(
  payload: BusinessProfileUpdateRequest,
  overrides: ApiCallOverrides = {},
): Promise<BusinessProfileUpdateOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    throw new ApiError({
      status: 503,
      code: "MOCK_MODE_READ_ONLY",
      message:
        "Switch out of mock mode with a live backend connection to rename a provisioned business.",
    });
  }
  return apiFetchJson<BusinessProfileUpdateOut>({
    path: "/api/v1/auth/business-profile",
    method: "PATCH",
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler ?? true,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export interface UploadDocumentInput extends ApiCallOverrides {
  file: File;
  kind: DocumentKind;
  onProgress?: (percent: number) => void;
  createXhr?: () => XMLHttpRequest;
}

export async function uploadDocument({
  file,
  kind,
  onProgress,
  createXhr,
  ...overrides
}: UploadDocumentInput): Promise<DocumentResource> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const [created] = await mockUploadDocuments({ files: [file], kind, onProgress });
    return normalizeDocumentOut(created);
  }

  const formData = new FormData();
  formData.append("kind", kind);
  formData.append(DOCUMENT_UPLOAD_FIELD, file, file.name);

  const response = await apiUploadMultipart<DocumentOut>({
    path: "/api/v1/documents",
    formData,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    onProgress,
    createXhr,
  });

  return normalizeDocumentOut(response);
}

export interface UploadDocumentsInput extends ApiCallOverrides {
  files: readonly File[];
  kind: DocumentKind;
  onProgress?: (percent: number) => void;
  createXhr?: () => XMLHttpRequest;
}

export async function uploadDocuments({
  files,
  kind,
  onProgress,
  createXhr,
  ...overrides
}: UploadDocumentsInput): Promise<DocumentResource[]> {
  if (files.length === 0) {
    throw new ApiError({
      status: 400,
      code: "NO_FILES_SELECTED",
      message: "Select at least one document file before uploading.",
    });
  }

  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const rows = await mockUploadDocuments({ files, kind, onProgress });
    return rows.map(normalizeDocumentOut);
  }

  // OpenAPI POST /api/v1/documents accepts one file per multipart request (`file` + `kind`).
  const uploaded: DocumentResource[] = [];
  for (let idx = 0; idx < files.length; idx += 1) {
    const file = files[idx];
    const doc = await uploadDocument({
      file,
      kind,
      createXhr,
      onProgress:
        typeof onProgress === "function"
          ? (filePct) => {
              const aggregate = Math.round(((idx + filePct / 100) / files.length) * 100);
              onProgress(Math.min(100, Math.max(0, aggregate)));
            }
          : undefined,
      ...overrides,
    });
    uploaded.push(doc);
  }

  return uploaded;
}

export async function listDocuments(
  query: ListDocumentsQuery = {},
  overrides: ApiCallOverrides = {},
): Promise<PaginatedResponse<DocumentResource>> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockListDocuments(query);
  }

  const pagination = normalizePaginationParams(query);
  const raw = await apiFetchJson<DocumentOut[] | Partial<PaginatedResponse<DocumentOut>>>(
    {
      path: "/api/v1/documents",
      method: "GET",
      query: {
        limit: pagination.limit,
        offset: pagination.offset,
        kind: query.kind,
        status: query.status,
      },
      signal: overrides.signal,
      timeoutMs: overrides.timeoutMs,
      accessToken: overrides.accessToken,
      organizationId: overrides.organizationId,
      skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
      devRole: overrides.devRole,
      includeDevRole: overrides.includeDevRole,
      baseUrlOverride: overrides.baseUrlOverride,
      fetchFn: overrides.fetchFn,
    },
  );

  const normalized = normalizePaginatedResponse(raw, pagination);
  return {
    ...normalized,
    items: normalized.items.map(normalizeDocumentOut),
  };
}

export async function getDocument(
  documentId: string,
  overrides: ApiCallOverrides = {},
): Promise<DocumentDetailResponse> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return normalizeDocumentDetailOut(await mockGetDocument(documentId));
  }
  const raw = await apiFetchJson<DocumentOut>({
    path: `/api/v1/documents/${encodeURIComponent(documentId)}`,
    method: "GET",
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
  return normalizeDocumentDetailOut(raw);
}

export const getDocumentDetail = getDocument;

export async function createTask(
  input: Omit<CreateTaskRequest, "idempotency_key"> & {
    idempotency_key?: string;
  },
  overrides: ApiCallOverrides = {},
): Promise<CreateTaskResponse> {
  const idempotencyKey = input.idempotency_key ?? createIdempotencyKey(input.type);

  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockCreateTask({
      ...input,
      idempotency_key: idempotencyKey,
    });
  }

  const periodSuffix =
    input.period && !(input.message ?? "").includes(input.period)
      ? ` [period ${input.period}]`
      : "";
  const wireBody: TaskCreateWireRequest = {
    type: input.type,
    document_ids: input.document_ids ?? [],
    idempotency_key: idempotencyKey,
    message: input.message
      ? `${input.message}${periodSuffix}`
      : input.period
        ? `Run ${input.type} for period ${input.period}`
        : null,
  };

  const created = await apiFetchJson<TaskOut>({
    path: "/api/v1/tasks",
    method: "POST",
    body: wireBody,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });

  return {
    ...created,
    task_id: created.id,
  };
}

export async function listTasks(
  query: ListTasksQuery = {},
  overrides: ApiCallOverrides = {},
): Promise<PaginatedResponse<TaskRecord>> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockListTasks(query);
  }

  const pagination = normalizePaginationParams(query);
  const raw = await apiFetchJson<TaskOut[] | Partial<PaginatedResponse<TaskOut>>>({
    path: "/api/v1/tasks",
    method: "GET",
    query: {
      limit: pagination.limit,
      offset: pagination.offset,
      type: query.type,
      status: query.status,
      organization_id: query.organization_id,
    },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });

  const normalized = normalizePaginatedResponse(raw, pagination);
  return {
    ...normalized,
    items: normalized.items.map(normalizeTaskOut),
  };
}

export async function getTask(
  taskId: string,
  overrides: ApiCallOverrides = {},
): Promise<TaskRecord> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockGetTask(taskId);
  }
  const raw = await apiFetchJson<TaskDetailOut>({
    path: `/api/v1/tasks/${encodeURIComponent(taskId)}`,
    method: "GET",
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
  return normalizeTaskOut(raw);
}

export async function cancelTask(
  taskId: string,
  overrides: ApiCallOverrides = {},
): Promise<CancelTaskResponse> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockCancelTask(taskId);
  }
  const raw = await apiFetchJson<TaskOut>({
    path: `/api/v1/tasks/${encodeURIComponent(taskId)}/cancel`,
    method: "POST",
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
  return {
    ...raw,
    task_id: raw.id,
    cancelled_at: raw.updated_at ?? undefined,
  };
}

export async function listTaskAgentRuns(
  taskId: string,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<TaskAgentRunOut[]> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return [];
  }
  return apiFetchJson<TaskAgentRunOut[]>({
    path: `/api/v1/tasks/${encodeURIComponent(taskId)}/runs`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function listTaskToolExecutions(
  taskId: string,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<TaskToolExecutionOut[]> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return [];
  }
  return apiFetchJson<TaskToolExecutionOut[]>({
    path: `/api/v1/tasks/${encodeURIComponent(taskId)}/tools`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function listReviews(
  query: ListReviewsQuery = {},
  overrides: ApiCallOverrides = {},
): Promise<PaginatedResponse<ReviewItem>> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockListReviews(query);
  }

  const pagination = normalizePaginationParams(query);
  const raw = await apiFetchJson<ReviewItem[] | Partial<PaginatedResponse<ReviewItem>>>({
    path: "/api/v1/reviews",
    method: "GET",
    query: {
      limit: pagination.limit,
      offset: pagination.offset,
      status: query.status,
      task_id: query.task_id,
      organization_id: query.organization_id,
    },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });

  return normalizePaginatedResponse(raw, pagination);
}

export async function getReview(
  reviewId: string,
  overrides: ApiCallOverrides = {},
): Promise<ReviewItem> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockGetReview(reviewId);
  }
  return apiFetchJson<ReviewItem>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}`,
    method: "GET",
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function decideReview(
  reviewId: string,
  payload: DecideReviewRequest,
  overrides: ApiCallOverrides = {},
): Promise<ReviewItem> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockDecideReview(reviewId, payload);
  }

  const mergedDecision =
    payload.notes || payload.decision
      ? {
          ...(payload.decision ?? {}),
          ...(payload.notes ? { notes: payload.notes } : {}),
        }
      : undefined;

  const wireBody: ReviewDecisionWireRequest = {
    status: payload.status,
    decision: mergedDecision,
  };

  return apiFetchJson<ReviewItem>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/decide`,
    method: "POST",
    body: wireBody,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}
