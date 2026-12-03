-- Migration 6: Bookkeeping Phase 5 concurrency uniqueness & indexed extraction lookup
-- Owner: sanjeet | Scope: Extraction-to-expense dedup index, pending review dedup index, and indexed lookup
-- Policy notes:
--   - Forward-only, schema-agnostic unqualified PostgreSQL DDL executed inside search_path "<DB_SCHEMA>".
--   - Does NOT delete or rewrite any existing records; performs explicit duplicate preflight checks
--     immediately before unique index creation and fails fast without exposing business PII.

DO $$
DECLARE
    v_expense_dup_groups BIGINT;
    v_review_dup_groups BIGINT;
BEGIN
    SELECT COUNT(*)
      INTO v_expense_dup_groups
      FROM (
          SELECT organization_id, extraction_id
            FROM accounting_expenses
           WHERE extraction_id IS NOT NULL
             AND workflow_status <> 'rejected'
           GROUP BY organization_id, extraction_id
          HAVING COUNT(*) > 1
      ) AS expense_dupes;

    IF v_expense_dup_groups > 0 THEN
        RAISE EXCEPTION
            'Migration 6 preflight failed before creating unique index uq_accounting_expenses_extraction_not_null: detected % duplicate active (organization_id, extraction_id) group(s) in accounting_expenses. Resolve conflicting non-rejected expenses before re-running Migration 6.',
            v_expense_dup_groups;
    END IF;

    SELECT COUNT(*)
      INTO v_review_dup_groups
      FROM (
          SELECT organization_id, entity_type, entity_id, kind
            FROM bookkeeping_review_items
           WHERE status = 'pending'
           GROUP BY organization_id, entity_type, entity_id, kind
          HAVING COUNT(*) > 1
      ) AS review_dupes;

    IF v_review_dup_groups > 0 THEN
        RAISE EXCEPTION
            'Migration 6 preflight failed before creating unique index uq_bookkeeping_review_items_pending_dedup: detected % duplicate pending (organization_id, entity_type, entity_id, kind) group(s) in bookkeeping_review_items. Resolve conflicting pending reviews before re-running Migration 6.',
            v_review_dup_groups;
    END IF;
END $$;

CREATE UNIQUE INDEX uq_accounting_expenses_extraction_not_null
    ON accounting_expenses (organization_id, extraction_id)
    WHERE extraction_id IS NOT NULL AND workflow_status <> 'rejected';

CREATE UNIQUE INDEX uq_bookkeeping_review_items_pending_dedup
    ON bookkeeping_review_items (organization_id, entity_type, entity_id, kind)
    WHERE status = 'pending';

CREATE INDEX idx_accounting_expenses_org_extraction
    ON accounting_expenses (organization_id, extraction_id)
    WHERE extraction_id IS NOT NULL;
