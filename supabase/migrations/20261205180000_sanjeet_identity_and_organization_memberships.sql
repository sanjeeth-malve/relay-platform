-- Migration 16: Global identity & organization_memberships foundation (Phase 1)
-- Owner: sanjeet | Scope: Phase 1 — Identity and Organization Membership Redesign
-- Dependencies:
--   - Requires Migration 1 (clients, user_profiles).
--   - Requires Migration 13 (staff_organization_memberships).
--   - Requires Migration 14 (clients.owner_user_id).
-- Compatibility & Rollback considerations:
--   - Strictly additive forward-only DDL; retains legacy columns
--     (`user_profiles.role`, `user_profiles.organization_id`, `clients.owner_user_id`)
--     and `staff_organization_memberships` so existing `documents` composite FKs and
--     legacy routes continue functioning until Phase 10 cleanup.
--   - Never automatically promotes legacy `admin` records into `reviewer` memberships.
-- Policy notes:
--   - Schema-agnostic, PostgreSQL 11+-compatible unqualified DDL executed via scripts/migrate.py.
--   - UUID primary keys are generated explicitly in Python (or via deterministic MD5-UUID
--     conversion during one-time SQL backfill without requiring pgcrypto/uuid-ossp).
--   - `updated_at` timestamps are maintained explicitly in repository transactions (no DB triggers).

CREATE TABLE organization_memberships (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    role TEXT NOT NULL,
    is_owner BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'active',
    granted_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMPTZ NULL,
    CONSTRAINT chk_org_memberships_role CHECK (role IN ('client', 'reviewer')),
    CONSTRAINT chk_org_memberships_status CHECK (status IN ('active', 'suspended', 'revoked')),
    CONSTRAINT chk_org_memberships_owner_role CHECK ((is_owner = FALSE) OR (role = 'client')),
    CONSTRAINT chk_org_memberships_no_self_grant CHECK (
        granted_by IS NULL OR granted_by <> user_id
    ),
    CONSTRAINT chk_org_memberships_revoked_at_consistency CHECK (
        (status = 'revoked' AND revoked_at IS NOT NULL)
        OR (status <> 'revoked' AND revoked_at IS NULL)
    )
);

-- At most one current (active or suspended) membership per (user_id, organization_id).
-- Prevents duplicate memberships and same-organization dual roles while preserving
-- historical `revoked` rows and allowing future re-invitation.
CREATE UNIQUE INDEX uq_org_memberships_user_org_current
    ON organization_memberships (user_id, organization_id)
    WHERE status IN ('active', 'suspended');

-- At most one current (active or suspended) Client membership per person globally.
CREATE UNIQUE INDEX uq_org_memberships_one_client_per_user
    ON organization_memberships (user_id)
    WHERE role = 'client' AND status IN ('active', 'suspended');

-- At most one current (active or suspended) Client owner per organization.
CREATE UNIQUE INDEX uq_org_memberships_one_owner_per_org
    ON organization_memberships (organization_id)
    WHERE role = 'client' AND is_owner = TRUE AND status IN ('active', 'suspended');

CREATE INDEX idx_org_memberships_user_status
    ON organization_memberships (user_id, status, role);

CREATE INDEX idx_org_memberships_org_status
    ON organization_memberships (organization_id, status, role);

CREATE INDEX idx_org_memberships_granted_by
    ON organization_memberships (granted_by)
    WHERE granted_by IS NOT NULL;


-- Preflight validation and idempotent backfill of existing Client and Reviewer records.
-- Legacy `admin` records in `user_profiles` and `staff_organization_memberships` are
-- intentionally NOT promoted to `reviewer` and are preserved untouched for compatibility.
DO $$
DECLARE
    v_count BIGINT;
    v_admin_rec RECORD;
BEGIN
    -- 1. Detect orphaned client profiles without an organization or missing client row.
    SELECT COUNT(*) INTO v_count
    FROM user_profiles AS up
    LEFT JOIN clients AS c ON c.id = up.organization_id
    WHERE up.role = 'client'
      AND (up.organization_id IS NULL OR c.id IS NULL);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'Backfill preflight failed: % client user_profiles row(s) reference missing organizations.', v_count;
    END IF;

    -- 2. Detect orphaned staff_organization_memberships rows.
    SELECT COUNT(*) INTO v_count
    FROM staff_organization_memberships AS som
    LEFT JOIN user_profiles AS up ON up.id = som.user_id
    LEFT JOIN clients AS c ON c.id = som.organization_id
    WHERE up.id IS NULL OR c.id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'Backfill preflight failed: % staff_organization_memberships row(s) reference missing user or organization.', v_count;
    END IF;

    -- 3. Detect invalid clients.owner_user_id pointers.
    SELECT COUNT(*) INTO v_count
    FROM clients AS c
    LEFT JOIN user_profiles AS up ON up.id = c.owner_user_id
    WHERE c.owner_user_id IS NOT NULL
      AND (up.id IS NULL OR up.role <> 'client' OR up.organization_id <> c.id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'Backfill preflight failed: % clients row(s) have invalid owner_user_id references.', v_count;
    END IF;

    -- 4. Detect organizations with clients.owner_user_id IS NULL and multiple client candidates.
    SELECT COUNT(*) INTO v_count
    FROM (
        SELECT c.id
        FROM clients AS c
        JOIN user_profiles AS up
          ON up.organization_id = c.id AND up.role = 'client'
        WHERE c.owner_user_id IS NULL
        GROUP BY c.id
        HAVING COUNT(*) > 1
    ) AS ambiguous_owners;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'Backfill preflight failed: % organization(s) have NULL owner_user_id and multiple client candidates.', v_count;
    END IF;

    -- 5. Detect organizations with zero client owner candidates (active orgs with client users).
    SELECT COUNT(*) INTO v_count
    FROM clients AS c
    WHERE c.owner_user_id IS NULL
      AND c.is_active = TRUE
      AND NOT EXISTS (
          SELECT 1 FROM user_profiles AS up
          WHERE up.organization_id = c.id AND up.role = 'client'
      );
    IF v_count > 0 THEN
        RAISE NOTICE 'Backfill notice: % active organization(s) have no client user_profiles row yet (e.g. dev/unclaimed org).', v_count;
    END IF;

    -- 6. Detect same-organization conflicts between client profile and staff membership.
    SELECT COUNT(*) INTO v_count
    FROM user_profiles AS up
    JOIN staff_organization_memberships AS som
      ON som.user_id = up.id AND som.organization_id = up.organization_id
    WHERE up.role = 'client';
    IF v_count > 0 THEN
        RAISE EXCEPTION 'Backfill preflight failed: % user(s) hold both client profile and staff membership in the same organization.', v_count;
    END IF;

    -- 7. Synchronize clients.owner_user_id for organizations with a sole client user.
    UPDATE clients AS c
    SET owner_user_id = sole.user_id,
        updated_at = NOW()
    FROM (
        SELECT up.organization_id AS org_id, MIN(up.id::text)::uuid AS user_id
        FROM user_profiles AS up
        JOIN clients AS c2 ON c2.id = up.organization_id
        WHERE up.role = 'client' AND c2.owner_user_id IS NULL
        GROUP BY up.organization_id
        HAVING COUNT(*) = 1
    ) AS sole
    WHERE c.id = sole.org_id AND c.owner_user_id IS NULL;

    -- 8. Backfill Client memberships (idempotent).
    INSERT INTO organization_memberships (
        id, user_id, organization_id, role, is_owner, status, granted_by, created_at, updated_at, revoked_at
    )
    SELECT
        (
            substr(md5('client:' || up.id::text || ':' || up.organization_id::text), 1, 8) || '-' ||
            substr(md5('client:' || up.id::text || ':' || up.organization_id::text), 9, 4) || '-' ||
            '4' || substr(md5('client:' || up.id::text || ':' || up.organization_id::text), 14, 3) || '-' ||
            'a' || substr(md5('client:' || up.id::text || ':' || up.organization_id::text), 18, 3) || '-' ||
            substr(md5('client:' || up.id::text || ':' || up.organization_id::text), 21, 12)
        )::uuid,
        up.id,
        up.organization_id,
        'client',
        (c.owner_user_id = up.id),
        CASE WHEN up.is_active THEN 'active' ELSE 'suspended' END,
        NULL,
        up.created_at,
        up.updated_at,
        NULL
    FROM user_profiles AS up
    JOIN clients AS c ON c.id = up.organization_id
    WHERE up.role = 'client'
      AND NOT EXISTS (
          SELECT 1 FROM organization_memberships AS om
          WHERE om.user_id = up.id
            AND om.organization_id = up.organization_id
            AND om.status IN ('active', 'suspended')
      );

    -- 9. Backfill Reviewer memberships from staff_organization_memberships (idempotent).
    INSERT INTO organization_memberships (
        id, user_id, organization_id, role, is_owner, status, granted_by, created_at, updated_at, revoked_at
    )
    SELECT
        (
            substr(md5('reviewer:' || som.id::text), 1, 8) || '-' ||
            substr(md5('reviewer:' || som.id::text), 9, 4) || '-' ||
            '4' || substr(md5('reviewer:' || som.id::text), 14, 3) || '-' ||
            'a' || substr(md5('reviewer:' || som.id::text), 18, 3) || '-' ||
            substr(md5('reviewer:' || som.id::text), 21, 12)
        )::uuid,
        som.user_id,
        som.organization_id,
        'reviewer',
        FALSE,
        CASE WHEN som.is_active AND up.is_active THEN 'active' ELSE 'suspended' END,
        som.granted_by,
        som.created_at,
        som.updated_at,
        NULL
    FROM staff_organization_memberships AS som
    JOIN user_profiles AS up ON up.id = som.user_id
    WHERE som.staff_role = 'reviewer'
      AND NOT EXISTS (
          SELECT 1 FROM organization_memberships AS om
          WHERE om.user_id = som.user_id
            AND om.organization_id = som.organization_id
            AND om.status IN ('active', 'suspended')
      );

    -- 10. Report preserved legacy admin memberships without promoting them.
    FOR v_admin_rec IN
        SELECT som.user_id, som.organization_id, som.is_active
        FROM staff_organization_memberships AS som
        WHERE som.staff_role = 'admin'
    LOOP
        RAISE NOTICE 'Preserved legacy admin staff_organization_memberships record without automatic reviewer promotion: user_id=%, organization_id=%, is_active=%',
            v_admin_rec.user_id, v_admin_rec.organization_id, v_admin_rec.is_active;
    END LOOP;
END $$;
