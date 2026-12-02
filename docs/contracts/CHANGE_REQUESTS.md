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
