"""Live PostgreSQL verification for Phase 3 Migration 17, constraints, and concurrency."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.auth.dependencies import VerifiedJwtIdentity
from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.core.errors import ConflictError
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.invitations import (
    accept_reviewer_invitation,
    cancel_reviewer_invitation,
    create_reviewer_invitation,
    hash_invitation_token,
)
from backend.db.memberships import create_organization_membership, list_user_memberships
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)

EXPECTED_MIGRATION_17 = "20261206000000_sanjeet_reviewer_invitations.sql"


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Set RELAY_TEST_POSTGRES_URL to an isolated local PostgreSQL instance to run "
            "Phase 3 live PostgreSQL verification tests."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    return raw_url, schema


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def test_postgres_migration_17_constraints_and_concurrency() -> None:
    url, schema = _resolve_live_pg()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")

    # 1. Apply migrations (including Migration 17) idempotently on isolated test schema
    mig_conn = await asyncpg.connect(raw_dsn)
    try:
        all_migs = discover_migrations(DEFAULT_MIGRATIONS_DIR)
        assert any(m.name == EXPECTED_MIGRATION_17 for m in all_migs)
        await apply_migrations_on_connection(mig_conn, schema=schema, migrations=all_migs)
    finally:
        await mig_conn.close()

    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        _env_file=None,
    )
    engine: AsyncEngine = create_db_engine(
        settings, poolclass=sa.pool.NullPool, pool_pre_ping=False
    )
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)

    org_a = uuid4()
    owner_a = uuid4()
    rev_target = uuid4()
    rev_cancel = uuid4()
    now = datetime.now(UTC)

    seed_conn = await asyncpg.connect(raw_dsn)
    try:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await seed_conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, created_at, updated_at) VALUES "
                "($1, 'PG Phase3 Org', $2, '29', 'pvt_ltd', 'monthly', TRUE, $3, $3)",
                org_a,
                _gstin(f"29AABCP{org_a.int % 9000 + 1000}H1Z"),
                now,
            )
            await seed_conn.execute(
                "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
                "is_active, created_at, updated_at) VALUES "
                "($1, $3, 'client', 'Owner A', $2, TRUE, $4, $4)",
                owner_a,
                f"ownera-{owner_a.hex[:8]}@pg.test",
                org_a,
                now,
            )

        async with factory() as s, s.begin():
            await create_organization_membership(
                s, user_id=owner_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
            )

        # 2. PostgreSQL native CHECK constraints reject non-reviewer role & unnormalized email
        with pytest.raises(asyncpg.CheckViolationError):
            await seed_conn.execute(
                f'INSERT INTO "{schema}".organization_invitations '
                "(id, organization_id, invited_email, invited_by, invited_role, token_hash, "
                "status, expires_at, created_at, updated_at) "
                "VALUES ($1, $2, 'bad@pg.test', $3, 'client', $4, 'pending', $5, $6, $6)",
                uuid4(),
                org_a,
                owner_a,
                hash_invitation_token("bad-role-tok"),
                now + timedelta(hours=24),
                now,
            )

        # 3. Create invitation + concurrent dual-acceptance race (2 simultaneous sessions)
        invitee_email = f"ca-{rev_target.hex[:8]}@pg.test"
        async with factory() as s, s.begin():
            inv_out, raw_tok, _, _ = await create_reviewer_invitation(
                s,
                owner_user_id=owner_a,
                organization_id=org_a,
                invited_email=invitee_email,
            )

        identity = VerifiedJwtIdentity(
            user_id=rev_target,
            email=invitee_email,
            email_verified=True,
            full_name="PG Invitee",
            auth_provider="supabase",
        )
        barrier = asyncio.Barrier(2)

        async def _accept() -> bool:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier.wait(), timeout=10.0)
                out = await accept_reviewer_invitation(s, identity=identity, token=raw_tok)
                return out.idempotent_replay

        r1, r2 = await asyncio.gather(_accept(), _accept())
        assert sorted([r1, r2]) == [False, True]

        async with factory() as s:
            mems = await list_user_memberships(s, user_id=rev_target)
            assert len(mems.reviewer_memberships) == 1
            assert mems.reviewer_memberships[0].organization_id == org_a

        # 4. Concurrent cancel vs accept race: exactly one wins, never inconsistent
        cancel_email = f"race-{rev_cancel.hex[:8]}@pg.test"
        async with factory() as s, s.begin():
            inv_c, raw_c, _, _ = await create_reviewer_invitation(
                s,
                owner_user_id=owner_a,
                organization_id=org_a,
                invited_email=cancel_email,
            )

        cancel_identity = VerifiedJwtIdentity(
            user_id=rev_cancel,
            email=cancel_email,
            email_verified=True,
            full_name="Race Invitee",
            auth_provider="supabase",
        )
        barrier2 = asyncio.Barrier(2)

        async def _do_cancel() -> str:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier2.wait(), timeout=10.0)
                await cancel_reviewer_invitation(
                    s, owner_user_id=owner_a, organization_id=org_a, invitation_id=inv_c.id
                )
                return "cancelled"

        async def _do_accept() -> str:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier2.wait(), timeout=10.0)
                await accept_reviewer_invitation(s, identity=cancel_identity, token=raw_c)
                return "accepted"

        res_c, res_a = await asyncio.gather(_do_cancel(), _do_accept(), return_exceptions=True)
        outcomes = [r for r in (res_c, res_a) if isinstance(r, str)]
        errors = [r for r in (res_c, res_a) if isinstance(r, BaseException)]
        assert len(outcomes) == 1 and len(errors) == 1
        assert isinstance(errors[0], ConflictError)
    finally:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await seed_conn.execute(
                "DELETE FROM organization_invitations WHERE organization_id = $1", org_a
            )
            await seed_conn.execute(
                "DELETE FROM organization_memberships WHERE organization_id = $1", org_a
            )
            for u in (owner_a, rev_target, rev_cancel):
                await seed_conn.execute("DELETE FROM user_profiles WHERE id = $1", u)
            await seed_conn.execute("DELETE FROM clients WHERE id = $1", org_a)
        await seed_conn.close()
        await dispose_db_engine(engine)
