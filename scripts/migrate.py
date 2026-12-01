"""Apply plain SQL migrations from supabase/migrations/ using asyncpg."""

from __future__ import annotations

import argparse
import asyncio
import re
from pathlib import Path

import asyncpg

from backend.core.config import get_settings
from backend.core.logging import redact_secrets

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MIGRATIONS_DIR = REPO_ROOT / "supabase" / "migrations"

MIGRATION_FILENAME_RE = re.compile(
    r"^(?P<timestamp>\d{14})_(?P<owner>[a-z0-9-]+)_(?P<domain>[a-z0-9-]+)_(?P<description>[a-z0-9_]+)\.sql$"
)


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


async def _ensure_schema_migrations(conn: asyncpg.Connection) -> None:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            filename TEXT PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )


async def _fetch_applied(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT filename FROM schema_migrations;")
    return {str(row["filename"]) for row in rows}


async def run_migrations(
    *,
    migrations_dir: Path,
    list_only: bool = False,
    dry_run: bool = False,
) -> int:
    migrations = discover_migrations(migrations_dir)

    if list_only:
        if not migrations:
            print("No SQL migrations found.")
            return 0
        for path in migrations:
            print(path.name)
        return 0

    settings = get_settings()
    if settings.DATABASE_URL is None or not settings.DATABASE_URL.get_secret_value().strip():
        if dry_run:
            if not migrations:
                print("[dry-run] No SQL migrations found.")
            else:
                print("[dry-run] DATABASE_URL not set; discovered migrations:")
                for path in migrations:
                    print(f"  - {path.name}")
            return 0
        print("FAIL: DATABASE_URL is not configured.")
        return 1

    dsn = settings.DATABASE_URL.get_secret_value().strip()
    try:
        conn = await asyncpg.connect(dsn)
    except Exception as exc:
        print(f"FAIL: Could not connect to database ({redact_secrets(str(exc), [dsn])}).")
        return 1

    try:
        await _ensure_schema_migrations(conn)
        applied = await _fetch_applied(conn)
        pending = [path for path in migrations if path.name not in applied]

        if not pending:
            print("All migrations are already applied.")
            return 0

        for path in pending:
            if dry_run:
                print(f"[dry-run] Would apply: {path.name}")
                continue
            sql = path.read_text(encoding="utf-8")
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (filename) VALUES ($1);",
                    path.name,
                )
            print(f"Applied: {path.name}")
    except Exception as exc:
        print(f"FAIL: Migration aborted ({redact_secrets(str(exc), [dsn])}).")
        return 1
    finally:
        await conn.close()

    return 0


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
