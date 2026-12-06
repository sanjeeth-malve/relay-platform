# RELAY — Worker Reliability Hardening Design Plan

**Status:** Technical Implementation Plan (Read-Only Investigation — No Code/Workflow/Schema Changes Made)  
**Target Repository:** `relay-platform` (verified against `origin/main` at `86aeca0f5acbf1233b783a2ff3e76a6ae44d2a42`)  
**Related Plans:** `docs/architecture/EXISTING_AGENT_OPERATIONS_INTEGRATION.md`, `docs/architecture/RELAY_COMBINED_WORKER_GITHUB_ACTIONS_PLAN.md`

---

## 1. Current Behavior and Verified Defects

### Verified Baseline Behavior
- **CLI Entrypoint (`backend/workers/__main__.py` L173–202):** Supports `--once` and `--organization-id`. In `AUTH_MODE=prod`, `validate_worker_startup_settings()` (L39–51) requires DB, Supabase JWKS, Supabase Storage, and LLM configuration before starting.
- **Single-Pass Worker (`backend/workers/polling_worker.py` L125–193):** `run_worker_once()` executes maintenance (`expire_overdue_reviews`, `reconcile_expired_task_leases`, `reconcile_expired_email_outbox_leases`), then `process_email_outbox_batch(batch_size=10)` (`backend/services/email/delivery.py` L363–457), then `claim_next_task()` -> `execute_task()` (`backend/workflows/execute_task.py`) with a `15s` heartbeat (`polling_worker.py` L282–312) and `120s` lease (`L75`).
- **Email Outbox Crash Safety (`backend/db/email_outbox.py` L646–691):** `reconcile_expired_email_outbox_leases()` transitions expired `processing` rows to `uncertain` (retaining `encrypted_context`, incrementing `lease_fencing_token`) so potentially-dispatched emails are never blindly re-sent.
- **Checkpointed Resumption (`execute_task.py` L448, L480, `L492`, `L649`, `L826`, `L1394`):** `execute_task()` resumes from `get_latest_workflow_checkpoint()` using `if last_step < N:` guards; consequential DB/tool steps (`create_or_get_review_item`, `close_financial_period`, `record_simulated_action`, `PostgresToolIdempotencyStore`) are idempotent or gated behind committed checkpoints.

### Verified Defects for Independent & Bounded GitHub Actions Execution
1. **No independent `--mode` separation:** `EMAIL_PROVIDER=disabled` skips email processing (`polling_worker.py` L143), **but** `run_worker_once()` always calls `claim_next_task()` (`polling_worker.py` L177–190), and `__main__.py` L111–122 always initializes LLM/extractor clients even if only emails are needed.
2. **`SIGTERM` does not stop active AI tasks:** `__main__.py` L90–96 sets `stop_event` on `SIGINT`/`SIGTERM`. `polling_worker.py` L172 passes `stop_event` to `process_email_outbox_batch()` (`delivery.py` L426 stops between emails), **but `stop_event` is not passed to `execute_task()` or checked in `_heartbeat_loop()`** (`polling_worker.py` L263–312).
3. **`CancelledError` misclassifies worker shutdown as user cancellation:** In `polling_worker.py` L317–338, any `asyncio.CancelledError` on `exec_task_coro` where `cancel_reason != "lease_lost"` marks the task `TaskStatus.cancelled` permanently. Cancelling `exec_task_coro` on `SIGTERM` without distinguishing shutdown from user cancellation would falsely cancel healthy tasks.
4. **Lease reclamation burns genuine failure retry budget:** `claim_next_task()` (`backend/db/runtime/tasks.py` L684–734) increments `attempt_count` on **every** claim (L733), including reclaiming expired active leases (`lease_expires_at <= ts`), and `reconcile_expired_task_leases()` (`tasks.py` L782, L803–807) marks tasks `failed` (`WORKER_LEASE_EXPIRED_MAX_ATTEMPTS`) when `attempt_count >= max_attempts` (`3`). Three GitHub Actions timeouts/interruptions will permanently fail a valid task.
5. **Unbounded multi-document Step 1 transaction:** `execute_task.py` L708–763 runs `bookkeeping.extract_document` for all `docs_to_extract` inside one transaction before `save_workflow_checkpoint` (L786). A mid-batch `SIGKILL` rolls back all extractions in that pass.

---

## 2. Proposed Design

### 2.1 Independent Execution Modes (`--mode`)
Add `--mode {all,email,tasks}` (default `all`) and `--max-runtime-seconds <float>` (optional soft shutdown budget) to `backend/workers/__main__.py`:

| Mode | Maintenance Executed | Work Executed | Clients Initialized |
| :--- | :--- | :--- | :--- |
| `all` *(default)* | `expire_overdue_reviews`, `reconcile_expired_task_leases`, `reconcile_expired_email_outbox_leases` (if email enabled) | `process_email_outbox_batch()` then `claim_next_task()` -> `execute_task()` | DB + Storage (if configured) + LLM/Extractor |
| `email` | `reconcile_expired_email_outbox_leases()` only | `process_email_outbox_batch()` only | DB only (no LLM/Extractor/Storage required) |
| `tasks` | `expire_overdue_reviews()`, `reconcile_expired_task_leases()` only | `claim_next_task()` -> `execute_task()` only | DB + Storage (if configured) + LLM/Extractor |

- **Startup validation (`validate_worker_startup_settings`):** Scope LLM/Storage validation to `mode in ("all", "tasks")` so an `email`-only worker does not require `GEMINI_API_KEY` or `STORAGE_BUCKET`.

### 2.2 Graceful Cancellation (`SIGTERM` & Soft Runtime Budget)
1. **Propagate `stop_event`:** Pass `stop_event` into `run_worker_once()` -> `_heartbeat_loop()` (`polling_worker.py` L282) and `execute_task()`.
2. **Soft runtime timer:** When `--max-runtime-seconds` is set (e.g., `540s` on a `12m` GitHub Actions job), `__main__.py` schedules `loop.call_later(max_runtime_seconds, stop_event.set)` so the worker initiates graceful shutdown ~3 minutes before GitHub Actions sends `SIGTERM`/`SIGKILL`.
3. **Explicit `cancel_reason` distinction:**
   - `"lease_lost"`: another worker owns the task; exit immediately without touching the row.
   - `"task_cancelled"`: `cancel_requested=True` in DB; mark `TaskStatus.cancelled` (`polling_worker.py` L320–338).
   - `"worker_shutdown"` (`stop_event.is_set()`): cancel `exec_task_coro` (or exit between nodes), release lock cleanly and transition `status = 'queued'` (`locked_by=NULL, locked_at=NULL, lease_expires_at=NULL, next_run_at=utcnow(), lease_fencing_token=cur_token + 1`) so `claim_next_task()` can reclaim it! (**Corrected per Critical Review:** leaving `status` as `'running'`/`'verifying'` with `lease_expires_at=NULL` would make it permanently unclaimable.) Record a `task.interrupted` event (`status='queued'`, **not** `failed` or `cancelled`).
4. **Email batch shutdown:** Existing `delivery.py` L426 check (`if stop_event.is_set(): break`) already stops cleanly between emails; any unclaimed/in-flight email retains its DB state safely.

### 2.3 Retry & Lease Correctness (Interruptions vs. Genuine Failures)
Separate **infrastructure interruptions** from **genuine execution failures** without weakening `max_attempts`:
- **Existing `attempt_count` / `max_attempts` (`3`):** Incremented only on initial claim (`status == 'queued'`) or genuine transient retry (`BadGatewayError`, `TimeoutError`, `OperationalError` in `polling_worker.py` L339–396). Permanent business/validation exceptions still fail immediately (`WORKER_EXECUTION_ERROR`, L397–430).
- **New `interruption_count` / `max_interruptions` (`5`):**
  - Graceful `"worker_shutdown"` release: releases lock without incrementing `attempt_count`; increments `interruption_count` (or leaves it bounded by `max_interruptions`).
  - Expired active lease reclamation (`claim_next_task()` when `status IN ACTIVE_WORKER_STATUSES` and `lease_expires_at <= ts`): increments `interruption_count` instead of `attempt_count`!
  - `reconcile_expired_task_leases()`: fails with `WORKER_INTERRUPTION_LIMIT_EXCEEDED` only if `interruption_count >= max_interruptions` (`5`) or `WORKER_LEASE_EXPIRED_MAX_ATTEMPTS` if `attempt_count >= max_attempts` (`3`).
- **Lease fencing:** Every state mutation (`update_task_progress`, `heartbeat_task_lease`, shutdown release, lease reconciliation) continues to require `expected_worker_id` + `expected_fencing_token` and atomically increments `lease_fencing_token`.

### 2.4 Checkpoint & Consequential-Operation Safety
- **Step 1 per-document durability (`execute_task.py` L708–763):** Execute each `bookkeeping.extract_document` tool call in its own short transaction (`_with_tx`) rather than one multi-doc transaction. Because `execute_task.py` L728 already passes `idempotency_key=f"task-{task_id}-extract-{doc_id}"`, completed extractions are persisted immediately and replayed from `PostgresToolIdempotencyStore` on resume.
- **Node boundaries & HITL:** Preserve `if last_step < N:` guards (`L492`, `L649`, `L826`, `L1394`), `create_or_get_review_item`, `close_financial_period`, `record_simulated_action`, and `verify_task_execution` (`backend/agents/verifier/verifier.py`). A task cannot advance past `last_step` without committing `save_workflow_checkpoint`.
- **Email outbox:** Preserve `reconcile_expired_email_outbox_leases()` -> `uncertain` (`backend/db/email_outbox.py` L646–691) and Resend `Idempotency-Key`.

### 2.5 Execution Limits
- **Email job:** `timeout-minutes: 3`, `--mode email --max-runtime-seconds 120`, `EMAIL_REQUEST_TIMEOUT_SECONDS=10.0`, `batch_size=10`.
- **AI task job:** `timeout-minutes: 12`, `--mode tasks --max-runtime-seconds 540`, `DEFAULT_LLM_TIMEOUT_SECONDS=45.0` (`core/llm.py` L30), `DEFAULT_GEMINI_TIMEOUT_SECONDS=45.0` (`document_extractors.py` L84).
- Increasing GitHub Actions timeout alone is insufficient because without `stop_event` propagation, per-doc Step 1 commits, and `interruption_count` separation, a killed job still loses in-progress Step 1 work and burns `attempt_count`.

### 2.6 GitHub Actions Split Execution Design (`$0/mo`)
Two separate jobs/workflows reusing `python -m backend.workers --once`:

| Property | Email Worker Job | AI Task Worker Job |
| :--- | :--- | :--- |
| **Schedule** | `*/5 * * * *` (or `*/10 * * * *`) + `workflow_dispatch` | `*/15 * * * *` + `workflow_dispatch` |
| **Command** | `python -m backend.workers --once --mode email --max-runtime-seconds 120` | `python -m backend.workers --once --mode tasks --max-runtime-seconds 540` |
| **Concurrency Group** | `relay-email-worker-prod` (`cancel-in-progress: false`) | `relay-task-worker-prod` (`cancel-in-progress: false`) |
| **Job Timeout** | `timeout-minutes: 3` | `timeout-minutes: 12` |
| **Required Secrets** | `DATABASE_URL`, `RESEND_API_KEY`, `EMAIL_PAYLOAD_ENCRYPTION_KEYS`, `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID` | `DATABASE_URL`, `SUPABASE_SECRET_KEY`, `GEMINI_API_KEY` |
| **Delayed/Skipped Cron Recovery** | Next run reconciles expired `processing` leases to `uncertain` and claims due `pending`/`retry_scheduled` rows | Next run reclaims expired leases via `interruption_count` and resumes from `workflow_checkpoints` |
| **Observability** | GitHub Actions job summary/failure notifications + `relay_prod.email_outbox` (`status`, `last_error_code`) | GitHub Actions job summary/failure notifications + `relay_prod.tasks` / `task_events` |

---

## 3. Exact Files and Functions Affected
1. `backend/workers/__main__.py`: `main()`, `run_worker_process()`, `validate_worker_startup_settings()` (add `--mode`, `--max-runtime-seconds`, mode-scoped client init/validation).
2. `backend/workers/polling_worker.py`: `WorkerConfig`, `run_worker_once()`, `_heartbeat_loop()` (mode dispatch, `stop_event` cancellation, `"worker_shutdown"` release).
3. `backend/db/runtime/tables.py`: `tasks_table` (add `interruption_count`, `max_interruptions`).
4. `backend/db/runtime/tasks.py`: `claim_next_task()`, `reconcile_expired_task_leases()`, new `release_task_lease_on_shutdown()`.
5. `backend/workflows/execute_task.py`: Step 1 `_extract_docs()` (per-document committed transaction) and `asyncio.CancelledError` clean propagation.
6. `supabase/migrations/`: new append-only Migration 21 adding `interruption_count` and `max_interruptions` to `tasks`.
7. `.github/workflows/`: new scheduled workflow(s) for `email` and `tasks` (replacing or splitting the combined plan).

---

## 4. Database / Schema Changes
Append-only Migration 21 on `tasks`:
```sql
ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS interruption_count INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS max_interruptions INTEGER NOT NULL DEFAULT 5;

ALTER TABLE tasks
    ADD CONSTRAINT chk_tasks_interruption_bounds
    CHECK (interruption_count >= 0 AND max_interruptions >= 1);
```
- Strictly additive, zero-downtime, backward-compatible with all existing rows (`DEFAULT 0` / `DEFAULT 5`).

---

## 5. Backward-Compatibility Considerations
- `python -m backend.workers --once` (without `--mode`) defaults to `--mode all`, preserving exact existing behavior for tests and scripts.
- Existing `--organization-id` and `WORKER_ORGANIZATION_ID` scoping remain unchanged and optional (omitted = safe global multi-tenant processing).
- `EMAIL_PROVIDER=disabled` continues to disable email outbox processing in `--mode all`.

---

## 6. Migration and Rollout Strategy
1. Apply Migration 21 (`interruption_count`, `max_interruptions`) to `relay_prod` after backup.
2. Deploy/merge hardened worker code + unit/Postgres integration tests.
3. Configure GitHub Actions Secrets/Variables and enable the split `email-worker` and `task-worker` workflows.
4. Verify via `workflow_dispatch` with `--mode email` and `--mode tasks`.

---

## 7. Test and Acceptance Criteria
Add/extend tests in `tests/` (with `LLM_MODE=fake` and PostgreSQL integration):
1. **SIGTERM during email delivery:** `stop_event` stops `process_email_outbox_batch()` cleanly between emails without corrupting `email_outbox`.
2. **SIGTERM during AI task execution:** `stop_event` cancels `exec_task_coro`, releases lease (`locked_by=None`), preserves `status`, does **not** increment `attempt_count`, and does **not** mark `cancelled`.
3. **Lease expiry & reclamation:** Expired active task reclaimed by `claim_next_task()` increments `interruption_count` (not `attempt_count`) and fails only after `max_interruptions`.
4. **Interrupted vs. genuine failure:** Genuine `BadGatewayError`/`TimeoutError` increments `attempt_count` up to `max_attempts` (`3`); shutdown/lease-expiry does not consume `attempt_count`.
5. **Stale lease fencing:** Stale worker with old `lease_fencing_token` receives `StaleTaskLeaseError` / `StaleEmailOutboxLeaseError` and cannot mutate rows.
6. **Checkpoint resume & consequential idempotency:** Resuming after Step 1/Step 2/Step 4 interruption skips committed steps, replays `bookkeeping.extract_document` via `PostgresToolIdempotencyStore`, and never duplicates `review_items`, `close_financial_period`, or `simulated_actions`.
7. **Concurrent worker execution:** Two concurrent `--once` workers claim disjoint `email_outbox` batches and disjoint `tasks` via `SKIP LOCKED`.
8. **Multi-tenant isolation:** Global mode (`organization_id=None`) processes multiple orgs while preserving per-row `organization_id` isolation; `--organization-id` strictly restricts scope.
9. **Backward compatibility:** `python -m backend.workers --once` without `--mode` executes both email and task paths identically to current behavior.

---

## 8. Risks, Unresolved Questions & Implementation Order
- **Risks:**
  - GitHub Actions `schedule` dispatch jitter (5–15+ min) means email delivery is near-real-time rather than instant.
  - Repositories with no push activity for 60 days have scheduled GitHub Actions workflows auto-disabled by GitHub.
  - A single uncheckpointed node exceeding `max-runtime-seconds` (`540s`) repeatedly will hit `max_interruptions` (`5`) unless broken into smaller per-doc checkpoints (addressed in Step 1).
- **Unresolved Question:** Whether `email-worker` should run every 5 minutes or 10 minutes (`*/5` vs `*/10`) given GitHub Actions free-minute usage (~`1–2 min` per run on `ubuntu-latest`).

---

## 9. Estimated Implementation Stages
1. **Stage 1 — Schema & Task Lease Layer:** Migration 21 (`interruption_count`, `max_interruptions`), `tables.py`, `tasks.py` (`claim_next_task`, `reconcile_expired_task_leases`, `release_task_lease_on_shutdown`).
2. **Stage 2 — Worker CLI & Graceful Shutdown:** `__main__.py` (`--mode`, `--max-runtime-seconds`), `polling_worker.py` (`stop_event` propagation, `"worker_shutdown"` handling).
3. **Stage 3 — Workflow Step 1 Per-Doc Durability:** `execute_task.py` per-document extraction transaction boundary.
4. **Stage 4 — Test Suite & GitHub Actions Workflows:** Unit + Postgres integration tests for all 9 criteria, then `.github/workflows/` split jobs.

---

## 10. Critical Review Resolutions

### Resolution 1 — Shutdown Task Eligibility (`backend/db/runtime/tasks.py`)
- **Original Concern:** Releasing a task on `SIGTERM` with `status = 'running'`/`'verifying'`, `locked_by = NULL`, and `lease_expires_at = NULL` could strand the task permanently.
- **Verified Code Behavior:** Confirmed in `backend/db/runtime/tasks.py` L673–688 (`claim_next_task`). `eligible_clause` matches **only**:
  1. `status == 'queued'` AND `next_run_at <= ts` AND (`locked_by IS NULL` OR `lease_expires_at IS NULL` OR `lease_expires_at <= ts`), **OR**
  2. `status IN ACTIVE_WORKER_STATUSES` AND `lease_expires_at IS NOT NULL` AND `lease_expires_at <= ts`.
  - Leaving `status IN ('planning', 'running', 'verifying')` with `lease_expires_at = NULL` matches **neither** branch, making the task permanently unclaimable.
- **Corrected Design:**
  - `release_task_lease_on_shutdown()` must atomically transition the task to **`status = 'queued'`** (with `locked_by = NULL`, `locked_at = NULL`, `lease_expires_at = NULL`, `next_run_at = ts`, `lease_fencing_token = cur_token + 1`), guarded by `cancel_requested = FALSE` and `expected_worker_id` + `expected_fencing_token`.
  - When reclaimed, `claim_next_task()` (`tasks.py` L713–717) sets `status = 'planning'`, and `execute_task()` (`execute_task.py` L448, L480) resumes from `get_latest_workflow_checkpoint()` (`last_step`) regardless of `tasks.status`, skipping all committed steps (`if last_step < N:`).
  - **Before/After Transitions:**
    - *User cancel (`cancel_requested = TRUE`):* `running` -> `cancelled` (`locked_by = NULL`, `lease_expires_at = NULL`, `cancelled_at = ts`).
    - *Graceful worker shutdown (`stop_event` set, `cancel_requested = FALSE`):* `running`/`planning`/`verifying` -> `queued` (`locked_by = NULL`, `lease_expires_at = NULL`, `next_run_at = ts`, `interruption_count += 1`, `lease_fencing_token += 1`, `attempt_count` unchanged).
- **Remaining Uncertainty:** None for eligibility; requires `execute_task()` to accept `status == 'planning'` on resume (already verified at `execute_task.py` L448–486).

### Resolution 2 — Interruption Budget & Long-Running Execution
- **Original Concern:** `max_interruptions = 5` does not make repeated interruption safe if a single node exceeds the `540s` (`9m`) internal budget.
- **Verified Code Behavior (Worst-Case Duration Math):**
  - `backend/core/llm.py` L30–34: `DEFAULT_LLM_TIMEOUT_SECONDS = 45.0`, `DEFAULT_LLM_MAX_RETRIES = 2` (3 attempts max, L586), `DEFAULT_LLM_MAX_TOTAL_SECONDS = 90.0` (deadline checked before starting retries at L617, L632; an in-flight 3rd or 2nd attempt can run `45s + 1s`, so a single `generate()` call can take up to **`~91–136s`**).
  - `backend/services/document_extractors.py` L84, L822: `DEFAULT_GEMINI_TIMEOUT_SECONDS = 45.0` (same `~91–136s` worst-case per document).
  - **`monthly_close` Step 1 (`execute_task.py` L637–811):** Loops sequentially over `docs_to_extract` in one DB transaction before committing `save_workflow_checkpoint` (L786). For `5+` slow/retrying documents: `5 × 136s = 680s` (`> 540s`).
  - **`monthly_close` Step 2 (`execute_task.py` L924; `backend/agents/bookkeeping/agent.py` L25):** `BOOKKEEPING_AGENT.max_steps = 10` -> worst case `10 × 136s = 1,360s` (`22.7 min > 540s`).
  - **`gst_return_prep` Step 1 (`backend/workflows/gst_return_prep.py` L164; `backend/agents/tax/agent.py` L21):** `TAX_AGENT.max_steps = 8` -> worst case `8 × 136s = 1,088s` (`18.1 min > 540s`).
- **Corrected Design:**
  1. **Step 1 per-document transactions + `stop_event` check:** Commit each `bookkeeping.extract_document` tool call in its own `_with_tx` block and check `stop_event.is_set()` between documents (`execute_task.py` L723–762). Completed docs are preserved in `PostgresToolIdempotencyStore` (`task-{task_id}-extract-{doc_id}`) and skipped/replayed on resume.
  2. **Cancellation-aware `run_agent()` + per-node timeout:** Check `stop_event.is_set()` between agent steps in `backend/agents/framework/runner.py`, and wrap agent steps in a bounded `asyncio.wait_for` (e.g., `360s`) so a stalled LLM step yields cleanly instead of burning all `max_interruptions`.
  3. **Bounded Step 1 batching:** Cap `docs_to_extract` per pass (or rely on `stop_event` / `--max-runtime-seconds 540` yielding cleanly between docs).
- **Remaining Uncertainty:** A single `run_agent()` turn (`Bookkeeping` or `Tax`) that has not finished within `360s`–`540s` does not checkpoint mid-conversation (`agent_runs` only commits on completion), so its LLM steps would replay on the next run.

### Resolution 3 — Atomic Retry & Lease Semantics
- **Original Concern:** Double-incrementing `interruption_count`, stale-worker mutations, and rollout behavior during Migration 21.
- **Verified Code Behavior:**
  - `claim_next_task()` (`tasks.py` L733) currently increments `attempt_count` unconditionally on both `queued` claims and expired-lease reclaims (`L684–686`).
  - `reconcile_expired_task_leases()` (`tasks.py` L767–860) checks `attempt_count >= max_attempts` (`L782`) with `lease_fencing_token == cur_token` (`L811`).
- **Corrected Design (SQL/Transaction Pseudocode):**
  - **Initial Claim vs. Expired Lease Reclaim (`claim_next_task`):**
    ```sql
    -- Inside BEGIN ... FOR UPDATE SKIP LOCKED:
    UPDATE tasks
    SET status = CASE WHEN status = 'queued' THEN 'planning' ELSE status END,
        attempt_count = CASE WHEN status = 'queued' THEN attempt_count + 1 ELSE attempt_count END,
        interruption_count = CASE WHEN status <> 'queued' THEN interruption_count + 1 ELSE interruption_count END,
        locked_by = :worker_id, locked_at = :ts, lease_expires_at = :ts + :lease_interval,
        lease_fencing_token = lease_fencing_token + 1, updated_at = :ts
    WHERE id = :id AND status = :cur_status AND lease_fencing_token = :cur_token
      AND cancel_requested = FALSE
      AND attempt_count < max_attempts AND interruption_count < max_interruptions;
    ```
    *Note:* On the very first claim of a new task (`status = 'queued'`, `attempt_count = 0`), `attempt_count` becomes `1` and `interruption_count` stays `0`. On a subsequent graceful shutdown release -> `queued` -> reclaim, if we want genuine `attempt_count` not to climb on graceful shutdown, `release_task_lease_on_shutdown()` sets `attempt_count = GREATEST(0, attempt_count - 1)`? **Even cleaner:** do NOT increment `attempt_count` in `claim_next_task()` at all when `attempt_count` is only for failures — **wait:** existing tests expect `attempt_count = 1` while running! So `release_task_lease_on_shutdown()` sets `status = 'queued', attempt_count = GREATEST(0, attempt_count - 1), interruption_count = interruption_count + 1`! That way:
    - Reclaim of a gracefully released task (`status = 'queued'`) restores `attempt_count` back to `1` (net `0` increase in `attempt_count`!) and has `interruption_count = 1` (incremented **once** at shutdown release!).
    - Reclaim of a hard-killed expired lease (`status IN ACTIVE_WORKER_STATUSES`) leaves `attempt_count` unchanged and increments `interruption_count` **once** at reclaim!
    - Genuine transient failure (`BadGatewayError`/`TimeoutError`/`OperationalError`): keeps `attempt_count` as incremented on claim, sets `status = 'queued', next_run_at = :next_at, locked_by = NULL, lease_expires_at = NULL, lease_fencing_token = cur_token + 1` (if `attempt_count < max_attempts`), else `status = 'failed'`.
    - **Why double-increment is impossible:** Graceful release transitions `status` to `'queued'` and bumps `lease_fencing_token` under `WHERE status = :cur_status AND lease_fencing_token = :cur_token`. An expired-lease reclaim only matches `status IN ACTIVE_WORKER_STATUSES`. They are mutually exclusive.
  - **Expired Lease Reconciliation (`reconcile_expired_task_leases`):**
    ```sql
    -- Matches status IN ACTIVE_WORKER_STATUSES AND lease_expires_at <= :ts
    -- AND (cancel_requested = TRUE OR attempt_count >= max_attempts OR interruption_count >= max_interruptions)
    -- Sets status = 'cancelled' (if cancel_requested) else 'failed' ('WORKER_INTERRUPTION_LIMIT_EXCEEDED' or 'WORKER_LEASE_EXPIRED_MAX_ATTEMPTS')
    ```
  - **Rollout Compatibility:** Apply Migration 21 (`interruption_count INTEGER NOT NULL DEFAULT 0`, `max_interruptions INTEGER NOT NULL DEFAULT 5`) first. Old workers ignore the new columns; new workers deployed immediately after read/write them cleanly.

### Resolution 4 — Complete GitHub Actions Environment Inventory
Verified against `validate_worker_startup_settings()` (`__main__.py` L39–51), `validate_production_database_config()` (`connection.py` L162–192), `resolve_supabase_jwks_config()` (`auth/dependencies.py` L127–140), `validate_production_storage_config()` (`supabase_storage.py` L201–226), `validate_llm_startup_settings()` (`core/llm.py` L109–147), `get_email_provider()` (`email_provider.py` L291–308), and `parse_encryption_keyring()` (`crypto.py` L49–81).

*(Assumes `--mode email` scopes `validate_worker_startup_settings()` to skip JWKS, Storage, and LLM checks.)*

#### Email-Only Execution (`--mode email`)
| Variable | Classification | Required? | Purpose |
| :--- | :--- | :--- | :--- |
| `DATABASE_URL` | **GitHub Actions Secret** | Yes | Session pooler / direct Postgres DSN with SSL |
| `RESEND_API_KEY` | **GitHub Actions Secret** | Yes | Resend `/emails` Bearer token |
| `EMAIL_PAYLOAD_ENCRYPTION_KEYS` | **GitHub Actions Secret** | Yes | JSON map `{key_id: b64_32B_key}` matching `relay-api` |
| `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID` | **GitHub Actions Variable** *(or Secret)* | Yes | Active key ID (e.g. `v1`, must exist in keyring) |
| `EMAIL_FROM_ADDRESS` | **GitHub Actions Variable** | Yes | Resend-verified sender address (default `noreply@relay.local` fails Resend) |
| `EMAIL_FROM_NAME` | **Derived / Default** | No | Defaults to `"RELAY"` (`config.py` L150) |
| `EMAIL_PROVIDER` | **GitHub Actions Variable** *(or workflow `env`)* | Yes | `"resend"` |
| `AUTH_MODE` | **Workflow `env`** | Yes | `"prod"` |
| `DB_SCHEMA` | **Workflow `env` / Variable** | Yes | `"relay_prod"` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | **Derived / Default** *(or `2`/`2`)* | No | Pool sizing (`config.py`) |
| `EMAIL_REQUEST_TIMEOUT_SECONDS` | **Derived / Default** | No | Defaults to `10.0` (`config.py` L151) |
| `RESEND_BASE_URL` | **Derived / Default** | No | Defaults to `"https://api.resend.com"` (`config.py` L153) |

#### Tasks-Only Execution (`--mode tasks`)
| Variable | Classification | Required? | Purpose |
| :--- | :--- | :--- | :--- |
| `DATABASE_URL` | **GitHub Actions Secret** | Yes | Session pooler / direct Postgres DSN with SSL |
| `SUPABASE_SECRET_KEY` | **GitHub Actions Secret** | Yes | Required by `validate_production_storage_config()` (`supabase_storage.py` L218) |
| `GEMINI_API_KEY` | **GitHub Actions Secret** | Yes | Required when `LLM_MODE=gemini` (`core/llm.py` L125) |
| `SUPABASE_URL` | **GitHub Actions Variable** | Yes | Required by `resolve_supabase_jwks_config()` & Storage (`dependencies.py` L129, `supabase_storage.py` L214) |
| `STORAGE_BUCKET` | **GitHub Actions Variable** | Yes | Required by `validate_production_storage_config()` (`supabase_storage.py` L222) |
| `LLM_MODE` | **GitHub Actions Variable** | Yes | `"gemini"` (or `"openai"`/`"openrouter"`) |
| `GEMINI_MODEL` | **GitHub Actions Variable** | Yes | Explicit Gemini model ID (`core/llm.py` L127) |
| `AUTH_MODE` | **Workflow `env`** | Yes | `"prod"` |
| `DB_SCHEMA` | **Workflow `env` / Variable** | Yes | `"relay_prod"` |
| `EMAIL_PROVIDER` | **Derived / Default** | No | Defaults to `"disabled"` (`config.py` L148); skipped in `--mode tasks` |
| `SUPABASE_JWKS_URL` | **Derived / Default** | No | Derived from `{SUPABASE_URL}/auth/v1/.well-known/jwks.json` (`dependencies.py` L134) |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | **Derived / Default** *(or `2`/`2`)* | No | Pool sizing (`config.py`) |
