"""PostgreSQL 17 integration test for Migration 22 (`cess_amount` & `round_off` on expenses)."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.db.bookkeeping.masters import (
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.tables import accounting_expenses_table
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.documents import clients_table, user_profiles_table
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import ExpenseCreate, FinancialPeriodCreate
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    create_accounting_expense,
    post_accounting_expense,
)
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _resolve_pg_test_config() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    schema = os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    if not raw_url:
        pytest.skip("RELAY_TEST_POSTGRES_URL not configured.")
    validated = validate_db_schema(schema)
    if "test" not in validated.lower():
        pytest.fail(f"Refusing non-test schema '{validated}'.")
    return raw_url, validated


@pytest.mark.asyncio
async def test_postgres_migration_22_expense_cess_and_round_off() -> None:
    url, schema = _resolve_pg_test_config()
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
    engine = create_db_engine(settings, pool_size=4, max_overflow=2)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid4()
    reviewer_id = uuid4()
    now = datetime.now(UTC)
    four_digits = f"{(org_id.int % 9000) + 1000}"
    unique_gstin = _gstin(f"29AABCM{four_digits}A1Z")

    try:
        async with maker() as s, s.begin():
            await s.execute(
                sa.insert(clients_table).values(
                    id=org_id,
                    name=f"PG M22 Biz {str(org_id)[:8]}",
                    gstin=unique_gstin,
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
                    display_name="PG M22 Reviewer",
                    email=f"pg-m22-{str(reviewer_id)[:8]}@test.local",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            await seed_default_chart_of_accounts(s, organization_id=org_id, currency="INR")
            await create_financial_period(
                s,
                organization_id=org_id,
                payload=FinancialPeriodCreate(period_code="2026-11"),
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )

        # Negative cess_amount rejected at DB CHECK constraint level
        with pytest.raises(IntegrityError):
            async with maker() as s, s.begin():
                await s.execute(
                    sa.insert(accounting_expenses_table).values(
                        id=uuid4(),
                        organization_id=org_id,
                        vendor_name="Neg Cess Vendor",
                        expense_date=date(2026, 11, 8),
                        period="2026-11",
                        currency="INR",
                        taxable_amount=Decimal("100.00"),
                        cgst_amount=Decimal("9.00"),
                        sgst_amount=Decimal("9.00"),
                        igst_amount=Decimal("0.00"),
                        cess_amount=Decimal("-1.00"),
                        round_off=Decimal("0.00"),
                        total_amount=Decimal("117.00"),
                        expense_classification="business",
                        is_business_expense=True,
                        category_confidence=Decimal("1.0000"),
                        workflow_status="draft",
                        created_at=now,
                        updated_at=now,
                    )
                )

        # Valid cess_amount + round_off persists and posts balanced GL journal in PG17
        async with maker() as s, s.begin():
            exp = await create_accounting_expense(
                s,
                organization_id=org_id,
                payload=ExpenseCreate(
                    vendor_name="Cess & Roundoff Supplies",
                    expense_date=date(2026, 11, 9),
                    taxable_amount=Decimal("200.00"),
                    cgst_amount=Decimal("18.00"),
                    sgst_amount=Decimal("18.00"),
                    cess_amount=Decimal("4.00"),
                    round_off=Decimal("0.25"),
                    total_amount=Decimal("240.25"),
                ),
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            assert exp.cess_amount == Decimal("4.00")
            assert exp.round_off == Decimal("0.25")
            exp = await approve_accounting_expense(
                s,
                organization_id=org_id,
                expense_id=exp.id,
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            posted, journal = await post_accounting_expense(
                s,
                organization_id=org_id,
                expense_id=exp.id,
                actor_user_id=reviewer_id,
                actor_role="reviewer",
            )
            assert posted.workflow_status.value == "posted"
            assert journal.total_debit == Decimal("240.25")
            assert journal.total_credit == Decimal("240.25")
    finally:
        quoted = quote_schema_ident(schema)
        async with maker() as s, s.begin():
            for tbl in (
                "audit_events",
                "bookkeeping_audit_events",
                "review_proposal_versions",
                "review_items",
                "bookkeeping_review_items",
                "accounting_expenses",
                "ledger_entries",
                "journal_entries",
                "financial_periods",
                "accounts",
                "user_profiles",
                "clients",
            ):
                col = "id" if tbl in ("user_profiles", "clients") else "organization_id"
                val = reviewer_id if tbl == "user_profiles" else org_id
                await s.execute(sa.text(f"DELETE FROM {quoted}.{tbl} WHERE {col} = :v"), {"v": val})
        await dispose_db_engine(engine)
