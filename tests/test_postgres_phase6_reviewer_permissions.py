"""Live PostgreSQL constraint & permission tests for Phase 6 Migration 20."""

from __future__ import annotations

import os
from uuid import uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, validate_db_schema
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.memberships import create_organization_membership, list_user_memberships
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import (
    DEFAULT_REVIEWER_PERMISSIONS,
    BusinessRole,
    ReviewerPermission,
)
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Set RELAY_TEST_POSTGRES_URL to an isolated local PostgreSQL instance to run "
            "live Migration 20 constraint tests."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration")
    )
    return raw_url, schema


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def _setup_pg(url: str, schema: str) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    asyncpg_url = url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(asyncpg_url)
    try:
        all_migs = discover_migrations(DEFAULT_MIGRATIONS_DIR)
        await apply_migrations_on_connection(conn, schema=schema, migrations=all_migs)
    finally:
        await conn.close()

    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        _env_file=None,
    )
    engine = create_db_engine(
        settings, poolclass=sa.pool.NullPool, pool_pre_ping=False
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


@pytest.mark.asyncio
async def test_postgres_migration_20_reviewer_permissions_constraints() -> None:
    url, schema = _resolve_live_pg()
    engine, factory = await _setup_pg(url, schema)
    org_id = uuid4()
    owner_id = uuid4()
    rev_legacy = uuid4()
    rev_post = uuid4()

    try:
        suffix = f"{uuid4().int % 10000:04d}"
        async with factory() as session:
            async with session.begin():
                await session.execute(
                    sa.text(
                        "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                        "filing_frequency, is_active, created_at, updated_at) "
                        "VALUES (:id, 'PG Org', :gstin, '27', 'pvt_ltd', 'monthly', true, "
                        "NOW(), NOW())"
                    ),
                    {"id": org_id, "gstin": _gstin(f"27AABCP{suffix}H1Z")},
                )
                for uid, role, org_col, email in (
                    (owner_id, "client", org_id, f"pg-owner-{suffix}@p6.test"),
                    (rev_legacy, "reviewer", None, f"pg-legacy-{suffix}@p6.test"),
                    (rev_post, "reviewer", None, f"pg-post-{suffix}@p6.test"),
                ):
                    await session.execute(
                        sa.text(
                            "INSERT INTO user_profiles (id, organization_id, role, display_name, "
                            "email, is_active, created_at, updated_at) "
                            "VALUES (:id, :org, :role, 'PG User', :email, true, NOW(), NOW())"
                        ),
                        {"id": uid, "org": org_col, "role": role, "email": email},
                    )

                await create_organization_membership(
                    session,
                    user_id=owner_id,
                    organization_id=org_id,
                    role=BusinessRole.client,
                    is_owner=True,
                )
                await create_organization_membership(
                    session,
                    user_id=rev_legacy,
                    organization_id=org_id,
                    role=BusinessRole.reviewer,
                    permissions=None,
                    granted_by=owner_id,
                )
                await create_organization_membership(
                    session,
                    user_id=rev_post,
                    organization_id=org_id,
                    role=BusinessRole.reviewer,
                    permissions=[ReviewerPermission.accounting_post],
                    granted_by=owner_id,
                )

            # Verify effective_permissions for NULL vs explicit array
            legacy_mems = await list_user_memberships(session, user_id=rev_legacy)
            assert len(legacy_mems.reviewer_memberships) == 1
            assert legacy_mems.reviewer_memberships[0].permissions is None
            assert legacy_mems.reviewer_memberships[0].effective_permissions == set(
                DEFAULT_REVIEWER_PERMISSIONS
            )

            post_mems = await list_user_memberships(session, user_id=rev_post)
            assert post_mems.reviewer_memberships[0].effective_permissions == {
                ReviewerPermission.accounting_post
            }

        # Verify CHECK constraint: client cannot hold non-NULL permissions
        async with factory() as session:
            with pytest.raises(sa.exc.IntegrityError):
                async with session.begin():
                    await session.execute(
                        sa.text(
                            "UPDATE organization_memberships "
                            "SET permissions = '[\"review.approve\"]'::jsonb "
                            "WHERE user_id = :uid"
                        ),
                        {"uid": owner_id},
                    )

        # Verify CHECK constraint: permissions must be a JSON array when non-NULL
        async with factory() as session:
            with pytest.raises(sa.exc.IntegrityError):
                async with session.begin():
                    await session.execute(
                        sa.text(
                            "UPDATE organization_memberships "
                            "SET permissions = '{\"bad\": true}'::jsonb "
                            "WHERE user_id = :uid"
                        ),
                        {"uid": rev_legacy},
                    )
    finally:
        await dispose_db_engine(engine)
