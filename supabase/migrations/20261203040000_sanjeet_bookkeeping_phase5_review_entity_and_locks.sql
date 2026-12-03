-- Migration 7: Bookkeeping Phase 5 review entity constraint & lock-lookup indexes
-- Owner: sanjeet | Scope: Allow 'document' entity_type in bookkeeping_review_items CHECK constraint and index journal back-references
-- Policy notes:
--   - Forward-only, schema-agnostic unqualified PostgreSQL DDL executed inside search_path "<DB_SCHEMA>".
--   - All allowed bookkeeping_review_items.entity_type values remain explicitly constrained.
--   - Partial indexes accelerate reverse_journal_entry FOR UPDATE row lookups without full-table lock scans.

ALTER TABLE bookkeeping_review_items
    DROP CONSTRAINT chk_bookkeeping_review_items_entity;

ALTER TABLE bookkeeping_review_items
    ADD CONSTRAINT chk_bookkeeping_review_items_entity CHECK (
        entity_type IN (
            'document',
            'document_extraction',
            'accounting_invoice',
            'accounting_expense',
            'journal_entry',
            'bank_transaction',
            'reconciliation_session'
        )
    );

CREATE INDEX idx_accounting_invoices_org_posted_journal
    ON accounting_invoices (organization_id, posted_journal_id)
    WHERE posted_journal_id IS NOT NULL;

CREATE INDEX idx_accounting_expenses_org_posted_journal
    ON accounting_expenses (organization_id, posted_journal_id)
    WHERE posted_journal_id IS NOT NULL;

CREATE INDEX idx_accounting_parties_org_opening_journal
    ON accounting_parties (organization_id, opening_balance_journal_id)
    WHERE opening_balance_journal_id IS NOT NULL;
