/**
 * Document contracts strictly matching `docs/DATA_CONTRACTS.md` Section 2
 * and `docs/API_INTEGRATION_CONTRACTS.md` Section C.
 */

export type DocumentKind = "invoice" | "bank_statement" | "policy" | "resume" | "other";

export type DocumentStatus = "uploaded" | "processing" | "processed" | "failed";

/**
 * Shared Document resource defined in `docs/DATA_CONTRACTS.md`.
 * Optional metadata fields are rendered only if returned by the backend.
 */
export interface DocumentRecord {
  id: string;
  client_id: string;
  kind: DocumentKind;
  storage_path: string;
  status: DocumentStatus;
  filename?: string;
  content_type?: string;
  size_bytes?: number;
  created_at?: string;
}

export interface DocumentKindOption {
  kind: DocumentKind;
  label: string;
  helper: string;
  bookkeepingPrimary: boolean;
}

export const DOCUMENT_KIND_OPTIONS: readonly DocumentKindOption[] = [
  {
    kind: "invoice",
    label: "Invoice or Bill (invoice)",
    helper: "Purchase bills, supplier receipts, or customer sales invoices",
    bookkeepingPrimary: true,
  },
  {
    kind: "bank_statement",
    label: "Bank Statement (bank_statement)",
    helper: "Monthly business bank account statement (PDF or CSV)",
    bookkeepingPrimary: true,
  },
  {
    kind: "other",
    label: "Other Supporting Record (other)",
    helper: "General supporting vouchers or correspondence",
    bookkeepingPrimary: false,
  },
  {
    kind: "policy",
    label: "Insurance Policy (policy)",
    helper: "Scheduled for Phase 4 Insurance Claims workflow",
    bookkeepingPrimary: false,
  },
  {
    kind: "resume",
    label: "Candidate Resume (resume)",
    helper: "Scheduled for Phase 5 Hiring workflow",
    bookkeepingPrimary: false,
  },
] as const;

export type LocalFileQueueState = "selected" | "uploading" | "error";

export interface LocalQueuedFileItem {
  localId: string;
  file: File;
  kind: DocumentKind;
  state: LocalFileQueueState;
  errorMessage?: string;
}

/**
 * Matches backend `MAX_UPLOAD_BYTES = 10 * 1024 * 1024` (10 MiB) and `_FORMAT_RULES`
 * in `backend/services/document_validation.py` (`POST /api/v1/documents`).
 */
export const MAX_DOCUMENT_UPLOAD_BYTES = 10 * 1024 * 1024;

export const ALLOWED_DOCUMENT_EXTENSIONS: ReadonlySet<string> = new Set([
  ".pdf",
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
]);

export function validateDocumentUploadFile(file: File): string | null {
  const dotIdx = file.name.lastIndexOf(".");
  const ext = dotIdx >= 0 ? file.name.slice(dotIdx).toLowerCase() : "";
  if (!ext || !ALLOWED_DOCUMENT_EXTENSIONS.has(ext)) {
    return `"${file.name}" has unsupported extension "${ext || "(none)"}". Allowed for documents: PDF, PNG, JPG, JPEG, WEBP (CSV bank statements upload via Bank Reconciliation).`;
  }
  if (file.size === 0) {
    return `"${file.name}" is empty (0 bytes).`;
  }
  if (file.size > MAX_DOCUMENT_UPLOAD_BYTES) {
    return `"${file.name}" exceeds the 10 MiB (${MAX_DOCUMENT_UPLOAD_BYTES.toLocaleString("en-US")} bytes) upload limit.`;
  }
  return null;
}
