"""Live PostgreSQL verification tests for Phase 1 (Migration 16, constraints, backfill, locks)."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.auth.dependencies import _resolve_prod_auth_context
from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.core.errors import ConflictError, ForbiddenError
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.memberships import (
    check_ownership_consistency,
    create_organization_membership,
    list_user_memberships,
    revoke_organization_membership,
    suspend_organization_membership,
    transfer_organization_ownership,
)
from backend.db.tenancy import (
    list_authorized_organizations_for_staff,
    verify_staff_org_membership,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole, MembershipStatus
from backend.schemas.shared.enums import Role
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)

EXPECTED_MIGRATION_16 = "20261205180000_sanjeet_identity_and_organization_memberships.sql"


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Set RELAY_TEST_POSTGRES_URL to an isolated local PostgreSQL instance to run "
            "Phase 1 live PostgreSQL verification tests."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    return raw_url, schema


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def test_postgres_migration_16_backfill_idempotency_and_failure_rollback() -> None:
    url, _ = _resolve_live_pg()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    all_migs = discover_migrations(DEFAULT_MIGRATIONS_DIR)
    migs_1_to_15 = [m for m in all_migs if m.name < EXPECTED_MIGRATION_16]

    backfill_schema = f"relay_p1_bf_{uuid4().hex[:8]}"
    conflict_schema = f"relay_p1_cf_{uuid4().hex[:8]}"

    conn = await asyncpg.connect(raw_dsn)
    try:
        # 1. Backfill verification schema: apply Migrations 1..15 first
        rc_pre = await apply_migrations_on_connection(
            conn, schema=backfill_schema, migrations=migs_1_to_15, dry_run=False
        )
        assert rc_pre == 0

        org_a = uuid4()
        org_b = uuid4()
        cli_a = uuid4()
        cli_b = uuid4()
        rev_1 = uuid4()
        adm_1 = uuid4()
        doc_1 = uuid4()
        now = datetime.now(UTC)

        async with conn.transaction():
            await conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(backfill_schema)};")
            await conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, owner_user_id, created_at, updated_at) "
                "VALUES ($1, 'PG Org A', $2, '29', 'pvt_ltd', 'monthly', TRUE, $3, $4, $4), "
                "($5, 'PG Org B', $6, '29', 'pvt_ltd', 'monthly', TRUE, NULL, $4, $4)",
                org_a,
                _gstin("29AABCA1100A1Z"),
                cli_a,
                now,
                org_b,
                _gstin("29AABCB2200B1Z"),
            )
            await conn.execute(
                "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
                "is_active, created_at, updated_at) VALUES "
                "($1, $2, 'client', 'Cli A', 'clia@pg.test', TRUE, $7, $7), "
                "($3, $4, 'client', 'Cli B', 'clib@pg.test', TRUE, $7, $7), "
                "($5, NULL, 'reviewer', 'Rev 1', 'rev1@pg.test', TRUE, $7, $7), "
                "($6, NULL, 'admin', 'Adm 1', 'adm1@pg.test', TRUE, $7, $7)",
                cli_a,
                org_a,
                cli_b,
                org_b,
                rev_1,
                adm_1,
                now,
            )
            await conn.execute(
                "INSERT INTO staff_organization_memberships (id, user_id, staff_role, "
                "organization_id, is_active, granted_by, created_at, updated_at) VALUES "
                "($1, $2, 'reviewer', $3, TRUE, NULL, $4, $4), "
                "($5, $6, 'admin', $3, TRUE, NULL, $4, $4)",
                uuid4(),
                rev_1,
                org_a,
                now,
                uuid4(),
                adm_1,
            )
            await conn.execute(
                "INSERT INTO documents (id, organization_id, client_uploaded_by, "
                "client_uploader_role, kind, status, storage_path, original_filename, "
                "content_type, size_bytes, created_at, updated_at) "
                "VALUES ($1, $2, $3, 'client', 'invoice', 'uploaded', $4, 'a.pdf', "
                "'application/pdf', 100, $5, $5)",
                doc_1,
                org_a,
                cli_a,
                f"{org_a}/a.pdf",
                now,
            )

        # Apply Migration 16 on PostgreSQL (executes DO $$ preflight & backfill)
        rc_16 = await apply_migrations_on_connection(
            conn, schema=backfill_schema, migrations=all_migs, dry_run=False
        )
        assert rc_16 == 0

        # Idempotent re-run of runner
        rc_16_again = await apply_migrations_on_connection(
            conn, schema=backfill_schema, migrations=all_migs, dry_run=False
        )
        assert rc_16_again == 0

        async with conn.transaction():
            await conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(backfill_schema)};")
            rows = await conn.fetch(
                "SELECT user_id, organization_id, role, is_owner, status "
                "FROM organization_memberships ORDER BY role, user_id"
            )
            assert len(rows) == 3  # 2 clients + 1 reviewer; legacy admin NOT promoted
            by_user = {(r["user_id"], r["organization_id"]): r for r in rows}
            assert by_user[(cli_a, org_a)]["role"] == "client"
            assert by_user[(cli_a, org_a)]["is_owner"] is True
            assert by_user[(cli_b, org_b)]["role"] == "client"
            assert by_user[(cli_b, org_b)]["is_owner"] is True
            assert by_user[(rev_1, org_a)]["role"] == "reviewer"
            assert by_user[(rev_1, org_a)]["is_owner"] is False
            assert all(r["user_id"] != adm_1 for r in rows)

            # Sole client org_b had clients.owner_user_id synchronized
            org_b_owner = await conn.fetchval(
                "SELECT owner_user_id FROM clients WHERE id = $1", org_b
            )
            assert org_b_owner == cli_b

            # Legacy admin preserved in staff_organization_memberships & documents intact
            adm_som = await conn.fetchval(
                "SELECT count(*) FROM staff_organization_memberships "
                "WHERE user_id = $1 AND staff_role = 'admin'",
                adm_1,
            )
            assert adm_som == 1
            assert await conn.fetchval("SELECT count(*) FROM documents WHERE id = $1", doc_1) == 1

        # 2. Failure rollback verification: ambiguous owner_user_id (NULL with 2 client users)
        await apply_migrations_on_connection(
            conn, schema=conflict_schema, migrations=migs_1_to_15, dry_run=False
        )
        async with conn.transaction():
            await conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(conflict_schema)};")
            amb_org = uuid4()
            u1, u2 = uuid4(), uuid4()
            await conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, owner_user_id, created_at, updated_at) "
                "VALUES ($1, 'Amb Org', $2, '29', 'pvt_ltd', 'monthly', TRUE, NULL, $3, $3)",
                amb_org,
                _gstin("29AABCC3300C1Z"),
                now,
            )
            await conn.execute(
                "INSERT INTO user_profiles (id, organization_id, role, display_name, "
                "is_active, created_at, updated_at) VALUES "
                "($1, $3, 'client', 'U1', TRUE, $4, $4), ($2, $3, 'client', 'U2', TRUE, $4, $4)",
                u1,
                u2,
                amb_org,
                now,
            )

        with pytest.raises(asyncpg.RaiseError, match="Backfill preflight failed"):
            await apply_migrations_on_connection(
                conn, schema=conflict_schema, migrations=all_migs, dry_run=False
            )

        # Verify atomic rollback: no partial table or schema_migrations entry
        async with conn.transaction():
            await conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(conflict_schema)};")
            assert (
                await conn.fetchval("SELECT to_regclass('organization_memberships') IS NOT NULL")
                is False
            )
            recorded = await conn.fetchval(
                "SELECT count(*) FROM schema_migrations WHERE filename = $1",
                EXPECTED_MIGRATION_16,
            )
            assert recorded == 0
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {quote_schema_ident(backfill_schema)} CASCADE;")
        await conn.execute(f"DROP SCHEMA IF EXISTS {quote_schema_ident(conflict_schema)} CASCADE;")
        await conn.close()


async def test_postgres_constraints_concurrency_and_authorization() -> None:
    url, schema = _resolve_live_pg()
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
    org_b = uuid4()
    cli_a = uuid4()
    cli_a2 = uuid4()
    rev_1 = uuid4()
    adm_1 = uuid4()
    now = datetime.now(UTC)

    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    seed_conn = await asyncpg.connect(raw_dsn)
    try:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await seed_conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, created_at, updated_at) VALUES "
                "($1, 'PG Concurrency A', $2, '29', 'pvt_ltd', 'monthly', TRUE, $5, $5), "
                "($3, 'PG Concurrency B', $4, '29', 'pvt_ltd', 'monthly', TRUE, $5, $5)",
                org_a,
                _gstin(f"29AABCP{org_a.int % 9000 + 1000}A1Z"),
                org_b,
                _gstin(f"29AABDQ{org_b.int % 9000 + 1000}B1Z"),
                now,
            )
            await seed_conn.execute(
                "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
                "is_active, created_at, updated_at) VALUES "
                "($1, $5, 'client', 'Cli A', $6, TRUE, $10, $10), "
                "($2, $5, 'client', 'Cli A2', $7, TRUE, $10, $10), "
                "($3, NULL, 'reviewer', 'Rev 1', $8, TRUE, $10, $10), "
                "($4, NULL, 'admin', 'Adm 1', $9, TRUE, $10, $10)",
                cli_a,
                cli_a2,
                rev_1,
                adm_1,
                org_a,
                f"clia-{cli_a.hex[:8]}@pg.test",
                f"clia2-{cli_a2.hex[:8]}@pg.test",
                f"rev1-{rev_1.hex[:8]}@pg.test",
                f"adm1-{adm_1.hex[:8]}@pg.test",
                now,
            )
            await seed_conn.execute(
                "INSERT INTO staff_organization_memberships (id, user_id, staff_role, "
                "organization_id, is_active, granted_by, created_at, updated_at) VALUES "
                "($1, $2, 'admin', $3, TRUE, NULL, $4, $4)",
                uuid4(),
                adm_1,
                org_a,
                now,
            )

        # 1. PostgreSQL native CHECK & partial unique index enforcement
        with pytest.raises(asyncpg.CheckViolationError):
            await seed_conn.execute(
                f'INSERT INTO "{schema}".organization_memberships '
                "(id, user_id, organization_id, role, is_owner, status, created_at, updated_at) "
                "VALUES ($1, $2, $3, 'admin', FALSE, 'active', $4, $4)",
                uuid4(),
                adm_1,
                org_a,
                now,
            )
        with pytest.raises(asyncpg.CheckViolationError):
            await seed_conn.execute(
                f'INSERT INTO "{schema}".organization_memberships '
                "(id, user_id, organization_id, role, is_owner, status, created_at, updated_at) "
                "VALUES ($1, $2, $3, 'reviewer', TRUE, 'active', $4, $4)",
                uuid4(),
                rev_1,
                org_a,
                now,
            )

        # 2. Seed initial Client owner + Dual-role Reviewer via repository
        async with factory() as s, s.begin():
            await create_organization_membership(
                s, user_id=cli_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
            )
            await create_organization_membership(
                s, user_id=cli_a, organization_id=org_b, role=BusinessRole.reviewer
            )

        # 3. Concurrent PostgreSQL ownership transfers across 2 independent sessions
        barrier = asyncio.Barrier(2)

        async def _transfer(target: UUID) -> str:
            async with factory() as s, s.begin():
                await asyncio.wait_for(barrier.wait(), timeout=10.0)
                await transfer_organization_ownership(
                    s,
                    organization_id=org_a,
                    current_owner_user_id=cli_a,
                    new_owner_user_id=target,
                )
                return str(target)

        t1, t2 = await asyncio.gather(_transfer(cli_a2), _transfer(rev_1), return_exceptions=True)
        wins = [r for r in (t1, t2) if isinstance(r, str)]
        losses = [r for r in (t1, t2) if isinstance(r, BaseException)]
        assert len(wins) == 1 and len(losses) == 1
        assert isinstance(losses[0], ForbiddenError)

        winning_owner = UUID(wins[0])
        async with factory() as s:
            assert await check_ownership_consistency(s, organization_id=org_a) == []
            # Owner cannot be suspended or revoked
            with pytest.raises(ConflictError):
                await suspend_organization_membership(
                    s, organization_id=org_a, target_user_id=winning_owner
                )
            with pytest.raises(ConflictError):
                await revoke_organization_membership(
                    s, organization_id=org_a, target_user_id=winning_owner
                )

            # Dual-role authorization + legacy Admin blocked from business permissions
            ctx_b = await _resolve_prod_auth_context(s, user_id=cli_a, org_header=str(org_b))
            assert ctx_b.role == Role.reviewer and ctx_b.organization_id == org_b
            with pytest.raises(ForbiddenError):
                await verify_staff_org_membership(
                    s, user_id=adm_1, expected_role=Role.admin, organization_id=org_a
                )
            assert (
                await list_authorized_organizations_for_staff(
                    s, user_id=adm_1, expected_role=Role.admin
                )
                == []
            )

        # 4. Revocation preserves history & allows re-invitation in PG
        async with factory() as s, s.begin():
            revoked = await revoke_organization_membership(
                s, organization_id=org_b, target_user_id=cli_a
            )
            assert revoked.status == MembershipStatus.revoked
        async with factory() as s:
            with pytest.raises(ForbiddenError):
                await _resolve_prod_auth_context(s, user_id=cli_a, org_header=str(org_b))
        async with factory() as s, s.begin():
            reinvited = await create_organization_membership(
                s, user_id=cli_a, organization_id=org_b, role=BusinessRole.reviewer
            )
            assert reinvited.id != revoked.id
            hist = await list_user_memberships(s, user_id=cli_a, include_inactive=True)
            assert len([m for m in hist.memberships if m.organization_id == org_b]) == 2
    finally:
        async with seed_conn.transaction():
            await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            for u in (cli_a, cli_a2, rev_1, adm_1):
                await seed_conn.execute(
                    "DELETE FROM organization_memberships WHERE user_id = $1", u
                )
                await seed_conn.execute(
                    "DELETE FROM staff_organization_memberships WHERE user_id = $1", u
                )
            for u in (cli_a, cli_a2, rev_1, adm_1):
                await seed_conn.execute("DELETE FROM user_profiles WHERE id = $1", u)
            for o in (org_a, org_b):
                await seed_conn.execute("DELETE FROM clients WHERE id = $1", o)
        await seed_conn.close()
        await dispose_db_engine(engine)
