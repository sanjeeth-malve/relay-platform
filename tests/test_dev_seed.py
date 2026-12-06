"""Offline tests for guarded development seed SQL, guards, idempotency, and verification.

Note: All database interactions in this test module use in-memory fake connections;
these tests do not connect to or verify execution on a live PostgreSQL server.
"""

from __future__ import annotations

import copy
import re
import sys
from contextlib import asynccontextmanager

import pytest

import scripts.seed_dev as seed_module
from backend.api.stubs.fixtures import STUB_CLIENT
from backend.auth.dependencies import DEV_ORGANIZATION_ID, DEV_USER_ID
from backend.core.config import Settings, get_settings
from scripts.migrate import DEFAULT_MIGRATIONS_DIR, discover_migrations
from scripts.seed_dev import (
    DEFAULT_SEED_FILE,
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_REVIEWER_USER_ID,
    DEV_SEED_ALLOWED_SCHEMAS,
    EXPECTED_DEV_CLIENT,
    EXPECTED_DEV_PROFILES,
    REQUIRED_MIGRATION_1,
    DevSeedGuardError,
    DevSeedPreflightError,
    DevSeedVerificationError,
    apply_dev_seed_on_connection,
    main,
    preflight_dev_seed,
    run_dev_seed,
    validate_dev_seed_settings,
    verify_dev_seed_state,
)


def _parse_sql_literal(token: str) -> object:
    cleaned = token.strip()
    if cleaned.endswith("::timestamptz"):
        cleaned = cleaned[: -len("::timestamptz")].strip()
    if cleaned == "NULL":
        return None
    if cleaned == "TRUE":
        return True
    if cleaned == "FALSE":
        return False
    if cleaned.startswith("'") and cleaned.endswith("'"):
        return cleaned[1:-1]
    raise ValueError(f"Unsupported SQL literal in dev_seed test parser: {token!r}")


def _extract_insert_tuples(sql: str, table: str) -> list[tuple[object, ...]]:
    pattern = (
        rf"INSERT INTO {table}\s*\([^)]+\)\s*VALUES\s*"
        r"(?P<values>[\s\S]*?)ON CONFLICT \(id\) DO NOTHING;"
    )
    match = re.search(pattern, sql, flags=re.IGNORECASE)
    if match is None:
        return []

    values_block = match.group("values")
    tuples: list[tuple[object, ...]] = []
    in_quote = False
    depth = 0
    current_token: list[str] = []
    current_row: list[object] = []

    i = 0
    while i < len(values_block):
        ch = values_block[i]
        if in_quote:
            current_token.append(ch)
            if ch == "'":
                if i + 1 < len(values_block) and values_block[i + 1] == "'":
                    current_token.append(values_block[i + 1])
                    i += 1
                else:
                    in_quote = False
        elif ch == "'":
            in_quote = True
            current_token.append(ch)
        elif ch == "(":
            depth += 1
            if depth == 1:
                current_token = []
                current_row = []
        elif ch == ")" and depth == 1:
            current_row.append(_parse_sql_literal("".join(current_token)))
            tuples.append(tuple(current_row))
            depth = 0
            current_token = []
        elif ch == "," and depth == 1:
            current_row.append(_parse_sql_literal("".join(current_token)))
            current_token = []
        elif depth == 1:
            current_token.append(ch)
        i += 1

    return tuples


class _FakeSeedConn:
    """In-memory fake asyncpg connection with atomic rollback on exception."""

    def __init__(
        self,
        *,
        schema_exists: bool = True,
        existing_tables: set[str] | None = None,
        applied_migrations: set[str] | None = None,
        clients: dict[str, dict[str, object]] | None = None,
        user_profiles: dict[str, dict[str, object]] | None = None,
    ) -> None:
        self.schema_exists = schema_exists
        self.existing_tables = (
            set(existing_tables)
            if existing_tables is not None
            else {"schema_migrations", "clients", "user_profiles"}
        )
        self.applied_migrations = (
            set(applied_migrations) if applied_migrations is not None else {REQUIRED_MIGRATION_1}
        )
        self.clients: dict[str, dict[str, object]] = copy.deepcopy(clients or {})
        self.user_profiles: dict[str, dict[str, object]] = copy.deepcopy(user_profiles or {})

        self.execute_calls: list[tuple[str, tuple[object, ...]]] = []
        self.fetch_calls: list[tuple[str, tuple[object, ...]]] = []
        self.transactions_started = 0
        self.committed = 0
        self.rolled_back = 0
        self.closed = False

    def _exec_seed_sql(self, sql: str) -> None:
        for row_vals in _extract_insert_tuples(sql, "clients"):
            (
                cid,
                name,
                gstin,
                state_code,
                business_type,
                filing_frequency,
                is_active,
                created_at,
                updated_at,
            ) = row_vals
            cid_str = str(cid)
            if cid_str in self.clients:
                continue
            if gstin is not None and any(
                existing["gstin"] == gstin for existing in self.clients.values()
            ):
                raise RuntimeError(
                    "duplicate key value violates unique constraint uq_clients_gstin_not_null"
                )
            self.clients[cid_str] = {
                "id": cid_str,
                "name": name,
                "gstin": gstin,
                "state_code": state_code,
                "business_type": business_type,
                "filing_frequency": filing_frequency,
                "is_active": is_active,
                "created_at": created_at,
                "updated_at": updated_at,
            }

        for row_vals in _extract_insert_tuples(sql, "user_profiles"):
            (
                uid,
                organization_id,
                role,
                display_name,
                email,
                is_active,
                created_at,
                updated_at,
            ) = row_vals
            uid_str = str(uid)
            if not (
                (role == "client" and organization_id is not None)
                or (role in ("reviewer", "admin") and organization_id is None)
            ):
                raise RuntimeError("chk_user_profiles_role_org_scope violated")
            if organization_id is not None and str(organization_id) not in self.clients:
                raise RuntimeError("user_profiles.organization_id FK violated")
            if uid_str in self.user_profiles:
                continue
            if email is not None and any(
                str(existing["email"]).lower() == str(email).lower()
                for existing in self.user_profiles.values()
                if existing["email"] is not None
            ):
                raise RuntimeError(
                    "duplicate key value violates unique constraint uq_user_profiles_email_not_null"
                )
            self.user_profiles[uid_str] = {
                "id": uid_str,
                "organization_id": organization_id,
                "role": role,
                "display_name": display_name,
                "email": email,
                "is_active": is_active,
                "created_at": created_at,
                "updated_at": updated_at,
            }

    async def execute(self, query: str, *args: object) -> None:
        self.execute_calls.append((query, args))
        if "INSERT INTO" in query:
            self._exec_seed_sql(query)

    async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
        self.fetch_calls.append((query, args))
        if "pg_catalog.pg_namespace" in query:
            if not self.schema_exists:
                return []
            schema_name = str(args[0])
            target_tables = {"schema_migrations", "clients", "user_profiles"}
            present = sorted(self.existing_tables & target_tables)
            if not present:
                return [{"schema_name": schema_name, "table_name": None}]
            return [{"schema_name": schema_name, "table_name": table} for table in present]

        if "information_schema.columns" in query or "information_schema.tables" in query:
            return []

        if "schema_migrations" in query:
            return [{"filename": name} for name in sorted(self.applied_migrations)]

        if "FROM" in query and ".clients" in query:
            cid = str(args[0])
            row = self.clients.get(cid)
            return [copy.deepcopy(row)] if row is not None else []

        if "FROM" in query and ".user_profiles" in query:
            wanted = {str(arg) for arg in args}
            return [
                copy.deepcopy(row)
                for uid, row in sorted(self.user_profiles.items())
                if uid in wanted
            ]

        raise AssertionError(f"Unexpected SQL fetch query in fake conn: {query}")

    @asynccontextmanager
    async def transaction(self):
        self.transactions_started += 1
        clients_snapshot = copy.deepcopy(self.clients)
        profiles_snapshot = copy.deepcopy(self.user_profiles)
        try:
            yield
        except Exception:
            self.clients = clients_snapshot
            self.user_profiles = profiles_snapshot
            self.rolled_back += 1
            raise
        else:
            self.committed += 1

    async def close(self) -> None:
        self.closed = True


def _seed_sql() -> str:
    return DEFAULT_SEED_FILE.read_text(encoding="utf-8")


def _dev_settings() -> Settings:
    return Settings(AUTH_MODE="dev", DB_SCHEMA="relay_sanjeet", _env_file=None)


def test_dev_seed_sql_structure_and_exact_identities() -> None:
    assert DEFAULT_SEED_FILE.is_file()
    assert DEFAULT_SEED_FILE.parent.name == "seeds"
    assert DEFAULT_SEED_FILE not in discover_migrations(DEFAULT_MIGRATIONS_DIR)

    assert set(DEV_SEED_ALLOWED_SCHEMAS) == {
        "relay_sanjeet",
        "relay_dev",
        "relay_test_integration",
    }
    assert str(DEV_ORGANIZATION_ID) == EXPECTED_DEV_CLIENT.id
    assert str(DEV_USER_ID) == DEV_CLIENT_USER_ID
    assert str(STUB_CLIENT.id) == EXPECTED_DEV_CLIENT.id
    assert STUB_CLIENT.name == EXPECTED_DEV_CLIENT.name
    assert STUB_CLIENT.gstin == EXPECTED_DEV_CLIENT.gstin
    assert STUB_CLIENT.state_code == EXPECTED_DEV_CLIENT.state_code
    assert STUB_CLIENT.business_type == EXPECTED_DEV_CLIENT.business_type
    assert STUB_CLIENT.filing_frequency == EXPECTED_DEV_CLIENT.filing_frequency
    assert len({DEV_CLIENT_USER_ID, DEV_REVIEWER_USER_ID, DEV_ADMIN_USER_ID}) == 3

    sql = _seed_sql()
    lowered_all = sql.lower()
    statements_only = "\n".join(
        line for line in lowered_all.splitlines() if not line.lstrip().startswith("--")
    )

    for forbidden in (
        "create table",
        "create schema",
        "drop ",
        "alter ",
        "truncate ",
        "gen_random_uuid",
        "uuid_generate_v4",
        "public.",
        "auth.",
        "relay_sanjeet",
        "relay_lead",
        "relay_demo",
        "do update",
        "insert into documents",
    ):
        assert forbidden not in statements_only

    assert "relay_sanjeet" not in lowered_all
    assert not re.search(r"(?m)^\s*(begin|commit)\s*;", statements_only)
    assert sql.count("ON CONFLICT (id) DO NOTHING;") == 2
    assert "created_at" in statements_only
    assert "updated_at" in statements_only

    client_tuples = _extract_insert_tuples(sql, "clients")
    assert len(client_tuples) == 1
    assert client_tuples[0] == (
        EXPECTED_DEV_CLIENT.id,
        EXPECTED_DEV_CLIENT.name,
        EXPECTED_DEV_CLIENT.gstin,
        EXPECTED_DEV_CLIENT.state_code,
        EXPECTED_DEV_CLIENT.business_type,
        EXPECTED_DEV_CLIENT.filing_frequency,
        True,
        "2026-12-01T00:00:00Z",
        "2026-12-01T00:00:00Z",
    )

    profile_tuples = _extract_insert_tuples(sql, "user_profiles")
    assert len(profile_tuples) == 3
    by_role = {row[2]: row for row in profile_tuples}
    assert set(by_role) == {"client", "reviewer", "admin"}
    assert by_role["client"] == (
        DEV_CLIENT_USER_ID,
        str(DEV_ORGANIZATION_ID),
        "client",
        "Dev Client (Sharma Traders)",
        "dev.client@relay.local",
        True,
        "2026-12-01T00:00:00Z",
        "2026-12-01T00:00:00Z",
    )
    assert by_role["reviewer"] == (
        DEV_REVIEWER_USER_ID,
        None,
        "reviewer",
        "Dev Reviewer",
        "dev.reviewer@relay.local",
        True,
        "2026-12-01T00:00:00Z",
        "2026-12-01T00:00:00Z",
    )
    assert by_role["admin"] == (
        DEV_ADMIN_USER_ID,
        None,
        "admin",
        "Dev Admin",
        "dev.admin@relay.local",
        True,
        "2026-12-01T00:00:00Z",
        "2026-12-01T00:00:00Z",
    )


async def test_guard_rejects_prod_auth_and_unapproved_schemas(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    called = False

    async def _fail_if_called(dsn: str) -> object:
        nonlocal called
        called = True
        raise AssertionError("asyncpg.connect must not be called when guards fail")

    monkeypatch.setattr(seed_module.asyncpg, "connect", _fail_if_called)

    prod_settings = Settings(
        AUTH_MODE="prod",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://user:pw@localhost:5432/db",
        _env_file=None,
    )
    assert await run_dev_seed(settings=prod_settings) == 1
    assert "AUTH_MODE='prod'" in capsys.readouterr().out
    assert await run_dev_seed(dry_run=True, settings=prod_settings) == 1
    assert "AUTH_MODE='prod'" in capsys.readouterr().out

    for bad_schema in ("relay_lead", "relay_demo", "relay_prod", "relay_custom"):
        bad_settings = Settings(
            AUTH_MODE="dev",
            DB_SCHEMA=bad_schema,
            DATABASE_URL="postgresql://user:pw@localhost:5432/db",
            _env_file=None,
        )
        assert await run_dev_seed(settings=bad_settings) == 1
        assert "not allowlisted" in capsys.readouterr().out
        assert await run_dev_seed(dry_run=True, settings=bad_settings) == 1
        assert "not allowlisted" in capsys.readouterr().out

    assert called is False

    with pytest.raises(ValueError, match="forbidden"):
        validate_dev_seed_settings(Settings.model_construct(AUTH_MODE="dev", DB_SCHEMA="public"))
    with pytest.raises(DevSeedGuardError, match="not allowlisted"):
        validate_dev_seed_settings(
            Settings.model_construct(AUTH_MODE="dev", DB_SCHEMA="relay_lead")
        )

    # Direct helper call with settings=None must honor runtime get_settings() AUTH_MODE=prod.
    guard_conn = _FakeSeedConn()
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("AUTH_MODE", "prod")
    monkeypatch.setenv("DB_SCHEMA", "relay_sanjeet")
    get_settings.cache_clear()
    with pytest.raises(DevSeedGuardError, match="AUTH_MODE='prod'"):
        await apply_dev_seed_on_connection(guard_conn, schema="relay_sanjeet")
    assert guard_conn.fetch_calls == []
    assert guard_conn.execute_calls == []
    assert guard_conn.transactions_started == 0

    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("DB_SCHEMA", "relay_sanjeet")
    get_settings.cache_clear()
    assert await apply_dev_seed_on_connection(guard_conn, schema="relay_sanjeet") == 0
    assert guard_conn.committed == 1


async def test_preflight_requires_schema_tables_and_migration_1() -> None:
    conn_no_schema = _FakeSeedConn(schema_exists=False)
    with pytest.raises(DevSeedPreflightError, match="does not exist"):
        await preflight_dev_seed(
            conn_no_schema,
            schema="relay_sanjeet",
            quoted_schema='"relay_sanjeet"',
        )
    assert conn_no_schema.execute_calls == []

    for missing_table in ("schema_migrations", "clients", "user_profiles"):
        present = {"schema_migrations", "clients", "user_profiles"} - {missing_table}
        conn_missing_table = _FakeSeedConn(existing_tables=present)
        with pytest.raises(DevSeedPreflightError, match=missing_table):
            await preflight_dev_seed(
                conn_missing_table,
                schema="relay_sanjeet",
                quoted_schema='"relay_sanjeet"',
            )
        assert conn_missing_table.execute_calls == []

    conn_no_m1 = _FakeSeedConn(applied_migrations=set())
    with pytest.raises(DevSeedPreflightError, match=REQUIRED_MIGRATION_1):
        await preflight_dev_seed(
            conn_no_m1,
            schema="relay_sanjeet",
            quoted_schema='"relay_sanjeet"',
        )
    assert conn_no_m1.execute_calls == []


async def test_apply_dev_seed_is_idempotent_and_preserves_unrelated_rows(
    capsys: pytest.CaptureFixture[str],
) -> None:
    unrelated_client = {
        "id": "99999999-9999-4999-8999-999999999999",
        "name": "Existing Client Co",
        "gstin": None,
        "state_code": "27",
        "business_type": "llp",
        "filing_frequency": "qrmp",
        "is_active": True,
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-11-01T00:00:00Z",
    }
    unrelated_profile = {
        "id": "88888888-8888-4888-8888-888888888888",
        "organization_id": "99999999-9999-4999-8999-999999999999",
        "role": "client",
        "display_name": "Other Client User",
        "email": "other@example.com",
        "is_active": True,
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-11-01T00:00:00Z",
    }
    conn = _FakeSeedConn(
        clients={unrelated_client["id"]: copy.deepcopy(unrelated_client)},
        user_profiles={unrelated_profile["id"]: copy.deepcopy(unrelated_profile)},
    )

    assert (
        await apply_dev_seed_on_connection(conn, schema="relay_sanjeet", settings=_dev_settings())
        == 0
    )
    assert conn.committed == 1
    assert conn.rolled_back == 0
    assert ('SET LOCAL search_path TO "relay_sanjeet";', ()) in conn.execute_calls
    assert set(conn.clients) == {unrelated_client["id"], EXPECTED_DEV_CLIENT.id}
    assert set(conn.user_profiles) == {
        unrelated_profile["id"],
        DEV_CLIENT_USER_ID,
        DEV_REVIEWER_USER_ID,
        DEV_ADMIN_USER_ID,
    }
    assert conn.clients[unrelated_client["id"]] == unrelated_client
    assert conn.user_profiles[unrelated_profile["id"]] == unrelated_profile
    first_snapshot = (copy.deepcopy(conn.clients), copy.deepcopy(conn.user_profiles))

    # Re-run must be idempotent and leave existing + unrelated rows unchanged.
    assert (
        await apply_dev_seed_on_connection(conn, schema="relay_sanjeet", settings=_dev_settings())
        == 0
    )
    assert conn.committed == 2
    assert conn.rolled_back == 0
    assert (conn.clients, conn.user_profiles) == first_snapshot
    assert "Applied and verified dev seed in schema 'relay_sanjeet'" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("name", "Wrong Client Name"),
        ("gstin", "29WRONG1429B1ZS"),
        ("state_code", "27"),
        ("business_type", "llp"),
        ("filing_frequency", "qrmp"),
        ("is_active", False),
    ],
)
async def test_verification_fails_loudly_and_rolls_back_on_client_conflict(
    field: str, bad_value: object
) -> None:
    conflicting_client = {
        "id": EXPECTED_DEV_CLIENT.id,
        "name": EXPECTED_DEV_CLIENT.name,
        "gstin": EXPECTED_DEV_CLIENT.gstin,
        "state_code": EXPECTED_DEV_CLIENT.state_code,
        "business_type": EXPECTED_DEV_CLIENT.business_type,
        "filing_frequency": EXPECTED_DEV_CLIENT.filing_frequency,
        "is_active": EXPECTED_DEV_CLIENT.is_active,
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-11-01T00:00:00Z",
    }
    conflicting_client[field] = bad_value
    conn = _FakeSeedConn(clients={EXPECTED_DEV_CLIENT.id: copy.deepcopy(conflicting_client)})

    with pytest.raises(DevSeedVerificationError, match=field):
        await apply_dev_seed_on_connection(conn, schema="relay_sanjeet", settings=_dev_settings())

    assert conn.rolled_back == 1
    assert conn.committed == 0
    # Transaction rollback must prevent partial user_profiles inserts and preserve existing row.
    assert conn.user_profiles == {}
    assert conn.clients[EXPECTED_DEV_CLIENT.id] == conflicting_client


@pytest.mark.parametrize("profile_idx", [0, 1, 2])
@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("role", "client_mismatch"),
        ("organization_id", "99999999-9999-4999-8999-999999999999"),
        ("display_name", "Tampered User"),
        ("email", "tampered@example.com"),
        ("is_active", False),
    ],
)
async def test_verification_fails_loudly_and_rolls_back_on_profile_conflict(
    profile_idx: int,
    field: str,
    bad_value: object,
) -> None:
    target = EXPECTED_DEV_PROFILES[profile_idx]
    if field == "role":
        bad_value = "admin" if target.role != "admin" else "reviewer"
    conflicting_profile = {
        "id": target.id,
        "organization_id": target.organization_id,
        "role": target.role,
        "display_name": target.display_name,
        "email": target.email,
        "is_active": target.is_active,
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-11-01T00:00:00Z",
    }
    conflicting_profile[field] = bad_value

    conn = _FakeSeedConn(user_profiles={target.id: copy.deepcopy(conflicting_profile)})

    with pytest.raises(DevSeedVerificationError, match=field):
        await apply_dev_seed_on_connection(conn, schema="relay_sanjeet", settings=_dev_settings())

    assert conn.rolled_back == 1
    assert conn.committed == 0
    # Client and other 2 profiles inserted during the failed transaction must be rolled back.
    assert conn.clients == {}
    assert list(conn.user_profiles) == [target.id]
    assert conn.user_profiles[target.id] == conflicting_profile


async def test_verify_dev_seed_state_detects_missing_records() -> None:
    conn = _FakeSeedConn()
    with pytest.raises(DevSeedVerificationError, match="missing after seed"):
        await verify_dev_seed_state(conn, quoted_schema='"relay_sanjeet"')


async def test_dry_run_without_and_with_database_url_and_secret_redaction(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    no_db_settings = Settings(
        AUTH_MODE="dev",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=None,
        _env_file=None,
    )
    assert await run_dev_seed(settings=no_db_settings) == 1
    assert "DATABASE_URL is not configured" in capsys.readouterr().out

    assert await run_dev_seed(dry_run=True, settings=no_db_settings) == 0
    dry_no_db_out = capsys.readouterr().out
    assert "database preflight" in dry_no_db_out
    assert "could not be performed" in dry_no_db_out
    assert "NOT verified" in dry_no_db_out

    # Dry-run with DATABASE_URL runs read-only preflight + diff check with zero writes.
    dsn = "postgresql://postgres:topsecretpw@127.0.0.1:5432/postgres"
    db_settings = Settings(
        AUTH_MODE="dev",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=dsn,
        _env_file=None,
    )
    fake_conn = _FakeSeedConn()

    async def _fake_connect(raw_dsn: str) -> _FakeSeedConn:
        assert raw_dsn == dsn
        return fake_conn

    monkeypatch.setattr(seed_module.asyncpg, "connect", _fake_connect)
    assert await run_dev_seed(dry_run=True, settings=db_settings) == 0
    assert fake_conn.execute_calls == []
    assert fake_conn.transactions_started == 0
    assert fake_conn.closed is True
    dry_db_out = capsys.readouterr().out
    assert "no database writes performed" in dry_db_out
    assert "topsecretpw" not in dry_db_out

    # Conflicting existing record fails loudly even during dry-run without writes.
    conflict_conn = _FakeSeedConn(
        user_profiles={
            DEV_REVIEWER_USER_ID: {
                "id": DEV_REVIEWER_USER_ID,
                "organization_id": str(DEV_ORGANIZATION_ID),
                "role": "reviewer",
                "display_name": "Dev Reviewer",
                "email": "dev.reviewer@relay.local",
                "is_active": True,
            }
        }
    )

    async def _fake_conflict_connect(raw_dsn: str) -> _FakeSeedConn:
        return conflict_conn

    monkeypatch.setattr(seed_module.asyncpg, "connect", _fake_conflict_connect)
    assert await run_dev_seed(dry_run=True, settings=db_settings) == 1
    assert conflict_conn.execute_calls == []
    assert conflict_conn.transactions_started == 0
    assert conflict_conn.closed is True
    assert "conflict" in capsys.readouterr().out

    # Dry-run with missing Migration 1 tracking fails preflight loudly without writes.
    missing_m1_conn = _FakeSeedConn(applied_migrations=set())

    async def _fake_missing_m1_connect(raw_dsn: str) -> _FakeSeedConn:
        return missing_m1_conn

    monkeypatch.setattr(seed_module.asyncpg, "connect", _fake_missing_m1_connect)
    assert await run_dev_seed(dry_run=True, settings=db_settings) == 1
    assert missing_m1_conn.execute_calls == []
    assert missing_m1_conn.transactions_started == 0
    assert missing_m1_conn.closed is True
    assert REQUIRED_MIGRATION_1 in capsys.readouterr().out

    # Connection error redacts password/DSN from output.
    async def _failing_connect(raw_dsn: str) -> _FakeSeedConn:
        raise RuntimeError(f"cannot reach {raw_dsn}")

    monkeypatch.setattr(seed_module.asyncpg, "connect", _failing_connect)
    assert await run_dev_seed(settings=db_settings) == 1
    err_out = capsys.readouterr().out
    assert "topsecretpw" not in err_out
    assert "FAIL: Could not connect to database" in err_out


async def test_secondary_gstin_collision_fails_and_rolls_back() -> None:
    unrelated_client = {
        "id": "99999999-9999-4999-8999-999999999999",
        "name": "Conflicting GSTIN Co",
        "gstin": EXPECTED_DEV_CLIENT.gstin,
        "state_code": "29",
        "business_type": "pvt_ltd",
        "filing_frequency": "monthly",
        "is_active": True,
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-11-01T00:00:00Z",
    }
    conn = _FakeSeedConn(clients={unrelated_client["id"]: copy.deepcopy(unrelated_client)})

    with pytest.raises(RuntimeError, match="uq_clients_gstin_not_null"):
        await apply_dev_seed_on_connection(conn, schema="relay_sanjeet", settings=_dev_settings())

    assert conn.rolled_back == 1
    assert conn.committed == 0
    assert conn.clients == {unrelated_client["id"]: unrelated_client}
    assert conn.user_profiles == {}


@pytest.mark.parametrize(
    "colliding_email",
    [
        "DEV.CLIENT@RELAY.LOCAL",
        "dev.reviewer@relay.local",
        "Dev.Admin@Relay.Local",
    ],
)
async def test_secondary_email_collision_fails_and_rolls_back_earlier_client_insert(
    colliding_email: str,
) -> None:
    unrelated_staff = {
        "id": "77777777-7777-4777-8777-777777777777",
        "organization_id": None,
        "role": "reviewer",
        "display_name": "Existing Staff",
        "email": colliding_email,
        "is_active": True,
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-11-01T00:00:00Z",
    }
    conn = _FakeSeedConn(user_profiles={unrelated_staff["id"]: copy.deepcopy(unrelated_staff)})

    with pytest.raises(RuntimeError, match="uq_user_profiles_email_not_null"):
        await apply_dev_seed_on_connection(conn, schema="relay_sanjeet", settings=_dev_settings())

    assert conn.rolled_back == 1
    assert conn.committed == 0
    # Client inserted earlier in the same transaction must be rolled back completely.
    assert conn.clients == {}
    assert conn.user_profiles == {unrelated_staff["id"]: unrelated_staff}


async def test_dry_run_reports_verified_when_all_records_already_match(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_conn = _FakeSeedConn()
    assert (
        await apply_dev_seed_on_connection(
            seed_conn, schema="relay_sanjeet", settings=_dev_settings()
        )
        == 0
    )
    capsys.readouterr()

    seed_conn.execute_calls.clear()
    seed_conn.fetch_calls.clear()
    seed_conn.transactions_started = 0
    seed_conn.closed = False

    dsn = "postgresql://postgres:topsecretpw@127.0.0.1:5432/postgres"
    db_settings = Settings(
        AUTH_MODE="dev",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL=dsn,
        _env_file=None,
    )

    async def _fake_connect(raw_dsn: str) -> _FakeSeedConn:
        return seed_conn

    monkeypatch.setattr(seed_module.asyncpg, "connect", _fake_connect)
    assert await run_dev_seed(dry_run=True, settings=db_settings) == 0
    assert seed_conn.execute_calls == []
    assert seed_conn.transactions_started == 0
    assert seed_conn.closed is True

    out = capsys.readouterr().out
    assert f"[dry-run] clients[{EXPECTED_DEV_CLIENT.id}] already present and verified." in out
    for profile in EXPECTED_DEV_PROFILES:
        assert (
            f"[dry-run] user_profiles[{profile.id}] (role={profile.role}) "
            "already present and verified." in out
        )
    assert "Would insert" not in out
    assert (
        "[dry-run] Preflight passed for schema 'relay_sanjeet'; no database writes performed."
        in out
    )


def test_cli_main_argument_handling_and_exit_behavior(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    recorded_calls: list[dict[str, object]] = []

    async def _fake_run_dev_seed(
        *,
        seed_file=DEFAULT_SEED_FILE,
        dry_run: bool = False,
        settings: Settings | None = None,
    ) -> int:
        recorded_calls.append({"seed_file": seed_file, "dry_run": dry_run})
        return 0 if dry_run else 1

    monkeypatch.setattr(seed_module, "run_dev_seed", _fake_run_dev_seed)

    monkeypatch.setattr(sys, "argv", ["scripts.seed_dev", "--dry-run"])
    with pytest.raises(SystemExit) as dry_exc:
        main()
    assert dry_exc.value.code == 0

    monkeypatch.setattr(sys, "argv", ["scripts.seed_dev"])
    with pytest.raises(SystemExit) as apply_exc:
        main()
    assert apply_exc.value.code == 1

    assert recorded_calls == [
        {"seed_file": DEFAULT_SEED_FILE, "dry_run": True},
        {"seed_file": DEFAULT_SEED_FILE, "dry_run": False},
    ]

    async def _raising_run_dev_seed(**kwargs: object) -> int:
        raise ValueError("Invalid DB_SCHEMA 'bad'")

    monkeypatch.setattr(seed_module, "run_dev_seed", _raising_run_dev_seed)
    monkeypatch.setattr(sys, "argv", ["scripts.seed_dev"])
    with pytest.raises(SystemExit) as err_exc:
        main()
    assert err_exc.value.code == 1
    assert "FAIL: Invalid DB_SCHEMA 'bad'" in capsys.readouterr().out
