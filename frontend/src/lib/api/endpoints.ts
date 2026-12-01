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
  CancelTaskResponse,
  CreateTaskRequest,
  CreateTaskResponse,
  DecideReviewRequest,
  DocumentDetailResponse,
  DocumentKind,
  DocumentResource,
  ListDocumentsQuery,
  ListReviewsQuery,
  ListTasksQuery,
  PaginatedResponse,
  ReviewItem,
  TaskRecord,
} from "../../types/api";
import { apiFetchJson, apiUploadMultipart } from "./client";
import { isMockModeEnabled } from "./config";
import {
  createIdempotencyKey,
  normalizePaginatedResponse,
  normalizePaginationParams,
} from "./errors";

export const DOCUMENT_UPLOAD_FIELD = "files";

export interface ApiCallOverrides {
  accessToken?: string | null;
  baseUrlOverride?: string;
  useMocksOverride?: boolean;
  fetchFn?: typeof fetch;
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
    accessToken: overrides.accessToken,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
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
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockUploadDocuments({ files, kind, onProgress });
  }

  const formData = new FormData();
  formData.append("kind", kind);
  for (const file of files) {
    formData.append(DOCUMENT_UPLOAD_FIELD, file, file.name);
  }

  const response = await apiUploadMultipart<
    | DocumentResource
    | DocumentResource[]
    | { items?: DocumentResource[]; documents?: DocumentResource[] }
  >({
    path: "/api/v1/documents",
    formData,
    accessToken: overrides.accessToken,
    baseUrlOverride: overrides.baseUrlOverride,
    onProgress,
    createXhr,
  });

  if (Array.isArray(response)) return response;
  if (response && "items" in response && Array.isArray(response.items)) {
    return response.items;
  }
  if (response && "documents" in response && Array.isArray(response.documents)) {
    return response.documents;
  }
  if (response && "id" in response) {
    return [response];
  }
  return [];
}

export async function listDocuments(
  query: ListDocumentsQuery = {},
  overrides: ApiCallOverrides = {},
): Promise<PaginatedResponse<DocumentResource>> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockListDocuments(query);
  }

  const pagination = normalizePaginationParams(query);
  const raw = await apiFetchJson<
    DocumentResource[] | Partial<PaginatedResponse<DocumentResource>>
  >({
    path: "/api/v1/documents",
    method: "GET",
    query: {
      limit: pagination.limit,
      offset: pagination.offset,
      kind: query.kind,
      status: query.status,
    },
    accessToken: overrides.accessToken,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });

  return normalizePaginatedResponse(raw, pagination);
}

export async function getDocument(
  documentId: string,
  overrides: ApiCallOverrides = {},
): Promise<DocumentDetailResponse> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockGetDocument(documentId);
  }
  return apiFetchJson<DocumentDetailResponse>({
    path: `/api/v1/documents/${encodeURIComponent(documentId)}`,
    method: "GET",
    accessToken: overrides.accessToken,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function createTask(
  input: Omit<CreateTaskRequest, "idempotency_key"> & {
    idempotency_key?: string;
  },
  overrides: ApiCallOverrides = {},
): Promise<CreateTaskResponse> {
  const payload: CreateTaskRequest = {
    ...input,
    idempotency_key: input.idempotency_key ?? createIdempotencyKey(input.type),
  };

  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockCreateTask(payload);
  }

  return apiFetchJson<CreateTaskResponse>({
    path: "/api/v1/tasks",
    method: "POST",
    body: payload,
    accessToken: overrides.accessToken,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function listTasks(
  query: ListTasksQuery = {},
  overrides: ApiCallOverrides = {},
): Promise<PaginatedResponse<TaskRecord>> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockListTasks(query);
  }

  const pagination = normalizePaginationParams(query);
  const raw = await apiFetchJson<TaskRecord[] | Partial<PaginatedResponse<TaskRecord>>>({
    path: "/api/v1/tasks",
    method: "GET",
    query: {
      limit: pagination.limit,
      offset: pagination.offset,
      type: query.type,
      status: query.status,
    },
    accessToken: overrides.accessToken,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });

  return normalizePaginatedResponse(raw, pagination);
}

export async function getTask(
  taskId: string,
  overrides: ApiCallOverrides = {},
): Promise<TaskRecord> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockGetTask(taskId);
  }
  return apiFetchJson<TaskRecord>({
    path: `/api/v1/tasks/${encodeURIComponent(taskId)}`,
    method: "GET",
    accessToken: overrides.accessToken,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function cancelTask(
  taskId: string,
  overrides: ApiCallOverrides = {},
): Promise<CancelTaskResponse> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return mockCancelTask(taskId);
  }
  return apiFetchJson<CancelTaskResponse>({
    path: `/api/v1/tasks/${encodeURIComponent(taskId)}/cancel`,
    method: "POST",
    accessToken: overrides.accessToken,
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
    },
    accessToken: overrides.accessToken,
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
    accessToken: overrides.accessToken,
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
  return apiFetchJson<ReviewItem>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/decide`,
    method: "POST",
    body: payload,
    accessToken: overrides.accessToken,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}
