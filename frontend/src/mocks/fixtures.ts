import type {
  DocumentResource,
  ReviewItem,
  TaskRecord,
  ClientBusiness,
} from "../types/api";

export const MOCK_CLIENT_ID = "8c9f2a10-4b21-4d30-9f12-100000000001";
export const MOCK_CLIENT_USER_ID = "1a2b3c4d-0001-4000-8000-000000000001";
export const MOCK_REVIEWER_USER_ID = "1a2b3c4d-0002-4000-8000-000000000002";
export const MOCK_ADMIN_USER_ID = "1a2b3c4d-0003-4000-8000-000000000003";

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
    original_filename: "sup-inv-1142-sharma-steels.pdf",
    filename: "sup-inv-1142-sharma-steels.pdf",
    content_type: "application/pdf",
    size_bytes: 284120,
    uploaded_at: "2026-11-28T09:14:00Z",
    created_at: "2026-11-28T09:14:00Z",
  },
  {
    id: "doc-0002-0000-0000-000000000002",
    client_id: MOCK_CLIENT_ID,
    kind: "bank_statement",
    storage_path: `${MOCK_CLIENT_ID}/2026-11/hdfc-nov-2026.csv`,
    status: "processed",
    original_filename: "hdfc-current-nov-2026.csv",
    filename: "hdfc-current-nov-2026.csv",
    content_type: "text/csv",
    size_bytes: 94210,
    uploaded_at: "2026-11-29T11:02:00Z",
    created_at: "2026-11-29T11:02:00Z",
  },
  {
    id: "doc-0003-0000-0000-000000000003",
    client_id: MOCK_CLIENT_ID,
    kind: "invoice",
    storage_path: `${MOCK_CLIENT_ID}/2026-11/freight-bill-409.jpg`,
    status: "processing",
    original_filename: "freight-bill-409-scan.jpg",
    filename: "freight-bill-409-scan.jpg",
    content_type: "image/jpeg",
    size_bytes: 612480,
    uploaded_at: "2026-12-01T08:40:00Z",
    created_at: "2026-12-01T08:40:00Z",
  },
  {
    id: "doc-0004-0000-0000-000000000004",
    client_id: MOCK_CLIENT_ID,
    kind: "other",
    storage_path: `${MOCK_CLIENT_ID}/2026-11/corrupted-receipt.png`,
    status: "failed",
    original_filename: "blurry-thermal-receipt.png",
    filename: "blurry-thermal-receipt.png",
    content_type: "image/png",
    size_bytes: 18420,
    uploaded_at: "2026-12-01T08:52:00Z",
    created_at: "2026-12-01T08:52:00Z",
  },
];

export const INITIAL_MOCK_TASKS: readonly TaskRecord[] = [
  {
    id: "tsk-2026-11-close",
    task_id: "tsk-2026-11-close",
    organization_id: MOCK_CLIENT_ID,
    client_id: MOCK_CLIENT_ID,
    type: "monthly_close",
    status: "waiting_approval",
    idempotency_key: "mock-2026-11-close",
    target_period: "2026-11",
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
    task_id: "tsk-2026-11-gst",
    organization_id: MOCK_CLIENT_ID,
    client_id: MOCK_CLIENT_ID,
    type: "gst_return_prep",
    status: "running",
    idempotency_key: "mock-2026-11-gst",
    target_period: "2026-11",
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
    task_id: "tsk-2026-10-close",
    organization_id: MOCK_CLIENT_ID,
    client_id: MOCK_CLIENT_ID,
    type: "monthly_close",
    status: "completed",
    idempotency_key: "mock-2026-10-close",
    target_period: "2026-10",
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
          net_tax_payable_inr: "145920.00",
          arn_reference: "SIM-AA291126000481",
        },
        status: "simulated_success",
        created_at: "2026-11-05T10:21:35Z",
      },
    ],
  },
];

export const INITIAL_MOCK_REVIEWS: readonly ReviewItem[] = [
  {
    id: "rev-001",
    task_id: "tsk-2026-11-close",
    kind: "low_confidence_invoice",
    summary:
      "Supplier bill sup-inv-1142-sharma-steels.pdf extracted at confidence 0.74 (below 0.80 threshold).",
    evidence: {
      document_id: "doc-0001-0000-0000-000000000001",
      supplier_name: "Sharma Industrial Steels LLP",
      supplier_gstin: "29AAKFS9102R1Z2",
      invoice_number: "SIS/26-27/1142",
      taxable_value: "40889.83",
      igst: "7360.17",
      grand_total: "48250.00",
      field_confidence: 0.74,
      reason: "Handwritten freight line adjustment lowered OCR line-item confidence.",
    },
    suggested_action: "Approve invoice total ₹48,250.00 and post ITC entry to ledger.",
    status: "pending",
    decision: null,
    decided_by: null,
    client_name: "Aarav Industrial Supplies Pvt. Ltd.",
    created_at: "2026-12-01T09:02:10Z",
    updated_at: "2026-12-01T09:02:10Z",
  },
  {
    id: "rev-002",
    task_id: "tsk-2026-11-close",
    kind: "unmatched_bank_transaction",
    summary:
      "Bank debit ₹18,450.00 on 2026-11-18 ('NEFT/HDFC/9910421-LOGISTICS') has no matching invoice.",
    evidence: {
      bank_transaction_id: "btx-9910421",
      date: "2026-11-18",
      narration: "NEFT/HDFC/9910421-LOGISTICS",
      amount: "18450.00",
      direction: "debit",
      candidate_accounts: ["5210 Freight & Forwarding", "5900 Suspense Expense"],
    },
    suggested_action:
      "Classify under 5210 Freight & Forwarding or keep in Suspense pending vendor bill.",
    status: "pending",
    decision: null,
    decided_by: null,
    client_name: "Aarav Industrial Supplies Pvt. Ltd.",
    created_at: "2026-12-01T09:04:05Z",
    updated_at: "2026-12-01T09:04:05Z",
  },
];
