# RELAY — AI Agent-Powered Financial Operations Platform

**RELAY is an AI agent-powered financial operations platform that helps businesses and accounting professionals automate, organize, and review accounting workflows.**

Instead of treating AI as a simple chatbot, RELAY uses an agent orchestration architecture to coordinate multi-step financial tasks, interact with tools, process documents, and manage task execution.

The platform connects AI-assisted accounting operations with human review, organization-level workspaces, permission-controlled financial workflows, and reliable background processing.

**Hackathon Track: AI Agents**

---

## Table of Contents

- [What is RELAY?](#what-is-relay)
- [Why RELAY?](#why-relay)
- [AI Agent Architecture](#ai-agent-architecture)
- [How the Agent Workflow Works](#how-the-agent-workflow-works)
- [Agent Capabilities](#agent-capabilities)
- [Agent Reliability and Orchestration](#agent-reliability-and-orchestration)
- [Human-in-the-Loop Workflow](#human-in-the-loop-workflow)
- [Platform Features](#platform-features)
- [User Roles](#user-roles)
- [Security and Permissions](#security-and-permissions)
- [Technology Stack](#technology-stack)
- [System Architecture](#system-architecture)
- [Project Structure](#project-structure)
- [Local Installation and Development Setup](#local-installation-and-development-setup)
- [Testing and Reliability](#testing-and-reliability)
- [Deployment Architecture and Guide](#deployment-architecture-and-guide)
- [Security and Operational Warnings](#security-and-operational-warnings)
- [Current Project Status](#current-project-status)

---

# What is RELAY?

Financial operations involve repetitive document processing, data extraction, accounting preparation, validation, and coordination between businesses and accounting professionals.

These activities are often spread across multiple tools and require considerable manual effort.

RELAY brings these operations into one platform powered by AI agents.

The platform is designed to:

- Automate multi-step accounting-related workflows using AI agents.
- Extract and organize information from financial documents.
- Coordinate agent execution through a supervisor/planner architecture.
- Use tools to perform specific operations during task execution.
- Support GST return preparation workflows.
- Maintain task state and execution history.
- Allow human reviewers to correct, validate, and approve work.
- Provide secure workspaces for businesses and accounting professionals.

RELAY's central idea is simple:

**AI agents handle structured operational work, while humans retain control over important financial decisions.**

# Why RELAY?

Traditional accounting workflows require people to repeatedly collect documents, extract information, prepare financial data, identify inconsistencies, and coordinate reviews.

RELAY aims to reduce this operational burden through coordinated AI agents.

Rather than relying on a single prompt-response interaction, RELAY is designed around tasks that involve multiple execution steps, tools, state transitions, and validation stages.

This makes the system more suitable for structured financial workflows where reliability, traceability, and human oversight matter.

---

# AI Agent Architecture

<badge color="success">Core Hackathon Focus</badge>

AI agents are at the heart of RELAY.

RELAY uses a supervisor/planner-oriented orchestration architecture to coordinate AI-assisted financial operations.

The architecture is designed to move beyond basic conversational AI and support structured, multi-step task execution.

## 1. Supervisor and Planner

The supervisor/planner is responsible for coordinating the execution of an AI task.

Its responsibilities include:

- Understanding the task objective.
- Planning the steps required to complete the task.
- Coordinating agent execution.
- Managing tool interactions.
- Tracking execution progress.
- Handling intermediate results.
- Determining the next execution step.
- Coordinating task completion or failure handling.

The supervisor provides an orchestration layer between the user's requested financial operation and the underlying execution components.

## 2. Tool-Assisted Agents

RELAY's agent architecture supports interaction with application tools and backend services.

Instead of relying only on information already present in a language model prompt, agents can use tools to perform operations and retrieve relevant information.

The tool-assisted architecture supports workflows involving:

- Financial document processing.
- Data extraction.
- Structured information preparation.
- Accounting-related operations.
- Backend service interactions.
- Task-specific execution steps.

Tool interactions are part of the task lifecycle and are managed through the orchestration architecture.

## 3. Multi-Step Agent Execution

A financial operation may require multiple steps rather than one model response.

For example, a document-processing workflow can involve:

1. Receiving a financial document.
2. Extracting relevant information.
3. Structuring the extracted data.
4. Passing results through the relevant processing steps.
5. Preparing information for accounting workflows.
6. Making the output available for subsequent review.

RELAY's orchestration architecture is designed to coordinate these steps as part of a managed task.

## 4. State Management and Result Reduction

Agent execution needs more than generating responses. Intermediate results must be handled consistently.

RELAY includes task-state and result-handling mechanisms to manage execution progress and consolidate outputs.

The orchestration and reducer-related work focuses on:

- Managing intermediate execution results.
- Handling state transitions.
- Maintaining consistency between execution steps.
- Supporting controlled task completion.
- Preventing incorrect task-state updates during competing or interrupted execution.

## 5. Financial Workflow Agents

RELAY's AI capabilities are designed around practical financial operations rather than general-purpose conversation alone.

Current workflow areas include:

- Document extraction.
- Accounting data preparation.
- GST return preparation.
- Multi-step financial task execution.
- Tool-assisted processing.

The objective is to make agents useful within real business workflows, where outputs need structure, validation, and appropriate authorization.

---

# How the Agent Workflow Works

The following diagram represents the high-level architecture of an AI-assisted task.

```mermaid
flowchart TD
    A[Financial Task Created] --> B[Task Worker Claims Task]
    B --> C[Supervisor / Planner]
    C --> D[Understand Task and Plan Steps]
    D --> E[Coordinate Agent Execution]
    E --> F[Tool Interaction]
    F --> G[Process Tool Results]
    G --> H{More Steps Required?}
    H -->|Yes| E
    H -->|No| I[Consolidate Results]
    I --> J[Persist Task Result]
    J --> K[Human Review]
    K --> L[Correction / Validation / Approval]
```

At a high level:

1. A financial operation is represented as a task.
2. A worker claims the task.
3. The supervisor/planner coordinates execution.
4. Agents perform the required processing and tool interactions.
5. Intermediate results are handled by the orchestration layer.
6. The final task result is persisted.
7. The output can enter a human review workflow.

The actual execution path depends on the task type.

---

# Agent Capabilities

| Capability | Description |
|---|---|
| Task planning | Organizes a task into execution steps |
| Agent orchestration | Coordinates multi-step AI execution |
| Tool interaction | Allows agents to interact with application tools |
| Document extraction | Processes financial document information |
| Structured outputs | Prepares extracted and processed information |
| GST workflows | Supports GST return preparation |
| State management | Handles intermediate task results |
| Task persistence | Maintains task execution state |
| Failure handling | Supports controlled failure and recovery |
| Human review | Makes outputs available for review and validation |

These capabilities are part of an evolving financial agent platform.

---

# Agent Reliability and Orchestration

AI agents operating on real financial workflows must be reliable, not just intelligent.

RELAY includes backend mechanisms designed to protect task execution from interruptions, duplicate processing, and stale workers.

### Task Lifecycle Management

- Database-backed task claiming.
- Worker leases.
- Worker ownership validation.
- Task heartbeats.
- Expired lease reconciliation.
- Controlled task requeueing.
- Cancellation handling.

### Atomic Retry Allocation

Task retry allocation and execution-state transitions are designed to avoid conflicting updates.

The implementation includes database-backed safeguards for task claiming, interruption accounting, and lease ownership.

### Interruption Handling

When a worker shuts down unexpectedly or is interrupted, RELAY can:

- Detect expired leases.
- Reconcile task execution state.
- Check worker ownership and fencing tokens.
- Requeue eligible interrupted tasks.
- Respect cancellation requests.
- Track interruption counts.
- Enforce maximum interruption limits.

### Fencing Tokens

Fencing tokens help prevent an older worker from modifying task state after a newer worker has taken ownership.

This is important when multiple worker executions overlap or a previous worker becomes stale.

### Idempotency

Idempotency mechanisms are used in relevant processing paths to reduce duplicate side effects when operations are retried.

**Known limitation:** Agent execution is not yet checkpointed in the middle of every model turn. An interruption during an agent turn may require that turn to be replayed. This is an area for further reliability improvements.

---

# Human-in-the-Loop Workflow

RELAY does not treat AI-generated financial information as automatically approved accounting data.

Human review remains an important part of the platform.

The workflow separates:

- AI-assisted preparation.
- Human correction.
- Revalidation.
- Approval.
- Accounting posting.

Different actions require different permissions.

This approach allows AI to reduce repetitive work while preserving human control over important financial operations.

---

# Platform Features

Although AI agents are the core focus, RELAY provides the surrounding infrastructure needed to use them in practical financial workflows.

## 1. Multi-Organization Workspaces

- Organization-based workspaces.
- Client-owned business organizations.
- Reviewer access to multiple organizations.
- Organization switching.
- Organization-specific financial context.
- Tenant-level data isolation.

## 2. Client and Reviewer Roles

**Client**
- Owns the business workspace.
- Accesses bookkeeping operations.
- Manages authorized organization settings.
- Manages team access where permitted.

**Reviewer**
- Works with assigned organizations.
- Reviews financial information.
- Corrects and revalidates work where authorized.
- Approves work where permitted.

## 3. Document Management

- Financial document workflows.
- Document processing through AI-assisted tasks.
- Structured extraction workflows.
- Secure object storage integration.
- Association of documents with accounting operations.

## 4. Bookkeeping Workspace

- Centralized financial operations.
- Accounting task workflows.
- Period-based financial work.
- Review and validation operations.

## 5. Dynamic Accounting Periods

- Current calendar month recognition.
- Organization-specific accounting periods.
- Open-period selection.
- Historical and future period handling.
- URL-based period selection.
- Synchronized workspace and bookkeeping period context.

## 6. Team and Access Management

- Organization memberships.
- Invitation infrastructure.
- Client and Reviewer relationships.
- Controlled invitation acceptance.
- Backend-enforced membership checks.

## 7. Email Notifications

- Email outbox architecture.
- Resend integration.
- Template-based notifications.
- Delivery tracking.
- Provider idempotency.
- Controlled email worker execution.

---

# User Roles

RELAY uses two primary business membership roles.

| Role | Responsibility |
|---|---|
| Client | Owns and manages the business workspace |
| Reviewer | Performs authorized financial review operations |

Access is further controlled through organization membership and granular permissions.

Platform-level operational administration is separate from business membership roles.

---

# Security and Permissions

RELAY uses backend-enforced security.

Key mechanisms include:

- Supabase authentication.
- JWT/JWKS verification.
- Organization membership validation.
- Role-based access control.
- Permission-based access control.
- Tenant isolation.
- Protected API operations.
- Secure invitation acceptance.
- Environment-based secret management.

### Granular Financial Permissions

| Permission | Purpose |
|---|---|
| `review.correct` | Correct financial or review information |
| `review.revalidate` | Revalidate corrected work |
| `review.approve` | Approve reviewed work |
| `accounting.post` | Perform authorized accounting posting |

These permissions are separate so that access to an organization does not automatically grant every financial operation.

---

# Technology Stack

| Layer | Technology |
|---|---|
| Frontend | React, TypeScript, Vite |
| Backend | Python, FastAPI |
| Database | PostgreSQL |
| ORM | SQLAlchemy |
| Authentication | Supabase Auth |
| Object Storage | Supabase Storage |
| AI Model Integration | Google Gemini |
| Agent Orchestration | RELAY Supervisor / Planner Architecture |
| Email Provider | Resend |
| Background Processing | Python Workers |
| CI/CD | GitHub Actions |
| Frontend and Backend Hosting | Render |
| Version Control | Git and GitHub |

---

# System Architecture

```text
                      RELAY PLATFORM
                            |
             +--------------+--------------+
             |                             |
         FRONTEND                       BACKEND
       React / Vite                    FastAPI
             |                             |
             |                    Authentication
             |                             |
             |                    Authorization
             |                             |
             |                    Business Logic
             |                             |
             +-----------------------------+
                                           |
                               +-----------+-----------+
                               |           |           |
                            Database    Storage     AI Layer
                          PostgreSQL   Supabase    Gemini
                               |                       |
                               |                 Supervisor
                               |                  / Planner
                               |                       |
                               |                 Agent Execution
                               |                       |
                               |                 Tool Interaction
                               |                       |
                               |                 Result Handling
                               |                       |
                               +-----------+-----------+
                                           |
                                    Worker System
                                           |
                               +-----------+-----------+
                               |                       |
                          Email Worker            Task Worker
                               |                       |
                             Resend              AI Workflows
```

---

# Project Structure

```text
relay-platform/
|
|-- backend/
|   |-- agents/
|   |   `-- supervisor/
|   |
|   |-- api/
|   |   |-- routes/
|   |   `-- stubs/
|   |
|   |-- auth/
|   |
|   |-- db/
|   |   `-- runtime/
|   |
|   |-- integrations/
|   |
|   |-- workers/
|   |
|   `-- ...
|
|-- frontend/
|   |-- src/
|   `-- ...
|
|-- scripts/
|   |-- backup_storage.py
|   |-- restore_storage.py
|   `-- seed_dev.py
|
|-- supabase/
|   `-- migrations/
|
|-- .github/
|   `-- workflows/
|
|-- tests/
|
|-- .env.example
`-- README.md
```

---

# Local Installation and Development Setup

## Prerequisites

- **Git**
- **Python `>=3.11`** (defined in [`pyproject.toml`](pyproject.toml); CI uses Python `3.11`)
- **Node.js `22` and `npm`** (CI runs Node.js `22`)
- **PostgreSQL `17`** (or an accessible local PostgreSQL instance; CI runs `postgres:17`)
- **Supabase project** (required for `AUTH_MODE=prod` JWT/JWKS authentication and live Supabase Storage)
- **Google Gemini API key** (required for live AI agent execution when `LLM_MODE=gemini` or `real`; not required for offline `LLM_MODE=fake`)
- **Resend account** (required only when testing live transactional emails with `EMAIL_PROVIDER=resend`; local dev defaults to `mock` or `disabled`)

## Clone the Repository

```bash
git clone https://github.com/sanjeeth-malve/relay-platform.git
cd relay-platform
```

Key directories:
- `backend/` — FastAPI API routes (`api/`), auth/RBAC (`auth/`), DB repositories (`db/`), agents (`agents/`), Tool Executor & domain tools (`tools/`), checkpointed workflows (`workflows/`), deterministic rules (`rules/`), email outbox services (`services/email/`), and polling worker (`workers/`).
- `frontend/` — React 19 + TypeScript + Vite SPA (`src/features/`, `src/pages/`, `src/components/`, `src/lib/api/`).
- `scripts/` — Migration runner (`migrate.py`), dev seeder (`seed_dev.py`), encrypted DB backup/verify (`backup_db.py`), Storage backup/restore (`backup_storage.py`, `restore_storage.py`), and OpenAPI export (`export_openapi.py`).
- `supabase/migrations/` — Ordered, forward-only plain SQL migrations (`01` through `21`).
- `.github/workflows/` — CI (`ci.yml`) and manual-dispatch worker workflows (`email-worker.yml`, `task-worker.yml`).

## Backend Installation

1. **Create and activate a Python virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   # Linux / macOS: source .venv/bin/activate
   ```
2. **Install backend dependencies:**
   ```powershell
   python -m pip install --upgrade pip
   pip install -c requirements-prod.txt -e ".[dev]"
   ```
3. **Configure backend environment variables:**
   ```powershell
   cp .env.example .env
   ```
   Edit `.env` (never commit it) using the variable categories below:

| Category | Variables | Local Dev Notes |
| :--- | :--- | :--- |
| **Auth & Mode** | `AUTH_MODE`, `DEV_USER_ROLE`, `CORS_ORIGINS` | `AUTH_MODE=dev` uses a local dev identity; `CORS_ORIGINS` includes `http://localhost:5173,http://127.0.0.1:5173` |
| **Database** | `DATABASE_URL`, `DB_SCHEMA`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | Local Postgres DSN (`postgresql+asyncpg://...`) + isolated schema (e.g. `relay_test_integration`, never `public`) |
| **AI / LLM** | `LLM_MODE`, `LLM_PROVIDER`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `OPENAI_API_KEY`, `OPENAI_MODEL` | Use `LLM_MODE=fake` offline, or `LLM_MODE=gemini` with `GEMINI_API_KEY` and `GEMINI_MODEL` |
| **Supabase** | `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY`, `STORAGE_BUCKET` | Required when `AUTH_MODE=prod` or using live Supabase Storage |
| **Email & Crypto** | `EMAIL_PROVIDER`, `EMAIL_FROM_ADDRESS`, `EMAIL_FROM_NAME`, `RESEND_API_KEY`, `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID`, `EMAIL_PAYLOAD_ENCRYPTION_KEYS` | Use `EMAIL_PROVIDER=mock` or `disabled` locally; `resend` requires `RESEND_API_KEY` + AES-256-GCM keyring |

4. **Start the backend API and verify health:**
   ```powershell
   uvicorn backend.main:app --reload --port 8000
   ```
   - Liveness: `GET http://127.0.0.1:8000/api/v1/health/live` → `200 OK`
   - Readiness: `GET http://127.0.0.1:8000/api/v1/health/ready` → `200 OK` (verifies PostgreSQL connectivity and schema)

## Frontend Installation

1. **Install dependencies and configure environment:**
   ```bash
   cd frontend
   npm install
   cp .env.example .env
   ```
   Set `VITE_API_BASE_URL=http://localhost:8000` and `VITE_USE_MOCKS=false` in `frontend/.env` (add `VITE_SUPABASE_URL` and `VITE_SUPABASE_PUBLISHABLE_KEY` only when testing `AUTH_MODE=prod`). Never place secrets in `VITE_*` variables.
2. **Start the dev server, run checks, and build:**
   ```bash
   npm run dev          # http://localhost:5173
   npm run lint         # ESLint
   npm run format:check # Prettier
   npm run typecheck    # TypeScript
   npm test             # Vitest
   npm run build        # Production bundle -> frontend/dist/
   ```

## Database Setup

> **Local vs. Production:** Always verify `DB_SCHEMA` and `DATABASE_URL` before running migrations. Local development uses an isolated local schema (`relay_test_integration`, `relay_dev`, or `relay_sanjeet`). **Production (`relay_prod`) migrations require explicit authorization and a verified encrypted backup.**

1. **Ensure local PostgreSQL is running** on `127.0.0.1:5432` (with your configured local database/credentials in `.env`).
2. **Inspect and apply migrations:**
   ```powershell
   python -m scripts.migrate --list
   python -m scripts.migrate --dry-run
   python -m scripts.migrate
   ```
3. **Seed local development data (local dev schemas only):**
   ```powershell
   python -m scripts.seed_dev --dry-run
   python -m scripts.seed_dev
   ```
   `scripts/seed_dev.py` only permits allowlisted local schemas (`relay_sanjeet`, `relay_dev`, `relay_test_integration`) and rejects production or remote hosts.
4. **Verify connectivity:** Visit `http://127.0.0.1:8000/api/v1/health/ready` with the backend running.

## Running RELAY Locally

1. Configure `.env` (`AUTH_MODE=dev`, `LLM_MODE=fake`, `EMAIL_PROVIDER=mock`, local `DATABASE_URL`, `DB_SCHEMA=relay_test_integration`) and `frontend/.env`.
2. Ensure local PostgreSQL is running and migrations/dev seed are applied.
3. Start the backend API: `uvicorn backend.main:app --reload --port 8000`.
4. *(Optional)* Start the polling worker in another terminal (`python -m backend.workers` for loop mode, or `python -m backend.workers --once` for single-pass mode).
5. Start the frontend: `cd frontend && npm run dev`.
6. Open `http://localhost:5173` in your browser and verify `/api/v1/health/ready`.
7. With `AUTH_MODE=dev` and `seed_dev` applied, access the seeded Client and Reviewer workspaces locally.

## Troubleshooting

- **Database connection / DSN errors:** `scripts/migrate.py` expects `postgresql://` or `postgres://` (`asyncpg.connect`), whereas the app normalizes `postgresql://` and `postgresql+asyncpg://`. Remote `AUTH_MODE=prod` hosts require `?sslmode=require|verify-ca|verify-full`.
- **Missing environment variables:** In `AUTH_MODE=prod`, startup fails closed if `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `STORAGE_BUCKET`, or live LLM credentials are missing.
- **CORS or frontend/backend URL mismatch:** Ensure `CORS_ORIGINS` in backend `.env` includes the exact frontend origin (`http://localhost:5173`) and `VITE_API_BASE_URL` matches the backend URL without a trailing slash.
- **Supabase authentication failures:** Confirm `VITE_SUPABASE_URL` / `VITE_SUPABASE_PUBLISHABLE_KEY` match the backend's `SUPABASE_URL` and that redirect URLs (`/auth/callback`) are allowlisted in Supabase Auth.
- **Dependency installation failures:** Use Python `>=3.11` and `pip install -c requirements-prod.txt -e ".[dev]"` rather than an unpinned `requirements.txt`.
- **Gemini configuration errors:** Ensure `LLM_MODE=gemini`, `GEMINI_API_KEY`, and a valid `GEMINI_MODEL` are set (or use `LLM_MODE=fake` offline).
- **Storage access failures:** Verify `STORAGE_BUCKET` exists in Supabase Storage and `SUPABASE_SECRET_KEY` has access.

---

# Testing and Reliability

RELAY includes automated tests covering:

- Backend logic.
- API functionality.
- Authentication.
- Organization isolation.
- Role and permission enforcement.
- Invitation security.
- Database integration.
- Task claiming and lifecycle management.
- Worker interruption handling.
- Retry and lease behavior.
- Email outbox processing.
- Frontend functionality.
- Frontend builds and type checking.

GitHub Actions runs backend, PostgreSQL integration, and frontend validation workflows.

---

# Deployment Architecture and Guide

| Component | Service | Notes |
| :--- | :--- | :--- |
| **Source Control** | GitHub (`sanjeeth-malve/relay-platform`) | Protected `main` branch + CI |
| **Frontend Hosting** | Render Static Site (Free) | Built from `frontend/` |
| **Backend Hosting** | Render Web Service (Free) | Dockerized FastAPI (`backend/Dockerfile`) |
| **Database** | Supabase PostgreSQL | Isolated production schema `relay_prod` |
| **Authentication** | Supabase Auth | Google OAuth + JWT/JWKS verification |
| **Object Storage** | Supabase Storage | Private document bucket |
| **AI Provider** | Google Gemini | Official `google-genai` SDK |
| **Email Provider** | Resend | Transactional email API (`/emails`) |
| **Background Execution** | GitHub Actions | Manual `workflow_dispatch` one-shot workers (`$0/mo`) |

## Frontend Deployment (Render Static Site)

- **Root Directory:** `frontend`
- **Build Command:** `npm ci && npm run build`
- **Publish Directory:** `dist`
- **Trigger:** Auto-deploys from GitHub `main`.
- **Required Public Variables (`VITE_*`):** `VITE_API_BASE_URL` (Render backend URL), `VITE_USE_MOCKS=false`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`.
- **Communication:** Sends `Authorization: Bearer <token>` on `/api/v1/*` REST calls and `fetch`-based SSE streams (`/api/v1/tasks/{id}/events`).
- **Verification:** Load the deployed site, verify sign-in/redirect to `/auth/callback`, and confirm `/api/v1/auth/me` succeeds.

## Backend Deployment (Render Web Service)

- **Build:** Docker (`backend/Dockerfile`, `requirements-prod.txt`, Python `3.11-slim` multi-stage build).
- **Start Command:** `exec uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers`
- **Health Check Path:** `/api/v1/health/ready`
- **Required Production Env Categories:**
  - **Runtime & CORS:** `AUTH_MODE=prod`, `CORS_ORIGINS` (exact deployed frontend origin)
  - **Database:** `DATABASE_URL` (Supabase Session Pooler port `5432` or direct Postgres with `?sslmode=require`), `DB_SCHEMA=relay_prod`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`
  - **Supabase:** `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY`, `STORAGE_BUCKET`
  - **AI:** `LLM_MODE`, `GEMINI_API_KEY`, `GEMINI_MODEL`
  - **Email & Encryption** *(required when sending invitations from `relay-api`)*: `EMAIL_PROVIDER=resend`, `RESEND_API_KEY`, `EMAIL_FROM_ADDRESS`, `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID`, `EMAIL_PAYLOAD_ENCRYPTION_KEYS`
- **Verification:** Confirm Render deploy status is Live and `GET /api/v1/health/ready` returns `200 OK`.

## Database and Migrations

- **Production Schema:** `relay_prod` on Supabase PostgreSQL, tracked in `relay_prod.schema_migrations` across sequential plain-SQL files (`01`–`21`).
- **Backup-Before-Migration Process:**
  1. Create an AEAD-encrypted dump via `python -m scripts.backup_db --schema relay_prod --cadence daily` (requires `BACKUP_ENCRYPTION_KEY` and PostgreSQL `pg_dump`/`pg_restore`).
  2. Verify decryption (`scripts.backup_db --decrypt`) and `pg_restore --list` TOC integrity; delete temporary plaintext files immediately.
  3. *(Note: Live end-to-end Supabase Storage recovery has not yet been verified.)*
- **Applying Migrations:** Run `python -m scripts.migrate --dry-run` first, then `python -m scripts.migrate` (each migration executes in an atomic transaction). **Production migrations require explicit authorization and a verified backup.**
- **Rollback Policy:** Migrations are forward-only and additive; restore from the verified encrypted backup if rollback is required.

## GitHub Actions Workers

RELAY runs background workers on-demand via GitHub Actions (`--once`) rather than a continuously running `$7/mo` Render Background Worker.

| Workflow | Mode | Status | Purpose |
| :--- | :--- | :--- | :--- |
| [`.github/workflows/email-worker.yml`](.github/workflows/email-worker.yml) | `--mode email --max-runtime-seconds 120` | `workflow_dispatch` only | Drains up to 10 due `email_outbox` rows via Resend (**production single-email smoke test verified**) |
| [`.github/workflows/task-worker.yml`](.github/workflows/task-worker.yml) | `--mode tasks --max-runtime-seconds 540` | `workflow_dispatch` only | Claims and executes up to 1 queued AI task (**production execution not yet verified**) |

- **Organization Scoping:** Both workflows accept an optional `organization_id` `workflow_dispatch` input (`--organization-id <UUID>`) to restrict processing to one organization.
- **Required GitHub Actions Secrets & Variables:**
  - **Email Worker Secrets:** `DATABASE_URL`, `RESEND_API_KEY`, `EMAIL_PAYLOAD_ENCRYPTION_KEYS`, `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID` | **Variable:** `EMAIL_FROM_ADDRESS`
  - **Task Worker Secrets:** `DATABASE_URL`, `SUPABASE_SECRET_KEY`, `GEMINI_API_KEY` | **Variables:** `SUPABASE_URL`, `STORAGE_BUCKET`, `GEMINI_MODEL`, `LLM_MODE`
- **Inspecting Execution:** Check GitHub Actions run logs (`gh run view <run_id> --log`) and query `relay_prod.email_outbox` / `relay_prod.tasks` read-only.

## Email Deployment

- **Flow:** Enqueued atomically into `email_outbox` (with AES-256-GCM AAD-bound `encrypted_context` for sensitive links like invitation URLs) and delivered by `email-worker.yml` via Resend `/emails` with `Idempotency-Key`.
- **Sender & Keys:** `EMAIL_FROM_ADDRESS` must be a Resend-verified sender (or `onboarding@resend.dev` for Resend account-owner testing). `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID` and `EMAIL_PAYLOAD_ENCRYPTION_KEYS` (32-byte base64 JSON map) must match identically between `relay-api` and `email-worker`.
- **Verification:** Confirm `email_outbox.status = 'sent'`, non-null `provider_message_id`, and `encrypted_context IS NULL`.

## Production Deployment Checklist

- [ ] `.env` and secrets excluded from Git; all Render and GitHub Secrets/Variables configured.
- [ ] Fresh encrypted `relay_prod` backup created and verified (`--decrypt` + `pg_restore --list`).
- [ ] All required SQL migrations (`01`–`21`) applied and verified in `relay_prod.schema_migrations`.
- [ ] `AUTH_MODE=prod`, Supabase URL/keys/bucket, and `CORS_ORIGINS` match deployed URLs.
- [ ] Render frontend Static Site and backend Web Service live; `/api/v1/health/ready` returns `200 OK`.
- [ ] Google OAuth `/auth/callback` and Client/Reviewer workspace access verified.
- [ ] GitHub Actions `email-worker.yml` and `task-worker.yml` remain `workflow_dispatch` only with minimal `contents: read` permissions.
- [ ] Resend sender (`EMAIL_FROM_ADDRESS`) and matching `EMAIL_PAYLOAD_ENCRYPTION_*` keys verified before live invitations.

---

# Security and Operational Warnings

- **Never commit `.env` files or credentials** to Git.
- **Never expose** `DATABASE_URL`, `SUPABASE_SECRET_KEY`, `GEMINI_API_KEY`, `RESEND_API_KEY`, `BACKUP_ENCRYPTION_KEY`, or `EMAIL_PAYLOAD_ENCRYPTION_KEYS` in logs, client bundles, or documentation.
- **Never use production credentials for local development.**
- **Production migrations require explicit authorization and a verified encrypted backup.**
- **Do not enable scheduled AI task-worker execution** without explicit approval and mid-turn checkpoint validation.
- **AI-generated financial outputs are never automatically approved** — preserve human review and permission gates before accounting posting.
- **Follow controlled validation procedures** for all production deployments and worker runs.

---

# Current Project Status

RELAY is actively being developed.

### Implemented Areas

- Supervisor/planner-oriented agent orchestration.
- AI-assisted document and accounting workflows.
- Tool-assisted agent execution infrastructure.
- GST return preparation workflow support.
- Task lifecycle and worker reliability mechanisms.
- Multi-organization workspaces.
- Client and Reviewer roles.
- Granular financial permissions.
- Dynamic accounting-period selection.
- Team and access management infrastructure.
- Secure invitation acceptance infrastructure.
- Email outbox and Resend integration.
- Database and Storage backup/recovery tooling.
- Automated backend, frontend, and PostgreSQL integration tests.

### Recently Verified

- Main-branch CI validation.
- PostgreSQL integration tests.
- Frontend checks and build.
- Production database migrations through Migration 21.
- Controlled production email delivery through GitHub Actions and Resend.

### Further Validation Required

- Complete real-user invitation and acceptance workflow.
- End-to-end Client-to-Reviewer financial workflow.
- Controlled production AI task-worker execution.
- Live Storage backup and recovery verification.
- Additional agent checkpointing and recovery improvements.

---

# Future Development

Planned areas of continued development include:

- More specialized financial agents.
- Improved agent checkpointing.
- Better recovery from interrupted model turns.
- Expanded document-processing capabilities.
- More advanced accounting workflows.
- Stronger end-to-end validation.
- Improved agent observability and execution tracing.
- Expanded human review and approval capabilities.

---

# Core Principles

1. **Agent-first automation** — use AI agents to coordinate real multi-step financial operations.
2. **Tool-assisted execution** — agents interact with application capabilities rather than relying only on conversational responses.
3. **Reliable orchestration** — manage task state, leases, retries, and interruptions.
4. **Human oversight** — preserve human review and authorization for financial decisions.
5. **Secure workspaces** — enforce organization isolation and backend permissions.
6. **Traceable operations** — maintain structured task and workflow state.
7. **Cost-conscious infrastructure** — use controlled background execution without requiring a continuously running paid worker.

---

## RELAY

**From documents to decisions — AI agents coordinating financial work, with humans in control.**
