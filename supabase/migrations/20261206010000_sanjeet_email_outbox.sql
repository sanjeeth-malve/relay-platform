-- Migration 18: Transactional Email Outbox & Invitation Delivery Statuses (Phase 4)
-- Owner: sanjeet | Scope: Phase 4 — Durable transactional email outbox, idempotency, leases, and key versioning
-- Dependencies:
--   - Requires Migration 1 (clients, user_profiles).
--   - Requires Migration 17 (organization_invitations).
-- Policy notes:
--   - Schema-agnostic, PostgreSQL 11+-compatible unqualified DDL executed via scripts/migrate.py.
--   - Never stores plaintext invitation tokens in template_vars or logs.
--   - Enforces at the database level that terminal rows (sent, dead_letter, cancelled) retain no encrypted_context.
--   - Preserves strict separation between failed and uncertain delivery outcomes.

ALTER TABLE organization_invitations
    DROP CONSTRAINT chk_org_invitations_delivery_status;

ALTER TABLE organization_invitations
    ADD CONSTRAINT chk_org_invitations_delivery_status CHECK (
        delivery_status IN ('queued', 'sent', 'uncertain', 'not_configured', 'failed', 'skipped')
    );

CREATE TABLE email_outbox (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    email_type TEXT NOT NULL,
    recipient_email TEXT NOT NULL,
    template_id TEXT NOT NULL,
    template_version TEXT NOT NULL,
    template_vars JSONB NOT NULL DEFAULT '{}'::jsonb,
    encrypted_context TEXT NULL,
    encryption_key_id TEXT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_attempt_at TIMESTAMPTZ NULL,
    locked_by TEXT NULL,
    locked_at TIMESTAMPTZ NULL,
    lease_expires_at TIMESTAMPTZ NULL,
    lease_fencing_token BIGINT NOT NULL DEFAULT 0,
    provider_name TEXT NULL,
    provider_message_id TEXT NULL,
    provider_idempotency_key TEXT NOT NULL,
    last_error_code TEXT NULL,
    last_error_classification TEXT NULL,
    last_error_message TEXT NULL,
    idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    correlation_type TEXT NULL,
    correlation_id UUID NULL,
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    sent_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_email_outbox_email_type_nonempty CHECK (length(trim(email_type)) > 0),
    CONSTRAINT chk_email_outbox_template_nonempty CHECK (
        length(trim(template_id)) > 0 AND length(trim(template_version)) > 0
    ),
    CONSTRAINT chk_email_outbox_recipient_normalized CHECK (
        recipient_email = LOWER(TRIM(recipient_email)) AND recipient_email <> ''
    ),
    CONSTRAINT chk_email_outbox_status CHECK (
        status IN (
            'pending',
            'processing',
            'retry_scheduled',
            'sent',
            'uncertain',
            'failed',
            'dead_letter',
            'cancelled'
        )
    ),
    CONSTRAINT chk_email_outbox_attempts CHECK (
        attempt_count >= 0 AND max_attempts >= 1 AND attempt_count <= max_attempts
    ),
    CONSTRAINT chk_email_outbox_error_class CHECK (
        last_error_classification IS NULL
        OR last_error_classification IN ('transient', 'permanent', 'uncertain')
    ),
    CONSTRAINT chk_email_outbox_encryption_pair CHECK (
        (encrypted_context IS NULL AND encryption_key_id IS NULL)
        OR (encrypted_context IS NOT NULL AND encryption_key_id IS NOT NULL)
    ),
    CONSTRAINT chk_email_outbox_terminal_no_secret CHECK (
        status NOT IN ('sent', 'dead_letter', 'cancelled')
        OR (encrypted_context IS NULL AND encryption_key_id IS NULL)
    ),
    CONSTRAINT chk_email_outbox_sent_consistency CHECK (
        (status = 'sent' AND sent_at IS NOT NULL) OR (status <> 'sent')
    ),
    CONSTRAINT chk_email_outbox_provider_idempotency_len CHECK (
        length(provider_idempotency_key) BETWEEN 1 AND 256
    ),
    CONSTRAINT chk_email_outbox_correlation_pair CHECK (
        (correlation_type IS NULL AND correlation_id IS NULL)
        OR (correlation_type IS NOT NULL AND correlation_id IS NOT NULL)
    )
);

CREATE UNIQUE INDEX uq_email_outbox_org_idempotency
    ON email_outbox (organization_id, idempotency_key);

CREATE INDEX idx_email_outbox_poll_due
    ON email_outbox (next_attempt_at ASC, created_at ASC, id ASC)
    WHERE status IN ('pending', 'retry_scheduled');

CREATE INDEX idx_email_outbox_processing_lease
    ON email_outbox (lease_expires_at ASC)
    WHERE status = 'processing' AND lease_expires_at IS NOT NULL;

CREATE INDEX idx_email_outbox_org_status_created
    ON email_outbox (organization_id, status, created_at DESC);

CREATE INDEX idx_email_outbox_correlation
    ON email_outbox (organization_id, correlation_type, correlation_id)
    WHERE correlation_id IS NOT NULL;

CREATE INDEX idx_email_outbox_encryption_key
    ON email_outbox (encryption_key_id)
    WHERE encrypted_context IS NOT NULL;
