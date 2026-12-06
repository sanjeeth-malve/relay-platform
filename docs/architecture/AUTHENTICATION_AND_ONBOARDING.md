# RELAY — Authentication & Onboarding Architecture (Phase 2)

> **Status:** Implemented locally (Phase 2 backend, frontend, OpenAPI, and PostgreSQL integration tests).  
> **Depends on:** Phase 1 (`organization_memberships` & Migration 16 `20261205180000_sanjeet_identity_and_organization_memberships.sql`).  
> **Deployment Dependency:** Phase 2 **must not** be deployed to production until Phase 1 (Migration 16) has been rolled out to production.

---

## 1. Explicit Auth & Onboarding State Model

### Backend (`AccountAuthState` in `backend/schemas/membership.py`)

| State | Meaning | Workspace Access |
| :--- | :--- | :--- |
| `email_unverified` | Supabase JWT `email_verified` is `false` | Blocked from protected workspaces and onboarding (`403 EMAIL_VERIFICATION_REQUIRED`) |
| `profile_incomplete` | Verified email, no `user_profiles` row and no memberships | Must sync profile (`POST /api/v1/auth/sync-profile`) and/or complete Client onboarding |
| `no_active_membership` | `user_profiles` exists, zero active memberships (and not suspended/revoked) | No workspace access; unassigned Reviewers stay on `/app` (`available_workspaces = []`) |
| `onboarding_incomplete` | Unregistered or has draft/recovering `business_registrations` row | Routed to `/onboarding` |
| `active_client` | Single active `client` membership | `my_business` workspace |
| `active_reviewer` | Active `reviewer` membership(s), no `client` membership | `review_work` workspace |
| `dual_role` | Active `client` membership AND active `reviewer` membership(s) | Both `my_business` and `review_work` workspaces |
| `membership_suspended_or_revoked` | Inactive profile or all memberships `suspended`/`revoked` | Blocked (`403`) |

### Frontend (`AuthStatus` in `frontend/src/app/roleContext.tsx`)

- `initializing`
- `unauthenticated`
- `email_verification_required`
- `onboarding_required`
- `onboarding_recovery_required`
- `no_organization_access`
- `authenticated_client`
- `authenticated_reviewer`
- `authenticated_dual_role`
- `error`

```mermaid
flowchart TD
    Start["Supabase Sign Up / Sign In / OAuth"] --> Unauth{"Session exists?"}
    Unauth -- No --> Login["/login (unauthenticated)"]
    Unauth -- Yes --> Verified{"email_verified == true?"}
    Verified -- No --> VerifyGate["email_verification_required (/login resend gate)"]
    Verified -- Yes --> Sync["POST /api/v1/auth/sync-profile (optional) & GET /api/v1/auth/me"]
    Sync --> StateCheck{"account_state"}
    StateCheck -- "active_client" --> ClientApp["authenticated_client (/app)"]
    StateCheck -- "active_reviewer" --> ReviewerApp["authenticated_reviewer (/app)"]
    StateCheck -- "dual_role" --> DualApp["authenticated_dual_role (/app + WorkspaceSwitcher)"]
    StateCheck -- "no_active_membership / membership_suspended_or_revoked" --> Blocked["no_organization_access"]
    StateCheck -- "profile_incomplete / onboarding_incomplete" --> ObStatus["GET /api/v1/onboarding/status"]
    ObStatus -- "can_register" --> Onboarding["/onboarding (Client business registration)"]
    ObStatus -- "recovery_available" --> Recovery["/onboarding (Recover interrupted provisioning)"]
    Onboarding -- "POST /api/v1/onboarding/register" --> Atomic["Atomic DB Tx: clients + user_profiles + organization_memberships(client, is_owner=true)"]
    Atomic --> ClientApp
```

---

## 2. Public Registration, Email Verification & Recovery

1. **Client-Only Public Sign-Up:** `LoginPage.tsx` (`"signup"` tab) collects **Full Name**, **Email**, **Password**, **Confirm Password**, and **Terms & Privacy acknowledgement** (`acceptedTerms`). There is **no** role selector.
2. **Supabase Metadata:** `signUpWithSupabasePassword` passes `options.data = { full_name }`.
3. **Email Verification Enforcement:**
   - Standard Supabase access-token JWTs do **not** include a top-level `email_verified` claim, and `user_metadata` is user-editable and untrusted.
   - In `AUTH_MODE=prod`, backend `SupabaseAuthUserVerifier` (`fetch_supabase_auth_user` in `backend/auth/dependencies.py`) queries `GET {SUPABASE_URL}/auth/v1/user` with the verified Bearer token (and `apikey: SUPABASE_PUBLISHABLE_KEY` when configured, bounded 5s timeout) and derives `email_verified = True` strictly from a non-empty authoritative `email_confirmed_at` timestamp (with `id == claims["sub"]`).
   - Any missing user (`404`), rejected token (`401`/`403`), or Auth service failure (`503`/network error) fails closed; no stale cross-request cache is used.
   - `require_verified_email`, `GET /api/v1/auth/me`, `POST /api/v1/auth/sync-profile`, `/api/v1/onboarding/*`, and `/api/v1/profile` all use this authoritative check (`AUTH_MODE=dev` bypasses it locally).
   - `backend/db/onboarding.py` (`upsert_registration_draft`, `submit_business_registration`, `get_onboarding_status`) rejects unverified production users with `403 EMAIL_VERIFICATION_REQUIRED`.
   - Frontend `AuthRouteGuard` and `LoginPage` render a dedicated verification gate with **Resend Verification Email** (`resendSupabaseVerificationEmail` via `supabase.auth.resend`) and **Forgot Password** (`requestSupabasePasswordReset` via `supabase.auth.resetPasswordForEmail` with anti-enumeration messaging). `roleContext.tsx` checks `Boolean(session.user?.email_confirmed_at)` (never `user_metadata.email_verified`).

---

## 3. API Contracts

### `GET /api/v1/auth/me` (`AuthMeOut`)
- Retains Phase 1 compatibility fields (`user_id`, `organization_id`, `role`, `is_active`, `client`, `authorized_organizations`, `memberships`, `active_membership`, `available_workspaces`, `is_owner`).
- Adds Phase 2 fields:
  - `email_verified: bool`
  - `account_state: AccountAuthState`
  - `profile_completed: bool`
  - `onboarding_state: str | None`
- Unassigned reviewers receive `available_workspaces: []` instead of `["review_work"]`.

### `POST /api/v1/auth/sync-profile` (`ProfileSyncOut`)
- Protected by `require_verified_email` (`403 EMAIL_VERIFICATION_REQUIRED` when unverified).
- Upserts `user_profiles` (`display_name`, `email`) for the authenticated `user_id` without modifying `role`, `organization_id`, or `organization_memberships`.
- Returns `{ user_id, email, email_verified, display_name, profile_completed, account_state }`.

### Reviewer Isolation
- `get_onboarding_status` checks `organization_memberships` (`role = 'reviewer'`) even when `user_profiles` is absent or `role = 'reviewer'`, returning `can_register=False` and `redirect_to="/app"` so Reviewers are never forced into Client self-onboarding.

---

## 4. Phase 3 Extension Hooks (Not Implemented Yet)

- Invitation acceptance in Phase 3 will plug into the verified-email + `sync-profile` + `organization_memberships` pipeline without changing Client self-onboarding or `AccountAuthState`.
- Dual-role users already authenticate once and switch between `my_business` and `review_work` via `available_workspaces` and `X-Organization-Id`.
