"""Opt-in live PostgreSQL integration tests for concurrency, locks, and DB CHECK/UNIQUE rules.

Runs ONLY when RELAY_TEST_POSTGRES_URL is explicitly configured and targets a schema whose
name includes 'test' (never public, auth, storage, or user developer/prod schemas).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.core.errors import ConflictError
from backend.db.bookkeeping.accounting import (
    create_journal_entry,
    get_accounting_invoice,
    reverse_journal_entry,
)
from backend.db.bookkeeping.masters import (
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.reconciliation import create_bank_account
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.documents import clients_table, user_profiles_table
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceWorkflowStatus,
    FinancialPeriodCreate,
    JournalEntryCreate,
    JournalLineInput,
)
from backend.schemas.bookkeeping import PartyInfo
from backend.schemas.reconciliation import (
    BankAccountCreate,
    MatchRunRequest,
    ReconciliationSessionCreate,
)
from backend.services.bookkeeping.accounting import (
    create_accounting_invoice,
    post_accounting_invoice,
)
from backend.services.bookkeeping.reconciliation import (
    complete_reconciliation,
    create_reconciliation_session,
    import_csv_bank_statement,
    run_deterministic_matching,
)
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)

_FORBIDDEN_TEST_SCHEMAS: frozenset[str] = frozenset(
    {
        "public",
        "auth",
        "storage",
        "extensions",
        "pg_catalog",
        "information_schema",
        "relay_dev",
        "relay_lead",
        "relay_sanjeet",
        "relay_demo",
    }
)


def _resolve_live_test_config() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Live PostgreSQL integration tests skipped: set RELAY_TEST_POSTGRES_URL and "
            "RELAY_TEST_POSTGRES_SCHEMA (explicit test schema containing 'test') to enable."
        )
    raw_schema = os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    schema = validate_db_schema(raw_schema)
    if schema in _FORBIDDEN_TEST_SCHEMAS or "test" not in schema.lower():
        pytest.fail(
            f"Refusing to run PostgreSQL integration tests against non-test schema '{schema}'. "
            "Schema name must include 'test' and never target user/reserved schemas."
        )
    return raw_url, schema


@asynccontextmanager
async def _isolated_pg_env() -> AsyncIterator[
    tuple[AsyncEngine, async_sessionmaker[AsyncSession], str]
]:
    url, schema = _resolve_live_test_config()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(raw_dsn)
    try:
        migrations = discover_migrations(DEFAULT_MIGRATIONS_DIR)
        await apply_migrations_on_connection(
            conn, schema=schema, migrations=migrations, dry_run=False
        )
    finally:
        await conn.close()

    settings = Settings(DATABASE_URL=url, DB_SCHEMA=schema, _env_file=None)
    engine = create_db_engine(settings, pool_size=6, max_overflow=4)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker, schema
    finally:
        await dispose_db_engine(engine)


async def _seed_temp_tenant(
    maker: async_sessionmaker[AsyncSession],
) -> tuple[UUID, UUID]:
    org_id = uuid4()
    reviewer_id = uuid4()
    now = datetime.now(UTC)
    async with maker() as s, s.begin():
        await s.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name=f"PG Test Co {str(org_id)[:8]}",
                gstin="29AABCS1429B1ZS",
                state_code="29",
                business_type="pvt_ltd",
                filing_frequency="monthly",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        await s.execute(
            sa.insert(user_profiles_table).values(
                id=reviewer_id,
                organization_id=None,
                role="reviewer",
                display_name="PG Integration Reviewer",
                email=f"pg-rev-{str(reviewer_id)[:8]}@test.local",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
    return org_id, reviewer_id


async def _cleanup_temp_tenant(
    maker: async_sessionmaker[AsyncSession],
    *,
    org_id: UUID,
    reviewer_id: UUID,
    schema: str,
) -> None:
    quoted = quote_schema_ident(schema)
    delete_order = (
        "bank_match_links",
        "bank_transactions",
        "reconciliation_sessions",
        "bank_statements",
        "bank_accounts",
        "bookkeeping_review_items",
        "bookkeeping_audit_events",
        "accounting_expenses",
        "accounting_invoices",
        "ledger_entries",
        "accounting_parties",
        "journal_entries",
        "financial_periods",
        "accounts",
    )
    async with maker() as s, s.begin():
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.accounting_invoices "
                "SET posted_journal_id = NULL, last_reversed_journal_id = NULL, "
                "last_reversal_journal_id = NULL WHERE organization_id = :org"
            ),
            {"org": org_id},
        )
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.accounting_expenses "
                "SET posted_journal_id = NULL, last_reversed_journal_id = NULL, "
                "last_reversal_journal_id = NULL WHERE organization_id = :org"
            ),
            {"org": org_id},
        )
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.journal_entries "
                "SET reversal_of_journal_id = NULL, reversed_by_journal_id = NULL "
                "WHERE organization_id = :org"
            ),
            {"org": org_id},
        )
        for table in delete_order:
            await s.execute(
                sa.text(f"DELETE FROM {quoted}.{table} WHERE organization_id = :org"),
                {"org": org_id},
            )
        await s.execute(
            sa.text(f"DELETE FROM {quoted}.user_profiles WHERE id = :uid"),
            {"uid": reviewer_id},
        )
        await s.execute(
            sa.text(f"DELETE FROM {quoted}.clients WHERE id = :org"),
            {"org": org_id},
        )


async def test_postgres_concurrency_constraints_reversal_and_reconciliation() -> None:
    async with _isolated_pg_env() as (_engine, maker, schema):
        org_id, reviewer_id = await _seed_temp_tenant(maker)
        try:
            # Seed COA cleanly
            async with maker() as s, s.begin():
                accts = await seed_default_chart_of_accounts(s, organization_id=org_id)
            by_code = {a.code: a for a in accts}

            # 1. Concurrent overlapping financial-period creation
            async def _create_overlap(code: str, start_d: date, end_d: date) -> str:
                async with maker() as s, s.begin():
                    try:
                        await create_financial_period(
                            s,
                            organization_id=org_id,
                            payload=FinancialPeriodCreate(
                                period_code=code, start_date=start_d, end_date=end_d
                            ),
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        )
                        return "ok"
                    except ConflictError:
                        return "conflict"

            p_res = await asyncio.gather(
                _create_overlap("2026-11", date(2026, 11, 1), date(2026, 11, 30)),
                _create_overlap("2026-12", date(2026, 11, 15), date(2026, 12, 15)),
            )
            assert sorted(p_res) == ["conflict", "ok"]

            # Ensure 2026-11 exists for remaining tests
            async with maker() as s:
                existing_p = (
                    await s.execute(
                        sa.text(
                            "SELECT period_code FROM financial_periods WHERE organization_id = :org"
                        ),
                        {"org": org_id},
                    )
                ).scalar_one()
                if existing_p != "2026-11":
                    async with s.begin():
                        await s.execute(
                            sa.text("DELETE FROM financial_periods WHERE organization_id = :org"),
                            {"org": org_id},
                        )
                        await create_financial_period(
                            s,
                            organization_id=org_id,
                            payload=FinancialPeriodCreate(period_code="2026-11"),
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        )

            # 2. Concurrent idempotent journal posting
            async def _post_same_journal() -> UUID:
                async with maker() as s, s.begin():
                    j = await create_journal_entry(
                        s,
                        organization_id=org_id,
                        payload=JournalEntryCreate(
                            entry_date=date(2026, 11, 1),
                            memo="Concurrent Capital",
                            idempotency_key="pg-concurrent-open",
                            auto_post=True,
                            lines=[
                                JournalLineInput(
                                    account_id=by_code["1010"].id, debit=Decimal("1000.00")
                                ),
                                JournalLineInput(
                                    account_id=by_code["3000"].id, credit=Decimal("1000.00")
                                ),
                            ],
                        ),
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    )
                    return j.id

            jids = await asyncio.gather(_post_same_journal(), _post_same_journal())
            assert len(set(jids)) == 1

            # 3. Partial unique index uq_bank_accounts_org_gl_active & concurrent bank creation
            async def _create_bank(last4: str) -> str:
                async with maker() as s, s.begin():
                    try:
                        await create_bank_account(
                            s,
                            organization_id=org_id,
                            payload=BankAccountCreate(
                                account_name=f"Bank {last4}",
                                bank_name="HDFC",
                                account_number_last4=last4,
                                gl_account_id=by_code["1010"].id,
                            ),
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        )
                        return "ok"
                    except ConflictError:
                        return "conflict"

            b_res = await asyncio.gather(_create_bank("4321"), _create_bank("4322"))
            assert sorted(b_res) == ["conflict", "ok"]

            async with maker() as s:
                bank_id = UUID(
                    str(
                        (
                            await s.execute(
                                sa.text(
                                    "SELECT id FROM bank_accounts WHERE organization_id = :org"
                                ),
                                {"org": org_id},
                            )
                        ).scalar_one()
                    )
                )

            # 4. PostgreSQL regex CHECK enforcement (e.g. bad IFSC blocked even via raw SQL!)
            async with maker() as s:
                with pytest.raises(IntegrityError):
                    async with s.begin():
                        await s.execute(
                            sa.text(
                                "INSERT INTO bank_accounts "
                                "(id, organization_id, account_name, bank_name, "
                                "account_number_last4, ifsc_code, currency, gl_account_id) "
                                "VALUES (:id, :org, 'Bad IFSC', 'HDFC', '9999', "
                                "'INVALID1234', 'INR', :gl)"
                            ),
                            {"id": uuid4(), "org": org_id, "gl": by_code["1000"].id},
                        )

            # 5. Concurrent CSV statement import deduplication (identical SHA + overlap)
            csv_data = (
                b"Date,Narration,Credit,Balance\n"
                b"2026-11-05,NEFT PG CLIENT INV-PG-01,1000.00,2000.00\n"
            )
            csv_overlap = (
                b"Transaction Date,Narration,Deposit Amt.,Closing Balance\n"
                b"05/11/2026,NEFT PG CLIENT INV-PG-01,1000.00,2000.00\n"
            )

            async def _imp_same() -> tuple[bool, int]:
                async with maker() as s, s.begin():
                    res = await import_csv_bank_statement(
                        s,
                        organization_id=org_id,
                        bank_account_id=bank_id,
                        raw_bytes=csv_data,
                        original_filename=f"stmt_{uuid4()}.csv",
                    )
                    return res.reused_existing_statement, res.statement.imported_count

            same_res = await asyncio.gather(_imp_same(), _imp_same())
            assert sorted(same_res) == [(False, 1), (True, 1)]

            async def _imp_overlap() -> int:
                async with maker() as s, s.begin():
                    res = await import_csv_bank_statement(
                        s,
                        organization_id=org_id,
                        bank_account_id=bank_id,
                        raw_bytes=csv_overlap,
                        original_filename="overlap.csv",
                    )
                    return res.statement.imported_count

            assert await _imp_overlap() == 0

            # 6. Concurrent journal reversal atomicity & duplicate rejection
            async with maker() as s, s.begin():
                inv = await create_accounting_invoice(
                    s,
                    organization_id=org_id,
                    payload=AccountingInvoiceCreate(
                        direction="sales",
                        party=PartyInfo(name="PG Client"),
                        invoice_number="INV-PG-01",
                        invoice_date=date(2026, 11, 4),
                        taxable_total=Decimal("1000.00"),
                        grand_total=Decimal("1000.00"),
                    ),
                )
                _, inv_j = await post_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )

            async def _reverse_inv() -> str:
                async with maker() as s, s.begin():
                    try:
                        await reverse_journal_entry(
                            s,
                            organization_id=org_id,
                            journal_id=inv_j.id,
                            reversal_date=date(2026, 11, 5),
                            reason="PG concurrency reversal test",
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        )
                        return "ok"
                    except ConflictError:
                        return "conflict"

            r_res = await asyncio.gather(_reverse_inv(), _reverse_inv())
            assert sorted(r_res) == ["conflict", "ok"]
            async with maker() as s:
                synced = await get_accounting_invoice(s, organization_id=org_id, invoice_id=inv.id)
                assert synced is not None
                assert synced.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
                assert synced.posted_journal_id is None
                assert synced.last_reversed_journal_id == inv_j.id

            # Repost approved invoice and match to bank 1010!
            async with maker() as s, s.begin():
                from backend.services.bookkeeping.accounting import approve_accounting_invoice

                await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                await post_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )

            # 7. Concurrent matching attempts serialize via advisory lock
            async def _run_match() -> int:
                async with maker() as s, s.begin():
                    mr = await run_deterministic_matching(
                        s,
                        organization_id=org_id,
                        bank_account_id=bank_id,
                        request=MatchRunRequest(period="2026-11"),
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    )
                    return mr.auto_matched_count

            m_counts = await asyncio.gather(_run_match(), _run_match())
            assert sorted(m_counts) == [0, 1]

            # 8. Concurrent reconciliation completion
            async with maker() as s, s.begin():
                sess = await create_reconciliation_session(
                    s,
                    organization_id=org_id,
                    payload=ReconciliationSessionCreate(
                        bank_account_id=bank_id,
                        period="2026-11",
                        statement_opening_balance=Decimal("1000.00"),
                        statement_closing_balance=Decimal("2000.00"),
                    ),
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )

            async def _complete() -> str:
                async with maker() as s, s.begin():
                    done = await complete_reconciliation(
                        s,
                        organization_id=org_id,
                        session_id=sess.id,
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    )
                    return done.status.value

            c_res = await asyncio.gather(_complete(), _complete())
            assert c_res == ["completed", "completed"]

            # Even importing a new unseen txn overlapping completed window is rejected
            async with maker() as s:
                with pytest.raises(ConflictError):
                    async with s.begin():
                        await import_csv_bank_statement(
                            s,
                            organization_id=org_id,
                            bank_account_id=bank_id,
                            raw_bytes=(
                                b"Date,Narration,Debit,Balance\n"
                                b"2026-11-10,NEW UNSEEN TXN IN CLOSED REC,50.00,1950.00\n"
                            ),
                        )
        finally:
            await _cleanup_temp_tenant(maker, org_id=org_id, reviewer_id=reviewer_id, schema=schema)
