/**
 * Document contracts strictly matching `docs/DATA_CONTRACTS.md` Section 2
 * and `docs/API_INTEGRATION_CONTRACTS.md` Section C.
 */

export type DocumentKind =
  | "invoice"
  | "bank_statement"
  | "policy"
  | "resume"
  | "other";

export type DocumentStatus =
  | "uploaded"
  | "processing"
  | "processed"
  | "failed";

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
