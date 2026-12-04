# RELAY — API & Integration Contracts

> **Product:** RELAY — *the full-stack AI firm*  
> **Status:** Shared Technical Contract

This document defines the shared HTTP/SSE conventions, core endpoints, internal agent/tool interfaces, and contract-change workflow across Frontend, Backend, and Agents. Domain-specific endpoints live in [`docs/contracts/<domain>.md`](contracts/README.md).

---

## A. API Conventions

- **Base Prefix:** `/api/v1`
- **Protocol & Format:** HTTP/REST with `application/json` (plus `text/event-stream` for SSE and `multipart/form-data` for document upload).
- **HTTP Methods:** `GET` (idempotent reads), `POST` (create / state transitions), `PATCH` (partial updates).
- **Authentication Header:** `Authorization: Bearer <supabase_access_token>` on all protected routes (in local `AUTH_MODE=dev`, backend injects the fixed dev profile when configured).
- **Organization Selection Header:** `X-Organization-Id: <client-org-uuid>` selects the active client workspace for firm staff (`reviewer` / `admin`) on organization-scoped routes (validated server-side against `staff_organization_memberships`; `client` callers cannot override their DB-bound `organization_id`).
- **Validation:** All payloads validated with **Pydantic v2**; frontend types generated from `docs/contracts/openapi.json`.
- **Pagination:** Standard `limit` (default `50`, max `100`) and `offset` (default `0`) query parameters on list endpoints.
- **Idempotency:** `POST /api/v1/tasks` accepts `idempotency_key` to prevent duplicate task creation on retries.
- **Error Format:** All `4xx`/`5xx` errors return the JSON envelope in [Section G](#g-error-contract).

---

## B. Authentication & Tenancy Contract

1. **Client Sign-In:** Frontend authenticates via Supabase Auth (or local dev profile when `AUTH_MODE=dev`) and obtains a Bearer JWT.
2. **Backend Verification (`AUTH_MODE=prod`):** FastAPI `auth/` verifies the JWT strictly with `ES256` against Supabase JWKS (`iss=<SUPABASE_URL>/auth/v1`, `aud="authenticated"`, valid `exp`/`nbf`, valid UUID `sub`), rejecting `alg=none`, HS256 fallback, malformed tokens (`401`), and ignoring/rejecting dev role headers (`X-Dev-Role`).
3. **Identity & Role Resolution:** Backend resolves `user_id`, `role` (`client | reviewer | admin`), `is_active`, and client `organization_id` strictly from active `user_profiles` in Postgres (never from JWT `user_metadata`/`app_metadata`, request bodies, or query parameters).
4. **Staff Organization Membership (`CR-012`):** `client` users are locked strictly to their non-null DB `user_profiles.organization_id`. Both `reviewer` and `admin` profiles have `user_profiles.organization_id IS NULL` and have **no implicit global access**; they may access only organizations where an active row exists in `staff_organization_memberships` for an active `clients` record.
5. **Organization Selection (`X-Organization-Id`):** Organization-scoped staff requests in `AUTH_MODE=prod` must send a valid UUID in `X-Organization-Id` (`400` if missing or malformed, `403` if membership/client/profile is inactive or missing). Query-parameter `organization_id` values cannot bypass or substitute `X-Organization-Id` (any mismatch returns `403`). `AuthContext.organization_id` is nullable (`UUID | None`) when `/api/v1/auth/me` is requested without an organization header.
6. **Worker Execution Scope:** Background workers execute queued tasks under an explicit restricted task-scoped system execution context locked solely to the originating task's `organization_id` and active originating actor attribution (`allow_system_execution`), never using an unrestricted global system context.

---

## C. Shared Endpoints

> **Stub-First Rule:** Core shared endpoints are backed by real database queries and deterministic domain services; test fixtures remain under `data/fixtures/` for unit tests and local seeding.

### Auth
- `GET /api/v1/auth/me` — Returns DB-backed `{ user_id, organization_id, role, is_active, client, authorized_organizations }`. For `client` users, `organization_id` and `client` reflect their bound active organization and `authorized_organizations` contains `[client]`. For `reviewer`/`admin` users, `authorized_organizations` lists only their active membership organizations; `organization_id` and `client` are populated if a verified `X-Organization-Id` header is provided and `null` otherwise. Fails closed (`403`) when no RELAY `user_profiles` row is provisioned yet.
- `PATCH /api/v1/auth/business-profile` — Updates the canonical `clients.name` for the caller's verified active organization (`client` owner or authorized `admin` via `X-Organization-Id`; `reviewer` rejected `403`). Accepts `{ name, expected_name? }`, enforces optimistic concurrency (`409 STALE_BUSINESS_PROFILE` on mismatch), rejects changes to GSTIN/PAN/ownership/roles (`extra="forbid"`), and writes a `business_profile.name_updated` entry to `audit_events`.

### Self-Service Business Onboarding (`CR-013` / Phase 11D)
- `GET /api/v1/onboarding/status` — Verifies the Supabase ES256 JWT (`get_verified_jwt_identity`, without allowing access to workspace data) and returns authoritative lifecycle state (`authenticated_unregistered | onboarding_in_progress | onboarding_completed | onboarding_recovery_required | inactive_or_blocked`), verified email status, and any existing draft or provisioned client summary.
- `GET /api/v1/onboarding/registration` — Returns the current authenticated owner's draft/completed registration record (`404` if none exists). Raw PAN is never returned (only `pan_masked` + `pan_provided`).
- `PUT /api/v1/onboarding/draft` — Saves/updates partial multi-step onboarding progress per `user_id` (`status='draft'`); rejects staff accounts (`403`) and users who already own a business (`409`).
- `POST /api/v1/onboarding/submit` — Atomically validates and provisions **exactly one** `clients` organization (`owner_user_id = user_id`), `client`-only `user_profiles` row, initial Chart of Accounts, initial open accounting period, completed `business_registrations`, legal consent version/timestamp, and `audit_events` inside one serialized transaction (`409` on duplicate user/business/GSTIN or conflicting idempotency key; idempotent `200` replay on identical key+payload).
- `POST /api/v1/onboarding/recover` — Reconciles interrupted provisioning safely without creating a duplicate organization.
- `POST /api/v1/onboarding/logo` — Optional PNG/JPEG/WebP business logo upload (`<= 2 MiB`, strict magic-byte check, SVG disallowed).

### Documents
- `POST /api/v1/documents` — Upload file(s) (`kind`: `invoice | bank_statement | policy | resume | other`) to Supabase Storage and persist `documents` row (`201 Created`).
- `GET /api/v1/documents` — List documents (`limit`, `offset`, optional `kind`, `status`).
- `GET /api/v1/documents/{id}` — Get document metadata and signed download URL.

### Tasks
- `POST /api/v1/tasks` — Create a firm task (`202 Accepted`).
- `GET /api/v1/tasks` — List tasks (`limit`, `offset`, optional `type`, `status`).
- `GET /api/v1/tasks/{id}` — Get task details, current status, and summary output.
- `GET /api/v1/tasks/{id}/events` — Authenticated SSE stream of `task_events`.
- `POST /api/v1/tasks/{id}/cancel` — Request cancellation (active client of the task's organization or active firm `reviewer`/`admin`; `409` if already terminal or cancelling).

#### `POST /api/v1/tasks` Contract
**Request Body:**
```json
{
  "type": "monthly_close",
  "message": "Close November 2026 books and prepare GST return.",
  "document_ids": ["uuid-1", "uuid-2"],
  "idempotency_key": "unique-request-key"
}
```
- **`type` enum:** `monthly_close | gst_return_prep | compliance_check | insurance_claim | hiring_shortlist | support_chat`
- **`message`:** Optional string context/instructions.
- **`document_ids`:** List of UUIDs referencing uploaded `documents` belonging to the caller's organization.
- **`idempotency_key`:** Required string; same key with the same payload returns the existing task (`202`), while same key with a different payload returns `409 Conflict`.

**Response (`202 Accepted`, `TaskOut`):**
```json
{
  "id": "task-uuid",
  "organization_id": "org-uuid",
  "type": "monthly_close",
  "status": "queued",
  "message": "Close November 2026 books and prepare GST return.",
  "document_ids": ["uuid-1", "uuid-2"],
  "idempotency_key": "unique-request-key",
  "created_at": "2026-12-01T10:00:00Z",
  "updated_at": "2026-12-01T10:00:00Z"
}
```

**Task Statuses (9):** `queued | planning | running | waiting_input | waiting_approval | verifying | completed | failed | cancelled`.

### Reviews (Human-in-the-Loop Queue)
- `GET /api/v1/reviews` — List review items (`limit`, `offset`, optional `status`, `task_id`).
- `GET /api/v1/reviews/{id}` — Get review item details, evidence, and suggested action.
- `POST /api/v1/reviews/{id}/decide` — Submit human decision (`ReviewDecision`: `{ "status": "approved | rejected | modified", "decision": { "notes": "...", "edits": {} } | null }`); resumes paused task if all pending reviews are resolved (`409` if parent task is cancelled/terminal or `cancel_requested`, and `422` if `edits` are supplied on `approved`/`rejected` or fail strict schema validation).

Domain-specific endpoints (e.g., `/api/v1/bookkeeping/*`, `/api/v1/tax/*`, `/api/v1/compliance/*`) are documented in `docs/contracts/<domain>.md`.

---

## D. SSE Event Contracts (`GET /api/v1/tasks/{id}/events`)

### Client Authentication & Reconnection
- **Never** pass access tokens in URL query parameters.
- The frontend **must** use an authenticated `fetch`-based SSE client sending `Authorization: Bearer <access_token>`.
- Every emitted event is persisted in `task_events` with a monotonic/unique `event_id` (`id:` SSE field) and `created_at`.
- On reconnect, the client sends `Last-Event-ID` to replay missed events and/or refetches `GET /api/v1/tasks/{id}`.

### Standard SSE Event Names
| Event | Meaning |
| :--- | :--- |
| `task.status` | Top-level task status transition (`queued` -> `planning` -> ... -> `completed`) |
| `plan.created` | Supervisor generated the execution plan |
| `agent.started` | An agent began execution (`agent_name`) |
| `agent.completed` | An agent finished and returned `AgentResult` |
| `agent.handoff` | Supervisor routed work to the next agent |
| `tool.started` | Centralized Tool Executor began a tool call |
| `tool.completed` | Tool Executor finished a tool call (success or handled error) |
| `review.required` | Execution paused (`waiting_approval`); `review_item_id` created |
| `review.resolved` | Reviewer/admin decided a `review_item` |
| `verification.completed` | Verifier agent finished independent second check |
| `output.ready` | Final structured outputs and/or `simulated_actions` persisted |
| `task.failed` | Task terminated with an error |

---

## E. Internal Agent & Tool Interfaces

### 1. Task Execution Entrypoint (Worker -> LangGraph Workflow)
```python
async def execute_task(
    task_id: UUID,
    organization_id: UUID,
    user_id: UUID,
    task_type: TaskType,
    message: str | None,
    document_ids: list[UUID],
) -> None: ...
```

### 2. Shared Agent Runner (Supervisor -> Shared Agent Runtime)
```python
async def run_agent(
    agent_spec: AgentSpec,
    task_input: dict[str, Any],
    execution_context: ExecutionContext,
) -> AgentResult: ...
```

### 3. Centralized Tool Execution (Agent Runtime -> Tool Executor)
```python
async def execute_tool(
    tool_name: str,
    arguments: dict[str, Any],
    execution_context: ExecutionContext,
) -> ToolResult: ...
```

**Trusted `execution_context`:** Backend-constructed metadata containing `organization_id`, `user_id`, `role`, `task_id`, `agent_name`, and `allowed_tools`. Agents cannot forge `execution_context`, invoke tools outside `allowed_tools`, or bypass `consequential` approval gates.

### 4. `AgentResult` Contract
- `status`: enum `completed | needs_review | failed`
- `confidence`: float in range `0.0`–`1.0`

```json
{
  "agent_name": "bookkeeping",
  "status": "completed",
  "data": {},
  "evidence": [],
  "errors": [],
  "confidence": 0.92,
  "needs_review": false,
  "review_reason": null
}
```

---

## F. External & Simulated Integration Policy

- **Core:** Gemini (`GEMINI_MODEL` via Google GenAI SDK) and Supabase Storage run exclusively from the backend. **No direct provider calls from the frontend.**
- **Simulated Actions:** GST filing, insurer submission, email/WhatsApp notifications, and interview scheduling are recorded in `simulated_actions` (`backend/integrations/` mocks/simulators).
- **Optional Helpers (Late):** `Crustdata` and `Olostep` adapters (if added after core flows) live in `backend/integrations/` and are invoked only via the centralized Tool Executor.

---

## G. Error Contract

All `4xx`/`5xx` API errors return:
```json
{
  "error": {
    "code": "RESOURCE_NOT_FOUND",
    "message": "The requested task could not be found.",
    "details": {}
  }
}
```

| Status | Meaning | Typical Use Case |
| :--- | :--- | :--- |
| `200` | OK | Successful `GET` or `PATCH` |
| `201` | Created | Document uploaded or resource created synchronously |
| `202` | Accepted | Asynchronous task queued (`POST /api/v1/tasks`) |
| `400` | Bad Request | Malformed request or invalid state transition |
| `401` | Unauthorized | Missing, expired, or invalid JWT |
| `403` | Forbidden | Caller lacks required role (`client` vs `reviewer`/`admin`) or tenant access |
| `404` | Not Found | Resource does not exist or is outside caller's organization |
| `409` | Conflict | Idempotency conflict or invalid task/review transition |
| `410` | Gone | Review item or approval token expired, superseded, invalidated, or cancelled (`REVIEW_GONE`) |
| `422` | Unprocessable Entity | Pydantic validation error |
| `429` | Too Many Requests | Rate limit or quota exceeded |
| `500` | Internal Server Error | Unexpected backend failure |
| `502` | Bad Gateway | Upstream service (e.g., Gemini API, Supabase Storage, optional helper) failed |
| `503` | Service Unavailable | Dependent service temporarily unavailable |

---

## H. Contract-Change Process & CI OpenAPI-Diff Rule

1. **Contract Changes:** Never modify shared/locked schemas (`docs/API_INTEGRATION_CONTRACTS.md`, `docs/DATA_CONTRACTS.md`, `backend/schemas/shared/`) silently. Append a proposal to [`docs/contracts/CHANGE_REQUESTS.md`](contracts/CHANGE_REQUESTS.md) and wait for the other developer's approval.
2. **OpenAPI Export & CI Diff Rule:** The backend exports `docs/contracts/openapi.json` via `scripts/export_openapi.py`. CI runs `export_openapi.py` and **fails if `docs/contracts/openapi.json` is stale** (differs from the committed file). The frontend generates TypeScript API types directly from `docs/contracts/openapi.json`.

---

## I. CR-011 Shared Runtime Operational Endpoints & Authentication Status

- **Operational Extensions (Backwards-Compatible with Section C):**
  - `GET /api/v1/tasks/{id}/runs` — List persisted `agent_runs` traces executed for a tenant task.
  - `GET /api/v1/tasks/{id}/tools` — List sanitized `tool_executions` records executed for a tenant task.
  - `GET /api/v1/tasks/{id}/events` — Replays persisted `task_events` (`id > Last-Event-ID`), supports `?follow=true` live tailing with `: keepalive` heartbeats, and enforces header authentication.
  - `GET /api/v1/reviews/{id}/history` — Inspect full `review_items` metadata, payload hash/versioning, audit trail, and single-use execution consumption record.
- **Phase 6 HITL Review Lifecycle & Extraction Correction Endpoints (`backend/api/routes/reviews.py`, `backend/api/routes/bookkeeping.py`):**
  - `GET /api/v1/reviews/queue` — Keyset-paginated rich HITL queue with `category`, `risk_level`, `status`, `assigned_to_me`, `claimed_by_me`, `completed_only`, `date_from`/`date_to` filters.
  - `GET /api/v1/reviews/{id}/detail`, `/versions`, `/evidence` — Rich review metadata, immutable `review_proposal_versions` lineage, open/responded `review_information_requests`, and redacted evidence bundle (without `storage_path`, signed URLs, or secrets).
  - `POST /api/v1/reviews/{id}/claim`, `/release`, `/reassign` (admin-only), `/approve`, `/reject`, `/request-changes`, `/request-info`, and `/respond-info` — Exclusive claiming, admin reassignment, version/hash-pinned approvals, category rejection policies, structured change requests triggering worker reprocessing (`v -> v+1`), and `waiting_input` clarification loops.
  - `POST /api/v1/bookkeeping/extractions/{extraction_id}/correct` — Staff extraction correction endpoint (`ExtractionCorrectionRequest` -> `DocumentExtractionOut`) preserving immutable raw extraction provenance and invalidating prior unconsumed approvals.
- **Production Auth Boundary:** `AUTH_MODE=prod` remains **fail-closed (`501 NOT_IMPLEMENTED`)** in `backend/auth/dependencies.py` and worker/tool/agent executors until Supabase JWT keys (`SUPABASE_JWKS_URL` / `SUPABASE_JWT_SECRET`) and live JWT claim-to-profile contracts are provisioned and verified.
