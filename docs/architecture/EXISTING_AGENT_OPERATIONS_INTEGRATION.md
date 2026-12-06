# RELAY — Existing AI Agent & Operations Integration Architecture

**Status:** Architecture Investigation (Read-Only)  
**Baseline Commit:** `86aeca0f5acbf1233b783a2ff3e76a6ae44d2a42` (`origin/main`)  
**Worktree:** `relay-platform-feature-validation` (clean)

---

## 1. Current Architecture Diagram

RELAY already implements a unified, PostgreSQL-backed multi-agent runtime and a durable transactional email outbox sharing a single polling worker process (`backend/workers/__main__.py`).

```mermaid
flowchart TB
    subgraph Client["Frontend (Render Free Static Site)"]
        UI["React + Vite App<br/>SSE Fetch Client (Last-Event-ID)"]
    end

    subgraph API["FastAPI Web Service (Render Free Docker Web Service)"]
        Routes["API Routes<br/>tasks, reviews, invitations, documents"]
        InvAdapter["OutboxInvitationDeliveryAdapter<br/>(backend/integrations/invitation_delivery.py)"]
        Crypto["AES-256-GCM Context Encryption<br/>(backend/services/email/crypto.py)"]
    end

    subgraph DB["Supabase Managed PostgreSQL (schema: relay_prod)"]
        TasksTbl[("tasks, task_events,<br/>workflow_checkpoints")]
        RuntimeTbl[("agent_runs, tool_executions,<br/>review_items, audit_events")]
        InvTbl[("organization_invitations,<br/>invitation_auth_flows")]
        OutboxTbl[("email_outbox")]
    end

    subgraph Worker["Polling Worker Process (python -m backend.workers)"]
        Loop["polling_worker.py<br/>run_worker_loop / run_worker_once"]
        OutboxProc["process_email_outbox_batch<br/>(backend/services/email/delivery.py)"]
        Workflow["execute_task State Machine<br/>(backend/workflows/execute_task.py)"]
        Supervisor["Supervisor Planner<br/>(backend/agents/supervisor/)"]
        Agents["Domain Agents<br/>bookkeeping, tax, email"]
        Verifier["Independent Verifier<br/>(backend/agents/verifier/)"]
        ToolExec["Central Tool Executor<br/>(backend/tools/framework/executor.py)"]
    end

    subgraph External["External Services"]
        Resend["Resend HTTP API<br/>(/emails + Idempotency-Key)"]
        Gemini["LLM Provider<br/>(Gemini / OpenAI / Fake)"]
    end

    UI -->|"HTTPS + Bearer JWT"| Routes
    Routes -->|"Enqueue task"| TasksTbl
    Routes -->|"Create invitation"| InvTbl
    Routes --> InvAdapter
    InvAdapter --> Crypto
    InvAdapter -->|"Same DB Tx"| OutboxTbl

    Loop -->|"1. Reconcile leases & reviews"| DB
    Loop -->|"2. Claim due batch (SKIP LOCKED)"| OutboxTbl
    OutboxProc -->|"Decrypt + Render + Send"| Resend
    OutboxProc -->|"Update status + sync"| InvTbl

    Loop -->|"3. Claim 1 task (SKIP LOCKED)"| TasksTbl
    Loop --> Workflow
    Workflow --> Supervisor
    Workflow --> Agents
    Workflow --> Verifier
    Agents -->|"Tool calls only"| ToolExec
    Agents --> Gemini
    ToolExec -->|"Enforce role, risk, HITL, idempotency"| RuntimeTbl
    ToolExec -->|"email.* tools"| OutboxTbl
```

---

## 2. Existing Agent Lifecycle

RELAY enforces strict separation between **AI reasoning**, **deterministic execution**, and **human approval**:

1. **Discovery & Registration:**
   - `AgentSpec` ([backend/agents/framework/models.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/agents/framework/models.py)) defines `name`, `domain`, `system_prompt`, `allowed_tool_names`, `input_schema`, `max_steps`, `max_retries`, and `default_fake_planner`.
   - [backend/agents/framework/registry.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/agents/framework/registry.py) auto-discovers `AGENT` exports across `backend/agents/<domain>/agent.py`: `supervisor`, `bookkeeping`, `tax`, `email`, and `verifier`.
   - No `langgraph` package is installed; orchestration uses a custom PostgreSQL-checkpointed async state machine in [backend/workflows/execute_task.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/workflows/execute_task.py).

2. **Planning (`Supervisor`):**
   - [backend/agents/supervisor/planner.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/agents/supervisor/planner.py) (`build_execution_plan`) deterministically maps `SupportedTaskType` (`monthly_close`, `gst_return_prep`) to ordered `SupervisorStep`s. Unsupported task types fail closed.

3. **Execution (`run_agent` + `AgentToolAdapter`):**
   - [backend/agents/framework/runner.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/agents/framework/runner.py) creates an `agent_runs` record, wraps untrusted inputs in randomized boundary tags, and loops up to `max_steps`.
   - Every tool call goes exclusively through `AgentToolAdapter.invoke()` -> `execute_tool()` ([backend/tools/framework/executor.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/tools/framework/executor.py)).
   - `execute_tool()` verifies `ExecutionContext` (`organization_id`, `actor_user_id`, `role`, `allowed_tools`), rejects forged identity/approval arguments, enforces `ToolRisk` (`read | write | consequential` with `verify_and_consume_review_approval` for `consequential` tools), deduplicates via `PostgresToolIdempotencyStore`, and persists `tool_executions` + `audit_events`.

4. **HITL & Independent Verification:**
   - Judgment calls or consequential actions pause the workflow (`TaskStatus.waiting_approval` / `waiting_input`) and create `review_items` ([backend/db/runtime/reviews.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/db/runtime/reviews.py)).
   - [backend/agents/verifier/verifier.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/agents/verifier/verifier.py) (`verify_task_execution`) performs independent read-only DB invariant checks before a task can reach `completed`.

---

## 3. Existing Worker Lifecycle

Implemented in [backend/workers/__main__.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/workers/__main__.py) and [backend/workers/polling_worker.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/workers/polling_worker.py):

```mermaid
flowchart TD
    Start["python -m backend.workers [--once] [--organization-id UUID]"] --> Validate["validate_worker_startup_settings()<br/>DB SSL/schema, JWKS, Storage, LLM"]
    Validate -->|Invalid| Exit1["Log redacted error & exit(1)"]
    Validate -->|Valid| Init["Create asyncpg/SQLAlchemy pool & clients"]
    Init --> Mode{{"--once?"}}

    Mode -->|Yes| Once["run_worker_once()"]
    Mode -->|No| Loop["run_worker_loop() (poll=3s, maint=30s)"]

    Once --> Maint["1. Maintenance (if run_maintenance=True):<br/>expire_overdue_reviews,<br/>reconcile_expired_task_leases,<br/>reconcile_expired_email_outbox_leases"]
    Maint --> Email["2. process_email_outbox_batch(batch_size=10)<br/>if EMAIL_PROVIDER != 'disabled'"]
    Email --> Claim["3. claim_next_task() via FOR UPDATE SKIP LOCKED<br/>(lease=120s, heartbeat=15s)"]
    Claim -->|None| Done["Dispose DB engine & exit(0)"]
    Claim -->|Task claimed| Exec["execute_task() with workflow_checkpoints"]
    Exec --> Done
```

- **Important:** `backend/Dockerfile` (`CMD exec uvicorn backend.main:app ...`) runs **only** the API web server. The worker is a separate CLI process (`python -m backend.workers`).

---

## 4. Email Outbox Lifecycle

Implemented across [backend/api/routes/invitations.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/api/routes/invitations.py), [backend/integrations/invitation_delivery.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/integrations/invitation_delivery.py), [backend/services/email/crypto.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/services/email/crypto.py), [backend/services/email/delivery.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/services/email/delivery.py), and [backend/integrations/email_provider.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/integrations/email_provider.py):

```mermaid
stateDiagram-v2
    [*] --> pending : "enqueue_email_outbox() in API tx\n(AES-256-GCM encrypted_context)"
    pending --> processing : "claim_next_email_outbox_batch()\n(SKIP LOCKED + fencing_token)"
    retry_scheduled --> processing : "next_attempt_at <= now()"
    processing --> retry_scheduled : "Expired lease reconciled\nor transient error (429/5xx)"
    processing --> sent : "Resend 200/201 + id\n(clears encrypted_context)"
    processing --> dead_letter : "4xx permanent error / decrypt fail /\nmax_attempts (5) exhausted"
    processing --> uncertain : "Timeout / 504 / ambiguous 2xx\n(halts auto-retry; retains context)"
    uncertain --> sent : "Manual/Reviewer resolution"
    uncertain --> dead_letter : "Manual/Reviewer resolution"
    dead_letter --> pending : "Reviewer retry_failed_email"
```

- **Transactional Safety:** `OutboxInvitationDeliveryAdapter` writes to `email_outbox` inside the same DB transaction as `create_reviewer_invitation()` / `resend_reviewer_invitation()`. On resend, prior non-terminal outbox rows for that invitation are cancelled first.
- **Idempotency:** Each row has a unique `(organization_id, idempotency_key)` and a `provider_idempotency_key` sent to Resend as the `Idempotency-Key` header (24h Resend deduplication window).
- **Zero-Secret Terminal State:** DB constraint `chk_email_outbox_terminal_no_secret` enforces `encrypted_context IS NULL` for `sent`, `dead_letter`, and `cancelled` rows.

---

## 5. Recommended Integration Design

### Evaluation of Alternatives
- **Option A (Supervisor schedules email-delivery tasks in `tasks`):** Unnecessary overhead. Wrapping every email in a `tasks` row + `workflow_checkpoints` + LLM planner adds latency, DB bloat, and couples transactional notifications to task-queue scheduling.
- **Option B (Worker processes `email_outbox` directly; existing `email` agent + `Supervisor` monitor/coordinate):** **Best fit and already built.** Deterministic services handle enqueueing and Resend HTTP delivery, while the existing `email` agent ([backend/agents/email/agent.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/agents/email/agent.py)) and `email.*` tools ([backend/tools/email/tools.py](file:///C:/Users/sanje/Documents/GitHub/relay-platform-feature-validation/backend/tools/email/tools.py)) handle agentic status inspection, operational notifications, and recovery of `dead_letter`/`uncertain` items under Tool Executor RBAC.
- **Option C (Agent invokes an email-sending tool directly over HTTP):** Unsafe. Direct HTTP inside an agent tool violates the transactional outbox pattern and risks duplicate sends on retry or lost emails on rollback.

### Recommendation: Option B (Zero New Agent Types)
Keep **deterministic outbox enqueueing + worker batch draining** as the sole path that talks to Resend, and reuse the **existing `email` agent + `email.*` tools** (and `Supervisor`/`review_items` where human escalation is needed) for operational coordination:
- **Transactional emails (Reviewer invitations, passwordless/auth flows):** Enqueued atomically via `OutboxInvitationDeliveryAdapter` -> drained by `process_email_outbox_batch()` in `polling_worker.py` (zero LLM calls).
- **Agent-initiated notifications & recovery:** Domain workflows or operational tasks invoke `email.enqueue_transactional_email`, `email.get_email_delivery_status`, `email.retry_failed_email` (Reviewer-only), and `email.resolve_uncertain_email` (Reviewer-only) through the central Tool Executor.

---

## 6. Components to Reuse As-Is
- `backend/agents/email/agent.py`, `prompts.py`, `fake_planner.py` (`AGENT` auto-discovered).
- `backend/tools/email/tools.py` (all 6 `email.*` `ToolSpec`s and `EMAIL_ALLOWED_TOOL_NAMES`).
- `backend/services/email/delivery.py`, `crypto.py`, `templates.py`.
- `backend/integrations/email_provider.py` (`ResendEmailProvider`, `get_email_provider`) and `invitation_delivery.py`.
- `backend/db/email_outbox.py` and `backend/workers/polling_worker.py` (`run_worker_once`, `run_worker_loop`).
- `backend/tools/framework/executor.py` and `backend/agents/framework/runner.py`.

---

## 7. Components Requiring Changes (Future Operational Extensions)

| Future Capability | Reuse | Minimal Required Change |
| :--- | :--- | :--- |
| **Reviewer invitation delivery** | Everything | **None in code** — only configure Render env vars (`EMAIL_PROVIDER`, `RESEND_API_KEY`, `EMAIL_FROM_ADDRESS`, `EMAIL_PAYLOAD_ENCRYPTION_*`) and run the worker (`--once` or scheduled). |
| **Document & Accounting jobs** | `monthly_close`, `gst_return_prep`, `execute_task.py` | Already supported via `POST /api/v1/tasks` + worker `claim_next_task()`. |
| **Scheduled operational checks / Notifications / Escalation** | `email` agent, `email.*` tools, `review_items` | Add an operational `TaskType` (or deterministic maintenance hook in `polling_worker.py`) + a `Supervisor` plan route if Supervisor-triggered; add a new template in `templates.py` if needed. |
| **Failed-task / Dead-letter email recovery** | `email.retry_failed_email`, `email.resolve_uncertain_email`, `review_items` | Surface `email_outbox` `dead_letter`/`uncertain` alerts in the Reviewer UI or an escalation notification via `email.enqueue_transactional_email`. |

---

## 8. Zero-Cost Execution Options & Cost Separation

### Cost Breakdown
- **Compute / Hosting:** Render Free Static Site (`relay`) + Render Free Web Service (`relay-api`, 750 free instance hrs/mo, spins down after 15 min inactivity) = **$0/mo**. Render Background Workers have **no free tier** (minimum **$7/mo**).
- **Database / Auth / Storage:** Supabase Free Tier (`relay_prod`) = **$0/mo** (subject to free-tier quotas and inactivity pause if unused).
- **Email Provider:** Resend Free Tier = **$0/mo** (within free monthly/daily send limits).
- **AI Model / API:** Gemini API token usage. **Deterministic `email_outbox` draining consumes $0 in AI tokens.**

### Zero-Monthly-Hosting Worker Options
1. **On-demand local `--once` execution (`$0/mo`):** Run `python -m backend.workers --once --organization-id <UUID>` manually for controlled tests or small operational batches.
2. **GitHub Actions scheduled `--once` cron (`$0/mo` within free Actions minutes):** Scheduled workflow (`schedule: cron`) running `python -m backend.workers --once`. Note: GitHub Actions cron has ~5–15+ min minimum cadence/jitter and cold-start latency (~15–30s), so it is **not** real-time.
3. **Self-hosted / existing always-on machine (`$0/mo`):** Run `python -m backend.workers` on user-owned hardware pointing to `relay_prod` + Resend.
4. *(Caveat on Render Free Web Service)*: Render Free Web Services sleep on inactivity and cannot guarantee continuous background execution.

---

## 9. Security & Reliability Considerations

| Finding | Severity | Mitigation / Current State |
| :--- | :--- | :--- |
| **No continuously running worker in prod** | **HIGH** | Invitations remain `queued` until a worker runs (`--once`, cron, or paid worker). |
| **Missing email & encryption env vars on `relay-api`** | **BLOCKER** *(for live invitations)* | `EMAIL_PAYLOAD_ENCRYPTION_KEYS` missing causes `create_invitation_route` to fail `encrypt_email_context` and roll back. Must set identical keys on `relay-api` and worker. |
| **Duplicate execution / concurrent claiming** | **LOW** | Mitigated by `FOR UPDATE SKIP LOCKED`, `lease_fencing_token` checks on every state transition, `(organization_id, idempotency_key)` uniqueness, and Resend `Idempotency-Key` (24h). |
| **Worker crashes & expired leases** | **LOW** | Mitigated by `reconcile_expired_email_outbox_leases` / `reconcile_expired_task_leases` + `workflow_checkpoints`. |
| **Uncertain HTTP outcomes (timeout / 504)** | **MEDIUM** | Halts auto-retry (`status='uncertain'`) and preserves `encrypted_context` so Reviewer must inspect Resend before retrying/resolving, avoiding blind duplicate sends. |
| **Tenant isolation & RBAC** | **LOW** | `--organization-id` scopes worker loops; `email.*` tools verify `ExecutionContext` + `organization_memberships`; `retry_failed_email` / `resolve_uncertain_email` are `Role.reviewer`-only. |
| **Secrets exposure** | **LOW** | `redact_secrets` strips `RESEND_API_KEY`, `DATABASE_URL`, and `EMAIL_PAYLOAD_ENCRYPTION_KEYS`; `encrypted_context` is wiped on terminal states. |
| **Observability** | **MEDIUM** | Without a persistent worker, operational visibility relies on `relay_prod.email_outbox` queries and `relay-api` HTTP logs; cron/one-shot runs should retain stdout logs. |

---

## 10. Proposed Implementation Sequence

1. **Smallest Next Step (Zero-Code):** Configure `EMAIL_PROVIDER=resend`, `RESEND_API_KEY`, `EMAIL_FROM_ADDRESS`, `EMAIL_PAYLOAD_ENCRYPTION_KEY_ID`, and `EMAIL_PAYLOAD_ENCRYPTION_KEYS` on `relay-api` (Render), create 1 test invitation, and drain it with `python -m backend.workers --once --organization-id b1374282-bc9a-46e0-a223-b8950a889a26`.
2. **Zero-Cost Automation (No App Code Changes):** Add a scheduled GitHub Actions workflow (or local daemon) running `python -m backend.workers --once` if asynchronous delivery within cron cadence is acceptable.
3. **Future Operational Extensions (Code Changes Later):** Only when needed, extend `TaskType` / `Supervisor` plans to orchestrate scheduled operational checks and escalations using the already-registered `email` agent and `email.*` tools.
