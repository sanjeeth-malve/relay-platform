-- Migration 10: Phase 6 canonical HITL review lifecycle, proposal versioning, information requests & extraction provenance
-- Owner: sanjeet | Scope: CR-011 shared runtime extensions + Bookkeeping Phase 6 HITL (Migrations 1-9 preserved intact)
-- Policy notes:
--   - Forward-only, schema-agnostic unqualified PostgreSQL 11+ DDL executed inside search_path "<DB_SCHEMA>".
--   - UUID PKs are Python-supplied (uuid4); repository code manages updated_at explicitly.
--   - Composite (id, organization_id) foreign keys with ON DELETE RESTRICT preserve strict tenant isolation.
--   - Separate single-column ALTER TABLE ADD COLUMN statements guarantee clean execution in both PostgreSQL and SQLite harnesses.

DO $$
DECLARE
    v_invalid_status BIGINT;
    v_dup_active BIGINT;
    v_bad_consumed BIGINT;
BEGIN
    SELECT COUNT(*)
      INTO v_invalid_status
      FROM review_items
     WHERE status NOT IN (
         'pending',
         'claimed',
         'approved',
         'rejected',
         'modified',
         'changes_requested',
         'information_requested',
         'expired',
         'cancelled',
         'superseded',
         'invalidated',
         'consumed'
     );

    IF v_invalid_status > 0 THEN
        RAISE EXCEPTION
            'Migration 10 preflight failed: found % review_items row(s) with unsupported status.',
            v_invalid_status;
    END IF;

    SELECT COUNT(*)
      INTO v_dup_active
      FROM (
          SELECT organization_id, action_type, entity_type, entity_id
            FROM review_items
           WHERE status IN ('pending', 'claimed', 'changes_requested', 'information_requested')
           GROUP BY organization_id, action_type, entity_type, entity_id
          HAVING COUNT(*) > 1
      ) dup_active;

    IF v_dup_active > 0 THEN
        RAISE EXCEPTION
            'Migration 10 preflight failed: detected % duplicate open review_items group(s).',
            v_dup_active;
    END IF;

    SELECT COUNT(*)
      INTO v_bad_consumed
      FROM review_items
     WHERE status = 'consumed'
       AND (consumed_at IS NULL OR consumed_by_execution_id IS NULL);

    IF v_bad_consumed > 0 THEN
        RAISE EXCEPTION
            'Migration 10 preflight failed: found % consumed review_items row(s) missing consumption provenance.',
            v_bad_consumed;
    END IF;
END $$;


ALTER TABLE review_items
    ADD COLUMN review_category TEXT NOT NULL DEFAULT 'general_bookkeeping';

ALTER TABLE review_items
    ADD COLUMN risk_level TEXT NOT NULL DEFAULT 'consequential';

ALTER TABLE review_items
    ADD COLUMN required_permission TEXT NOT NULL DEFAULT 'reviewer';

ALTER TABLE review_items
    ADD COLUMN title TEXT NULL;

ALTER TABLE review_items
    ADD COLUMN explanation TEXT NULL;

ALTER TABLE review_items
    ADD COLUMN source_tool_execution_id UUID NULL;

ALTER TABLE review_items
    ADD COLUMN predecessor_review_id UUID NULL;

ALTER TABLE review_items
    ADD COLUMN related_document_ids JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE review_items
    ADD COLUMN evidence_refs JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE review_items
    ADD COLUMN claimed_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT;

ALTER TABLE review_items
    ADD COLUMN claimed_at TIMESTAMPTZ NULL;

ALTER TABLE review_items
    ADD COLUMN claim_expires_at TIMESTAMPTZ NULL;

ALTER TABLE review_items
    ADD COLUMN resolved_at TIMESTAMPTZ NULL;


ALTER TABLE review_items
    DROP CONSTRAINT chk_review_items_status;

ALTER TABLE review_items
    ADD CONSTRAINT chk_review_items_status CHECK (
        status IN (
            'pending',
            'claimed',
            'approved',
            'rejected',
            'modified',
            'changes_requested',
            'information_requested',
            'expired',
            'cancelled',
            'superseded',
            'invalidated',
            'consumed'
        )
    );

ALTER TABLE review_items
    ADD CONSTRAINT chk_review_items_category CHECK (
        review_category IN (
            'invoice_approval',
            'expense_approval',
            'journal_posting_approval',
            'bank_reconciliation_approval',
            'extraction_correction',
            'missing_information',
            'validation_exception',
            'duplicate_resolution',
            'monthly_close_exception',
            'accounting_adjustment',
            'general_bookkeeping'
        )
    );

ALTER TABLE review_items
    ADD CONSTRAINT chk_review_items_risk CHECK (
        risk_level IN ('low', 'medium', 'high', 'consequential')
    );

ALTER TABLE review_items
    ADD CONSTRAINT chk_review_items_perm CHECK (
        required_permission IN ('reviewer', 'admin')
    );

ALTER TABLE review_items
    ADD CONSTRAINT chk_review_items_claim_consistency CHECK (
        status <> 'claimed'
        OR (claimed_by IS NOT NULL AND claimed_at IS NOT NULL AND claim_expires_at IS NOT NULL)
    );

ALTER TABLE review_items
    ADD CONSTRAINT chk_review_items_no_self_claim CHECK (
        claimed_by IS NULL OR requested_by IS NULL OR claimed_by <> requested_by
    );

ALTER TABLE review_items
    ADD CONSTRAINT chk_review_items_consumed_consistency CHECK (
        status <> 'consumed'
        OR (consumed_at IS NOT NULL AND consumed_by_execution_id IS NOT NULL)
    );

ALTER TABLE review_items
    ADD CONSTRAINT fk_review_items_source_exec_org
        FOREIGN KEY (source_tool_execution_id, organization_id)
        REFERENCES tool_executions (id, organization_id)
        ON DELETE RESTRICT;

ALTER TABLE review_items
    ADD CONSTRAINT fk_review_items_predecessor_org
        FOREIGN KEY (predecessor_review_id, organization_id)
        REFERENCES review_items (id, organization_id)
        ON DELETE RESTRICT;


DROP INDEX IF EXISTS uq_review_items_pending_action_dedup;

CREATE UNIQUE INDEX uq_review_items_active_action_dedup
    ON review_items (organization_id, action_type, entity_type, entity_id)
    WHERE status IN ('pending', 'claimed', 'changes_requested', 'information_requested');

CREATE INDEX idx_review_items_keyset
    ON review_items (created_at DESC, id DESC);

CREATE INDEX idx_review_items_org_cat_status_created
    ON review_items (organization_id, review_category, status, created_at DESC, id DESC);

CREATE INDEX idx_review_items_org_risk_status_created
    ON review_items (organization_id, risk_level, status, created_at DESC, id DESC);

CREATE INDEX idx_review_items_claimed_active
    ON review_items (claimed_by, claim_expires_at)
    WHERE status = 'claimed';

CREATE INDEX idx_review_items_pending_expires
    ON review_items (organization_id, expires_at)
    WHERE status IN ('pending', 'claimed', 'approved', 'modified') AND expires_at IS NOT NULL;


CREATE TABLE review_proposal_versions (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    review_item_id UUID NOT NULL,
    predecessor_review_id UUID NULL,
    predecessor_version_id UUID NULL,
    version_number INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id UUID NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    payload_hash TEXT NOT NULL,
    validation_result JSONB NOT NULL DEFAULT '{}'::jsonb,
    change_reason TEXT NOT NULL,
    correction_request JSONB NULL,
    created_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    created_by_role TEXT NULL,
    source_agent_run_id UUID NULL,
    source_tool_execution_id UUID NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_review_prop_ver_id_org UNIQUE (id, organization_id),
    CONSTRAINT uq_review_prop_ver_review UNIQUE (review_item_id, version_number),
    CONSTRAINT uq_review_prop_ver_entity UNIQUE (organization_id, action_type, entity_type, entity_id, version_number),
    CONSTRAINT fk_review_prop_ver_review_org
        FOREIGN KEY (review_item_id, organization_id)
        REFERENCES review_items (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_review_prop_ver_pred_rev_org
        FOREIGN KEY (predecessor_review_id, organization_id)
        REFERENCES review_items (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_review_prop_ver_pred_ver_org
        FOREIGN KEY (predecessor_version_id, organization_id)
        REFERENCES review_proposal_versions (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_review_prop_ver_agent_run_org
        FOREIGN KEY (source_agent_run_id, organization_id)
        REFERENCES agent_runs (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_review_prop_ver_tool_exec_org
        FOREIGN KEY (source_tool_execution_id, organization_id)
        REFERENCES tool_executions (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_review_prop_ver_num CHECK (version_number >= 1),
    CONSTRAINT chk_review_prop_ver_hash CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT chk_review_prop_ver_nonempty CHECK (
        char_length(btrim(action_type)) > 0
        AND char_length(btrim(entity_type)) > 0
        AND char_length(btrim(change_reason)) > 0
    ),
    CONSTRAINT chk_review_prop_ver_role CHECK (
        created_by_role IS NULL OR created_by_role IN ('client', 'reviewer', 'admin', 'system')
    )
);

CREATE INDEX idx_review_prop_ver_review_ver
    ON review_proposal_versions (organization_id, review_item_id, version_number DESC);

CREATE INDEX idx_review_prop_ver_entity_ver
    ON review_proposal_versions (organization_id, action_type, entity_type, entity_id, version_number DESC);


CREATE TABLE review_information_requests (
    id UUID PRIMARY KEY,
    organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT,
    review_item_id UUID NOT NULL,
    task_id UUID NULL,
    question TEXT NOT NULL,
    required_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
    required_document_kind TEXT NULL,
    explanation TEXT NOT NULL,
    responder_policy TEXT NOT NULL DEFAULT 'client_or_staff',
    requested_by UUID NOT NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    requested_by_role TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    response_text TEXT NULL,
    response_data JSONB NULL,
    linked_document_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    responded_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT,
    responded_by_role TEXT NULL,
    responded_at TIMESTAMPTZ NULL,
    validation_notes TEXT NULL,
    validated_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_review_info_req_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_review_info_req_review_org
        FOREIGN KEY (review_item_id, organization_id)
        REFERENCES review_items (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_review_info_req_task_org
        FOREIGN KEY (task_id, organization_id)
        REFERENCES tasks (id, organization_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_review_info_req_nonempty CHECK (
        char_length(btrim(question)) > 0 AND char_length(btrim(explanation)) > 0
    ),
    CONSTRAINT chk_review_info_req_policy CHECK (
        responder_policy IN ('client_only', 'staff_only', 'client_or_staff')
    ),
    CONSTRAINT chk_review_info_req_req_role CHECK (
        requested_by_role IN ('reviewer', 'admin')
    ),
    CONSTRAINT chk_review_info_req_resp_role CHECK (
        responded_by_role IS NULL OR responded_by_role IN ('client', 'reviewer', 'admin')
    ),
    CONSTRAINT chk_review_info_req_doc_kind CHECK (
        required_document_kind IS NULL
        OR required_document_kind IN ('invoice', 'bank_statement', 'policy', 'resume', 'other')
    ),
    CONSTRAINT chk_review_info_req_status CHECK (
        status IN ('open', 'responded', 'validated', 'cancelled', 'expired')
    )
);

CREATE UNIQUE INDEX uq_review_info_req_open
    ON review_information_requests (review_item_id)
    WHERE status = 'open';

CREATE INDEX idx_review_info_req_org_task
    ON review_information_requests (organization_id, task_id, status, created_at DESC);


ALTER TABLE document_extractions
    ADD COLUMN raw_extracted_payload JSONB NULL;

ALTER TABLE document_extractions
    ADD COLUMN correction_history JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE document_extractions
    ADD COLUMN corrected_by UUID NULL REFERENCES user_profiles (id) ON DELETE RESTRICT;

ALTER TABLE document_extractions
    ADD COLUMN corrected_at TIMESTAMPTZ NULL;
