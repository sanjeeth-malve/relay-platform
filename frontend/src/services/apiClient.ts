/**
 * Shared HTTP & Multipart Upload Client aligned with `docs/API_INTEGRATION_CONTRACTS.md`.
 *
 * - Reads optional base URL from `VITE_API_BASE_URL` (documented in `.env.example`).
 * - Sends `Authorization: Bearer <token>` header when an access token is provided.
 * - Never manually assigns `Content-Type` on `FormData` uploads so the browser
 *   generates the multipart boundary cleanly.
 * - Normalizes `{ error: { code, message, details } }` API error envelopes.
 */

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
  };
}

export class ApiClientError extends Error {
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
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function getConfiguredApiBaseUrl(baseUrlOverride?: string): string | null {
  if (typeof baseUrlOverride === "string") {
    const trimmed = baseUrlOverride.trim().replace(/\/+$/, "");
    return trimmed.length > 0 ? trimmed : null;
  }

  const relayEnv = (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: { VITE_API_BASE_URL?: string };
    }
  ).__RELAY_VITE_ENV__;
  const raw = relayEnv?.VITE_API_BASE_URL;
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim().replace(/\/+$/, "");
  return trimmed.length > 0 ? trimmed : null;
}

export function isBackendApiConfigured(baseUrlOverride?: string): boolean {
  return getConfiguredApiBaseUrl(baseUrlOverride) !== null;
}

export function buildApiUrl(path: string, baseUrlOverride?: string): string {
  const baseUrl = getConfiguredApiBaseUrl(baseUrlOverride);
  if (!baseUrl) {
    throw new ApiClientError({
      status: 503,
      code: "API_NOT_CONFIGURED",
      message:
        "Backend API base URL (VITE_API_BASE_URL) is not configured in this environment.",
    });
  }
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  return `${baseUrl}${normalizedPath}`;
}

function defaultMessageForStatus(status: number): {
  code: string;
  message: string;
} {
  switch (status) {
    case 401:
      return {
        code: "UNAUTHORIZED",
        message: "Authentication required or session expired. Sign in to upload or view documents.",
      };
    case 403:
      return {
        code: "FORBIDDEN",
        message: "Your account does not have permission for this organization's documents.",
      };
    case 413:
      return {
        code: "PAYLOAD_TOO_LARGE",
        message: "The uploaded file exceeds the backend upload size limit.",
      };
    case 422:
      return {
        code: "VALIDATION_ERROR",
        message: "The server rejected the document kind or file payload during validation.",
      };
    case 404:
      return {
        code: "NOT_FOUND",
        message: "The requested backend endpoint or document was not found.",
      };
    default:
      if (status >= 500) {
        return {
          code: "SERVICE_UNAVAILABLE",
          message: "The backend API or storage service returned a server error. Please try again.",
        };
      }
      return {
        code: "REQUEST_FAILED",
        message: `Request failed with HTTP ${status}.`,
      };
  }
}

export function parseApiErrorResponse(
  status: number,
  rawText: string,
): ApiClientError {
  const fallback = defaultMessageForStatus(status);
  if (!rawText) {
    return new ApiClientError({ status, ...fallback });
  }

  try {
    const parsed = JSON.parse(rawText) as Partial<ApiErrorEnvelope> & {
      detail?: string;
    };
    if (
      parsed.error &&
      typeof parsed.error.code === "string" &&
      typeof parsed.error.message === "string"
    ) {
      return new ApiClientError({
        status,
        code: parsed.error.code,
        message: parsed.error.message,
        details: parsed.error.details,
      });
    }
    if (typeof parsed.detail === "string" && parsed.detail.trim()) {
      return new ApiClientError({
        status,
        code: fallback.code,
        message: parsed.detail,
      });
    }
  } catch {
    // Non-JSON response body
  }

  return new ApiClientError({ status, ...fallback });
}

export interface ApiJsonRequestOptions {
  path: string;
  method?: "GET" | "POST" | "PATCH";
  query?: Record<string, string | number | undefined>;
  body?: unknown;
  accessToken?: string | null;
  baseUrlOverride?: string;
  fetchFn?: typeof fetch;
}

export async function apiRequestJson<T>({
  path,
  method = "GET",
  query,
  body,
  accessToken,
  baseUrlOverride,
  fetchFn = fetch,
}: ApiJsonRequestOptions): Promise<T> {
  let targetUrl = buildApiUrl(path, baseUrlOverride);

  if (query) {
    const params = new URLSearchParams();
    for (const [key, val] of Object.entries(query)) {
      if (val !== undefined && String(val).length > 0) {
        params.set(key, String(val));
      }
    }
    const qs = params.toString();
    if (qs) {
      targetUrl = `${targetUrl}?${qs}`;
    }
  }

  const headers = new Headers({
    Accept: "application/json",
  });

  if (accessToken) {
    headers.set("Authorization", `Bearer ${accessToken}`);
  }

  let encodedBody: BodyInit | undefined;
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
    encodedBody = JSON.stringify(body);
  }

  const response = await fetchFn(targetUrl, {
    method,
    headers,
    body: encodedBody,
  });

  const text = await response.text();
  if (!response.ok) {
    throw parseApiErrorResponse(response.status, text);
  }

  return (text ? JSON.parse(text) : null) as T;
}

export interface MultipartUploadOptions {
  path: string;
  formData: FormData;
  accessToken?: string | null;
  baseUrlOverride?: string;
  onProgress?: (percent: number) => void;
  createXhr?: () => XMLHttpRequest;
}

/**
 * Executes a `POST` multipart request with byte-level upload progress tracking.
 * Deliberately avoids setting a custom `Content-Type` header so the browser
 * supplies the required multipart boundary.
 */
export function uploadMultipartWithProgress<T>({
  path,
  formData,
  accessToken,
  baseUrlOverride,
  onProgress,
  createXhr = () => new XMLHttpRequest(),
}: MultipartUploadOptions): Promise<T> {
  const url = buildApiUrl(path, baseUrlOverride);

  return new Promise<T>((resolve, reject) => {
    const xhr = createXhr();
    xhr.open("POST", url);
    xhr.setRequestHeader("Accept", "application/json");

    if (accessToken) {
      xhr.setRequestHeader("Authorization", `Bearer ${accessToken}`);
    }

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
      const responseText = xhr.responseText ?? "";
      if (xhr.status >= 200 && xhr.status < 300) {
        if (typeof onProgress === "function") {
          onProgress(100);
        }
        try {
          resolve((responseText ? JSON.parse(responseText) : null) as T);
        } catch {
          reject(
            new ApiClientError({
              status: xhr.status,
              code: "INVALID_RESPONSE",
              message: "Backend returned a non-JSON upload response.",
            }),
          );
        }
        return;
      }

      reject(parseApiErrorResponse(xhr.status, responseText));
    };

    xhr.onerror = () => {
      reject(
        new ApiClientError({
          status: 0,
          code: "NETWORK_ERROR",
          message:
            "Unable to reach the backend upload endpoint. Confirm the API server and network connection.",
        }),
      );
    };

    xhr.onabort = () => {
      reject(
        new ApiClientError({
          status: 0,
          code: "UPLOAD_ABORTED",
          message: "The document upload was cancelled.",
        }),
      );
    };

    xhr.send(formData);
  });
}
