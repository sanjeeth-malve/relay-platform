"""Comprehensive Phase 1 tests for identity, organization_memberships, ownership, and backfill."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    AuthContext,
    VerifiedJwtIdentity,
    _resolve_prod_auth_context,
    require_client_membership,
    require_ops_access,
    require_owner_membership,
    require_reviewer_membership,
    resolve_organization_access_context,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import ConflictError, ForbiddenError
from backend.db.memberships import (
    backfill_organization_memberships,
    check_ownership_consistency,
    create_organization_membership,
    list_authorized_organizations_by_membership,
    list_user_memberships,
    organization_memberships_table,
    revoke_organization_membership,
    suspend_organization_membership,
    transfer_organization_ownership,
    verify_organization_membership,
)
from backend.db.onboarding import reconcile_onboarding_recovery
from backend.db.session import get_db_session
from backend.db.tenancy import (
    list_authorized_organizations_for_staff,
    verify_staff_org_membership,
)
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import (
    BusinessRole,
    MembershipCollection,
    MembershipStatus,
    WorkspaceType,
)
from backend.schemas.shared.enums import Role
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
    validate_migration_filename,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

EXPECTED_MIGRATION_16 = "20261205180000_sanjeet_identity_and_organization_memberships.sql"

ORG_A = UUID("22222222-2222-4222-8222-222222222201")
ORG_B = UUID("22222222-2222-4222-8222-222222222202")
ORG_C = UUID("22222222-2222-4222-8222-222222222203")

USER_CLIENT_A = UUID("11111111-1111-4111-8111-111111111101")
USER_CLIENT_A2 = UUID("11111111-1111-4111-8111-111111111102")
USER_REVIEWER = UUID("11111111-1111-4111-8111-111111111103")
USER_ADMIN = UUID("11111111-1111-4111-8111-111111111104")
USER_UNASSIGNED = UUID("11111111-1111-4111-8111-111111111105")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _migration_sql(filename: str) -> str:
    return (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8")


def _new_phase1_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        EXPECTED_MIGRATION_16,
    ):
        session.conn.executescript(_convert_ddl_for_sqlite(_migration_sql(mig)))
    return session


def _seed_orgs_and_users(session: SqliteAsyncSession) -> None:
    now = datetime.now(UTC).isoformat()
    session.conn.executemany(
        "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        [
            (str(ORG_A), "Org A", _gstin("29AABCA1000A1Z"), "29", "pvt_ltd", "monthly", now, now),
            (str(ORG_B), "Org B", _gstin("29AABCB2000B1Z"), "29", "pvt_ltd", "monthly", now, now),
            (str(ORG_C), "Org C", _gstin("29AABCC3000C1Z"), "29", "pvt_ltd", "monthly", now, now),
        ],
    )
    session.conn.executemany(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, is_active, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
        [
            (str(USER_CLIENT_A), str(ORG_A), "client", "Client A", "client.a@relay.test", now, now),
            (
                str(USER_CLIENT_A2),
                str(ORG_A),
                "client",
                "Client A2",
                "client.a2@relay.test",
                now,
                now,
            ),
            (str(USER_REVIEWER), None, "reviewer", "Reviewer 1", "reviewer@relay.test", now, now),
            (str(USER_ADMIN), None, "admin", "Legacy Admin", "admin@relay.test", now, now),
            (
                str(USER_UNASSIGNED),
                None,
                "reviewer",
                "Unassigned User",
                "unassigned@relay.test",
                now,
                now,
            ),
        ],
    )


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


# ---------------------------------------------------------------------------
# Migration 16 Static, Incremental & Constraint Tests
# ---------------------------------------------------------------------------


def test_migration_16_static_ddl_and_governance_invariants() -> None:
    validate_migration_filename(EXPECTED_MIGRATION_16)
    discovered = [p.name for p in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    assert EXPECTED_MIGRATION_16 in discovered
    assert discovered.index(EXPECTED_MIGRATION_16) >= 15

    sql = _migration_sql(EXPECTED_MIGRATION_16)
    upper = sql.upper()
    for forbidden in (
        "CREATE SCHEMA",
        "DROP TABLE",
        "DROP SCHEMA",
        "DROP COLUMN",
        "GEN_RANDOM_UUID()",
        "CREATE TRIGGER",
        "RELAY_SANJEET.",
        "PUBLIC.",
        "RELAY_PROD.",
    ):
        assert forbidden not in upper, f"Forbidden construct '{forbidden}' found in Migration 16."

    created_tables = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created_tables == ["organization_memberships"]
    for snippet in (
        "CHECK (role IN ('client', 'reviewer'))",
        "CHECK (status IN ('active', 'suspended', 'revoked'))",
        "CHECK ((is_owner = FALSE) OR (role = 'client'))",
        "uq_org_memberships_user_org_current",
        "uq_org_memberships_one_client_per_user",
        "uq_org_memberships_one_owner_per_org",
    ):
        assert snippet in sql


async def test_migration_16_incremental_runner_and_idempotency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    all_files = [p.name for p in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    prior = {name for name in all_files if name < EXPECTED_MIGRATION_16}
    conn = _IncrementalFakeConn(initially_applied=prior)

    rc = await apply_migrations_on_connection(
        conn,
        schema="relay_sanjeet",
        migrations=[
            m
            for m in discover_migrations(DEFAULT_MIGRATIONS_DIR)
            if m.name <= EXPECTED_MIGRATION_16
        ],
        dry_run=False,
    )
    assert rc == 0
    applied_inserts = [
        args for q, args in conn.executed if "schema_migrations" in q and "INSERT INTO" in q
    ]
    assert applied_inserts == [(EXPECTED_MIGRATION_16,)]

    conn_repeat = _IncrementalFakeConn(initially_applied=set(all_files))
    rc2 = await apply_migrations_on_connection(
        conn_repeat,
        schema="relay_sanjeet",
        migrations=discover_migrations(DEFAULT_MIGRATIONS_DIR),
        dry_run=False,
    )
    assert rc2 == 0
    assert [
        args for q, args in conn_repeat.executed if "schema_migrations" in q and "INSERT INTO" in q
    ] == []


def test_migration_16_sqlite_constraints_and_document_fk_compatibility() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)
        now = datetime.now(UTC).isoformat()

        # Admin role CANNOT be inserted into organization_memberships
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute(
                "INSERT INTO organization_memberships (id, user_id, organization_id, role, "
                "is_owner, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'admin', 0, 'active', ?, ?)",
                (str(uuid4()), str(USER_ADMIN), str(ORG_A), now, now),
            )

        # Reviewer CANNOT have is_owner = 1
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute(
                "INSERT INTO organization_memberships (id, user_id, organization_id, role, "
                "is_owner, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'reviewer', 1, 'active', ?, ?)",
                (str(uuid4()), str(USER_REVIEWER), str(ORG_A), now, now),
            )

        # Existing documents composite uploader FKs (client & staff) remain valid
        session.conn.execute(
            "INSERT INTO documents (id, organization_id, client_uploaded_by, "
            "client_uploader_role, kind, status, storage_path, original_filename, "
            "content_type, size_bytes, created_at, updated_at) "
            "VALUES (?, ?, ?, 'client', 'invoice', 'uploaded', ?, 'inv.pdf', "
            "'application/pdf', 120, ?, ?)",
            (str(uuid4()), str(ORG_A), str(USER_CLIENT_A), f"{ORG_A}/inv1.pdf", now, now),
        )
        session.conn.execute(
            "INSERT INTO documents (id, organization_id, staff_uploaded_by, "
            "staff_uploader_role, kind, status, storage_path, original_filename, "
            "content_type, size_bytes, created_at, updated_at) "
            "VALUES (?, ?, ?, 'reviewer', 'invoice', 'uploaded', ?, 'inv2.pdf', "
            "'application/pdf', 120, ?, ?)",
            (str(uuid4()), str(ORG_A), str(USER_REVIEWER), f"{ORG_A}/inv2.pdf", now, now),
        )
    finally:
        session.conn.close()


# ---------------------------------------------------------------------------
# Identity, Membership, and Ownership Tests
# ---------------------------------------------------------------------------


async def test_identity_models_client_reviewer_and_dual_role() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)

        # Client-only user in ORG_A
        m_client = await create_organization_membership(
            session,
            user_id=USER_CLIENT_A,
            organization_id=ORG_A,
            role=BusinessRole.client,
            is_owner=True,
        )
        assert m_client.is_owner is True

        # Same user ALSO becomes Reviewer in ORG_B (dual-role across different orgs)
        m_rev_b = await create_organization_membership(
            session,
            user_id=USER_CLIENT_A,
            organization_id=ORG_B,
            role=BusinessRole.reviewer,
            is_owner=False,
            granted_by=USER_CLIENT_A2,
        )
        assert m_rev_b.role == BusinessRole.reviewer

        coll: MembershipCollection = await list_user_memberships(session, user_id=USER_CLIENT_A)
        assert coll.has_client_workspace is True
        assert coll.has_reviewer_workspace is True
        assert coll.available_workspaces == [WorkspaceType.my_business, WorkspaceType.review_work]
        assert coll.for_organization(ORG_A).role == BusinessRole.client
        assert coll.for_organization(ORG_B).role == BusinessRole.reviewer

        # Same user CANNOT hold Client membership in a second org (ORG_C)
        with pytest.raises(ConflictError):
            await create_organization_membership(
                session,
                user_id=USER_CLIENT_A,
                organization_id=ORG_C,
                role=BusinessRole.client,
                is_owner=False,
            )

        # Same user CANNOT hold both Client and Reviewer in the same org (ORG_A)
        with pytest.raises(ConflictError):
            await create_organization_membership(
                session,
                user_id=USER_CLIENT_A,
                organization_id=ORG_A,
                role=BusinessRole.reviewer,
            )
    finally:
        await session.close()


async def test_reviewer_multi_org_and_lifecycle_revocation_reinvitation() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)

        await create_organization_membership(
            session, user_id=USER_REVIEWER, organization_id=ORG_A, role=BusinessRole.reviewer
        )
        await create_organization_membership(
            session, user_id=USER_REVIEWER, organization_id=ORG_B, role=BusinessRole.reviewer
        )
        # Duplicate membership in ORG_A rejected
        with pytest.raises(ConflictError):
            await create_organization_membership(
                session, user_id=USER_REVIEWER, organization_id=ORG_A, role=BusinessRole.reviewer
            )

        orgs = await list_authorized_organizations_by_membership(
            session, user_id=USER_REVIEWER, role=BusinessRole.reviewer
        )
        assert {o.id for o in orgs} == {ORG_A, ORG_B}

        # Suspend ORG_B -> immediately blocked
        await suspend_organization_membership(
            session, organization_id=ORG_B, target_user_id=USER_REVIEWER
        )
        with pytest.raises(ForbiddenError, match="suspended"):
            await verify_organization_membership(
                session, user_id=USER_REVIEWER, organization_id=ORG_B
            )

        # Revoke ORG_B -> historical row preserved with revoked_at; re-invite creates new active row
        revoked = await revoke_organization_membership(
            session, organization_id=ORG_B, target_user_id=USER_REVIEWER
        )
        assert revoked.status == MembershipStatus.revoked
        assert revoked.revoked_at is not None

        with pytest.raises(ForbiddenError):
            await verify_organization_membership(
                session, user_id=USER_REVIEWER, organization_id=ORG_B
            )

        reinvited = await create_organization_membership(
            session, user_id=USER_REVIEWER, organization_id=ORG_B, role=BusinessRole.reviewer
        )
        assert reinvited.id != revoked.id
        assert reinvited.status == MembershipStatus.active

        all_hist = await list_user_memberships(
            session, user_id=USER_REVIEWER, include_inactive=True
        )
        org_b_rows = [m for m in all_hist.memberships if m.organization_id == ORG_B]
        assert len(org_b_rows) == 2
        assert {m.status for m in org_b_rows} == {
            MembershipStatus.revoked,
            MembershipStatus.active,
        }
    finally:
        await session.close()


async def test_ownership_single_owner_transfer_and_sync_invariants() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)

        await create_organization_membership(
            session,
            user_id=USER_CLIENT_A,
            organization_id=ORG_A,
            role=BusinessRole.client,
            is_owner=True,
        )
        # Second owner in ORG_A rejected
        with pytest.raises(ConflictError):
            await create_organization_membership(
                session,
                user_id=USER_CLIENT_A2,
                organization_id=ORG_A,
                role=BusinessRole.client,
                is_owner=True,
            )

        # Owner CANNOT be suspended or revoked without transfer
        with pytest.raises(ConflictError):
            await suspend_organization_membership(
                session, organization_id=ORG_A, target_user_id=USER_CLIENT_A
            )
        with pytest.raises(ConflictError):
            await revoke_organization_membership(
                session, organization_id=ORG_A, target_user_id=USER_CLIENT_A
            )

        # Consistency check passes before transfer
        assert await check_ownership_consistency(session, organization_id=ORG_A) == []

        # Atomic transfer to USER_CLIENT_A2
        old_m, new_m = await transfer_organization_ownership(
            session,
            organization_id=ORG_A,
            current_owner_user_id=USER_CLIENT_A,
            new_owner_user_id=USER_CLIENT_A2,
        )
        assert old_m.is_owner is False
        assert new_m.is_owner is True
        assert new_m.user_id == USER_CLIENT_A2
        assert await check_ownership_consistency(session, organization_id=ORG_A) == []

        # Verify clients.owner_user_id matches new owner
        row = session.conn.execute(
            "SELECT owner_user_id FROM clients WHERE id = ?", (str(ORG_A),)
        ).fetchone()
        assert row is not None and row[0] == str(USER_CLIENT_A2)

        # Divergence detection works if legacy owner_user_id drifts
        session.conn.execute(
            "UPDATE clients SET owner_user_id = ? WHERE id = ?",
            (str(USER_CLIENT_A), str(ORG_A)),
        )
        divergences = await check_ownership_consistency(session, organization_id=ORG_A)
        assert len(divergences) == 1
        assert divergences[0]["issue"] == "owner_mismatch"
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# Authorization & Tenant Isolation Tests
# ---------------------------------------------------------------------------


async def test_authorization_dual_role_and_role_guards() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)
        await create_organization_membership(
            session,
            user_id=USER_CLIENT_A,
            organization_id=ORG_A,
            role=BusinessRole.client,
            is_owner=True,
        )
        await create_organization_membership(
            session,
            user_id=USER_CLIENT_A,
            organization_id=ORG_B,
            role=BusinessRole.reviewer,
            is_owner=False,
        )
        await create_organization_membership(
            session,
            user_id=USER_CLIENT_A2,
            organization_id=ORG_A,
            role=BusinessRole.client,
            is_owner=False,
        )

        # Dual-role user accessing ORG_A resolves as Client Owner
        ctx_a = await _resolve_prod_auth_context(
            session, user_id=USER_CLIENT_A, org_header=str(ORG_A)
        )
        assert ctx_a.role == Role.client
        assert ctx_a.organization_id == ORG_A
        assert ctx_a.active_membership is not None and ctx_a.active_membership.is_owner is True
        await require_client_membership(ctx_a)
        await require_owner_membership(ctx_a)
        with pytest.raises(ForbiddenError):
            await require_reviewer_membership(ctx_a)

        # Same dual-role user accessing ORG_B via X-Organization-Id resolves as Reviewer
        ctx_b = await _resolve_prod_auth_context(
            session, user_id=USER_CLIENT_A, org_header=str(ORG_B)
        )
        assert ctx_b.role == Role.reviewer
        assert ctx_b.organization_id == ORG_B
        assert ctx_b.active_membership is not None and ctx_b.active_membership.is_owner is False
        await require_reviewer_membership(ctx_b)
        with pytest.raises(ForbiddenError):
            await require_client_membership(ctx_b)
        with pytest.raises(ForbiddenError):
            await require_owner_membership(ctx_b)

        # Changing X-Organization-Id to unassigned ORG_C fails closed
        with pytest.raises(ForbiddenError):
            await _resolve_prod_auth_context(session, user_id=USER_CLIENT_A, org_header=str(ORG_C))

        # Non-owner Client (USER_CLIENT_A2) passes client guard but fails owner guard
        ctx_a2 = await _resolve_prod_auth_context(
            session, user_id=USER_CLIENT_A2, org_header=str(ORG_A)
        )
        await require_client_membership(ctx_a2)
        with pytest.raises(ForbiddenError):
            await require_owner_membership(ctx_a2)

        # OrganizationAccessContext helper enforces role & owner
        access = await resolve_organization_access_context(
            session,
            current_user=AuthContext(
                user_id=USER_CLIENT_A, organization_id=ORG_A, role=Role.client
            ),
            required_role=BusinessRole.client,
            require_owner=True,
        )
        assert access.is_owner is True and access.organization_id == ORG_A
    finally:
        await session.close()


async def test_revoked_membership_blocks_legacy_staff_compatibility_lookup() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)
        now = datetime.now(UTC).isoformat()
        # Legacy staff_organization_memberships row exists AND active
        session.conn.execute(
            "INSERT INTO staff_organization_memberships (id, user_id, staff_role, organization_id, "
            "is_active, granted_by, created_at, updated_at) "
            "VALUES (?, ?, 'reviewer', ?, 1, NULL, ?, ?)",
            (str(uuid4()), str(USER_REVIEWER), str(ORG_A), now, now),
        )
        await create_organization_membership(
            session, user_id=USER_REVIEWER, organization_id=ORG_A, role=BusinessRole.reviewer
        )
        await revoke_organization_membership(
            session, organization_id=ORG_A, target_user_id=USER_REVIEWER
        )

        # Revocation in organization_memberships immediately blocks even when legacy row is active
        with pytest.raises(ForbiddenError):
            await verify_staff_org_membership(
                session, user_id=USER_REVIEWER, expected_role=Role.reviewer, organization_id=ORG_A
            )
        listed = await list_authorized_organizations_for_staff(
            session, user_id=USER_REVIEWER, expected_role=Role.reviewer
        )
        assert all(o.id != ORG_A for o in listed)
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# Backfill & Conflict Detection Tests
# ---------------------------------------------------------------------------


async def test_backfill_clients_reviewers_preserves_legacy_admin_and_is_idempotent() -> None:
    session = _new_phase1_session()
    try:
        now = datetime.now(UTC).isoformat()
        session.conn.executemany(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, owner_user_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
            [
                (
                    str(ORG_A),
                    "Org A",
                    _gstin("29AABCA1000A1Z"),
                    "29",
                    "pvt_ltd",
                    "monthly",
                    str(USER_CLIENT_A),
                    now,
                    now,
                ),
                (
                    str(ORG_B),
                    "Org B",
                    _gstin("29AABCB2000B1Z"),
                    "29",
                    "pvt_ltd",
                    "monthly",
                    None,
                    now,
                    now,
                ),
            ],
        )
        session.conn.executemany(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, is_active, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 1, ?, ?)",
            [
                (str(USER_CLIENT_A), str(ORG_A), "client", "Client A", now, now),
                (str(USER_CLIENT_A2), str(ORG_B), "client", "Client B", now, now),
                (str(USER_REVIEWER), None, "reviewer", "Reviewer 1", now, now),
                (str(USER_ADMIN), None, "admin", "Legacy Admin", now, now),
            ],
        )
        session.conn.executemany(
            "INSERT INTO staff_organization_memberships (id, user_id, staff_role, organization_id, "
            "is_active, granted_by, created_at, updated_at) VALUES (?, ?, ?, ?, 1, NULL, ?, ?)",
            [
                (str(uuid4()), str(USER_REVIEWER), "reviewer", str(ORG_A), now, now),
                (str(uuid4()), str(USER_ADMIN), "admin", str(ORG_A), now, now),
            ],
        )

        report = await backfill_organization_memberships(session)
        assert report.clients_backfilled == 2
        assert report.reviewers_backfilled == 1
        assert report.owners_synchronized == 1
        assert len(report.preserved_legacy_admins) == 1
        assert report.preserved_legacy_admins[0].user_id == USER_ADMIN

        # Legacy admin MUST NOT receive a reviewer membership in organization_memberships
        admin_rows = (
            await session.execute(
                sa.select(organization_memberships_table).where(
                    organization_memberships_table.c.user_id == USER_ADMIN
                )
            )
        ).all()
        assert admin_rows == []

        # Ownership consistency verified
        assert await check_ownership_consistency(session) == []

        # Idempotent re-run creates zero duplicates
        report2 = await backfill_organization_memberships(session)
        assert report2.clients_backfilled == 0
        assert report2.reviewers_backfilled == 0
        assert report2.skipped_existing == 3
    finally:
        await session.close()


async def test_backfill_detects_missing_org_orphans_and_multiple_owners() -> None:
    session = _new_phase1_session()
    try:
        now = datetime.now(UTC).isoformat()
        # Org A with NULL owner_user_id and TWO client users -> ambiguous owner conflict
        session.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, owner_user_id, created_at, updated_at) VALUES (?, 'Org A', ?, '29', "
            "'pvt_ltd', 'monthly', 1, NULL, ?, ?)",
            (str(ORG_A), _gstin("29AABCA1000A1Z"), now, now),
        )
        session.conn.executemany(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, is_active, "
            "created_at, updated_at) VALUES (?, ?, 'client', 'Client', 1, ?, ?)",
            [
                (str(USER_CLIENT_A), str(ORG_A), now, now),
                (str(USER_CLIENT_A2), str(ORG_A), now, now),
            ],
        )
        with pytest.raises(ConflictError, match="multiple client candidates"):
            await backfill_organization_memberships(session)
    finally:
        await session.close()

    # Orphaned staff_organization_memberships referencing missing user (simulated legacy drift)
    session2 = _new_phase1_session()
    try:
        now = datetime.now(UTC).isoformat()
        session2.conn.execute("PRAGMA foreign_keys = OFF")
        session2.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, created_at, updated_at) "
            "VALUES (?, 'Org A', ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?)",
            (str(ORG_A), _gstin("29AABCA1000A1Z"), now, now),
        )
        session2.conn.execute(
            "INSERT INTO staff_organization_memberships (id, user_id, staff_role, organization_id, "
            "is_active, granted_by, created_at, updated_at) "
            "VALUES (?, ?, 'reviewer', ?, 1, NULL, ?, ?)",
            (str(uuid4()), str(uuid4()), str(ORG_A), now, now),
        )
        session2.conn.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(ConflictError, match="Orphaned staff_organization_memberships"):
            await backfill_organization_memberships(session2)
    finally:
        await session2.close()


async def test_legacy_admin_denied_business_reviewer_access_and_ops_without_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RELAY_OPS_OPERATOR_USER_IDS", raising=False)
    monkeypatch.delenv("RELAY_OPS_TOKEN", raising=False)
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)
        now = datetime.now(UTC).isoformat()
        session.conn.execute(
            "INSERT INTO staff_organization_memberships (id, user_id, staff_role, organization_id, "
            "is_active, granted_by, created_at, updated_at) "
            "VALUES (?, ?, 'admin', ?, 1, NULL, ?, ?)",
            (str(uuid4()), str(USER_ADMIN), str(ORG_A), now, now),
        )

        # Legacy admin does NOT gain organization-scoped reviewer access
        with pytest.raises(ForbiddenError, match="Legacy admin"):
            await verify_staff_org_membership(
                session, user_id=USER_ADMIN, expected_role=Role.admin, organization_id=ORG_A
            )
        with pytest.raises(ForbiddenError):
            await verify_staff_org_membership(
                session, user_id=USER_ADMIN, expected_role=Role.reviewer, organization_id=ORG_A
            )
        assert (
            await list_authorized_organizations_for_staff(
                session, user_id=USER_ADMIN, expected_role=Role.admin
            )
            == []
        )

        admin_ctx = AuthContext(user_id=USER_ADMIN, organization_id=None, role=Role.admin)
        with pytest.raises(ForbiddenError, match="explicit operator authorization"):
            await require_ops_access(admin_ctx, x_ops_token=None)
        with pytest.raises(ForbiddenError):
            await require_reviewer_membership(admin_ctx)
        with pytest.raises(ForbiddenError):
            await require_client_membership(admin_ctx)
        with pytest.raises(ForbiddenError):
            await require_owner_membership(admin_ctx)

        monkeypatch.setenv("RELAY_OPS_OPERATOR_USER_IDS", str(USER_ADMIN))
        await require_ops_access(admin_ctx, x_ops_token=None)
    finally:
        await session.close()


async def test_ownership_transfer_rollback_preserves_single_owner_on_failure() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)
        await create_organization_membership(
            session,
            user_id=USER_CLIENT_A,
            organization_id=ORG_A,
            role=BusinessRole.client,
            is_owner=True,
        )
        await session.commit()

        # Simulate mid-transaction failure after ownership transfer write
        session.conn.execute("BEGIN")
        await transfer_organization_ownership(
            session,
            organization_id=ORG_A,
            current_owner_user_id=USER_CLIENT_A,
            new_owner_user_id=USER_CLIENT_A2,
        )
        await session.rollback()

        assert await check_ownership_consistency(session, organization_id=ORG_A) == []
        row = session.conn.execute(
            "SELECT owner_user_id FROM clients WHERE id = ?", (str(ORG_A),)
        ).fetchone()
        assert row is not None and row[0] == str(USER_CLIENT_A)
    finally:
        await session.close()


async def test_operational_access_denied_for_all_business_roles_without_explicit_operator_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RELAY_OPS_OPERATOR_USER_IDS", raising=False)
    monkeypatch.delenv("RELAY_OPS_TOKEN", raising=False)

    # Client-only, Reviewer-only, dual-role, legacy Admin, and unassigned all fail closed
    for ctx in (
        AuthContext(user_id=USER_CLIENT_A, organization_id=ORG_A, role=Role.client),
        AuthContext(user_id=USER_REVIEWER, organization_id=ORG_B, role=Role.reviewer),
        AuthContext(
            user_id=USER_CLIENT_A,
            organization_id=ORG_B,
            role=Role.reviewer,
        ),
        AuthContext(user_id=USER_ADMIN, organization_id=None, role=Role.admin),
        AuthContext(user_id=USER_UNASSIGNED, organization_id=None, role=Role.reviewer),
    ):
        with pytest.raises(ForbiddenError, match="explicit operator authorization"):
            await require_ops_access(ctx, x_ops_token=None)

    # Malformed allowlist fails closed
    monkeypatch.setenv("RELAY_OPS_OPERATOR_USER_IDS", "not-a-uuid")
    with pytest.raises(ForbiddenError):
        await require_ops_access(
            AuthContext(user_id=USER_ADMIN, organization_id=None, role=Role.admin),
            x_ops_token=None,
        )

    # Short token (<16 chars) fails closed
    monkeypatch.delenv("RELAY_OPS_OPERATOR_USER_IDS", raising=False)
    monkeypatch.setenv("RELAY_OPS_TOKEN", "short-token")
    with pytest.raises(ForbiddenError):
        await require_ops_access(
            AuthContext(user_id=USER_REVIEWER, organization_id=None, role=Role.reviewer),
            x_ops_token="short-token",
        )

    # HTTP /api/v1/health/ops fails closed (403) for reviewer without explicit operator grant,
    # and succeeds (200) only when explicitly authorized.
    session = _new_phase1_session()
    try:
        cfg = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
        app = create_app(settings=cfg)
        app.dependency_overrides[get_settings] = lambda: cfg

        async def _override_db():
            yield session

        app.dependency_overrides[get_db_session] = _override_db
        with TestClient(app) as tc:
            assert (
                tc.get("/api/v1/health/ops", headers={"X-Dev-Role": "reviewer"}).status_code == 403
            )
            assert tc.get("/api/v1/health/ops", headers={"X-Dev-Role": "admin"}).status_code == 403
            assert tc.get("/api/v1/health/ops", headers={"X-Dev-Role": "client"}).status_code == 403

            monkeypatch.setenv("RELAY_OPS_OPERATOR_USER_IDS", str(USER_ADMIN))
            # In dev mode, X-Dev-Role: admin maps to DEV_ADMIN_USER_ID, not USER_ADMIN
            assert tc.get("/api/v1/health/ops", headers={"X-Dev-Role": "admin"}).status_code == 403

            monkeypatch.setenv(
                "RELAY_OPS_OPERATOR_USER_IDS",
                "11111111-1111-4111-8111-111111111113",
            )
            r_ok = tc.get("/api/v1/health/ops", headers={"X-Dev-Role": "admin"})
            assert r_ok.status_code == 200
    finally:
        await session.close()


async def test_concurrent_ownership_transfers_and_revocation_preserve_exactly_one_owner() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)
        await create_organization_membership(
            session,
            user_id=USER_CLIENT_A,
            organization_id=ORG_A,
            role=BusinessRole.client,
            is_owner=True,
        )

        # Competing transfers from USER_CLIENT_A -> USER_CLIENT_A2 vs USER_UNASSIGNED
        res1, res2 = await asyncio.gather(
            transfer_organization_ownership(
                session,
                organization_id=ORG_A,
                current_owner_user_id=USER_CLIENT_A,
                new_owner_user_id=USER_CLIENT_A2,
            ),
            transfer_organization_ownership(
                session,
                organization_id=ORG_A,
                current_owner_user_id=USER_CLIENT_A,
                new_owner_user_id=USER_UNASSIGNED,
            ),
            return_exceptions=True,
        )
        successes = [r for r in (res1, res2) if not isinstance(r, BaseException)]
        failures = [r for r in (res1, res2) if isinstance(r, BaseException)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert isinstance(failures[0], ForbiddenError)
        assert await check_ownership_consistency(session, organization_id=ORG_A) == []

        # Competing owner revocation after transfer cannot leave zero owners
        with pytest.raises(ConflictError):
            await revoke_organization_membership(
                session, organization_id=ORG_A, target_user_id=USER_CLIENT_A2
            )
        assert await check_ownership_consistency(session, organization_id=ORG_A) == []
    finally:
        await session.close()


async def test_reconcile_onboarding_recovery_never_creates_duplicate_owner() -> None:
    session = _new_phase1_session()
    try:
        _seed_orgs_and_users(session)
        now = datetime.now(UTC).isoformat()
        session.conn.execute(
            "UPDATE clients SET owner_user_id = ?, updated_at = ? WHERE id = ?",
            (str(USER_CLIENT_A), now, str(ORG_A)),
        )

        identity = VerifiedJwtIdentity(
            user_id=USER_CLIENT_A,
            email="client.a@relay.test",
            email_verified=True,
        )

        # Case 1: organization_memberships is missing -> recovery backfills single owner row
        resp1 = await reconcile_onboarding_recovery(session, identity=identity)
        assert resp1.recovered is True
        assert await check_ownership_consistency(session, organization_id=ORG_A) == []

        # Case 2: repeat recovery does NOT create a duplicate owner row
        resp2 = await reconcile_onboarding_recovery(session, identity=identity)
        assert resp2.recovered is True
        owners = (
            await session.execute(
                sa.select(organization_memberships_table).where(
                    organization_memberships_table.c.organization_id == ORG_A,
                    organization_memberships_table.c.is_owner.is_(True),
                )
            )
        ).all()
        assert len(owners) == 1
    finally:
        await session.close()
