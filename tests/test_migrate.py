"""Unit tests for SQL migration validation, ordering, and schema isolation (no DB)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import pytest

import scripts.migrate as migrate_module
from backend.core.config import Settings
from scripts.migrate import (
    apply_migrations_on_connection,
    discover_migrations,
    run_migrations,
    validate_migration_filename,
)


class _FakeConn:
    def __init__(
        self,
        applied: set[str] | None = None,
        *,
        schema_exists: bool = True,
        migrations_table_exists: bool = True,
    ) -> None:
        self.executed: list[tuple[str, tuple[object, ...]]] = []
        self.execute_calls: list[tuple[str, tuple[object, ...]]] = []
        self.fetch_calls: list[tuple[str, tuple[object, ...]]] = []
        self.applied = set(applied or ())
        self.schema_exists = schema_exists
        self.migrations_table_exists = migrations_table_exists
        self.transactions_started = 0
        self.closed = False

    async def execute(self, query: str, *args: object) -> None:
        self.executed.append((query, args))
        self.execute_calls.append((query, args))

    async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
        self.executed.append((query, args))
        self.fetch_calls.append((query, args))
        if "pg_catalog.pg_namespace" in query:
            if not self.schema_exists:
                return []
            schema_name = str(args[0]) if args else "relay_lead"
            return [
                {
                    "schema_name": schema_name,
                    "table_name": "schema_migrations" if self.migrations_table_exists else None,
                }
            ]
        return [{"filename": name} for name in sorted(self.applied)]

    @asynccontextmanager
    async def transaction(self):
        self.transactions_started += 1
        yield

    async def close(self) -> None:
        self.closed = True


def test_valid_migration_filenames_and_ordering(tmp_path: Path) -> None:
    names = [
        "20261201120000_lead_shared_core_tables.sql",
        "20261201100000_lead_shared_init.sql",
        "20261202090000_sanjeet_tax_returns.sql",
    ]
    for name in names:
        validate_migration_filename(name)
        (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")

    # Non-.sql files like .gitkeep should be ignored
    (tmp_path / ".gitkeep").write_text("", encoding="utf-8")

    discovered = [p.name for p in discover_migrations(tmp_path)]
    assert discovered == [
        "20261201100000_lead_shared_init.sql",
        "20261201120000_lead_shared_core_tables.sql",
        "20261202090000_sanjeet_tax_returns.sql",
    ]


@pytest.mark.parametrize(
    "bad_name",
    [
        "0001_initial.sql",
        "20261201_lead_shared_init.sql",
        "20261201100000_Lead_shared_init.sql",
        "20261201100000_lead_init.sql",
        "20261201100000_lead_shared_BadName.sql",
    ],
)
def test_invalid_migration_filename_rejected(tmp_path: Path, bad_name: str) -> None:
    (tmp_path / bad_name).write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid migration filename"):
        discover_migrations(tmp_path)


async def test_apply_migrations_creates_schema_sets_search_path_and_skips_applied(
    tmp_path: Path,
) -> None:
    m1 = tmp_path / "20261201100000_lead_shared_init.sql"
    m2 = tmp_path / "20261201120000_lead_shared_tasks.sql"
    m1.write_text("CREATE TABLE clients (id uuid PRIMARY KEY);", encoding="utf-8")
    m2.write_text("CREATE TABLE tasks (id uuid PRIMARY KEY);", encoding="utf-8")

    conn = _FakeConn(applied={"20261201100000_lead_shared_init.sql"})
    code = await apply_migrations_on_connection(
        conn,
        schema="relay_lead",
        migrations=discover_migrations(tmp_path),
    )
    assert code == 0

    sql_statements = [stmt for stmt, _ in conn.executed]
    assert sql_statements[0] == 'CREATE SCHEMA IF NOT EXISTS "relay_lead";'
    assert sql_statements[1] == 'SET search_path TO "relay_lead";'
    assert 'CREATE TABLE IF NOT EXISTS "relay_lead".schema_migrations' in sql_statements[2]
    assert sql_statements[3] == 'SELECT filename FROM "relay_lead".schema_migrations;'
    assert sql_statements[4] == 'SET LOCAL search_path TO "relay_lead";'
    assert sql_statements[5] == "CREATE TABLE tasks (id uuid PRIMARY KEY);"
    assert conn.executed[6] == (
        'INSERT INTO "relay_lead".schema_migrations (filename) VALUES ($1);',
        ("20261201120000_lead_shared_tasks.sql",),
    )
    assert len(conn.executed) == 7


async def test_list_and_dry_run_print_schema_and_never_dsn(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    m1 = tmp_path / "20261201100000_lead_shared_init.sql"
    m1.write_text("SELECT 1;", encoding="utf-8")
    settings = Settings(
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=None,
        _env_file=None,
    )

    assert await run_migrations(migrations_dir=tmp_path, list_only=True, settings=settings) == 0
    list_out = capsys.readouterr().out
    assert "Schema: relay_sanjeet" in list_out
    assert m1.name in list_out

    assert await run_migrations(migrations_dir=tmp_path, dry_run=True, settings=settings) == 0
    dry_out = capsys.readouterr().out
    assert "Schema: relay_sanjeet" in dry_out
    assert m1.name in dry_out


async def test_dry_run_when_schema_missing_performs_zero_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    m1 = tmp_path / "20261201100000_lead_shared_init.sql"
    m2 = tmp_path / "20261201120000_lead_shared_tasks.sql"
    m1.write_text("CREATE TABLE clients (id uuid PRIMARY KEY);", encoding="utf-8")
    m2.write_text("CREATE TABLE tasks (id uuid PRIMARY KEY);", encoding="utf-8")

    conn = _FakeConn(schema_exists=False, migrations_table_exists=False)
    code = await apply_migrations_on_connection(
        conn,
        schema="relay_sanjeet",
        migrations=discover_migrations(tmp_path),
        dry_run=True,
    )
    assert code == 0
    assert conn.execute_calls == []
    assert conn.transactions_started == 0
    assert len(conn.fetch_calls) == 1
    assert "pg_catalog.pg_namespace" in conn.fetch_calls[0][0]
    assert conn.fetch_calls[0][1] == ("relay_sanjeet",)

    out = capsys.readouterr().out
    assert "Schema 'relay_sanjeet' does not exist yet" in out
    assert f"[dry-run] Would apply to schema 'relay_sanjeet': {m1.name}" in out
    assert f"[dry-run] Would apply to schema 'relay_sanjeet': {m2.name}" in out


async def test_dry_run_when_tracking_table_missing_performs_zero_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    m1 = tmp_path / "20261201100000_lead_shared_init.sql"
    m1.write_text("CREATE TABLE clients (id uuid PRIMARY KEY);", encoding="utf-8")

    conn = _FakeConn(schema_exists=True, migrations_table_exists=False)
    code = await apply_migrations_on_connection(
        conn,
        schema="relay_sanjeet",
        migrations=discover_migrations(tmp_path),
        dry_run=True,
    )
    assert code == 0
    assert conn.execute_calls == []
    assert conn.transactions_started == 0
    assert len(conn.fetch_calls) == 1
    assert "pg_catalog.pg_namespace" in conn.fetch_calls[0][0]

    out = capsys.readouterr().out
    assert "Tracking table 'relay_sanjeet.schema_migrations' does not exist yet" in out
    assert f"[dry-run] Would apply to schema 'relay_sanjeet': {m1.name}" in out


async def test_dry_run_when_schema_and_table_exist_reads_applied_without_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    m1 = tmp_path / "20261201100000_lead_shared_init.sql"
    m2 = tmp_path / "20261201120000_lead_shared_tasks.sql"
    m1.write_text("CREATE TABLE clients (id uuid PRIMARY KEY);", encoding="utf-8")
    m2.write_text("CREATE TABLE tasks (id uuid PRIMARY KEY);", encoding="utf-8")

    conn = _FakeConn(
        applied={m1.name},
        schema_exists=True,
        migrations_table_exists=True,
    )
    code = await apply_migrations_on_connection(
        conn,
        schema="relay_sanjeet",
        migrations=discover_migrations(tmp_path),
        dry_run=True,
    )
    assert code == 0
    assert conn.execute_calls == []
    assert conn.transactions_started == 0
    assert [stmt for stmt, _ in conn.fetch_calls] == [
        conn.fetch_calls[0][0],
        'SELECT filename FROM "relay_sanjeet".schema_migrations;',
    ]

    out = capsys.readouterr().out
    assert m1.name not in out
    assert f"[dry-run] Would apply to schema 'relay_sanjeet': {m2.name}" in out

    conn_all_applied = _FakeConn(
        applied={m1.name, m2.name},
        schema_exists=True,
        migrations_table_exists=True,
    )
    assert (
        await apply_migrations_on_connection(
            conn_all_applied,
            schema="relay_sanjeet",
            migrations=discover_migrations(tmp_path),
            dry_run=True,
        )
        == 0
    )
    assert conn_all_applied.execute_calls == []
    assert conn_all_applied.transactions_started == 0
    assert (
        "All migrations are already applied in schema 'relay_sanjeet'." in capsys.readouterr().out
    )


async def test_dry_run_with_database_url_performs_no_writes_and_redacts_dsn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    m1 = tmp_path / "20261201100000_lead_shared_init.sql"
    m2 = tmp_path / "20261201120000_lead_shared_tasks.sql"
    m1.write_text("CREATE TABLE clients (id uuid PRIMARY KEY);", encoding="utf-8")
    m2.write_text("CREATE TABLE tasks (id uuid PRIMARY KEY);", encoding="utf-8")

    fake_conn = _FakeConn(
        applied={m1.name},
        schema_exists=True,
        migrations_table_exists=True,
    )
    connect_calls: list[str] = []

    async def _fake_connect(dsn: str) -> _FakeConn:
        connect_calls.append(dsn)
        return fake_conn

    monkeypatch.setattr(migrate_module.asyncpg, "connect", _fake_connect)

    dsn = "postgresql://postgres:supersecret@db.example.com:5432/postgres"
    settings = Settings(
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=dsn,
        _env_file=None,
    )
    code = await run_migrations(migrations_dir=tmp_path, dry_run=True, settings=settings)

    assert code == 0
    assert connect_calls == [dsn]
    assert fake_conn.execute_calls == []
    assert fake_conn.transactions_started == 0
    assert fake_conn.closed is True

    out = capsys.readouterr().out
    assert "supersecret" not in out
    assert f"[dry-run] Would apply to schema 'relay_sanjeet': {m2.name}" in out
    assert m1.name not in out
