-- Migration 21: Worker interruption accounting for bounded graceful shutdown & lease reclaims
-- Owner: sanjeet | Scope: Worker Reliability Hardening
-- Dependencies:
--   - Requires Migration 8 (tasks) and Migration 9 (lease_fencing_token).
-- Policy notes:
--   - Forward-only, schema-agnostic unqualified PostgreSQL 11+ DDL executed inside search_path.
--   - Separates infrastructure interruptions (`interruption_count` / `max_interruptions`) from
--     genuine failure retries (`attempt_count` / `max_attempts`) so shutdowns and lease reclaims
--     do not exhaust genuine failure budgets.

ALTER TABLE tasks
    ADD COLUMN interruption_count INTEGER NOT NULL DEFAULT 0;

ALTER TABLE tasks
    ADD COLUMN max_interruptions INTEGER NOT NULL DEFAULT 5;

ALTER TABLE tasks
    ADD CONSTRAINT chk_tasks_interruption_bounds
    CHECK (interruption_count >= 0 AND max_interruptions >= 1);
