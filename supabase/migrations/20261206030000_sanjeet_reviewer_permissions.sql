-- Migration 20: Granular Reviewer Permissions (Phase 6 Tasks 6.5 & 6.6)
-- Owner: sanjeet | Scope: Phase 6 — Separate correction, revalidation, approval, and posting permissions
-- Dependencies:
--   - Requires Migration 16 (organization_memberships).
-- Policy notes:
--   - Schema-agnostic, PostgreSQL 11+-compatible unqualified DDL executed via scripts/migrate.py.
--   - Nullable `permissions` JSONB array: NULL preserves default reviewer permissions
--     (`review.correct`, `review.revalidate`, `review.approve`) without granting `accounting.post`.
--   - Explicit `permissions` array grants ONLY the listed permissions (no implicit escalation).

ALTER TABLE organization_memberships
    ADD COLUMN IF NOT EXISTS permissions JSONB NULL;

ALTER TABLE organization_memberships
    ADD CONSTRAINT chk_org_memberships_permissions_array
    CHECK (permissions IS NULL OR jsonb_typeof(permissions) = 'array');

ALTER TABLE organization_memberships
    ADD CONSTRAINT chk_org_memberships_client_no_reviewer_perms
    CHECK (role <> 'client' OR permissions IS NULL);
