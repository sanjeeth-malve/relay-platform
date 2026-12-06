-- Migration 19: Server-Side Opaque Invitation Authentication Flows (Phase 5 Security Completion)
-- Owner: sanjeet | Scope: Phase 5 — Short-lived opaque flow_id bindings for OAuth / new-tab email verification
-- Dependencies:
--   - Requires Migration 1 (user_profiles).
--   - Requires Migration 17 (organization_invitations).
-- Policy notes:
--   - Schema-agnostic, PostgreSQL 11+-compatible unqualified DDL executed via scripts/migrate.py.
--   - Persists ONLY SHA-256 hashes (`flow_hash`, `token_hash_snapshot`, `accept_proof_hash`), never raw tokens or flow IDs.
--   - Binds each flow to the invitation's `token_hash_snapshot` so resend/token rotation invalidates prior flows.

CREATE TABLE invitation_auth_flows (
    id UUID PRIMARY KEY,
    invitation_id UUID NOT NULL REFERENCES organization_invitations (id) ON DELETE CASCADE,
    flow_hash TEXT NOT NULL,
    token_hash_snapshot TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    consumed_at TIMESTAMPTZ NULL,
    consumed_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    accept_proof_hash TEXT NULL,
    accept_used_at TIMESTAMPTZ NULL,
    CONSTRAINT chk_inv_auth_flows_expiry_after_create CHECK (expires_at > created_at),
    CONSTRAINT chk_inv_auth_flows_consumed_consistency CHECK (
        (consumed_at IS NULL AND consumed_by IS NULL AND accept_proof_hash IS NULL AND accept_used_at IS NULL)
        OR (consumed_at IS NOT NULL AND consumed_by IS NOT NULL AND accept_proof_hash IS NOT NULL)
    ),
    CONSTRAINT chk_inv_auth_flows_accept_used_requires_consumed CHECK (
        accept_used_at IS NULL OR consumed_at IS NOT NULL
    )
);

CREATE UNIQUE INDEX uq_inv_auth_flows_flow_hash
    ON invitation_auth_flows (flow_hash);

CREATE UNIQUE INDEX uq_inv_auth_flows_accept_proof_hash
    ON invitation_auth_flows (accept_proof_hash)
    WHERE accept_proof_hash IS NOT NULL;

CREATE INDEX idx_inv_auth_flows_invitation_created
    ON invitation_auth_flows (invitation_id, created_at DESC);
