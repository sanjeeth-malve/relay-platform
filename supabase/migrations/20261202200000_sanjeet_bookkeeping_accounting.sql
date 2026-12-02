-- Migration 3: Bookkeeping Phase 3 accounting engine tables
-- Owner: sanjeet | Scope: Bookkeeping Phase 3 (accounts, periods, parties, journals, ledger, invoices, expenses, domain review & audit)
-- Policy notes:
--   - PostgreSQL 11+-compatible, schema-agnostic unqualified DDL; executed transactionally
--     by scripts/migrate.py with SET LOCAL search_path TO "<DB_SCHEMA>".
--   - Python-generated UUID primary keys (no DB UUID default functions).
--   - Composite (id, organization_id) superkeys and foreign keys with ON DELETE RESTRICT
--     enforce strict tenant isolation at the database layer.
--   - TEXT + CHECK constraints align strictly with Pydantic enums.
--   - NUMERIC(14, 2) for all monetary columns; updated_at maintained by repositories (no triggers).
--   - Deferred Lead-owned tables (tasks, agent_runs, tool_executions, review_items, audit_events)
--     remain unreferenced by foreign keys here (`CR-009`).

CREATE TABLE accounts (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    account_type TEXT NOT NULL,
    normal_balance TEXT NOT NULL,
    parent_id UUID NULL,
    description TEXT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    is_system BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_accounts_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_accounts_org_code UNIQUE (organization_id, code),
    CONSTRAINT uq_accounts_id_org_code UNIQUE (id, organization_id, code),
    CONSTRAINT fk_accounts_parent_org
        FOREIGN KEY (parent_id, organization_id)
        REFERENCES accounts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_accounts_code_nonempty CHECK (char_length(btrim(code)) > 0),
    CONSTRAINT chk_accounts_name_nonempty CHECK (char_length(btrim(name)) > 0),
    CONSTRAINT chk_accounts_type CHECK (
        account_type IN ('asset', 'liability', 'equity', 'income', 'expense')
    ),
    CONSTRAINT chk_accounts_normal_balance CHECK (
        normal_balance IN ('debit', 'credit')
        AND (
            (account_type IN ('asset', 'expense') AND normal_balance = 'debit')
            OR (account_type IN ('liability', 'equity', 'income') AND normal_balance = 'credit')
        )
    ),
    CONSTRAINT chk_accounts_no_self_parent CHECK (parent_id IS NULL OR parent_id <> id),
    CONSTRAINT chk_accounts_currency CHECK (currency ~ '^[A-Z]{3}$')
);

CREATE INDEX idx_accounts_org_type_active
    ON accounts (organization_id, account_type, is_active);

CREATE INDEX idx_accounts_org_parent
    ON accounts (organization_id, parent_id)
    WHERE parent_id IS NOT NULL;


CREATE TABLE financial_periods (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    period_code TEXT NOT NULL,
    name TEXT NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    closed_at TIMESTAMPTZ NULL,
    closed_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    reopened_at TIMESTAMPTZ NULL,
    reopened_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    reopen_reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_financial_periods_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_financial_periods_org_code UNIQUE (organization_id, period_code),
    CONSTRAINT uq_financial_periods_org_dates UNIQUE (organization_id, start_date, end_date),
    CONSTRAINT chk_financial_periods_code CHECK (
        period_code ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'
    ),
    CONSTRAINT chk_financial_periods_name_nonempty CHECK (char_length(btrim(name)) > 0),
    CONSTRAINT chk_financial_periods_date_order CHECK (start_date <= end_date),
    CONSTRAINT chk_financial_periods_status CHECK (status IN ('open', 'closed'))
);

CREATE INDEX idx_financial_periods_org_status_dates
    ON financial_periods (organization_id, status, start_date, end_date);


CREATE TABLE accounting_parties (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    party_type TEXT NOT NULL,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    gstin TEXT NULL,
    state_code TEXT NULL,
    email TEXT NULL,
    phone TEXT NULL,
    address TEXT NULL,
    default_account_id UUID NULL,
    opening_balance NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    opening_balance_side TEXT NOT NULL DEFAULT 'none',
    opening_balance_currency TEXT NOT NULL DEFAULT 'INR',
    opening_balance_date DATE NULL,
    opening_balance_journal_id UUID NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_accounting_parties_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_accounting_parties_default_account
        FOREIGN KEY (default_account_id, organization_id)
        REFERENCES accounts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_accounting_parties_type CHECK (
        party_type IN ('customer', 'supplier', 'both')
    ),
    CONSTRAINT chk_accounting_parties_name_nonempty CHECK (char_length(btrim(name)) > 0),
    CONSTRAINT chk_accounting_parties_norm_name_nonempty CHECK (
        char_length(btrim(normalized_name)) > 0
    ),
    CONSTRAINT chk_accounting_parties_gstin CHECK (
        gstin IS NULL OR (char_length(gstin) = 15 AND gstin = upper(gstin))
    ),
    CONSTRAINT chk_accounting_parties_state CHECK (
        state_code IS NULL OR state_code ~ '^[0-9]{2}$'
    ),
    CONSTRAINT chk_accounting_parties_opening_balance CHECK (
        opening_balance >= 0.00
        AND opening_balance_side IN ('none', 'debit', 'credit')
        AND (
            (opening_balance = 0.00 AND opening_balance_side = 'none')
            OR (opening_balance > 0.00 AND opening_balance_side IN ('debit', 'credit'))
        )
    ),
    CONSTRAINT chk_accounting_parties_currency CHECK (
        opening_balance_currency ~ '^[A-Z]{3}$'
    )
);

CREATE UNIQUE INDEX uq_accounting_parties_org_gstin_not_null
    ON accounting_parties (organization_id, gstin)
    WHERE gstin IS NOT NULL;

CREATE INDEX idx_accounting_parties_org_type_name
    ON accounting_parties (organization_id, party_type, normalized_name);


CREATE TABLE journal_entries (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    entry_number TEXT NOT NULL,
    entry_date DATE NOT NULL,
    period TEXT NOT NULL,
    period_id UUID NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    source_type TEXT NOT NULL,
    source_id UUID NOT NULL,
    memo TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    idempotency_key TEXT NOT NULL,
    reversal_of_journal_id UUID NULL,
    reversed_by_journal_id UUID NULL,
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    approved_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    posted_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    approved_at TIMESTAMPTZ NULL,
    posted_at TIMESTAMPTZ NULL,
    reversed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_journal_entries_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_journal_entries_org_number UNIQUE (organization_id, entry_number),
    CONSTRAINT uq_journal_entries_org_idempotency UNIQUE (organization_id, idempotency_key),
    CONSTRAINT fk_journal_entries_period_org
        FOREIGN KEY (period_id, organization_id)
        REFERENCES financial_periods (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_journal_entries_reversal_org
        FOREIGN KEY (reversal_of_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_journal_entries_period CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    CONSTRAINT chk_journal_entries_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_journal_entries_source_type CHECK (
        source_type IN (
            'invoice',
            'expense',
            'bank_transaction',
            'bank_adjustment',
            'opening_balance',
            'manual_adjustment',
            'reversal'
        )
    ),
    CONSTRAINT chk_journal_entries_memo_nonempty CHECK (char_length(btrim(memo)) > 0),
    CONSTRAINT chk_journal_entries_status CHECK (
        status IN ('draft', 'pending_review', 'approved', 'posted', 'reversed')
    ),
    CONSTRAINT chk_journal_entries_no_self_reversal CHECK (
        reversal_of_journal_id IS NULL OR reversal_of_journal_id <> id
    )
);

CREATE UNIQUE INDEX uq_journal_entries_reversal_source_not_null
    ON journal_entries (organization_id, reversal_of_journal_id)
    WHERE reversal_of_journal_id IS NOT NULL;

CREATE INDEX idx_journal_entries_org_status_date
    ON journal_entries (organization_id, status, entry_date);

CREATE INDEX idx_journal_entries_org_source
    ON journal_entries (organization_id, source_type, source_id);


CREATE TABLE ledger_entries (
    id UUID PRIMARY KEY,
    journal_id UUID NOT NULL,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    line_no INTEGER NOT NULL,
    entry_date DATE NOT NULL,
    period TEXT NOT NULL,
    account_id UUID NOT NULL,
    account_code TEXT NOT NULL,
    party_id UUID NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    debit NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    credit NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    source_type TEXT NOT NULL,
    source_id UUID NOT NULL,
    memo TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_ledger_entries_journal_line UNIQUE (journal_id, line_no),
    CONSTRAINT fk_ledger_entries_journal_org
        FOREIGN KEY (journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_ledger_entries_account_org_code
        FOREIGN KEY (account_id, organization_id, account_code)
        REFERENCES accounts (id, organization_id, code)
        ON DELETE RESTRICT,
    CONSTRAINT fk_ledger_entries_party_org
        FOREIGN KEY (party_id, organization_id)
        REFERENCES accounting_parties (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_ledger_entries_line_no CHECK (line_no >= 1),
    CONSTRAINT chk_ledger_entries_period CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    CONSTRAINT chk_ledger_entries_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_ledger_entries_one_sided_positive CHECK (
        (debit > 0.00 AND credit = 0.00)
        OR (credit > 0.00 AND debit = 0.00)
    )
);

CREATE INDEX idx_ledger_entries_org_account_date
    ON ledger_entries (organization_id, account_id, entry_date, line_no);

CREATE INDEX idx_ledger_entries_org_period
    ON ledger_entries (organization_id, period);

CREATE INDEX idx_ledger_entries_org_party
    ON ledger_entries (organization_id, party_id)
    WHERE party_id IS NOT NULL;


CREATE TABLE accounting_invoices (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    direction TEXT NOT NULL,
    document_kind TEXT NOT NULL DEFAULT 'invoice',
    related_invoice_id UUID NULL,
    document_id UUID NULL,
    extraction_id UUID NULL,
    party_id UUID NULL,
    party_name TEXT NOT NULL,
    party_gstin TEXT NULL,
    party_state_code TEXT NULL,
    place_of_supply TEXT NULL,
    invoice_number TEXT NOT NULL,
    normalized_invoice_number TEXT NOT NULL,
    invoice_date DATE NOT NULL,
    due_date DATE NULL,
    period TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    is_reverse_charge BOOLEAN NOT NULL DEFAULT FALSE,
    lines JSONB NOT NULL DEFAULT '[]'::jsonb,
    extracted_snapshot JSONB NULL,
    taxable_total NUMERIC(14, 2) NOT NULL,
    cgst_total NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    sgst_total NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    igst_total NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    cess_total NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    tcs_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    round_off NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    grand_total NUMERIC(14, 2) NOT NULL,
    paid_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    field_confidence NUMERIC(5, 4) NOT NULL DEFAULT 1.0000,
    validation_status TEXT NOT NULL DEFAULT 'valid',
    validation_issues JSONB NOT NULL DEFAULT '[]'::jsonb,
    workflow_status TEXT NOT NULL DEFAULT 'draft',
    posted_journal_id UUID NULL,
    reviewed_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    reviewed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_accounting_invoices_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_accounting_invoices_related_org
        FOREIGN KEY (related_invoice_id, organization_id)
        REFERENCES accounting_invoices (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_invoices_document_org
        FOREIGN KEY (document_id, organization_id)
        REFERENCES documents (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_invoices_extraction_org
        FOREIGN KEY (extraction_id, organization_id)
        REFERENCES document_extractions (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_invoices_party_org
        FOREIGN KEY (party_id, organization_id)
        REFERENCES accounting_parties (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_invoices_journal_org
        FOREIGN KEY (posted_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_accounting_invoices_direction CHECK (direction IN ('sales', 'purchase')),
    CONSTRAINT chk_accounting_invoices_kind CHECK (
        document_kind IN ('invoice', 'credit_note', 'debit_note')
    ),
    CONSTRAINT chk_accounting_invoices_party_name CHECK (char_length(btrim(party_name)) > 0),
    CONSTRAINT chk_accounting_invoices_number_nonempty CHECK (
        char_length(btrim(invoice_number)) > 0
        AND char_length(btrim(normalized_invoice_number)) > 0
    ),
    CONSTRAINT chk_accounting_invoices_period CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    CONSTRAINT chk_accounting_invoices_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_accounting_invoices_amounts CHECK (
        taxable_total >= 0.00
        AND cgst_total >= 0.00
        AND sgst_total >= 0.00
        AND igst_total >= 0.00
        AND cess_total >= 0.00
        AND tcs_amount >= 0.00
        AND grand_total >= 0.00
        AND paid_amount >= 0.00
        AND paid_amount <= grand_total
    ),
    CONSTRAINT chk_accounting_invoices_validation_status CHECK (
        validation_status IN ('valid', 'invalid', 'needs_review')
    ),
    CONSTRAINT chk_accounting_invoices_workflow_status CHECK (
        workflow_status IN (
            'draft',
            'needs_review',
            'approved',
            'posted',
            'partially_paid',
            'paid',
            'voided'
        )
    )
);

CREATE UNIQUE INDEX uq_accounting_invoices_extraction_not_null
    ON accounting_invoices (organization_id, extraction_id)
    WHERE extraction_id IS NOT NULL AND workflow_status <> 'voided';

CREATE INDEX idx_accounting_invoices_org_period_status
    ON accounting_invoices (organization_id, period, workflow_status);

CREATE INDEX idx_accounting_invoices_org_dup_lookup
    ON accounting_invoices (
        organization_id,
        direction,
        document_kind,
        normalized_invoice_number
    );


CREATE TABLE accounting_expenses (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    document_id UUID NULL,
    extraction_id UUID NULL,
    party_id UUID NULL,
    vendor_name TEXT NOT NULL,
    expense_date DATE NOT NULL,
    period TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    expense_account_id UUID NULL,
    payment_account_id UUID NULL,
    taxable_amount NUMERIC(14, 2) NOT NULL,
    cgst_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    sgst_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    igst_amount NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    total_amount NUMERIC(14, 2) NOT NULL,
    expense_classification TEXT NOT NULL DEFAULT 'business',
    is_business_expense BOOLEAN NOT NULL DEFAULT TRUE,
    category_confidence NUMERIC(5, 4) NOT NULL DEFAULT 1.0000,
    workflow_status TEXT NOT NULL DEFAULT 'draft',
    posted_journal_id UUID NULL,
    notes TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_accounting_expenses_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_accounting_expenses_document_org
        FOREIGN KEY (document_id, organization_id)
        REFERENCES documents (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_expenses_extraction_org
        FOREIGN KEY (extraction_id, organization_id)
        REFERENCES document_extractions (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_expenses_party_org
        FOREIGN KEY (party_id, organization_id)
        REFERENCES accounting_parties (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_expenses_expense_account_org
        FOREIGN KEY (expense_account_id, organization_id)
        REFERENCES accounts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_expenses_payment_account_org
        FOREIGN KEY (payment_account_id, organization_id)
        REFERENCES accounts (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_accounting_expenses_journal_org
        FOREIGN KEY (posted_journal_id, organization_id)
        REFERENCES journal_entries (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_accounting_expenses_vendor_nonempty CHECK (char_length(btrim(vendor_name)) > 0),
    CONSTRAINT chk_accounting_expenses_period CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    CONSTRAINT chk_accounting_expenses_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_accounting_expenses_amounts CHECK (
        taxable_amount >= 0.00
        AND cgst_amount >= 0.00
        AND sgst_amount >= 0.00
        AND igst_amount >= 0.00
        AND total_amount > 0.00
    ),
    CONSTRAINT chk_accounting_expenses_classification CHECK (
        expense_classification IN ('business', 'personal', 'ambiguous')
    ),
    CONSTRAINT chk_accounting_expenses_status CHECK (
        workflow_status IN ('draft', 'needs_review', 'approved', 'posted', 'rejected')
    )
);

CREATE INDEX idx_accounting_expenses_org_period_status
    ON accounting_expenses (organization_id, period, workflow_status);


CREATE TABLE bookkeeping_review_items (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    task_id UUID NULL,
    entity_type TEXT NOT NULL,
    entity_id UUID NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    suggested_action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    decision JSONB NULL,
    decided_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    decided_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_bookkeeping_review_items_id_org UNIQUE (id, organization_id),
    CONSTRAINT chk_bookkeeping_review_items_entity CHECK (
        entity_type IN (
            'document_extraction',
            'accounting_invoice',
            'accounting_expense',
            'journal_entry',
            'bank_transaction',
            'reconciliation_session'
        )
    ),
    CONSTRAINT chk_bookkeeping_review_items_status CHECK (
        status IN ('pending', 'approved', 'rejected', 'modified')
    ),
    CONSTRAINT chk_bookkeeping_review_items_summary_nonempty CHECK (
        char_length(btrim(summary)) > 0
    )
);

CREATE INDEX idx_bookkeeping_review_items_org_status_created
    ON bookkeeping_review_items (organization_id, status, created_at DESC);

CREATE INDEX idx_bookkeeping_review_items_org_entity
    ON bookkeeping_review_items (organization_id, entity_type, entity_id);


CREATE TABLE bookkeeping_audit_events (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    actor_user_id UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    actor_role TEXT NULL,
    event_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id UUID NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_bookkeeping_audit_events_role CHECK (
        actor_role IS NULL OR actor_role IN ('client', 'reviewer', 'admin', 'system')
    ),
    CONSTRAINT chk_bookkeeping_audit_events_nonempty CHECK (
        char_length(btrim(event_type)) > 0 AND char_length(btrim(entity_type)) > 0
    )
);

CREATE INDEX idx_bookkeeping_audit_events_org_created
    ON bookkeeping_audit_events (organization_id, created_at DESC);

CREATE INDEX idx_bookkeeping_audit_events_org_entity
    ON bookkeeping_audit_events (organization_id, entity_type, entity_id);
