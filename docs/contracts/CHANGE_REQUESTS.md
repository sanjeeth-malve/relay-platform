# Shared Contract & Locked-Path Change Requests

When any work requires modifying a **locked path** (`backend/core/`, `backend/db/`, `backend/schemas/shared/`, `backend/tools/framework/`, `backend/agents/framework/`) or **shared contract** (`docs/API_INTEGRATION_CONTRACTS.md`, `docs/DATA_CONTRACTS.md`):

1. **Do NOT edit the locked or shared file directly.**
2. Add a new entry below with status `PENDING`.
3. **STOP** and notify the other developer for review and approval before implementing the change.

---

## Change Request Log

| ID | Date | Requester | Target File(s) / Contract | Proposed Change & Rationale | Status (`PENDING` / `RESOLVED` / `REJECTED`) | Reviewer & Date |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| CR-001 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Section C) | **Decision:** `TaskOut` uses `id`; update the `202` response example in `API_INTEGRATION_CONTRACTS.md` to match `TaskOut` (`id`, `organization_id`, `type`, `status`, `message`, `document_ids`, `idempotency_key`, `created_at`, `updated_at`). | RESOLVED | Lead, 2026-12-02 |
| CR-002 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Section C), `docs/DATA_CONTRACTS.md` | **Decision:** `DocumentOut` keeps the 5 shared fields (`id`, `client_id`, `kind`, `storage_path`, `status`) and adds optional nullable `original_filename`, `content_type`, `size_bytes`, `uploaded_at`, `download_url`. | RESOLVED | Lead, 2026-12-02 |
| CR-003 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Sections C & G) | **Decision:** Identical `idempotency_key` + same payload returns the existing task (`202`); same `idempotency_key` + different payload returns `409 Conflict`. | RESOLVED | Lead, 2026-12-02 |
| CR-004 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Section C), `docs/DATA_CONTRACTS.md` | **Decision:** `ReviewDecision` stays `{status: approved|rejected|modified, decision: optional object with notes? and edits?}`. | RESOLVED | Lead, 2026-12-02 |
| CR-005 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Section E) | **Decision:** `AgentResult.status` is enum `completed | needs_review | failed`; `confidence` is `0.0`–`1.0`. | RESOLVED | Lead, 2026-12-02 |
| CR-006 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md`, `AGENTS.md` | **Decision:** Accepted as implemented (`AUTH_MODE=dev|prod`, `SUPABASE_PUBLISHABLE_KEY` / `SUPABASE_SECRET_KEY` + JWKS verification). | RESOLVED | Lead, 2026-12-02 |
| CR-007 | 2026-12-02 | Sanjeeth | `supabase/migrations/`, `supabase/seeds/`, `scripts/`, `backend/db/`, `docs/DATA_CONTRACTS.md`, `docs/MASTER_DEVELOPMENT_BLUEPRINT.md` | **Approved Design & Final PostgreSQL-Compatible Decisions:** Shared 11-table scope, global staff vs tenant-bound client rule (`chk_user_profiles_role_org_scope`), disjoint composite-FK uploader paths with `ON DELETE RESTRICT` + soft-deactivation (`is_active = FALSE`), Python-generated UUID PKs (no `gen_random_uuid()`), DDL-only migrations, guarded `dev_seed.sql` with fail-loud verification, non-empty `TEXT` for `business_type`/`filing_frequency`, repository-managed `updated_at`, deferred RLS, and future Phase 1A `AuthMeOut` alignment note (see `CR-007` details below). | RESOLVED | Lead (name and approval date not specified) |
| CR-008 | 2026-12-02 | Sanjeeth | `AGENTS.md`, `docs/TEAM_TASKBOOK.md`, `backend/auth/dependencies.py` | **APPROVED — Ownership & Dev-Auth Boundary Update (Option A):** Transfer Bookkeeping document workflow, `backend/auth/dependencies.py` development-mode identity mapping only (`AUTH_MODE=dev`), and document workflow auth integration to Sanjeeth while keeping production Supabase JWT verification/rollout, shared auth framework, and Bookkeeping UI with Lead. Exclude prod JWT, DB schema, and OpenAPI changes (see `CR-008` details below). | RESOLVED | Lead (approved; name and approval date not specified) |
| CR-009 | 2026-12-03 | Sanjeeth | `pyproject.toml`, `backend/db/` (extraction repository), `backend/tools/framework/`, `backend/agents/framework/`, shared Migration 2 (`tasks`, `agent_runs`, `tool_executions`, `review_items`), `docs/contracts/bookkeeping.md` | **APPROVED (Bookkeeping Scope Covered by Prior Blanket Approval) — Bookkeeping Phase 2 Document Intelligence:** Bookkeeping-owned implementation (`pypdf`/`pypdfium2` in `pyproject.toml`, `backend/db/document_extractions.py` while Base persistence remains active under `AGENTS.md` Section 6, `SupabaseStorageClient.download_object`, Bookkeeping extraction schemas/services/deterministic GST & financial validation rules/migration/tests) is authorized to proceed independently. Shared Lead-owned interfaces (`ToolSpec`/Tool Executor, `AgentSpec`/agent runner, `Supervisor`/`Verifier`, `execute_task`/polling worker, shared Migration 2 tables) remain Lead dependencies with unconfirmed framework delivery dates (see `CR-009` details below). | RESOLVED | Lead (previously granted blanket approval, reconfirmed by project owner; date not specified) |

---

### CR-007 Details: Shared PostgreSQL Schema Design

#### Approved Table Scope
- `clients`
- `user_profiles`
- `documents`
- `tasks`
- `task_documents`
- `task_events`
- `agent_runs`
- `tool_executions`
- `review_items`
- `audit_events`
- `simulated_actions`

#### Approved Architectural Principles & Resolved Decisions
- `organization_id` (`clients.id`) serves as the tenant ownership key across tenant-scoped records (`ON DELETE RESTRICT` on `user_profiles.organization_id` and `documents.organization_id`).
- `documents.organization_id` in PostgreSQL maps to the existing `DocumentOut.client_id` API field in application/repository code; repositories assemble any internal uploader attribution without modifying `DocumentOut`.
- Composite foreign keys (referencing parent `(id, organization_id)` superkeys, including `uq_documents_id_org` on `documents`) enforce same-organization relationships in PostgreSQL.
- **Role/organization scope rule (`user_profiles`):**
  - `client` profiles require non-null `organization_id`.
  - `reviewer` and `admin` profiles are strictly global and require `organization_id IS NULL`.
  - Enforced declaratively via `chk_user_profiles_role_org_scope`, paired with `uq_user_profiles_id_role UNIQUE (id, role)` and `uq_user_profiles_id_role_org UNIQUE (id, role, organization_id)`.
- **PostgreSQL 11+-compatible uploader tenant integrity (`documents`):**
  - Replaces the single `uploaded_by` column with four disjoint columns: `client_uploaded_by`, `client_uploader_role`, `staff_uploaded_by`, and `staff_uploader_role`.
  - `fk_documents_client_uploader` references `user_profiles (id, role, organization_id)` on `(client_uploaded_by, client_uploader_role, organization_id)` with `ON DELETE RESTRICT`, enforcing same-organization ownership and role `'client'`.
  - `fk_documents_staff_uploader` references `user_profiles (id, role)` on `(staff_uploaded_by, staff_uploader_role)` with `ON DELETE RESTRICT`, permitting global `reviewer`/`admin` profiles (`organization_id IS NULL` guaranteed by `chk_user_profiles_role_org_scope`).
  - `chk_documents_uploader_mutex` uses explicit `IS NULL` / `IS NOT NULL` predicates on all nullable columns (eliminating SQL three-valued `UNKNOWN` bypasses) to permit either no uploader, a `client` uploader only, or a `reviewer`/`admin` staff uploader only.
  - Default `ON UPDATE NO ACTION` on both composite foreign keys blocks mutating `role` or `organization_id` on referenced uploader profiles; avoiding PostgreSQL 15+ column-level `ON DELETE SET NULL (col)` and triggers preserves PostgreSQL 11+ compatibility.
- **Soft-deactivation instead of user deletion:** Because both uploader foreign keys use `ON DELETE RESTRICT`, user profiles are deactivated with `is_active = FALSE` rather than hard-deleted once referenced.
- **Python-generated UUID primary keys:** Remove `DEFAULT gen_random_uuid()` from PostgreSQL tables (`clients`, `user_profiles`, `documents`); Python application/repository code (and dev seeds) supplies explicit `uuid4()` primary keys.
- No foreign key to Supabase `auth.users`.
- `business_type` and `filing_frequency` remain non-empty `TEXT` fields consistent with the open-ended `Client` / OpenAPI contract.
- `updated_at` timestamps remain repository-managed (maintained in Python/SQLAlchemy repositories; no database `BEFORE UPDATE` triggers).
- SQL migrations under `supabase/migrations/` remain strictly **DDL-only**, schema-agnostic/unqualified, and applied via the existing forward-only migration runner (`scripts/migrate.py`).
- **Development-only seed strategy:** Seed data lives separately in `supabase/seeds/dev_seed.sql` and runs only through a guarded dev runner requiring `AUTH_MODE=dev` and an explicit non-production `DB_SCHEMA` allowlist, with **fail-loud post-seed verification** asserting both fixed development IDs (`DEV_ORGANIZATION_ID = 22222222-2222-4222-8222-222222222222`, `DEV_USER_ID = 11111111-1111-4111-8111-111111111111`) match expected `organization_id` and `role` rather than silently ignoring conflicting records.
- **RLS timing:** Row Level Security remains deferred to a dedicated follow-up security migration until production JWT auth (`AUTH_MODE=prod`) and per-transaction session GUC plumbing are ready.
- **API & Phase 1A OpenAPI boundary:** Existing API and OpenAPI contracts (`docs/contracts/openapi.json`) remain unchanged in this phase; aligning `AuthMeOut.organization_id` nullable/global-staff semantics for `AUTH_MODE=prod` (`reviewer`/`admin` with `organization_id = None`) is deferred to Phase 1A authentication implementation.

#### Deferred / Follow-Up Gates
- Confirm `ON DELETE` rules for remaining Migration 2–3 tables (`tasks`, `task_documents`, `task_events`, `agent_runs`, `tool_executions`, `review_items`, `simulated_actions`) at Migration 2 review.
- Resolve Phase 1A `AuthMeOut` / OpenAPI contract alignment prior to enabling `AUTH_MODE=prod` for global `reviewer`/`admin` accounts.

---

### CR-008 Details: Bookkeeping Document Workflow & Dev-Mode Auth Ownership (Option A — APPROVED)

#### Status
- **APPROVED (RESOLVED)** — Approved by Lead. Transfer is strictly limited to the Option A scope below.

#### Approved Ownership Boundaries (Option A)
- **Transfer to Sanjeeth:**
  - Bookkeeping document workflow (`backend/services/document_validation.py`, `backend/services/documents.py`, `backend/integrations/supabase_storage.py`, `backend/db/documents.py`, `backend/api/routes/documents.py`, and associated tests).
  - `backend/auth/dependencies.py` **development-mode (`AUTH_MODE=dev`) identity mapping only** (mapping `Role` / `DEV_USER_ROLE` / `X-Dev-Role` to distinct seeded dev user UUIDs while preserving `DEV_USER_ID` alias and `DEV_ORGANIZATION_ID`).
  - Authentication integration required specifically by the Bookkeeping document workflow.
- **Retain with Lead:**
  - Production Supabase JWT verification and rollout (`AUTH_MODE=prod` / Phase 1A JWKS & HS256 verification and live `user_profiles` lookup).
  - Shared authentication framework and broader runtime (`AuthContext` contract, `require_reviewer`, `backend/core/`, `backend/tools/framework/`, `backend/agents/framework/`, polling worker, `Supervisor`, `Verifier`).
  - Bookkeeping UI (unless separately reassigned).

#### Technical Rationale: Distinct Seeded Development Identities
- Migration 1 ([`20261202165043_sanjeet_shared_tenancy_and_documents.sql`](../../supabase/migrations/20261202165043_sanjeet_shared_tenancy_and_documents.sql)) enforces `chk_user_profiles_role_org_scope` (`client` requires non-null `organization_id`; `reviewer` and `admin` require `organization_id IS NULL`) and `documents` enforces separate composite uploader foreign keys (`fk_documents_client_uploader` and `fk_documents_staff_uploader`).
- The guarded dev seed (`supabase/seeds/dev_seed.sql` / `scripts/seed_dev.py`) seeds three separate development profiles:
  - Client: `11111111-1111-4111-8111-111111111111` (`DEV_USER_ID`, `organization_id = 22222222-2222-4222-8222-222222222222`)
  - Reviewer: `11111111-1111-4111-8111-111111111112` (`organization_id = NULL`)
  - Admin: `11111111-1111-4111-8111-111111111113` (`organization_id = NULL`)
- Currently `get_current_user()` in `backend/auth/dependencies.py` returns `user_id = 11111111-1111-4111-8111-111111111111` for all `X-Dev-Role` values, causing `reviewer` and `admin` document uploads to fail repository uploader verification (`InactiveUploaderError`) and PostgreSQL `fk_documents_staff_uploader`.

#### Explicit Exclusions & Contract Stability
- **Production authentication excluded:** `AUTH_MODE == "prod"` in `backend/auth/dependencies.py` remains the existing Phase 0B `501 NOT_IMPLEMENTED` placeholder; no JWT verification or production auth rollout is included in `CR-008`.
- **No OpenAPI or database schema changes:** `docs/contracts/openapi.json` (`AuthMeOut`, `DocumentOut`, `/api/v1/documents/*`), Migration 1 SQL, and `supabase/seeds/dev_seed.sql` remain completely unchanged.

---

### CR-009 Details: Bookkeeping Phase 2 — Document Intelligence Integration & Shared Dependency Request

#### Status
- **APPROVED FOR BOOKKEEPING SCOPE (RESOLVED)** — Covered by Lead's previously granted blanket approval for agreed Bookkeeping work (reconfirmed by project owner; original approval date not specified).
- **Authorized to Proceed (Bookkeeping-Owned):** `pyproject.toml` addition of `pypdf` and `pypdfium2`, `backend/integrations/supabase_storage.py` (`download_object`), Bookkeeping extraction schemas (`backend/schemas/bookkeeping.py`), deterministic validation rules (`backend/rules/`), `document_extractions` migration (`supabase/migrations/`) and repository (`backend/db/document_extractions.py`, while `backend/db/` remains open prior to post-Base lock per `AGENTS.md` Section 6), hybrid PDF/image parsing, `FakeDocumentExtractor` / `GeminiDocumentExtractor`, independent document intelligence orchestration, `docs/contracts/bookkeeping.md`, and offline tests (`LLM_MODE=fake`).
- **Remaining Lead-Owned Dependencies (Unchanged Ownership; Unconfirmed Delivery Dates):**
  - `ToolSpec`, centralized `execute_tool`, `ExecutionContext`, `ToolResult` (`backend/tools/framework/`).
  - `AgentSpec`, agent registry, shared `run_agent` runtime (`backend/agents/framework/`, `backend/core/`).
  - `Supervisor` dispatch, `Verifier` independent validation, `execute_task` workflow entrypoint (`backend/workflows/`), and `FOR UPDATE SKIP LOCKED` polling worker.
  - Shared Migration 2–3 tables (`tasks`, `task_documents`, `task_events`, `agent_runs`, `tool_executions`, `review_items`, `audit_events`, `simulated_actions`), `AUTH_MODE=prod` Supabase JWT verification, and Bookkeeping UI. Delivery dates for these Lead-owned framework components remain unconfirmed; Bookkeeping Phase 2 uses nullable `task_id` / `agent_run_id` columns (no dangling FKs) and clean service boundaries ready for future `ToolSpec` / `AgentSpec` adapters without inventing Lead-owned interfaces.

#### Requested Approvals & Clarifications
1. **Shared Python Dependencies (`pyproject.toml`):**
   - Approve adding **`pypdf`** (pure-Python digital PDF text/page/encryption inspection so digital PDFs avoid unnecessary OCR) and **`pypdfium2`** (self-contained PDF rasterizer for scanned/mixed PDF pages without requiring OS-level `poppler` or `tesseract` binaries in local Windows environments or `.github/workflows/ci.yml` Ubuntu runners; clean BSD/Apache-2.0 licensing).
2. **Bookkeeping Extraction Repository Location (`backend/db/` Lock Clarification):**
   - `AGENTS.md` Section 6 specifies that `backend/db/` (connection, session, and shared repositories) becomes **LOCKED after base** once shared persistence is finalized.
   - Confirm whether Bookkeeping-specific Phase 2 persistence (`document_extractions` repository) should reside in `backend/db/document_extractions.py` while Base is still open, or in a Bookkeeping-owned repository module (e.g., `backend/db/bookkeeping/` or `backend/repositories/bookkeeping_extractions.py` / `backend/services/`) so post-Base domain development never violates the `backend/db/` lock.
3. **Lead-Owned Orchestration Interfaces & Timeline:**
   - Confirm concrete Python module paths, class/function signatures, and delivery timeline for:
     - `ToolSpec`, tool registry, `ExecutionContext`, `ToolResult`, and centralized `execute_tool` (`backend/tools/framework/`).
     - `AgentSpec`, agent registry, and shared `run_agent` runtime (`backend/agents/framework/` / `backend/core/`).
     - `Supervisor` dispatch and `Verifier` independent validation interfaces.
     - Task execution workflow entrypoint (`execute_task` in `backend/workflows/`) and `FOR UPDATE SKIP LOCKED` polling worker.
     - **Migration 2** shared tables (`tasks`, `task_documents`, `task_events`, `agent_runs`, `tool_executions`, `review_items`, `audit_events`, `simulated_actions` scoped under `CR-007`), including confirmation that Bookkeeping's `document_extractions` may carry nullable `task_id` / `agent_run_id` columns initially (without dangling FKs) until Migration 2 lands.
4. **Parallel Bookkeeping Phase 2 Implementation Ahead of Framework:**
   - Confirm Sanjeeth may proceed independently with Bookkeeping-owned Phase 2 document intelligence components—private Storage `download_object`, hybrid digital-PDF/vision parsing, Gemini structured extraction (`google-genai`, `GEMINI_MODEL`, plus offline `LLM_MODE=fake` provider), `BookkeepingDocType` classification (`sales_invoice`, `purchase_invoice`, `expense_receipt`, `bank_statement`, `other`), deterministic validation rules (`backend/rules/`), and idempotent extraction persistence (`document_extractions`)—exposing clean service boundaries ready to wrap into `backend/tools/bookkeeping/` and `backend/agents/bookkeeping/` once item 3 is available.

#### Rationale
- Phase 2 read-only architecture discovery confirmed that Phase 1 document upload, Storage, and Postgres metadata are live-validated, whereas `backend/tools/framework/`, `backend/agents/framework/`, `backend/workflows/`, `backend/rules/`, polling worker execution, and Migration 2 tables do not yet exist in code, and `.venv`/system `PATH` currently lack `pypdf`, `pypdfium2`, `tesseract`, and `pdftoppm`.
- Early agreement on `pyproject.toml`, repository placement, and Lead spine contracts avoids merge conflicts, unblocks deterministic extraction + rules development behind `LLM_MODE=fake`, and aligns seamlessly with future `ToolSpec`/`AgentSpec` wiring.

#### File Scope Separation (Shared/Approval-Required vs. Bookkeeping-Owned)
- **Approved Shared Addition & Remaining Lead-Owned Dependencies:**
  - `pyproject.toml`: **approved** under blanket Bookkeeping authorization for adding `pypdf` and `pypdfium2` only (keeping `pillow` and `google-genai` bounds intact).
  - `backend/db/document_extractions.py`: **authorized** under Sanjeeth's active `backend/db/` ownership prior to post-Base lock (`AGENTS.md` Section 6), strictly scoped to Bookkeeping extraction persistence without altering `connection.py`, `session.py`, `documents.py`, or shared interfaces.
  - Lead-owned interfaces and implementation (remaining external dependencies; delivery dates unconfirmed): `backend/tools/framework/`, `backend/agents/framework/`, `backend/core/` runtime/LLM wrapper, `backend/workflows/` worker/Supervisor/Verifier graphs, shared Migration 2 SQL (`tasks`, `agent_runs`, `tool_executions`, `review_items`, etc.), `backend/api/routes/tasks.py` DB wiring, and shared cross-domain `backend/rules/thresholds.py` defaults (`DECISIONS.md` Section 2).
  - Shared `docs/contracts/openapi.json`, shared schemas (`backend/schemas/shared/`), shared auth (`AUTH_MODE=prod`), and shared task/review routes remain untouched.
- **Bookkeeping-Owned Phase 2 Scope (Sanjeeth — within `AGENTS.md`, `CR-007`, and `CR-008`):**
  - `backend/integrations/supabase_storage.py` (`download_object` via private authenticated Storage endpoint).
  - `backend/schemas/bookkeeping.py` (domain extraction Pydantic v2 models with `Decimal` money, `BookkeepingDocType`, per-field confidence and page/excerpt traceability).
  - `backend/services/` (hybrid PDF/image preprocessing, Gemini structured extractor + offline fake extractor, classification/validation/persistence orchestrator).
  - `backend/rules/gst/` & `backend/rules/bookkeeping/` (deterministic GSTIN Mod-36 checksum, CGST/SGST/IGST split & arithmetic rules, bank-balance continuity, period derivation, duplicate detection).
  - `supabase/migrations/<YYYYMMDDHHMMSS>_sanjeet_bookkeeping_document_extractions.sql` and extraction repository in the Lead-confirmed path.
  - `docs/contracts/bookkeeping.md` domain appendix and offline unit/service/security/migration tests (`tests/`, `LLM_MODE=fake`).
  - Downstream `backend/tools/bookkeeping/` and `backend/agents/bookkeeping/` wrappers once Lead's framework interfaces ship.

#### Dependencies, Preserved Decisions & Scope Exclusions
- **Preserved Decisions:** All `CR-007` schema rules (Python-generated UUID PKs, composite `(id, organization_id)` tenant FKs with `ON DELETE RESTRICT`, `TEXT + CHECK`, repository-managed `updated_at`, DDL-only unqualified migrations, deferred RLS) and `CR-008` Option A ownership boundaries remain strictly preserved.
- **Explicit Exclusions (Out of Scope for CR-009):**
  - No ownership transfer of `backend/core/`, `backend/tools/framework/`, `backend/agents/framework/`, `backend/schemas/shared/`, polling worker, `Supervisor`, `Verifier`, or Bookkeeping UI.
  - No changes to production Supabase JWT authentication (`AUTH_MODE=prod` remains Lead-owned and out of scope).
  - No accounting double-entry ledger posting (`ledger_entries`, `LedgerReader`) or bank transaction reconciliation implementation in this Phase 2 Document Intelligence scope.
  - No RAG / vector-store pipelines (`docs/MASTER_DEVELOPMENT_BLUEPRINT.md` Section J).
- **External Model Gate:** Live `LLM_MODE=real` execution requires `GEMINI_API_KEY` and `GEMINI_MODEL` verification via `scripts/check_gemini.py` (`AGENTS.md` Rule 8; `DECISIONS.md` Open Decision #1); automated tests strictly use `LLM_MODE=fake`.

#### Acceptance Criteria
1. Blanket Lead approval for Bookkeeping Phase 2 document intelligence scope is recorded in `CR-009` while keeping Lead framework dependencies and unconfirmed framework delivery dates explicitly separated.
2. `pyproject.toml` includes `pypdf` and `pypdfium2` compatible with existing `pillow` and `google-genai` constraints without touching unrelated shared files.
3. Extraction persistence lives in `backend/db/document_extractions.py` with an append-only migration for `document_extractions` carrying no FKs to unmigrated Lead tables (`tasks`, `agent_runs`).
4. Bookkeeping Phase 2 extraction components enforce `Decimal` arithmetic, treat all document text/images as untrusted data (EXIF stripping, page/pixel bounds, injection-hardened prompts, masked/redacted logs), prevent duplicate extractions via `(organization_id, document_id, content_sha256, extractor_version)` / `idempotency_key`, keep DB transactions closed across Storage/Gemini I/O, work independently of unfinished Lead framework components, and pass `pytest` (`LLM_MODE=fake`), `ruff check .`, `ruff format --check .`, and OpenAPI parity checks cleanly.
