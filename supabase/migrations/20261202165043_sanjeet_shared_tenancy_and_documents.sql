-- Migration 1: Shared core tenancy, user profiles, and document metadata tables
-- Owner: sanjeet | Scope: CR-007 (clients, user_profiles, documents)
-- Policy notes:
--   - PostgreSQL 11+-compatible, schema-agnostic unqualified DDL; executed transactionally
--     by scripts/migrate.py with SET LOCAL search_path TO "<DB_SCHEMA>".
--   - UUID primary keys are generated explicitly in Python (no database UUID default function).
--   - TEXT + CHECK constraints used in place of custom ENUM types for forward-only migrations.
--   - User profiles enforce global staff vs tenant-bound clients and use is_active = FALSE
--     soft-deactivation because referenced document uploader FKs use ON DELETE RESTRICT.
--   - updated_at columns are maintained explicitly by database repositories (no DB triggers).
--   - Row Level Security (RLS), triggers, and seed records are intentionally excluded.

CREATE TABLE clients (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL,
    gstin TEXT NULL,
    state_code TEXT NOT NULL,
    business_type TEXT NOT NULL,
    filing_frequency TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_clients_name_nonempty CHECK (char_length(btrim(name)) > 0),
    CONSTRAINT chk_clients_gstin_len CHECK (
        gstin IS NULL OR (char_length(gstin) = 15 AND gstin = upper(gstin))
    ),
    CONSTRAINT chk_clients_state_code CHECK (state_code ~ '^[0-9]{2}$'),
    CONSTRAINT chk_clients_business_type_nonempty CHECK (char_length(btrim(business_type)) > 0),
    CONSTRAINT chk_clients_filing_frequency_nonempty CHECK (
        char_length(btrim(filing_frequency)) > 0
    )
);

CREATE UNIQUE INDEX uq_clients_gstin_not_null
    ON clients (gstin)
    WHERE gstin IS NOT NULL;

CREATE INDEX idx_clients_created_at
    ON clients (created_at DESC);


CREATE TABLE user_profiles (
    id UUID PRIMARY KEY,
    organization_id UUID NULL REFERENCES clients (id) ON DELETE RESTRICT,
    role TEXT NOT NULL,
    display_name TEXT NULL,
    email TEXT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_user_profiles_id_role UNIQUE (id, role),
    CONSTRAINT uq_user_profiles_id_role_org UNIQUE (id, role, organization_id),
    CONSTRAINT chk_user_profiles_role CHECK (role IN ('client', 'reviewer', 'admin')),
    CONSTRAINT chk_user_profiles_role_org_scope CHECK (
        (role = 'client' AND organization_id IS NOT NULL)
        OR (role IN ('reviewer', 'admin') AND organization_id IS NULL)
    ),
    CONSTRAINT chk_user_profiles_email_nonempty CHECK (
        email IS NULL OR char_length(btrim(email)) > 0
    )
);

CREATE UNIQUE INDEX uq_user_profiles_email_not_null
    ON user_profiles (lower(email))
    WHERE email IS NOT NULL;

CREATE INDEX idx_user_profiles_org_created
    ON user_profiles (organization_id, created_at DESC);

CREATE INDEX idx_user_profiles_role
    ON user_profiles (role);


CREATE TABLE documents (
    id UUID PRIMARY KEY,
    -- Mapped to DocumentOut.client_id in repository/API serialization to preserve OpenAPI.
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    client_uploaded_by UUID NULL,
    client_uploader_role TEXT NULL,
    staff_uploaded_by UUID NULL,
    staff_uploader_role TEXT NULL,
    kind TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'uploaded',
    original_filename TEXT NULL,
    content_type TEXT NULL,
    size_bytes BIGINT NULL,
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_documents_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_documents_storage_path UNIQUE (storage_path),
    CONSTRAINT fk_documents_client_uploader
        FOREIGN KEY (client_uploaded_by, client_uploader_role, organization_id)
        REFERENCES user_profiles (id, role, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_documents_staff_uploader
        FOREIGN KEY (staff_uploaded_by, staff_uploader_role)
        REFERENCES user_profiles (id, role)
        ON DELETE RESTRICT,
    CONSTRAINT chk_documents_uploader_mutex CHECK (
        (
            client_uploaded_by IS NULL
            AND client_uploader_role IS NULL
            AND staff_uploaded_by IS NULL
            AND staff_uploader_role IS NULL
        )
        OR (
            client_uploaded_by IS NOT NULL
            AND client_uploader_role IS NOT NULL
            AND client_uploader_role = 'client'
            AND staff_uploaded_by IS NULL
            AND staff_uploader_role IS NULL
        )
        OR (
            client_uploaded_by IS NULL
            AND client_uploader_role IS NULL
            AND staff_uploaded_by IS NOT NULL
            AND staff_uploader_role IS NOT NULL
            AND staff_uploader_role IN ('reviewer', 'admin')
        )
    ),
    CONSTRAINT chk_documents_kind CHECK (
        kind IN ('invoice', 'bank_statement', 'policy', 'resume', 'other')
    ),
    CONSTRAINT chk_documents_status CHECK (
        status IN ('uploaded', 'processing', 'processed', 'failed')
    ),
    CONSTRAINT chk_documents_storage_path_nonempty CHECK (char_length(btrim(storage_path)) > 0),
    CONSTRAINT chk_documents_size_bytes CHECK (size_bytes IS NULL OR size_bytes >= 0)
);

CREATE INDEX idx_documents_org_created
    ON documents (organization_id, created_at DESC);

CREATE INDEX idx_documents_org_kind_status
    ON documents (organization_id, kind, status);

CREATE INDEX idx_documents_client_uploaded_by
    ON documents (client_uploaded_by)
    WHERE client_uploaded_by IS NOT NULL;

CREATE INDEX idx_documents_staff_uploaded_by
    ON documents (staff_uploaded_by)
    WHERE staff_uploaded_by IS NOT NULL;
