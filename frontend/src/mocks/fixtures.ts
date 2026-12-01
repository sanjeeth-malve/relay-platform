import type {
  ClientBusiness,
  DocumentResource,
  ReviewItem,
  TaskRecord,
} from "../types/api";

export const MOCK_CLIENT_ID = "8c9f2a10-4b21-4d30-9f12-100000000001";
export const MOCK_CLIENT_USER_ID = "1a2b3c4d-0001-4000-8000-000000000001";
export const MOCK_REVIEWER_USER_ID = "1a2b3c4d-0002-4000-8000-000000000002";

export const MOCK_CLIENT_BUSINESS: ClientBusiness = {
  id: MOCK_CLIENT_ID,
  name: "Aarav Industrial Supplies Pvt. Ltd.",
  gstin: "29AABCA4812D1Z9",
  state_code: "29",
  business_type: "pvt_ltd",
  filing_frequency: "monthly",
};

export const INITIAL_MOCK_DOCUMENTS: readonly DocumentResource[] = [
  {
    id: "doc-0001-0000-0000-000000000001",
    client_id: MOCK_CLIENT_ID,
    kind: "invoice",
    storage_path: `${MOCK_CLIENT_ID}/2026-11/sup-inv-1142.pdf`,
    status: "processed",
    filename: "sup-inv-1142-sharma-steels.pdf",
    content_type: "application/pdf",
    size_bytes: 284120,
    created_at: "2026-11-28T09:14:00Z",
  },
  {
    id: "doc-0002-0000-0000-000000000002",
    client_id: MOCK_CLIENT_ID,
    kind: "bank_statement",
    storage_path: `${MOCK_CLIENT_ID}/2026-11/hdfc-nov-2026.csv`,
    status: "processed",
    filename: "hdfc-current-nov-2026.csv",
    content_type: "text/csv",
    size_bytes: 94210,
    created_at: "2026-11-29T11:02:00Z",
  },
  {
    id: "doc-0003-0000-0000-000000000003",
    client_id: MOCK_CLIENT_ID,
    kind: "invoice",
    storage_path: `${MOCK_CLIENT_ID}/2026-11/freight-bill-409.jpg`,
    status: "processing",
    filename: "freight-bill-409-scan.jpg",
    content_type: "image/jpeg",
    size_bytes: 612480,
    created_at: "2026-12-01T08:40:00Z",
  },
  {
    id: "doc-0004-0000-0000-000000000004",
    client_id: MOCK_CLIENT_ID,
    kind: "other",
    storage_path: `${MOCK_CLIENT_ID}/2026-11/corrupted-receipt.png`,
    status: "failed",
    filename: "blurry-thermal-receipt.png",
    content_type: "image/png",
    size_bytes: 18420,
    created_at: "2026-12-01T08:52:00Z",
  },
];

export const INITIAL_MOCK_TASKS: readonly TaskRecord[] = [
  {
    id: "tsk-2026-11-close",
    client_id: MOCK_CLIENT_ID,
    type: "monthly_close",
    status: "waiting_approval",
    period: "2026-11",
    message:
      "Close November 2026 books, reconcile HDFC statement, and prepare GST draft.",
    document_ids: [
      "doc-0001-0000-0000-000000000001",
      "doc-0002-0000-0000-000000000002",
      "doc-0003-0000-0000-000000000003",
    ],
    summary:
      "Bookkeeping verified 28 of 30 entries (₹14,82,500.00 sales, ₹8,41,200.00 expenses). Two items paused for human confirmation.",
    created_at: "2026-12-01T09:00:00Z",
    updated_at: "2026-12-01T09:04:15Z",
  },
  {
    id: "tsk-2026-11-gst",
    client_id: MOCK_CLIENT_ID,
    type: "gst_return_prep",
    status: "running",
    period: "2026-11",
    message:
      "Compute November 2026 GSTR-3B output tax and eligible ITC via LedgerReader.",
    document_ids: ["doc-0001-0000-0000-000000000001"],
    summary: "Tax agent validating HSN summary and blocked credit rules.",
    created_at: "2026-12-01T09:12:00Z",
    updated_at: "2026-12-01T09:13:02Z",
  },
  {
    id: "tsk-2026-10-close",
    client_id: MOCK_CLIENT_ID,
    type: "monthly_close",
    status: "completed",
    period: "2026-10",
    message: "Close October 2026 monthly ledger and record simulated GSTR-3B filing.",
    document_ids: [],
    summary:
      "October 2026 Monthly Close completed and independently verified. Net profit ₹4,64,050.00; simulated GST filing logged.",
    created_at: "2026-11-05T10:15:00Z",
    updated_at: "2026-11-05T10:21:40Z",
    simulated_actions: [
      {
        id: "sim-1001",
        organization_id: MOCK_CLIENT_ID,
        task_id: "tsk-2026-10-close",
        kind: "gst_filing",
        payload: {
          period: "2026-10",
          form: "GSTR-3B",
          net_tax_payable_inr: "98420.00",
        },
        status: "simulated_completed",
        created_at: "2026-11-05T10:21:38Z",
      },
    ],
  },
  {
    id: "tsk-2026-11-comp",
    client_id: MOCK_CLIENT_ID,
    type: "compliance_check",
    status: "queued",
    period: "2026-11",
    message: "Refresh statutory calendar due dates for GSTR-1, GSTR-3B, and TDS.",
    document_ids: [],
    created_at: "2026-12-01T09:20:00Z",
  },
];

export const INITIAL_MOCK_REVIEWS: readonly ReviewItem[] = [
  {
    id: "rev-001",
    task_id: "tsk-2026-11-close",
    kind: "low_confidence_invoice",
    summary:
      "Confirm supplier GSTIN and line total (₹48,250.00) on purchase bill SUP-2026-1142 extracted at 0.74 confidence.",
    evidence: {
      document_id: "doc-0001-0000-0000-000000000001",
      invoice_number: "SUP-2026-1142",
      supplier_name: "Sharma Steels & Fabrication",
      extracted_gstin: "29AAACS8811K1Z5",
      taxable_total_inr: "40889.83",
      cgst_inr: "3680.08",
      sgst_inr: "3680.09",
      grand_total_inr: "48250.00",
      field_confidence: 0.74,
      threshold_rule: "key_field_confidence < 0.80",
    },
    suggested_action:
      "Approve supplier GSTIN 29AAACS8811K1Z5 and post ₹48,250.00 purchase journal entry (5010 Purchases + 1200 Input GST).",
    status: "pending",
    decision: null,
    decided_by: null,
    client_name: MOCK_CLIENT_BUSINESS.name,
    created_at: "2026-12-01T09:03:10Z",
  },
  {
    id: "rev-002",
    task_id: "tsk-2026-11-close",
    kind: "unmatched_debit",
    summary:
      "Unmatched HDFC bank debit of ₹18,450.00 (exceeds ₹5,000.00 auto-post limit) to SHARMA LOGISTICS.",
    evidence: {
      document_id: "doc-0002-0000-0000-000000000002",
      bank_date: "2026-11-18",
      narration: "NEFT-HDFC00921-SHARMA LOGISTICS",
      direction: "debit",
      amount_inr: "18450.00",
      threshold_inr: "5000.00",
      match_status: "unmatched",
    },
    suggested_action:
      "Categorize under 5900 Other Expenses (Freight & Logistics) and mark pending vendor bill follow-up.",
    status: "pending",
    decision: null,
    decided_by: null,
    client_name: MOCK_CLIENT_BUSINESS.name,
    created_at: "2026-12-01T09:04:15Z",
  },
];
