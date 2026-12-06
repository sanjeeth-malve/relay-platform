# RELAY — Backup and Disaster Recovery Runbook

> **Honest Status Assessment:** Backup preparation scripts (`scripts/backup_db.py`, `scripts/backup_storage.py`) are implemented and offline-tested against mocks/temp directories only. **No live `pg_dump`, `pg_restore`, encrypted object sync, or staging restore drill has been executed yet**, and **reliable zero-cost off-site backup storage remains UNRESOLVED** pending verification of free-tier destination eligibility. Do **not** claim a 24-hour RPO or 60-minute RTO until an isolated end-to-end drill passes.

---

## 1. Implementation & Service Classification (Explicit Separation)

### 1.1 Implemented Scripts (Offline Unit-Tested Only)
- [scripts/backup_db.py](file:///c:/Users/sanje/Documents/GitHub/relay-platform/scripts/backup_db.py):
  - Enforces a PostgreSQL **Session Pooler (`:5432`)** or direct PostgreSQL host (`rejects :6543 / pgbouncer=true` transaction-pooler DSNs incompatible with `pg_dump`).
  - Enforces `sslmode=require|verify-ca|verify-full` for remote hosts.
  - Injects PostgreSQL password (`PGPASSWORD`) and encryption key (`BACKUP_ENCRYPTION_KEY`) strictly via subprocess environment variables — **never via CLI arguments or logs**.
  - Exports schema + data (`--schema=<DB_SCHEMA> --format=custom --no-owner --no-acl`), including `schema_migrations`, `audit_events`, accounting ledgers, tax drafts, and runtime tables.
  - Verifies archive TOC integrity with `pg_restore --list` prior to encryption, encrypts in-process using chunked **AES-256-GCM AEAD** (`PBKDF2-HMAC-SHA256`, `600,000` iterations, random 16-byte salt + 8-byte nonce prefix per backup, authenticating header metadata, chunk sequence numbers, and final-chunk EOF marker), creates plaintext temporary files with `0o600` permissions inside the backup folder, sweeps stale schema-scoped `*.dump.tmp` files left by crashed runs, cleans temporary files in `finally:` (note: standard `unlink()` does not guarantee physical sector erasure on SSDs/journaled filesystems), and writes `.meta.json` (`transport_sha256_non_auth` is strictly for accidental corruption checks and is never cryptographic authentication).
  - Supports `--decrypt <file.dump.enc> --output <file.dump>` verifying every AEAD chunk tag before writing/moving the restored dump.
  - Implements deterministic retention rotation keeping **7 daily** (`daily/`) and **4 weekly** (`weekly/`) backups.
- [scripts/backup_storage.py](file:///c:/Users/sanje/Documents/GitHub/relay-platform/scripts/backup_storage.py):
  - Reads authoritative inventory from `<DB_SCHEMA>.documents` and `<DB_SCHEMA>.business_registrations`.
  - Validates tenant/user prefixes (`<DB_SCHEMA>/<organization_id>/<document_id>/...` and `<DB_SCHEMA>/onboarding/<user_id>/...`) to prevent path traversal and cross-tenant mixing.
  - Downloads private objects incrementally (`skips` already-synced encrypted files matching `manifest.json` SHA-256 and `db_size_bytes` to preserve Supabase Free egress), writes `.enc` payloads and `manifest.json` incrementally via atomic temp-file replacement so interrupted runs resume safely, encrypts objects at rest using AES-256-GCM + PBKDF2-HMAC-SHA256, enumerates bucket objects with pagination (`list_objects`) to report orphaned Storage objects separately, and exits non-zero on missing objects, invalid paths, or size mismatches.
  - Supports `--verify` (and `--json`) for offline verification of `manifest.json`, encrypted SHA-256 hashes, AES-256-GCM decryption, plaintext SHA-256 hashes/sizes, duplicate keys/entries, invalid paths, and unreferenced `.enc` files.
- [scripts/restore_storage.py](file:///c:/Users/sanje/Documents/GitHub/relay-platform/scripts/restore_storage.py):
  - Restores verified encrypted Storage backups into an explicitly supplied `--target-url` and `--target-bucket` (never defaults to production), rejects any target URL matching the configured `SUPABASE_URL` (normalized by scheme, hostname, and port), fails closed unless `STORAGE_RESTORE_ALLOWED_ORIGINS` explicitly contains the exact target origin (`scheme://hostname[:port]`), reads secrets strictly from environment variables (`BACKUP_ENCRYPTION_KEY`, `TARGET_SUPABASE_SECRET_KEY`/`SUPABASE_SECRET_KEY`), never overwrites existing objects by default (`x-upsert: false`; requires both `--overwrite` and `--confirm-overwrite OVERWRITE_EXISTING_OBJECTS`), preserves exact object paths and `content_type`, and verifies restored object counts and SHA-256 checksums after upload.

### 1.2 Designed Procedures (Not Yet Live-Tested)
- Isolated staging database restoration (`pg_restore`) + Storage object restoration + post-restore accounting & migration parity verification (§4).
- External off-site replication of encrypted backup artifacts from the Oracle VM to a separate host/destination.

### 1.3 Verified Free Services vs. Unverified Eligibility (Zero-Cost Audit)
| Service / Mechanism | Status under Strict Zero-Charge Policy | Concrete Evidence & Limits |
| :--- | :--- | :--- |
| **Supabase Free — PostgreSQL & Storage** | **Free-tier with strict backup exclusions** | Provides 500 MB DB / 1 GB Storage free tier, but **no automated daily backups and no Point-in-Time Recovery (PITR)** (both require paid plans), and no automated cross-region Storage replication. |
| **Oracle VM Local Disk Encrypted Backups** | **Available on provisioned VM (single-host only)** | `scripts/backup_db.py` & `scripts/backup_storage.py` can write encrypted dumps/objects to the VM filesystem at zero extra charge, **but this does NOT protect against VM deletion, volume corruption, or region outage**. |
| **Oracle Always Free Object Storage** | **UNVERIFIED account eligibility** | Must not be assumed available without billing risk until checked inside the operator's specific Oracle Cloud tenancy, region allowance, and compartment hard quotas. |
| **Cloudflare R2 / AWS S3 / GCS / Paid Add-ons** | **Not available without payment / billing method** | Excluded under strict zero-charge policy. |

**Zero-Cost Off-Site Verdict:** Reliable off-site disaster recovery is **currently UNRESOLVED** on pure zero-cost infrastructure unless the operator either confirms Always Free Object Storage allowance in their Oracle tenancy or manually runs scheduled encrypted pulls (`rsync`/`scp` over SSH) from the Oracle VM to an operator-owned offline disk.

### 1.4 Known Data-Loss Risks & Untested RPO/RTO
- **Unmeasured RPO/RTO:** No recovery drill has been timed or verified on live Supabase + Oracle infrastructure.
- **Zero-PITR Window Risk:** With scheduled logical `pg_dump` exports (no WAL/PITR), any ledger entries, documents, or review actions committed after the last completed daily backup can be lost if the Supabase project DB fails catastrophically.
- **VM Failure Risk Without Off-Site Copy:** Encrypted dumps kept only on `/var/backups/relay` on the Oracle VM are lost if the VM boot volume is destroyed.

### 1.5 Required Manual Operator Actions Before Go-Live
1. Obtain dedicated Supabase **Session Pooler (`:5432`)** credentials (`BACKUP_DATABASE_URL` with `sslmode=require`) and store outside Git.
2. Generate high-entropy `BACKUP_ENCRYPTION_KEY` (>= 16 chars, recommended 32+ random chars) and store in an operator password manager **separate from the Oracle VM**.
3. Resolve off-site backup destination (verify Oracle Object Storage Always Free quota or configure external encrypted operator pull).
4. Execute and document a live dry-run + restore drill against a disposable staging schema before handling real client financial books.

---

## 2. Scope: What Is Backed Up

A recoverable RELAY deployment requires **two synchronized classes of persistent state**:

1. **PostgreSQL Application Schema (`DB_SCHEMA`, e.g. `relay_prod`, never `public`):**
   - Tenancy & identity: `clients`, `user_profiles`, `staff_organization_memberships`, `business_registrations`
   - Document metadata: `documents`, `document_extractions`
   - Bookkeeping ledger: `accounts`, `financial_periods`, `accounting_parties`, `accounting_invoices`, `accounting_expenses`, `journal_entries`, `ledger_entries`, `bank_accounts`, `bank_statements`, `bank_transactions`, `reconciliation_sessions`, `bank_match_links`, `bookkeeping_review_items`, `bookkeeping_audit_events`
   - Tax / GST: `tax_periods`, `tax_reconciliations`, `tax_discrepancies`, `tax_return_drafts`, `tax_return_versions`, `tax_filing_attempts`
   - Runtime & HITL: `tasks`, `task_documents`, `task_events`, `agent_runs`, `tool_executions`, `review_items`, `review_proposal_versions`, `review_information_requests`, `simulated_actions`, `audit_events`, `workflow_checkpoints`
   - Schema ledger: `<DB_SCHEMA>.schema_migrations` (all 14 migrations)
2. **Supabase Private Object Storage (`STORAGE_BUCKET`):**
   - Document uploads: `<DB_SCHEMA>/<organization_id>/<document_id>/<filename>`
   - Onboarding logos: `<DB_SCHEMA>/onboarding/<user_id>/<logo_uuid>/<filename>`
   - Synchronized alongside `<output_dir>/manifest.json` linking `storage_path`, `record_id`, `organization_id`, `downloaded_size_bytes`, and `plaintext_sha256`.
3. **Retention Policy (Configured in `scripts/backup_db.py`):**
   - **7 daily** encrypted schema dumps (`<output_dir>/daily/`)
   - **4 weekly** encrypted schema dumps (`<output_dir>/weekly/`)

---

## 3. Target RPO & RTO

> **Notice:** Any RPO/RTO figure on Supabase Free without PITR is an **unverified design target**, not a guaranteed SLA. An isolated end-to-end backup + restore drill must be timed on staging infrastructure before adopting an RPO/RTO target for client operations.

---

## 4. Restoration & Post-Restore Verification Procedure (Designed — Untested)

> **Critical Rule:** Never restore directly over a live production database in-place. Always restore and verify into a separate staging database or isolated recovery schema first.

1. **Authorization Gate & Quiesce Writers:**
   - Stop `worker` (`docker compose stop worker`) and drain active tasks (`SIGTERM`, 30s grace period).
   - Take `api` offline or return `503` maintenance so no new ledger postings or uploads commit.
2. **Authenticate & Decrypt Dump (AES-256-GCM AEAD Verification):**
   ```bash
   export BACKUP_ENCRYPTION_KEY="<operator-backup-passphrase>"
   python -m scripts.backup_db \
     --decrypt "relay_<DB_SCHEMA>_<TIMESTAMP>.dump.enc" \
     --output "/tmp/relay_restore.dump"
   pg_restore --list "/tmp/relay_restore.dump" >/dev/null
   ```
   *(AEAD rejects wrong passphrases, modified ciphertext, tampered header metadata, chunk reordering, or truncated files automatically before creating `/tmp/relay_restore.dump`.)*
3. **Restore into Separate Staging Database (Password via `PGPASSWORD` Env, Never CLI):**
   ```bash
   export PGHOST="<staging-session-pooler-host>" PGPORT="5432" \
          PGUSER="<user>" PGDATABASE="postgres" PGSSLMODE="require" \
          PGPASSWORD="<staging-db-password>"
   pg_restore --clean --if-exists --no-owner --no-acl \
     --dbname="postgres" "/tmp/relay_restore.dump"
   rm -f "/tmp/relay_restore.dump"
   ```
4. **Verify & Restore Supabase Storage Objects:**
   - **Prerequisites:**
     - `BACKUP_ENCRYPTION_KEY` (>= 16 chars, stored in operator password manager separate from backup host; never passed on CLI).
     - Target isolated Supabase URL + private bucket + `TARGET_SUPABASE_SECRET_KEY` (never default to production).
     - `STORAGE_RESTORE_ALLOWED_ORIGINS`: comma-separated exact target origins (`https://<host>[:port]`, no paths, queries, fragments, credentials, or wildcards; HTTPS required for all remote targets; e.g. `STORAGE_RESTORE_ALLOWED_ORIGINS="https://<isolated-project>.supabase.co"`). `scripts/restore_storage.py` fails closed if this env var is missing, empty, malformed, or does not contain the target origin, and always rejects any target matching `SUPABASE_URL`.
   - **Backup Procedure (Authorized Execution Only):**
     ```bash
     export BACKUP_ENCRYPTION_KEY="<operator-backup-passphrase>"
     python -m scripts.backup_storage --schema "<DB_SCHEMA>" --output-dir "/var/backups/relay/storage"
     ```
     *(Use `--dry-run` to validate DB inventory paths without downloading; `--skip-orphan-scan` to skip paginated bucket listing.)*
   - **Offline Verification Procedure:**
     ```bash
     export BACKUP_ENCRYPTION_KEY="<operator-backup-passphrase>"
     python -m scripts.backup_storage --verify --output-dir "/var/backups/relay/storage" --schema "<DB_SCHEMA>" --json
     ```
     *(Verifies `manifest.json`, duplicate keys/entries, encrypted SHA-256, AES-256-GCM tag decryption, plaintext SHA-256, sizes, and unreferenced `.enc` files.)*
   - **Restore Procedure & Isolated Restore Drill:**
     ```bash
     export BACKUP_ENCRYPTION_KEY="<operator-backup-passphrase>"
     export TARGET_SUPABASE_SECRET_KEY="<isolated-target-secret-key>"
     export STORAGE_RESTORE_ALLOWED_ORIGINS="https://<isolated-project>.supabase.co"
     # Dry-run first:
     python -m scripts.restore_storage \
       --backup-dir "/var/backups/relay/storage" \
       --target-url "https://<isolated-project>.supabase.co" \
       --target-bucket "<isolated-bucket>" \
       --dry-run
     # Execute restore (never overwrites existing objects without --overwrite --confirm-overwrite OVERWRITE_EXISTING_OBJECTS):
     python -m scripts.restore_storage \
       --backup-dir "/var/backups/relay/storage" \
       --target-url "https://<isolated-project>.supabase.co" \
       --target-bucket "<isolated-bucket>" \
       --json
     ```
   - **Failure Handling:**
     - *Interrupted backup:* Re-run `scripts.backup_storage`; completed objects already recorded atomically in `manifest.json` are verified by SHA-256 and skipped.
     - *Corrupt ciphertext / wrong key / checksum mismatch:* `--verify` and `restore_storage` abort with non-zero exit before uploading.
     - *Existing destination object:* Reported in `existing_conflicts` without overwriting unless `--overwrite --confirm-overwrite OVERWRITE_EXISTING_OBJECTS` is explicitly supplied.
     - *DB-referenced object missing from Storage / orphaned Storage object:* Reported in `missing_objects` (exit 1) and `orphaned_objects` separately for operator triage.
5. **Post-Restore Database & Accounting Integrity Checks:**
   - Migration continuity (`python -m scripts.migrate --dry-run` + `SELECT count(*) FROM <DB_SCHEMA>.schema_migrations;`).
   - Core table row counts vs. pre-incident / pre-backup records (`clients`, `documents`, `journal_entries`, `ledger_entries`, `tax_return_drafts`, `tasks`, `audit_events`).
   - Double-entry balance verification (must return **0 rows**):
     ```sql
     SELECT organization_id, SUM(debit) - SUM(credit) AS net_diff
     FROM <DB_SCHEMA>.ledger_entries
     GROUP BY organization_id
     HAVING SUM(debit) <> SUM(credit);
     ```
   - Audit log continuity (`SELECT COUNT(*), MIN(created_at), MAX(created_at) FROM <DB_SCHEMA>.audit_events;`).
   - Stale worker lock check (`tasks` in `planning`/`running`/`verifying` with expired leases; `reconcile_expired_task_leases` + `claim_next_task` recover safely on worker start).
6. **Health & Cutover Verification:**
   - Point staging/target API & worker at restored target (`AUTH_MODE=prod`), verify `GET /api/v1/health/live` (`200`), `GET /api/v1/health/ready` (`200`), and staff `GET /api/v1/health/ops` (`200`), then resume worker.
