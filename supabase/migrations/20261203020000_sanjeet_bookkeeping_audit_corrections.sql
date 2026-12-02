-- Migration 5: Bookkeeping Phase 3 & 4 audit corrections
-- Owner: sanjeet | Scope: Source document reversal lineage columns/FKs and active 1:1 bank-to-GL uniqueness
-- Policy notes:
--   - Forward-only, schema-agnostic unqualified PostgreSQL DDL executed inside search_path "<DB_SCHEMA>".
--   - Composite (id, organization_id) FKs with ON DELETE RESTRICT preserve tenant isolation.
--   - Enforces one active bank account per (organization_id, gl_account_id) without dropping existing inactive history.

ALTER TABLE accounting_invoices ADD COLUMN last_reversed_journal_id UUID NULL;
ALTER TABLE accounting_invoices ADD COLUMN last_reversal_journal_id UUID NULL;
ALTER TABLE accounting_invoices ADD COLUMN last_reversed_at TIMESTAMPTZ NULL;
ALTER TABLE accounting_invoices ADD COLUMN reversal_count INTEGER NOT NULL DEFAULT 0;

ALTER TABLE accounting_invoices
    ADD CONSTRAINT fk_accounting_invoices_last_reversed_journal_org
        FOREIGN KEY (last_reversed_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT;

ALTER TABLE accounting_invoices
    ADD CONSTRAINT fk_accounting_invoices_last_reversal_journal_org
        FOREIGN KEY (last_reversal_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT;

ALTER TABLE accounting_invoices
    ADD CONSTRAINT chk_accounting_invoices_reversal_count
        CHECK (reversal_count >= 0);

ALTER TABLE accounting_expenses ADD COLUMN last_reversed_journal_id UUID NULL;
ALTER TABLE accounting_expenses ADD COLUMN last_reversal_journal_id UUID NULL;
ALTER TABLE accounting_expenses ADD COLUMN last_reversed_at TIMESTAMPTZ NULL;
ALTER TABLE accounting_expenses ADD COLUMN reversal_count INTEGER NOT NULL DEFAULT 0;

ALTER TABLE accounting_expenses
    ADD CONSTRAINT fk_accounting_expenses_last_reversed_journal_org
        FOREIGN KEY (last_reversed_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT;

ALTER TABLE accounting_expenses
    ADD CONSTRAINT fk_accounting_expenses_last_reversal_journal_org
        FOREIGN KEY (last_reversal_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT;

ALTER TABLE accounting_expenses
    ADD CONSTRAINT chk_accounting_expenses_reversal_count
        CHECK (reversal_count >= 0);

CREATE UNIQUE INDEX uq_bank_accounts_org_gl_active
    ON bank_accounts (organization_id, gl_account_id)
    WHERE is_active = TRUE;
