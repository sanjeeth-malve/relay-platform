"""Regression tests for SQLite membership table compatibility and fail-closed authorization."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from backend.auth.dependencies import (
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
    AuthContext,
    resolve_scoped_organization_id,
)
from backend.core.config import Settings
from backend.core.errors import ForbiddenError
from backend.db.memberships import (
    create_organization_membership,
    revoke_organization_membership,
    suspend_organization_membership,
)
from backend.db.tenancy import (
    list_authorized_organizations_for_staff,
    verify_staff_org_membership,
)
from backend.schemas.membership import BusinessRole
from backend.schemas.shared.enums import Role
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite


async def test_sqlite_without_legacy_membership_table_fails_closed() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    now = datetime.now(UTC).isoformat()
    try:
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
            "is_active, created_at, updated_at) VALUES (?, NULL, 'reviewer', 'Dev Rev', "
            "'rev@dev.in', 1, ?, ?)",
            (str(DEV_REVIEWER_USER_ID), now, now),
        )
        session.conn.commit()

        # Direct staff membership check without either membership table must fail closed
        with pytest.raises(ForbiddenError):
            await verify_staff_org_membership(
                session,
                user_id=DEV_REVIEWER_USER_ID,
                expected_role=Role.reviewer,
                organization_id=DEV_ORGANIZATION_ID,
            )
        assert (
            await list_authorized_organizations_for_staff(
                session, user_id=DEV_REVIEWER_USER_ID, expected_role=Role.reviewer
            )
            == []
        )

        # Legacy AUTH_MODE=dev scope helper falls back to verify_active_actor_profile cleanly
        dev_settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
        ctx = AuthContext(
            user_id=DEV_REVIEWER_USER_ID,
            organization_id=DEV_ORGANIZATION_ID,
            role=Role.reviewer,
            is_active=True,
            email_verified=True,
        )
        resolved = await resolve_scoped_organization_id(
            session,
            current_user=ctx,
            settings=dev_settings,
            action="test dev fallback",
        )
        assert resolved == DEV_ORGANIZATION_ID
    finally:
        await session.close()


async def test_sqlite_with_authoritative_org_memberships_enforces_isolation_and_status() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    mig16 = (
        DEFAULT_MIGRATIONS_DIR / "20261205180000_sanjeet_identity_and_organization_memberships.sql"
    ).read_text(encoding="utf-8")
    session.conn.executescript(_convert_ddl_for_sqlite(mig16))

    org_a = DEV_ORGANIZATION_ID
    org_b = uuid4()
    org_c = uuid4()
    now = datetime.now(UTC).isoformat()

    try:
        session.conn.executemany(
            "INSERT INTO clients (id, name, state_code, business_type, filing_frequency, "
            "is_active, created_at, updated_at) VALUES (?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?)",
            [
                (str(org_a), "Org A", now, now),
                (str(org_b), "Org B", now, now),
                (str(org_c), "Org C", now, now),
            ],
        )
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
            "is_active, created_at, updated_at) VALUES (?, NULL, 'reviewer', 'Rev', "
            "'rev@auth.in', 1, ?, ?)",
            (str(DEV_REVIEWER_USER_ID), now, now),
        )
        await create_organization_membership(
            session, user_id=DEV_REVIEWER_USER_ID, organization_id=org_a, role=BusinessRole.reviewer
        )
        await create_organization_membership(
            session, user_id=DEV_REVIEWER_USER_ID, organization_id=org_c, role=BusinessRole.reviewer
        )
        await suspend_organization_membership(
            session, organization_id=org_c, target_user_id=DEV_REVIEWER_USER_ID
        )
        await session.commit()

        # Authorized org A succeeds even without staff_organization_memberships table
        client_a = await verify_staff_org_membership(
            session,
            user_id=DEV_REVIEWER_USER_ID,
            expected_role=Role.reviewer,
            organization_id=org_a,
        )
        assert client_a.id == org_a

        # Unauthorized org B fails closed
        with pytest.raises(ForbiddenError):
            await verify_staff_org_membership(
                session,
                user_id=DEV_REVIEWER_USER_ID,
                expected_role=Role.reviewer,
                organization_id=org_b,
            )

        # Suspended org C fails closed
        with pytest.raises(ForbiddenError):
            await verify_staff_org_membership(
                session,
                user_id=DEV_REVIEWER_USER_ID,
                expected_role=Role.reviewer,
                organization_id=org_c,
            )

        # Revoked org A fails closed
        await revoke_organization_membership(
            session, organization_id=org_a, target_user_id=DEV_REVIEWER_USER_ID
        )
        await session.commit()
        with pytest.raises(ForbiddenError):
            await verify_staff_org_membership(
                session,
                user_id=DEV_REVIEWER_USER_ID,
                expected_role=Role.reviewer,
                organization_id=org_a,
            )
    finally:
        await session.close()


async def test_resolve_scoped_org_with_authoritative_memberships_in_dev_and_prod() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    mig16 = (
        DEFAULT_MIGRATIONS_DIR / "20261205180000_sanjeet_identity_and_organization_memberships.sql"
    ).read_text(encoding="utf-8")
    session.conn.executescript(_convert_ddl_for_sqlite(mig16))

    org_a = DEV_ORGANIZATION_ID
    org_b = uuid4()
    now = datetime.now(UTC).isoformat()

    try:
        session.conn.executemany(
            "INSERT INTO clients (id, name, state_code, business_type, filing_frequency, "
            "is_active, created_at, updated_at) VALUES (?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?)",
            [
                (str(org_a), "Org A", now, now),
                (str(org_b), "Org B", now, now),
            ],
        )
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
            "is_active, created_at, updated_at) VALUES (?, NULL, 'reviewer', 'Rev', "
            "'rev@scope.in', 1, ?, ?)",
            (str(DEV_REVIEWER_USER_ID), now, now),
        )
        await create_organization_membership(
            session, user_id=DEV_REVIEWER_USER_ID, organization_id=org_a, role=BusinessRole.reviewer
        )
        await session.commit()

        reviewer_ctx = AuthContext(
            user_id=DEV_REVIEWER_USER_ID,
            organization_id=None,
            role=Role.reviewer,
            is_active=True,
            email_verified=True,
        )

        for auth_mode in ("prod", "dev"):
            cfg = Settings(
                AUTH_MODE=auth_mode,
                LLM_MODE="fake",
                SUPABASE_URL="https://relay-compat-test.supabase.co",
                _env_file=None,
            )
            resolved_a = await resolve_scoped_organization_id(
                session,
                current_user=reviewer_ctx,
                settings=cfg,
                x_organization_id=str(org_a),
                action="list review items",
            )
            assert resolved_a == org_a

            with pytest.raises(ForbiddenError):
                await resolve_scoped_organization_id(
                    session,
                    current_user=reviewer_ctx,
                    settings=cfg,
                    x_organization_id=str(org_b),
                    action="list review items",
                )
    finally:
        await session.close()
