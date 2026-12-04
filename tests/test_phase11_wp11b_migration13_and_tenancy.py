"""Offline static migration, constraint, and tenancy membership tests for Migration 13 (CR-012)."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from backend.core.errors import BadRequestError, ForbiddenError
from backend.db.documents import clients_table, user_profiles_table
from backend.db.tenancy import (
    get_client_summary_by_id,
    list_authorized_organizations_for_staff,
    parse_organization_id_header,
    resolve_authorized_organization_for_actor,
    staff_organization_memberships_table,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.shared.enums import Role
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
    validate_migration_filename,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

EXPECTED_MIGRATION_13 = "20261204073500_sanjeet_staff_organization_memberships.sql"

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
REVIEWER_1 = UUID("11111111-1111-4111-8111-111111111112")
ADMIN_1 = UUID("11111111-1111-4111-8111-111111111113")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _migration_13_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_13).read_text(encoding="utf-8")


class _IncrementalFakeConn:
    def __init__(self, *, initially_applied: set[str]) -> None:
        self._applied = set(initially_applied)
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, *args: Any) -> str:
        self.executed.append((query, args))
        return "OK"

    async def fetch(self, query: str, *args: Any) -> list[dict[str, str]]:
        self.executed.append((query, args))
        return [{"filename": name} for name in sorted(self._applied)]

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any]:
        self.executed.append((query, args))
        return {"locked": True}

    def transaction(self) -> Any:
        conn = self

        class _Tx:
            async def __aenter__(self) -> _IncrementalFakeConn:
                return conn

            async def __aexit__(self, *_exc: object) -> None:
                pass

        return _Tx()

    async def close(self) -> None:
        pass


def test_migration_13_static_ddl_and_governance_invariants() -> None:
    validate_migration_filename(EXPECTED_MIGRATION_13)
    discovered = [p.name for p in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    assert EXPECTED_MIGRATION_13 in discovered
    assert discovered.index(EXPECTED_MIGRATION_13) == 12

    sql = _migration_13_sql()
    upper = sql.upper()
    for forbidden in (
        "CREATE SCHEMA",
        "DROP TABLE",
        "DROP SCHEMA",
        "GEN_RANDOM_UUID()",
        "INSERT INTO",
        "CREATE TRIGGER",
        "RELAY_SANJEET.",
        "PUBLIC.",
        "RELAY_TEST_INTEGRATION.",
    ):
        assert forbidden not in upper, f"Forbidden construct '{forbidden}' found in Migration 13."

    created_tables = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created_tables == ["staff_organization_memberships"]
    for col in (
        "id UUID PRIMARY KEY",
        "user_id UUID NOT NULL",
        "staff_role TEXT NOT NULL",
        "organization_id UUID NOT NULL",
        "is_active BOOLEAN NOT NULL",
        "granted_by UUID NULL",
        "created_at TIMESTAMPTZ NOT NULL",
        "updated_at TIMESTAMPTZ NOT NULL",
        "UNIQUE (user_id, organization_id)",
        "CHECK (staff_role IN ('reviewer', 'admin'))",
        "FOREIGN KEY (user_id, staff_role)",
        "REFERENCES user_profiles (id, role)",
    ):
        assert col in sql


async def test_migration_13_incremental_runner_applies_cleanly_on_fake_conn(monkeypatch) -> None:
    all_files = [p.name for p in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    prior_12 = {
        name for name in all_files if name != EXPECTED_MIGRATION_13 and name < EXPECTED_MIGRATION_13
    }
    migrations_through_13 = [
        p for p in discover_migrations(DEFAULT_MIGRATIONS_DIR) if p.name <= EXPECTED_MIGRATION_13
    ]
    conn = _IncrementalFakeConn(initially_applied=prior_12)

    async def _fake_connect(_dsn: str) -> _IncrementalFakeConn:
        return conn

    monkeypatch.setattr("scripts.migrate.asyncpg.connect", _fake_connect)
    rc = await apply_migrations_on_connection(
        conn,
        schema="relay_sanjeet",
        migrations=migrations_through_13,
        dry_run=False,
    )
    assert rc == 0
    applied_inserts = [args for q, args in conn.executed if "INSERT INTO" in q]
    assert applied_inserts == [(EXPECTED_MIGRATION_13,)]

    # Already-applied idempotent re-run applies nothing
    conn_all = _IncrementalFakeConn(initially_applied=set(all_files))
    rc2 = await apply_migrations_on_connection(
        conn_all,
        schema="relay_sanjeet",
        migrations=discover_migrations(DEFAULT_MIGRATIONS_DIR),
        dry_run=False,
    )
    assert rc2 == 0
    assert [args for q, args in conn_all.executed if "INSERT INTO" in q] == []


def test_migration_13_sqlite_fk_and_check_constraints_reject_clients_and_self_grants() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        session.conn.executescript(_convert_ddl_for_sqlite(_migration_13_sql()))
        now = datetime.now(UTC).isoformat()

        session.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (str(ORG_A), "Org A", _gstin("29AABCS1429B1Z"), "29", "pvt_ltd", "monthly", now, now),
        )
        session.conn.executemany(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, is_active, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 1, ?, ?)",
            [
                (str(CLIENT_A), str(ORG_A), "client", "Client A", now, now),
                (str(REVIEWER_1), None, "reviewer", "Reviewer 1", now, now),
                (str(ADMIN_1), None, "admin", "Admin 1", now, now),
            ],
        )

        # Client CANNOT receive a staff membership row
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute(
                "INSERT INTO staff_organization_memberships (id, user_id, staff_role, "
                "organization_id, is_active, granted_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                (str(uuid4()), str(CLIENT_A), "client", str(ORG_A), str(ADMIN_1), now, now),
            )
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute(
                "INSERT INTO staff_organization_memberships (id, user_id, staff_role, "
                "organization_id, is_active, granted_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                (str(uuid4()), str(CLIENT_A), "reviewer", str(ORG_A), str(ADMIN_1), now, now),
            )

        # Self-grant rejected
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute(
                "INSERT INTO staff_organization_memberships (id, user_id, staff_role, "
                "organization_id, is_active, granted_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                (str(uuid4()), str(ADMIN_1), "admin", str(ORG_A), str(ADMIN_1), now, now),
            )

        # Valid reviewer membership succeeds; duplicate (user_id, organization_id) fails
        session.conn.execute(
            "INSERT INTO staff_organization_memberships (id, user_id, staff_role, "
            "organization_id, is_active, granted_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
            (str(uuid4()), str(REVIEWER_1), "reviewer", str(ORG_A), str(ADMIN_1), now, now),
        )
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute(
                "INSERT INTO staff_organization_memberships (id, user_id, staff_role, "
                "organization_id, is_active, granted_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                (str(uuid4()), str(REVIEWER_1), "reviewer", str(ORG_A), str(ADMIN_1), now, now),
            )

        # Changing user_profiles.role away from reviewer while membership exists fails FK
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute(
                "UPDATE user_profiles SET role = 'client', organization_id = ? WHERE id = ?",
                (str(ORG_A), str(REVIEWER_1)),
            )
    finally:
        session.conn.close()


async def test_tenancy_repository_enforces_explicit_memberships_and_no_global_admin() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        session.conn.executescript(_convert_ddl_for_sqlite(_migration_13_sql()))
        now = datetime.now(UTC)

        await session.execute(
            clients_table.insert().values(
                [
                    {
                        "id": ORG_A,
                        "name": "Alpha Manufacturing",
                        "gstin": _gstin("29AABCS1429B1Z"),
                        "state_code": "29",
                        "business_type": "pvt_ltd",
                        "filing_frequency": "monthly",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": ORG_B,
                        "name": "Beta Logistics",
                        "gstin": _gstin("27AAACB1234F1Z"),
                        "state_code": "27",
                        "business_type": "llp",
                        "filing_frequency": "monthly",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )
        await session.execute(
            user_profiles_table.insert().values(
                [
                    {
                        "id": CLIENT_A,
                        "organization_id": ORG_A,
                        "role": Role.client.value,
                        "display_name": "Client A",
                        "is_active": True,
                    },
                    {
                        "id": REVIEWER_1,
                        "organization_id": None,
                        "role": Role.reviewer.value,
                        "display_name": "Reviewer 1",
                        "is_active": True,
                    },
                    {
                        "id": ADMIN_1,
                        "organization_id": None,
                        "role": Role.admin.value,
                        "display_name": "Admin 1",
                        "is_active": True,
                    },
                ]
            )
        )
        rev_membership_id = uuid4()
        await session.execute(
            staff_organization_memberships_table.insert().values(
                [
                    {
                        "id": rev_membership_id,
                        "user_id": REVIEWER_1,
                        "staff_role": Role.reviewer.value,
                        "organization_id": ORG_A,
                        "is_active": True,
                        "granted_by": ADMIN_1,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": uuid4(),
                        "user_id": ADMIN_1,
                        "staff_role": Role.admin.value,
                        "organization_id": ORG_A,
                        "is_active": True,
                        "granted_by": None,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )
        await session.commit()

        # Header validation
        with pytest.raises(BadRequestError):
            parse_organization_id_header(None)
        with pytest.raises(BadRequestError):
            parse_organization_id_header("not-a-uuid")
        assert parse_organization_id_header(f"  {ORG_A} ") == ORG_A

        # Client locked to own organization; cross-org override header rejected with 403
        resolved_client = await resolve_authorized_organization_for_actor(
            session,
            user_id=CLIENT_A,
            role=Role.client,
            profile_organization_id=ORG_A,
            header_organization_id=None,
        )
        assert resolved_client.id == ORG_A
        with pytest.raises(ForbiddenError):
            await resolve_authorized_organization_for_actor(
                session,
                user_id=CLIENT_A,
                role=Role.client,
                profile_organization_id=ORG_A,
                header_organization_id=str(ORG_B),
            )

        # Reviewer accesses authorized Org A, denied unauthorized Org B, fails on missing header
        rev_org = await resolve_authorized_organization_for_actor(
            session,
            user_id=REVIEWER_1,
            role=Role.reviewer,
            profile_organization_id=None,
            header_organization_id=str(ORG_A),
        )
        assert rev_org.id == ORG_A
        with pytest.raises(ForbiddenError):
            await resolve_authorized_organization_for_actor(
                session,
                user_id=REVIEWER_1,
                role=Role.reviewer,
                profile_organization_id=None,
                header_organization_id=str(ORG_B),
            )
        with pytest.raises(BadRequestError):
            await resolve_authorized_organization_for_actor(
                session,
                user_id=REVIEWER_1,
                role=Role.reviewer,
                profile_organization_id=None,
                header_organization_id=None,
            )

        # Admin ALSO requires explicit active membership — NO implicit global access to Org B
        adm_org = await resolve_authorized_organization_for_actor(
            session,
            user_id=ADMIN_1,
            role=Role.admin,
            profile_organization_id=None,
            header_organization_id=str(ORG_A),
        )
        assert adm_org.id == ORG_A
        with pytest.raises(ForbiddenError):
            await resolve_authorized_organization_for_actor(
                session,
                user_id=ADMIN_1,
                role=Role.admin,
                profile_organization_id=None,
                header_organization_id=str(ORG_B),
            )

        # Authorized listing discloses only Org A (never Org B)
        rev_orgs = await list_authorized_organizations_for_staff(
            session, user_id=REVIEWER_1, expected_role=Role.reviewer
        )
        assert [c.id for c in rev_orgs] == [ORG_A]
        adm_orgs = await list_authorized_organizations_for_staff(
            session, user_id=ADMIN_1, expected_role=Role.admin
        )
        assert [c.id for c in adm_orgs] == [ORG_A]

        # Revoking membership blocks immediately without deleting rows
        await session.execute(
            sa.update(staff_organization_memberships_table)
            .where(staff_organization_memberships_table.c.id == rev_membership_id)
            .values(is_active=False)
        )
        await session.commit()
        with pytest.raises(ForbiddenError):
            await resolve_authorized_organization_for_actor(
                session,
                user_id=REVIEWER_1,
                role=Role.reviewer,
                profile_organization_id=None,
                header_organization_id=str(ORG_A),
            )
        assert (
            await list_authorized_organizations_for_staff(
                session, user_id=REVIEWER_1, expected_role=Role.reviewer
            )
            == []
        )

        # Client summary lookup from DB
        fetched_client = await get_client_summary_by_id(session, organization_id=ORG_A)
        assert fetched_client is not None and fetched_client.name == "Alpha Manufacturing"
    finally:
        await session.close()
