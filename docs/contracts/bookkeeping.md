# Bookkeeping Contract Appendix

## Endpoints

- **Phase 1 Document Endpoints** (`backend/api/routes/documents.py`):
  - `POST /api/v1/documents` — Upload private invoice, bank statement PDF/image, or supporting file to Supabase Storage and persist `documents` metadata (`201 Created`; CSV remains rejected on this endpoint).
  - `GET /api/v1/documents` — List tenant-scoped documents (`limit`, `offset`, optional `kind`, `status`; `download_url = null`).
  - `GET /api/v1/documents/{document_id}` — Fetch tenant-scoped document metadata and short-lived private signed download URL.
- **Phase 2 Document Intelligence** (`backend/services/document_intelligence.py`, `document_parsing.py`, `document_extractors.py`):
  - Hybrid digital-PDF / image OCR + structured extraction, deterministic GSTIN/math/continuity rules (`backend/rules/`), and lease-fenced `document_extractions` persistence (`20261202190000_sanjeet_bookkeeping_document_extractions.sql`).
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
  - `BookkeepingReviewItemOut`, `BookkeepingReviewDecisionRequest`, `BookkeepingAuditEventOut`, `PeriodStatus`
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

## Events emitted

- Bookkeeping immutable domain audit log persisted in `bookkeeping_audit_events` (`account.*`, `period.*`, `party.*`, `invoice.*`, `expense.*`, `journal.*`, `bank_account.*`, `bank_statement.*`, `bank_transaction.*`, `bank_adjustment.*`, `reconciliation.*`, `review.*`).
- Shared Lead-owned SSE `task_events` emission remains pending Lead Migration 2 (`tasks`, `task_events`) and worker runtime (`CR-009`).

## Tools

- Pending Lead-owned `backend/tools/framework/` (`ToolSpec`, `execute_tool`). Service & repository boundaries (`backend/services/bookkeeping/`, `backend/rules/bookkeeping/`, `backend/db/bookkeeping/`) and `BookkeepingLedgerReader` (`backend/services/bookkeeping/ledger_reader.py`) are ready for Tax consumption and future `ToolSpec` wrapping.

## Open questions

1. Delivery schedule and exact Python signatures for Lead-owned `ToolSpec`, `AgentSpec`, `Supervisor`, `Verifier`, `execute_task`, and shared Migration 2 (`tasks`, `agent_runs`, `tool_executions`, `review_items`, `audit_events`) (`CR-009`).
2. Target `GEMINI_MODEL` verification via `scripts/check_gemini.py` before enabling live `LLM_MODE=real` document extraction.
3. Wiring Tax `LedgerReader` dependency directly to live `BookkeepingLedgerReader` in Phase 7 integration.
