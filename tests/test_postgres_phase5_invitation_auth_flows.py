"""Live PostgreSQL concurrency & rollback tests for Phase 5 Migration 19 (invitation_auth_flows)."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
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
    create_invitation_auth_flow,
    create_reviewer_invitation,
    hash_invitation_token,
    invitation_auth_flows_table,
    redeem_invitation_auth_flow,
    resend_reviewer_invitation,
)
from backend.db.memberships import create_organization_membership, list_user_memberships
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)

EXPECTED_MIGRATION_19 = "20261206020000_sanjeet_invitation_auth_flows.sql"


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Set RELAY_TEST_POSTGRES_URL to an isolated local PostgreSQL instance to run "
            "Phase 5 live PostgreSQL verification tests."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    return raw_url, schema


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def test_postgres_migration_19_auth_flow_concurrency_and_rollback() -> None:
    url, schema = _resolve_live_pg()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")

    mig_conn = await asyncpg.connect(raw_dsn)
    try:
        all_migs = discover_migrations(DEFAULT_MIGRATIONS_DIR)
        assert any(m.name == EXPECTED_MIGRATION_19 for m in all_migs)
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
    rev_1 = uuid4()
    rev_2 = uuid4()
    rev_3 = uuid4()
    now = datetime.now(UTC)

    seed_conn = await asyncpg.connect(raw_dsn)
    try:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await seed_conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, created_at, updated_at) VALUES "
                "($1, 'PG Phase5 Org', $2, '29', 'pvt_ltd', 'monthly', TRUE, $3, $3)",
                org_a,
                _gstin(f"29AABCP{org_a.int % 9000 + 1000}K1Z"),
                now,
            )
            await seed_conn.execute(
                "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
                "is_active, created_at, updated_at) VALUES "
                "($1, $3, 'client', 'Owner A', $2, TRUE, $4, $4)",
                owner_a,
                f"ownera-{owner_a.hex[:8]}@pg5.test",
                org_a,
                now,
            )

        async with factory() as s, s.begin():
            await create_organization_membership(
                s, user_id=owner_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
            )

        # 1. Concurrent redemption permits exactly one success + rollback leaves flow unconsumed
        email1 = f"r1-{rev_1.hex[:8]}@pg5.test"
        async with factory() as s, s.begin():
            _, tok1, _, _ = await create_reviewer_invitation(
                s, owner_user_id=owner_a, organization_id=org_a, invited_email=email1
            )
            flow1 = await create_invitation_auth_flow(s, token=tok1)

        id1 = VerifiedJwtIdentity(
            user_id=rev_1,
            email=email1,
            email_verified=True,
            full_name="PG R1",
            auth_provider="supabase",
        )

        # Rollback test: redeem then raise inside transaction -> flow remains unconsumed
        with pytest.raises(RuntimeError):
            async with factory() as s, s.begin():
                await redeem_invitation_auth_flow(s, identity=id1, flow_id=flow1.flow_id)
                raise RuntimeError("simulated rollback")

        async with factory() as s:
            row = (
                (
                    await s.execute(
                        sa.select(invitation_auth_flows_table).where(
                            invitation_auth_flows_table.c.flow_hash
                            == hash_invitation_token(flow1.flow_id)
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert row["consumed_at"] is None

        # Concurrent dual-redemption: exactly 1 succeeds, 1 raises ConflictError
        barrier = asyncio.Barrier(2)

        async def _redeem() -> object:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier.wait(), timeout=10.0)
                return await redeem_invitation_auth_flow(s, identity=id1, flow_id=flow1.flow_id)

        res1, res2 = await asyncio.gather(_redeem(), _redeem(), return_exceptions=True)
        successes = [r for r in (res1, res2) if not isinstance(r, BaseException)]
        failures = [r for r in (res1, res2) if isinstance(r, BaseException)]
        assert len(successes) == 1 and len(failures) == 1
        assert isinstance(failures[0], ConflictError)

        # Explicit acceptance via accept_proof creates membership once
        accept_proof = successes[0].accept_proof  # type: ignore[union-attr]
        async with factory() as s, s.begin():
            out = await accept_reviewer_invitation(s, identity=id1, accept_proof=accept_proof)
            assert out.membership.organization_id == org_a

        async with factory() as s:
            mems = await list_user_memberships(s, user_id=rev_1)
            assert len(mems.reviewer_memberships) == 1

        # 2. Concurrent resend vs redeem is atomic
        email2 = f"r2-{rev_2.hex[:8]}@pg5.test"
        async with factory() as s, s.begin():
            inv2, tok2, _, _ = await create_reviewer_invitation(
                s, owner_user_id=owner_a, organization_id=org_a, invited_email=email2
            )
            flow2 = await create_invitation_auth_flow(s, token=tok2)
        id2 = VerifiedJwtIdentity(
            user_id=rev_2,
            email=email2,
            email_verified=True,
            full_name="R2",
            auth_provider="supabase",
        )
        barrier2 = asyncio.Barrier(2)

        async def _resend2() -> str:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier2.wait(), timeout=10.0)
                await resend_reviewer_invitation(
                    s, owner_user_id=owner_a, organization_id=org_a, invitation_id=inv2.id
                )
                return "resent"

        async def _redeem2() -> str:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier2.wait(), timeout=10.0)
                await redeem_invitation_auth_flow(s, identity=id2, flow_id=flow2.flow_id)
                return "redeemed"

        rr_a, rr_b = await asyncio.gather(_resend2(), _redeem2(), return_exceptions=True)
        # Either resend committed first (redeem raises ConflictError), or both serialized cleanly
        assert not any(
            isinstance(x, BaseException) and not isinstance(x, ConflictError) for x in (rr_a, rr_b)
        )

        # 3. Concurrent cancel vs redeem is atomic
        email3 = f"r3-{rev_3.hex[:8]}@pg5.test"
        async with factory() as s, s.begin():
            inv3, tok3, _, _ = await create_reviewer_invitation(
                s, owner_user_id=owner_a, organization_id=org_a, invited_email=email3
            )
            flow3 = await create_invitation_auth_flow(s, token=tok3)
        id3 = VerifiedJwtIdentity(
            user_id=rev_3,
            email=email3,
            email_verified=True,
            full_name="R3",
            auth_provider="supabase",
        )
        barrier3 = asyncio.Barrier(2)

        async def _cancel3() -> str:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier3.wait(), timeout=10.0)
                await cancel_reviewer_invitation(
                    s, owner_user_id=owner_a, organization_id=org_a, invitation_id=inv3.id
                )
                return "cancelled"

        async def _redeem3() -> str:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier3.wait(), timeout=10.0)
                await redeem_invitation_auth_flow(s, identity=id3, flow_id=flow3.flow_id)
                return "redeemed"

        cc_a, cc_b = await asyncio.gather(_cancel3(), _redeem3(), return_exceptions=True)
        assert not any(
            isinstance(x, BaseException) and not isinstance(x, ConflictError) for x in (cc_a, cc_b)
        )
    finally:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await seed_conn.execute(
                "DELETE FROM organization_invitations WHERE organization_id = $1", org_a
            )
            await seed_conn.execute(
                "DELETE FROM organization_memberships WHERE organization_id = $1", org_a
            )
            for u in (owner_a, rev_1, rev_2, rev_3):
                await seed_conn.execute("DELETE FROM user_profiles WHERE id = $1", u)
            await seed_conn.execute("DELETE FROM clients WHERE id = $1", org_a)
        await seed_conn.close()
        await dispose_db_engine(engine)
