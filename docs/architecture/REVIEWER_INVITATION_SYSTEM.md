# RELAY — Secure Reviewer Invitation System (Phase 3)

> **Status:** Implemented locally (Migration 17, backend API, delivery seam, OpenAPI/TS types, unit & live PostgreSQL tests).  
> **Migration:** `supabase/migrations/20261206000000_sanjeet_reviewer_invitations.sql` (Migration 17)  
> **Depends on:** Phase 1 (`organization_memberships`, Migration 16) and Phase 2 (server-side Supabase Auth `email_confirmed_at` verification).

---

## 1. Invitation Lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending : Owner creates invitation
    pending --> pending : Owner resends (rotates token_hash, extends expires_at)
    pending --> accepted : Verified intended recipient accepts (atomic tx)
    pending --> cancelled : Owner cancels (invalidates token immediately)
    pending --> expired : expires_at elapsed (lazy or on-attempt transition)
```

- **Invitation `status`:** `pending | accepted | cancelled | expired`.
- **Delivery `delivery_status` (kept strictly separate):** `sent | not_configured | failed | skipped`. Creating an invitation never implies email delivery succeeded.

---

## 2. Database Schema & Constraints (`organization_invitations`)

- `invited_role` constrained to `'reviewer'` (`chk_org_invitations_role`).
- `invited_email` normalized lowercase/trimmed (`chk_org_invitations_email_normalized`).
- `token_hash` unique (`uq_org_invitations_token_hash`); plaintext token is never stored.
- `uq_org_invitations_pending_org_email`: partial unique index on `(organization_id, invited_email) WHERE status = 'pending'`.
- `chk_org_invitations_accepted_consistency` & `chk_org_invitations_cancelled_consistency`: enforce timestamp/actor consistency with state.
- `chk_org_invitations_no_self_accept`: prevents `accepted_by = invited_by`.

---

## 3. Token Generation, Storage & Validation

- Generated with `secrets.token_urlsafe(32)` (>= 256 bits of cryptographic entropy).
- Hashed with SHA-256 (`hash_invitation_token`) before persistence; verified with `hmac.compare_digest`.
- Never logged, stored in plaintext, included in exception/audit payloads, or returned in API responses.
- Resending overwrites `token_hash` and `expires_at` in-place on the single `pending` row, immediately invalidating the prior token.

---

## 4. API Endpoints & Authorization

| Endpoint | Auth | Purpose |
| :--- | :--- | :--- |
| `POST /api/v1/invitations` | `require_owner_membership` + `require_verified_email` | Create Reviewer invitation for owner's org (`email`, `expires_in_hours`). |
| `GET /api/v1/invitations` | `require_owner_membership` | List invitations (`?status=` optional) for owner's org. |
| `POST /api/v1/invitations/{id}/resend` | `require_owner_membership` + `require_verified_email` | Rotate token, extend expiry, and invoke delivery adapter. |
| `POST /api/v1/invitations/{id}/cancel` | `require_owner_membership` | Cancel pending invitation (idempotent). |
| `POST /api/v1/invitations/inspect` | Public (token-bound) | Return non-disclosing preview (`organization_name`, `invited_email_masked`, `status`, `can_accept`). |
| `POST /api/v1/invitations/accept` | `get_verified_jwt_identity` | Verify `email_confirmed_at` + matching email and atomically create `reviewer` membership. |

---

## 5. Acceptance Transaction & Concurrency

`accept_reviewer_invitation` locks the `organization_invitations` row (`FOR UPDATE` on PostgreSQL), verifies:
1. Authoritative Supabase `email_verified` and `email == invited_email`.
2. Status is `pending` and `expires_at > now` (or idempotent replay by the exact same `accepted_by` with an active `reviewer` membership).
3. Target org is active and user has no `active`/`suspended` membership in that org (never overwrites an existing `client` membership in another org and never silently reactivates a `suspended` membership).
4. Creates `user_profiles` if missing (without mutating existing profiles) and calls `create_organization_membership(..., role=BusinessRole.reviewer, is_owner=False)` in the same transaction.

---

## 6. Email Delivery Seam (Phase 4 Integration)

- `backend/integrations/invitation_delivery.py` defines `InvitationDeliveryAdapter.send_reviewer_invitation(InvitationDeliveryContext) -> InvitationDeliveryResult`.
- Phase 3 ships `FakeInvitationDeliveryAdapter` (for tests) and `NotConfiguredInvitationDeliveryAdapter` (default fail-honest status `not_configured`).
- **Phase 4 requirement:** Implement an adapter wired to the Email Agent / transactional provider without granting it DB membership-mutation privileges or logging `raw_token` / `invitation_url`.

---

## 7. Frontend Integration Contract (Phase 5 Team & Access)

- Generated TypeScript types are available in `frontend/src/types/api.generated.ts` (`OrganizationInvitationOut`, `InvitationListOut`, `InvitationInspectOut`, `InvitationAcceptOut`).
- Phase 5 will build the Client-owner **Team & Access** workspace (`POST/GET /api/v1/invitations`, `resend`, `cancel`) and the `/invitations/accept` route (`POST /api/v1/invitations/inspect` -> Supabase sign-in/sign-up + email verification -> `POST /api/v1/invitations/accept`).
