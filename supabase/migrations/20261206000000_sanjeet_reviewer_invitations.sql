-- Migration 17: Secure Reviewer Invitation System (Phase 3)
-- Owner: sanjeet | Scope: Phase 3 — Organization-bound, email-bound Reviewer invitations
-- Dependencies:
--   - Requires Migration 1 (clients, user_profiles).
--   - Requires Migration 16 (organization_memberships).
-- Policy notes:
--   - Schema-agnostic, PostgreSQL 11+-compatible unqualified DDL executed via scripts/migrate.py.
--   - Stores ONLY cryptographic token_hash (never plaintext tokens).
--   - Keeps email delivery_status strictly separate from invitation lifecycle status.
--   - Enforces invited_role = 'reviewer' at the database constraint level.

CREATE TABLE organization_invitations (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    invited_email TEXT NOT NULL,
    invited_by UUID NOT NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    invited_role TEXT NOT NULL DEFAULT 'reviewer',
    token_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    expires_at TIMESTAMPTZ NOT NULL,
    accepted_at TIMESTAMPTZ NULL,
    accepted_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    cancelled_at TIMESTAMPTZ NULL,
    delivery_status TEXT NOT NULL DEFAULT 'not_configured',
    delivery_error TEXT NULL,
    last_sent_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_org_invitations_role CHECK (invited_role = 'reviewer'),
    CONSTRAINT chk_org_invitations_email_normalized CHECK (
        invited_email = LOWER(TRIM(invited_email)) AND invited_email <> ''
    ),
    CONSTRAINT chk_org_invitations_status CHECK (
        status IN ('pending', 'accepted', 'cancelled', 'expired')
    ),
    CONSTRAINT chk_org_invitations_delivery_status CHECK (
        delivery_status IN ('sent', 'not_configured', 'failed', 'skipped')
    ),
    CONSTRAINT chk_org_invitations_accepted_consistency CHECK (
        (status = 'accepted' AND accepted_at IS NOT NULL AND accepted_by IS NOT NULL)
        OR (status <> 'accepted' AND accepted_at IS NULL AND accepted_by IS NULL)
    ),
    CONSTRAINT chk_org_invitations_cancelled_consistency CHECK (
        (status = 'cancelled' AND cancelled_at IS NOT NULL)
        OR (status <> 'cancelled' AND cancelled_at IS NULL)
    ),
    CONSTRAINT chk_org_invitations_expiry_after_create CHECK (expires_at > created_at),
    CONSTRAINT chk_org_invitations_no_self_accept CHECK (
        accepted_by IS NULL OR accepted_by <> invited_by
    )
);

CREATE UNIQUE INDEX uq_org_invitations_token_hash
    ON organization_invitations (token_hash);

-- At most one active pending invitation per (organization_id, normalized invited_email).
CREATE UNIQUE INDEX uq_org_invitations_pending_org_email
    ON organization_invitations (organization_id, invited_email)
    WHERE status = 'pending';

CREATE INDEX idx_org_invitations_org_status_created
    ON organization_invitations (organization_id, status, created_at DESC);

CREATE INDEX idx_org_invitations_email_status
    ON organization_invitations (invited_email, status);
