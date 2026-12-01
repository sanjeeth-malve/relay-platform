# Shared Contract & Locked-Path Change Requests

When any work requires modifying a **locked path** (`backend/core/`, `backend/db/`, `backend/schemas/shared/`, `backend/tools/framework/`, `backend/agents/framework/`) or **shared contract** (`docs/API_INTEGRATION_CONTRACTS.md`, `docs/DATA_CONTRACTS.md`):

1. **Do NOT edit the locked or shared file directly.**
2. Add a new entry below with status `PENDING`.
3. **STOP** and notify the other developer for review and approval before implementing the change.

---

## Change Request Log

| ID | Date | Requester | Target File(s) / Contract | Proposed Change & Rationale | Status (`PENDING` / `APPROVED` / `REJECTED`) | Reviewer & Date |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| CR-001 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Section C) | `POST /api/v1/tasks` example returns `{"task_id", "type", "status", "created_at"}` without defining full `TaskOut` fields, while `DATA_CONTRACTS.md` uses `id` for primary keys and `TaskOut` includes `id`, `organization_id`, `message`, `document_ids`, `idempotency_key`, `created_at`, `updated_at`. Confirm `TaskOut` (`id`) vs `task_id` alias for `POST /api/v1/tasks`. | PENDING | — |
| CR-002 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Section C), `docs/DATA_CONTRACTS.md` | `GET /api/v1/documents/{id}` specifies returning metadata plus a signed download URL, while `DATA_CONTRACTS.md` `Document` lists only `{id, client_id, kind, storage_path, status}`. Add optional `DocumentDetailOut.download_url` in Phase 1 or keep `DocumentOut` and add a separate download endpoint. | PENDING | — |
| CR-003 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Sections C & G) | Section C states duplicate `idempotency_key` returns the existing task, while Section G lists `409 Conflict` for idempotency conflicts. Clarify that identical `(organization_id, idempotency_key)` + same payload returns the existing task (`202`/`200`) and differing payload returns `409 Conflict`. | PENDING | — |
| CR-004 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Section C), `docs/DATA_CONTRACTS.md` | `POST /api/v1/reviews/{id}/decide` describes `(approved | rejected | modified, optional decision notes/edits)` without exact JSON property names. Confirm `ReviewDecision` fields `{status, decision}` matching `ReviewItem`. | PENDING | — |
| CR-005 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md` (Section E) | `AgentResult` shows `"status": "completed"` and `"confidence": 0.92` without specifying an enum of allowed `status` values (`completed | failed | needs_review | waiting_approval`). Formalize `AgentResult.status` enum before Phase 1 agent runtime. | PENDING | — |
| CR-006 | 2026-12-01 | Lead | `docs/API_INTEGRATION_CONTRACTS.md`, `AGENTS.md` | Align `AUTH_MODE` documentation (`dev | prod` instead of `dev | supabase`) and new Supabase key naming (`SUPABASE_PUBLISHABLE_KEY` / `SUPABASE_SECRET_KEY` + JWKS verification) across remaining doc references. | PENDING | — |
