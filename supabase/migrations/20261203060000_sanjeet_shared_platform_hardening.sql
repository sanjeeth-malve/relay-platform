-- Migration 9: Shared platform hardening (worker fencing tokens & own-tx tool idempotency leases)
-- Owner: sanjeet | Scope: CR-011 Phase 5 final audit remediation (HIGH-2, MEDIUM-4)
-- Policy notes:
--   - Forward-only, schema-agnostic unqualified PostgreSQL 11+ DDL executed inside search_path "<DB_SCHEMA>".
--   - Preserves Migrations 1-8 untouched; adds monotonic lease_fencing_token on tasks and
--     reservation_expires_at + active idempotency index on tool_executions.

DO $$
DECLARE
    v_dup_idem BIGINT;
BEGIN
    SELECT COUNT(*)
      INTO v_dup_idem
      FROM (
          SELECT organization_id, tool_name, idempotency_key
            FROM tool_executions
           WHERE idempotency_key IS NOT NULL
             AND status IN ('started', 'succeeded')
           GROUP BY organization_id, tool_name, idempotency_key
          HAVING COUNT(*) > 1
      ) dup_rows;

    IF v_dup_idem > 0 THEN
        RAISE EXCEPTION
            'Migration 9 preflight failed: detected % duplicate active tool_executions idempotency key group(s).',
            v_dup_idem;
    END IF;
END $$;


ALTER TABLE tasks
    ADD COLUMN lease_fencing_token BIGINT NOT NULL DEFAULT 0;

ALTER TABLE tasks
    ADD CONSTRAINT chk_tasks_fencing_nonneg CHECK (lease_fencing_token >= 0);


ALTER TABLE tool_executions
    ADD COLUMN reservation_expires_at TIMESTAMPTZ NULL;

DROP INDEX IF EXISTS uq_tool_executions_org_tool_idem;

CREATE UNIQUE INDEX uq_tool_executions_org_tool_idem_active
    ON tool_executions (organization_id, tool_name, idempotency_key)
    WHERE idempotency_key IS NOT NULL AND status IN ('started', 'succeeded');
