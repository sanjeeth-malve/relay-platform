import type { UserRole } from "../../types/api";
import { buildAuthHeaders, getApiBaseUrl, notifyUnauthorizedResponse } from "./config";
import { ApiError, parseApiErrorEnvelope } from "./errors";

export const DEFAULT_JSON_TIMEOUT_MS = 30_000;
export const DEFAULT_UPLOAD_TIMEOUT_MS = 120_000;

export interface ApiJsonFetchOptions {
  path: string;
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  query?: Record<string, string | number | boolean | undefined>;
  body?: unknown;
  signal?: AbortSignal;
  timeoutMs?: number;
  accessToken?: string | null;
  organizationId?: string | null;
  skipUnauthorizedHandler?: boolean;
  devRole?: UserRole | null;
  includeDevRole?: boolean;
  baseUrlOverride?: string;
  fetchFn?: typeof fetch;
}

export function buildApiEndpointUrl(
  path: string,
  query?: Record<string, string | number | boolean | undefined>,
  baseUrlOverride?: string,
): string {
  const baseUrl = getApiBaseUrl(baseUrlOverride);
  if (!baseUrl) {
    throw new ApiError({
      status: 503,
      code: "API_NOT_CONFIGURED",
      message: "VITE_API_BASE_URL is not configured and mock mode is disabled.",
    });
  }

  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  let targetUrl = `${baseUrl}${normalizedPath}`;

  if (query) {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && String(value).length > 0) {
        search.set(key, String(value));
      }
    }
    const qs = search.toString();
    if (qs) {
      targetUrl = `${targetUrl}?${qs}`;
    }
  }

  return targetUrl;
}

function isJsonContentType(contentType: string | null): boolean {
  if (!contentType) return true;
  const normalized = contentType.split(";")[0]?.trim().toLowerCase() ?? "";
  if (!normalized) return true;
  return normalized === "application/json" || normalized.endsWith("+json");
}

function isAbortLikeError(err: unknown): boolean {
  if (err instanceof DOMException && err.name === "AbortError") {
    return true;
  }
  return err instanceof Error && err.name === "AbortError";
}

export async function apiFetchJson<T>({
  path,
  method = "GET",
  query,
  body,
  signal,
  timeoutMs = DEFAULT_JSON_TIMEOUT_MS,
  accessToken,
  organizationId,
  skipUnauthorizedHandler,
  devRole,
  includeDevRole,
  baseUrlOverride,
  fetchFn = fetch,
}: ApiJsonFetchOptions): Promise<T> {
  const url = buildApiEndpointUrl(path, query, baseUrlOverride);
  const headers = await buildAuthHeaders(
    { accessToken, organizationId, devRole, includeDevRole },
    { Accept: "application/json" },
  );

  let encodedBody: BodyInit | undefined;
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
    encodedBody = JSON.stringify(body);
  }

  const controller = new AbortController();
  let timedOut = false;

  const onCallerAbort = () => {
    controller.abort();
  };

  if (signal) {
    if (signal.aborted) {
      throw new ApiError({
        status: 0,
        code: "REQUEST_ABORTED",
        message: "The backend request was cancelled.",
      });
    }
    signal.addEventListener("abort", onCallerAbort, { once: true });
  }

  const timeoutTimer =
    timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : null;

  let response: Response;
  try {
    response = await fetchFn(url, {
      method,
      headers,
      body: encodedBody,
      signal: controller.signal,
    });
  } catch (err) {
    if (timedOut) {
      throw new ApiError({
        status: 408,
        code: "REQUEST_TIMEOUT",
        message: `Backend request timed out after ${timeoutMs}ms.`,
      });
    }
    if (signal?.aborted || isAbortLikeError(err)) {
      throw new ApiError({
        status: 0,
        code: "REQUEST_ABORTED",
        message: "The backend request was cancelled.",
      });
    }
    throw new ApiError({
      status: 0,
      code: "NETWORK_ERROR",
      message:
        err instanceof Error && err.message
          ? err.message
          : "Unable to reach the backend API.",
    });
  } finally {
    if (timeoutTimer !== null) {
      clearTimeout(timeoutTimer);
    }
    if (signal) {
      signal.removeEventListener("abort", onCallerAbort);
    }
  }

  if (response.status === 204 || response.status === 205) {
    return null as T;
  }

  const rawText = await response.text();
  if (!response.ok) {
    if (response.status === 401) {
      notifyUnauthorizedResponse({
        skip: skipUnauthorizedHandler,
        hadBearerToken: headers.has("Authorization"),
      });
    }
    throw parseApiErrorEnvelope(response.status, rawText);
  }

  if (!rawText || rawText.trim().length === 0) {
    return null as T;
  }

  const contentType = response.headers?.get("content-type") ?? null;
  if (!isJsonContentType(contentType)) {
    throw new ApiError({
      status: response.status,
      code: "UNSUPPORTED_CONTENT_TYPE",
      message: `Backend returned unsupported content type "${contentType}". Expected JSON.`,
    });
  }

  try {
    return JSON.parse(rawText) as T;
  } catch {
    throw new ApiError({
      status: response.status,
      code: "INVALID_JSON_RESPONSE",
      message: "Backend returned non-JSON data.",
    });
  }
}

export interface ApiMultipartUploadOptions {
  path: string;
  query?: Record<string, string | number | boolean | undefined>;
  formData: FormData;
  signal?: AbortSignal;
  timeoutMs?: number;
  accessToken?: string | null;
  organizationId?: string | null;
  skipUnauthorizedHandler?: boolean;
  devRole?: UserRole | null;
  includeDevRole?: boolean;
  baseUrlOverride?: string;
  onProgress?: (percent: number) => void;
  createXhr?: () => XMLHttpRequest;
}

export async function apiUploadMultipart<T>({
  path,
  query,
  formData,
  signal,
  timeoutMs = DEFAULT_UPLOAD_TIMEOUT_MS,
  accessToken,
  organizationId,
  skipUnauthorizedHandler,
  devRole,
  includeDevRole,
  baseUrlOverride,
  onProgress,
  createXhr = () => new XMLHttpRequest(),
}: ApiMultipartUploadOptions): Promise<T> {
  const url = buildApiEndpointUrl(path, query, baseUrlOverride);
  // Deliberately never set Content-Type for FormData so the browser sets multipart boundary.
  const headers = await buildAuthHeaders(
    { accessToken, organizationId, devRole, includeDevRole },
    { Accept: "application/json" },
  );

  if (signal?.aborted) {
    throw new ApiError({
      status: 0,
      code: "UPLOAD_ABORTED",
      message: "Document upload was cancelled.",
    });
  }

  return new Promise<T>((resolve, reject) => {
    const xhr = createXhr();
    let settled = false;

    const cleanupSignal = () => {
      if (signal) {
        signal.removeEventListener("abort", onSignalAbort);
      }
    };

    const settleReject = (err: ApiError) => {
      if (settled) return;
      settled = true;
      cleanupSignal();
      reject(err);
    };

    const onSignalAbort = () => {
      if (typeof xhr.abort === "function") {
        xhr.abort();
      } else {
        settleReject(
          new ApiError({
            status: 0,
            code: "UPLOAD_ABORTED",
            message: "Document upload was cancelled.",
          }),
        );
      }
    };

    if (signal) {
      signal.addEventListener("abort", onSignalAbort, { once: true });
    }

    xhr.open("POST", url);
    if (timeoutMs > 0 && "timeout" in xhr) {
      xhr.timeout = timeoutMs;
    }

    headers.forEach((value, key) => {
      xhr.setRequestHeader(key, value);
    });

    if (xhr.upload && typeof onProgress === "function") {
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && event.total > 0) {
          const pct = Math.min(
            100,
            Math.max(0, Math.round((event.loaded / event.total) * 100)),
          );
          onProgress(pct);
        }
      };
    }

    xhr.onload = () => {
      if (settled) return;
      settled = true;
      cleanupSignal();
      const responseText = xhr.responseText ?? "";
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100);
        if (!responseText || responseText.trim().length === 0) {
          resolve(null as T);
          return;
        }
        try {
          resolve(JSON.parse(responseText) as T);
        } catch {
          reject(
            new ApiError({
              status: xhr.status,
              code: "INVALID_JSON_RESPONSE",
              message: "Backend returned a non-JSON upload response.",
            }),
          );
        }
        return;
      }
      if (xhr.status === 401) {
        notifyUnauthorizedResponse({
          skip: skipUnauthorizedHandler,
          hadBearerToken: headers.has("Authorization"),
        });
      }
      reject(parseApiErrorEnvelope(xhr.status, responseText));
    };

    xhr.onerror = () => {
      settleReject(
        new ApiError({
          status: 0,
          code: "NETWORK_ERROR",
          message: "Unable to reach the backend upload endpoint.",
        }),
      );
    };

    xhr.ontimeout = () => {
      settleReject(
        new ApiError({
          status: 408,
          code: "REQUEST_TIMEOUT",
          message: `Document upload timed out after ${timeoutMs}ms.`,
        }),
      );
    };

    xhr.onabort = () => {
      settleReject(
        new ApiError({
          status: 0,
          code: "UPLOAD_ABORTED",
          message: "Document upload was cancelled.",
        }),
      );
    };

    xhr.send(formData);
  });
}
