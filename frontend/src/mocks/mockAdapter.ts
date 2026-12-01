import { getDevMockRole } from "../lib/api/config";
import { ApiError, normalizePaginationParams } from "../lib/api/errors";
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
} from "../types/api";
import {
  INITIAL_MOCK_DOCUMENTS,
  INITIAL_MOCK_REVIEWS,
  INITIAL_MOCK_TASKS,
  MOCK_CLIENT_BUSINESS,
  MOCK_CLIENT_ID,
  MOCK_CLIENT_USER_ID,
  MOCK_REVIEWER_USER_ID,
} from "./fixtures";

interface MockStore {
  documents: DocumentResource[];
  tasks: TaskRecord[];
  reviews: ReviewItem[];
  idempotencyMap: Map<string, TaskRecord>;
}

function cloneInitialStore(): MockStore {
  return {
    documents: INITIAL_MOCK_DOCUMENTS.map((d) => ({ ...d })),
    tasks: INITIAL_MOCK_TASKS.map((t) => ({
      ...t,
      document_ids: [...t.document_ids],
      simulated_actions: t.simulated_actions
        ? t.simulated_actions.map((a) => ({ ...a }))
        : undefined,
    })),
    reviews: INITIAL_MOCK_REVIEWS.map((r) => ({ ...r })),
    idempotencyMap: new Map(),
  };
}

let store: MockStore = cloneInitialStore();

export function resetMockStore(): void {
  store = cloneInitialStore();
}

function paginate<T>(
  items: readonly T[],
  limit?: number,
  offset?: number,
): PaginatedResponse<T> {
  const normalized = normalizePaginationParams({ limit, offset });
  const sliced = items.slice(normalized.offset, normalized.offset + normalized.limit);
  return {
    items: sliced,
    total: items.length,
    limit: normalized.limit,
    offset: normalized.offset,
  };
}

export async function mockAuthMe(): Promise<AuthMeResponse> {
  const role = getDevMockRole();
  return {
    user_id:
      role === "reviewer" || role === "admin"
        ? MOCK_REVIEWER_USER_ID
        : MOCK_CLIENT_USER_ID,
    organization_id: MOCK_CLIENT_ID,
    role,
    client: MOCK_CLIENT_BUSINESS,
    display_name:
      role === "reviewer" || role === "admin"
        ? "Ananya Rao (Firm Reviewer)"
        : "Rohan Mehta (Business Owner)",
    email:
      role === "reviewer" || role === "admin"
        ? "reviewer@relay.in"
        : "owner@aaravindustrial.in",
  };
}

export async function mockUploadDocuments({
  files,
  kind,
  onProgress,
}: {
  files: readonly File[];
  kind: DocumentKind;
  onProgress?: (percent: number) => void;
}): Promise<DocumentResource[]> {
  if (files.length === 0) {
    throw new ApiError({
      status: 400,
      code: "NO_FILES_SELECTED",
      message: "Select at least one file before uploading.",
    });
  }

  onProgress?.(45);
  await new Promise((r) => setTimeout(r, 40));
  onProgress?.(100);

  const created: DocumentResource[] = files.map((file, idx) => {
    const docId = `doc-mock-${Date.now().toString(36)}-${idx + 1}`;
    const record: DocumentResource = {
      id: docId,
      client_id: MOCK_CLIENT_ID,
      kind,
      storage_path: `${MOCK_CLIENT_ID}/2026-11/${file.name}`,
      status: "uploaded",
      filename: file.name,
      content_type: file.type || "application/octet-stream",
      size_bytes: file.size,
      created_at: new Date().toISOString(),
    };
    return record;
  });

  store.documents = [...created, ...store.documents];
  return created;
}

export async function mockListDocuments(
  query: ListDocumentsQuery = {},
): Promise<PaginatedResponse<DocumentResource>> {
  const filtered = store.documents.filter((doc) => {
    if (query.kind && doc.kind !== query.kind) return false;
    if (query.status && doc.status !== query.status) return false;
    return true;
  });
  return paginate(filtered, query.limit, query.offset);
}

export async function mockGetDocument(
  documentId: string,
): Promise<DocumentDetailResponse> {
  const found = store.documents.find((doc) => doc.id === documentId);
  if (!found) {
    throw new ApiError({
      status: 404,
      code: "RESOURCE_NOT_FOUND",
      message: `Document ${documentId} was not found.`,
    });
  }
  return {
    ...found,
    signed_url: `https://mock-storage.relay.local/${found.storage_path}`,
  };
}

export async function mockCreateTask(
  input: CreateTaskRequest,
): Promise<CreateTaskResponse> {
  const existing = store.idempotencyMap.get(input.idempotency_key);
  if (existing) {
    return {
      task_id: existing.id,
      type: existing.type,
      status: existing.status,
      created_at: existing.created_at,
    };
  }

  const now = new Date().toISOString();
  const taskId = `tsk-${Date.now().toString(36)}`;
  const newTask: TaskRecord = {
    id: taskId,
    task_id: taskId,
    client_id: MOCK_CLIENT_ID,
    type: input.type,
    status: "queued",
    message:
      input.message ?? "Monthly close queued in mock worker runtime for period 2026-11.",
    period: input.period ?? "2026-11",
    document_ids: [...input.document_ids],
    summary: "Queued in mock runtime — open timeline for live SSE updates.",
    created_at: now,
    updated_at: now,
  };

  store.tasks = [newTask, ...store.tasks];
  store.idempotencyMap.set(input.idempotency_key, newTask);

  return {
    task_id: newTask.id,
    type: newTask.type,
    status: newTask.status,
    created_at: newTask.created_at,
  };
}

export async function mockListTasks(
  query: ListTasksQuery = {},
): Promise<PaginatedResponse<TaskRecord>> {
  const filtered = store.tasks.filter((task) => {
    if (query.type && task.type !== query.type) return false;
    if (query.status && task.status !== query.status) return false;
    return true;
  });
  return paginate(filtered, query.limit, query.offset);
}

export async function mockGetTask(taskId: string): Promise<TaskRecord> {
  const found = store.tasks.find((task) => task.id === taskId || task.task_id === taskId);
  if (!found) {
    throw new ApiError({
      status: 404,
      code: "RESOURCE_NOT_FOUND",
      message: `Task ${taskId} was not found.`,
    });
  }
  return { ...found };
}

export async function mockCancelTask(taskId: string): Promise<CancelTaskResponse> {
  const idx = store.tasks.findIndex(
    (task) => task.id === taskId || task.task_id === taskId,
  );
  if (idx === -1) {
    throw new ApiError({
      status: 404,
      code: "RESOURCE_NOT_FOUND",
      message: `Task ${taskId} was not found.`,
    });
  }

  const current = store.tasks[idx];
  if (
    current.status === "completed" ||
    current.status === "failed" ||
    current.status === "cancelled"
  ) {
    throw new ApiError({
      status: 409,
      code: "INVALID_STATE_TRANSITION",
      message: `Task ${taskId} is already in terminal state "${current.status}".`,
    });
  }

  const now = new Date().toISOString();
  store.tasks[idx] = {
    ...current,
    status: "cancelled",
    updated_at: now,
  };

  return {
    task_id: current.id,
    status: "cancelled",
    cancelled_at: now,
  };
}

export async function mockListReviews(
  query: ListReviewsQuery = {},
): Promise<PaginatedResponse<ReviewItem>> {
  const filtered = store.reviews.filter((item) => {
    if (query.status && item.status !== query.status) return false;
    if (query.task_id && item.task_id !== query.task_id) return false;
    return true;
  });
  return paginate(filtered, query.limit, query.offset);
}

export async function mockGetReview(reviewId: string): Promise<ReviewItem> {
  const found = store.reviews.find((item) => item.id === reviewId);
  if (!found) {
    throw new ApiError({
      status: 404,
      code: "RESOURCE_NOT_FOUND",
      message: `Review item ${reviewId} was not found.`,
    });
  }
  return { ...found };
}

export async function mockDecideReview(
  reviewId: string,
  payload: DecideReviewRequest,
): Promise<ReviewItem> {
  const idx = store.reviews.findIndex((item) => item.id === reviewId);
  if (idx === -1) {
    throw new ApiError({
      status: 404,
      code: "RESOURCE_NOT_FOUND",
      message: `Review item ${reviewId} was not found.`,
    });
  }

  const existing = store.reviews[idx];
  if (existing.status !== "pending") {
    throw new ApiError({
      status: 409,
      code: "REVIEW_ALREADY_DECIDED",
      message: `Review ${reviewId} has already been resolved as "${existing.status}".`,
    });
  }

  const now = new Date().toISOString();
  const updated: ReviewItem = {
    ...existing,
    status: payload.status,
    decision: {
      ...(payload.decision ?? {}),
      ...(payload.notes ? { notes: payload.notes } : {}),
    },
    decided_by: MOCK_REVIEWER_USER_ID,
    updated_at: now,
  };
  store.reviews[idx] = updated;

  const remainingPendingForTask = store.reviews.some(
    (item) => item.task_id === existing.task_id && item.status === "pending",
  );
  if (!remainingPendingForTask) {
    const taskIdx = store.tasks.findIndex((t) => t.id === existing.task_id);
    if (taskIdx !== -1 && store.tasks[taskIdx].status === "waiting_approval") {
      store.tasks[taskIdx] = {
        ...store.tasks[taskIdx],
        status: payload.status === "rejected" ? "waiting_input" : "completed",
        summary:
          payload.status === "rejected"
            ? "Paused for updated evidence after reviewer rejection."
            : "All human review gates resolved; Monthly Close finalized.",
        updated_at: now,
      };
    }
  }

  return { ...updated };
}
