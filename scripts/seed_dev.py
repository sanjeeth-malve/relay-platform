"""Guarded development-only PostgreSQL seed runner for RELAY."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

import asyncpg

from backend.core.config import Settings, get_settings, quote_schema_ident, validate_db_schema
from backend.core.logging import redact_secrets
from backend.db.connection import _parse_asyncpg_url, is_local_db_host

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SEED_FILE = REPO_ROOT / "supabase" / "seeds" / "dev_seed.sql"

# Hardcoded allowlist: only explicitly approved local development schemas may be seeded.
DEV_SEED_ALLOWED_SCHEMAS: frozenset[str] = frozenset(
    {"relay_sanjeet", "relay_dev", "relay_test_integration"}
)

REQUIRED_MIGRATION_1 = "20261202165043_sanjeet_shared_tenancy_and_documents.sql"
REQUIRED_SEED_TABLES: tuple[str, ...] = ("schema_migrations", "clients", "user_profiles")

DEV_ORGANIZATION_ID = "22222222-2222-4222-8222-222222222222"
DEV_CLIENT_USER_ID = "11111111-1111-4111-8111-111111111111"
DEV_REVIEWER_USER_ID = "11111111-1111-4111-8111-111111111112"
DEV_ADMIN_USER_ID = "11111111-1111-4111-8111-111111111113"
DEV_CLIENT_MEMBERSHIP_ID = "33333333-3333-4333-8333-333333333331"
DEV_REVIEWER_MEMBERSHIP_ID = "33333333-3333-4333-8333-333333333332"


@dataclass(frozen=True)
class ExpectedClientSeed:
    """Canonical dev client row expected after seeding."""

    id: str
    name: str
    gstin: str | None
    state_code: str
    business_type: str
    filing_frequency: str
    is_active: bool


@dataclass(frozen=True)
class ExpectedUserProfileSeed:
    """Canonical dev user_profiles row expected after seeding."""

    id: str
    organization_id: str | None
    role: str
    display_name: str | None
    email: str | None
    is_active: bool


EXPECTED_DEV_CLIENT = ExpectedClientSeed(
    id=DEV_ORGANIZATION_ID,
    name="Sharma Traders Pvt Ltd",
    gstin="29AABCS1429B1ZS",
    state_code="29",
    business_type="pvt_ltd",
    filing_frequency="monthly",
    is_active=True,
)

EXPECTED_DEV_PROFILES: tuple[ExpectedUserProfileSeed, ...] = (
    ExpectedUserProfileSeed(
        id=DEV_CLIENT_USER_ID,
        organization_id=DEV_ORGANIZATION_ID,
        role="client",
        display_name="Dev Client (Sharma Traders)",
        email="dev.client@relay.local",
        is_active=True,
    ),
    ExpectedUserProfileSeed(
        id=DEV_REVIEWER_USER_ID,
        organization_id=None,
        role="reviewer",
        display_name="Dev Reviewer",
        email="dev.reviewer@relay.local",
        is_active=True,
    ),
    ExpectedUserProfileSeed(
        id=DEV_ADMIN_USER_ID,
        organization_id=None,
        role="admin",
        display_name="Dev Admin",
        email="dev.admin@relay.local",
        is_active=True,
    ),
)


@dataclass(frozen=True)
class ExpectedMembershipSeed:
    """Canonical dev organization_memberships row expected after seeding."""

    id: str
    user_id: str
    organization_id: str
    role: str
    is_owner: bool
    status: str


EXPECTED_DEV_MEMBERSHIPS: tuple[ExpectedMembershipSeed, ...] = (
    ExpectedMembershipSeed(
        id=DEV_CLIENT_MEMBERSHIP_ID,
        user_id=DEV_CLIENT_USER_ID,
        organization_id=DEV_ORGANIZATION_ID,
        role="client",
        is_owner=True,
        status="active",
    ),
    ExpectedMembershipSeed(
        id=DEV_REVIEWER_MEMBERSHIP_ID,
        user_id=DEV_REVIEWER_USER_ID,
        organization_id=DEV_ORGANIZATION_ID,
        role="reviewer",
        is_owner=False,
        status="active",
    ),
)


class DevSeedError(RuntimeError):
    """Base error for guarded development seed failures."""


class DevSeedGuardError(DevSeedError):
    """Raised when environment auth mode or schema fails dev-only safety guards."""


class DevSeedPreflightError(DevSeedError):
    """Raised when schema, required tables, or Migration 1 tracking record are missing."""


class DevSeedVerificationError(DevSeedError):
    """Raised when seeded rows are missing or conflict with expected field values."""


class _AsyncPgConnLike(Protocol):
    async def execute(self, query: str, *args: object) -> object: ...
    async def fetch(self, query: str, *args: object) -> list[Mapping[str, object]]: ...
    def transaction(self) -> object: ...
    async def close(self) -> None: ...


def validate_dev_seed_settings(settings: Settings) -> tuple[str, str]:
    """Enforce AUTH_MODE=dev and hardcoded non-production DB_SCHEMA allowlist."""
    if settings.AUTH_MODE != "dev":
        raise DevSeedGuardError(
            f"Refusing to run dev seed when AUTH_MODE='{settings.AUTH_MODE}'. "
            "AUTH_MODE must be 'dev'."
        )

    schema = validate_db_schema(settings.DB_SCHEMA)
    if schema not in DEV_SEED_ALLOWED_SCHEMAS:
        allowed = ", ".join(sorted(DEV_SEED_ALLOWED_SCHEMAS))
        raise DevSeedGuardError(
            f"DB_SCHEMA '{schema}' is not allowlisted for dev seeding. Allowed: {allowed}."
        )

    if settings.DATABASE_URL is not None and settings.DATABASE_URL.get_secret_value().strip():
        dsn = settings.DATABASE_URL.get_secret_value().strip()
        try:
            parsed, _, _ = _parse_asyncpg_url(dsn)
        except Exception as exc:
            raise DevSeedGuardError(f"Invalid DATABASE_URL for dev seed: {exc}") from exc
        if not is_local_db_host(parsed.host):
            raise DevSeedGuardError(
                "Refusing to run dev seed against non-local DATABASE_URL host; "
                "only localhost, 127.0.0.1, or ::1 is permitted."
            )
    return schema, quote_schema_ident(schema)


def _normalize_uuid(value: object) -> str | None:
    if value is None:
        return None
    return str(UUID(str(value)))


def _diff_client_row(row: Mapping[str, object]) -> list[str]:
    mismatches: list[str] = []
    if _normalize_uuid(row["id"]) != EXPECTED_DEV_CLIENT.id:
        mismatches.append(f"id={row['id']!r} (expected {EXPECTED_DEV_CLIENT.id!r})")
    for field in ("name", "gstin", "state_code", "business_type", "filing_frequency"):
        actual = row[field]
        expected = getattr(EXPECTED_DEV_CLIENT, field)
        if actual != expected:
            mismatches.append(f"{field}={actual!r} (expected {expected!r})")
    if row["is_active"] is not EXPECTED_DEV_CLIENT.is_active:
        mismatches.append(
            f"is_active={row['is_active']!r} (expected {EXPECTED_DEV_CLIENT.is_active!r})"
        )
    return mismatches


def _diff_profile_row(
    expected: ExpectedUserProfileSeed,
    row: Mapping[str, object],
) -> list[str]:
    mismatches: list[str] = []
    if _normalize_uuid(row["id"]) != expected.id:
        mismatches.append(f"id={row['id']!r} (expected {expected.id!r})")
    actual_org = _normalize_uuid(row["organization_id"])
    if actual_org != expected.organization_id:
        mismatches.append(f"organization_id={actual_org!r} (expected {expected.organization_id!r})")
    for field in ("role", "display_name", "email"):
        actual = row[field]
        expected_val = getattr(expected, field)
        if actual != expected_val:
            mismatches.append(f"{field}={actual!r} (expected {expected_val!r})")
    if row["is_active"] is not expected.is_active:
        mismatches.append(f"is_active={row['is_active']!r} (expected {expected.is_active!r})")
    return mismatches


async def preflight_dev_seed(
    conn: _AsyncPgConnLike,
    *,
    schema: str,
    quoted_schema: str,
) -> None:
    """Verify schema, required Migration 1 tables, and Migration 1 tracking row exist."""
    rows = await conn.fetch(
        """
        SELECT
            n.nspname AS schema_name,
            c.relname AS table_name
        FROM pg_catalog.pg_namespace AS n
        LEFT JOIN pg_catalog.pg_class AS c
            ON c.relnamespace = n.oid
           AND c.relname IN ('schema_migrations', 'clients', 'user_profiles')
           AND c.relkind IN ('r', 'p')
        WHERE n.nspname = $1;
        """,
        schema,
    )
    if not rows:
        raise DevSeedPreflightError(
            f"Target schema '{schema}' does not exist. Run python -m scripts.migrate first."
        )

    existing_tables = {str(row["table_name"]) for row in rows if row["table_name"] is not None}
    missing_tables = [table for table in REQUIRED_SEED_TABLES if table not in existing_tables]
    if missing_tables:
        missing = ", ".join(missing_tables)
        raise DevSeedPreflightError(
            f"Target schema '{schema}' is missing required table(s): {missing}. "
            "Run python -m scripts.migrate first."
        )

    migration_rows = await conn.fetch(f"SELECT filename FROM {quoted_schema}.schema_migrations;")
    applied = {str(row["filename"]) for row in migration_rows}
    if REQUIRED_MIGRATION_1 not in applied:
        raise DevSeedPreflightError(
            f"Required migration '{REQUIRED_MIGRATION_1}' is not recorded in "
            f"'{schema}.schema_migrations'. Run python -m scripts.migrate first."
        )


async def _fetch_seed_records(
    conn: _AsyncPgConnLike,
    *,
    quoted_schema: str,
) -> tuple[Mapping[str, object] | None, dict[str, Mapping[str, object]]]:
    client_rows = await conn.fetch(
        f"""
        SELECT id, name, gstin, state_code, business_type, filing_frequency, is_active
        FROM {quoted_schema}.clients
        WHERE id = $1;
        """,
        EXPECTED_DEV_CLIENT.id,
    )
    client_row = client_rows[0] if client_rows else None

    profile_ids = tuple(profile.id for profile in EXPECTED_DEV_PROFILES)
    profile_rows = await conn.fetch(
        f"""
        SELECT id, organization_id, role, display_name, email, is_active
        FROM {quoted_schema}.user_profiles
        WHERE id IN ($1, $2, $3);
        """,
        *profile_ids,
    )
    profiles_by_id: dict[str, Mapping[str, object]] = {}
    for row in profile_rows:
        norm_id = _normalize_uuid(row["id"])
        if norm_id is not None:
            profiles_by_id[norm_id] = row
    return client_row, profiles_by_id


async def _detect_extended_seed_capabilities(
    conn: _AsyncPgConnLike,
    *,
    schema: str,
) -> tuple[bool, bool]:
    """Detect optional post-Migration-1 columns/tables (owner_user_id, organization_memberships)."""
    col_rows = await conn.fetch(
        """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = $1;
        """,
        schema,
    )
    has_owner_col = any(
        str(r.get("table_name", "")) == "clients"
        and str(r.get("column_name", "")) == "owner_user_id"
        for r in col_rows
        if "table_name" in r and "column_name" in r
    )
    tbl_rows = await conn.fetch(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = $1;
        """,
        schema,
    )
    has_memberships_table = any(
        str(r.get("table_name", "")) == "organization_memberships"
        for r in tbl_rows
        if "table_name" in r
    )
    return has_owner_col, has_memberships_table


def _diff_membership_row(
    expected: ExpectedMembershipSeed,
    row: Mapping[str, object],
) -> list[str]:
    mismatches: list[str] = []
    if _normalize_uuid(row["user_id"]) != expected.user_id:
        mismatches.append(f"user_id={row['user_id']!r} (expected {expected.user_id!r})")
    if _normalize_uuid(row["organization_id"]) != expected.organization_id:
        mismatches.append(
            f"organization_id={row['organization_id']!r} (expected {expected.organization_id!r})"
        )
    if row["role"] != expected.role:
        mismatches.append(f"role={row['role']!r} (expected {expected.role!r})")
    if bool(row["is_owner"]) is not expected.is_owner:
        mismatches.append(f"is_owner={row['is_owner']!r} (expected {expected.is_owner!r})")
    if row["status"] != expected.status:
        mismatches.append(f"status={row['status']!r} (expected {expected.status!r})")
    return mismatches


async def verify_dev_seed_state(
    conn: _AsyncPgConnLike,
    *,
    schema: str | None = None,
    quoted_schema: str,
) -> None:
    """Fail loudly if any expected dev client/profile/membership row is missing or conflicting."""
    client_row, profiles_by_id = await _fetch_seed_records(conn, quoted_schema=quoted_schema)
    issues: list[str] = []

    if client_row is None:
        issues.append(f"clients[{EXPECTED_DEV_CLIENT.id}] missing after seed.")
    else:
        client_mismatches = _diff_client_row(client_row)
        if client_mismatches:
            issues.append(
                f"clients[{EXPECTED_DEV_CLIENT.id}] conflict: {', '.join(client_mismatches)}"
            )

    for expected in EXPECTED_DEV_PROFILES:
        row = profiles_by_id.get(expected.id)
        if row is None:
            issues.append(
                f"user_profiles[{expected.id}] (role={expected.role}) missing after seed."
            )
            continue
        profile_mismatches = _diff_profile_row(expected, row)
        if profile_mismatches:
            issues.append(f"user_profiles[{expected.id}] conflict: {', '.join(profile_mismatches)}")

    if schema is not None:
        has_owner_col, has_memberships_table = await _detect_extended_seed_capabilities(
            conn, schema=schema
        )
        if has_owner_col and client_row is not None:
            owner_rows = await conn.fetch(
                f"SELECT owner_user_id FROM {quoted_schema}.clients WHERE id = $1;",
                EXPECTED_DEV_CLIENT.id,
            )
            if owner_rows:
                actual_owner = _normalize_uuid(owner_rows[0]["owner_user_id"])
                if actual_owner != DEV_CLIENT_USER_ID:
                    issues.append(
                        f"clients[{EXPECTED_DEV_CLIENT.id}].owner_user_id={actual_owner!r} "
                        f"(expected {DEV_CLIENT_USER_ID!r})"
                    )
        if has_memberships_table:
            mem_rows = await conn.fetch(
                f"""
                SELECT id, user_id, organization_id, role, is_owner, status
                FROM {quoted_schema}.organization_memberships
                WHERE organization_id = $1
                  AND user_id IN ($2, $3, $4)
                  AND status IN ('active', 'suspended');
                """,
                EXPECTED_DEV_CLIENT.id,
                DEV_CLIENT_USER_ID,
                DEV_REVIEWER_USER_ID,
                DEV_ADMIN_USER_ID,
            )
            by_user: dict[str, Mapping[str, object]] = {}
            for mrow in mem_rows:
                uid = _normalize_uuid(mrow["user_id"])
                if uid is not None:
                    by_user[uid] = mrow
            if DEV_ADMIN_USER_ID in by_user:
                issues.append(
                    f"organization_memberships[{DEV_ADMIN_USER_ID}] must not exist for dev admin."
                )
            for exp_mem in EXPECTED_DEV_MEMBERSHIPS:
                actual_mem = by_user.get(exp_mem.user_id)
                if actual_mem is None:
                    issues.append(
                        f"organization_memberships[{exp_mem.user_id}] "
                        f"(role={exp_mem.role}) missing after seed."
                    )
                else:
                    mem_mismatches = _diff_membership_row(exp_mem, actual_mem)
                    if mem_mismatches:
                        issues.append(
                            f"organization_memberships[{exp_mem.user_id}] conflict: "
                            f"{', '.join(mem_mismatches)}"
                        )

    if issues:
        raise DevSeedVerificationError("; ".join(issues))


async def _dry_run_dev_seed(
    conn: _AsyncPgConnLike,
    *,
    schema: str,
    quoted_schema: str,
) -> None:
    client_row, profiles_by_id = await _fetch_seed_records(conn, quoted_schema=quoted_schema)
    conflicts: list[str] = []

    if client_row is None:
        print(
            f"[dry-run] Would insert clients[{EXPECTED_DEV_CLIENT.id}] "
            f"({EXPECTED_DEV_CLIENT.name})."
        )
    else:
        mismatches = _diff_client_row(client_row)
        if mismatches:
            conflicts.append(f"clients[{EXPECTED_DEV_CLIENT.id}] conflict: {', '.join(mismatches)}")
        else:
            print(f"[dry-run] clients[{EXPECTED_DEV_CLIENT.id}] already present and verified.")

    for expected in EXPECTED_DEV_PROFILES:
        row = profiles_by_id.get(expected.id)
        if row is None:
            print(f"[dry-run] Would insert user_profiles[{expected.id}] (role={expected.role}).")
            continue
        mismatches = _diff_profile_row(expected, row)
        if mismatches:
            conflicts.append(f"user_profiles[{expected.id}] conflict: {', '.join(mismatches)}")
        else:
            print(
                f"[dry-run] user_profiles[{expected.id}] (role={expected.role}) "
                "already present and verified."
            )

    has_owner_col, has_memberships_table = await _detect_extended_seed_capabilities(
        conn, schema=schema
    )
    if has_owner_col and client_row is not None:
        owner_rows = await conn.fetch(
            f"SELECT owner_user_id FROM {quoted_schema}.clients WHERE id = $1;",
            EXPECTED_DEV_CLIENT.id,
        )
        if owner_rows:
            actual_owner = _normalize_uuid(owner_rows[0]["owner_user_id"])
            if actual_owner is None:
                print(
                    f"[dry-run] Would set clients[{EXPECTED_DEV_CLIENT.id}].owner_user_id "
                    f"to {DEV_CLIENT_USER_ID}."
                )
            elif actual_owner != DEV_CLIENT_USER_ID:
                conflicts.append(
                    f"clients[{EXPECTED_DEV_CLIENT.id}].owner_user_id={actual_owner!r} "
                    f"(expected {DEV_CLIENT_USER_ID!r})"
                )

    if has_memberships_table:
        mem_rows = await conn.fetch(
            f"""
            SELECT id, user_id, organization_id, role, is_owner, status
            FROM {quoted_schema}.organization_memberships
            WHERE organization_id = $1
              AND user_id IN ($2, $3, $4)
              AND status IN ('active', 'suspended');
            """,
            EXPECTED_DEV_CLIENT.id,
            DEV_CLIENT_USER_ID,
            DEV_REVIEWER_USER_ID,
            DEV_ADMIN_USER_ID,
        )
        by_user = {
            _normalize_uuid(r["user_id"]): r
            for r in mem_rows
            if _normalize_uuid(r["user_id"]) is not None
        }
        if DEV_ADMIN_USER_ID in by_user:
            conflicts.append(
                f"organization_memberships[{DEV_ADMIN_USER_ID}] conflict: admin membership exists."
            )
        for exp_mem in EXPECTED_DEV_MEMBERSHIPS:
            actual_mem = by_user.get(exp_mem.user_id)
            if actual_mem is None:
                print(
                    f"[dry-run] Would insert organization_memberships[{exp_mem.id}] "
                    f"(user={exp_mem.user_id}, role={exp_mem.role})."
                )
            else:
                mismatches = _diff_membership_row(exp_mem, actual_mem)
                if mismatches:
                    conflicts.append(
                        f"organization_memberships[{exp_mem.user_id}] conflict: "
                        f"{', '.join(mismatches)}"
                    )
                else:
                    print(
                        f"[dry-run] organization_memberships[{exp_mem.user_id}] "
                        f"(role={exp_mem.role}) already present and verified."
                    )

    if conflicts:
        raise DevSeedVerificationError("; ".join(conflicts))
    print(f"[dry-run] Preflight passed for schema '{schema}'; no database writes performed.")


async def apply_dev_seed_on_connection(
    conn: _AsyncPgConnLike,
    *,
    schema: str,
    seed_file: Path = DEFAULT_SEED_FILE,
    dry_run: bool = False,
    settings: Settings | None = None,
) -> int:
    """Run preflight, and either preview read-only or atomically apply and verify dev seed."""
    cfg = settings if settings is not None else get_settings()
    validated_schema, quoted_schema = validate_dev_seed_settings(cfg)
    if validated_schema != schema:
        raise DevSeedGuardError(
            f"Settings DB_SCHEMA '{validated_schema}' does not match target '{schema}'."
        )
    if not seed_file.is_file():
        raise DevSeedError(f"Seed file not found: {seed_file}")

    await preflight_dev_seed(conn, schema=validated_schema, quoted_schema=quoted_schema)
    if dry_run:
        await _dry_run_dev_seed(conn, schema=validated_schema, quoted_schema=quoted_schema)
        return 0

    has_owner_col, has_memberships_table = await _detect_extended_seed_capabilities(
        conn, schema=validated_schema
    )
    seed_sql = seed_file.read_text(encoding="utf-8")
    async with conn.transaction():  # type: ignore[attr-defined]
        await conn.execute(f"SET LOCAL search_path TO {quoted_schema};")
        await conn.execute(seed_sql)
        if has_owner_col:
            await conn.execute(
                f"""
                UPDATE {quoted_schema}.clients
                SET owner_user_id = $1
                WHERE id = $2 AND owner_user_id IS NULL;
                """,
                DEV_CLIENT_USER_ID,
                EXPECTED_DEV_CLIENT.id,
            )
        if has_memberships_table:
            for exp_mem in EXPECTED_DEV_MEMBERSHIPS:
                await conn.execute(
                    f"""
                    INSERT INTO {quoted_schema}.organization_memberships (
                        id,
                        user_id,
                        organization_id,
                        role,
                        is_owner,
                        status,
                        granted_by,
                        created_at,
                        updated_at,
                        revoked_at
                    )
                    VALUES (
                        $1,
                        $2,
                        $3,
                        $4,
                        $5,
                        $6,
                        NULL,
                        '2026-12-01T00:00:00Z'::timestamptz,
                        '2026-12-01T00:00:00Z'::timestamptz,
                        NULL
                    )
                    ON CONFLICT DO NOTHING;
                    """,
                    exp_mem.id,
                    exp_mem.user_id,
                    exp_mem.organization_id,
                    exp_mem.role,
                    exp_mem.is_owner,
                    exp_mem.status,
                )
        await verify_dev_seed_state(conn, schema=validated_schema, quoted_schema=quoted_schema)

    print(
        f"Applied and verified dev seed in schema '{validated_schema}': "
        f"1 client, {len(EXPECTED_DEV_PROFILES)} user_profiles"
        + (
            f", {len(EXPECTED_DEV_MEMBERSHIPS)} organization_memberships."
            if has_memberships_table
            else "."
        )
    )
    return 0


async def run_dev_seed(
    *,
    seed_file: Path = DEFAULT_SEED_FILE,
    dry_run: bool = False,
    settings: Settings | None = None,
) -> int:
    """Validate dev-only guards and execute or preview the guarded development seed."""
    cfg = settings or get_settings()
    try:
        schema, quoted_schema = validate_dev_seed_settings(cfg)
    except (DevSeedError, ValueError) as exc:
        print(f"FAIL: {exc}")
        return 1

    print(f"Schema: {schema}")

    if not seed_file.is_file():
        print(f"FAIL: Seed file not found: {seed_file}")
        return 1

    if cfg.DATABASE_URL is None or not cfg.DATABASE_URL.get_secret_value().strip():
        if dry_run:
            print(
                "[dry-run] DATABASE_URL is not set; database preflight (schema existence, "
                "Migration 1 tracking record, required tables, and existing records) "
                f"for '{schema}' could not be performed. Target readiness is NOT verified."
            )
            return 0
        print("FAIL: DATABASE_URL is not configured.")
        return 1

    raw_dsn = cfg.DATABASE_URL.get_secret_value().strip()
    dsn = (
        "postgresql://" + raw_dsn[len("postgresql+asyncpg://") :]
        if raw_dsn.startswith("postgresql+asyncpg://")
        else raw_dsn
    )
    secrets = [*cfg.secret_values(), raw_dsn, dsn]
    try:
        conn = await asyncpg.connect(dsn)
    except Exception as exc:
        print(f"FAIL: Could not connect to database ({redact_secrets(str(exc), secrets)}).")
        return 1

    try:
        return await apply_dev_seed_on_connection(
            conn,
            schema=schema,
            seed_file=seed_file,
            dry_run=dry_run,
            settings=cfg,
        )
    except Exception as exc:
        print(f"FAIL: Dev seed aborted ({redact_secrets(str(exc), secrets)}).")
        return 1
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply guarded development-only seed data from supabase/seeds/dev_seed.sql."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate guards and preflight without executing writes.",
    )
    args = parser.parse_args()

    try:
        exit_code = asyncio.run(
            run_dev_seed(
                seed_file=DEFAULT_SEED_FILE,
                dry_run=args.dry_run,
            )
        )
    except ValueError as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1) from exc
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
