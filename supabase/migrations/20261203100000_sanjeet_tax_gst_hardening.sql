-- Migration 12: Phase 10 Tax GST Hardening — Durable Dispatch Protocol & Explicit Provenance
-- Owner: sanjeet | Scope: Forward-only additions to tax_return_drafts and tax_filing_attempts
--         for crash-safe two-transaction dispatch states (VER-NEW-01) and explicit trusted
--         statutory filing provenance (AUD10-07).
-- Policy notes:
--   - Forward-only, non-destructive DDL inside search_path "<DB_SCHEMA>".
--   - Never modifies Migration 11 or earlier migrations.

ALTER TABLE tax_return_drafts
    ADD COLUMN is_live_statutory_filing BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE tax_filing_attempts
    ADD COLUMN is_live_statutory_filing BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE tax_filing_attempts
    ADD COLUMN dispatch_state TEXT NOT NULL DEFAULT 'prepared';

ALTER TABLE tax_filing_attempts
    ADD COLUMN dispatch_intent_at TIMESTAMPTZ NULL;

ALTER TABLE tax_filing_attempts
    ADD COLUMN dispatched_at TIMESTAMPTZ NULL;

ALTER TABLE tax_filing_attempts
    ADD COLUMN request_metadata JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE tax_filing_attempts
    ADD CONSTRAINT chk_tax_filing_attempts_dispatch_state CHECK (
        dispatch_state IN (
            'prepared',
            'intent_reserved',
            'dispatching',
            'provider_accepted',
            'provider_rejected',
            'uncertain_reconcile_required',
            'acknowledged'
        )
    );
