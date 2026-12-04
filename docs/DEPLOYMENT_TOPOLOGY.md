# RELAY — Production Deployment Topology, Security & Acceptance Checklists

> **Note:** This document describes the target production topology, runtime hardening requirements, manual browser acceptance checklist, and Vectors Pvt Ltd business activation prerequisites. Do **not** deploy until all pre-deployment blockers in the Phase 14 Closure Report are resolved.

---

## 1. Production Service Topology

Zero-charge target deployment topology:

```text
Browser Client (HTTPS)
   │
   ├──► Cloudflare Pages (Free Tier — Static React/Vite SPA)
   │      ├── Root directory: `frontend` | Build: `npm ci && npm run build` | Output: `dist`
   │      ├── SPA fallback: `frontend/public/_redirects` (`/* /index.html 200`)
   │      └── Public build env ONLY: VITE_USE_MOCKS=false, VITE_API_BASE_URL=https://<verified-api-domain>,
   │                                VITE_SUPABASE_URL, VITE_SUPABASE_PUBLISHABLE_KEY
   │
   └──► Oracle Cloud Always Free ARM64 VM (Docker Compose)
          ├── `caddy` (`caddy:2.9-alpine`, ports `80:80` & `443:443` ONLY, persistent `caddy_data`/`caddy_config`)
          │     ├── Automatic Let's Encrypt HTTPS TLS + HSTS + security headers + 12 MiB body limit
          │     ├── SSE (`/api/v1/tasks/*/events`): `flush_interval -1`, `read_timeout 180s`
          │     └── Proxies `/api/*` over private internal Docker network `relay_internal`
          │
          ├── `api` (FastAPI + Uvicorn, port `8000` exposed ONLY on `relay_internal`, non-root `relay`)
          │     ├── `GET /api/v1/health/live`  (process liveness)
          │     ├── `GET /api/v1/health/ready` (DB `SELECT 1` + prod DB/JWKS/Storage/CORS config checks)
          │     └── `GET /api/v1/health/ops`   (staff-only queue/lease/dependency telemetry)
          │
          └── `worker` (`python -m backend.workers`, non-root `relay`, zero inbound ports, `stop_grace_period: 30s`)
                ├── Polls PostgreSQL every `3.0s` (`FOR UPDATE SKIP LOCKED` + fencing tokens)
                ├── Maintenance sweep every `30.0s` (`expire_overdue_reviews`, `reconcile_expired_task_leases`)
                └── Default LLM mode: `LLM_MODE=fake` (deterministic, zero API cost)

External Stateful Services (Supabase Managed Free):
   ├── PostgreSQL: Isolated schema `DB_SCHEMA`, `AUTH_MODE=prod` enforces `sslmode=require|verify-ca|verify-full` on remote hosts;
   │               PgBouncer transaction pooler safe (`statement_cache_size=0` auto-enabled on `:6543` / `pgbouncer=true`).
   │               Keep Compose pool caps conservative (`DB_POOL_SIZE=3`, `DB_MAX_OVERFLOW=2` per process).
   ├── Supabase Auth: ES256 JWKS verification only (stateless cached public keys).
   └── Supabase Storage: Private bucket validated fail-closed on prod API & worker startup (`https://`, key, bucket).
```

---

## 2. Reverse Proxy, DNS, Cloudflare Pages, CORS & OAuth Configuration

### 2.1 DNS & Caddy HTTPS Ingress (`Caddyfile`)
- **Domain Placeholder:** `Caddyfile` uses `{$API_DOMAIN:api.example.invalid}` and `{$ACME_EMAIL:ops@example.invalid}`. Do **not** deploy until a real DNS A/AAAA record points `<verified-api-domain>` to the Oracle VM public IP and ports `80`/`443` are open in the Oracle VCN Security List and VM firewall. Do **not** expose TCP `8000` on the Oracle firewall or Docker Compose host ports.
- **SSE Proxy Behavior & Cloudflare Proxy Limit:**
  - `Caddyfile` configures `flush_interval -1` and `read_timeout 180s` for `^/api/v1/tasks/[^/]+/events$` (`Cache-Control: no-cache`, `X-Accel-Buffering: no`, and FastAPI `: keepalive` frames every ~2s).
  - *Operational limitation:* Cloudflare's orange-cloud proxy enforces an idle HTTP read timeout (~100s on Free plans). Keep the API subdomain DNS-only (grey cloud) so Caddy terminates Let's Encrypt TLS directly, or rely on FastAPI keepalives plus `Last-Event-ID` automatic browser reconnection.
- **Request Body & Security Headers:** `Caddyfile` sets `max_size 12MiB` (matching FastAPI `_MAX_HTTP_CONTENT_LENGTH_BYTES`), `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, and `Permissions-Policy`, and disables the Caddy admin API (`admin off`).
- **Container Privileges:** `api`, `worker`, and optional `frontend` run as unprivileged users (`relay` / `nginx-unprivileged`) with `no-new-privileges:true`. `caddy` runs read-only with `cap_drop: [ALL]` + `cap_add: [NET_BIND_SERVICE]` so it can bind ports `80`/`443` while preserving volume permissions on `caddy_data` and `caddy_config`.

### 2.2 Cloudflare Pages Build & Environment Configuration
- **Project settings:**
  - **Root directory:** `frontend`
  - **Build command:** `npm ci && npm run build`
  - **Output directory:** `dist`
  - **SPA routing:** `frontend/public/_redirects` contains `/* /index.html 200` so direct navigation to `/login`, `/auth/callback`, `/onboarding`, `/bookkeeping`, `/tax`, `/tasks/*`, and `/reviews` serves `index.html`.
- **Public Vite environment variables (Cloudflare Pages dashboard):**
  - `VITE_USE_MOCKS=false`
  - `VITE_API_BASE_URL=https://<verified-api-domain>`
  - `VITE_SUPABASE_URL=https://<project-ref>.supabase.co`
  - `VITE_SUPABASE_PUBLISHABLE_KEY=<supabase-public-anon-or-publishable-key>`
  - *Strict secret rule:* Never place `SUPABASE_SECRET_KEY`, `DATABASE_URL`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, or `OPENAI_API_KEY` in any `VITE_*` variable.

### 2.3 CORS & OAuth Redirect Requirements
- **Backend CORS (`CORS_ORIGINS`):** Must list exact production `https://` frontend origins (for example `https://<project>.pages.dev` and any verified custom frontend domain) — never `*`, which fails `/api/v1/health/ready` with `503` when `AUTH_MODE=prod`.
- **Supabase Authentication URL Configuration (manual dashboard setup before launch):**
  - **Site URL:** `https://<verified-frontend-domain>`
  - **Additional Redirect URLs:** `https://<verified-frontend-domain>/auth/callback` (plus Cloudflare Pages preview origin only if explicitly intended)
- **Google Cloud OAuth 2.0 Client (manual dashboard setup):**
  - **Authorized JavaScript origins:** `https://<verified-frontend-domain>` and `https://<project-ref>.supabase.co`
  - **Authorized redirect URI:** `https://<project-ref>.supabase.co/auth/v1/callback`

### 2.4 Edge Rate Limiting
- FastAPI enforces an in-process sliding limiter only on `/api/v1/onboarding/*`. Configure VM/edge rate limits before public launch:
  - Auth / onboarding routes: strict IP burst cap (e.g. `20 req/min`).
  - Document uploads (`POST /api/v1/documents`) and report exports (`GET /api/v1/bookkeeping/reports/*/export`): bounded per-user/org concurrency and `<= 12 MiB` request body cap.

---

## 3. Manual Browser Acceptance Checklist (WP-14J)

*(Required because automated Chrome DevTools page navigation/eval was disabled by host policy during Phase 13–14.)*

Execute against a staging instance running `AUTH_MODE=prod` and `VITE_USE_MOCKS=false` using a disposable test organization (never real Vectors accounting ledgers):

1. **Login & Google OAuth PKCE:** Sign in via email/password and Google OAuth; verify `/auth/callback` exchanges PKCE once cleanly and `/api/v1/auth/me` returns HTTP `200`.
2. **Session Restore & Logout Dialog:** Reload page and confirm session persists; click `Sign out`, confirm `"Sign out of RELAY?"` modal opens; test `Cancel`, `Escape`, and backdrop click keep session active; confirm `"Sign out"` clears session and redirects to `/login`.
3. **Organization Switcher & Staff Scoping:** As staff with multi-org memberships, verify `X-Organization-Id` switcher updates active client across Bookkeeping, Reports, Review Queue, and Tax workspace; verify unassigned orgs cannot be selected (`403`).
4. **Onboarding Guard:** Sign in with an unprovisioned test Google account; verify `/bookkeeping` redirects to `/onboarding` and `/api/v1/auth/me` returns `403` until atomic onboarding completes.
5. **Bookkeeping & Documents:** Upload sample PDF/PNG invoice (`<= 10 MiB`), verify oversized (`> 10 MiB`) and invalid-MIME files fail cleanly with user-visible error banner; trigger/observe task detail SSE live event timeline; exercise Review Queue `Claim -> Approve/Reject/Request Changes`; verify bank CSV import, match, and all 6 financial reports + CSV/XLSX/PDF downloads.
6. **Tax Filing Workspace:** Open `/tax`, verify period selector merges `/api/v1/tax/gst/periods` cleanly; run GSTR-1 / GSTR-3B preparation, GSTR-2B JSON reconciliation, HITL approval gating, and simulated filing (`provider_mode="live"` remains disabled / fails closed `503`).
7. **Responsive Layout:** Verify desktop (`1440x900`), tablet (`768x1024`), and mobile (`375x812`) viewports show zero overlapping navigation or horizontal overflow.

---

## 4. Vectors Pvt Ltd Business Activation Checklist (WP-14K)

**Distinction of Readiness States:**
- *Technical Production Readiness:* Codebase, containers, health checks, security controls, DB pooling, worker recovery, and verified backup/restore.
- *Business Onboarding Completeness:* Organization + owner profile provisioned (`Vectors Pvt Ltd`, ID `22222222-2222-4222-8222-222222222222`, GSTIN `29AABCS1429B1ZS`, owner `bbe9852b-e86e-4a2b-86a8-9ef6ed6d2f23`), but `business_registrations` row = `0` and `accounts`/`financial_periods` = `0`.
- *Accounting Opening-Balance Readiness:* **NOT READY** (`accounts = 0`, `financial_periods = 0`).
- *Statutory Filing Readiness:* **NOT READY** (`tax_periods` has `2026-11` in `discrepancies_found`, `0` tax drafts/filings, live GSP provider unconfigured).

**Exact Owner Actions Required Before Real Bookkeeping Begins for Vectors Pvt Ltd:**
1. Verify and clean up seeded development identities (`11111111-1111-4111-8111-111111111111..3`) and provision real production `staff_organization_memberships` for authorized CA/reviewers/admins.
2. Seed / approve the canonical Chart of Accounts (`POST /api/v1/bookkeeping/accounts/seed-default`) plus any custom Vectors GL accounts.
3. Confirm FY start date, opening trial balance / bank closing balances, and AR/AP party opening balances (with owner-approved opening-balance journal).
4. Create and open the initial accounting `financial_periods` row(s) matching the chosen cutover period.
5. Reconcile or archive the pre-existing `2026-11` `tax_periods` placeholder before preparing real monthly close returns.
