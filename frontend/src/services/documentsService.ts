import type {
  DocumentKind,
  DocumentRecord,
  DocumentStatus,
} from "../types/documents";
import { isAuthServiceConfigured } from "../utils/authSession";
import {
  ApiClientError,
  apiRequestJson,
  isBackendApiConfigured,
  uploadMultipartWithProgress,
} from "./apiClient";

/**
 * Contracted Documents service (`docs/API_INTEGRATION_CONTRACTS.md` Section C):
 * - `POST /api/v1/documents` — Upload file(s) (`kind`: `invoice | bank_statement | policy | resume | other`) -> `201 Created`
 * - `GET /api/v1/documents` — List documents (`limit`, `offset`, optional `kind`, `status`)
 * - `GET /api/v1/documents/{id}` — Get document metadata & signed download URL
 *
 * Contract Note: `docs/contracts/openapi.json` is not yet exported (`backend/main.py`
 * currently contains 0 bytes). The multipart file field defaults to `"files"` matching
 * the documented `"Upload file(s)"` phrasing and can be switched immediately once
 * backend scaffolding exports `openapi.json`.
 */

export const DOCUMENT_MULTIPART_FILE_FIELD = "files";

export interface DocumentsServiceAvailability {
  available: boolean;
  apiConfigured: boolean;
  authConfigured: boolean;
  reasonCode: "ready" | "api_not_configured" | "auth_not_configured";
  message: string;
}

export function getDocumentsServiceAvailability({
  baseUrlOverride,
  authConfiguredOverride,
  accessToken,
}: {
  baseUrlOverride?: string;
  authConfiguredOverride?: boolean;
  accessToken?: string | null;
} = {}): DocumentsServiceAvailability {
  const apiConfigured = isBackendApiConfigured(baseUrlOverride);
  const authConfigured =
    authConfiguredOverride ?? (isAuthServiceConfigured() || Boolean(accessToken));

  if (!apiConfigured) {
    return {
      available: false,
      apiConfigured: false,
      authConfigured,
      reasonCode: "api_not_configured",
      message:
        "Document upload API is not configured yet (set VITE_API_BASE_URL and implement POST /api/v1/documents on the backend).",
    };
  }

  if (!authConfigured) {
    return {
      available: false,
      apiConfigured: true,
      authConfigured: false,
      reasonCode: "auth_not_configured",
      message:
        "Authentication is not connected yet. Sign in or enable AUTH_MODE=dev with a configured session before uploading documents.",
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

function normalizeDocumentListPayload(
  payload:
    | DocumentRecord
    | DocumentRecord[]
    | { items?: DocumentRecord[]; documents?: DocumentRecord[] }
    | null,
): DocumentRecord[] {
  if (!payload) return [];
  if (Array.isArray(payload)) return payload;
  if ("items" in payload && Array.isArray(payload.items)) {
    return payload.items;
  }
  if ("documents" in payload && Array.isArray(payload.documents)) {
    return payload.documents;
  }
  if ("id" in payload && "status" in payload) {
    return [payload];
  }
  return [];
}

export interface ListDocumentsParams {
  limit?: number;
  offset?: number;
  kind?: DocumentKind;
  status?: DocumentStatus;
  accessToken?: string | null;
  baseUrlOverride?: string;
  fetchFn?: typeof fetch;
}

export async function listDocuments({
  limit = 50,
  offset = 0,
  kind,
  status,
  accessToken,
  baseUrlOverride,
  fetchFn,
}: ListDocumentsParams = {}): Promise<DocumentRecord[]> {
  const payload = await apiRequestJson<
    DocumentRecord[] | { items?: DocumentRecord[]; documents?: DocumentRecord[] }
  >({
    path: "/api/v1/documents",
    method: "GET",
    query: {
      limit,
      offset,
      kind,
      status,
    },
    accessToken,
    baseUrlOverride,
    fetchFn,
  });

  return normalizeDocumentListPayload(payload);
}

export interface UploadDocumentsParams {
  files: readonly File[];
  kind: DocumentKind;
  accessToken?: string | null;
  onProgress?: (percent: number) => void;
  baseUrlOverride?: string;
  authConfiguredOverride?: boolean;
  createXhr?: () => XMLHttpRequest;
}

export async function uploadDocuments({
  files,
  kind,
  accessToken,
  onProgress,
  baseUrlOverride,
  authConfiguredOverride,
  createXhr,
}: UploadDocumentsParams): Promise<DocumentRecord[]> {
  if (files.length === 0) {
    throw new ApiClientError({
      status: 400,
      code: "NO_FILES_SELECTED",
      message: "Select at least one document file before uploading.",
    });
  }

  const availability = getDocumentsServiceAvailability({
    baseUrlOverride,
    authConfiguredOverride,
    accessToken,
  });
  if (!availability.available) {
    throw new ApiClientError({
      status: availability.reasonCode === "auth_not_configured" ? 401 : 503,
      code:
        availability.reasonCode === "auth_not_configured"
          ? "AUTH_NOT_CONFIGURED"
          : "API_NOT_CONFIGURED",
      message: availability.message,
    });
  }

  const formData = new FormData();
  formData.append("kind", kind);
  for (const file of files) {
    formData.append(DOCUMENT_MULTIPART_FILE_FIELD, file, file.name);
  }

  const rawResponse = await uploadMultipartWithProgress<
    | DocumentRecord
    | DocumentRecord[]
    | { items?: DocumentRecord[]; documents?: DocumentRecord[] }
  >({
    path: "/api/v1/documents",
    formData,
    accessToken,
    baseUrlOverride,
    onProgress,
    createXhr,
  });

  return normalizeDocumentListPayload(rawResponse);
}

export interface DocumentDetailResponse extends DocumentRecord {
  signed_url?: string;
}

export async function getDocumentDetail({
  documentId,
  accessToken,
  baseUrlOverride,
  fetchFn,
}: {
  documentId: string;
  accessToken?: string | null;
  baseUrlOverride?: string;
  fetchFn?: typeof fetch;
}): Promise<DocumentDetailResponse> {
  return apiRequestJson<DocumentDetailResponse>({
    path: `/api/v1/documents/${encodeURIComponent(documentId)}`,
    method: "GET",
    accessToken,
    baseUrlOverride,
    fetchFn,
  });
}
