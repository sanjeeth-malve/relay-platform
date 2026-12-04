import type {
  ApiErrorEnvelope,
  PaginatedResponse,
  PaginationParams,
} from "../../types/api";

/**
 * Typed API error normalizing `{ error: { code, message, details } }`
 * responses from RELAY backend endpoints (`docs/API_INTEGRATION_CONTRACTS.md` Section G).
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details?: Record<string, unknown>;

  constructor({
    status,
    code,
    message,
    details,
  }: {
    status: number;
    code: string;
    message: string;
    details?: Record<string, unknown>;
  }) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function defaultErrorForStatus(status: number): {
  code: string;
  message: string;
} {
  switch (status) {
    case 400:
      return {
        code: "BAD_REQUEST",
        message: "The request was malformed or invalid.",
      };
    case 401:
      return {
        code: "UNAUTHORIZED",
        message: "Authentication required or session expired. Sign in to continue.",
      };
    case 403:
      return {
        code: "FORBIDDEN",
        message: "Your role does not allow this action for the requested organization.",
      };
    case 404:
      return {
        code: "RESOURCE_NOT_FOUND",
        message: "The requested resource could not be found.",
      };
    case 408:
      return {
        code: "REQUEST_TIMEOUT",
        message: "The backend request timed out before completing.",
      };
    case 409:
      return {
        code: "CONFLICT",
        message: "This resource cannot transition from its current state.",
      };
    case 413:
      return {
        code: "PAYLOAD_TOO_LARGE",
        message: "The uploaded file exceeds the backend upload size limit.",
      };
    case 422:
      return {
        code: "VALIDATION_ERROR",
        message: "Request validation failed against backend schemas.",
      };
    case 429:
      return {
        code: "RATE_LIMITED",
        message: "Too many requests. Please wait before retrying.",
      };
    case 501:
      return {
        code: "NOT_IMPLEMENTED",
        message:
          "Production authentication or requested endpoint is not yet enabled on this server.",
      };
    default:
      if (status >= 500) {
        return {
          code: "SERVICE_UNAVAILABLE",
          message: "The backend API returned an internal error. Please try again.",
        };
      }
      return {
        code: "REQUEST_FAILED",
        message: `Request failed with HTTP ${status}.`,
      };
  }
}

export function parseApiErrorEnvelope(status: number, rawText: string): ApiError {
  const fallback = defaultErrorForStatus(status);
  if (!rawText) {
    return new ApiError({ status, ...fallback });
  }

  try {
    const parsed = JSON.parse(rawText) as Partial<ApiErrorEnvelope> & {
      detail?: string | Array<{ msg?: string; loc?: unknown[] }>;
    };
    if (
      parsed.error &&
      typeof parsed.error.code === "string" &&
      typeof parsed.error.message === "string"
    ) {
      return new ApiError({
        status,
        code: parsed.error.code,
        message: parsed.error.message,
        details: parsed.error.details,
      });
    }
    if (typeof parsed.detail === "string" && parsed.detail.trim().length > 0) {
      return new ApiError({
        status,
        code: fallback.code,
        message: parsed.detail,
      });
    }
    if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
      const messages = parsed.detail
        .map((item) => (typeof item?.msg === "string" ? item.msg : null))
        .filter((msg): msg is string => Boolean(msg));
      return new ApiError({
        status,
        code: fallback.code,
        message: messages.length > 0 ? messages.join("; ") : fallback.message,
        details: { validation_errors: parsed.detail },
      });
    }
  } catch {
    // Response was not valid JSON; return normalized HTTP fallback.
  }

  return new ApiError({ status, ...fallback });
}

export function createIdempotencyKey(prefix = "relay"): string {
  const randomId =
    typeof globalThis.crypto?.randomUUID === "function"
      ? globalThis.crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  return `${prefix}-${randomId}`;
}

export function normalizePaginationParams(params?: PaginationParams): {
  limit: number;
  offset: number;
} {
  const rawLimit = params?.limit ?? 50;
  const rawOffset = params?.offset ?? 0;
  const limit = Math.min(100, Math.max(1, Math.trunc(rawLimit)));
  const offset = Math.max(0, Math.trunc(rawOffset));
  return { limit, offset };
}

/**
 * Normalizes paginated list responses regardless of whether the backend emits
 * `{ items, total, limit, offset }` or a bare JSON array `T[]`.
 */
export function normalizePaginatedResponse<T>(
  payload: T[] | Partial<PaginatedResponse<T>> | null | undefined,
  params?: PaginationParams,
): PaginatedResponse<T> {
  const { limit, offset } = normalizePaginationParams(params);
  if (!payload) {
    return { items: [], total: 0, limit, offset };
  }
  if (Array.isArray(payload)) {
    return {
      items: payload,
      total: payload.length,
      limit,
      offset,
    };
  }
  const items = Array.isArray(payload.items) ? payload.items : [];
  const total = typeof payload.total === "number" ? payload.total : items.length;
  return {
    items,
    total,
    limit: typeof payload.limit === "number" ? payload.limit : limit,
    offset: typeof payload.offset === "number" ? payload.offset : offset,
  };
}

/**
 * Normalizes any thrown error into `{ message, code }` for `<ErrorBanner />`.
 */
export function describeError(error: unknown): { message: string; code?: string } {
  if (error instanceof ApiError) {
    return { message: error.message, code: error.code };
  }
  if (error instanceof Error) {
    return { message: error.message };
  }
  if (typeof error === "string" && error.trim().length > 0) {
    return { message: error };
  }
  return { message: "An unexpected error occurred." };
}
