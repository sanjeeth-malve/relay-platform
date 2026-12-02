-- Migration 4: Bookkeeping Phase 4 bank reconciliation tables
-- Owner: sanjeet | Scope: Bank accounts, statements, normalized transactions, match links, reconciliation sessions
-- Policy notes:
--   - PostgreSQL 11+-compatible, schema-agnostic unqualified DDL; executed transactionally
--     by scripts/migrate.py with SET LOCAL search_path TO "<DB_SCHEMA>".
--   - Python-generated UUID primary keys (no DB UUID default functions).
--   - Composite (id, organization_id) superkeys and foreign keys with ON DELETE RESTRICT
--     enforce strict multi-tenant isolation at the database layer.
--   - Bank account numbers are masked to account_number_last4 (never store full raw account numbers).

CREATE TABLE bank_accounts (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    account_name TEXT NOT NULL,
    bank_name TEXT NOT NULL,
    account_number_last4 TEXT NOT NULL,
    ifsc_code TEXT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    gl_account_id UUID NOT NULL,
    opening_balance NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    opening_balance_date DATE NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_bank_accounts_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_bank_accounts_org_identity UNIQUE (
        organization_id,
        bank_name,
        account_number_last4,
        currency
    ),
    CONSTRAINT fk_bank_accounts_gl_account_org
        FOREIGN KEY (gl_account_id, organization_id)
        REFERENCES accounts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_bank_accounts_name_nonempty CHECK (char_length(btrim(account_name)) > 0),
    CONSTRAINT chk_bank_accounts_bank_nonempty CHECK (char_length(btrim(bank_name)) > 0),
    CONSTRAINT chk_bank_accounts_last4 CHECK (account_number_last4 ~ '^[A-Za-z0-9]{4}$'),
    CONSTRAINT chk_bank_accounts_ifsc CHECK (
        ifsc_code IS NULL OR ifsc_code ~ '^[A-Z]{4}0[A-Z0-9]{6}$'
    ),
    CONSTRAINT chk_bank_accounts_currency CHECK (currency ~ '^[A-Z]{3}$')
);

CREATE INDEX idx_bank_accounts_org_active
    ON bank_accounts (organization_id, is_active);


CREATE TABLE bank_statements (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    bank_account_id UUID NOT NULL,
    source_type TEXT NOT NULL,
    document_id UUID NULL,
    extraction_id UUID NULL,
    file_sha256 TEXT NULL,
    original_filename TEXT NULL,
    period_start DATE NULL,
    period_end DATE NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    statement_opening_balance NUMERIC(14, 2) NULL,
    statement_closing_balance NUMERIC(14, 2) NULL,
    imported_count INTEGER NOT NULL DEFAULT 0,
    skipped_duplicate_count INTEGER NOT NULL DEFAULT 0,
    continuity_warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_bank_statements_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_bank_statements_bank_account_org
        FOREIGN KEY (bank_account_id, organization_id)
        REFERENCES bank_accounts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_bank_statements_document_org
        FOREIGN KEY (document_id, organization_id)
        REFERENCES documents (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_bank_statements_extraction_org
        FOREIGN KEY (extraction_id, organization_id)
        REFERENCES document_extractions (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_bank_statements_source_type CHECK (
        source_type IN ('csv', 'pdf_extraction')
    ),
    CONSTRAINT chk_bank_statements_sha CHECK (
        file_sha256 IS NULL OR char_length(file_sha256) = 64
    ),
    CONSTRAINT chk_bank_statements_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_bank_statements_counts CHECK (
        imported_count >= 0 AND skipped_duplicate_count >= 0
    )
);

CREATE UNIQUE INDEX uq_bank_statements_org_acct_sha_not_null
    ON bank_statements (organization_id, bank_account_id, file_sha256)
    WHERE file_sha256 IS NOT NULL;

CREATE INDEX idx_bank_statements_org_acct_created
    ON bank_statements (organization_id, bank_account_id, created_at DESC);


CREATE TABLE reconciliation_sessions (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    bank_account_id UUID NOT NULL,
    period TEXT NOT NULL,
    period_id UUID NOT NULL,
    statement_id UUID NULL,
    period_start DATE NOT NULL,
    period_end DATE NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    statement_opening_balance NUMERIC(14, 2) NOT NULL,
    statement_closing_balance NUMERIC(14, 2) NOT NULL,
    book_closing_balance NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    reconciled_book_balance NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    difference_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    status TEXT NOT NULL DEFAULT 'draft',
    summary_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    completed_at TIMESTAMPTZ NULL,
    completed_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    reopened_at TIMESTAMPTZ NULL,
    reopened_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    reopen_reason TEXT NULL,
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_reconciliation_sessions_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_reconciliation_sessions_org_acct_period UNIQUE (
        organization_id,
        bank_account_id,
        period
    ),
    CONSTRAINT fk_reconciliation_sessions_bank_account_org
        FOREIGN KEY (bank_account_id, organization_id)
        REFERENCES bank_accounts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_reconciliation_sessions_period_org
        FOREIGN KEY (period_id, organization_id)
        REFERENCES financial_periods (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_reconciliation_sessions_statement_org
        FOREIGN KEY (statement_id, organization_id)
        REFERENCES bank_statements (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_reconciliation_sessions_period CHECK (
        period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'
    ),
    CONSTRAINT chk_reconciliation_sessions_dates CHECK (period_start <= period_end),
    CONSTRAINT chk_reconciliation_sessions_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_reconciliation_sessions_status CHECK (
        status IN ('draft', 'in_progress', 'awaiting_review', 'completed', 'reopened')
    )
);

CREATE INDEX idx_reconciliation_sessions_org_status
    ON reconciliation_sessions (organization_id, status, period);


CREATE TABLE bank_transactions (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    bank_account_id UUID NOT NULL,
    statement_id UUID NOT NULL,
    row_index INTEGER NOT NULL,
    transaction_date DATE NOT NULL,
    value_date DATE NULL,
    period TEXT NOT NULL,
    narration TEXT NOT NULL,
    normalized_narration TEXT NOT NULL,
    reference TEXT NULL,
    counterparty_name TEXT NULL,
    direction TEXT NOT NULL,
    amount NUMERIC(14, 2) NOT NULL,
    balance NUMERIC(14, 2) NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    raw_row_json JSONB NULL,
    dedup_fingerprint TEXT NOT NULL,
    occurrence_index INTEGER NOT NULL DEFAULT 1,
    match_status TEXT NOT NULL DEFAULT 'unmatched',
    matched_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    matched_invoice_id UUID NULL,
    adjustment_journal_id UUID NULL,
    reconciled_session_id UUID NULL,
    is_reconciled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_bank_transactions_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_bank_transactions_dedup UNIQUE (
        organization_id,
        bank_account_id,
        dedup_fingerprint,
        occurrence_index
    ),
    CONSTRAINT fk_bank_transactions_bank_account_org
        FOREIGN KEY (bank_account_id, organization_id)
        REFERENCES bank_accounts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_bank_transactions_statement_org
        FOREIGN KEY (statement_id, organization_id)
        REFERENCES bank_statements (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_bank_transactions_invoice_org
        FOREIGN KEY (matched_invoice_id, organization_id)
        REFERENCES accounting_invoices (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_bank_transactions_adj_journal_org
        FOREIGN KEY (adjustment_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_bank_transactions_session_org
        FOREIGN KEY (reconciled_session_id, organization_id)
        REFERENCES reconciliation_sessions (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_bank_transactions_row_index CHECK (row_index >= 1),
    CONSTRAINT chk_bank_transactions_period CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    CONSTRAINT chk_bank_transactions_narration_nonempty CHECK (char_length(btrim(narration)) > 0),
    CONSTRAINT chk_bank_transactions_direction CHECK (direction IN ('debit', 'credit')),
    CONSTRAINT chk_bank_transactions_amount CHECK (amount > 0.00),
    CONSTRAINT chk_bank_transactions_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_bank_transactions_fingerprint CHECK (char_length(dedup_fingerprint) = 64),
    CONSTRAINT chk_bank_transactions_occurrence CHECK (occurrence_index >= 1),
    CONSTRAINT chk_bank_transactions_match_status CHECK (
        match_status IN (
            'unmatched',
            'matched',
            'partially_matched',
            'ambiguous',
            'adjusted',
            'suspicious',
            'ignored'
        )
    ),
    CONSTRAINT chk_bank_transactions_matched_amount CHECK (
        matched_amount >= 0.00 AND matched_amount <= amount
    )
);

CREATE INDEX idx_bank_transactions_org_acct_date
    ON bank_transactions (organization_id, bank_account_id, transaction_date, row_index);

CREATE INDEX idx_bank_transactions_org_status
    ON bank_transactions (organization_id, bank_account_id, match_status);


CREATE TABLE bank_match_links (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    bank_transaction_id UUID NOT NULL,
    target_type TEXT NOT NULL,
    target_id UUID NOT NULL,
    allocated_amount NUMERIC(14, 2) NOT NULL,
    match_kind TEXT NOT NULL,
    confidence NUMERIC(5, 4) NOT NULL,
    match_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    settlement_journal_id UUID NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reversed_at TIMESTAMPTZ NULL,
    reversed_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    CONSTRAINT fk_bank_match_links_txn_org
        FOREIGN KEY (bank_transaction_id, organization_id)
        REFERENCES bank_transactions (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_bank_match_links_settlement_journal_org
        FOREIGN KEY (settlement_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_bank_match_links_target_type CHECK (
        target_type IN ('invoice', 'expense', 'journal_entry')
    ),
    CONSTRAINT chk_bank_match_links_allocated CHECK (allocated_amount > 0.00),
    CONSTRAINT chk_bank_match_links_kind CHECK (
        match_kind IN (
            'exact',
            'reference_utr',
            'strong_candidate',
            'partial',
            'manual',
            'bank_adjustment'
        )
    ),
    CONSTRAINT chk_bank_match_links_status CHECK (status IN ('active', 'reversed'))
);

CREATE INDEX idx_bank_match_links_org_txn
    ON bank_match_links (organization_id, bank_transaction_id, status);

CREATE INDEX idx_bank_match_links_org_target
    ON bank_match_links (organization_id, target_type, target_id, status);
