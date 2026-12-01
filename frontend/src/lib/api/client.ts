import { getApiBaseUrl, resolveBearerToken } from "./config";
import { ApiError, parseApiErrorEnvelope } from "./errors";

export interface ApiJsonFetchOptions {
  path: string;
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  query?: Record<string, string | number | undefined>;
  body?: unknown;
  signal?: AbortSignal;
  accessToken?: string | null;
  baseUrlOverride?: string;
  fetchFn?: typeof fetch;
}

export function buildApiEndpointUrl(
  path: string,
  query?: Record<string, string | number | undefined>,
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

export async function apiFetchJson<T>({
  path,
  method = "GET",
  query,
  body,
  signal,
  accessToken,
  baseUrlOverride,
  fetchFn = fetch,
}: ApiJsonFetchOptions): Promise<T> {
  const url = buildApiEndpointUrl(path, query, baseUrlOverride);
  const token = await resolveBearerToken(accessToken);

  const headers = new Headers({
    Accept: "application/json",
  });
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  let encodedBody: BodyInit | undefined;
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
    encodedBody = JSON.stringify(body);
  }

  const response = await fetchFn(url, {
    method,
    headers,
    body: encodedBody,
    signal,
  });

  const rawText = await response.text();
  if (!response.ok) {
    throw parseApiErrorEnvelope(response.status, rawText);
  }

  if (!rawText) {
    return null as T;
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
  formData: FormData;
  accessToken?: string | null;
  baseUrlOverride?: string;
  onProgress?: (percent: number) => void;
  createXhr?: () => XMLHttpRequest;
}

export async function apiUploadMultipart<T>({
  path,
  formData,
  accessToken,
  baseUrlOverride,
  onProgress,
  createXhr = () => new XMLHttpRequest(),
}: ApiMultipartUploadOptions): Promise<T> {
  const url = buildApiEndpointUrl(path, undefined, baseUrlOverride);
  const token = await resolveBearerToken(accessToken);

  return new Promise<T>((resolve, reject) => {
    const xhr = createXhr();
    xhr.open("POST", url);
    xhr.setRequestHeader("Accept", "application/json");
    if (token) {
      xhr.setRequestHeader("Authorization", `Bearer ${token}`);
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
        onProgress?.(100);
        try {
          resolve((responseText ? JSON.parse(responseText) : null) as T);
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
      reject(parseApiErrorEnvelope(xhr.status, responseText));
    };

    xhr.onerror = () => {
      reject(
        new ApiError({
          status: 0,
          code: "NETWORK_ERROR",
          message: "Unable to reach the backend upload endpoint.",
        }),
      );
    };

    xhr.onabort = () => {
      reject(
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
