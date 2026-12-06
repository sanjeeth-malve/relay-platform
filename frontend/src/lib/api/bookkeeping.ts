import type {
  AccountCreate,
  AccountOut,
  AccountType,
  AccountUpdate,
  AccountingInvoiceCorrectionRequest,
  AccountingInvoiceCreate,
  AccountingInvoiceFromExtractionRequest,
  AccountingInvoiceOut,
  AccountingInvoiceWorkflowStatus,
  AccountingPartyCreate,
  AccountingPartyOut,
  AccountingPartyUpdate,
  BalanceSheetReportOut,
  BankAccountCreate,
  BankAccountOut,
  BankAccountUpdate,
  BankAdjustmentApproveResult,
  BankAdjustmentSuggestionOut,
  BankStatementImportResult,
  BankTransactionMatchStatus,
  BankTransactionOut,
  CashFlowStatementOut,
  DocumentExtractionOut,
  DocumentIntelligenceResult,
  ExpenseApproveRequest,
  ExpenseCreate,
  ExpenseFromExtractionRequest,
  ExpenseOut,
  ExpensePostResult,
  ExpenseWorkflowStatus,
  ExtendedTrialBalanceReportOut,
  ExtractionCorrectionRequest,
  FinancialPeriodCreate,
  FinancialPeriodOut,
  FinancialReportType,
  GeneralLedgerOut,
  GeneralLedgerReportOut,
  GstSummaryReportOut,
  InvoicePostResult,
  JournalEntryCreate,
  JournalEntryOut,
  JournalEntryUpdate,
  JournalSourceType,
  JournalStatus,
  ManualMatchCreateRequest,
  ManualMatchResult,
  MatchRunRequest,
  MatchRunResult,
  MonthlyCloseApiRunRequest,
  MonthlyClosePeriodSummary,
  MonthlyCloseRunResult,
  PaginatedResponse,
  PartyType,
  ProfitAndLossReportOut,
  ProposeAdjustmentResult,
  ReconciliationReportOut,
  ReconciliationSessionCreate,
  ReconciliationSessionOut,
  ReportExportFormat,
  TrialBalanceOut,
  BookkeepingAuditEventOut,
  BookkeepingReviewDecisionRequest,
  BookkeepingReviewItemOut,
} from "../../types/api";
import { apiFetchJson, apiUploadMultipart, buildApiEndpointUrl } from "./client";
import { buildAuthHeaders, notifyUnauthorizedResponse } from "./config";
import { parseApiErrorEnvelope } from "./errors";
import type { ApiCallOverrides } from "./endpoints";

type OrgScoped = ApiCallOverrides & { organizationId?: string };

// ── Extractions ────────────────────────────────────────────────────────────────

export async function extractBookkeepingDocument(
  documentId: string,
  payload: Record<string, unknown> = {},
  overrides: OrgScoped = {},
): Promise<DocumentIntelligenceResult> {
  return apiFetchJson<DocumentIntelligenceResult>({
    path: `/api/v1/bookkeeping/documents/${encodeURIComponent(documentId)}/extract`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function listDocumentExtractions(
  documentId: string,
  query: { limit?: number; offset?: number } = {},
  overrides: OrgScoped = {},
): Promise<DocumentExtractionOut[]> {
  return apiFetchJson<DocumentExtractionOut[]>({
    path: `/api/v1/bookkeeping/documents/${encodeURIComponent(documentId)}/extractions`,
    method: "GET",
    query: {
      limit: query.limit,
      offset: query.offset,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function correctDocumentExtraction(
  extractionId: string,
  payload: ExtractionCorrectionRequest,
  overrides: OrgScoped = {},
): Promise<DocumentExtractionOut> {
  return apiFetchJson<DocumentExtractionOut>({
    path: `/api/v1/bookkeeping/extractions/${encodeURIComponent(extractionId)}/correct`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

// ── Financial Periods & Monthly Close ──────────────────────────────────────────

export async function listFinancialPeriods(
  overrides: OrgScoped = {},
): Promise<FinancialPeriodOut[]> {
  return apiFetchJson<FinancialPeriodOut[]>({
    path: "/api/v1/bookkeeping/periods",
    method: "GET",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function createFinancialPeriod(
  payload: FinancialPeriodCreate,
  overrides: OrgScoped = {},
): Promise<FinancialPeriodOut> {
  return apiFetchJson<FinancialPeriodOut>({
    path: "/api/v1/bookkeeping/periods",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function closeFinancialPeriod(
  periodId: string,
  overrides: OrgScoped = {},
): Promise<FinancialPeriodOut> {
  return apiFetchJson<FinancialPeriodOut>({
    path: `/api/v1/bookkeeping/periods/${encodeURIComponent(periodId)}/close`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function reopenFinancialPeriod(
  periodId: string,
  reason: string,
  overrides: OrgScoped = {},
): Promise<FinancialPeriodOut> {
  return apiFetchJson<FinancialPeriodOut>({
    path: `/api/v1/bookkeeping/periods/${encodeURIComponent(periodId)}/reopen`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: { reason },
    ...overrides,
  });
}

export async function getMonthlyCloseStatus(
  period: string,
  query: { currency?: string } = {},
  overrides: OrgScoped = {},
): Promise<MonthlyClosePeriodSummary> {
  return apiFetchJson<MonthlyClosePeriodSummary>({
    path: `/api/v1/bookkeeping/periods/${encodeURIComponent(period)}/close-status`,
    method: "GET",
    query: {
      currency: query.currency,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function runMonthlyClose(
  period: string,
  payload: Partial<MonthlyCloseApiRunRequest> = {},
  overrides: OrgScoped = {},
): Promise<MonthlyCloseRunResult> {
  return apiFetchJson<MonthlyCloseRunResult>({
    path: `/api/v1/bookkeeping/periods/${encodeURIComponent(period)}/monthly-close`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

// ── Chart of Accounts ──────────────────────────────────────────────────────────

export async function listAccounts(
  query: { account_type?: AccountType; active_only?: boolean } = {},
  overrides: OrgScoped = {},
): Promise<AccountOut[]> {
  return apiFetchJson<AccountOut[]>({
    path: "/api/v1/bookkeeping/accounts",
    method: "GET",
    query: {
      account_type: query.account_type,
      active_only:
        query.active_only !== undefined ? String(query.active_only) : undefined,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function seedDefaultAccounts(
  currency = "INR",
  overrides: OrgScoped = {},
): Promise<AccountOut[]> {
  return apiFetchJson<AccountOut[]>({
    path: "/api/v1/bookkeeping/accounts/seed-default",
    method: "POST",
    query: { currency, organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function createAccount(
  payload: AccountCreate,
  overrides: OrgScoped = {},
): Promise<AccountOut> {
  return apiFetchJson<AccountOut>({
    path: "/api/v1/bookkeeping/accounts",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function updateAccount(
  accountId: string,
  payload: AccountUpdate,
  overrides: OrgScoped = {},
): Promise<AccountOut> {
  return apiFetchJson<AccountOut>({
    path: `/api/v1/bookkeeping/accounts/${encodeURIComponent(accountId)}`,
    method: "PATCH",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function deleteAccount(
  accountId: string,
  overrides: OrgScoped = {},
): Promise<void> {
  await apiFetchJson<null>({
    path: `/api/v1/bookkeeping/accounts/${encodeURIComponent(accountId)}`,
    method: "DELETE",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

// ── Customers & Suppliers (Parties) ────────────────────────────────────────────

export async function listParties(
  query: { party_type?: PartyType; active_only?: boolean } = {},
  overrides: OrgScoped = {},
): Promise<AccountingPartyOut[]> {
  return apiFetchJson<AccountingPartyOut[]>({
    path: "/api/v1/bookkeeping/parties",
    method: "GET",
    query: {
      party_type: query.party_type,
      active_only:
        query.active_only !== undefined ? String(query.active_only) : undefined,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function createParty(
  payload: AccountingPartyCreate,
  overrides: OrgScoped = {},
): Promise<AccountingPartyOut> {
  return apiFetchJson<AccountingPartyOut>({
    path: "/api/v1/bookkeeping/parties",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function updateParty(
  partyId: string,
  payload: AccountingPartyUpdate,
  overrides: OrgScoped = {},
): Promise<AccountingPartyOut> {
  return apiFetchJson<AccountingPartyOut>({
    path: `/api/v1/bookkeeping/parties/${encodeURIComponent(partyId)}`,
    method: "PATCH",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function postPartyOpeningBalance(
  partyId: string,
  overrides: OrgScoped = {},
): Promise<JournalEntryOut> {
  return apiFetchJson<JournalEntryOut>({
    path: `/api/v1/bookkeeping/parties/${encodeURIComponent(partyId)}/post-opening-balance`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

// ── Invoices ───────────────────────────────────────────────────────────────────

export async function listAccountingInvoices(
  query: {
    period?: string;
    direction?: string;
    workflow_status?: AccountingInvoiceWorkflowStatus;
    currency?: string;
    limit?: number;
    offset?: number;
  } = {},
  overrides: OrgScoped = {},
): Promise<PaginatedResponse<AccountingInvoiceOut>> {
  return apiFetchJson<PaginatedResponse<AccountingInvoiceOut>>({
    path: "/api/v1/bookkeeping/invoices",
    method: "GET",
    query: {
      ...query,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function createAccountingInvoice(
  payload: AccountingInvoiceCreate,
  overrides: OrgScoped = {},
): Promise<AccountingInvoiceOut> {
  return apiFetchJson<AccountingInvoiceOut>({
    path: "/api/v1/bookkeeping/invoices",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function createInvoiceFromExtraction(
  payload: AccountingInvoiceFromExtractionRequest,
  overrides: OrgScoped = {},
): Promise<AccountingInvoiceOut> {
  return apiFetchJson<AccountingInvoiceOut>({
    path: "/api/v1/bookkeeping/invoices/from-extraction",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function correctAccountingInvoice(
  invoiceId: string,
  payload: AccountingInvoiceCorrectionRequest,
  overrides: OrgScoped = {},
): Promise<AccountingInvoiceOut> {
  return apiFetchJson<AccountingInvoiceOut>({
    path: `/api/v1/bookkeeping/invoices/${encodeURIComponent(invoiceId)}/correct`,
    method: "PATCH",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function getAccountingInvoice(
  invoiceId: string,
  overrides: OrgScoped = {},
): Promise<AccountingInvoiceOut> {
  return apiFetchJson<AccountingInvoiceOut>({
    path: `/api/v1/bookkeeping/invoices/${encodeURIComponent(invoiceId)}`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function revalidateAccountingInvoice(
  invoiceId: string,
  overrides: OrgScoped = {},
): Promise<AccountingInvoiceOut> {
  return apiFetchJson<AccountingInvoiceOut>({
    path: `/api/v1/bookkeeping/invoices/${encodeURIComponent(invoiceId)}/revalidate`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function approveAccountingInvoice(
  invoiceId: string,
  overrides: OrgScoped = {},
): Promise<AccountingInvoiceOut> {
  return apiFetchJson<AccountingInvoiceOut>({
    path: `/api/v1/bookkeeping/invoices/${encodeURIComponent(invoiceId)}/approve`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function postAccountingInvoice(
  invoiceId: string,
  payload: Record<string, unknown> = {},
  overrides: OrgScoped = {},
): Promise<InvoicePostResult> {
  return apiFetchJson<InvoicePostResult>({
    path: `/api/v1/bookkeeping/invoices/${encodeURIComponent(invoiceId)}/post`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

// ── Expenses ───────────────────────────────────────────────────────────────────

export async function listExpenses(
  query: {
    period?: string;
    workflow_status?: ExpenseWorkflowStatus;
    limit?: number;
    offset?: number;
  } = {},
  overrides: OrgScoped = {},
): Promise<PaginatedResponse<ExpenseOut>> {
  return apiFetchJson<PaginatedResponse<ExpenseOut>>({
    path: "/api/v1/bookkeeping/expenses",
    method: "GET",
    query: {
      ...query,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function createExpense(
  payload: ExpenseCreate,
  overrides: OrgScoped = {},
): Promise<ExpenseOut> {
  return apiFetchJson<ExpenseOut>({
    path: "/api/v1/bookkeeping/expenses",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function createExpenseFromExtraction(
  payload: ExpenseFromExtractionRequest,
  overrides: OrgScoped = {},
): Promise<ExpenseOut> {
  return apiFetchJson<ExpenseOut>({
    path: "/api/v1/bookkeeping/expenses/from-extraction",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function approveExpense(
  expenseId: string,
  payload: ExpenseApproveRequest = {},
  overrides: OrgScoped = {},
): Promise<ExpenseOut> {
  return apiFetchJson<ExpenseOut>({
    path: `/api/v1/bookkeeping/expenses/${encodeURIComponent(expenseId)}/approve`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function postExpense(
  expenseId: string,
  overrides: OrgScoped = {},
): Promise<ExpensePostResult> {
  return apiFetchJson<ExpensePostResult>({
    path: `/api/v1/bookkeeping/expenses/${encodeURIComponent(expenseId)}/post`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

// ── Journals, General Ledger, Trial Balance, Audit, Bookkeeping Reviews ────────

export async function listJournals(
  query: {
    period?: string;
    status?: JournalStatus;
    source_type?: JournalSourceType;
    limit?: number;
    offset?: number;
  } = {},
  overrides: OrgScoped = {},
): Promise<PaginatedResponse<JournalEntryOut>> {
  return apiFetchJson<PaginatedResponse<JournalEntryOut>>({
    path: "/api/v1/bookkeeping/journals",
    method: "GET",
    query: {
      ...query,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function createJournal(
  payload: JournalEntryCreate,
  overrides: OrgScoped = {},
): Promise<JournalEntryOut> {
  return apiFetchJson<JournalEntryOut>({
    path: "/api/v1/bookkeeping/journals",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function updateJournal(
  journalId: string,
  payload: JournalEntryUpdate,
  overrides: OrgScoped = {},
): Promise<JournalEntryOut> {
  return apiFetchJson<JournalEntryOut>({
    path: `/api/v1/bookkeeping/journals/${encodeURIComponent(journalId)}`,
    method: "PATCH",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function postJournal(
  journalId: string,
  overrides: OrgScoped = {},
): Promise<JournalEntryOut> {
  return apiFetchJson<JournalEntryOut>({
    path: `/api/v1/bookkeeping/journals/${encodeURIComponent(journalId)}/post`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function reverseJournal(
  journalId: string,
  payload: { reason: string; reversal_date?: string | null },
  overrides: OrgScoped = {},
): Promise<JournalEntryOut> {
  return apiFetchJson<JournalEntryOut>({
    path: `/api/v1/bookkeeping/journals/${encodeURIComponent(journalId)}/reverse`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function getGeneralLedger(
  query: {
    currency?: string;
    account_id?: string;
    period?: string;
    date_from?: string;
    date_to?: string;
    party_id?: string;
    limit?: number;
    offset?: number;
  } = {},
  overrides: OrgScoped = {},
): Promise<GeneralLedgerOut> {
  return apiFetchJson<GeneralLedgerOut>({
    path: "/api/v1/bookkeeping/general-ledger",
    method: "GET",
    query: {
      ...query,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function getTrialBalance(
  query: {
    currency?: string;
    period?: string;
    as_of_date?: string;
    include_zero_balance?: boolean;
  } = {},
  overrides: OrgScoped = {},
): Promise<TrialBalanceOut> {
  return apiFetchJson<TrialBalanceOut>({
    path: "/api/v1/bookkeeping/trial-balance",
    method: "GET",
    query: {
      currency: query.currency,
      period: query.period,
      as_of_date: query.as_of_date,
      include_zero_balance:
        query.include_zero_balance !== undefined
          ? String(query.include_zero_balance)
          : undefined,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function listBookkeepingAuditEvents(
  query: {
    entity_type?: string;
    entity_id?: string;
    limit?: number;
    offset?: number;
  } = {},
  overrides: OrgScoped = {},
): Promise<PaginatedResponse<BookkeepingAuditEventOut>> {
  return apiFetchJson<PaginatedResponse<BookkeepingAuditEventOut>>({
    path: "/api/v1/bookkeeping/audit-events",
    method: "GET",
    query: {
      ...query,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function listBookkeepingReviews(
  query: {
    status?: string;
    entity_type?: string;
    entity_id?: string;
    limit?: number;
    offset?: number;
  } = {},
  overrides: OrgScoped = {},
): Promise<PaginatedResponse<BookkeepingReviewItemOut>> {
  return apiFetchJson<PaginatedResponse<BookkeepingReviewItemOut>>({
    path: "/api/v1/bookkeeping/reviews",
    method: "GET",
    query: {
      ...query,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function decideBookkeepingReview(
  reviewId: string,
  payload: BookkeepingReviewDecisionRequest,
  overrides: OrgScoped = {},
): Promise<BookkeepingReviewItemOut> {
  return apiFetchJson<BookkeepingReviewItemOut>({
    path: `/api/v1/bookkeeping/reviews/${encodeURIComponent(reviewId)}/decide`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

// ── Bank Reconciliation (`/api/v1/reconciliation/*`) ───────────────────────────

export async function listBankAccounts(
  query: { active_only?: boolean } = {},
  overrides: OrgScoped = {},
): Promise<BankAccountOut[]> {
  return apiFetchJson<BankAccountOut[]>({
    path: "/api/v1/reconciliation/bank-accounts",
    method: "GET",
    query: {
      active_only:
        query.active_only !== undefined ? String(query.active_only) : undefined,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function createBankAccount(
  payload: BankAccountCreate,
  overrides: OrgScoped = {},
): Promise<BankAccountOut> {
  return apiFetchJson<BankAccountOut>({
    path: "/api/v1/reconciliation/bank-accounts",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function updateBankAccount(
  bankAccountId: string,
  payload: BankAccountUpdate,
  overrides: OrgScoped = {},
): Promise<BankAccountOut> {
  return apiFetchJson<BankAccountOut>({
    path: `/api/v1/reconciliation/bank-accounts/${encodeURIComponent(bankAccountId)}`,
    method: "PATCH",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function importBankCsvStatement(
  bankAccountId: string,
  file: File,
  columnMapJson?: string,
  overrides: OrgScoped = {},
): Promise<BankStatementImportResult> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  if (columnMapJson && columnMapJson.trim().length > 0) {
    formData.append("column_map_json", columnMapJson);
  }
  return apiUploadMultipart<BankStatementImportResult>({
    path: `/api/v1/reconciliation/bank-accounts/${encodeURIComponent(bankAccountId)}/import-csv`,
    query: { organization_id: overrides.organizationId },
    formData,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
  });
}

export async function importBankPdfExtraction(
  bankAccountId: string,
  extractionId: string,
  overrides: OrgScoped = {},
): Promise<BankStatementImportResult> {
  return apiFetchJson<BankStatementImportResult>({
    path: `/api/v1/reconciliation/bank-accounts/${encodeURIComponent(bankAccountId)}/import-pdf-extraction/${encodeURIComponent(extractionId)}`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function runBankMatching(
  bankAccountId: string,
  payload: Partial<MatchRunRequest> = {},
  overrides: OrgScoped = {},
): Promise<MatchRunResult> {
  return apiFetchJson<MatchRunResult>({
    path: `/api/v1/reconciliation/bank-accounts/${encodeURIComponent(bankAccountId)}/match`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function listBankTransactions(
  query: {
    bank_account_id?: string;
    period?: string;
    match_status?: BankTransactionMatchStatus;
    limit?: number;
    offset?: number;
  } = {},
  overrides: OrgScoped = {},
): Promise<PaginatedResponse<BankTransactionOut>> {
  return apiFetchJson<PaginatedResponse<BankTransactionOut>>({
    path: "/api/v1/reconciliation/transactions",
    method: "GET",
    query: {
      ...query,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function createManualMatch(
  payload: ManualMatchCreateRequest,
  overrides: OrgScoped = {},
): Promise<ManualMatchResult> {
  return apiFetchJson<ManualMatchResult>({
    path: "/api/v1/reconciliation/matches/manual",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function unmatchBankTransaction(
  txId: string,
  reason: string,
  overrides: OrgScoped = {},
): Promise<BankTransactionOut> {
  return apiFetchJson<BankTransactionOut>({
    path: `/api/v1/reconciliation/transactions/${encodeURIComponent(txId)}/unmatch`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: { reason },
    ...overrides,
  });
}

export async function getBankAdjustmentSuggestion(
  txId: string,
  overrides: OrgScoped = {},
): Promise<BankAdjustmentSuggestionOut> {
  return apiFetchJson<BankAdjustmentSuggestionOut>({
    path: `/api/v1/reconciliation/transactions/${encodeURIComponent(txId)}/adjustment-suggestion`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function proposeBankAdjustment(
  txId: string,
  payload: { offset_account_id?: string | null; memo?: string | null } = {},
  overrides: OrgScoped = {},
): Promise<ProposeAdjustmentResult> {
  return apiFetchJson<ProposeAdjustmentResult>({
    path: `/api/v1/reconciliation/transactions/${encodeURIComponent(txId)}/propose-adjustment`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: { bank_transaction_id: txId, ...payload },
    ...overrides,
  });
}

export async function approveBankAdjustment(
  txId: string,
  payload: {
    offset_account_id?: string | null;
    memo?: string | null;
    notes?: string | null;
  } = {},
  overrides: OrgScoped = {},
): Promise<BankAdjustmentApproveResult> {
  return apiFetchJson<BankAdjustmentApproveResult>({
    path: `/api/v1/reconciliation/transactions/${encodeURIComponent(txId)}/approve-adjustment`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function listReconciliationSessions(
  query: { bank_account_id?: string; period?: string } = {},
  overrides: OrgScoped = {},
): Promise<ReconciliationSessionOut[]> {
  return apiFetchJson<ReconciliationSessionOut[]>({
    path: "/api/v1/reconciliation/sessions",
    method: "GET",
    query: {
      ...query,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function createReconciliationSession(
  payload: ReconciliationSessionCreate,
  overrides: OrgScoped = {},
): Promise<ReconciliationSessionOut> {
  return apiFetchJson<ReconciliationSessionOut>({
    path: "/api/v1/reconciliation/sessions",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    ...overrides,
  });
}

export async function completeReconciliationSession(
  sessionId: string,
  overrides: OrgScoped = {},
): Promise<ReconciliationSessionOut> {
  return apiFetchJson<ReconciliationSessionOut>({
    path: `/api/v1/reconciliation/sessions/${encodeURIComponent(sessionId)}/complete`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function reopenReconciliationSession(
  sessionId: string,
  reason: string,
  overrides: OrgScoped = {},
): Promise<ReconciliationSessionOut> {
  return apiFetchJson<ReconciliationSessionOut>({
    path: `/api/v1/reconciliation/sessions/${encodeURIComponent(sessionId)}/reopen`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: { reason },
    ...overrides,
  });
}

export async function getReconciliationReport(
  sessionId: string,
  overrides: OrgScoped = {},
): Promise<ReconciliationReportOut> {
  return apiFetchJson<ReconciliationReportOut>({
    path: `/api/v1/reconciliation/sessions/${encodeURIComponent(sessionId)}/report`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

// ── Phase 8 Financial Statements, Reports & Exports ────────────────────────────

export interface FinancialReportBaseQuery {
  currency?: string;
  period?: string;
  start_date?: string;
  end_date?: string;
}

export async function getProfitAndLossReport(
  query: FinancialReportBaseQuery & { compare_prior_period?: boolean } = {},
  overrides: OrgScoped = {},
): Promise<ProfitAndLossReportOut> {
  return apiFetchJson<ProfitAndLossReportOut>({
    path: "/api/v1/bookkeeping/reports/profit-and-loss",
    method: "GET",
    query: {
      currency: query.currency,
      period: query.period,
      start_date: query.start_date,
      end_date: query.end_date,
      compare_prior_period: query.compare_prior_period,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function getBalanceSheetReport(
  query: { currency?: string; period?: string; as_of_date?: string } = {},
  overrides: OrgScoped = {},
): Promise<BalanceSheetReportOut> {
  return apiFetchJson<BalanceSheetReportOut>({
    path: "/api/v1/bookkeeping/reports/balance-sheet",
    method: "GET",
    query: {
      currency: query.currency,
      period: query.period,
      as_of_date: query.as_of_date,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function getExtendedTrialBalanceReport(
  query: FinancialReportBaseQuery & { include_zero_balance?: boolean } = {},
  overrides: OrgScoped = {},
): Promise<ExtendedTrialBalanceReportOut> {
  return apiFetchJson<ExtendedTrialBalanceReportOut>({
    path: "/api/v1/bookkeeping/reports/trial-balance",
    method: "GET",
    query: {
      currency: query.currency,
      period: query.period,
      start_date: query.start_date,
      end_date: query.end_date,
      include_zero_balance: query.include_zero_balance,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function getCashFlowReport(
  query: FinancialReportBaseQuery = {},
  overrides: OrgScoped = {},
): Promise<CashFlowStatementOut> {
  return apiFetchJson<CashFlowStatementOut>({
    path: "/api/v1/bookkeeping/reports/cash-flow",
    method: "GET",
    query: {
      currency: query.currency,
      period: query.period,
      start_date: query.start_date,
      end_date: query.end_date,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function getGeneralLedgerReport(
  query: FinancialReportBaseQuery & {
    account_id?: string;
    party_id?: string;
    limit?: number;
    offset?: number;
  } = {},
  overrides: OrgScoped = {},
): Promise<GeneralLedgerReportOut> {
  return apiFetchJson<GeneralLedgerReportOut>({
    path: "/api/v1/bookkeeping/reports/general-ledger",
    method: "GET",
    query: {
      currency: query.currency,
      account_id: query.account_id,
      period: query.period,
      start_date: query.start_date,
      end_date: query.end_date,
      party_id: query.party_id,
      limit: query.limit,
      offset: query.offset,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function getGstSummaryReport(
  query: FinancialReportBaseQuery = {},
  overrides: OrgScoped = {},
): Promise<GstSummaryReportOut> {
  return apiFetchJson<GstSummaryReportOut>({
    path: "/api/v1/bookkeeping/reports/gst-summary",
    method: "GET",
    query: {
      currency: query.currency,
      period: query.period,
      start_date: query.start_date,
      end_date: query.end_date,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export interface DownloadedReportFile {
  blob: Blob;
  filename: string;
  mediaType: string;
}

function extractFilenameFromDisposition(
  headerValue: string | null,
  fallback: string,
): string {
  if (!headerValue) return fallback;
  const match = /filename="?([^";\r\n]+)"?/i.exec(headerValue);
  const raw = match?.[1]?.trim();
  if (!raw) return fallback;
  const safe = raw.replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^[.-]+|[.-]+$/g, "");
  return safe || fallback;
}

export async function downloadFinancialReport(
  reportType: FinancialReportType,
  format: ReportExportFormat,
  query: FinancialReportBaseQuery & {
    as_of_date?: string;
    compare_prior_period?: boolean;
    include_zero_balance?: boolean;
    account_id?: string;
    party_id?: string;
  } = {},
  overrides: OrgScoped = {},
): Promise<DownloadedReportFile> {
  const url = buildApiEndpointUrl(
    `/api/v1/bookkeeping/reports/${encodeURIComponent(reportType)}/export`,
    {
      format,
      currency: query.currency,
      period: query.period,
      start_date: query.start_date,
      end_date: query.end_date,
      as_of_date: query.as_of_date,
      compare_prior_period: query.compare_prior_period,
      include_zero_balance: query.include_zero_balance,
      account_id: query.account_id,
      party_id: query.party_id,
      organization_id: overrides.organizationId,
    },
    overrides.baseUrlOverride,
  );
  const headers = await buildAuthHeaders(
    {
      accessToken: overrides.accessToken,
      organizationId: overrides.organizationId,
      devRole: overrides.devRole,
      includeDevRole: overrides.includeDevRole,
    },
    { Accept: "*/*" },
  );
  const fetchFn = overrides.fetchFn ?? fetch;
  const response = await fetchFn(url, {
    method: "GET",
    headers,
    signal: overrides.signal,
  });
  if (!response.ok) {
    if (response.status === 401) {
      notifyUnauthorizedResponse({
        skip: overrides.skipUnauthorizedHandler,
        hadBearerToken: headers.has("Authorization"),
      });
    }
    const errText = await response.text();
    throw parseApiErrorEnvelope(response.status, errText);
  }
  const blob = await response.blob();
  const contentType = response.headers?.get("content-type") ?? "application/octet-stream";
  const fallbackName = `relay-${reportType}.${format}`;
  const filename = extractFilenameFromDisposition(
    response.headers?.get("content-disposition") ?? null,
    fallbackName,
  );
  return { blob, filename, mediaType: contentType };
}
