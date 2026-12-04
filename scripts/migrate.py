"""Apply plain SQL migrations from supabase/migrations/ into an isolated Postgres schema."""

from __future__ import annotations

import argparse
import asyncio
import re
from pathlib import Path
from typing import Protocol

import asyncpg

from backend.core.config import Settings, get_settings, quote_schema_ident, validate_db_schema
from backend.core.logging import redact_secrets

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MIGRATIONS_DIR = REPO_ROOT / "supabase" / "migrations"

MIGRATION_FILENAME_RE = re.compile(
    r"^(?P<timestamp>\d{14})_(?P<owner>[a-z0-9-]+)_(?P<domain>[a-z0-9-]+)_(?P<description>[a-z0-9_]+)\.sql$"
)


class _AsyncPgConnLike(Protocol):
    async def execute(self, query: str, *args: object) -> object: ...
    async def fetch(self, query: str, *args: object) -> list[dict[str, object]]: ...
    def transaction(self) -> object: ...
    async def close(self) -> None: ...


def validate_migration_filename(filename: str) -> re.Match[str]:
    """Validate `<UTC timestamp>_<owner>_<domain>_<description>.sql` naming convention."""
    match = MIGRATION_FILENAME_RE.match(filename)
    if match is None:
        raise ValueError(
            f"Invalid migration filename '{filename}'. Expected "
            "<YYYYMMDDHHMMSS>_<owner>_<domain>_<description>.sql "
            "(lowercase alphanumeric/underscore)."
        )
    return match


def discover_migrations(migrations_dir: Path = DEFAULT_MIGRATIONS_DIR) -> list[Path]:
    """Return sorted migration paths after validating every *.sql filename."""
    if not migrations_dir.exists():
        return []
    sql_files = sorted(
        (path for path in migrations_dir.iterdir() if path.is_file() and path.suffix == ".sql"),
        key=lambda p: p.name,
    )
    for path in sql_files:
        validate_migration_filename(path.name)
    return sql_files


async def prepare_schema_and_migrations_table(conn: _AsyncPgConnLike, schema: str) -> str:
    """Create the validated schema if needed, set search_path, and ensure schema_migrations."""
    quoted_schema = quote_schema_ident(schema)
    await conn.execute(f"CREATE SCHEMA IF NOT EXISTS {quoted_schema};")
    await conn.execute(f"SET search_path TO {quoted_schema};")
    await conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {quoted_schema}.schema_migrations (
            filename TEXT PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )
    return quoted_schema


async def _fetch_applied(conn: _AsyncPgConnLike, quoted_schema: str) -> set[str]:
    rows = await conn.fetch(f"SELECT filename FROM {quoted_schema}.schema_migrations;")
    return {str(row["filename"]) for row in rows}


async def inspect_schema_migrations_state(conn: _AsyncPgConnLike, schema: str) -> tuple[bool, bool]:
    """Read-only check for target schema and schema_migrations table via pg_catalog."""
    validated_schema = validate_db_schema(schema)
    rows = await conn.fetch(
        """
        SELECT
            n.nspname AS schema_name,
            c.relname AS table_name
        FROM pg_catalog.pg_namespace AS n
        LEFT JOIN pg_catalog.pg_class AS c
            ON c.relnamespace = n.oid
           AND c.relname = 'schema_migrations'
           AND c.relkind IN ('r', 'p')
        WHERE n.nspname = $1;
        """,
        validated_schema,
    )
    if not rows:
        return False, False
    table_exists = any(row["table_name"] == "schema_migrations" for row in rows)
    return True, table_exists


async def _dry_run_migrations(
    conn: _AsyncPgConnLike,
    *,
    schema: str,
    quoted_schema: str,
    migrations: list[Path],
) -> int:
    """Report pending migrations read-only without creating schemas, tables, or rows."""
    schema_exists, table_exists = await inspect_schema_migrations_state(conn, schema)
    applied = (
        await _fetch_applied(conn, quoted_schema) if (schema_exists and table_exists) else set()
    )
    pending = [path for path in migrations if path.name not in applied]

    if not migrations:
        print(f"[dry-run] No SQL migrations found for schema '{schema}'.")
        return 0
    if not schema_exists:
        print(f"[dry-run] Schema '{schema}' does not exist yet (no changes made).")
    elif not table_exists:
        print(
            f"[dry-run] Tracking table '{schema}.schema_migrations' "
            "does not exist yet (no changes made)."
        )

    if not pending:
        print(f"All migrations are already applied in schema '{schema}'.")
        return 0

    for path in pending:
        print(f"[dry-run] Would apply to schema '{schema}': {path.name}")
    return 0


async def apply_migrations_on_connection(
    conn: _AsyncPgConnLike,
    *,
    schema: str,
    migrations: list[Path],
    dry_run: bool = False,
) -> int:
    """Prepare isolated schema and apply pending SQL migrations in filename order."""
    quoted_schema = quote_schema_ident(schema)
    if dry_run:
        return await _dry_run_migrations(
            conn,
            schema=schema,
            quoted_schema=quoted_schema,
            migrations=migrations,
        )

    quoted_schema = await prepare_schema_and_migrations_table(conn, schema)
    applied = await _fetch_applied(conn, quoted_schema)
    pending = [path for path in migrations if path.name not in applied]

    if not pending:
        print(f"All migrations are already applied in schema '{schema}'.")
        return 0

    for path in pending:
        sql = path.read_text(encoding="utf-8")
        async with conn.transaction():  # type: ignore[attr-defined]
            await conn.execute(f"SET LOCAL search_path TO {quoted_schema};")
            await conn.execute(sql)
            await conn.execute(
                f"INSERT INTO {quoted_schema}.schema_migrations (filename) VALUES ($1);",
                path.name,
            )
        print(f"Applied to schema '{schema}': {path.name}")
    return 0


async def run_migrations(
    *,
    migrations_dir: Path,
    list_only: bool = False,
    dry_run: bool = False,
    settings: Settings | None = None,
) -> int:
    cfg = settings or get_settings()
    schema = validate_db_schema(cfg.DB_SCHEMA)
    migrations = discover_migrations(migrations_dir)

    print(f"Schema: {schema}")

    if list_only:
        if not migrations:
            print("No SQL migrations found.")
            return 0
        for path in migrations:
            print(path.name)
        return 0

    if cfg.DATABASE_URL is None or not cfg.DATABASE_URL.get_secret_value().strip():
        if dry_run:
            if not migrations:
                print(f"[dry-run] No SQL migrations found for schema '{schema}'.")
            else:
                print(
                    f"[dry-run] DATABASE_URL not set; discovered migrations for schema '{schema}':"
                )
                for path in migrations:
                    print(f"  - {path.name}")
            return 0
        print("FAIL: DATABASE_URL is not configured.")
        return 1

    dsn = cfg.DATABASE_URL.get_secret_value().strip()
    try:
        conn = await asyncpg.connect(dsn)
    except Exception as exc:
        print(f"FAIL: Could not connect to database ({redact_secrets(str(exc), [dsn])}).")
        return 1

    try:
        return await apply_migrations_on_connection(
            conn,
            schema=schema,
            migrations=migrations,
            dry_run=dry_run,
        )
    except Exception as exc:
        print(f"FAIL: Migration aborted ({redact_secrets(str(exc), [dsn])}).")
        return 1
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply SQL migrations from supabase/migrations/.")
    parser.add_argument("--list", action="store_true", help="List migration files in order.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show pending migrations without applying."
    )
    args = parser.parse_args()

    try:
        exit_code = asyncio.run(
            run_migrations(
                migrations_dir=DEFAULT_MIGRATIONS_DIR,
                list_only=args.list,
                dry_run=args.dry_run,
            )
        )
    except ValueError as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1) from exc
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
