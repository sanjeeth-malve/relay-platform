# RELAY — Combined Polling Worker GitHub Actions Execution Plan

**Status:** Technical Design Plan (Read-Only Investigation)  
**Target Repository:** `relay-platform` (inspected against clean `origin/main` at `86aeca0f5acbf1233b783a2ff3e76a6ae44d2a42`)  
**Constraint:** Zero additional monthly hosting cost (no paid Render Background Worker)

---

## 1. Executive Summary

The existing RELAY polling worker (`python -m backend.workers --once`) **already executes both** the deterministic email outbox processor (`process_email_outbox_batch`) and the AI task workflow runner (`claim_next_task` -> `execute_task`) in a single invocation. No new worker, agent, or application code is required.

Running `python -m backend.workers --once` on a **15-minute GitHub Actions schedule** (with `concurrency: cancel-in-progress: false`, `timeout-minutes: 10`, and no hardcoded `--organization-id`) provides a safe, multi-tenant, zero-monthly-cost execution path while preserving all PostgreSQL leases, fencing tokens, checkpoints, and Resend idempotency guarantees.

---

## 2. Findings from Codebase Inspection

### 2.1 Does `--once` process both email outbox and AI tasks?
**Yes.** In [backend/workers/__main__.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/workers/__main__.py#L135-L199), `--once` invokes `run_worker_once()` ([backend/workers/polling_worker.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/workers/polling_worker.py#L125-L193)), which executes three phases sequentially:
1. **Maintenance (`run_maintenance=True`):** `expire_overdue_reviews()`, `reconcile_expired_task_leases()`, and (when `EMAIL_PROVIDER != "disabled"`) `reconcile_expired_email_outbox_leases()`.
2. **Email Outbox:** `process_email_outbox_batch()` ([backend/services/email/delivery.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/services/email/delivery.py#L363-L457)) when `EMAIL_PROVIDER != "disabled"`.
3. **AI Task Queue:** `claim_next_task()` ([backend/db/runtime/tasks.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/db/runtime/tasks.py)) -> `execute_task()` ([backend/workflows/execute_task.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/workflows/execute_task.py)) with a 15s lease heartbeat loop.

### 2.2 One item, one batch, or full queue drain?
**One bounded batch of emails + at most one AI task — it does NOT drain queues until empty:**
- **Email outbox:** Claims and processes **at most 10** due rows per `--once` run (`email_batch_size: int = 10` default in `run_worker_once()`, not exposed as a CLI flag).
- **AI tasks:** `claim_next_task()` claims and runs **at most 1** runnable task per `--once` run.
- **Implication:** Maximum throughput on a 15-minute cron is **10 emails + 1 AI task per 15 minutes** (manual `workflow_dispatch` can trigger immediate runs when needed).

### 2.3 Batch sizes, timeouts, leases, and retry limits

| Dimension | Email Outbox (`email_outbox`) | AI Tasks (`tasks`) | Source |
| :--- | :--- | :--- | :--- |
| **Claim limit per `--once`** | `10` rows | `1` task | `polling_worker.py`, `email_outbox.py`, `tasks.py` |
| **Lease duration** | `120.0s` (`WorkerConfig.lease_seconds`) | `120.0s` + `15.0s` heartbeat | `polling_worker.py` (`WorkerConfig`) |
| **HTTP / Provider timeout** | `EMAIL_REQUEST_TIMEOUT_SECONDS` (default `10.0s`, max `60.0s`) | LLM client timeout (`config.py`) | `config.py`, `email_provider.py` |
| **Outer job timeout** | None in Python; bounded by GitHub Actions `timeout-minutes` | None in Python; bounded by GitHub Actions `timeout-minutes` | `polling_worker.py` |
| **Max attempts** | `5` (DB default) | `3` (DB default) | Migrations / `email_outbox.py` / `tasks.py` |
| **Retry backoff** | `5.0s`–`900.0s` exponential + equal jitter | `1.0s`–`60.0s` exponential | `delivery.py`, `polling_worker.py` |
| **Terminal / Halt states** | `sent`, `dead_letter`, `uncertain` (halts auto-retry) | `completed`, `failed`, `cancelled`, `waiting_approval`, `waiting_input` | `delivery.py`, `polling_worker.py` |

### 2.4 What happens if GitHub Actions terminates a run mid-flight?
- **Graceful `SIGTERM`:** `__main__.py` sets `stop_event`, stopping `process_email_outbox_batch` between items and disposing the DB pool cleanly.
- **Hard `SIGKILL` (timeout or forced cancellation):**
  - **Email outbox row in `processing`:** Its `120s` lease expires; the next run's `reconcile_expired_email_outbox_leases()` moves it back to `retry_scheduled` (if `attempt_count < max_attempts`) or `dead_letter`. If `SIGKILL` occurred *after* Resend accepted the HTTP POST but *before* `mark_email_outbox_sent` committed, the retry reuses `provider_idempotency_key` (`Idempotency-Key` header), which Resend deduplicates for **24 hours**.
  - **AI task in `running`/`planning`/`verifying`:** Its `120s` lease expires; the next run's `claim_next_task()` reclaims it (if `attempt_count < max_attempts` and not cancelled) and `execute_task()` resumes from the latest committed `workflow_checkpoints` row without duplicating committed side effects.

### 2.5 Organization filtering: optional or required?
**Optional (`--organization-id` omitted = safe global multi-tenant processing).**
- `claim_next_email_outbox_batch()`, `reconcile_expired_email_outbox_leases()`, `claim_next_task()`, `reconcile_expired_task_leases()`, and `expire_overdue_reviews()` all accept `organization_id: UUID | None = None`.
- When `None`, each claimed row's `organization_id` is propagated into `process_email_outbox_batch()`, `execute_task()`, `ExecutionContext`, and `verify_runtime_org_and_actor()`.
- **Verified by tests:** `tests/test_worker_org_scope.py`, `tests/test_postgres_phase4_email_delivery.py`, `tests/test_postgres_shared_platform_integration.py`, `tests/test_shared_platform_runtime.py`.

### 2.6 Required Python dependencies & environment variables
- **Runtime:** Python `3.11`, installed via `pip install -c requirements-prod.txt -e .` (matching `.github/workflows/ci.yml` without `[dev]`).
- **Required Env Vars / Secrets (`AUTH_MODE=prod` validated by `validate_worker_startup_settings`):**
  - **Database:** `DATABASE_URL` (Session Pooler port `5432` or direct Postgres with SSL `require`/`verify-ca`/`verify-full`), `DB_SCHEMA=relay_prod`, `DB_POOL_SIZE=2`, `DB_MAX_OVERFLOW=2`.
  - **Auth & Storage (checked at worker startup in `AUTH_MODE=prod`):** `AUTH_MODE=prod`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `STORAGE_BUCKET`.
  - **LLM (AI tasks):** `LLM_MODE` (e.g. `gemini`), `GEMINI_API_KEY`, `GEMINI_MODEL`.
  - **Email & Encryption:** `EMAIL_PROVIDER=resend`, `RESEND_API_KEY`, `EMAIL_FROM_ADDRESS`, `EMAIL_FROM_NAME`, `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID`, `EMAIL_PAYLOAD_ENCRYPTION_KEYS` (must match `relay-api`).

### 2.7 Safety of 15-minute schedule against duplicates/overlap
**Safe**, enforced at two layers:
1. **GitHub Actions `concurrency` (`cancel-in-progress: false`):** Prevents overlapping workflow runs while letting an active run finish cleanly rather than killing it mid-task.
2. **PostgreSQL `FOR UPDATE SKIP LOCKED` + `lease_fencing_token` + Resend `Idempotency-Key`:** Even if a manual run and scheduled run overlapped, DB locks and fencing tokens prevent double-claiming or stale writes.

### 2.8 Long-running task risk in a bounded GitHub Actions job
- **Email batches (<= 10 emails)** and **typical single-document `monthly_close` / `gst_return_prep` tasks** fit comfortably within `timeout-minutes: 10`.
- **Uncertainty / Risk:** Large multi-document `monthly_close` jobs or slow LLM/extraction retries could exceed `10` minutes. While `workflow_checkpoints` allows resumption on the next run, if any single uncheckpointed node inside `execute_task()` consistently exceeds `timeout-minutes`, it will time out repeatedly until `max_attempts` (`3`) is exhausted and the task is marked `failed`.
- **GitHub Actions Cron Caveat:** GitHub Actions `schedule` triggers are best-effort (typically 5–15+ minutes of dispatch jitter under load and may be paused on inactive repositories after 60 days).

---

## 3. Recommended GitHub Actions Workflow (Design Only — Not Created)

Target path when authorized: `.github/workflows/combined-worker.yml`

```yaml
name: RELAY Combined Worker

on:
  schedule:
    - cron: "*/15 * * * *"
  workflow_dispatch:

permissions:
  contents: read

concurrency:
  group: relay-combined-worker-prod
  cancel-in-progress: false

jobs:
  run-worker:
    name: Combined Email & Task Worker (--once)
    runs-on: ubuntu-latest
    timeout-minutes: 10
    env:
      AUTH_MODE: prod
      DB_SCHEMA: relay_prod
      DB_POOL_SIZE: "2"
      DB_MAX_OVERFLOW: "2"
      EMAIL_PROVIDER: resend
      EMAIL_FROM_NAME: RELAY
      EMAIL_PAYLOAD_ENCRYPTION_KEY_ID: ${{ secrets.EMAIL_PAYLOAD_ENCRYPTION_KEY_ID }}
      LLM_MODE: ${{ vars.LLM_MODE || 'gemini' }}
      GEMINI_MODEL: ${{ vars.GEMINI_MODEL }}
      STORAGE_BUCKET: ${{ vars.STORAGE_BUCKET }}
      EMAIL_FROM_ADDRESS: ${{ vars.EMAIL_FROM_ADDRESS }}
      SUPABASE_URL: ${{ vars.SUPABASE_URL }}
    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Set up Python 3.11
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"
          cache: "pip"
          cache-dependency-path: requirements-prod.txt

      - name: Install production dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -c requirements-prod.txt -e .

      - name: Run combined worker once (all organizations)
        env:
          DATABASE_URL: ${{ secrets.DATABASE_URL }}
          SUPABASE_SECRET_KEY: ${{ secrets.SUPABASE_SECRET_KEY }}
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
          RESEND_API_KEY: ${{ secrets.RESEND_API_KEY }}
          EMAIL_PAYLOAD_ENCRYPTION_KEYS: ${{ secrets.EMAIL_PAYLOAD_ENCRYPTION_KEYS }}
        run: python -m backend.workers --once
```

### Minimum Required GitHub Actions Secrets (5)
1. `DATABASE_URL`
2. `SUPABASE_SECRET_KEY`
3. `GEMINI_API_KEY`
4. `RESEND_API_KEY`
5. `EMAIL_PAYLOAD_ENCRYPTION_KEYS` (plus `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID` as secret or repository variable, matching `relay-api`)

Non-secret configuration (`SUPABASE_URL`, `STORAGE_BUCKET`, `LLM_MODE`, `GEMINI_MODEL`, `EMAIL_FROM_ADDRESS`) can live in GitHub Actions **Variables** (`vars.*`).

---

## 4. Long-Running AI Task Safety Analysis (Line-Referenced)

### 4.1 Can any single workflow node run longer than 10 minutes?
**Yes, in worst-case multi-document or retry-heavy runs.**
- **Step 1 (`monthly_close` Intake & Document Extraction):** `backend/workflows/execute_task.py` L637–811 loops sequentially over `docs_to_extract` and only commits `save_workflow_checkpoint` at L786 after all documents finish. Each Gemini extraction (`backend/services/document_extractors.py` L84, L822) has `DEFAULT_GEMINI_TIMEOUT_SECONDS = 45.0` with retries (`max_retries = 2`, ~135s+backoff per document). Five or more slow/retrying documents in one task can exceed 10 minutes (`600s`).
- **Step 2 (`monthly_close` Bookkeeping Agent):** `execute_task.py` L924 runs `run_agent(BOOKKEEPING_AGENT, ...)` with `max_steps = 10`, `max_retries = 2` (`backend/agents/bookkeeping/agent.py` L25–26). `gst_return_prep` (`backend/workflows/gst_return_prep.py` L164) runs `TAX_AGENT` with `max_steps = 8`, `max_retries = 2` (`backend/agents/tax/agent.py` L21–22). Neither `run_worker_once()` nor `execute_task()` enforces an overall per-node or per-task `asyncio.wait_for` wall-clock cap.

### 4.2 Are external LLM/API calls bounded by explicit timeouts?
**Yes.**
- **LLM generation (`backend/core/llm.py`):** `DEFAULT_LLM_TIMEOUT_SECONDS = 45.0` (`DEFAULT_AGENT_GEMINI_TIMEOUT_SECONDS = 45.0`, L30, L38), `DEFAULT_LLM_MAX_RETRIES = 2` (L31, L39; 3 attempts max at L586). Enforced via SDK `HttpOptions(timeout=timeout_ms)` (L460–464, L1695) and `asyncio.wait_for(..., timeout=timeout_seconds + 1.0)` (L593–595).
- **Document extraction (`backend/services/document_extractors.py`):** `DEFAULT_GEMINI_TIMEOUT_SECONDS = 45.0` (L84, L822) via `build_gemini_http_options` (L918).
- **Resend email API (`backend/core/config.py` L151; `backend/integrations/email_provider.py` L183, L195):** `EMAIL_REQUEST_TIMEOUT_SECONDS = 10.0` (max `60.0s`).

### 4.3 If a process receives `SIGTERM`, does the active task stop safely and preserve its checkpoint?
**Partially — committed checkpoints are preserved, but `SIGTERM` does NOT abort an active `execute_task()`:**
- `backend/workers/__main__.py` L90–96 registers `SIGINT`/`SIGTERM` handlers that set `stop_event`.
- `polling_worker.py` L161–175 passes `stop_event` to `process_email_outbox_batch()` (which stops between emails at `delivery.py` L426), **but `stop_event` is not passed to `execute_task()` or checked in `_heartbeat_loop()`** (`polling_worker.py` L263–312).
- On `SIGTERM`, `execute_task()` keeps running until completion or GitHub Actions' `SIGKILL` escalation. Previously committed `workflow_checkpoints` (`execute_task.py` L585, L786, L1174, L1260, L1735, L1852, L1914; `gst_return_prep.py` L194, L319, L789, L836, L893) remain safely persisted in Postgres.

### 4.4 Can a task resume without repeating consequential operations?
**Yes, across committed node boundaries.**
- `execute_task.py` L448, L480 loads `get_latest_workflow_checkpoint()` and skips completed steps via `if last_step < N:` guards (`L492`, `L649`, `L826`, `L1394`).
- Consequential operations (`create_or_get_review_item` at L1034/L1102/L1410/L1654, `close_financial_period` at L1642, `record_simulated_action` at L1880, and `PostgresToolIdempotencyStore` in `backend/tools/framework/executor.py`) are idempotent or gated behind committed checkpoints.

### 4.5 Can an interrupted task exhaust its 3 attempts merely because GitHub Actions terminated it?
**Yes — confirmed.**
- `claim_next_task()` (`backend/db/runtime/tasks.py` L684–734) increments `attempt_count = candidate["attempt_count"] + 1` (L733) on **every** claim, including reclaiming an expired active lease (`lease_expires_at <= ts`), and filters `attempt_count < max_attempts` (`max_attempts = 3`, L693).
- `reconcile_expired_task_leases()` (`tasks.py` L774–783) marks expired active tasks with `attempt_count >= max_attempts` as `failed`.
- Thus, 3 mid-flight GitHub Actions terminations on a single slow task will exhaust `max_attempts` and mark it `failed`.

### 4.6 Safest GitHub Actions timeout
- **`timeout-minutes: 10`** for a 15-minute (`*/15 * * * *`) combined schedule: keeps runs inside the 15-minute window and leaves room for the `120s` lease to expire before the next run if killed.

### 4.7 Combined job vs. separate scheduled jobs
- **Current zero-code-change behavior:** Keeping them in one `python -m backend.workers --once` job is safe for email delivery because `process_email_outbox_batch()` executes **before** `claim_next_task()` (`polling_worker.py` L161 vs L177). However, a long-running AI task (up to 10 min) can delay the *next* 15-minute run under `concurrency: cancel-in-progress: false`.
- **Note on separation without code changes:** `EMAIL_PROVIDER=disabled` already skips email processing (`polling_worker.py` L143), **but** `claim_next_task()` (L179–190) has no CLI flag to skip AI tasks.

### 4.8 Smallest Safe Solution (Preserving Architecture & `$0/mo` Hosting)
1. **Immediate (`$0` code changes):** Use the single `python -m backend.workers --once` workflow above (`timeout-minutes: 10`, `concurrency: cancel-in-progress: false`). Email delivery runs first every 15 minutes and typical tasks complete within 10 minutes.
2. **Smallest future code hardening (when authorized):**
   - Wire `stop_event` into `run_worker_once()` / `_heartbeat_loop()` so `SIGTERM` cleanly cancels `exec_task_coro` and releases the lease before `SIGKILL`.
   - Add `--email-only` / `--tasks-only` CLI flags to `backend/workers/__main__.py` so fast email delivery (`timeout-minutes: 3`) and longer AI tasks (`timeout-minutes: 20`) can run on separate GitHub Actions schedules with independent concurrency groups while reusing `run_worker_once()`.

