# Bookkeeping Contract Appendix

## Endpoints

- **Phase 1 Document Endpoints** (`backend/api/routes/documents.py`):
  - `POST /api/v1/documents` — Upload private invoice, bank statement PDF/image, or supporting file to Supabase Storage and persist `documents` metadata (`201 Created`; CSV remains rejected on this endpoint).
  - `GET /api/v1/documents` — List tenant-scoped documents (`limit`, `offset`, optional `kind`, `status`; `download_url = null`).
  - `GET /api/v1/documents/{document_id}` — Fetch tenant-scoped document metadata and short-lived private signed download URL.
- **Phase 2 / Phase 5 / Phase 6 Document Intelligence & Correction Endpoints** (`backend/api/routes/bookkeeping.py`, `backend/services/document_intelligence.py`, `backend/services/bookkeeping/monthly_close.py`):
  - `POST /api/v1/bookkeeping/documents/{document_id}/extract` — Trigger lease-fenced Phase 2 document classification/extraction (`DocumentExtractRequest` -> `DocumentIntelligenceResult`) using authenticated caller identity (`verify_active_actor_profile`, `LLM_MODE=fake|real`).
  - `GET /api/v1/bookkeeping/documents/{document_id}/extractions` — List tenant-scoped `DocumentExtractionOut` attempts after verifying document ownership (`404` for missing/other-org documents).
  - `POST /api/v1/bookkeeping/extractions/{extraction_id}/correct` — Staff-only (`require_reviewer`) deterministic correction endpoint (`ExtractionCorrectionRequest` -> `DocumentExtractionOut`) preserving immutable `raw_extracted_payload` and `source_evidence`, re-validating schema & rules, appending `correction_history`, blocking edits on posted/paid/voided invoices or matched/reconciled bank statements (`409 Conflict`), downgrading linked unposted drafts to `needs_review`, and invalidating prior unconsumed review approvals.
- **Phase 3 Accounting Engine Endpoints** (`backend/api/routes/bookkeeping.py`):
  - `POST /api/v1/bookkeeping/accounts/seed-default`, `POST /api/v1/bookkeeping/accounts`, `GET /api/v1/bookkeeping/accounts`, `PATCH /api/v1/bookkeeping/accounts/{account_id}`, `DELETE /api/v1/bookkeeping/accounts/{account_id}`
  - `POST /api/v1/bookkeeping/periods`, `GET /api/v1/bookkeeping/periods`, `POST /api/v1/bookkeeping/periods/{period_id}/close`, `POST /api/v1/bookkeeping/periods/{period_id}/reopen`
  - `POST /api/v1/bookkeeping/parties`, `GET /api/v1/bookkeeping/parties`, `GET /api/v1/bookkeeping/parties/{party_id}`, `PATCH /api/v1/bookkeeping/parties/{party_id}`, `POST /api/v1/bookkeeping/parties/{party_id}/post-opening-balance`
  - `POST /api/v1/bookkeeping/invoices`, `POST /api/v1/bookkeeping/invoices/from-extraction`, `GET /api/v1/bookkeeping/invoices`, `GET /api/v1/bookkeeping/invoices/{invoice_id}`, `PATCH /api/v1/bookkeeping/invoices/{invoice_id}/correct`, `POST /api/v1/bookkeeping/invoices/{invoice_id}/approve`, `POST /api/v1/bookkeeping/invoices/{invoice_id}/post`
  - `POST /api/v1/bookkeeping/expenses`, `POST /api/v1/bookkeeping/expenses/from-extraction`, `GET /api/v1/bookkeeping/expenses`, `POST /api/v1/bookkeeping/expenses/{expense_id}/approve`, `POST /api/v1/bookkeeping/expenses/{expense_id}/post`
  - `POST /api/v1/bookkeeping/journals`, `GET /api/v1/bookkeeping/journals`, `GET /api/v1/bookkeeping/journals/{journal_id}`, `PATCH /api/v1/bookkeeping/journals/{journal_id}`, `POST /api/v1/bookkeeping/journals/{journal_id}/post`, `POST /api/v1/bookkeeping/journals/{journal_id}/reverse`
  - `GET /api/v1/bookkeeping/general-ledger`, `GET /api/v1/bookkeeping/trial-balance`
  - `GET /api/v1/bookkeeping/reviews`, `POST /api/v1/bookkeeping/reviews/{review_id}/decide`
  - `GET /api/v1/bookkeeping/audit-events`
- **Phase 5 Monthly Close & Domain Readiness Endpoints** (`backend/api/routes/bookkeeping.py`, `backend/services/bookkeeping/monthly_close.py`):
  - `GET /api/v1/bookkeeping/periods/{period}/close-status` — Return verified `MonthlyClosePeriodSummary` (`PeriodStatus`, multi-currency trial balances, scoped review/blocker counts) for the tenant.
  - `POST /api/v1/bookkeeping/periods/{period}/monthly-close` — Staff-only (`require_reviewer`) domain monthly-close execution (`MonthlyCloseApiRunRequest` -> `MonthlyCloseRunResult`) with `extra="forbid"`, server-injected `actor_user_id`/`actor_role`, and server-enforced `apply_exact_bank_matches=False`, `post_settlement_journals=False`, `human_approved_bank_matching=False`.
- **Phase 4 Bank Reconciliation Endpoints** (`backend/api/routes/bookkeeping.py`):
  - `POST /api/v1/reconciliation/bank-accounts`, `GET /api/v1/reconciliation/bank-accounts`, `PATCH /api/v1/reconciliation/bank-accounts/{bank_account_id}`
  - `POST /api/v1/reconciliation/bank-accounts/{bank_account_id}/import-csv` — Dedicated RFC-4180 CSV parser with UTF-8/CP1252 handling, binary/size caps, formula-injection sanitization, zero-amount informational row skipping (`CSV_ZERO_AMOUNT_ROWS_SKIPPED`), reverse-chronological tolerance, and occurrence-indexed overlapping statement deduplication.
  - `POST /api/v1/reconciliation/bank-accounts/{bank_account_id}/import-pdf-extraction/{extraction_id}`
  - `GET /api/v1/reconciliation/transactions`, `POST /api/v1/reconciliation/bank-accounts/{bank_account_id}/match`
  - `POST /api/v1/reconciliation/matches/manual`, `POST /api/v1/reconciliation/transactions/{bank_transaction_id}/unmatch`
  - `GET /api/v1/reconciliation/transactions/{bank_transaction_id}/adjustment-suggestion`, `POST /api/v1/reconciliation/transactions/{bank_transaction_id}/propose-adjustment`, `POST /api/v1/reconciliation/transactions/{bank_transaction_id}/approve-adjustment`
  - `POST /api/v1/reconciliation/sessions`, `GET /api/v1/reconciliation/sessions`, `GET /api/v1/reconciliation/sessions/{session_id}/report`, `POST /api/v1/reconciliation/sessions/{session_id}/complete`, `POST /api/v1/reconciliation/sessions/{session_id}/reopen`

## Request/Response models

- Shared base contracts preserved in `backend/schemas/bookkeeping.py` (`PartyInfo`, `Client`, `InvoiceLine`, `Invoice`, `BankTransaction`, `Account`, `LedgerEntry`) alongside Phase 2 extraction schemas (`DocumentExtractionOut`, `DocumentIntelligenceResult`, `BookkeepingDocType`, etc.).
- **Phase 3 Schemas** (`backend/schemas/accounting.py`):
  - `AccountCreate`, `AccountUpdate`, `AccountOut`, `AccountType`, `NormalBalance`, `CurrencyCode`
  - `FinancialPeriodCreate`, `FinancialPeriodReopenRequest`, `FinancialPeriodOut`, `FinancialPeriodStatus`
  - `AccountingPartyCreate`, `AccountingPartyUpdate`, `AccountingPartyOut`, `OpeningBalanceSide`
  - `AccountingInvoiceCreate`, `AccountingInvoiceFromExtractionRequest`, `AccountingInvoiceCorrectionRequest`, `AccountingInvoicePostRequest`, `AccountingInvoiceOut` (with `last_reversed_journal_id`, `last_reversal_journal_id`, `last_reversed_at`, `reversal_count`)
  - `ExpenseCreate`, `ExpenseFromExtractionRequest`, `ExpenseOut` (with reversal lineage fields), `ExpenseClassification`
  - `JournalEntryCreate`, `JournalEntryUpdate`, `JournalLineInput`, `JournalReversalRequest`, `JournalEntryOut`, `JournalLineOut`
  - `GeneralLedgerOut`, `GeneralLedgerRowOut`, `TrialBalanceOut`, `TrialBalanceRowOut`
  - `BookkeepingReviewItemOut`, `BookkeepingReviewDecisionRequest` (optional `disposition` field for explicit exception discards), `BookkeepingAuditEventOut`, `PeriodStatus`
- **Phase 5 Orchestration, API & Tool Contracts** (`backend/schemas/bookkeeping_workflow.py`):
  - `DocumentExtractRequest`, `MonthlyCloseApiRunRequest` (strict `extra="forbid"`, excluding actor/approval overrides), `MonthlyCloseRunRequest`, `MonthlyCloseRunResult` (includes `deferred_other_period_documents_count`), `MonthlyCloseDocumentOutcome`, `MonthlyClosePostingOutcome`, `MonthlyClosePeriodSummary`, `BOOKKEEPING_TOOL_CONTRACTS`
- **Phase 4 Schemas** (`backend/schemas/reconciliation.py`):
  - `BankAccountCreate`, `BankAccountUpdate`, `BankAccountOut` (masked `account_number_last4` only; 1:1 active GL mapping), `BankCsvColumnMap`
  - `BankStatementOut`, `BankStatementImportResult`, `BankTransactionOut` (with `.to_shared_bank_transaction()` adapter), `BankMatchLinkOut`
  - `MatchRunRequest`, `MatchRunResult` (includes INR-only debit threshold telemetry), `ManualMatchCreateRequest`
  - `BankAdjustmentSuggestionOut`, `BankAdjustmentProposalRequest`, `BankAdjustmentApproveRequest`, `BankAdjustmentApproveResult`
  - `ReconciliationSessionCreate`, `ReconciliationSessionOut`, `ReconciliationSessionReopenRequest`, `ReconciliationReportOut`
- All monetary values enforce `Money` (`Decimal` serialized as `numeric(14,2)` strings, never binary `float`).

## Accounting, Authorization & Reconciliation Rules (Migration 5 Updates)

1. **Journal Reversal & Source Synchronization (`reverse_journal_entry`):**
   - Active bank match links (`settlement_journal_id`, `target_type='journal_entry'`, `adjustment_journal_id`, or matched invoices/expenses with `paid_amount > 0` / active links) block direct journal reversal until the bank transaction is unmatched (`unmatch_bank_transaction`).
   - Reversing a posted invoice or expense journal atomically updates the linked invoice/expense in the same database transaction: clears `posted_journal_id = None`, transitions `workflow_status = 'needs_review'`, preserves `last_reversed_journal_id`, `last_reversal_journal_id`, `last_reversed_at`, increments `reversal_count`, opens a `journal_reversed_review` item, and logs `invoice.posting_reversed` / `expense.posting_reversed`.
   - Controlled repost after correction/approval increments the versioned journal idempotency key (`invoice-post:<id>:v<N>` / `expense-post:<id>:v<N>`).
   - **`BookkeepingLedgerReader` Semantics:** `list_invoices(client_id, period)` returns **only active posted invoices** (`workflow_status IN ('posted','partially_paid','paid')` backed by a non-reversed `posted` journal) so Tax never double-counts or treats reversed invoices as live taxable liabilities. Full historical lineage remains preserved in `list_ledger_entries` (both original and reversal lines) and `list_invoice_posting_history(client_id, period, include_reversed=True)`.
2. **Client vs Staff (`reviewer`/`admin`) Permissions:**
   - Enforced at both FastAPI route dependencies (`require_reviewer`) and repository/service layers (`require_staff_role`).
   - `Role.client` may read tenant-scoped bookkeeping/reconciliation views, maintain customer/supplier master records, submit `draft`/`needs_review` invoices and expenses, import CSV/PDF-extracted bank statements, and propose bank adjustments for review.
   - `Role.client` is strictly blocked (`403 Forbidden`) from COA mutations (`seed-default`, create, update/deactivate, delete), period creation/close/reopen, party opening-balance posting, invoice/expense approval/correction/posting, manual/auto journal creation/editing/posting/reversal, bank account configuration/update, automated/manual reconciliation matching/unmatching, adjustment approval, and reconciliation session start/complete/reopen.
   - COA governance protects all `is_system=True` default accounts from deactivation/deletion and blocks deactivation/deletion of any account linked to an active bank account (`bank_accounts.gl_account_id`).
3. **Bank-to-GL Mapping & Expense Matching:**
   - Forward-only Migration 5 (`20261203020000_sanjeet_bookkeeping_audit_corrections.sql`) adds `uq_bank_accounts_org_gl_active` (`UNIQUE (organization_id, gl_account_id) WHERE is_active = TRUE`). The first bank account may bind default `1010`; additional active bank accounts must reference dedicated active Asset GL accounts of matching currency, and `gl_account_id` cannot be reassigned after transactions or reconciliation sessions exist.
   - Expense-to-bank matching validates that the expense's resolved payment account (`payment_account_id` or posted journal credit GL) equals the bank account's `gl_account_id` (rejecting Cash `1000` or mismatched bank accounts). `list_linked_journal_ids_for_org` and SQL `NOT EXISTS` unlinked-GL queries include active expense matches (`accounting_expenses.posted_journal_id`).
4. **Pagination & Completeness Guarantees:**
   - `BookkeepingLedgerReader.list_invoices`, `run_deterministic_matching`, and `compute_reconciliation_report` use deterministic keyset pagination and SQL `GROUP BY` / `NOT EXISTS` aggregations instead of fixed `500`-row caps.
5. **Opt-In Live PostgreSQL Integration Suite:**
   - `tests/test_postgres_bookkeeping_integration.py` stays skipped in default offline `pytest` and runs real concurrent `asyncio.gather` tests (`FOR UPDATE`, `pg_advisory_xact_lock`, partial unique indexes, regex `CHECK` constraints) only when `RELAY_TEST_POSTGRES_URL` and a schema explicitly containing `'test'` (`RELAY_TEST_POSTGRES_SCHEMA`) are set.
6. **Current Boundaries & Limitations:**
   - **PDF Statements & Gemini:** Phase 2 `analyze_and_persist_document` supports `bank_statement` PDF extraction and Phase 4 consumes it via `POST /reconciliation/bank-accounts/{id}/import-pdf-extraction/{extraction_id}`, but automated HTTP task/worker orchestration remains pending Lead Migration 2 / worker delivery (`CR-009`), and live Gemini accuracy (`LLM_MODE=real`) requires `GEMINI_MODEL` verification.
   - **Multi-Currency:** Isolated single-currency sub-ledgers (`INR`, `USD`, etc.) and strict cross-currency guards are enforced; automatic FX conversion / FX gain-loss accounting is deferred, and the INR `5,000.00` high-value unmatched debit review threshold applies strictly to `INR` transactions (non-INR debits surface explicit skip telemetry).

## Phase 5 Domain Orchestration, Concurrency & Review Safety (Migrations 6 & 7)

1. **Migration 6 (`20261203030000_sanjeet_bookkeeping_phase5_concurrency_and_indexes.sql`) & Migration 7 (`20261203040000_sanjeet_bookkeeping_phase5_review_entity_and_locks.sql`):**
   - Migration 6 runs PII-free `DO $$ ... RAISE EXCEPTION` duplicate preflight checks immediately before creating `uq_accounting_expenses_extraction_not_null` and `uq_bookkeeping_review_items_pending_dedup`.
   - Forward-only Migration 7 updates `chk_bookkeeping_review_items_entity` cleanly (`DROP CONSTRAINT` / `ADD CONSTRAINT`) to include `'document'` alongside all existing allowed values (`document_extraction`, `accounting_invoice`, `accounting_expense`, `journal_entry`, `bank_transaction`, `reconciliation_session`), and adds partial indexes (`idx_accounting_invoices_org_posted_journal`, `idx_accounting_expenses_org_posted_journal`, `idx_accounting_parties_org_opening_journal`) to keep `reverse_journal_entry` lock lookups indexed. Migrations 1–10 have been applied and verified live against the isolated `relay_test_integration` schema (with `relay_sanjeet` retained at Migrations 1–5 until branch migration rollout).
2. **Global Lock Order & Post-Posting Review Policy (`READ COMMITTED` Safe):**
   - All posting, matching, bank adjustment, review, and reversal paths enforce a single acquisition order: Level 1 domain coordination (`extraction_stage` / `bank_statement_import` / `reconciliation_match`) -> Level 2a (`journal_write`) -> Level 2b (`review_items`) -> Level 3 entity row locks (`FOR UPDATE` / `FOR SHARE`).
   - Late non-reversal review items created on an already-posted invoice/expense are tagged as post-posting anomalies (`posted_before_review=True`, `requires_journal_reversal_check=True`) and emit `review.flagged_after_posting` audit events so close readiness remains blocked until reviewed/reversed.
3. **Monthly-Close Readiness & Exception Safety (`monthly_close.py`, `monthly_close_rules.py`):**
   - Specifying `request.bank_account_id` narrows reconciliation operations (matching/completion) only; close readiness always evaluates every active bank account in the organization.
   - Multi-session resolution (`resolve_authoritative_reconciliation_session`) uses unambiguous chronology `(created_at, updated_at)` and fails closed (`needs_review`) on timestamp ties or un-superseded conflicting active states; older `completed` sessions never mask newer `draft`/`in_progress`/`awaiting_review`/`reopened` sessions.
   - Documents belonging unambiguously outside `target_period` (both prior `< target_period` and future `> target_period`) defer cleanly as `deferred_other_period` without staging draft/needs_review rows or creating review items in wrong periods.
   - Extraction/staging/bank-import exception reviews never exclude on bare `approved` without valid replacement records, allow `modified` only when valid validated target data/bank account exists in DB, and allow `rejected` discard only with explicit non-empty `notes` and explicit discard `disposition` (`discard` / `discard_document` / `exclude`).
4. **Authentication & `CR-010` / `CR-011` Shared Platform Integration:**
   - `verify_active_actor_profile` validates `(actor_user_id, actor_role)` against active `user_profiles` rows across accounting, period/review, and reconciliation mutators (not cryptographic token verification). HTTP endpoints construct identity from `AuthContext` (`_resolve_verified_org_id`, `AUTH_MODE=dev`, with `AUTH_MODE=prod` fail-closed `501` pending Supabase JWT verification config).
   - Under project-owner-confirmed **`CR-010`** and **`CR-011`** (`APPROVED`, 2026-12-03), shared `backend/tools/framework/`, `backend/agents/framework/`, shared runtime events/LLM wrappers, Migration 8 + Migration 9 runtime tables (`backend/db/runtime/`), `Supervisor`, independent `Verifier`, checkpointed `execute_task` (`backend/workflows/`), `FOR UPDATE SKIP LOCKED` polling worker (`backend/workers/`), DB-backed `/tasks` & `/reviews` & SSE replay routes, DB-backed tool idempotency & in-progress reservations (`tool_executions`), PostgreSQL `SET LOCAL TRANSACTION READ ONLY`, strict fail-closed LLM JSON & tool-audit persistence (`ModelOutputValidationError`, `ToolAuditPersistenceError`), UUID-preserving event redaction, and canonical single-source `review_items` payload-hash/single-use approval consumption (for all consequential tools with zero legacy fallback) are integrated end-to-end.

## Phase 6 Human-in-the-Loop (HITL) Review, Correction & Reprocessing (`Migration 10`)

1. **Migration 10 (`20261203070000_sanjeet_phase6_hitl_reviews.sql`) & Schemas (`backend/schemas/reviews.py`):**
   - Extends `review_items` with `review_category`, `risk_level`, `required_permission`, exclusive claim/reassignment fields (`claimed_by`, `claimed_at`, `claim_expires_at`, `assigned_reviewer_id`), versioned lineage (`proposed_version`, `predecessor_review_id`), SLA expiry (`expires_at`, `expired_at`), `invalidated_at`, `resolution_summary`, `evidence_refs`, `related_document_ids`, and partial unique index `uq_review_items_active_action_dedup`.
   - Adds append-only `review_proposal_versions` and `review_information_requests`, plus `document_extractions` provenance columns (`raw_extracted_payload`, `corrected_at`, `corrected_by`, `correction_history`).
   - Preserves frozen wire models (`backend/schemas/shared/reviews.py`) and enforces `410 Gone` (`REVIEW_GONE` via `ReviewGoneError`) for expired, superseded, invalidated, or cancelled approvals.
2. **Lifecycle Operations, Category Rejection & Reprocessing (`backend/db/runtime/reviews.py`, `review_queries.py`, `backend/workflows/hitl_reprocessing.py`, `execute_task.py`):**
   - Full lifecycle endpoints on `/api/v1/reviews/*`: `/queue` (keyset pagination + category/risk/date/assignee filters), `/{id}/detail`, `/{id}/versions`, `/{id}/evidence`, `/{id}/history`, `/{id}/claim`, `/{id}/release`, `/{id}/reassign` (admin-only), `/{id}/approve` (optional `expected_version` & `expected_payload_hash`), `/{id}/reject` (category rejection policies), `/{id}/request-changes`, `/{id}/request-info` (pauses parent task in `waiting_input`), and `/{id}/respond-info` (validates responder policy, required fields, and tenant-owned documents).
   - Corrective reprocessing (`reprocess_single_change_requested_review`) deterministically applies structured field edits inside `corrective_reprocessing`, marks predecessor `'superseded'`, emits immutable `v+1` `'pending'` proposal requiring fresh human sign-off, and keeps verifier (`backend/agents/verifier/verifier.py`) + polling worker expiry sweep (`backend/workers/polling_worker.py`) fail-closed.
   - Strict global advisory lock order across runtime & bookkeeping mutators (`runtime review_items` -> `review_consume` -> `bk reconciliation_match` -> `bk journal_write` -> `bk review_items` -> row `FOR UPDATE`) prevents ABBA deadlocks on PostgreSQL.

## Events emitted

- Bookkeeping immutable domain audit log persisted in `bookkeeping_audit_events` and shared `audit_events` (`account.*`, `period.*`, `party.*`, `invoice.*`, `expense.*`, `journal.*`, `bank_account.*`, `bank_statement.*`, `bank_transaction.*`, `bank_adjustment.*`, `reconciliation.*`, `review.*`, including `review.flagged_after_posting` and `tool.*` records).
- Persistent SSE `task_events` emitted through `PersistentRuntimeEventSink` (`task.status`, `plan.created`, `agent.started`, `tool.started`, `tool.completed`, `review.required`, `review.resolved`, `verification.completed`, `output.ready`, `task.failed`) with granular `event_subtype` tracking (`task.created`, `task.queued`, `task.started`, `agent.progress`, `tool.failed`, `review.approved`, `review.rejected`, `verifier.passed`, `verifier.failed`, `task.completed`, `task.cancelled`) and `Last-Event-ID` replay.

## Tools

- Registered and auto-discovered in `backend/tools/bookkeeping/` (`24` tools) via `discover_tools()` & `execute_tool`:
  - **Documents:** `bookkeeping.extract_document` (`write`), `bookkeeping.get_document_extractions` (`read`), `bookkeeping.prepare_invoice_from_extraction` (`write`), `bookkeeping.prepare_expense_from_extraction` (`write`), `bookkeeping.correct_extraction` (`write`, staff-only revalidation + prior unconsumed review invalidation)
  - **Accounting:** `bookkeeping.list_accounts` (`read`), `bookkeeping.list_parties` (`read`), `bookkeeping.list_financial_periods` (`read`), `bookkeeping.list_invoices` (`read`), `bookkeeping.list_expenses` (`read`), `bookkeeping.get_invoice_validation_status` (`read`), `bookkeeping.get_expense_validation_status` (`read`), `bookkeeping.post_approved_invoice` (`consequential`, DB reviewer sign-off + single-use hash-bound `review_items` `invoice_approval` gate), `bookkeeping.post_approved_expense` (`consequential`, DB staff approval + single-use hash-bound `review_items` `expense_approval` gate), `bookkeeping.get_general_ledger` (`read`), `bookkeeping.get_trial_balance` (`read`)
  - **Bank Reconciliation:** `bookkeeping.list_bank_reconciliation_state` (`read`), `bookkeeping.suggest_bank_matches` (`write`), `bookkeeping.apply_manual_match` (`consequential`, DB review-item `bank_reconciliation_approval` gate), `bookkeeping.apply_approved_bank_matches` (`consequential`, DB review-item `bank_reconciliation_approval` gate), `bookkeeping.approve_adjustment` (`consequential`, DB review-item `accounting_adjustment` single-use approval gate)
  - **Monthly Close & Reviews:** `bookkeeping.list_reviews` (`read`), `bookkeeping.get_period_close_status` (`read`), `bookkeeping.run_monthly_close` (`write`, hardcodes unapproved bank settlement gates `False`)
- `BookkeepingLedgerReader` (`backend/services/bookkeeping/ledger_reader.py`) remains ready for Tax consumption.

## Phase 8 Financial Statements, Reports & Exports

1. **Read-Only Reporting Endpoints (`backend/api/routes/bookkeeping_reports.py`, `backend/services/bookkeeping/reports.py`):**
   - `GET /api/v1/bookkeeping/reports/profit-and-loss`: Deterministic Profit & Loss (`Decimal`-only) across Operating Revenue (`4010`), COGS (`5010`), Operating Expenses (`5100-5200`), Other Income (`4900`), Other Expenses (`5900-5910`), plus explicit Unclassified Income/Expense disclosure rather than fabricated classifications; supports `compare_prior_period=true` with exact `Decimal` variances and percentages. Excludes `draft` journals; reversals offset originals transparently.
   - `GET /api/v1/bookkeeping/reports/balance-sheet`: Cumulative Balance Sheet as of `as_of_date` or `period` closing date, preserving Indian FY (`Apr 1 - Mar 31`) split between `prior_earnings_retained` and `current_period_earnings`, honoring contra-equity (`3010 Owner Drawings`) and negative balances, exposing `is_balanced` and `imbalance_amount` without masking out-of-balance states, and flagging accounts lacking Current vs Non-Current COA metadata.
   - `GET /api/v1/bookkeeping/reports/trial-balance`: Extended Trial Balance delegating directly to `get_trial_balance` to present Opening Dr/Cr, Period Activity Dr/Cr, and Closing Dr/Cr alongside opening/period/closing balance checks.
   - `GET /api/v1/bookkeeping/reports/cash-flow`: Direct cash/bank counterparty attribution statement with explicit contra-transfer exclusion, assumptions, limitations, and exact cash reconciliation (`opening_cash_balance + net_cash_change == closing_cash_balance`).
   - `GET /api/v1/bookkeeping/reports/general-ledger`: Wraps `get_general_ledger` with period/date filters, SQL-computed running balance, and full-set export paging.
   - `GET /api/v1/bookkeeping/reports/gst-summary`: Management GST summary compiled strictly from active posted invoices (credit notes subtracted) and posted business expenses (draft/reversed/personal expenses excluded and counted), explicitly labelled as management-only and not a statutory GST return.
2. **Authenticated Export Endpoint (`backend/services/bookkeeping/report_exports.py`):**
   - `GET /api/v1/bookkeeping/reports/{report_type}/export?format=csv|xlsx|pdf` renders CSV (UTF-8 BOM + spreadsheet formula-injection neutralization), multi-sheet OOXML `.xlsx` (number/date formats + formula safety), and multi-page `.pdf` (`Helvetica`/`Helvetica-Bold`, INR formatting, organization header, period, generation timestamp, `Page X of Y` footer) strictly from the report models with zero duplicated calculation logic.
   - All report and export endpoints enforce `_resolve_verified_org_id` tenant isolation (`403` for cross-tenant client requests).

## Open questions

1. Production `AUTH_MODE=prod` Supabase JWKS/JWT verification (`SUPABASE_JWKS_URL` / `SUPABASE_JWT_SECRET` provisioning and `/api/v1/auth/me` prod claim/profile integration).
2. Production `GEMINI_MODEL` verification via `scripts/check_gemini.py` before enabling live `LLM_MODE=real` runs.
3. Merging `origin/feature/frontend` before implementing `frontend/src/features/bookkeeping/`.
4. Wiring Tax `LedgerReader` dependency directly to live `BookkeepingLedgerReader`.
