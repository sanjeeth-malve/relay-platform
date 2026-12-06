/**
 * Canonical RELAY Frontend API and Shared Data Contract Types.
 *
 * Wire models are derived directly from `src/types/api.generated.ts` (generated from
 * `docs/contracts/openapi.json` via `npm run gen:api`).
 *
 * Conventions (AGENTS.md Section 4 & DATA_CONTRACTS.md Section 1):
 * - Money values: Decimal strings matching `numeric(14,2)` (never `float`). Default currency `INR`.
 * - Dates: ISO-8601 (`YYYY-MM-DD` or UTC `YYYY-MM-DDTHH:MM:SSZ`).
 * - Periods: `"YYYY-MM"`.
 * - IDs: UUID strings.
 */

import type { components, paths } from "./api.generated";

export type { components, paths };

export type UuidString = string;
export type MoneyString = string;
export type IsoDateString = string;
export type IsoTimestampString = string;
export type AccountingPeriod = string;

export type UserRole = components["schemas"]["Role"];
export type DocumentKind = components["schemas"]["DocumentKind"];
export type SupportedDocumentKind = components["schemas"]["SupportedDocumentKind"];
export type DocumentStatus = components["schemas"]["DocumentStatus"];
export type TaskType = components["schemas"]["TaskType"];
export type SupportedTaskType = components["schemas"]["SupportedTaskType"];
export type TaskStatus = components["schemas"]["TaskStatus"];
export type ReviewStatus = components["schemas"]["ReviewStatus"];
export type ReviewLifecycleStatus = components["schemas"]["ReviewLifecycleStatus"];
export type ReviewDecisionOutcome = components["schemas"]["ReviewDecision"]["status"];

export const ALL_USER_ROLES = [
  "client",
  "reviewer",
  "admin",
] as const satisfies readonly UserRole[];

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
] as const satisfies readonly TaskStatus[];

export const PAUSED_TASK_STATUSES = [
  "waiting_input",
  "waiting_approval",
] as const satisfies readonly TaskStatus[];

export const TERMINAL_TASK_STATUSES = [
  "completed",
  "failed",
  "cancelled",
] as const satisfies readonly TaskStatus[];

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

/** OpenAPI wire contracts (`docs/contracts/openapi.json`) */
export type HealthResponse = components["schemas"]["HealthResponse"];
export type ClientBusiness = components["schemas"]["Client"];
export type AuthMeOut = components["schemas"]["AuthMeOut"];
export type BusinessProfileUpdateRequest =
  components["schemas"]["BusinessProfileUpdateRequest"];
export type BusinessProfileUpdateOut = components["schemas"]["BusinessProfileUpdateOut"];
export type DocumentOut = components["schemas"]["DocumentOut"];
export type TaskCreateWireRequest = components["schemas"]["TaskCreate"];
export type TaskOut = components["schemas"]["TaskOut"];
export type TaskDetailOut = components["schemas"]["TaskDetailOut"];
export type TaskListResponse = components["schemas"]["TaskListResponse"];
export type TaskAgentRunOut = components["schemas"]["TaskAgentRunOut"];
export type TaskToolExecutionOut = components["schemas"]["TaskToolExecutionOut"];
export type ReviewItemOut = components["schemas"]["ReviewItem"];
export type ReviewDetailOut = components["schemas"]["ReviewDetailOut"];
export type ReviewDetailBundleOut = components["schemas"]["ReviewDetailBundleOut"];
export type ReviewQueuePageOut = components["schemas"]["ReviewQueuePageOut"];
export type ReviewEvidenceOut = components["schemas"]["ReviewEvidenceOut"];
export type ReviewProposalVersionOut = components["schemas"]["ReviewProposalVersionOut"];
export type ReviewInformationRequestOut =
  components["schemas"]["ReviewInformationRequestOut"];
export type ReviewHistoryResponse = components["schemas"]["ReviewHistoryResponse"];
export type ReviewApproveRequest = components["schemas"]["ReviewApproveRequest"];
export type ReviewRejectRequest = components["schemas"]["ReviewRejectRequest"];
export type ReviewClaimRequest = components["schemas"]["ReviewClaimRequest"];
export type ReviewReleaseRequest = components["schemas"]["ReviewReleaseRequest"];
export type ReviewReassignRequest = components["schemas"]["ReviewReassignRequest"];
export type ReviewRequestChangesInput =
  components["schemas"]["ReviewRequestChangesInput"];
export type ReviewChangeFieldSpec = components["schemas"]["ReviewChangeFieldSpec"];
export type ReviewRequestInfoInput = components["schemas"]["ReviewRequestInfoInput"];
export type ReviewRespondInfoInput = components["schemas"]["ReviewRespondInfoInput"];
export type ReviewCategory = components["schemas"]["ReviewCategory"];
export type ReviewRiskLevel = components["schemas"]["ReviewRiskLevel"];
export type ReviewListResponse = components["schemas"]["ReviewListResponse"];
export type ReviewDecisionWireRequest = components["schemas"]["ReviewDecision"];

/** Phase 11D Self-Service Onboarding OpenAPI wire contracts */
export type OnboardingLifecycleState = components["schemas"]["OnboardingLifecycleState"];
export type OnboardingRegistrationStatus =
  components["schemas"]["OnboardingRegistrationStatus"];
export type OnboardingBusinessType = components["schemas"]["BusinessTypeOption"];
export type OnboardingBusinessConstitution =
  components["schemas"]["BusinessConstitution"];
export type OnboardingAccountingBasis = components["schemas"]["AccountingBasis"];
export type OnboardingFilingFrequency =
  components["schemas"]["OnboardingFilingFrequency"];
export type OnboardingAddressInput = components["schemas"]["AddressInput"];
export type OnboardingAddressDraftInput = components["schemas"]["AddressDraftInput"];
export type RegistrationDraftUpsertRequest =
  components["schemas"]["RegistrationDraftUpsertRequest"];
export type RegistrationSubmitRequest =
  components["schemas"]["RegistrationSubmitRequest"];
export type OnboardingRegistrationOut =
  components["schemas"]["OnboardingRegistrationOut"];
export type OnboardingStatusOut = components["schemas"]["OnboardingStatusOut"];
export type OnboardingSubmitResponse = components["schemas"]["OnboardingSubmitResponse"];
export type OnboardingRecoveryResponse =
  components["schemas"]["OnboardingRecoveryResponse"];
export type OnboardingLogoUploadOut = components["schemas"]["OnboardingLogoUploadOut"];

/** Bookkeeping & Reconciliation OpenAPI wire contracts */
export type BookkeepingDocType = components["schemas"]["BookkeepingDocType"];
export type ExtractionStatus = components["schemas"]["ExtractionStatus"];
export type ExtractionValidationStatus =
  components["schemas"]["ExtractionValidationStatus"];
export type DocumentExtractionOut = components["schemas"]["DocumentExtractionOut"];
export type DocumentIntelligenceResult =
  components["schemas"]["DocumentIntelligenceResult"];
export type ExtractionCorrectionRequest =
  components["schemas"]["ExtractionCorrectionRequest"];
export type FinancialPeriodCreate = components["schemas"]["FinancialPeriodCreate"];
export type FinancialPeriodOut = components["schemas"]["FinancialPeriodOut"];
export type FinancialPeriodStatus = components["schemas"]["FinancialPeriodStatus"];
export type MonthlyClosePeriodSummary =
  components["schemas"]["MonthlyClosePeriodSummary"];
export type MonthlyCloseRunResult = components["schemas"]["MonthlyCloseRunResult"];
export type MonthlyCloseApiRunRequest =
  components["schemas"]["MonthlyCloseApiRunRequest"];
export type AccountType = components["schemas"]["AccountType"];
export type AccountCreate = components["schemas"]["AccountCreate"];
export type AccountUpdate = components["schemas"]["AccountUpdate"];
export type AccountOut = components["schemas"]["AccountOut"];
export type PartyType = components["schemas"]["PartyType"];
export type AccountingPartyCreate = components["schemas"]["AccountingPartyCreate"];
export type AccountingPartyUpdate = components["schemas"]["AccountingPartyUpdate"];
export type AccountingPartyOut = components["schemas"]["AccountingPartyOut"];
export type AccountingInvoiceWorkflowStatus =
  components["schemas"]["AccountingInvoiceWorkflowStatus"];
export type InvoiceDocumentKind = components["schemas"]["InvoiceDocumentKind"];
export type AccountingInvoiceLineInput =
  components["schemas"]["AccountingInvoiceLineInput"];
export type AccountingInvoiceCreate = components["schemas"]["AccountingInvoiceCreate"];
export type AccountingInvoiceCorrectionRequest =
  components["schemas"]["AccountingInvoiceCorrectionRequest"];
export type AccountingInvoiceFromExtractionRequest =
  components["schemas"]["AccountingInvoiceFromExtractionRequest"];
export type AccountingInvoiceOut = components["schemas"]["AccountingInvoiceOut"];
export type InvoicePostResult = components["schemas"]["InvoicePostResult"];
export type ExpenseClassification = components["schemas"]["ExpenseClassification"];
export type ExpenseWorkflowStatus = components["schemas"]["ExpenseWorkflowStatus"];
export type ExpenseCreate = components["schemas"]["ExpenseCreate"];
export type ExpenseFromExtractionRequest =
  components["schemas"]["ExpenseFromExtractionRequest"];
export type ExpenseApproveRequest = components["schemas"]["ExpenseApproveRequest"];
export type ExpenseOut = components["schemas"]["ExpenseOut"];
export type ExpensePostResult = components["schemas"]["ExpensePostResult"];
export type JournalStatus = components["schemas"]["JournalStatus"];
export type JournalSourceType = components["schemas"]["JournalSourceType"];
export type JournalLineInput = components["schemas"]["JournalLineInput"];
export type JournalEntryCreate = components["schemas"]["JournalEntryCreate"];
export type JournalEntryUpdate = components["schemas"]["JournalEntryUpdate"];
export type JournalEntryOut = components["schemas"]["JournalEntryOut"];
export type GeneralLedgerOut = components["schemas"]["GeneralLedgerOut"];
export type GeneralLedgerRowOut = components["schemas"]["GeneralLedgerRowOut"];
export type TrialBalanceOut = components["schemas"]["TrialBalanceOut"];
export type TrialBalanceRowOut = components["schemas"]["TrialBalanceRowOut"];
export type BankAccountCreate = components["schemas"]["BankAccountCreate"];
export type BankAccountUpdate = components["schemas"]["BankAccountUpdate"];
export type BankAccountOut = components["schemas"]["BankAccountOut"];
export type BankStatementImportResult =
  components["schemas"]["BankStatementImportResult"];
export type BankTransactionMatchStatus =
  components["schemas"]["BankTransactionMatchStatus"];
export type BankTransactionOut = components["schemas"]["BankTransactionOut"];
export type MatchTargetType = components["schemas"]["MatchTargetType"];
export type ManualMatchCreateRequest = components["schemas"]["ManualMatchCreateRequest"];
export type ManualMatchResult = components["schemas"]["ManualMatchResult"];
export type MatchRunRequest = components["schemas"]["MatchRunRequest"];
export type MatchRunResult = components["schemas"]["MatchRunResult"];
export type ReconciliationSessionCreate =
  components["schemas"]["ReconciliationSessionCreate"];
export type ReconciliationSessionOut = components["schemas"]["ReconciliationSessionOut"];
export type ReconciliationReportOut = components["schemas"]["ReconciliationReportOut"];
export type BankAdjustmentSuggestionOut =
  components["schemas"]["BankAdjustmentSuggestionOut"];
export type ProposeAdjustmentResult = components["schemas"]["ProposeAdjustmentResult"];
export type BankAdjustmentApproveResult =
  components["schemas"]["BankAdjustmentApproveResult"];
export type BookkeepingAuditEventOut = components["schemas"]["BookkeepingAuditEventOut"];
export type BookkeepingReviewItemOut = components["schemas"]["BookkeepingReviewItemOut"];
export type BookkeepingReviewDecisionRequest =
  components["schemas"]["BookkeepingReviewDecisionRequest"];
export type FinancialReportType = components["schemas"]["FinancialReportType"];
export type ReportExportFormat = components["schemas"]["ReportExportFormat"];
export type ReportBasisMetadata = components["schemas"]["ReportBasisMetadata"];
export type StatementLineItemOut = components["schemas"]["StatementLineItemOut"];
export type UnclassifiedAccountDisclosure =
  components["schemas"]["UnclassifiedAccountDisclosure"];
export type ProfitAndLossReportOut = components["schemas"]["ProfitAndLossReportOut"];
export type BalanceSheetReportOut = components["schemas"]["BalanceSheetReportOut"];
export type ExtendedTrialBalanceRowOut =
  components["schemas"]["ExtendedTrialBalanceRowOut"];
export type ExtendedTrialBalanceReportOut =
  components["schemas"]["ExtendedTrialBalanceReportOut"];
export type CashFlowItemOut = components["schemas"]["CashFlowItemOut"];
export type CashFlowStatementOut = components["schemas"]["CashFlowStatementOut"];
export type GeneralLedgerReportOut = components["schemas"]["GeneralLedgerReportOut"];
export type GstPartySummaryOut = components["schemas"]["GstPartySummaryOut"];
export type GstSummaryReportOut = components["schemas"]["GstSummaryReportOut"];

/** `GET /api/v1/auth/me` normalized response (real backend returns `AuthMeOut`) */
export interface AuthMeResponse extends AuthMeOut {
  display_name?: string;
  email?: string;
}

/** Normalized `DocumentOut` with safe legacy aliases populated by endpoints layer */
export interface DocumentResource extends DocumentOut {
  filename?: string;
  created_at?: IsoTimestampString;
}

export interface DocumentDetailResponse extends DocumentResource {
  signed_url?: string;
}

export interface ListDocumentsQuery extends PaginationParams {
  kind?: DocumentKind;
  status?: DocumentStatus;
}

/** Client-side input accepted by `createTask`; wire body strictly matches `TaskCreate` */
export interface CreateTaskRequest extends TaskCreateWireRequest {
  period?: AccountingPeriod;
}

export interface CreateTaskResponse extends TaskOut {
  task_id: UuidString;
}

/** Normalized `TaskOut` / `TaskDetailOut` for UI consumption */
export interface TaskRecord {
  id: UuidString;
  task_id?: UuidString;
  organization_id: UuidString;
  client_id?: UuidString;
  type: TaskType;
  status: TaskStatus;
  message?: string | null;
  idempotency_key: string;
  target_period?: string | null;
  period?: AccountingPeriod | null;
  document_ids: UuidString[];
  summary?: string | null;
  plan?: Record<string, unknown> | null;
  summary_output?: Record<string, unknown> | null;
  output?: Record<string, unknown> | null;
  error_code?: string | null;
  error_message?: string | null;
  attempt_count?: number;
  cancel_requested?: boolean;
  created_at: IsoTimestampString;
  updated_at?: IsoTimestampString | null;
  simulated_actions?: SimulatedAction[];
}

export interface ListTasksQuery extends PaginationParams {
  type?: TaskType;
  status?: TaskStatus;
  organization_id?: UuidString;
}

export interface CancelTaskResponse extends TaskOut {
  task_id: UuidString;
  cancelled_at?: IsoTimestampString;
}

/** Exact backend SSE `TaskEvent` JSON payload (`backend/schemas/shared/tasks.py`) */
export interface BackendTaskEventEnvelope {
  id: number | string;
  task_id: UuidString;
  type: TaskEventName;
  data: Record<string, unknown>;
  created_at: IsoTimestampString;
}

/** Normalized event data extracted from `BackendTaskEventEnvelope.data` (or legacy mock) */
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
  task_id: UuidString;
  type: TaskEventName;
  data: Record<string, unknown>;
  created_at: IsoTimestampString;
  /** Compatibility aliases for UI components */
  event: TaskEventName;
  payload: TaskEventPayload;
  receivedAt: IsoTimestampString;
}

/** `ReviewItem` normalized cleanly for UI + strict OpenAPI compatibility */
export interface ReviewItem extends ReviewItemOut {
  client_name?: string;
  created_at?: IsoTimestampString;
  updated_at?: IsoTimestampString;
}

export interface ListReviewsQuery extends PaginationParams {
  status?: ReviewLifecycleStatus | ReviewStatus;
  task_id?: UuidString;
  organization_id?: UuidString;
}

export interface DecideReviewRequest {
  status: ReviewDecisionOutcome;
  decision?: Record<string, unknown> | null;
  notes?: string;
}

/** Additional shared bookkeeping contract helpers */
export interface SimulatedAction {
  id: UuidString;
  organization_id: UuidString;
  task_id: UuidString;
  kind: string;
  payload: Record<string, unknown>;
  status: string;
  created_at: IsoTimestampString;
}

/** Phase 10 Tax & Indian GST compliance generated API contract aliases */
export type GstReturnType = components["schemas"]["GstReturnType"];
export type TaxFilingWorkflowStatus = components["schemas"]["TaxFilingWorkflowStatus"];
export type DiscrepancySeverity = components["schemas"]["DiscrepancySeverity"];
export type DiscrepancyResolutionStatus =
  components["schemas"]["DiscrepancyResolutionStatus"];
export type FilingAttemptStatus = components["schemas"]["FilingAttemptStatus"];
export type FilingDispatchState = components["schemas"]["FilingDispatchState"];
export type ExternalGstr2bRecord = components["schemas"]["ExternalGstr2bRecord"];
export type TaxPeriodOut = components["schemas"]["TaxPeriodOut"];
export type GstPeriodListResponse = components["schemas"]["GstPeriodListResponse"];
export type GstReadinessOut = components["schemas"]["GstReadinessOut"];
export type GstValidationIssue = components["schemas"]["GstValidationIssue"];
export type GstValidationReport = components["schemas"]["GstValidationReport"];
export type Gstr1PayloadOut = components["schemas"]["Gstr1PayloadOut"];
export type Gstr3bPayloadOut = components["schemas"]["Gstr3bPayloadOut"];
export type TaxReturnDraftOut = components["schemas"]["TaxReturnDraftOut"];
export type GstReturnDraftListResponse =
  components["schemas"]["GstReturnDraftListResponse"];
export type TaxReturnVersionOut = components["schemas"]["TaxReturnVersionOut"];
export type GstReturnVersionListResponse =
  components["schemas"]["GstReturnVersionListResponse"];
export type TaxDiscrepancyOut = components["schemas"]["TaxDiscrepancyOut"];
export type TaxReconciliationOut = components["schemas"]["TaxReconciliationOut"];
export type TaxFilingAttemptOut = components["schemas"]["TaxFilingAttemptOut"];
export type GstPeriodSummaryResponse = components["schemas"]["GstPeriodSummaryResponse"];
export type TaxReturnPreparationRequest =
  components["schemas"]["TaxReturnPreparationRequest"];
export type GstReconciliationRunRequest =
  components["schemas"]["GstReconciliationRunRequest"];
export type TaxDiscrepancyResolveRequest =
  components["schemas"]["TaxDiscrepancyResolveRequest"];
export type GstRequestApprovalRequest =
  components["schemas"]["GstRequestApprovalRequest"];
export type GstRequestApprovalResponse =
  components["schemas"]["GstRequestApprovalResponse"];
export type TaxSubmitReturnRequest = components["schemas"]["TaxSubmitReturnRequest"];
export type GstFilingSubmitResponse = components["schemas"]["GstFilingSubmitResponse"];
export type GstFilingPollResponse = components["schemas"]["GstFilingPollResponse"];
export type TaxAcknowledgementOut = components["schemas"]["TaxAcknowledgementOut"];

/** User profile, avatar, and Bookkeeping/GST preference contract aliases */
export type GstReturnViewPreference =
  components["schemas"]["UserPreferences"]["default_gst_return_view"];
export type UserPreferences = components["schemas"]["UserPreferences"];
export type UserPreferencesUpdate = components["schemas"]["UserPreferencesUpdate"];
export type ProfileUpdateRequest = components["schemas"]["ProfileUpdateRequest"];
export type UserProfileOut = components["schemas"]["UserProfileOut"];
export type AvatarUploadOut = components["schemas"]["AvatarUploadOut"];

/** Identity, Membership & Reviewer Invitation OpenAPI wire contracts (Phase 1–5) */
export type BusinessRole = components["schemas"]["BusinessRole"];
export type ReviewerPermission = components["schemas"]["ReviewerPermission"];
export type MembershipStatus = components["schemas"]["MembershipStatus"];
export type WorkspaceType = components["schemas"]["WorkspaceType"];
export type AccountAuthState = components["schemas"]["AccountAuthState"];
export type OrganizationMembership = components["schemas"]["OrganizationMembership"];
export type InvitationStatus = components["schemas"]["InvitationStatus"];
export type InvitationDeliveryStatus = components["schemas"]["InvitationDeliveryStatus"];
export type InvitationCreateRequest = components["schemas"]["InvitationCreateRequest"];
export type InvitationTokenRequest = components["schemas"]["InvitationTokenRequest"];
export type InvitationAcceptRequest = components["schemas"]["InvitationAcceptRequest"];
export type InvitationFlowRedeemRequest =
  components["schemas"]["InvitationFlowRedeemRequest"];
export type InvitationAuthFlowCreateOut =
  components["schemas"]["InvitationAuthFlowCreateOut"];
export type InvitationAuthFlowRedeemOut =
  components["schemas"]["InvitationAuthFlowRedeemOut"];
export type OrganizationInvitationOut =
  components["schemas"]["OrganizationInvitationOut"];
export type InvitationListOut = components["schemas"]["InvitationListOut"];
export type InvitationInspectOut = components["schemas"]["InvitationInspectOut"];
export type InvitationAcceptOut = components["schemas"]["InvitationAcceptOut"];
