# RELAY — Shared Data Contracts

> **Product:** RELAY — *the full-stack AI firm*  
> **Status:** Initial Shared Contract

This document defines the shared data models used across the backend, agents, database, and OpenAPI schema.

> **Change Rule:** These schemas are the **initial contract**. Domain owners may **extend** them in their domain appendix (`docs/contracts/<domain>.md`), but **never rename or remove shared fields** without an approved entry in [`docs/contracts/CHANGE_REQUESTS.md`](contracts/CHANGE_REQUESTS.md).

---

## 1. Global Data Conventions

| Type | Representation | Notes |
| :--- | :--- | :--- |
| **Money** | Python `Decimal`, Postgres `numeric(14,2)`, JSON `string` | Never `float`. Default currency: `INR`. |
| **Dates & Timestamps** | ISO-8601 (`YYYY-MM-DD` for dates, `YYYY-MM-DDTHH:MM:SSZ` for `timestamptz`) | UTC timestamps in DB/events. |
| **Periods** | `"YYYY-MM"` string | e.g., `"2026-11"` for November 2026 monthly close / GST period. |
| **IDs** | UUID (v4/v7) string | Primary keys across all shared and domain tables. |

---

## 2. Shared Models

### `Client` (Organization / Business Entity)
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `UUID` | Primary key (also serves as `organization_id` for tenant scoping) |
| `name` | `string` | Registered / trade name of the client business |
| `gstin` | `string \| null` | 15-character Indian GSTIN (validated deterministically if present) |
| `state_code` | `string` | 2-digit GST state code (e.g., `"29"` for Karnataka, `"27"` for Maharashtra) |
| `business_type` | `string` | e.g., `proprietorship`, `partnership`, `llp`, `pvt_ltd` |
| `filing_frequency` | `string` | e.g., `monthly`, `qrmp` |

### `Document`
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `UUID` | Primary key |
| `client_id` | `UUID` | FK -> `clients.id` (scoped to `organization_id`) |
| `kind` | `enum` | `invoice \| bank_statement \| policy \| resume \| other` |
| `storage_path` | `string` | Object path in Supabase Storage (`<DB_SCHEMA>/<organization_id>/<document_id>/<filename>`) |
| `status` | `enum` | `uploaded \| processing \| processed \| failed` |
| `original_filename` | `string \| null` | Optional original upload filename (`DocumentOut`) |
| `content_type` | `string \| null` | Optional MIME type (`DocumentOut`) |
| `size_bytes` | `int \| null` | Optional byte size (`DocumentOut`) |
| `uploaded_at` | `string \| null` | Optional ISO-8601 `timestamptz` (`DocumentOut`) |
| `download_url` | `string \| null` | Optional signed download URL (`DocumentOut`) |

### `Invoice`
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `UUID` | Primary key |
| `client_id` | `UUID` | FK -> `clients.id` |
| `document_id` | `UUID` | FK -> `documents.id` |
| `direction` | `enum` | `sales \| purchase` |
| `invoice_number` | `string` | Supplier/seller invoice number |
| `invoice_date` | `string` | ISO-8601 date (`YYYY-MM-DD`) |
| `period` | `string` | `"YYYY-MM"` |
| `supplier` | `object` | `{name: string, gstin: string \| null, state_code: string \| null}` |
| `buyer` | `object` | `{name: string, gstin: string \| null, state_code: string \| null}` |
| `place_of_supply` | `string \| null` | 2-digit state code |
| `lines` | `InvoiceLine[]` | Extracted and validated line items |
| `taxable_total` | `Decimal (string)` | Sum of line `taxable_value` (`numeric(14,2)`) |
| `cgst_total` | `Decimal (string)` | Central GST total (`numeric(14,2)`) |
| `sgst_total` | `Decimal (string)` | State GST total (`numeric(14,2)`) |
| `igst_total` | `Decimal (string)` | Integrated GST total (`numeric(14,2)`) |
| `grand_total` | `Decimal (string)` | `taxable_total + cgst_total + sgst_total + igst_total` |
| `field_confidence` | `float` | Extraction confidence score (`0.0`–`1.0`); `< 0.80` triggers review |
| `validation_status` | `enum` | `valid \| invalid \| needs_review` |
| `validation_issues` | `string[]` | Deterministic rule findings (e.g., tax math mismatch, bad GSTIN) |

### `InvoiceLine`
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `description` | `string` | Line item description |
| `hsn_code` | `string \| null` | HSN / SAC code |
| `quantity` | `Decimal (string)` | Quantity |
| `unit_price` | `Decimal (string)` | Unit price (`numeric(14,2)`) |
| `taxable_value` | `Decimal (string)` | Taxable amount (`numeric(14,2)`) |
| `gst_rate` | `Decimal (string)` | GST percentage (e.g., `"18.00"`) |
| `cgst` | `Decimal (string)` | CGST amount (`numeric(14,2)`) |
| `sgst` | `Decimal (string)` | SGST amount (`numeric(14,2)`) |
| `igst` | `Decimal (string)` | IGST amount (`numeric(14,2)`) |

### `BankTransaction`
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `UUID` | Primary key |
| `client_id` | `UUID` | FK -> `clients.id` |
| `date` | `string` | ISO-8601 date (`YYYY-MM-DD`) |
| `narration` | `string` | Bank statement narration/reference (untrusted input) |
| `direction` | `enum` | `debit \| credit` |
| `amount` | `Decimal (string)` | Transaction amount (`numeric(14,2)`) |
| `balance` | `Decimal (string) \| null` | Running balance (`numeric(14,2)`) |
| `matched_invoice_id` | `UUID \| null` | FK -> `invoices.id` when reconciled |
| `match_status` | `enum` | `matched \| unmatched \| suspicious` |

### `Account` (Initial Chart of Accounts)
| Code | Name | Type | Notes |
| :--- | :--- | :--- | :--- |
| `1010` | Bank | Asset | Business bank account(s) |
| `1100` | Accounts Receivable | Asset | Customer receivables |
| `1200` | Input GST | Asset | Eligible Input Tax Credit (CGST/SGST/IGST) |
| `2010` | Accounts Payable | Liability | Vendor payables |
| `2100` | Output GST Payable | Liability | Output GST collected on sales |
| `3010` | Owner Drawings | Equity | Owner personal withdrawals / non-business |
| `4010` | Sales | Income | Revenue from goods/services |
| `5010` | Purchases | Expense | Direct purchases / COGS |
| `5100` | Rent | Expense | Office/shop rent |
| `5110` | Utilities | Expense | Electricity, internet, telecom |
| `5120` | Salaries | Expense | Payroll / staff salaries |
| `5900` | Other Expenses | Expense | Miscellaneous business expenses |

| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `code` | `string` | Account code (e.g., `"1010"`) |
| `name` | `string` | Standard account name |
| `type` | `enum` | `asset \| liability \| equity \| income \| expense` |

### `LedgerEntry`
> **Invariant:** Every journal (`journal_id`) **must balance** deterministically: `sum(debit) == sum(credit)`.

| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `UUID` | Primary key |
| `journal_id` | `UUID` | Groups balanced debit/credit lines into one journal entry |
| `client_id` | `UUID` | FK -> `clients.id` |
| `entry_date` | `string` | ISO-8601 date (`YYYY-MM-DD`) |
| `period` | `string` | `"YYYY-MM"` |
| `account_code` | `string` | Code from `Account` chart of accounts |
| `debit` | `Decimal (string)` | Debit amount (`"0.00"` if credit line; `numeric(14,2)`) |
| `credit` | `Decimal (string)` | Credit amount (`"0.00"` if debit line; `numeric(14,2)`) |
| `source_type` | `string` | e.g., `invoice`, `bank_transaction`, `manual_adjustment` |
| `source_id` | `UUID` | ID of the originating record |
| `memo` | `string` | Human-readable journal description |

### `ReviewItem`
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `UUID` | Primary key |
| `task_id` | `UUID` | FK -> `tasks.id` |
| `kind` | `string` | e.g., `low_confidence_invoice`, `unmatched_debit`, `gst_filing_approval`, `claim_submission`, `offer_approval`, `support_escalation` |
| `summary` | `string` | Clear description of the judgment call required |
| `evidence` | `object \| list` | Supporting records, confidence scores, or citations |
| `suggested_action` | `string` | Agent's recommended action |
| `status` | `enum` | `pending \| approved \| rejected \| modified` |
| `decision` | `object \| null` | Reviewer's decision payload / notes |
| `decided_by` | `UUID \| null` | User ID of the `reviewer` or `admin` |

### `GstReturnDraft`
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `client_id` | `UUID` | FK -> `clients.id` |
| `period` | `string` | `"YYYY-MM"` |
| `outward_summary` | `object` | Taxable outward supplies breakdown (B2B, B2C, etc.) |
| `output_tax` | `object` | `{cgst, sgst, igst, total}` as `Decimal (string)` |
| `itc_claimed` | `object` | `{cgst, sgst, igst, total}` as `Decimal (string)` |
| `blocked_itc` | `list` | `[{invoice_id: UUID, reason: string, amount: Decimal (string)}]` |
| `tax_payable` | `object` | Net payable `{cgst, sgst, igst, total}` as `Decimal (string)` |
| `status` | `enum` | `draft \| awaiting_approval \| approved \| filed_simulated` |
| `explanation` | `string` | Plain-language summary of return calculations and caveats |

### `Obligation`
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `UUID` | Primary key |
| `client_id` | `UUID` | FK -> `clients.id` |
| `kind` | `string` | e.g., `gstr_1`, `gstr_3b`, `tds_payment`, `advance_tax`, `pf_esi` |
| `period` | `string` | `"YYYY-MM"` |
| `due_date` | `string` | ISO-8601 date (`YYYY-MM-DD`) |
| `status` | `enum` | `upcoming \| due_soon \| overdue \| done` |
| `source_rule_id` | `string` | Identifier of the deterministic rule in `backend/rules/compliance/` |

### `SimulatedAction`
| Field | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `UUID` | Primary key |
| `organization_id` | `UUID` | Tenant scoping (`clients.id`) |
| `task_id` | `UUID` | FK -> `tasks.id` |
| `kind` | `string` | e.g., `gst_filing`, `insurer_submission`, `client_email`, `whatsapp_message`, `interview_schedule` |
| `payload` | `object (JSONB)` | Structured payload representing the simulated external action |
| `status` | `string` | e.g., `simulated_completed` |
| `created_at` | `string` | ISO-8601 `timestamptz` |

---

## 3. Cross-Domain Interface: `LedgerReader`

**Rule:** The Tax agent and `tax` module **must** read bookkeeping data **only** through `LedgerReader` (defined in the base spine and backed by fixture data in `data/fixtures/` until the Bookkeeping implementation is live).

```python
class LedgerReader(Protocol):
    async def list_invoices(self, client_id: UUID, period: str) -> list[Invoice]: ...
    async def list_ledger_entries(self, client_id: UUID, period: str) -> list[LedgerEntry]: ...
    async def get_period_status(self, client_id: UUID, period: str) -> PeriodStatus: ...
```

- `period` must match `"YYYY-MM"`.
- `PeriodStatus` summarizes whether bookkeeping for `(client_id, period)` has unprocessed documents, pending review items, or verified ledger completion.

---

## 4. CR-011 Shared Runtime Persistence Tables (`Migration 8`)

Migration `20261203050000_sanjeet_shared_platform_runtime.sql` provisions the shared runtime tables with composite `(id, organization_id)` foreign keys and `ON DELETE RESTRICT`:

- `tasks` & `task_documents` — Idempotent task queue (`uq_tasks_org_idempotency`), worker lease/heartbeat fields (`locked_by`, `locked_at`, `lease_expires_at`, monotonic `lease_fencing_token` >= 0), retry/backoff counters, strict state transition enforcement, and cooperative `cancel_requested`.
- `task_events` — Monotonic integer cursor `id` + per-task `(task_id, task_seq)` for `Last-Event-ID` SSE replay, projecting both wire `EventType` and granular `event_subtype`.
- `agent_runs` & `tool_executions` — Persisted agent and tool traces, plus Migration 9 `reservation_expires_at` and partial unique DB idempotency index `uq_tool_executions_org_tool_idem_active` (`WHERE idempotency_key IS NOT NULL AND status IN ('started', 'succeeded')`) enforcing `IDEMPOTENCY_IN_PROGRESS` concurrency exclusion and stale reservation recovery.
- `review_items` — Canonical unified HITL queue binding `action_type`, `proposed_payload_hash`, `proposed_version`, `requested_by`, `expires_at`, single-use `consumed_at` / `consumed_by_execution_id`, invalidation metadata, optional `bookkeeping_review_item_id` link, and `chk_review_items_no_self_approval`.
- `audit_events` — Immutable shared audit log with monotonic tiebreaker `seq`.
- `simulated_actions` — Recorded simulated external side effects (`status IN ('simulated', 'cancelled')`).
- `workflow_checkpoints` — Durable per-step node checkpoints for crash/restart workflow recovery.

### Migration 9 Extensions (`20261203060000_sanjeet_shared_platform_hardening.sql`)
- `tasks.lease_fencing_token` (`BIGINT NOT NULL DEFAULT 0`, `chk_tasks_fencing_nonneg`) — Incremented monotonically on lease claim/recovery; heartbeats, progress updates, checkpoints, and agent runs verify matching `expected_worker_id` + `expected_fencing_token`.
- `tool_executions.reservation_expires_at` (`TIMESTAMPTZ NULL`) & `uq_tool_executions_org_tool_idem_active` — Replaces `uq_tool_executions_org_tool_idem` so in-flight `'started'` executions reserve keys before handler execution, block concurrent duplicates with `IDEMPOTENCY_IN_PROGRESS`, and safely release/recover after lease expiry.

### Migration 10 Extensions (`20261203070000_sanjeet_phase6_hitl_reviews.sql`)
- `review_items` — Adds `review_category`, `risk_level`, `required_permission` (`reviewer | admin`), claiming/assignment fields (`claimed_by`, `claimed_at`, `claim_expires_at`, `assigned_reviewer_id`), versioned reprocessing lineage (`proposed_version >= 1`, `predecessor_review_id`), SLA expiry & invalidation metadata (`expired_at`, `invalidated_at`, `resolution_summary`, `evidence_refs`, `related_document_ids`), extended status domain (`pending`, `claimed`, `approved`, `rejected`, `modified`, `changes_requested`, `information_requested`, `expired`, `cancelled`, `superseded`, `invalidated`, `consumed`), claim/consumed consistency check constraints, and `uq_review_items_active_action_dedup`.
- `review_proposal_versions` — Immutable append-only proposal version history (`UNIQUE (review_item_id, version_number)` and `(organization_id, action_type, entity_type, entity_id, version_number)`) tracking every initial, corrected, and superseded proposal snapshot and `payload_hash`.
- `review_information_requests` — Persisted clarification requests (`responder_policy`: `client_only | staff_only | client_or_staff`, `required_fields`, `required_document_kind`, validated `response_data`, `linked_document_ids`).
- `document_extractions` — Adds `raw_extracted_payload`, `corrected_at`, `corrected_by`, and `correction_history` for non-destructive human extraction correction provenance.
