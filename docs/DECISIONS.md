# RELAY — Architectural & Technical Decisions

> **Product:** RELAY — *the full-stack AI firm*  
> **Hackathon:** Homingo (`agents` track, 6-day build)

This document records the locked technical decisions, tenancy model, default approval rules, and open decisions for RELAY. Do not invent alternatives or silently override these decisions; propose changes via [`docs/contracts/CHANGE_REQUESTS.md`](contracts/CHANGE_REQUESTS.md).

---

## 1. Numbered Technical Decisions

### Decision 1: Backend Stack & Architecture
- **Choice:** Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2.x with `asyncpg`, `pytest`, `ruff`, structured as a **modular monolith**.
- **Rationale:** Minimizes operational overhead and deployment friction for a 2-person, 6-day hackathon while enforcing clean module boundaries, strict async typing, and fast linting/testing.

### Decision 2: Database, Migrations & Developer Isolation
- **Choice:** **ONE shared Supabase project** with PostgreSQL **plain SQL migrations** in `supabase/migrations/` as the single source of truth (**no Alembic**). Each developer is isolated by their own Postgres schema via `DB_SCHEMA` (`relay_lead`, `relay_sanjeet`, `relay_demo`; default `relay_dev`, **never `public`**). Custom schemas are **not** exposed by the Supabase Data API, and application tables are **NEVER** created in `public`. Migration SQL stays schema-agnostic (unqualified table names), while `scripts/migrate.py` creates the schema and sets `search_path` before executing files. The job runner and LangGraph checkpoints also use the developer's schema (`DB_SCHEMA`). Storage object keys must be prefixed `<DB_SCHEMA>/<organization_id>/<document_id>/<filename>`. **No hard foreign key to `auth.users`.**
- **Rationale:** Allows both developers to share one Supabase project safely without table, checkpoint, or Storage collisions, keeps migration SQL clean and portable, and supports `AUTH_MODE=dev` without seeded `auth.users` rows.

### Decision 3: Authentication, Roles & Multi-Tenancy
- **Choice:** `AUTH_MODE=dev|prod` controls authentication. In `prod`, Supabase JWTs are verified via the project's **JWKS endpoint** (`SUPABASE_JWKS_URL`, defaulting to `<SUPABASE_URL>/auth/v1/.well-known/jwks.json`), with `SUPABASE_JWT_SECRET` kept **only as a legacy fallback** (and `SUPABASE_PUBLISHABLE_KEY` / `SUPABASE_SECRET_KEY` supported alongside legacy `SUPABASE_ANON_KEY` / `SUPABASE_SERVICE_ROLE_KEY` aliases). `AUTH_MODE=dev` gives a fixed dev user (`client` by default, switchable to `reviewer`/`admin` in dev mode only) for local work and automated tests. User identity and organization always come from the verified token (never from the request body). The platform is **one AI firm serving many client businesses** (`1 organization = 1 client business`); `organization_id` sits on every tenant-owned row. `user_profiles` carries `role` (`client | reviewer | admin`) and `organization_id` — **no custom RBAC tables** (`departments`, `roles`, `permissions`, `role_permissions`, `membership_roles` are removed). Client users see only their own organization; `reviewer` and `admin` are firm staff with cross-organization access enforced in the backend. PostgreSQL RLS is applied **only on the main client-owned tables** (time-boxed).
- **Rationale:** Enforces strict tenant isolation for client businesses without spending hackathon days maintaining an 8-table enterprise RBAC system.

### Decision 4: LLM SDK, Model Policy & Test Isolation
- **Choice:** Gemini via the official **Google GenAI Python SDK**. Model ID is read from env `GEMINI_MODEL` (**pending verification: must support image input and function calling**). `LLM_MODE=fake|real` controls execution; **tests ALWAYS use a deterministic fake LLM (`LLM_MODE=fake`) and never call real APIs**. LangChain is not required.
- **Rationale:** Removes unverified model hardcoding, guarantees deterministic CI/local tests at zero API cost, and avoids unnecessary wrapper abstraction.

### Decision 5: Money, Dates, Periods, IDs & Currency
- **Choice:** Python `Decimal` only for monetary values (**never `float`**); stored in Postgres as `numeric(14,2)`; serialized in JSON as strings. Dates use ISO-8601. Accounting/tax periods use `"YYYY-MM"`. Primary keys/IDs are UUIDs. Currency is `INR`.
- **Rationale:** Prevents floating-point rounding bugs in Indian accounting, double-entry ledger balancing, and GST tax math.

### Decision 6: Background Jobs & Worker Process
- **Choice:** A separate worker process polls the `tasks` table using `FOR UPDATE SKIP LOCKED`. **No FastAPI `BackgroundTasks`** for agent runs.
- **Rationale:** Survives API process restarts, avoids in-request thread contention, and gives clean concurrency locking across task pickups.

### Decision 7: Live Progress Streaming (SSE)
- **Choice:** Server-Sent Events (SSE) backed by persisted `task_events` with monotonic/unique event IDs, `Last-Event-ID` replay on reconnect, and an authenticated `fetch`-based SSE client sending `Authorization: Bearer <token>`. **Never put tokens in URL query parameters.**
- **Rationale:** Browser `EventSource` cannot send custom `Authorization` headers; persisted `task_events` ensure zero lost progress on refresh or reconnect.

### Decision 8: Frontend Stack & API Type Generation
- **Choice:** React, TypeScript, Vite, Tailwind CSS, React Router, TanStack Query. The agent activity view starts as a **timeline fed by SSE events**; **React Flow** is an optional later upgrade. TypeScript API types are generated from the backend OpenAPI spec (`docs/contracts/openapi.json`). **Spline is OUT of scope.** Framer Motion is optional.
- **Rationale:** Unblocks frontend development on Day 1 with typed stubs and avoids 3D/graph complexity blocking core workflows.

### Decision 9: Optional Helper Integrations (Crustdata & Olostep)
- **Choice:** Crustdata and Olostep are **optional helper integrations** (vendor/candidate lookup, fetching live tax-rule pages), built **last**, and **not** part of the core architecture.
- **Rationale:** Keeps core bookkeeping, tax, compliance, claims, hiring, and support workflows self-contained and demoable without external provider blockers.

### Decision 10: Optional Tooling (n8n & Keploy)
- **Choice:** n8n (email/WhatsApp intake) and Keploy (API tests) are **optional and late**.
- **Rationale:** Core intake works via web upload and API directly; add intake channels or extra test harnesses only after core flows pass.

### Decision 11: Hosting & Local Demo Readiness
- **Choice:** Hosting is **unverified**; the full demo **must be runnable locally** with documented setup steps.
- **Rationale:** Guarantees a reliable live hackathon demo regardless of cloud provisioning delays.

### Decision 12: Simulated External Actions (MVP Boundary)
- **Choice:** All external actions for the MVP (**GST filing, insurer submission, email/WhatsApp, interview scheduling**) are **simulated** and persisted in a shared `simulated_actions` table (`id`, `organization_id`, `task_id`, `kind`, `payload`, `status`, `created_at`), then displayed in the UI. No real external filing or messaging service is called.
- **Rationale:** Demonstrates complete end-to-end firm execution safely under audit and approval controls without external portal credentials or irreversible side effects.

---

## 2. Default Human-Approval Thresholds (`backend/rules/thresholds`)

Default escalation/approval rules live in a single tunable data module (`backend/rules/thresholds`). Triggering any rule pauses execution (`waiting_approval`), creates a `review_items` record, and emits `review.required`.

| Domain | Automatic Execution | Escalates to Human Review (`waiting_approval`) |
| :--- | :--- | :--- |
| **Bookkeeping** | Extraction, validation, high-confidence matching & balanced posting | Key-field confidence `< 0.80`; suspected duplicate invoice/bill; unmatched bank debit `>= INR 5,000`; category confidence `< 0.70`; business-vs-personal expense ambiguity |
| **Tax (GST)** | Deterministic CGST/SGST/IGST & ITC calculation from `LedgerReader` | **Always** before a return is marked ready for simulated filing; any ITC claimed on a doubtful/flagged bill |
| **Compliance** | Calendar updates and deadline reminders | Replying to a government notice |
| **Insurance Claims** | Document intake, policy check, claim packet assembly | **Always** before submitting a claim; accepting or disputing a settlement |
| **Hiring** | Resume screening, scoring, and releasing ranked shortlist | **Always** before extending an offer |
| **Support** | Grounded answers backed by verified client data | Refunds, disputes, complaints, negative sentiment, or any answer not grounded in client data |

---

## 3. Open Decisions

| # | Item | Status | Impact |
| :--- | :--- | :--- | :--- |
| 1 | **Exact Gemini model ID & API quota** | Pending verification (Day 1) | `GEMINI_MODEL` must support both **image input** (invoices/bills) and **function calling** (shared agent runtime). |
| 2 | **Hosting provider provisioning** | Unverified | Local execution is the primary demo target; cloud hosting (if used) is deferred until verified. |
| 3 | **Whether LangChain is needed** | Open | Official Google GenAI SDK + LangGraph covers runtime and checkpointing; evaluate if LangChain adds value or only weight. |
