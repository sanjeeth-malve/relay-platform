# Tax & Indian GST Compliance Domain Appendix

- **Owner:** Sanjeeth (assigned in `AGENTS.md`)
- **Rule Version:** `in-gst-cbic-2026.1` (`backend/rules/gst/gst_compliance_rules.py`)
- **Migration:** `supabase/migrations/20261203090000_sanjeet_tax_gst_compliance.sql` (Migration 11 — forward-only; **not auto-applied**)

## Cross-Domain Interface (`BookkeepingLedgerReader`)

Tax reads verified accounting & general ledger data strictly read-only through `BookkeepingLedgerReader` (`backend/services/bookkeeping/ledger_reader.py`), never writing to Bookkeeping tables or calling external GST portal scrapers.

## Registered Tools (`ToolExecutor` Enforced)

| Tool Name | Risk Level | Allowed Roles | Description |
| :--- | :--- | :--- | :--- |
| `tax.get_gst_readiness` | `read` | `client`, `reviewer`, `admin` | Checks org GSTIN, posted invoices/expenses, unposted backlog & open discrepancies |
| `tax.reconcile_gst_period` | `write` | `reviewer`, `admin` | Deterministic GSTR-1 vs GSTR-3B vs GL (1200/2100) + optional GSTR-2B reconciliation |
| `tax.prepare_gstr1` | `write` | `reviewer`, `admin` | Computes & persists versioned GSTR-1 draft (`B2B`, `B2CL` > ₹1,00,000, `B2CS`, `CDNR`, `CDNUR`, `Exports`, `Nil/Exempt`) |
| `tax.prepare_gstr3b` | `write` | `reviewer`, `admin` | Computes & persists versioned GSTR-3B draft with Sec. 17(5) blocked ITC & Rule 88A/Sec. 49A tax offset |
| `tax.submit_gst_return` | `consequential` | `reviewer`, `admin` | Requires bound `review_items` approval (`gst_return_approval`, matching `version` & SHA-256 `payload_hash`, single-use consumed) |

## Review Categories & HITL Binding

- `gst_return_approval` (`consequential`, `approve_consequential_action`, binds `action_type="tax.submit_gst_return"`, `entity_type="tax_return_draft"`)
- `gst_reconciliation_discrepancy` (`high`, `approve_high_risk`, used when workflow tasks pause on critical discrepancies/readiness blockers)

## Filing Provider Boundary (`backend/integrations/gst_provider.py`)

- `DeterministicMockGSTFilingProvider` (`is_live_statutory_filing = false`) records sandbox submissions in `tax_filing_attempts` and `simulated_actions`.
- Live GSTN/GSP mode fails closed with HTTP `503 GST_PROVIDER_UNCONFIGURED` (`UnconfiguredGSTProviderError`) when authorized GSP credentials are absent.
- Upstream timeouts record `'uncertain'` attempts and block blind duplicate retries until `POST /api/v1/tax/gst/filing-attempts/{attempt_id}/poll` queries `get_filing_status`.

## REST Endpoints (`/api/v1/tax/gst`)

- `GET /periods`, `GET /summary`, `GET /readiness`
- `POST /reconcile`, `GET /discrepancies`, `POST /discrepancies/{discrepancy_id}/resolve`
- `POST /returns/gstr1/prepare`, `POST /returns/gstr3b/prepare`, `GET /returns`, `GET /returns/{draft_id}`, `GET /returns/{draft_id}/versions`
- `POST /returns/{draft_id}/validate`, `POST /returns/{draft_id}/request-approval`, `POST /returns/{draft_id}/submit`
- `POST /filing-attempts/{attempt_id}/poll`, `GET /returns/{draft_id}/attempts`, `GET /returns/{draft_id}/acknowledgement`, `GET /returns/{draft_id}/export`

## Phase 10 Closure Hardening (Migration 12)

- **Forward-only hardening migration:** `supabase/migrations/20261203100000_sanjeet_tax_gst_hardening.sql` adds `is_live_statutory_filing BOOLEAN NOT NULL DEFAULT FALSE` to `tax_return_drafts` and `tax_filing_attempts`, plus `dispatch_state` (`prepared | intent_reserved | dispatching | provider_accepted | provider_rejected | uncertain_reconcile_required | acknowledged`), `dispatch_intent_at`, `dispatched_at`, and `request_metadata JSONB` to `tax_filing_attempts`.
- **Two-transaction crash-safe dispatch (`submit_gst_return_filing` / `poll_gst_filing_status`):**
  - Tx A reserves `tax_filing_attempts` (`status='pending'`, `dispatch_state='intent_reserved'`) and transitions the draft to `submission_pending` without consuming the HITL approval yet; a short marker commit sets `dispatch_state='dispatching'` immediately before external GSP I/O; network/HTTP provider I/O executes outside all PostgreSQL transactions and row/advisory locks; Tx B reconciles final status, atomically consumes the approved `review_item` only when `dispatching` (or accepted/submitted/acknowledged/uncertain) was reached, and transitions `tax_return_drafts` / `tax_periods`.
  - Pre-dispatch crashes (`intent_reserved` without dispatch) roll back cleanly to `approved` via `poll` with the approval preserved; post-dispatch crashes (`dispatching`) query provider status (`provider_reference_id` or `idempotency_key`) or fail closed to `'uncertain'` (`uncertain_reconcile_required`).
- **Canonical Lock Ordering:** Across tax & HITL workflows, PostgreSQL advisory and row locks are acquired monotonically: `review_items` (advisory) -> `review_consume` (advisory) -> `review_items` row -> `tax_filing` -> `tax_draft` -> `tax_period` -> `tax_return_drafts` row -> `tax_filing_attempts` row -> `tax_periods` row.
- **Deterministic Compliance & Provenance Rules:**
  - `compute_rule_88a_itc_offset` implements Rule 88A / Section 49A / 49B utilization (exhaust IGST -> IGST, then remaining IGST to uncovered CGST/SGST shortfalls first, then residual CGST/SGST, then head-specific CGST->CGST and SGST->SGST).
  - `validate_tax_period_data` emits `NEGATIVE_NET_RCM_SUPPLIES` critical blocker whenever net GSTR-3B Table `3.1(d)` RCM taxable value or any tax component is negative, blocking filing readiness without hiding negative credit-note evidence.
  - `resolve_trusted_live_provenance` derives `is_live_statutory_filing` fail-closed from trusted provider configuration (never `provider_name` strings).
  - Direct API submissions persist durable `tax_filing_attempts` and `audit_events` (`task_id = NULL`), whereas background agent/task workflows (`task_id` present) additionally emit `simulated_actions` records.
  - `request-approval` enforces `409 Conflict` for `validating`, `awaiting_approval`, `approved`, `submission_pending`, `submitted`, and `filed_and_acknowledged` drafts (and unconsumed `filing_failed` approvals).
