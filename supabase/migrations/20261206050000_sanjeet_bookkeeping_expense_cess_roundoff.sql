-- Migration 22: Persist receipt cess_amount and round_off on accounting_expenses
-- Owner: sanjeet | Scope: Bookkeeping Expense Receipt & Posting Parity
-- Dependencies:
--   - Requires Migration 3 (accounting_expenses).
-- Policy notes:
--   - Forward-only, schema-agnostic unqualified PostgreSQL 11+ DDL executed inside search_path.
--   - Existing expenses default to cess_amount = 0.00 and round_off = 0.00 with zero data loss.

ALTER TABLE accounting_expenses
    ADD COLUMN cess_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00;

ALTER TABLE accounting_expenses
    ADD COLUMN round_off NUMERIC(14, 2) NOT NULL DEFAULT 0.00;

ALTER TABLE accounting_expenses
    ADD CONSTRAINT chk_accounting_expenses_cess_nonneg
    CHECK (cess_amount >= 0.00);
