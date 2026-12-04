"""Offline structural, contract, and fake-connection tests for Migration 1 SQL.

Note: These tests inspect the Migration 1 SQL text and run ``scripts.migrate``
against an in-memory fake connection; they do not execute DDL against a live
PostgreSQL server.
"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager

from backend.core.config import Settings
from backend.schemas.shared.enums import DocumentKind, DocumentStatus, Role
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
    run_migrations,
    validate_migration_filename,
)

EXPECTED_MIGRATION_NAME = "20261202165043_sanjeet_shared_tenancy_and_documents.sql"
EXPECTED_BOOKKEEPING_MIGRATION_NAME = "20261202190000_sanjeet_bookkeeping_document_extractions.sql"


class _FakeMigrationConn:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple[object, ...]]] = []
        self.applied: set[str] = set()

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


def _migration_sql() -> str:
    path = DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_NAME
    return path.read_text(encoding="utf-8")


def test_migration_1_filename_and_discovery() -> None:
    discovered = discover_migrations(DEFAULT_MIGRATIONS_DIR)
    assert [path.name for path in discovered[:2]] == [
        EXPECTED_MIGRATION_NAME,
        EXPECTED_BOOKKEEPING_MIGRATION_NAME,
    ]

    match = validate_migration_filename(EXPECTED_MIGRATION_NAME)
    assert match.group("owner") == "sanjeet"
    assert match.group("domain") == "shared"


def test_migration_1_creates_only_approved_three_tables() -> None:
    sql = _migration_sql()
    created_tables = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created_tables == ["clients", "user_profiles", "documents"]

    for deferred_table in (
        "tasks",
        "task_documents",
        "task_events",
        "agent_runs",
        "tool_executions",
        "review_items",
        "audit_events",
        "simulated_actions",
        "invoices",
        "bank_transactions",
        "ledger_entries",
    ):
        assert not re.search(rf"\bCREATE TABLE\s+{deferred_table}\b", sql, flags=re.IGNORECASE)


def _normalize_sql_ws(fragment: str) -> str:
    return re.sub(r"\s+", " ", fragment).strip()


def test_migration_1_constraints_keys_enums_and_indexes() -> None:
    sql = _migration_sql()

    # Clients: Python-supplied UUID PK (no DB UUID default), nullable GSTIN, partial unique index
    assert re.search(
        r"CREATE TABLE clients\s*\([\s\S]*?\bid UUID PRIMARY KEY,",
        sql,
    )
    assert re.search(r"gstin TEXT NULL", sql)
    assert re.search(
        r"CREATE UNIQUE INDEX uq_clients_gstin_not_null\s+"
        r"ON clients \(gstin\)\s+WHERE gstin IS NOT NULL",
        sql,
    )
    assert re.search(
        r"CREATE INDEX idx_clients_created_at\s+ON clients \(created_at DESC\)",
        sql,
    )

    # User profiles: Python-supplied PK, nullable org FK (RESTRICT), superkeys, strict org/role
    assert re.search(r"CREATE TABLE user_profiles\s*\([\s\S]*?\bid UUID PRIMARY KEY,", sql)
    assert re.search(
        r"organization_id UUID NULL REFERENCES clients \(id\) ON DELETE RESTRICT",
        sql,
    )
    assert "CONSTRAINT uq_user_profiles_id_role UNIQUE (id, role)" in sql
    assert "CONSTRAINT uq_user_profiles_id_role_org UNIQUE (id, role, organization_id)" in sql

    role_org_scope_match = re.search(
        r"CONSTRAINT chk_user_profiles_role_org_scope CHECK\s*"
        r"\((?P<body>[\s\S]*?)\)\s*,\s*CONSTRAINT chk_user_profiles_email_nonempty",
        sql,
    )
    assert role_org_scope_match is not None
    assert _normalize_sql_ws(role_org_scope_match.group("body")) == (
        "(role = 'client' AND organization_id IS NOT NULL) "
        "OR (role IN ('reviewer', 'admin') AND organization_id IS NULL)"
    )
    for role in Role:
        assert f"'{role.value}'" in sql

    # Documents: Python-supplied UUID PK, org FK, disjoint uploader columns & composite FKs
    assert re.search(
        r"CREATE TABLE documents\s*\([\s\S]*?\bid UUID PRIMARY KEY,",
        sql,
    )
    assert re.search(
        r"organization_id UUID NOT NULL REFERENCES clients \(id\) ON DELETE RESTRICT",
        sql,
    )
    for col_decl in (
        "client_uploaded_by UUID NULL",
        "client_uploader_role TEXT NULL",
        "staff_uploaded_by UUID NULL",
        "staff_uploader_role TEXT NULL",
    ):
        assert col_decl in sql

    assert "CONSTRAINT uq_documents_id_org UNIQUE (id, organization_id)" in sql
    assert "CONSTRAINT uq_documents_storage_path UNIQUE (storage_path)" in sql
    assert re.search(
        r"CONSTRAINT fk_documents_client_uploader\s+"
        r"FOREIGN KEY \(client_uploaded_by, client_uploader_role, organization_id\)\s+"
        r"REFERENCES user_profiles \(id, role, organization_id\)\s+"
        r"ON DELETE RESTRICT",
        sql,
    )
    assert re.search(
        r"CONSTRAINT fk_documents_staff_uploader\s+"
        r"FOREIGN KEY \(staff_uploaded_by, staff_uploader_role\)\s+"
        r"REFERENCES user_profiles \(id, role\)\s+"
        r"ON DELETE RESTRICT",
        sql,
    )

    mutex_match = re.search(
        r"CONSTRAINT chk_documents_uploader_mutex CHECK\s*"
        r"\((?P<body>[\s\S]*?)\)\s*,\s*CONSTRAINT chk_documents_kind",
        sql,
    )
    assert mutex_match is not None
    # Explicit IS NULL / IS NOT NULL guards guarantee no SQL three-valued UNKNOWN bypass.
    assert _normalize_sql_ws(mutex_match.group("body")) == (
        "( client_uploaded_by IS NULL AND client_uploader_role IS NULL "
        "AND staff_uploaded_by IS NULL AND staff_uploader_role IS NULL ) "
        "OR ( client_uploaded_by IS NOT NULL AND client_uploader_role IS NOT NULL "
        "AND client_uploader_role = 'client' AND staff_uploaded_by IS NULL "
        "AND staff_uploader_role IS NULL ) "
        "OR ( client_uploaded_by IS NULL AND client_uploader_role IS NULL "
        "AND staff_uploaded_by IS NOT NULL AND staff_uploader_role IS NOT NULL "
        "AND staff_uploader_role IN ('reviewer', 'admin') )"
    )

    assert re.search(
        r"CREATE INDEX idx_documents_client_uploaded_by\s+"
        r"ON documents \(client_uploaded_by\)\s+WHERE client_uploaded_by IS NOT NULL",
        sql,
    )
    assert re.search(
        r"CREATE INDEX idx_documents_staff_uploaded_by\s+"
        r"ON documents \(staff_uploaded_by\)\s+WHERE staff_uploaded_by IS NOT NULL",
        sql,
    )

    assert "size_bytes BIGINT NULL" in sql
    assert "CHECK (size_bytes IS NULL OR size_bytes >= 0)" in sql
    assert "uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()" in sql

    for kind in DocumentKind:
        assert f"'{kind.value}'" in sql
    for status in DocumentStatus:
        assert f"'{status.value}'" in sql


def test_migration_1_is_schema_agnostic_and_excludes_forbidden_constructs() -> None:
    sql = _migration_sql()
    lowered_all = sql.lower()
    statements_only = "\n".join(
        line for line in lowered_all.splitlines() if not line.lstrip().startswith("--")
    )

    assert "public." not in lowered_all
    assert "auth." not in lowered_all
    assert "auth.users" not in lowered_all
    assert "relay_sanjeet" not in lowered_all
    assert "relay_dev" not in lowered_all
    assert "gen_random_uuid" not in lowered_all
    assert "uuid_generate_v4" not in lowered_all
    assert "create extension" not in statements_only
    assert "create type" not in statements_only
    assert " as enum" not in statements_only
    assert "concurrently" not in statements_only
    assert "row level security" not in statements_only
    assert "create policy" not in statements_only
    assert "create trigger" not in statements_only
    assert "for each row" not in statements_only
    assert "on delete set null" not in statements_only
    assert "insert into" not in statements_only
    assert not re.search(r"\buploaded_by\b", statements_only)
    assert "chk_user_profiles_client_org" not in statements_only
    assert not re.search(r"(?m)^\s*(begin|commit)\s*;", statements_only)


async def test_migration_1_runner_list_dry_run_and_apply_offline(capsys) -> None:
    settings = Settings(DB_SCHEMA="relay_sanjeet", DATABASE_URL=None, _env_file=None)

    assert (
        await run_migrations(
            migrations_dir=DEFAULT_MIGRATIONS_DIR,
            list_only=True,
            settings=settings,
        )
        == 0
    )
    list_out = capsys.readouterr().out
    assert "Schema: relay_sanjeet" in list_out
    assert EXPECTED_MIGRATION_NAME in list_out

    assert (
        await run_migrations(
            migrations_dir=DEFAULT_MIGRATIONS_DIR,
            dry_run=True,
            settings=settings,
        )
        == 0
    )
    dry_out = capsys.readouterr().out
    assert (
        f"discovered migrations for schema 'relay_sanjeet':\n"
        f"  - {EXPECTED_MIGRATION_NAME}\n"
        f"  - {EXPECTED_BOOKKEEPING_MIGRATION_NAME}"
    ) in dry_out

    fake_conn = _FakeMigrationConn()
    code = await apply_migrations_on_connection(
        fake_conn,
        schema="relay_sanjeet",
        migrations=discover_migrations(DEFAULT_MIGRATIONS_DIR),
    )
    assert code == 0
    assert ('SET LOCAL search_path TO "relay_sanjeet";', ()) in fake_conn.executed
    assert (
        'INSERT INTO "relay_sanjeet".schema_migrations (filename) VALUES ($1);',
        (EXPECTED_MIGRATION_NAME,),
    ) in fake_conn.executed
    assert (
        'INSERT INTO "relay_sanjeet".schema_migrations (filename) VALUES ($1);',
        (EXPECTED_BOOKKEEPING_MIGRATION_NAME,),
    ) in fake_conn.executed
