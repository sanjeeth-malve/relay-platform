-- Migration 2: Bookkeeping Document Extractions table
-- Owner: sanjeet | Scope: Bookkeeping Phase 2 (CR-009)
-- Policy notes:
--   - PostgreSQL 11+-compatible, schema-agnostic unqualified DDL; executed transactionally
--     by scripts/migrate.py with SET LOCAL search_path TO "<DB_SCHEMA>".
--   - Python-generated UUID primary keys (no database UUID default function).
--   - TEXT + CHECK constraints used instead of PostgreSQL custom ENUM types.
--   - Composite tenant FK references documents (id, organization_id) ON DELETE RESTRICT.
--   - Nullable task_id / agent_run_id columns intentionally omit FKs until Lead-owned
--     Migration 2 shared tables (tasks, agent_runs) are migrated.
--   - updated_at columns are repository-managed (no DB triggers).

CREATE TABLE document_extractions (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    document_id UUID NOT NULL,
    task_id UUID NULL,
    agent_run_id UUID NULL,
    idempotency_key TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    llm_mode TEXT NOT NULL,
    model_id TEXT NULL,
    prompt_version TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    doc_type TEXT NOT NULL DEFAULT 'other',
    extraction_method TEXT NOT NULL DEFAULT 'pdf_text',
    page_count INTEGER NULL,
    ocr_used BOOLEAN NOT NULL DEFAULT FALSE,
    classification_confidence NUMERIC(5, 4) NULL,
    overall_confidence NUMERIC(5, 4) NULL,
    extracted_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    field_confidences JSONB NOT NULL DEFAULT '{}'::jsonb,
    source_evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    validation_status TEXT NOT NULL DEFAULT 'not_validated',
    validation_errors JSONB NOT NULL DEFAULT '[]'::jsonb,
    validation_warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    token_usage JSONB NULL,
    attempt_count INTEGER NOT NULL DEFAULT 1,
    error_code TEXT NULL,
    error_message TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_document_extractions_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_document_extractions_document_org
        FOREIGN KEY (document_id, organization_id)
        REFERENCES documents (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT uq_document_extractions_dedup
        UNIQUE (organization_id, document_id, content_sha256, extractor_version),
    CONSTRAINT uq_document_extractions_org_idempotency
        UNIQUE (organization_id, idempotency_key),
    CONSTRAINT chk_document_extractions_idempotency_nonempty
        CHECK (char_length(btrim(idempotency_key)) > 0),
    CONSTRAINT chk_document_extractions_sha256_len
        CHECK (char_length(content_sha256) = 64),
    CONSTRAINT chk_document_extractions_version_nonempty
        CHECK (char_length(btrim(extractor_version)) > 0),
    CONSTRAINT chk_document_extractions_prompt_version_nonempty
        CHECK (char_length(btrim(prompt_version)) > 0),
    CONSTRAINT chk_document_extractions_llm_mode
        CHECK (llm_mode IN ('fake', 'real')),
    CONSTRAINT chk_document_extractions_status
        CHECK (status IN ('pending', 'processing', 'completed', 'needs_review', 'failed')),
    CONSTRAINT chk_document_extractions_doc_type
        CHECK (
            doc_type IN (
                'sales_invoice',
                'purchase_invoice',
                'expense_receipt',
                'bank_statement',
                'other'
            )
        ),
    CONSTRAINT chk_document_extractions_method
        CHECK (extraction_method IN ('pdf_text', 'ocr_vision', 'hybrid', 'fake')),
    CONSTRAINT chk_document_extractions_page_count
        CHECK (page_count IS NULL OR page_count >= 1),
    CONSTRAINT chk_document_extractions_class_conf
        CHECK (
            classification_confidence IS NULL
            OR (classification_confidence >= 0.0 AND classification_confidence <= 1.0)
        ),
    CONSTRAINT chk_document_extractions_overall_conf
        CHECK (
            overall_confidence IS NULL
            OR (overall_confidence >= 0.0 AND overall_confidence <= 1.0)
        ),
    CONSTRAINT chk_document_extractions_validation_status
        CHECK (
            validation_status IN ('not_validated', 'valid', 'invalid', 'needs_review')
        ),
    CONSTRAINT chk_document_extractions_attempt_count
        CHECK (attempt_count >= 1)
);

CREATE INDEX idx_document_extractions_org_created
    ON document_extractions (organization_id, created_at DESC);

CREATE INDEX idx_document_extractions_org_doc_created
    ON document_extractions (organization_id, document_id, created_at DESC);

CREATE INDEX idx_document_extractions_org_status
    ON document_extractions (organization_id, status);

CREATE INDEX idx_document_extractions_task_id
    ON document_extractions (task_id)
    WHERE task_id IS NOT NULL;
