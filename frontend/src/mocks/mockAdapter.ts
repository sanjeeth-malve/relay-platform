import { getDevRole } from "../lib/api/config";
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
  UserPreferences,
  UserProfileOut,
  ProfileUpdateRequest,
  AvatarUploadOut,
} from "../types/api";
import {
  INITIAL_MOCK_DOCUMENTS,
  INITIAL_MOCK_REVIEWS,
  INITIAL_MOCK_TASKS,
  MOCK_ADMIN_USER_ID,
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
  profileOverridesByRole: Record<
    string,
    {
      display_name?: string;
      job_title?: string | null;
      timezone?: string;
      avatar_url?: string | null;
      has_avatar?: boolean;
      preferences?: Partial<UserPreferences>;
      updated_at?: string;
    }
  >;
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
    profileOverridesByRole: {},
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
  const role = getDevRole();
  return {
    user_id:
      role === "admin"
        ? MOCK_ADMIN_USER_ID
        : role === "reviewer"
          ? MOCK_REVIEWER_USER_ID
          : MOCK_CLIENT_USER_ID,
    organization_id: MOCK_CLIENT_ID,
    role,
    is_active: true,
    email_verified: true,
    is_owner: role === "client",
    profile_completed: true,
    client: MOCK_CLIENT_BUSINESS,
    authorized_organizations: [MOCK_CLIENT_BUSINESS],
    display_name:
      role === "admin"
        ? "Kavita Nair (Firm Admin)"
        : role === "reviewer"
          ? "Ananya Rao (Firm Reviewer)"
          : "Rohan Mehta (Business Owner)",
    email:
      role === "admin"
        ? "admin@relay.in"
        : role === "reviewer"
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
    const now = new Date().toISOString();
    const record: DocumentResource = {
      id: docId,
      client_id: MOCK_CLIENT_ID,
      kind,
      storage_path: `${MOCK_CLIENT_ID}/2026-11/${file.name}`,
      status: "uploaded",
      original_filename: file.name,
      filename: file.name,
      content_type: file.type || "application/octet-stream",
      size_bytes: file.size,
      uploaded_at: now,
      created_at: now,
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
  const url = `https://mock-storage.relay.local/${found.storage_path}`;
  return {
    ...found,
    download_url: url,
    signed_url: url,
  };
}

export async function mockCreateTask(
  input: CreateTaskRequest,
): Promise<CreateTaskResponse> {
  const existing = store.idempotencyMap.get(input.idempotency_key);
  if (existing) {
    return {
      id: existing.id,
      task_id: existing.id,
      organization_id: existing.organization_id,
      type: existing.type,
      status: existing.status,
      message: existing.message ?? null,
      document_ids: [...existing.document_ids],
      idempotency_key: existing.idempotency_key,
      created_at: existing.created_at,
      updated_at: existing.updated_at ?? null,
    };
  }

  const now = new Date().toISOString();
  const taskId = `tsk-${Date.now().toString(36)}`;
  const newTask: TaskRecord = {
    id: taskId,
    task_id: taskId,
    organization_id: MOCK_CLIENT_ID,
    client_id: MOCK_CLIENT_ID,
    type: input.type,
    status: "queued",
    idempotency_key: input.idempotency_key,
    message:
      input.message ?? "Monthly close queued in mock worker runtime for period 2026-11.",
    target_period: input.period ?? "2026-11",
    period: input.period ?? "2026-11",
    document_ids: [...(input.document_ids ?? [])],
    summary: "Queued in mock runtime — open timeline for live SSE updates.",
    created_at: now,
    updated_at: now,
  };

  store.tasks = [newTask, ...store.tasks];
  store.idempotencyMap.set(input.idempotency_key, newTask);

  return {
    id: newTask.id,
    task_id: newTask.id,
    organization_id: newTask.organization_id,
    type: newTask.type,
    status: newTask.status,
    message: newTask.message ?? null,
    document_ids: [...newTask.document_ids],
    idempotency_key: newTask.idempotency_key,
    created_at: newTask.created_at,
    updated_at: newTask.updated_at ?? null,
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
  const updated: TaskRecord = {
    ...current,
    status: "cancelled",
    updated_at: now,
  };
  store.tasks[idx] = updated;

  return {
    id: updated.id,
    task_id: updated.id,
    organization_id: updated.organization_id,
    type: updated.type,
    status: "cancelled",
    message: updated.message ?? null,
    document_ids: [...updated.document_ids],
    idempotency_key: updated.idempotency_key,
    created_at: updated.created_at,
    updated_at: now,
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

const DEFAULT_MOCK_PREFERENCES: UserPreferences = {
  default_period: null,
  default_document_kind: "invoice",
  default_report_export_format: "pdf",
  default_gst_return_view: "gstr1",
  notify_approval_required: true,
  notify_gst_filing_updates: true,
  auto_scroll_sse_logs: true,
  compact_data_density: false,
  reduce_ui_motion: false,
};

export async function mockGetProfile(): Promise<UserProfileOut> {
  const me = await mockAuthMe();
  const saved = store.profileOverridesByRole[me.role] ?? {};
  return {
    user_id: me.user_id,
    email: me.email ?? null,
    display_name: saved.display_name ?? me.display_name ?? "RELAY Workspace User",
    job_title: saved.job_title ?? null,
    timezone: saved.timezone ?? "Asia/Kolkata",
    role: me.role,
    is_active: me.is_active,
    organization_id: me.organization_id ?? MOCK_CLIENT_ID,
    client: me.client ?? MOCK_CLIENT_BUSINESS,
    authorized_organizations: me.authorized_organizations ?? [MOCK_CLIENT_BUSINESS],
    avatar_url: saved.avatar_url ?? null,
    has_avatar: saved.has_avatar ?? false,
    auth_mode: "dev",
    auth_provider: "mock",
    email_verified: false,
    preferences: {
      ...DEFAULT_MOCK_PREFERENCES,
      ...(saved.preferences ?? {}),
    },
    updated_at: saved.updated_at ?? new Date().toISOString(),
  };
}

export async function mockUpdateProfile(
  payload: ProfileUpdateRequest,
): Promise<UserProfileOut> {
  const me = await mockAuthMe();
  const prev = store.profileOverridesByRole[me.role] ?? {};
  const patchPrefs: Partial<UserPreferences> = {};
  if (payload.preferences) {
    if (payload.preferences.default_period !== undefined) {
      patchPrefs.default_period = payload.preferences.default_period;
    }
    if (
      payload.preferences.default_document_kind !== undefined &&
      payload.preferences.default_document_kind !== null
    ) {
      patchPrefs.default_document_kind = payload.preferences.default_document_kind;
    }
    if (
      payload.preferences.default_report_export_format !== undefined &&
      payload.preferences.default_report_export_format !== null
    ) {
      patchPrefs.default_report_export_format =
        payload.preferences.default_report_export_format;
    }
    if (
      payload.preferences.default_gst_return_view !== undefined &&
      payload.preferences.default_gst_return_view !== null
    ) {
      patchPrefs.default_gst_return_view = payload.preferences.default_gst_return_view;
    }
    if (
      payload.preferences.notify_approval_required !== undefined &&
      payload.preferences.notify_approval_required !== null
    ) {
      patchPrefs.notify_approval_required = payload.preferences.notify_approval_required;
    }
    if (
      payload.preferences.notify_gst_filing_updates !== undefined &&
      payload.preferences.notify_gst_filing_updates !== null
    ) {
      patchPrefs.notify_gst_filing_updates =
        payload.preferences.notify_gst_filing_updates;
    }
    if (
      payload.preferences.auto_scroll_sse_logs !== undefined &&
      payload.preferences.auto_scroll_sse_logs !== null
    ) {
      patchPrefs.auto_scroll_sse_logs = payload.preferences.auto_scroll_sse_logs;
    }
    if (
      payload.preferences.compact_data_density !== undefined &&
      payload.preferences.compact_data_density !== null
    ) {
      patchPrefs.compact_data_density = payload.preferences.compact_data_density;
    }
    if (
      payload.preferences.reduce_ui_motion !== undefined &&
      payload.preferences.reduce_ui_motion !== null
    ) {
      patchPrefs.reduce_ui_motion = payload.preferences.reduce_ui_motion;
    }
  }
  const nextPrefs: UserPreferences = {
    ...DEFAULT_MOCK_PREFERENCES,
    ...(prev.preferences ?? {}),
    ...patchPrefs,
  };
  store.profileOverridesByRole[me.role] = {
    ...prev,
    ...(payload.display_name !== undefined && payload.display_name !== null
      ? { display_name: payload.display_name }
      : {}),
    ...(payload.job_title !== undefined ? { job_title: payload.job_title } : {}),
    ...(payload.timezone !== undefined && payload.timezone !== null
      ? { timezone: payload.timezone }
      : {}),
    preferences: nextPrefs,
    updated_at: new Date().toISOString(),
  };
  return mockGetProfile();
}

export async function mockUploadAvatar(file: File): Promise<AvatarUploadOut> {
  const me = await mockAuthMe();
  const prev = store.profileOverridesByRole[me.role] ?? {};
  const now = new Date().toISOString();
  const mockUrl = `data:${file.type || "image/png"};base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==`;
  store.profileOverridesByRole[me.role] = {
    ...prev,
    avatar_url: mockUrl,
    has_avatar: true,
    updated_at: now,
  };
  return {
    avatar_url: mockUrl,
    has_avatar: true,
    content_type: file.type || "image/png",
    size_bytes: file.size,
    updated_at: now,
  };
}

export async function mockDeleteAvatar(): Promise<void> {
  const me = await mockAuthMe();
  const prev = store.profileOverridesByRole[me.role] ?? {};
  store.profileOverridesByRole[me.role] = {
    ...prev,
    avatar_url: null,
    has_avatar: false,
    updated_at: new Date().toISOString(),
  };
}
