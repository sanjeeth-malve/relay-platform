-- Migration 13: Explicit staff-to-organization memberships (WP-11B / CR-012)
-- Owner: sanjeet | Forward-only DDL (do not edit or rollback destructively; reverse only via future forward migration)
-- Policy notes:
--   - Schema-agnostic, PostgreSQL 11+-compatible unqualified DDL executed via scripts/migrate.py.
--   - UUID primary keys are supplied explicitly by Python application/repository code (no database UUID defaults).
--   - Composite FK (user_id, staff_role) -> user_profiles (id, role) with CHECK (staff_role IN ('reviewer', 'admin'))
--     guarantees client user profiles can NEVER hold entries in staff_organization_memberships and prevents
--     mutating user_profiles.role to 'client' while staff memberships exist.
--   - Does NOT insert default memberships or auto-grant access to existing organizations.
--   - Revocation uses soft deactivation (is_active = FALSE) preserving audit trail lineage (ON DELETE RESTRICT).

CREATE TABLE staff_organization_memberships (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL,
    staff_role TEXT NOT NULL,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    granted_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_staff_org_memberships_user_org UNIQUE (user_id, organization_id),
    CONSTRAINT chk_staff_org_memberships_role CHECK (staff_role IN ('reviewer', 'admin')),
    CONSTRAINT chk_staff_org_memberships_no_self_grant CHECK (
        granted_by IS NULL OR granted_by <> user_id
    ),
    CONSTRAINT fk_staff_org_memberships_staff_profile
        FOREIGN KEY (user_id, staff_role)
        REFERENCES user_profiles (id, role)
        ON DELETE RESTRICT
);

CREATE INDEX idx_staff_org_memberships_user_active
    ON staff_organization_memberships (user_id, organization_id)
    WHERE is_active = TRUE;

CREATE INDEX idx_staff_org_memberships_org_active
    ON staff_organization_memberships (organization_id, user_id)
    WHERE is_active = TRUE;

CREATE INDEX idx_staff_org_memberships_granted_by
    ON staff_organization_memberships (granted_by)
    WHERE granted_by IS NOT NULL;
