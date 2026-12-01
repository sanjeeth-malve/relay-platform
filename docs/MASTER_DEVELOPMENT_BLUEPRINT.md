# RELAY — Master Development Blueprint

> **Product:** RELAY — *the full-stack AI firm*  
> **Tagline:** *"Work moves. Results happen."*  
> **Hackathon:** Homingo (`agents` track, 6-day build)

---

## A. Product Vision

### Purpose & Problem Statement
> *"The full-stack AI firm. The obvious move is to sell AI tools to accountants, lawyers and recruiters. The bigger move is to become the firm. An agent-run company can deliver the service itself: bookkeeping, tax filing, compliance, insurance claims, hiring, customer support, with people only on the decisions that need judgment. These firms can price lower, deliver faster and serve customers no traditional firm would take. We want agents that do the whole job a service firm is paid for, not a step of it."*

**RELAY** is an AI-run firm for small Indian businesses. Clients upload photos of invoices/bills and bank statements (plus policies, resumes, or inquiries). Autonomous agents do the entire operational job across six firm services, deterministic Python rules compute exact numbers and validations, and human reviewers handle only judgment calls and consequential approvals through a central Review Queue. Everything is persisted and audited.

### The Golden Rule
> **AI reads, understands, and writes; deterministic code does anything with an exact answer (tax math, validation, matching rules); humans decide judgment calls and approve consequential actions.**

---

## B. User Types & Tenancy

RELAY operates as **one AI firm serving many client businesses** (`1 organization = 1 client business`). `user_profiles` carries `organization_id` and `role` (`client | reviewer | admin`)—no custom RBAC tables.

| Role | Scope | Responsibilities & Access |
| :--- | :--- | :--- |
| **`client`** | Own `organization_id` only | Upload documents, submit firm tasks, track live task progress, answer clarification requests, view own ledger/returns/outputs and simulated actions |
| **`reviewer`** | Cross-organization (firm staff, backend-enforced) | Review and decide `review_items` across client businesses, inspect evidence, approve/reject consequential actions |
| **`admin`** | Cross-organization (firm staff, backend-enforced) | Full `reviewer` capabilities plus client onboarding, threshold configuration, and firm-wide audit inspection |

---

## C. Workflows & Service-by-Service Summary

### Flagship Workflow: Monthly Close (`monthly_close`)
For one client business and `"YYYY-MM"` period:
`Upload invoices & bank statement` -> `Intake` -> `Bookkeeping (read -> validate -> categorize -> reconcile -> ledger)` -> `Verifier` -> `Tax (GST computation -> return package -> human approval -> simulated filing)` -> `Compliance (calendar update)` -> `Plain-language summary`.

### Service Summary

| Service | Data In | What Agents Do vs. Deterministic Code | Outputs | Where Humans Decide |
| :--- | :--- | :--- | :--- | :--- |
| **Bookkeeping** | Invoice/bill images & bank statements (`documents`) | **AI:** Gemini Vision extraction & expense categorization.<br>**Code:** GSTIN/math checks, duplicate detection, bank matching, double-entry balancing (`backend/rules/`). | Validated `invoices`, matched `bank_transactions`, balanced `ledger_entries` | Confidence `< 0.80`; suspected duplicate; unmatched bank debit `>= INR 5,000`; category confidence `< 0.70`; business-vs-personal ambiguity |
| **Tax (GST)** | Verified invoices & ledger via `LedgerReader` | **AI:** Plain-language return explanation & anomaly narrative.<br>**Code:** CGST/SGST/IGST math, ITC eligibility, blocked credits (`backend/rules/gst/`). | `GstReturnDraft`, `simulated_actions` (`gst_filing`) | **Always** before return is marked ready for simulated filing; ITC claimed on a doubtful bill |
| **Compliance** | Client profile, period, return status, notices | **AI:** Draft notice responses & plain-language summaries.<br>**Code:** Statutory due-date calculation & status rules (`backend/rules/compliance/`). | `obligations`, `alerts`, draft notice replies | Replying to a government notice (reminders are automatic) |
| **Insurance Claims** | Policy doc, bills, incident details | **AI:** Extract policy terms, map coverage, assemble claim packet.<br>**Code:** Sum-insured/deductible arithmetic & checklist validation. | Structured claim packet, `simulated_actions` (`insurer_submission`) | **Always** before submitting a claim; accepting or disputing a settlement |
| **Hiring** | Job brief & candidate resumes | **AI:** Parse resumes, evaluate against rubric, draft shortlist/offer.<br>**Code:** Must-have criteria filtering & deterministic score aggregation. | Ranked candidate shortlist, interview/offer draft | **Always** before extending an offer (shortlist release is automatic) |
| **Support** | Client/customer inquiry & client context | **AI:** Draft grounded response from verified client records.<br>**Code:** Sentiment/refund/dispute/grounding escalation guardrails. | Grounded response or escalation ticket, `simulated_actions` | Refunds, disputes, complaints, negative sentiment, or any answer not grounded in client data |

---

## D. AI Agent Architecture

### Nine Agents, One Shared Runtime
All nine agents run via **one shared agent runtime loop** (official Google GenAI Python SDK function calling) configured by an `AgentSpec` (`name`, `instructions`, `allowed_tools`, `output_schema`, `limits`: max steps/timeout/retries, escalation rules):

1. **Supervisor** — Orchestrates the LangGraph `StateGraph`, decomposes tasks, writes/reads the shared DB case file, triggers HITL pauses, and invokes the Verifier.
2. **Intake** — Classifies uploaded `documents`, verifies required context, and routes work.
3. **Bookkeeping** — Uses tools for extraction, validation, categorization, reconciliation, and ledger posting (these are **tools**, not separate agents).
4. **Tax** — Reads bookkeeping output strictly via `LedgerReader`, computes GST via deterministic tools, and prepares `GstReturnDraft`.
5. **Compliance** — Updates statutory obligation calendars and handles compliance checks/notice drafts.
6. **Insurance Claims** — Evaluates policy coverage and prepares approval-gated claim packets.
7. **Hiring** — Evaluates resumes into shortlists and prepares approval-gated offer actions.
8. **Support** — Answers client/customer queries grounded in tenant records and escalates risky/ungrounded cases.
9. **Verifier** — Independent second check validating other agents' outputs against collected evidence and deterministic rules.

### Orchestration & Safety Rules
- **No Agent-to-Agent Chat:** Agents collaborate exclusively through the shared case file in Postgres and the Supervisor.
- **Centralized Tool Executor (`backend/tools/framework/`):** Every tool call passes through `execute_tool(tool_name, arguments, execution_context)` for permission checks, Pydantic input/output validation, risk-level enforcement (`read | write | consequential`), audit logging, and metering. `consequential` tools pause for human approval.
- **LangGraph + Separate Checkpointing:** Workflows run in `backend/workflows/` using LangGraph with PostgreSQL checkpointing (tables kept separate from app tables), supporting durable HITL pause (`waiting_approval`) and resume.
- **Untrusted Input Defense:** External text (invoices, bank narrations, resumes, policies, support messages, scraped pages) is treated strictly as **untrusted data**, never instructions.
- **Fake LLM for Tests:** `LLM_MODE=fake|real` ensures `pytest` uses a deterministic fake LLM and never hits live APIs. Exact `GEMINI_MODEL` ID is **pending verification (must support image input and function calling)**.

---

## E. Backend & Merge-Safety Architecture

FastAPI **modular monolith** (`Python 3.11+`, `Pydantic v2`, `SQLAlchemy 2.x` + `asyncpg`) paired with a **separate polling worker process** (`FOR UPDATE SKIP LOCKED` on `tasks`; no FastAPI `BackgroundTasks`).

```text
backend/
  main.py
  core/              config, logging, errors, events, agent runtime, llm wrapper   [LOCKED after base]
  db/                connection and shared repositories                            [LOCKED after base]
  auth/
  schemas/shared/    common enums, event types, error envelope, AgentResult, ToolSpec [LOCKED after base]
  schemas/<domain>.py   bookkeeping.py, tax.py, compliance.py, claims.py, hiring.py, support.py
  tools/framework/   ToolSpec, registry, Tool Executor                            [LOCKED]
  tools/<domain>/    domain tools, auto-registered
  agents/framework/  AgentSpec, registry, supervisor                              [LOCKED]
  agents/<domain>/   agent.py exports AGENT (auto-discovered), prompts, nodes
  workflows/         LangGraph graphs, one file per workflow
  rules/             data-driven rules (gst/, compliance/, thresholds)
  api/routes/<domain>.py   each exposes `router`, auto-included by the app
  integrations/      optional providers (Crustdata, Olostep — built last)
```

- **Auto-Discovery:** Adding an agent, tool, route, migration, or frontend feature requires **zero edits** to locked/shared files.
- **Cross-Domain Data Boundary:** Tax accesses bookkeeping data **only** through `LedgerReader` (`list_invoices`, `list_ledger_entries`, `get_period_status`), initially backed by `data/fixtures/`.
- **Stub-First & OpenAPI Sync:** Shared endpoints start as typed stubs returning fixture data so frontend and backend move in parallel on Day 1. `scripts/export_openapi.py` exports `docs/contracts/openapi.json` (checked by CI).

---

## F. Database Architecture

Plain SQL migrations in `supabase/migrations/<UTC timestamp>_<owner>_<domain>_<description>.sql` (append-only, no Alembic). Each developer connects to their own Postgres/Supabase DB via `DATABASE_URL`.

### MVP Table Groups
- **Shared Tables (base-owned):**
  - `clients` — Client businesses (`id` acts as `organization_id`, `gstin`, `state_code`, `business_type`, `filing_frequency`).
  - `user_profiles` — User records (`id`, `organization_id`, `role: client|reviewer|admin`, display metadata; **no hard FK to `auth.users`**).
  - `documents` — Active Day 1; metadata + `storage_path` pointing to **Supabase Storage**.
  - `tasks` — Top-level tasks, `type`, `status`, `idempotency_key`, worker lock fields.
  - `task_events` — Persisted ordered event log backing SSE streaming and `Last-Event-ID` replay.
  - `agent_runs` — Agent execution records, `AgentResult`, confidence, token/timing metadata.
  - `tool_executions` — Immutable record of every Tool Executor call, risk level, status, and duration.
  - `review_items` — Human-in-the-loop review queue items (`pending | approved | rejected | modified`).
  - `simulated_actions` — Simulated external side effects (`id`, `organization_id`, `task_id`, `kind`, `payload`, `status`, `created_at`).
  - `audit_events` — Immutable audit trail for security and review decisions.
- **Domain-Owned Tables:**
  - **Bookkeeping:** `invoices`, `bank_transactions`, `ledger_entries`.
  - **Tax:** `tax_returns`.
  - **Compliance:** `obligations`, `alerts`.
  - **Claims / Hiring / Support:** Defined in `docs/contracts/<domain>.md` when scoped.

### Schema Design Principles
- UUID primary keys, explicit foreign keys within app tables, and indexes on `(organization_id, created_at)` and FK columns.
- `timestamptz` timestamps (`created_at`, `updated_at`); `numeric(14,2)` for all monetary columns; `JSONB` only for flexible metadata/payloads.
- `organization_id` on every tenant-owned row; PostgreSQL RLS enforced on the main client-owned tables (time-boxed).
- LangGraph PostgreSQL checkpoint tables kept separate from application tables.
- API keys and secrets are **never** stored in database tables.

---

## G. Frontend Architecture

- **Stack:** React, TypeScript, Vite, Tailwind CSS, React Router, TanStack Query. TypeScript API types generated from `docs/contracts/openapi.json`. **Spline is out of scope.** Framer Motion is optional.
- **Feature Auto-Registration:** Domain UIs live in `frontend/src/features/<domain>/` and register routes automatically (e.g., via `import.meta.glob`).
- **Live Agent Activity:** Starts as a structured **timeline fed by SSE events** (`GET /api/v1/tasks/{id}/events` via authenticated `fetch`); **React Flow** is an optional later upgrade.
- **Primary Views:** Login (`AUTH_MODE=dev` switcher or Supabase Auth), Client Upload & Dashboard, Task Detail & Live SSE Timeline, Firm Review Queue, Domain Workspaces (Bookkeeping Ledger/Invoices, Tax GST Draft, Compliance Calendar, Claims, Hiring, Support), and Simulated Actions Log.

---

## H. Security & Governance

1. **JWT & `AUTH_MODE=dev`:** Backend verifies Supabase JWTs on every protected route (`AUTH_MODE=dev` supplies a fixed dev identity for local dev/tests). Never trust client-supplied `user_id` or `organization_id`.
2. **Backend-Enforced Access:** `client` is restricted to its `organization_id` (reinforced by RLS on main client tables); `reviewer` and `admin` cross-organization access is enforced in the backend.
3. **Tool & Context Integrity:** Trusted `execution_context` is created by the backend; agents cannot escalate permissions or call `consequential` tools without a `review_items` approval.
4. **Prompt Injection Defense:** Uploaded documents, narrations, resumes, and messages are delimited as untrusted data and validated via Pydantic schemas before DB writes or tool execution.
5. **No Secrets in Client or Logs:** All LLM/DB/provider credentials stay on the backend.

---

## I. Task Status Lifecycle

The backend exclusively owns task state transitions:

| Status | Meaning |
| :--- | :--- |
| `queued` | Task persisted; awaiting polling worker pickup |
| `planning` | Supervisor/Intake are classifying documents and creating the plan |
| `running` | Agent runtime and Tool Executor are executing steps |
| `waiting_input` | Execution paused pending clarification or missing document from client |
| `waiting_approval` | Execution paused pending human decision on `review_items` |
| `verifying` | Verifier agent performing independent second check |
| `completed` | Verified outputs persisted and ready (including any `simulated_actions`) |
| `failed` | Unrecoverable error or exceeded agent limits |
| `cancelled` | Stopped by client/staff cancellation request |

---

## J. Deferred Items (Post-MVP)

- Live external integrations for GST portal filing, insurer submission APIs, WhatsApp/email sending, and payment rails (all simulated via `simulated_actions` for MVP).
- Optional helper integrations (`Crustdata`, `Olostep`, `n8n`, `Keploy`) — built last/late only if core demo is complete.
- `pgvector` semantic RAG pipelines and multi-org membership per user.
- Production cloud hosting provisioning and subscription billing.
