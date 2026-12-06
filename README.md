# RELAY — *the full-stack AI firm*

> **"Work moves. Results happen."**  
> **Hackathon:** Homingo (Track: `agents` | Deadline: 6 days)

**RELAY** is an AI-run firm for small Indian businesses. Instead of selling yet another tool to accountants, lawyers, or recruiters, RELAY operates as the service firm itself: customers upload photos of invoices/bills and bank statements, autonomous agents execute the end-to-end work across bookkeeping, GST tax preparation, compliance tracking, insurance claims, hiring, and customer support, and humans step in only for judgment calls and consequential approvals through a unified review queue. Every step is audited.

> **Repository Status:** Modular monolith backend (FastAPI + LangGraph worker + PostgreSQL), React/Vite frontend, and encrypted backup/recovery tooling. Local development runs with `AUTH_MODE=dev`, `LLM_MODE=fake`, and `EMAIL_PROVIDER=mock|disabled` against local PostgreSQL.

---

## Problem Statement

> *"The full-stack AI firm. The obvious move is to sell AI tools to accountants, lawyers and recruiters. The bigger move is to become the firm. An agent-run company can deliver the service itself: bookkeeping, tax filing, compliance, insurance claims, hiring, customer support, with people only on the decisions that need judgment. These firms can price lower, deliver faster and serve customers no traditional firm would take. We want agents that do the whole job a service firm is paid for, not a step of it."*

Small Indian businesses struggle with fragmented CA/compliance workflows, manual bill entry, GST reconciliation errors, missed statutory deadlines, slow claim handling, and costly hiring/support overhead. RELAY combines multimodal AI understanding with deterministic Indian accounting/tax rules and human-in-the-loop governance to deliver the complete firm service.

---

## Core Design Principle (The Golden Rule)

> **AI reads, understands, and writes; deterministic code does anything with an exact answer (tax math, validation, matching rules); humans decide judgment calls and approve consequential actions.**

---

## Flagship & Supported Workflows

### Flagship Workflow: Monthly Close
For one client business and a `"YYYY-MM"` period:
1. Upload invoice/bill photos and bank statement (`documents` + Supabase Storage).
2. **Intake** classifies documents and routes the task.
3. **Bookkeeping** reads/extracts line items (Gemini Vision), validates GSTIN/totals, categorizes accounts, reconciles bank transactions, and posts balanced double-entry `ledger_entries` (pausing for human review on low confidence, duplicates, or unmatched debits >= INR 5,000).
4. **Verifier** performs an independent second check on ledger and source evidence.
5. **Tax** reads verified data via `LedgerReader`, computes deterministic GST output tax, ITC eligibility, blocked credits, and prepares `GstReturnDraft`.
6. Human reviewer approves the return package in the Review Queue before simulated GST filing (`simulated_actions`).
7. **Compliance** updates the statutory obligation calendar and flags upcoming/overdue filings.
8. Plain-language monthly summary is delivered to the client.

### Additional Firm Workflows
- **Insurance Claim:** Policy + bill/incident intake -> coverage check -> claim package -> human approval before simulated insurer submission.
- **Hiring Shortlist:** Role requirements + resumes -> structured evaluation -> ranked shortlist (automatic) -> human approval before any offer.
- **Support Chat:** Customer inquiry -> grounded response from client records -> automatic escalation to human review for refunds, disputes, complaints, negative sentiment, or ungrounded answers.

---

## The Nine Agents (One Shared Runtime)

All nine agents run on a single shared agent runtime loop (Gemini function calling) inside a LangGraph `StateGraph` with Postgres checkpointing. Agents collaborate through the shared database case file and the Supervisor—never by chatting directly with one another.

| Agent | Role |
| :--- | :--- |
| **Supervisor** | Plans work, routes subtasks, tracks case state, handles escalations |
| **Intake** | Classifies uploaded documents, validates task context, routes to domain agents |
| **Bookkeeping** | Uses tools for extraction, validation, categorization, reconciliation, and ledger posting |
| **Tax** | Computes GST returns via `LedgerReader` and deterministic `backend/rules/gst/` |
| **Compliance** | Tracks Indian statutory obligations, deadlines, alerts, and notice drafts |
| **Insurance Claims** | Parses policies/claims, assembles claim packets, gates submissions for approval |
| **Hiring** | Screens resumes, scores against criteria, produces shortlists, gates offers |
| **Support** | Answers grounded client queries and escalates disputes/refunds/ungrounded cases |
| **Verifier** | Independent second check of other agents' outputs against collected evidence |

*Note: Extraction, categorization, and reconciliation are tools of the Bookkeeping agent, not separate agents. All tool calls pass through the single centralized Tool Executor.*

---

## High-Level Architecture

```text
+-------------------------------------------------------------------------+
|                   Frontend (React / TypeScript / Vite)                  |
|   Client Upload & Portal | Live Task Timeline (SSE) | Review Queue      |
|   Domain Workspaces (Bookkeeping, Tax, Compliance, Claims, Hiring,      |
|   Support) | Simulated Actions Log                                      |
+------------------------------------+------------------------------------+
                                     | HTTPS (/api/v1 REST + fetch SSE)
                                     v
+-------------------------------------------------------------------------+
|                Backend Modular Monolith (FastAPI + Worker)              |
|   API Routes -> Supabase JWT Auth (or AUTH_MODE=dev) -> Task Queue      |
|   Polling Worker (FOR UPDATE SKIP LOCKED) -> LangGraph StateGraph       |
|   Shared Agent Runtime (Gemini SDK) <-> Centralized Tool Executor       |
|   Deterministic Rules (backend/rules/) | LedgerReader Interface         |
+------------------+-----------------------------------+------------------+
                   |                                   |
                   v                                   v
+----------------------------------+ +------------------------------------+
|       PostgreSQL (per dev)       | |      External / Simulated          |
|  Shared Tables + Domain Tables   | |  Gemini API (GEMINI_MODEL*)        |
|  LangGraph Checkpoints (separate)| |  Supabase Storage (documents)      |
|  RLS on main client tables       | |  simulated_actions (no live filing)|
+----------------------------------+ +------------------------------------+
                                       *Optional late: Crustdata, Olostep
```

---

## Technology Stack

| Layer | Technologies | Status |
| :--- | :--- | :--- |
| **Frontend** | React, TypeScript, Vite, Tailwind CSS, React Router, TanStack Query; OpenAPI-generated TS types (React Flow optional later upgrade; Spline out) | Planned |
| **Backend** | Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2.x (`asyncpg`), LangGraph, `pytest`, `ruff` | Planned |
| **LLM** | Official Google GenAI Python SDK (`GEMINI_MODEL` pending verification: must support image input and function calling); `LLM_MODE=fake\|real` | Pending verification |
| **Database & Auth** | PostgreSQL (plain SQL in `supabase/migrations/`, no Alembic), Supabase Auth JWT + `AUTH_MODE=dev`, Supabase Storage, separate LangGraph checkpoints | Planned |
| **Optional / Late** | LangSmith (observability), Crustdata, Olostep, n8n, Keploy | Optional / Late |

---

## Team, Branch Model & 6-Day Plan

### Two-Person Team
| Owner | Base Phase Scope | Domain Phase Scope |
| :--- | :--- | :--- |
| **Lead** | Docs, backend spine, shared contracts, Intake, Supervisor, Verifier | Bookkeeping (backend + domain UI) |
| **Sanjeet** | Frontend shell, auth/layout, shared SSE timeline & review UI | Tax & Compliance (backend + frontend) |
| *Unassigned until split checkpoint* | — | Insurance Claims, Hiring, Support |

### Git Branching Model
- **`main`** is protected (reviewed PRs only; no `develop` branch).
- Short-lived task branches named `<owner>/<task>` (e.g., `lead/bookkeeping-extraction`, `sanjeet/tax-gst-engine`).
- Remote legacy branches (`origin/develop`, `origin/feature/*`) will be retired after the Phase 0 docs PR is merged.

### 6-Day Vertical-Slice Plan
1. **Phase 0 (Setup & Pivot):** Align docs, rules, `.env.example`, verify `GEMINI_MODEL` access.
2. **Phase 1 (Base Spine + Golden Slice):** Auth, Storage, DB spine, worker loop, Tool Executor, SSE, OpenAPI export, stub routes, frontend shell, and a working "hello" vertical slice. *(Split checkpoint follows.)*
3. **Phase 2 (Bookkeeping Deep):** Invoice/bank ingestion, deterministic validation/matching, balanced ledger, Verifier check.
4. **Phase 3 (Tax & Compliance):** `LedgerReader`-backed GST computation, approval-gated return package, compliance calendar.
5. **Phase 4–6 (Claims, Hiring, Support):** Lighter vertical slices for remaining firm services.
6. **Phase 7 (Integration & Demo):** End-to-end monthly close + multi-service local demo hardening.

---

## Local Setup

1. **Start / check existing local PostgreSQL:**
   Ensure the local PostgreSQL container (`relay-pg-test` on `127.0.0.1:5432`, database `relay_test`, schema `relay_test_integration`) is running:
   ```bash
   docker ps --filter name=relay-pg-test
   ```
2. **Create virtual environment & install dependencies:**
   ```bash
   python3 -m venv .venv
   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
   # Linux/macOS: source .venv/bin/activate
   pip install --upgrade pip
   pip install -e .
   cd frontend && npm install && cd ..
   ```
3. **Configure local environment files (never commit `.env` or `frontend/.env`):**
   ```bash
   cp .env.example .env
   cp frontend/.env.example frontend/.env
   ```
   - Root `.env` defaults: `AUTH_MODE=dev`, `LLM_MODE=fake` (deterministic offline fixture/planner mode — no external LLM API calls), `EMAIL_PROVIDER=mock` (or `disabled` — records/simulates outbox emails in-memory without calling Resend), `DB_SCHEMA=relay_test_integration`, and local `DATABASE_URL=postgresql+asyncpg://relay_test:<LOCAL_DB_PASSWORD>@127.0.0.1:5432/relay_test`.
   - `frontend/.env` defaults: `VITE_API_BASE_URL=http://localhost:8000` and `VITE_USE_MOCKS=false`.
4. **Apply SQL migrations (first-time local DB setup only):**
   ```bash
   python scripts/migrate.py --list
   python scripts/migrate.py
   ```
5. **Start the Backend API (port `8000`):**
   ```bash
   uvicorn backend.main:app --reload --port 8000
   ```
6. **Start the Polling Worker (separate terminal):**
   ```bash
   python -m backend.workers
   ```
7. **Start the Frontend (separate terminal, port `5173`):**
   ```bash
   cd frontend && npm run dev
   ```
8. **Check health endpoints:**
   - Liveness: `GET http://127.0.0.1:8000/api/v1/health/live` -> `200 OK`
   - Readiness: `GET http://127.0.0.1:8000/api/v1/health/ready` -> `200 OK` (verifies local PostgreSQL connectivity and schema)
9. **Run lint, formatting check, and offline tests:**
   ```bash
   ruff check .
   ruff format --check .
   pytest -q
   cd frontend && npm run typecheck && npm test
   ```

---

## Documentation Map

- [**AGENTS.md**](AGENTS.md) — Mandatory coding rules, Golden Rule, merge-safety layout, auto-discovery, and workflow.
- [**Decisions Log**](docs/DECISIONS.md) — Numbered technical decisions, tenancy, default approval thresholds, and open decisions.
- [**Master Development Blueprint**](docs/MASTER_DEVELOPMENT_BLUEPRINT.md) — Full product, agent, database, frontend, security, and lifecycle spec.
- [**API & Integration Contracts**](docs/API_INTEGRATION_CONTRACTS.md) — `/api/v1` REST conventions, task/SSE contracts, internal interfaces, and OpenAPI CI rules.
- [**Data Contracts**](docs/DATA_CONTRACTS.md) — Shared Pydantic/DB data models (`Decimal`, INR, ISO dates, `"YYYY-MM"` periods) and `LedgerReader`.
- [**Team Taskbook**](docs/TEAM_TASKBOOK.md) — Two-person ownership, 6-day phased plan, base-done criteria, and Git workflow.
- [**Domain Contracts Index**](docs/contracts/README.md) — Per-domain API/data appendices and [`CHANGE_REQUESTS.md`](docs/contracts/CHANGE_REQUESTS.md).
