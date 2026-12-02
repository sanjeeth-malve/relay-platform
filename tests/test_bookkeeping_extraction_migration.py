"""Offline structural, contract, and incremental fake-connection tests for Migration 2 SQL."""

from __future__ import annotations

import re
from contextlib import asynccontextmanager

from backend.core.config import Settings
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    ExtractionMethod,
    ExtractionStatus,
    ExtractionValidationStatus,
)
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
    run_migrations,
    validate_migration_filename,
)

EXPECTED_MIGRATION_1 = "20261202165043_sanjeet_shared_tenancy_and_documents.sql"
EXPECTED_MIGRATION_2 = "20261202190000_sanjeet_bookkeeping_document_extractions.sql"


class _IncrementalFakeConn:
    def __init__(self, *, initially_applied: set[str] | None = None) -> None:
        self.executed: list[tuple[str, tuple[object, ...]]] = []
        self.applied: set[str] = set(initially_applied or set())

    async def execute(self, query: str, *args: object) -> None:
        self.executed.append((query, args))

    async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
        self.executed.append((query, args))
        return [{"filename": name} for name in sorted(self.applied)]

    @asynccontextmanager
    async def transaction(self):
        yield

    async def close(self) -> None:
        return None


def _migration_2_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_2).read_text(encoding="utf-8")


def _normalize_sql_ws(fragment: str) -> str:
    return re.sub(r"\s+", " ", fragment).strip()


def test_bookkeeping_migration_filename_and_ordering() -> None:
    discovered = [path.name for path in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    assert discovered[:2] == [EXPECTED_MIGRATION_1, EXPECTED_MIGRATION_2]

    match = validate_migration_filename(EXPECTED_MIGRATION_2)
    assert match.group("owner") == "sanjeet"
    assert match.group("domain") == "bookkeeping"
    assert match.group("description") == "document_extractions"


def test_bookkeeping_migration_creates_only_document_extractions() -> None:
    sql = _migration_2_sql()
    created_tables = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created_tables == ["document_extractions"]

    # Must not alter Phase 1 tables or pre-create deferred Lead/ledger tables.
    assert not re.search(r"\bALTER TABLE\b", sql, flags=re.IGNORECASE)
    for forbidden_table in (
        "clients",
        "user_profiles",
        "documents",
        "tasks",
        "agent_runs",
        "invoices",
        "bank_transactions",
        "ledger_entries",
    ):
        assert not re.search(
            rf"\bCREATE TABLE\s+{forbidden_table}\b",
            sql,
            flags=re.IGNORECASE,
        )


def test_bookkeeping_migration_constraints_enums_jsonb_and_indexes() -> None:
    sql = _migration_2_sql()
    normalized = _normalize_sql_ws(sql)

    # Python-generated UUID PK and composite tenant FK to documents(id, organization_id).
    assert "id UUID PRIMARY KEY" in normalized
    assert "organization_id UUID NOT NULL REFERENCES clients (id) ON DELETE RESTRICT" in normalized
    assert "CONSTRAINT uq_document_extractions_id_org UNIQUE (id, organization_id)" in normalized
    assert (
        "CONSTRAINT fk_document_extractions_document_org "
        "FOREIGN KEY (document_id, organization_id) "
        "REFERENCES documents (id, organization_id) ON DELETE RESTRICT"
    ) in normalized

    # Dedup and idempotency keys are scoped by organization_id.
    assert (
        "CONSTRAINT uq_document_extractions_dedup "
        "UNIQUE (organization_id, document_id, content_sha256, extractor_version)"
    ) in normalized
    assert (
        "CONSTRAINT uq_document_extractions_org_idempotency "
        "UNIQUE (organization_id, idempotency_key)"
    ) in normalized

    # Enum CHECK constraints stay in sync with Pydantic enums.
    status_values = "', '".join(item.value for item in ExtractionStatus)
    assert f"CHECK (status IN ('{status_values}'))" in normalized

    doc_type_values = "', '".join(item.value for item in BookkeepingDocType)
    assert f"CHECK ( doc_type IN ( '{doc_type_values}' ) )" in normalized

    method_values = "', '".join(item.value for item in ExtractionMethod)
    assert f"CHECK (extraction_method IN ('{method_values}'))" in normalized

    val_values = "', '".join(item.value for item in ExtractionValidationStatus)
    assert f"CHECK ( validation_status IN ('{val_values}') )" in normalized

    assert "CHECK (char_length(content_sha256) = 64)" in normalized
    assert "CHECK (attempt_count >= 1)" in normalized
    assert "NUMERIC(5, 4)" in normalized

    # Structured JSONB fields & non-nullable defaults.
    for col_spec in (
        "extracted_payload JSONB NOT NULL DEFAULT '{}'::jsonb",
        "field_confidences JSONB NOT NULL DEFAULT '{}'::jsonb",
        "source_evidence JSONB NOT NULL DEFAULT '[]'::jsonb",
        "validation_errors JSONB NOT NULL DEFAULT '[]'::jsonb",
        "validation_warnings JSONB NOT NULL DEFAULT '[]'::jsonb",
        "token_usage JSONB NULL",
    ):
        assert col_spec in normalized

    # Indexes exist.
    for index_name in (
        "idx_document_extractions_org_created",
        "idx_document_extractions_org_doc_created",
        "idx_document_extractions_org_status",
        "idx_document_extractions_task_id",
    ):
        assert index_name in sql


def test_bookkeeping_migration_is_unqualified_and_deferrable_safe() -> None:
    sql = _migration_2_sql()
    non_comment_sql = "\n".join(
        line for line in sql.splitlines() if not line.lstrip().startswith("--")
    )
    for forbidden_pattern in (
        r"\bpublic\.",
        r"\brelay_sanjeet\.",
        r"\bCREATE SCHEMA\b",
        r"\bCREATE TYPE\b",
        r"\bCREATE TRIGGER\b",
        r"\bgen_random_uuid\b",
        r"\buuid_generate_v4\b",
        r"REFERENCES\s+tasks\b",
        r"REFERENCES\s+agent_runs\b",
        r"\bDROP\b",
        r"\bTRUNCATE\b",
    ):
        assert not re.search(forbidden_pattern, non_comment_sql, flags=re.IGNORECASE), (
            f"Unexpected construct matching {forbidden_pattern}"
        )


async def test_incremental_migration_applies_only_migration_2_when_m1_applied(monkeypatch) -> None:
    conn = _IncrementalFakeConn(initially_applied={EXPECTED_MIGRATION_1})

    async def _fake_connect(database_url: str):
        return conn

    monkeypatch.setattr("scripts.migrate.asyncpg.connect", _fake_connect)
    settings = Settings(
        DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/postgres",
        DB_SCHEMA="relay_sanjeet",
        AUTH_MODE="dev",
        LLM_MODE="fake",
    )
    exit_code = await run_migrations(
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        settings=settings,
        dry_run=False,
    )
    assert exit_code == 0

    # Verify search_path and insertion into schema_migrations for Migration 2 onwards.
    search_path_calls = [
        q for q, _ in conn.executed if q == 'SET LOCAL search_path TO "relay_sanjeet";'
    ]
    assert search_path_calls
    insert_calls = [args for q, args in conn.executed if "INSERT INTO" in q]
    assert insert_calls[0] == (EXPECTED_MIGRATION_2,)

    # Re-running with all discovered migrations already recorded applies nothing.
    all_discovered = discover_migrations(DEFAULT_MIGRATIONS_DIR)
    already_conn = _IncrementalFakeConn(initially_applied={p.name for p in all_discovered})
    second_exit = await apply_migrations_on_connection(
        already_conn,
        schema="relay_sanjeet",
        migrations=all_discovered,
        dry_run=False,
    )
    assert second_exit == 0
    assert [args for q, args in already_conn.executed if "INSERT INTO" in q] == []
