-- Migration 11: Phase 10 Tax Filing Agent — Indian GST Compliance Persistence
-- Owner: sanjeet | Scope: Tenant-scoped GST periods, versioned return drafts (GSTR-1/GSTR-3B),
--         reconciliations, discrepancies, idempotent filing attempts, and ReviewCategory extension.
-- Policy notes:
--   - Forward-only, schema-agnostic PostgreSQL DDL executed inside search_path "<DB_SCHEMA>".
--   - Reuses shared review_items, review_proposal_versions, audit_events, and simulated_actions
--     (zero duplicate review or audit tables).
--   - Do NOT apply without explicit project-owner authorization.

ALTER TABLE review_items
    DROP CONSTRAINT chk_review_items_category;

ALTER TABLE review_items
    ADD CONSTRAINT chk_review_items_category CHECK (
        review_category IN (
            'invoice_approval',
            'expense_approval',
            'journal_posting_approval',
            'bank_reconciliation_approval',
            'extraction_correction',
            'missing_information',
            'validation_exception',
            'duplicate_resolution',
            'monthly_close_exception',
            'accounting_adjustment',
            'general_bookkeeping',
            'gst_return_approval',
            'gst_reconciliation_discrepancy'
        )
    );


CREATE TABLE tax_periods (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    period TEXT NOT NULL,
    financial_period_id UUID NULL,
    filing_frequency TEXT NOT NULL DEFAULT 'monthly',
    status TEXT NOT NULL DEFAULT 'draft',
    gstin_snapshot TEXT NULL,
    readiness_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_prepared_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_tax_periods_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_tax_periods_org_period UNIQUE (organization_id, period),
    CONSTRAINT chk_tax_periods_period_format CHECK (period ~ '^\d{4}-(0[1-9]|1[0-2])$'),
    CONSTRAINT chk_tax_periods_frequency CHECK (filing_frequency IN ('monthly', 'qrmp')),
    CONSTRAINT chk_tax_periods_status CHECK (
        status IN (
            'draft',
            'validating',
            'discrepancies_found',
            'awaiting_information',
            'awaiting_approval',
            'approved',
            'submission_pending',
            'submitted',
            'filing_failed',
            'filed_and_acknowledged'
        )
    ),
    CONSTRAINT fk_tax_periods_fin_period_org
        FOREIGN KEY (financial_period_id, organization_id)
        REFERENCES financial_periods (id, organization_id)
        ON DELETE RESTRICT
);

CREATE INDEX idx_tax_periods_org_period
    ON tax_periods (organization_id, period DESC);


CREATE TABLE tax_return_drafts (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    tax_period_id UUID NOT NULL,
    period TEXT NOT NULL,
    return_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    current_version INTEGER NOT NULL DEFAULT 1,
    payload_hash TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    validation_report JSONB NOT NULL DEFAULT '{}'::jsonb,
    calculation_trace JSONB NOT NULL DEFAULT '{}'::jsonb,
    review_item_id UUID NULL,
    filed_acknowledgement_number TEXT NULL,
    filed_at TIMESTAMPTZ NULL,
    provider_name TEXT NULL,
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_tax_return_drafts_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_tax_return_drafts_org_period_type UNIQUE (organization_id, period, return_type),
    CONSTRAINT fk_tax_return_drafts_period_org
        FOREIGN KEY (tax_period_id, organization_id)
        REFERENCES tax_periods (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_tax_return_drafts_review_org
        FOREIGN KEY (review_item_id, organization_id)
        REFERENCES review_items (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_tax_return_drafts_type CHECK (return_type IN ('gstr_1', 'gstr_3b')),
    CONSTRAINT chk_tax_return_drafts_version CHECK (current_version >= 1),
    CONSTRAINT chk_tax_return_drafts_hash CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT chk_tax_return_drafts_status CHECK (
        status IN (
            'draft',
            'validating',
            'discrepancies_found',
            'awaiting_information',
            'awaiting_approval',
            'approved',
            'submission_pending',
            'submitted',
            'filing_failed',
            'filed_and_acknowledged'
        )
    )
);

CREATE INDEX idx_tax_return_drafts_org_period
    ON tax_return_drafts (organization_id, period DESC, return_type);


CREATE TABLE tax_return_versions (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    tax_return_draft_id UUID NOT NULL,
    version_number INTEGER NOT NULL,
    payload_hash TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    validation_report JSONB NOT NULL DEFAULT '{}'::jsonb,
    calculation_trace JSONB NOT NULL DEFAULT '{}'::jsonb,
    change_reason TEXT NOT NULL,
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_by_role TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_tax_return_versions_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_tax_return_versions_draft_ver UNIQUE (tax_return_draft_id, version_number),
    CONSTRAINT fk_tax_return_versions_draft_org
        FOREIGN KEY (tax_return_draft_id, organization_id)
        REFERENCES tax_return_drafts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_tax_return_versions_num CHECK (version_number >= 1),
    CONSTRAINT chk_tax_return_versions_hash CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT chk_tax_return_versions_reason CHECK (char_length(btrim(change_reason)) > 0)
);


CREATE TABLE tax_reconciliations (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    period TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed',
    source_type TEXT NOT NULL DEFAULT 'bookkeeping_only',
    rule_version TEXT NOT NULL,
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    portal_snapshot JSONB NULL,
    discrepancy_count INTEGER NOT NULL DEFAULT 0,
    critical_discrepancy_count INTEGER NOT NULL DEFAULT 0,
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_tax_reconciliations_id_org UNIQUE (id, organization_id),
    CONSTRAINT chk_tax_reconciliations_period CHECK (period ~ '^\d{4}-(0[1-9]|1[0-2])$'),
    CONSTRAINT chk_tax_reconciliations_source CHECK (
        source_type IN ('bookkeeping_only', 'gstr2b_import')
    ),
    CONSTRAINT chk_tax_reconciliations_counts CHECK (
        discrepancy_count >= 0 AND critical_discrepancy_count >= 0
    )
);

CREATE INDEX idx_tax_reconciliations_org_period
    ON tax_reconciliations (organization_id, period DESC, created_at DESC);


CREATE TABLE tax_discrepancies (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    reconciliation_id UUID NOT NULL,
    period TEXT NOT NULL,
    source_record_type TEXT NOT NULL,
    source_record_id TEXT NULL,
    category TEXT NOT NULL,
    expected_value TEXT NOT NULL,
    actual_value TEXT NOT NULL,
    difference_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    severity TEXT NOT NULL,
    explanation TEXT NOT NULL,
    suggested_resolution TEXT NOT NULL,
    resolution_status TEXT NOT NULL DEFAULT 'open',
    resolution_notes TEXT NULL,
    resolved_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    resolved_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_tax_discrepancies_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_tax_discrepancies_recon_org
        FOREIGN KEY (reconciliation_id, organization_id)
        REFERENCES tax_reconciliations (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_tax_discrepancies_severity CHECK (severity IN ('critical', 'warning', 'info')),
    CONSTRAINT chk_tax_discrepancies_resolution CHECK (
        resolution_status IN ('open', 'acknowledged', 'resolved', 'ignored')
    )
);

CREATE INDEX idx_tax_discrepancies_org_recon
    ON tax_discrepancies (organization_id, reconciliation_id, severity);


CREATE TABLE tax_filing_attempts (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    tax_return_draft_id UUID NOT NULL,
    version_number INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    status TEXT NOT NULL,
    request_payload_hash TEXT NOT NULL,
    provider_reference_id TEXT NULL,
    provider_response JSONB NOT NULL DEFAULT '{}'::jsonb,
    acknowledgement_number TEXT NULL,
    acknowledged_at TIMESTAMPTZ NULL,
    error_code TEXT NULL,
    error_message TEXT NULL,
    review_item_id UUID NULL,
    initiated_by UUID NOT NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_tax_filing_attempts_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_tax_filing_attempts_org_idem UNIQUE (organization_id, idempotency_key),
    CONSTRAINT fk_tax_filing_attempts_draft_org
        FOREIGN KEY (tax_return_draft_id, organization_id)
        REFERENCES tax_return_drafts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_tax_filing_attempts_review_org
        FOREIGN KEY (review_item_id, organization_id)
        REFERENCES review_items (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_tax_filing_attempts_status CHECK (
        status IN ('pending', 'submitted', 'uncertain', 'failed', 'acknowledged')
    ),
    CONSTRAINT chk_tax_filing_attempts_hash CHECK (request_payload_hash ~ '^[0-9a-f]{64}$')
);

CREATE INDEX idx_tax_filing_attempts_draft
    ON tax_filing_attempts (organization_id, tax_return_draft_id, created_at DESC);
