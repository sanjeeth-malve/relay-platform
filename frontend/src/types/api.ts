/**
 * Hand-written RELAY API and Shared Data Contract Types.
 *
 * Derived directly from `docs/DATA_CONTRACTS.md` and `docs/API_INTEGRATION_CONTRACTS.md`.
 * Replace or re-export from `src/types/api.generated.ts` via `npm run gen:api` once
 * the backend exports `docs/contracts/openapi.json`.
 *
 * Conventions (AGENTS.md Section 4 & DATA_CONTRACTS.md Section 1):
 * - Money values: Decimal strings matching `numeric(14,2)` (never `float`). Default currency `INR`.
 * - Dates: ISO-8601 (`YYYY-MM-DD` or UTC `YYYY-MM-DDTHH:MM:SSZ`).
 * - Periods: `"YYYY-MM"`.
 * - IDs: UUID strings.
 */

export type UuidString = string;
export type MoneyString = string;
export type IsoDateString = string;
export type IsoTimestampString = string;
export type AccountingPeriod = string;

export type UserRole = "client" | "reviewer" | "admin";

export type DocumentKind = "invoice" | "bank_statement" | "policy" | "resume" | "other";

export type DocumentStatus = "uploaded" | "processing" | "processed" | "failed";

export type TaskType =
  | "monthly_close"
  | "gst_return_prep"
  | "compliance_check"
  | "insurance_claim"
  | "hiring_shortlist"
  | "support_chat";

export const ALL_TASK_STATUSES = [
  "queued",
  "planning",
  "running",
  "waiting_input",
  "waiting_approval",
  "verifying",
  "completed",
  "failed",
  "cancelled",
] as const;

export type TaskStatus = (typeof ALL_TASK_STATUSES)[number];

export type ReviewStatus = "pending" | "approved" | "rejected" | "modified";
export type ReviewDecisionOutcome = "approved" | "rejected" | "modified";

export type TaskEventName =
  | "task.status"
  | "plan.created"
  | "agent.started"
  | "agent.completed"
  | "agent.handoff"
  | "tool.started"
  | "tool.completed"
  | "review.required"
  | "review.resolved"
  | "verification.completed"
  | "output.ready"
  | "task.failed";

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ApiErrorEnvelope {
  error: ApiErrorBody;
}

export interface PaginationParams {
  limit?: number;
  offset?: number;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

/** `Client` (`docs/DATA_CONTRACTS.md` Section 2) */
export interface ClientBusiness {
  id: UuidString;
  name: string;
  gstin: string | null;
  state_code: string;
  business_type: string;
  filing_frequency: string;
}

/** `GET /api/v1/auth/me` (`docs/API_INTEGRATION_CONTRACTS.md` Section C & CR-005) */
export interface AuthMeResponse {
  user_id: UuidString;
  organization_id: UuidString;
  role: UserRole;
  client: ClientBusiness;
  display_name?: string;
  email?: string;
}

/** `Document` (`docs/DATA_CONTRACTS.md` Section 2 & CR-002) */
export interface DocumentResource {
  id: UuidString;
  client_id: UuidString;
  kind: DocumentKind;
  storage_path: string;
  status: DocumentStatus;
  filename?: string;
  content_type?: string;
  size_bytes?: number;
  created_at?: IsoTimestampString;
}

export interface DocumentDetailResponse extends DocumentResource {
  signed_url?: string;
}

export interface ListDocumentsQuery extends PaginationParams {
  kind?: DocumentKind;
  status?: DocumentStatus;
}

/** `POST /api/v1/tasks` request & response (`docs/API_INTEGRATION_CONTRACTS.md` Section C) */
export interface CreateTaskRequest {
  type: TaskType;
  message?: string;
  document_ids: UuidString[];
  idempotency_key: string;
  period?: AccountingPeriod;
}

export interface CreateTaskResponse {
  task_id: UuidString;
  type: TaskType;
  status: TaskStatus;
  created_at: IsoTimestampString;
}

/** `GET /api/v1/tasks` & `GET /api/v1/tasks/{id}` (CR-003) */
export interface TaskRecord {
  id: UuidString;
  task_id?: UuidString;
  client_id: UuidString;
  type: TaskType;
  status: TaskStatus;
  message?: string | null;
  period?: AccountingPeriod;
  document_ids: UuidString[];
  summary?: string | null;
  output?: Record<string, unknown> | null;
  created_at: IsoTimestampString;
  updated_at?: IsoTimestampString;
  simulated_actions?: SimulatedAction[];
}

export interface ListTasksQuery extends PaginationParams {
  type?: TaskType;
  status?: TaskStatus;
}

export interface CancelTaskResponse {
  task_id: UuidString;
  status: TaskStatus;
  cancelled_at?: IsoTimestampString;
}

/** SSE `task_events` payload (`docs/API_INTEGRATION_CONTRACTS.md` Section D & CR-004) */
export interface TaskEventPayload {
  event_id?: string;
  task_id: UuidString;
  timestamp: IsoTimestampString;
  status?: TaskStatus;
  agent_name?: string;
  tool_name?: string;
  message: string;
  review_item_id?: UuidString;
  plan?: string[];
  data?: Record<string, unknown>;
}

export interface TaskTimelineEvent {
  id: string;
  event: TaskEventName;
  payload: TaskEventPayload;
  receivedAt: IsoTimestampString;
}

/** `ReviewItem` (`docs/DATA_CONTRACTS.md` Section 2 & CR-005) */
export interface ReviewItem {
  id: UuidString;
  task_id: UuidString;
  kind: string;
  summary: string;
  evidence: Record<string, unknown> | unknown[];
  suggested_action: string;
  status: ReviewStatus;
  decision: Record<string, unknown> | null;
  decided_by: UuidString | null;
  client_name?: string;
  created_at?: IsoTimestampString;
  updated_at?: IsoTimestampString;
}

export interface ListReviewsQuery extends PaginationParams {
  status?: ReviewStatus;
  task_id?: UuidString;
}

export interface DecideReviewRequest {
  status: ReviewDecisionOutcome;
  decision?: Record<string, unknown>;
  notes?: string;
}

/** Additional shared contract models (`docs/DATA_CONTRACTS.md` Section 2) */
export interface InvoiceParty {
  name: string;
  gstin: string | null;
  state_code: string | null;
}

export interface InvoiceLine {
  description: string;
  hsn_code: string | null;
  quantity: string;
  unit_price: MoneyString;
  taxable_value: MoneyString;
  gst_rate: MoneyString;
  cgst: MoneyString;
  sgst: MoneyString;
  igst: MoneyString;
}

export interface Invoice {
  id: UuidString;
  client_id: UuidString;
  document_id: UuidString;
  direction: "sales" | "purchase";
  invoice_number: string;
  invoice_date: IsoDateString;
  period: AccountingPeriod;
  supplier: InvoiceParty;
  buyer: InvoiceParty;
  place_of_supply: string | null;
  lines: InvoiceLine[];
  taxable_total: MoneyString;
  cgst_total: MoneyString;
  sgst_total: MoneyString;
  igst_total: MoneyString;
  grand_total: MoneyString;
  field_confidence: number;
  validation_status: "valid" | "invalid" | "needs_review";
  validation_issues: string[];
}

export interface BankTransaction {
  id: UuidString;
  client_id: UuidString;
  date: IsoDateString;
  narration: string;
  direction: "debit" | "credit";
  amount: MoneyString;
  balance: MoneyString | null;
  matched_invoice_id: UuidString | null;
  match_status: "matched" | "unmatched" | "suspicious";
}

export interface LedgerEntry {
  id: UuidString;
  journal_id: UuidString;
  client_id: UuidString;
  entry_date: IsoDateString;
  period: AccountingPeriod;
  account_code: string;
  debit: MoneyString;
  credit: MoneyString;
  source_type: string;
  source_id: UuidString;
  memo: string;
}

export interface GstAmountBreakdown {
  cgst: MoneyString;
  sgst: MoneyString;
  igst: MoneyString;
  total: MoneyString;
}

export interface GstReturnDraft {
  client_id: UuidString;
  period: AccountingPeriod;
  outward_summary: Record<string, unknown>;
  output_tax: GstAmountBreakdown;
  itc_claimed: GstAmountBreakdown;
  blocked_itc: Array<{
    invoice_id: UuidString;
    reason: string;
    amount: MoneyString;
  }>;
  tax_payable: GstAmountBreakdown;
  status: "draft" | "awaiting_approval" | "approved" | "filed_simulated";
  explanation: string;
}

export interface Obligation {
  id: UuidString;
  client_id: UuidString;
  kind: string;
  period: AccountingPeriod;
  due_date: IsoDateString;
  status: "upcoming" | "due_soon" | "overdue" | "done";
  source_rule_id: string;
}

export interface SimulatedAction {
  id: UuidString;
  organization_id: UuidString;
  task_id: UuidString;
  kind: string;
  payload: Record<string, unknown>;
  status: string;
  created_at: IsoTimestampString;
}
