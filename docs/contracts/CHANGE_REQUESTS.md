# Shared Contract & Locked-Path Change Requests

When any work requires modifying a **locked path** (`backend/core/`, `backend/db/`, `backend/schemas/shared/`, `backend/tools/framework/`, `backend/agents/framework/`) or **shared contract** (`docs/API_INTEGRATION_CONTRACTS.md`, `docs/DATA_CONTRACTS.md`):

1. **Do NOT edit the locked or shared file directly.**
2. Add a new entry below with status `PENDING`.
3. **STOP** and notify the other developer for review and approval before implementing the change.

---

## Change Request Log

| ID | Date | Requester | Target File(s) / Contract | Proposed Change & Rationale | Status (`PENDING` / `APPROVED` / `REJECTED`) | Reviewer & Date |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| *CR-000* | *YYYY-MM-DD* | *Lead / Sanjeet* | *Example only* | *Describe exact field/interface change and migration impact* | *PENDING* | *—* |
| CR-001 | 2026-12-01 | Sanjeet | `docs/API_INTEGRATION_CONTRACTS.md` (§A, §C list endpoints) | Lock paginated list response envelope (`{ items, total, limit, offset }` vs bare array) for `GET /api/v1/documents`, `GET /api/v1/tasks`, and `GET /api/v1/reviews`. | PENDING | — |
| CR-002 | 2026-12-01 | Sanjeet | `docs/API_INTEGRATION_CONTRACTS.md` (§C Documents) & `docs/DATA_CONTRACTS.md` (§2 `Document`) | Confirm multipart form field (`files` vs `file`), upload response shape (`Document` vs `Document[]`), signed URL key (`signed_url` vs `download_url`), and optional metadata (`filename`, `content_type`, `size_bytes`, `created_at`). | PENDING | — |
| CR-003 | 2026-12-01 | Sanjeet | `docs/API_INTEGRATION_CONTRACTS.md` (§C Tasks) & `docs/DATA_CONTRACTS.md` (§2) | Add canonical `Task` schema (`id`/`task_id` alignment between `POST 202` and `GET`, `client_id`, `period`, `message`, `document_ids`, `summary`, `output`, `updated_at`) and `POST /api/v1/tasks/{id}/cancel` request/response payload. | PENDING | — |
| CR-004 | 2026-12-01 | Sanjeet | `docs/API_INTEGRATION_CONTRACTS.md` (§D SSE Events) & `docs/DATA_CONTRACTS.md` | Specify JSON `data:` payload schema for all 12 SSE events (`id`/`event_id`, `task_id`, `timestamp`, `agent_name`, `tool_name`, `message`, `status`, `review_item_id`, `data`) and stream closure semantics on terminal status. | PENDING | — |
| CR-005 | 2026-12-01 | Sanjeet | `docs/API_INTEGRATION_CONTRACTS.md` (§C Reviews, `auth/me`) & `docs/DATA_CONTRACTS.md` | Confirm `POST /api/v1/reviews/{id}/decide` body fields (`status` vs `action`, `decision` edits, `notes`) and optional profile fields (`display_name`, `email`) on `GET /api/v1/auth/me`. | PENDING | — |
| CR-006 | 2026-12-01 | Sanjeet | `.github/workflows/ci.yml`, `docs/contracts/openapi.json` | Add frontend CI workflow job (`npm ci`, `lint`, `typecheck`, `test`, `build`) once `.github/workflows/ci.yml` is created, and export `docs/contracts/openapi.json` via `scripts/export_openapi.py` for `npm run gen:api`. | PENDING | — |
