import type { AuthorizedToolInfo, EditableSettingsState } from "../types/settings";

export const SETTINGS_INITIAL_STATE: EditableSettingsState = {
  autoScrollSseLogs: true,
  compactDataDensity: false,
  reduceUiMotion: false,
  defaultPeriod: "",
  defaultDocumentKind: "invoice",
  defaultReportExportFormat: "pdf",
  defaultGstReturnView: "gstr1",
  notifyApprovalRequired: true,
  notifyGstFilingUpdates: true,
};

/**
 * Read-only inventory of RELAY's active Bookkeeping & Indian GST Tax Filing tools.
 * Tool execution and provider credentials remain isolated on the backend.
 */
export const AUTHORIZED_RUNTIME_TOOLS: readonly AuthorizedToolInfo[] = [
  {
    id: "bookkeeping",
    shortCode: "BK",
    name: "Bookkeeping & Ledger Engine",
    versionLabel: "Active Runtime",
    purpose:
      "Document extraction, GST invoice validation, double-entry posting & bank matching",
    statusLabel: "Enforced via Tool Executor",
    allowedToolNames: [
      "bookkeeping.extract_document",
      "bookkeeping.prepare_invoice_from_extraction",
      "bookkeeping.prepare_expense_from_extraction",
      "bookkeeping.post_approved_invoice",
      "bookkeeping.run_monthly_close",
    ],
    governanceNote:
      "Consequential ledger postings and period close actions require explicit human reviewer approval before execution.",
  },
  {
    id: "tax",
    shortCode: "TX",
    name: "Indian GST Filing Engine",
    versionLabel: "Active Runtime",
    purpose:
      "Deterministic GSTR-1 & GSTR-3B preparation, GSTR-2B reconciliation & approval-gated GST filing",
    statusLabel: "Enforced via Tool Executor",
    allowedToolNames: [
      "tax.get_gst_readiness",
      "tax.reconcile_gst_period",
      "tax.prepare_gstr1",
      "tax.prepare_gstr3b",
      "tax.submit_gst_return",
    ],
    governanceNote:
      "GST computation uses deterministic Indian GST rules backed by verified LedgerReader data; filing remains gated behind reviewer approval.",
  },
  {
    id: "llm",
    shortCode: "AI",
    name: "Document & Agent LLM Runtime",
    versionLabel: "Server-Configured",
    purpose: "Document understanding, bookkeeping staging & GST return preparation",
    statusLabel: "Managed via Backend Env",
    allowedToolNames: [
      "bookkeeping.extract_document",
      "bookkeeping.get_period_close_status",
      "tax.get_gst_readiness",
    ],
    governanceNote:
      "LLM providers run exclusively on the backend worker and never access external credentials from the browser.",
  },
];
