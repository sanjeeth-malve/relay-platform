-- Migration 14: Self-service business registration, drafts, and 1-account-1-business ownership
-- Owner: sanjeet | Scope: Phase 11D (CR-013)
-- Dependencies:
--   - Requires Migration 1 (clients, user_profiles).
--   - Reuses existing `clients` table as the canonical organization entity (`1 organization = 1 client business`).
-- Rollback considerations:
--   - Strictly additive forward-only DDL; never modifies or drops prior columns/constraints.
--   - Existing seeded/legacy `clients` rows retain `owner_user_id IS NULL`.
-- Policy notes:
--   - Schema-agnostic, PostgreSQL 11+-compatible unqualified DDL executed via scripts/migrate.py.
--   - UUID primary keys are generated explicitly in Python (no database UUID defaults).
--   - TEXT + CHECK constraints mirror Pydantic v2 schemas.
--   - `updated_at` timestamps are maintained explicitly in repository transactions (no DB triggers).
--   - Enforces one account = one business at DB level via:
--       1) `uq_clients_owner_user_id` UNIQUE (owner_user_id) WHERE owner_user_id IS NOT NULL
--       2) `uq_business_registrations_user` UNIQUE (user_id)
--       3) `uq_business_registrations_org` UNIQUE (organization_id)
--       4) Existing `user_profiles.id` PK + `chk_user_profiles_role_org_scope`.

ALTER TABLE clients
    ADD COLUMN owner_user_id UUID NULL;

CREATE UNIQUE INDEX uq_clients_owner_user_id
    ON clients (owner_user_id)
    WHERE owner_user_id IS NOT NULL;


CREATE TABLE business_registrations (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL,
    organization_id UUID NULL REFERENCES clients (id) ON DELETE RESTRICT,
    status TEXT NOT NULL DEFAULT 'draft',
    submission_idempotency_key TEXT NULL,
    submission_payload_hash TEXT NULL,

    -- Step 1: Owner information
    owner_full_name TEXT NULL,
    owner_email TEXT NULL,
    owner_email_verified BOOLEAN NOT NULL DEFAULT FALSE,
    owner_mobile TEXT NULL,
    owner_designation TEXT NULL,
    owner_alt_contact TEXT NULL,

    -- Step 2: Business identity
    business_display_name TEXT NULL,
    legal_business_name TEXT NULL,
    business_type TEXT NULL,
    industry_category TEXT NULL,
    business_constitution TEXT NULL,
    business_description TEXT NULL,
    logo_storage_path TEXT NULL,

    -- Step 3: GST & tax details (PAN stored only as masked representation + SHA-256 hash)
    gst_registered BOOLEAN NULL,
    gstin TEXT NULL,
    gst_state_code TEXT NULL,
    composition_scheme BOOLEAN NOT NULL DEFAULT FALSE,
    pan_masked TEXT NULL,
    pan_sha256 TEXT NULL,

    -- Step 4: Business addresses (JSONB documents: principal place & optional distinct billing)
    principal_address JSONB NULL,
    billing_same_as_principal BOOLEAN NOT NULL DEFAULT TRUE,
    billing_address JSONB NULL,

    -- Step 5: Bookkeeping setup
    financial_year TEXT NULL,
    accounting_basis TEXT NULL,
    base_currency TEXT NOT NULL DEFAULT 'INR',
    filing_frequency TEXT NULL,

    -- Step 6: Legal consent & review
    accuracy_confirmed BOOLEAN NOT NULL DEFAULT FALSE,
    terms_accepted BOOLEAN NOT NULL DEFAULT FALSE,
    privacy_acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
    consent_version TEXT NULL,
    accepted_at TIMESTAMPTZ NULL,

    -- Provisioning & recovery metadata
    completed_at TIMESTAMPTZ NULL,
    blocked_reason TEXT NULL,
    last_error_code TEXT NULL,
    last_error_message TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_business_registrations_user UNIQUE (user_id),
    CONSTRAINT uq_business_registrations_org UNIQUE (organization_id),
    CONSTRAINT chk_business_registrations_status CHECK (
        status IN ('draft', 'submitting', 'completed', 'blocked')
    ),
    CONSTRAINT chk_business_registrations_completed_org CHECK (
        (status = 'completed' AND organization_id IS NOT NULL AND completed_at IS NOT NULL)
        OR (status <> 'completed' AND organization_id IS NULL)
    ),
    CONSTRAINT chk_business_registrations_gstin CHECK (
        gstin IS NULL OR (char_length(gstin) = 15 AND gstin = upper(gstin))
    ),
    CONSTRAINT chk_business_registrations_gst_state CHECK (
        gst_state_code IS NULL OR gst_state_code ~ '^[0-9]{2}$'
    ),
    CONSTRAINT chk_business_registrations_currency CHECK (base_currency = 'INR'),
    CONSTRAINT chk_business_registrations_accounting_basis CHECK (
        accounting_basis IS NULL OR accounting_basis IN ('accrual', 'cash')
    ),
    CONSTRAINT chk_business_registrations_filing_frequency CHECK (
        filing_frequency IS NULL
        OR filing_frequency IN ('monthly', 'quarterly', 'composition', 'none')
    )
);

CREATE UNIQUE INDEX uq_business_registrations_user_idem
    ON business_registrations (user_id, submission_idempotency_key)
    WHERE submission_idempotency_key IS NOT NULL;

CREATE INDEX idx_business_registrations_status_updated
    ON business_registrations (status, updated_at DESC);
