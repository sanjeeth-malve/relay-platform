# RELAY — Global Identity & Organization Membership Architecture (Phase 1)

> **Status:** Implemented (Phase 1 backend & schema foundation).  
> **Migration:** `supabase/migrations/20261205180000_sanjeet_identity_and_organization_memberships.sql` (Migration 16)

---

## 1. Global Identity Model

- **`user_profiles`** represents the global person (`id`, `email`, `display_name`, `is_active`, `job_title`, `timezone`, `avatar_storage_path`, `preferences_json`, `created_at`, `updated_at`).
- A single person has one RELAY account and one `user_profiles` row.
- **Compatibility columns retained:** `user_profiles.role` and `user_profiles.organization_id` (plus `chk_user_profiles_role_org_scope`) are retained during the compatibility period because `documents` (`fk_documents_client_uploader`, `fk_documents_staff_uploader`) and legacy routes still reference them. They will be retired only in Phase 10 after all dependent paths are migrated.

---

## 2. Organization Membership Model (`organization_memberships`)

- **Business roles (`BusinessRole`):** Strictly `client` and `reviewer`. `admin` is **never** created in `organization_memberships`.
- **Lifecycle statuses (`MembershipStatus`):** `active`, `suspended`, `revoked`.
  - Historical `revoked` rows are preserved (`revoked_at IS NOT NULL`) and never deleted.
  - A revoked reviewer may be re-invited in Phase 3 by inserting a new `active` row while keeping the historical `revoked` row intact.
- **Database-enforced invariants:**
  - `chk_org_memberships_role`: `role IN ('client', 'reviewer')`
  - `chk_org_memberships_status`: `status IN ('active', 'suspended', 'revoked')`
  - `chk_org_memberships_owner_role`: `(is_owner = FALSE) OR (role = 'client')`
  - `chk_org_memberships_no_self_grant`: `granted_by IS NULL OR granted_by <> user_id`
  - `chk_org_memberships_revoked_at_consistency`: `revoked_at` is non-null iff `status = 'revoked'`
  - `uq_org_memberships_user_org_current`: `UNIQUE (user_id, organization_id) WHERE status IN ('active', 'suspended')` — prevents duplicate memberships and prevents a user from being both `client` and `reviewer` in the same organization.
  - `uq_org_memberships_one_client_per_user`: `UNIQUE (user_id) WHERE role = 'client' AND status IN ('active', 'suspended')` — enforces at most one Client membership per person globally.
  - `uq_org_memberships_one_owner_per_org`: `UNIQUE (organization_id) WHERE role = 'client' AND is_owner = TRUE AND status IN ('active', 'suspended')` — enforces at most one Client owner per organization.

---

## 3. Ownership Authority & Transactional Guarantees

- **Authoritative ownership:** `organization_memberships.is_owner = TRUE` (`role = 'client'`, `status = 'active'`) is the authoritative ownership record.
- **Compatibility synchronization:** `clients.owner_user_id` is updated atomically in the same transaction on organization creation (`submit_business_registration`), membership creation (`create_organization_membership`), backfill (`backfill_organization_memberships`), and ownership transfer (`transfer_organization_ownership`).
- **Exactly-one-owner enforcement:** Because a unique partial index enforces *at most* one owner (not *at least* one), `backend/db/memberships.py` enforces:
  - Per-organization PostgreSQL advisory lock (`_acquire_org_ownership_lock`) + `FOR UPDATE` row locks on `clients` and `organization_memberships`.
  - `suspend_organization_membership` and `revoke_organization_membership` refuse to suspend/revoke an active `is_owner = TRUE` row (`ConflictError`) without a prior `transfer_organization_ownership`.
  - `check_ownership_consistency` detects any divergence between `clients.owner_user_id` and `organization_memberships.is_owner`.
- **Remaining limitation:** Direct out-of-band SQL edits bypassing `backend/db/memberships.py` could still create an ownerless `clients` row; `check_ownership_consistency` should be run during operational audits.

---

## 4. Tenant Authorization Rules & Legacy Compatibility

- **Membership resolution (`backend/auth/dependencies.py`):**
  - `_resolve_prod_auth_context` inspects `organization_memberships` first when the user has membership rows.
  - When `X-Organization-Id` is provided, `verify_organization_membership` confirms the user profile is active, the client org is active, and the user has an `active` membership in that org, deriving `AuthContext.role` from the DB membership (`client` or `reviewer`) — supporting dual-role users across different organizations.
  - Suspended or revoked memberships immediately fail with `403 ForbiddenError`, even if a legacy `staff_organization_memberships` row still exists (`verify_staff_org_membership` and `list_authorized_organizations_for_staff` in `backend/db/tenancy.py`).
- **Membership-aware dependencies:**
  - `require_client_membership`: requires active `client` membership.
  - `require_reviewer_membership`: requires active `reviewer` membership (rejects `client`-only).
  - `require_owner_membership`: requires active `client` membership with `is_owner = True`.
  - `resolve_organization_access_context`: returns `OrganizationAccessContext` derived strictly from DB memberships.

---

## 5. Legacy `admin` Handling & Migration/Backfill

- **Backfill (`20261205180000_sanjeet_identity_and_organization_memberships.sql` & `backfill_organization_memberships`):**
  - Validates preflight invariants (rejects orphaned client profiles, orphaned staff memberships, invalid `owner_user_id`, ambiguous multi-candidate owners, and same-org client/staff conflicts).
  - Backfills `user_profiles (role='client')` -> `organization_memberships (role='client')` and `staff_organization_memberships (staff_role='reviewer')` -> `organization_memberships (role='reviewer')` idempotently.
  - **Legacy `admin` records:** Preserved untouched in `user_profiles` and `staff_organization_memberships`; **never** promoted to `reviewer` in `organization_memberships`. Operational endpoints (`GET /api/v1/health/ops`, `POST /api/v1/reviews/{id}/reassign`) remain restricted via existing `require_reviewer` / `Role.admin` checks until a dedicated platform-operator mechanism is approved.

---

## 6. `/api/v1/auth/me` Compatibility Contract

`AuthMeOut` (`backend/api/routes/auth.py`) retains all existing fields (`user_id`, `organization_id`, `role`, `is_active`, `client`, `authorized_organizations`) and adds backward-compatible membership fields:
- `memberships: list[OrganizationMembership]`
- `active_membership: OrganizationMembership | None`
- `available_workspaces: list[WorkspaceType]` (`"my_business"`, `"review_work"`)
- `is_owner: bool`

---

## 7. Remaining Legacy Dependencies (Deferred to Later Phases)

- `documents.fk_documents_client_uploader` and `documents.fk_documents_staff_uploader` still reference `user_profiles(id, role, organization_id)` and `user_profiles(id, role)`.
- `staff_organization_memberships` remains for legacy `admin` operational access and pre-Migration-16 test compatibility.
- Frontend workspace switcher (`My Business` vs `Review Work`), Phase 2 onboarding updates, Phase 3 invitation endpoints, and Phase 10 legacy cleanup are intentionally deferred.
