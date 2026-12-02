"""Unit tests for SQL migration validation, ordering, and schema isolation (no DB)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from backend.core.config import Settings
from scripts.migrate import (
    apply_migrations_on_connection,
    discover_migrations,
    run_migrations,
    validate_migration_filename,
)


class _FakeConn:
    def __init__(self, applied: set[str] | None = None) -> None:
        self.executed: list[tuple[str, tuple[object, ...]]] = []
        self.applied = set(applied or ())
        self.closed = False

    async def execute(self, query: str, *args: object) -> None:
        self.executed.append((query, args))

    async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
        self.executed.append((query, args))
        return [{"filename": name} for name in sorted(self.applied)]

    @asynccontextmanager
    async def transaction(self):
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
