# RELAY — Team Taskbook (6-Day Hackathon Plan)

> **Product:** RELAY — *the full-stack AI firm*  
> **Team:** 2 Developers (**Lead**, **Sanjeet**) using Antigravity agents on short-lived branches

---

## 1. Roles & Ownership Matrix

| Area | Primary Owner | Notes |
| :--- | :--- | :--- |
| **Docs & Shared Contracts** | **Lead** | Coordinates shared contract changes via `docs/contracts/CHANGE_REQUESTS.md` |
| **Backend Runtime, Auth Framework & Orchestration Spine** (`core/{config,errors,logging}.py`, shared `auth/` framework & prod JWT authentication, `schemas/shared/`, polling worker, `workflows/`, shared `/tasks` & `/reviews` & `/auth/me` routes) | **Lead** | `core/{config,errors,logging}.py` & `schemas/shared/` lock after Base phase; `tools/framework/`, `agents/framework/`, and shared `core/` events/LLM interfaces transferred to Sanjeeth under project-owner-confirmed `CR-010`; `AUTH_MODE=dev` identity mapping in `backend/auth/dependencies.py` is Sanjeeth-owned per `CR-008` |
| **Shared Database & Storage Foundation** (`backend/db/`, shared SQL migrations, DB connection & persistence layer, Supabase Storage foundation) | **Sanjeeth** | Authorized for DB/storage foundation; `backend/db/` locks after Base phase; shared schema/contract changes require `docs/contracts/CHANGE_REQUESTS.md` & Lead review |
| **Bookkeeping Document Workflow, Upload & Intake** (document upload persistence/validation, `Intake`, & document workflow auth integration) | **Sanjeeth** | Integrates with Lead-owned Supervisor/runtime spine & frozen API contracts; includes `backend/auth/dependencies.py` `AUTH_MODE=dev` identity mapping per approved `CR-008` |
| **Core Orchestration Agents** (`Supervisor`, `Verifier`) | **Lead** | Shared runtime + LangGraph `StateGraph` |
| **Frontend Shell** (Vite app, auth, layout, SSE timeline, Review Queue UI, OpenAPI TS codegen) | **Sanjeeth** | Built against stub-first endpoints on Day 1 |
| **Bookkeeping** (backend, `backend/rules/`, migrations, AI integration, document workflow, tools, agent, UI, tests) | **Sanjeeth** | Deep vertical slice; `frontend/src/features/bookkeeping/` transferred under project-owner-confirmed `CR-010` |
| **Tax & Compliance** (backend, `backend/rules/`, migrations, tests, frontend features) | **Sanjeeth** | Reads bookkeeping strictly via `LedgerReader` (`data/fixtures/` until Bookkeeping is live) |
| **Claims, Hiring, Support** | *Unassigned until Split Checkpoint* | Assigned at Split Checkpoint based on velocity |

---

## 2. Stub-First & OpenAPI Workflow

1. **Stub-First Rule:** Shared routes (`/api/v1/auth/me`, `/documents`, `/tasks`, `/reviews`) and `LedgerReader` are implemented first as typed FastAPI stubs returning fixture data (`data/fixtures/`) so Sanjeet is unblocked on Day 1, then swapped for real DB implementations incrementally.
2. **OpenAPI Export:** `scripts/export_openapi.py` generates `docs/contracts/openapi.json`. CI fails if the committed `openapi.json` is stale. The frontend generates TypeScript API types from it.

---

## 3. Phased 6-Day Vertical-Slice Plan

> **Strategy:** Vertical slices in sequence—spine first, Bookkeeping deep, then Tax & Compliance, then lighter Claims/Hiring/Support, then integration. Do **not** build all six department agents in parallel.

### Phase 0: Setup & Pivot *(Day 1 Morning)*
- Merge this docs & rules pivot PR into `main`.
- Set up individual dev Postgres databases (`DATABASE_URL` per developer—never shared) and `.env` from `.env.example`.
- **Day-1 Verification Step:** Verify exact `GEMINI_MODEL` API identifier, billing/quota, **image input** support, and **function calling** support via the official Google GenAI Python SDK; document confirmed model ID.

### Phase 1: Base Spine & Golden Slice *(Day 1 Afternoon – Day 2)*
- **Lead:** Production Supabase Auth JWT authentication/rollout (`AUTH_MODE=prod`) & shared auth framework/runtime (`auth/`), stub-first shared API routes (`/auth/me`, `/tasks`, `/reviews`), `scripts/export_openapi.py`, polling worker (`FOR UPDATE SKIP LOCKED`), `Tool Executor`, shared agent runtime (`LLM_MODE=fake|real`), LangGraph checkpointing, `Supervisor` + `Verifier` skeletons, `LedgerReader` fixture stub coordination, and backend half of the **Golden Example** (`hello` agent + `hello` tool + route + test).
- **Sanjeeth:** Shared SQL migrations (`clients`, `user_profiles`, `documents`, `tasks`, `task_events`, `agent_runs`, `tool_executions`, `review_items`, `simulated_actions`, `audit_events`), database connection/session and persistence repositories (`backend/db/`), Supabase Storage foundation, Bookkeeping document workflow & Intake implementation, `AUTH_MODE=dev` identity mapping in `backend/auth/dependencies.py` & Bookkeeping document workflow auth integration (`CR-008` approved), plus Frontend app shell (React + TS + Vite + Tailwind + React Router + TanStack Query), OpenAPI TS typegen, auth flow (`AUTH_MODE=dev` + Supabase), document upload UI, SSE `fetch` client + live task timeline, Review Queue UI, `simulated_actions` view, and frontend page for the **Golden Example**.

### Split Checkpoint *(End of Phase 1 / "Base Done")*
**What "Base Done" Means:**
- [ ] All shared migrations apply cleanly to a fresh dev Postgres DB.
- [ ] `POST /api/v1/documents` and `POST /api/v1/tasks` work end-to-end with the polling worker picking up a task and streaming SSE `task_events` to the frontend timeline.
- [ ] `review_items` pause (`waiting_approval`) and resume (`/reviews/{id}/decide`) work end-to-end.
- [ ] Golden Example vertical slice (`hello` agent + tool + route + migration + `pytest` with `LLM_MODE=fake` + frontend page) passes `pytest`, `ruff`, OpenAPI diff check, and frontend build.
- [ ] Locked paths (`backend/core/`, `backend/db/`, `backend/schemas/shared/`, `backend/tools/framework/`, `backend/agents/framework/`) are **frozen**; subsequent edits require `docs/contracts/CHANGE_REQUESTS.md`.
- [ ] Assign **Claims**, **Hiring**, and **Support** owners based on remaining time.

### Phase 2: Bookkeeping Deep *(Day 3 — Sanjeeth; Verifier integration & unassigned UI coordinated with Lead)*
- Invoice/bill vision extraction tool (`LLM_MODE=fake|real`), deterministic GSTIN/math/duplicate validation (`backend/rules/`), expense categorization, bank statement matching, balanced double-entry `ledger_entries`, threshold-based `review_items` escalation, **Verifier** independent check (Lead-owned), and Bookkeeping tests/backend endpoints.

### Phase 3: Tax & Compliance *(Day 4 — Sanjeeth)*
- Deterministic GST engine (`backend/rules/gst/`) reading via `LedgerReader`, `GstReturnDraft`, doubtful-ITC & pre-filing approval gates, `simulated_actions` (`gst_filing`), statutory compliance calendar (`obligations`, `alerts`), notice-reply escalation, and Tax & Compliance UI.

### Phase 4: Insurance Claims *(Day 5 Morning — Assigned Owner)*
- Lighter vertical slice: policy/bill intake, coverage check, claim packet, always-approve gate before `simulated_actions` (`insurer_submission`), and Claims UI.

### Phase 5: Hiring *(Day 5 Afternoon — Assigned Owner)*
- Lighter vertical slice: resume screening, ranked shortlist (automatic release), approval gate before offer (`simulated_actions`), and Hiring UI.

### Phase 6: Support *(Day 6 Morning — Assigned Owner)*
- Lighter vertical slice: client-record-grounded Q&A, automatic escalation on refunds, disputes, complaints, negative sentiment, or ungrounded answers, and Support UI.

### Phase 7: Integration & Demo *(Day 6 Afternoon — Both)*
- Wire Tax directly to live Bookkeeping `LedgerReader` implementation.
- Seed realistic Indian SMB fixtures in `data/` for a full **monthly close** + multi-service demo.
- Run full `pytest` (`LLM_MODE=fake`), `ruff`, OpenAPI CI check, and verify clean local startup from scratch.

---

## 4. Git Workflow

- **`main` is protected:** No direct pushes or commits to `main`. There is **no `develop` branch**.
- **Short-lived branches:** Name branches `<owner>/<task>`, e.g., `lead/bookkeeping-extraction`, `sanjeet/tax-gst-engine`.
- **Small PRs:** Keep PRs focused; reviewed by the other developer before merging to `main`.
- **Daily Rebase & Tags:** Rebase active branches on `main` daily. Tag key milestones (e.g., `base-done`, `mvp-demo`).
- **Retired Legacy Branches:** Existing remote branches `origin/develop`, `origin/feature/agents`, `origin/feature/backend`, `origin/feature/frontend`, and `origin/feature/integrations` are **retired after this Phase 0 docs PR is merged** and replaced by `main` + short-lived branches.

---

## 5. Daily Sync & Antigravity Working Rules

- **Daily 10-Minute Sync:** Share what shipped, review any pending entries in `docs/contracts/CHANGE_REQUESTS.md`, and unblock dependencies.
- **Antigravity Rules:** Every coding session must follow [`AGENTS.md`](../AGENTS.md)—read required docs first, respect domain ownership and locked paths, never touch `float` for money, run `pytest` (`LLM_MODE=fake`) and `ruff` before finishing, and log shared contract needs in `docs/contracts/CHANGE_REQUESTS.md`.
- **CR-010 & CR-011 Platform Integration Transfer (Project-Owner-Confirmed 2026-12-03):** Following Lead approval of `CR-010` and subsequent project-owner confirmation of `CR-011` transferring remaining platform implementation responsibility, Sanjeeth's workspace executes shared runtime persistence (`backend/db/runtime/`), `Supervisor` & independent `Verifier` (`backend/agents/`), durable workflow orchestration & `FOR UPDATE SKIP LOCKED` polling worker (`backend/workflows/`, `backend/workers/`), shared Migration 8 + forward-only Migration 9 (`tasks`, `lease_fencing_token`, `task_documents`, `task_events`, `agent_runs`, `tool_executions`, `review_items`, `audit_events`, `simulated_actions`, `workflow_checkpoints`), DB-backed `/api/v1/tasks` and `/api/v1/reviews` routes + SSE replay, and `backend/core/errors.py` JSON validation serialization fix while preserving frozen API/data schemas (`docs/contracts/openapi.json` & `backend/schemas/shared/`) and keeping `AUTH_MODE=prod` fail-closed (`501`) pending verified Supabase JWT configuration.
- **Phase 6 Complete HITL Review, Correction & Reprocessing Extension:** Migration 10 (`20261203070000_sanjeet_phase6_hitl_reviews.sql`) adds versioned proposal lineage (`review_proposal_versions`), client/staff information requests (`review_information_requests`), claim/reassignment/expiry/invalidation semantics on `review_items`, and non-destructive extraction correction provenance on `document_extractions`, exposed via extended `/api/v1/reviews/*` and `/api/v1/bookkeeping/extractions/{id}/correct` routes, deterministic reprocessing (`backend/workflows/hitl_reprocessing.py`), and tools `bookkeeping.correct_extraction` + `bookkeeping.approve_adjustment` (`24` total bookkeeping tools).
