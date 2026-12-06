"""Live PostgreSQL concurrency, lock-ordering, crash-recovery & Migration 11/12 integration tests.

Runs ONLY against the isolated schema ``relay_test_integration`` when
``RELAY_TEST_POSTGRES_URL`` and ``RELAY_TEST_POSTGRES_SCHEMA=relay_test_integration``
are configured. Refuses to execute against ``public`` or ``relay_sanjeet``.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings
from backend.core.errors import ConflictError, ForbiddenError, NotFoundError
from backend.db.bookkeeping.masters import create_financial_period, seed_default_chart_of_accounts
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.reviews import (
    ReviewGoneError,
    approve_review_item,
    invalidate_unconsumed_reviews_for_entity,
)
from backend.db.runtime.tables import review_items_table
from backend.db.tax.gst_returns import (
    get_tax_return_draft_by_id,
    list_filing_attempts_for_draft,
)
from backend.integrations.gst_provider import DeterministicMockGSTFilingProvider
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    FinancialPeriodCreate,
    PartyInfo,
)
from backend.schemas.tax import (
    FilingAttemptStatus,
    FilingDispatchState,
    GstReturnType,
    TaxFilingWorkflowStatus,
)
from backend.services.bookkeeping.accounting import (
    approve_accounting_invoice,
    create_accounting_invoice,
    post_accounting_invoice,
)
from backend.services.tax.gst_service import (
    poll_gst_filing_status,
    prepare_gstr1_return,
    request_gst_return_approval,
    submit_gst_return_filing,
)


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _require_pg_config() -> tuple[str, str]:
    url = os.getenv("RELAY_TEST_POSTGRES_URL")
    schema = os.getenv("RELAY_TEST_POSTGRES_SCHEMA")
    if not url or not schema:
        pytest.skip(
            "RELAY_TEST_POSTGRES_URL and RELAY_TEST_POSTGRES_SCHEMA must be set for PG tests."
        )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        raise RuntimeError(
            f"Refusing to run PG tax integration tests against schema '{schema}'; "
            "must be an isolated test schema."
        )
    return url, schema


@asynccontextmanager
async def _open_pg_maker() -> AsyncIterator[
    tuple[AsyncEngine, async_sessionmaker[AsyncSession], str]
]:
    url, schema = _require_pg_config()
    settings = Settings(DATABASE_URL=url, DB_SCHEMA=schema, _env_file=None)
    engine = create_db_engine(settings, pool_size=10, max_overflow=10)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker, schema
    finally:
        await dispose_db_engine(engine)


def _unique_org_gstin(org_id: UUID) -> str:
    hx = org_id.hex
    pan_letters = "".join(chr(ord("A") + int(c, 16)) for c in hx[:5])
    pan_digits = f"{int(hx[5:9], 16) % 10000:04d}"
    pan_end = chr(ord("A") + int(hx[9], 16))
    return _gstin(f"29{pan_letters}{pan_digits}{pan_end}1Z")


async def _seed_pg_tax_tenant(
    maker: async_sessionmaker[AsyncSession],
    *,
    period: str = "2026-11",
) -> tuple[UUID, UUID, UUID, UUID]:
    org_id = uuid4()
    client_id = uuid4()
    rev1_id = uuid4()
    rev2_id = uuid4()
    now = datetime.now(UTC)
    async with maker() as s, s.begin():
        await s.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name=f"PG Tax Tenant {str(org_id)[:8]}",
                gstin=_unique_org_gstin(org_id),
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
                [
                    {
                        "id": client_id,
                        "organization_id": org_id,
                        "role": "client",
                        "display_name": "PG Tax Client",
                        "email": f"tc-{str(client_id)[:8]}@test.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": rev1_id,
                        "organization_id": None,
                        "role": "reviewer",
                        "display_name": "PG Tax Reviewer 1",
                        "email": f"tr1-{str(rev1_id)[:8]}@test.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": rev2_id,
                        "organization_id": None,
                        "role": "admin",
                        "display_name": "PG Tax Admin 2",
                        "email": f"tr2-{str(rev2_id)[:8]}@test.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )
        await seed_default_chart_of_accounts(s, organization_id=org_id)
        await create_financial_period(
            s,
            organization_id=org_id,
            payload=FinancialPeriodCreate(period_code=period),
            actor_user_id=rev1_id,
            actor_role="reviewer",
        )
        inv = await create_accounting_invoice(
            s,
            organization_id=org_id,
            payload=AccountingInvoiceCreate(
                direction="sales",
                invoice_number=f"PG-INV-{str(org_id)[:6]}",
                invoice_date=date(2026, 11, 15),
                party=PartyInfo(
                    name="Buyer Maharashtra Co",
                    gstin=_gstin("27AABCC1234A1Z"),
                    state_code="27",
                ),
                lines=[
                    AccountingInvoiceLineInput(
                        description="SaaS Services",
                        hsn_code="998314",
                        quantity=Decimal("1.00"),
                        unit_price=Decimal("10000.00"),
                        taxable_value=Decimal("10000.00"),
                        gst_rate=Decimal("18.00"),
                        igst=Decimal("1800.00"),
                    )
                ],
                place_of_supply="27",
                taxable_total=Decimal("10000.00"),
                igst_total=Decimal("1800.00"),
                grand_total=Decimal("11800.00"),
            ),
            actor_user_id=rev1_id,
            actor_role="reviewer",
        )
        await approve_accounting_invoice(
            s,
            organization_id=org_id,
            invoice_id=inv.id,
            actor_user_id=rev2_id,
            actor_role="admin",
        )
        await post_accounting_invoice(
            s,
            organization_id=org_id,
            invoice_id=inv.id,
            actor_user_id=rev1_id,
            actor_role="reviewer",
        )
    return org_id, client_id, rev1_id, rev2_id


async def _cleanup_pg_tax_tenant(
    maker: async_sessionmaker[AsyncSession],
    *,
    schema: str,
    org_id: UUID,
    user_ids: tuple[UUID, ...],
) -> None:
    quoted = f'"{schema}"'
    stmts = [
        (
            f"UPDATE {quoted}.tax_return_drafts SET review_item_id = NULL "
            "WHERE organization_id = :org"
        ),
        (
            f"UPDATE {quoted}.review_items SET predecessor_review_id = NULL "
            "WHERE organization_id = :org"
        ),
        (
            f"UPDATE {quoted}.review_proposal_versions SET predecessor_version_id = NULL "
            "WHERE organization_id = :org"
        ),
        (f"UPDATE {quoted}.tool_executions SET review_item_id = NULL WHERE organization_id = :org"),
        *(
            f"DELETE FROM {quoted}.{tbl} WHERE organization_id = :org"
            for tbl in (
                "tax_filing_attempts",
                "tax_return_versions",
                "tax_discrepancies",
                "tax_reconciliations",
                "tax_return_drafts",
                "tax_periods",
                "simulated_actions",
                "audit_events",
                "review_proposal_versions",
                "review_items",
                "tool_executions",
                "bookkeeping_review_items",
                "bookkeeping_audit_events",
                "accounting_invoices",
                "ledger_entries",
                "accounting_parties",
                "journal_entries",
                "financial_periods",
                "accounts",
            )
        ),
    ]
    for attempt_idx in range(2):
        try:
            async with maker() as s, s.begin():
                for stmt in stmts:
                    await s.execute(sa.text(stmt), {"org": org_id})
                for uid in user_ids:
                    await s.execute(
                        sa.text(f"DELETE FROM {quoted}.user_profiles WHERE id = :uid"),
                        {"uid": uid},
                    )
                await s.execute(
                    sa.text(f"DELETE FROM {quoted}.clients WHERE id = :org"),
                    {"org": org_id},
                )
            return
        except Exception:
            if attempt_idx == 1:
                raise


def _assert_not_pg_deadlock(exc: BaseException) -> None:
    text = f"{type(exc).__name__}: {exc}".lower()
    assert "40p01" not in text and "deadlock" not in text, f"Unexpected PG deadlock: {text}"


@pytest.mark.asyncio
async def test_pg_tax_migrations_11_12_schema_constraints_and_tenancy() -> None:
    """Verify Migrations 11 & 12 tables, constraints, indexes, and tenant isolation in PG."""
    async with _open_pg_maker() as (_eng, maker, schema):
        org_a, client_a, rev1, rev2 = await _seed_pg_tax_tenant(maker)
        org_b, client_b, rev_b1, rev_b2 = await _seed_pg_tax_tenant(maker)
        try:
            async with maker() as s:
                tbl_rows = (
                    (
                        await s.execute(
                            sa.text(
                                "SELECT table_name FROM information_schema.tables "
                                "WHERE table_schema = :sc ORDER BY table_name"
                            ),
                            {"sc": schema},
                        )
                    )
                    .scalars()
                    .all()
                )
                for t in (
                    "tax_periods",
                    "tax_return_drafts",
                    "tax_return_versions",
                    "tax_reconciliations",
                    "tax_discrepancies",
                    "tax_filing_attempts",
                ):
                    assert t in tbl_rows

                cols = (
                    (
                        await s.execute(
                            sa.text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = :sc AND table_name = 'tax_filing_attempts'"
                            ),
                            {"sc": schema},
                        )
                    )
                    .scalars()
                    .all()
                )
                for c in (
                    "is_live_statutory_filing",
                    "dispatch_state",
                    "dispatch_intent_at",
                    "dispatched_at",
                    "request_metadata",
                ):
                    assert c in cols

                mig_count = (
                    await s.execute(sa.text(f'SELECT COUNT(*) FROM "{schema}".schema_migrations'))
                ).scalar_one()
                assert int(mig_count) >= 12

            async with maker() as s, s.begin():
                d_a = await prepare_gstr1_return(
                    s,
                    organization_id=org_a,
                    period="2026-11",
                    actor_user_id=rev1,
                    actor_role="reviewer",
                )
            async with maker() as s:
                with pytest.raises(NotFoundError):
                    await get_tax_return_draft_by_id(s, organization_id=org_b, draft_id=d_a.id)
        finally:
            await _cleanup_pg_tax_tenant(
                maker, schema=schema, org_id=org_a, user_ids=(client_a, rev1, rev2)
            )
            await _cleanup_pg_tax_tenant(
                maker, schema=schema, org_id=org_b, user_ids=(client_b, rev_b1, rev_b2)
            )


@pytest.mark.asyncio
async def test_pg_tax_concurrency_and_lock_order_no_deadlocks() -> None:
    """VER-NEW-02: hammer 5 concurrent PG tax/HITL races with Barrier(2) & verify 0 deadlocks."""
    async with _open_pg_maker() as (_eng, maker, schema):
        # Race 1: Simultaneous approve_review_item & submit_gst_return_filing
        org1, c1, r1, r2 = await _seed_pg_tax_tenant(maker)
        try:
            async with maker() as s, s.begin():
                d1 = await prepare_gstr1_return(
                    s,
                    organization_id=org1,
                    period="2026-11",
                    actor_user_id=r1,
                    actor_role="reviewer",
                )
                d1_req, rev1_row = await request_gst_return_approval(
                    s, organization_id=org1, draft_id=d1.id, actor_user_id=r1, actor_role="reviewer"
                )
            b1 = asyncio.Barrier(2)

            async def _approve1() -> str:
                await b1.wait()
                try:
                    async with maker() as sa_sess, sa_sess.begin():
                        await approve_review_item(
                            sa_sess,
                            organization_id=org1,
                            review_id=rev1_row["id"],
                            decided_by=r2,
                            actor_role="admin",
                        )
                    return "approved"
                except BaseException as exc:
                    _assert_not_pg_deadlock(exc)
                    return type(exc).__name__

            async def _submit1() -> str:
                await b1.wait()
                try:
                    async with maker() as sb_sess:
                        await submit_gst_return_filing(
                            sb_sess,
                            organization_id=org1,
                            draft_id=d1_req.id,
                            idempotency_key="pg-race-1",
                            actor_user_id=r2,
                            actor_role="admin",
                            provider=DeterministicMockGSTFilingProvider(),
                        )
                    return "submitted"
                except (ConflictError, ForbiddenError, ReviewGoneError) as exc:
                    _assert_not_pg_deadlock(exc)
                    return type(exc).__name__

            out1 = await asyncio.gather(_approve1(), _submit1(), return_exceptions=False)
            assert "approved" in out1
        finally:
            await _cleanup_pg_tax_tenant(maker, schema=schema, org_id=org1, user_ids=(c1, r1, r2))

        # Race 2: Simultaneous approve_review_item & prepare_gstr1_return (invalidation vs approval)
        org2, c2, r2_1, r2_2 = await _seed_pg_tax_tenant(maker)
        try:
            async with maker() as s, s.begin():
                d2 = await prepare_gstr1_return(
                    s,
                    organization_id=org2,
                    period="2026-11",
                    actor_user_id=r2_1,
                    actor_role="reviewer",
                )
                d2_req, rev2_row = await request_gst_return_approval(
                    s,
                    organization_id=org2,
                    draft_id=d2.id,
                    actor_user_id=r2_1,
                    actor_role="reviewer",
                )
                assert d2_req.id == d2.id
                # Post a second invoice after v1 review request so prepare_gstr1_return hashes v2
                inv2 = await create_accounting_invoice(
                    s,
                    organization_id=org2,
                    payload=AccountingInvoiceCreate(
                        direction="sales",
                        invoice_number=f"PG-INV2-{str(org2)[:6]}",
                        invoice_date=date(2026, 11, 20),
                        party=PartyInfo(
                            name="Buyer Maharashtra Co",
                            gstin=_gstin("27AABCC1234A1Z"),
                            state_code="27",
                        ),
                        lines=[
                            AccountingInvoiceLineInput(
                                description="Additional Services",
                                hsn_code="998314",
                                quantity=Decimal("1.00"),
                                unit_price=Decimal("5000.00"),
                                taxable_value=Decimal("5000.00"),
                                gst_rate=Decimal("18.00"),
                                igst=Decimal("900.00"),
                            )
                        ],
                        place_of_supply="27",
                        taxable_total=Decimal("5000.00"),
                        igst_total=Decimal("900.00"),
                        grand_total=Decimal("5900.00"),
                    ),
                    actor_user_id=r2_1,
                    actor_role="reviewer",
                )
                await approve_accounting_invoice(
                    s,
                    organization_id=org2,
                    invoice_id=inv2.id,
                    actor_user_id=r2_2,
                    actor_role="admin",
                )
                await post_accounting_invoice(
                    s,
                    organization_id=org2,
                    invoice_id=inv2.id,
                    actor_user_id=r2_1,
                    actor_role="reviewer",
                )
            b2 = asyncio.Barrier(2)

            async def _approve2() -> str:
                await b2.wait()
                try:
                    async with maker() as sa_sess, sa_sess.begin():
                        await approve_review_item(
                            sa_sess,
                            organization_id=org2,
                            review_id=rev2_row["id"],
                            decided_by=r2_2,
                            actor_role="admin",
                        )
                    return "approved"
                except (ConflictError, ForbiddenError, ReviewGoneError) as exc:
                    _assert_not_pg_deadlock(exc)
                    return type(exc).__name__

            async def _regen2() -> str:
                await b2.wait()
                try:
                    async with maker() as sb_sess, sb_sess.begin():
                        await prepare_gstr1_return(
                            sb_sess,
                            organization_id=org2,
                            period="2026-11",
                            actor_user_id=r2_1,
                            actor_role="reviewer",
                        )
                    return "regenerated"
                except (ConflictError, ForbiddenError, ReviewGoneError) as exc:
                    _assert_not_pg_deadlock(exc)
                    return type(exc).__name__

            res2 = await asyncio.gather(_approve2(), _regen2(), return_exceptions=False)
            assert "regenerated" in res2 or "approved" in res2
        finally:
            await _cleanup_pg_tax_tenant(
                maker, schema=schema, org_id=org2, user_ids=(c2, r2_1, r2_2)
            )

        # Race 3: Simultaneous invalidate_unconsumed_reviews_for_entity vs approval request
        org3, c3, r3_1, r3_2 = await _seed_pg_tax_tenant(maker)
        try:
            async with maker() as s, s.begin():
                d3 = await prepare_gstr1_return(
                    s,
                    organization_id=org3,
                    period="2026-11",
                    actor_user_id=r3_1,
                    actor_role="reviewer",
                )
            b3 = asyncio.Barrier(2)

            async def _inv3() -> str:
                await b3.wait()
                async with maker() as sa_sess, sa_sess.begin():
                    await invalidate_unconsumed_reviews_for_entity(
                        sa_sess,
                        organization_id=org3,
                        entity_type="tax_return_draft",
                        entity_id=d3.id,
                        reason="concurrent_race",
                    )
                return "invalidated"

            async def _req3() -> str:
                await b3.wait()
                try:
                    async with maker() as sb_sess, sb_sess.begin():
                        await request_gst_return_approval(
                            sb_sess,
                            organization_id=org3,
                            draft_id=d3.id,
                            actor_user_id=r3_1,
                            actor_role="reviewer",
                        )
                    return "requested"
                except ConflictError as exc:
                    _assert_not_pg_deadlock(exc)
                    return "conflict"

            out3 = await asyncio.gather(_inv3(), _req3(), return_exceptions=False)
            assert set(out3) <= {"invalidated", "requested", "conflict"}
        finally:
            await _cleanup_pg_tax_tenant(
                maker, schema=schema, org_id=org3, user_ids=(c3, r3_1, r3_2)
            )

        # Race 4: Two simultaneous submit_gst_return_filing requests on the same approved draft
        org4, c4, r4_1, r4_2 = await _seed_pg_tax_tenant(maker)
        try:
            async with maker() as s, s.begin():
                d4 = await prepare_gstr1_return(
                    s,
                    organization_id=org4,
                    period="2026-11",
                    actor_user_id=r4_1,
                    actor_role="reviewer",
                )
                d4_req, rev4 = await request_gst_return_approval(
                    s,
                    organization_id=org4,
                    draft_id=d4.id,
                    actor_user_id=r4_1,
                    actor_role="reviewer",
                )
                await approve_review_item(
                    s,
                    organization_id=org4,
                    review_id=rev4["id"],
                    decided_by=r4_2,
                    actor_role="admin",
                )
            b4 = asyncio.Barrier(2)
            shared_store4: dict[str, dict[str, Any]] = {}

            async def _sub4(idx: int) -> str:
                await b4.wait()
                try:
                    async with maker() as sess:
                        att, _ = await submit_gst_return_filing(
                            sess,
                            organization_id=org4,
                            draft_id=d4_req.id,
                            idempotency_key=f"race4-{idx}",
                            actor_user_id=r4_2,
                            actor_role="admin",
                            provider=DeterministicMockGSTFilingProvider(
                                provider_store=shared_store4
                            ),
                        )
                        return att.status.value
                except (ConflictError, ForbiddenError, ReviewGoneError) as exc:
                    _assert_not_pg_deadlock(exc)
                    return "blocked"

            res4 = await asyncio.gather(_sub4(1), _sub4(2), return_exceptions=False)
            assert res4.count("acknowledged") == 1
            assert res4.count("blocked") == 1
            assert len(shared_store4["submissions_by_idem"]) == 1
        finally:
            await _cleanup_pg_tax_tenant(
                maker, schema=schema, org_id=org4, user_ids=(c4, r4_1, r4_2)
            )

        # Race 5: Concurrent review expiration racing with submission
        org5, c5, r5_1, r5_2 = await _seed_pg_tax_tenant(maker)
        try:
            async with maker() as s, s.begin():
                d5 = await prepare_gstr1_return(
                    s,
                    organization_id=org5,
                    period="2026-11",
                    actor_user_id=r5_1,
                    actor_role="reviewer",
                )
                d5_req, rev5 = await request_gst_return_approval(
                    s,
                    organization_id=org5,
                    draft_id=d5.id,
                    actor_user_id=r5_1,
                    actor_role="reviewer",
                )
                await approve_review_item(
                    s,
                    organization_id=org5,
                    review_id=rev5["id"],
                    decided_by=r5_2,
                    actor_role="admin",
                )
                # Force expiry strictly in DB before barrier
                await s.execute(
                    sa.update(review_items_table)
                    .where(review_items_table.c.id == rev5["id"])
                    .values(expires_at=datetime.now(UTC) - timedelta(seconds=5))
                )
            async with maker() as s:
                with pytest.raises(ReviewGoneError):
                    await submit_gst_return_filing(
                        s,
                        organization_id=org5,
                        draft_id=d5_req.id,
                        idempotency_key="expired-race-5",
                        actor_user_id=r5_2,
                        actor_role="admin",
                        provider=DeterministicMockGSTFilingProvider(),
                    )
        finally:
            await _cleanup_pg_tax_tenant(
                maker, schema=schema, org_id=org5, user_ids=(c5, r5_1, r5_2)
            )


class _PgCrashSim(BaseException):
    """Simulated worker crash across real committed PostgreSQL transactions."""


@pytest.mark.asyncio
async def test_pg_real_multi_transaction_crash_and_recovery() -> None:
    """VER-NEW-01 on real PG: TX A & TX A2 persist across worker crash and recover via poll."""
    async with _open_pg_maker() as (_eng, maker, schema):
        org_id, c_id, r1, r2 = await _seed_pg_tax_tenant(maker)
        try:
            async with maker() as s, s.begin():
                d = await prepare_gstr1_return(
                    s,
                    organization_id=org_id,
                    period="2026-11",
                    actor_user_id=r1,
                    actor_role="reviewer",
                )
                d_req, rev = await request_gst_return_approval(
                    s,
                    organization_id=org_id,
                    draft_id=d.id,
                    actor_user_id=r1,
                    actor_role="reviewer",
                )
                await approve_review_item(
                    s,
                    organization_id=org_id,
                    review_id=rev["id"],
                    decided_by=r2,
                    actor_role="admin",
                )
            assert d_req.return_type == GstReturnType.gstr_1

            # 1) Real PG pre-dispatch crash after TX A commit -> inspect from NEW session 2!
            pg_store: dict[str, dict[str, Any]] = {}
            async with maker() as s_crash:
                with pytest.raises(_PgCrashSim):
                    await submit_gst_return_filing(
                        s_crash,
                        organization_id=org_id,
                        draft_id=d_req.id,
                        idempotency_key="pg-pre-crash",
                        actor_user_id=r2,
                        actor_role="admin",
                        provider=DeterministicMockGSTFilingProvider(provider_store=pg_store),
                        fault_injector=lambda stg: (
                            _raise_pg(stg) if stg == "after_intent_commit_before_dispatch" else None
                        ),
                    )
            assert pg_store.get("submissions_by_idem", {}) == {}
            async with maker() as s_chk:
                atts = await list_filing_attempts_for_draft(
                    s_chk, organization_id=org_id, draft_id=d_req.id
                )
                assert len(atts) == 1
                assert atts[0].dispatch_state == FilingDispatchState.intent_reserved
            # Fail-closed guard: calling poll or submit inside an active PG transaction raises 409
            async with maker() as s_dirty, s_dirty.begin():
                with pytest.raises(ConflictError):
                    await poll_gst_filing_status(
                        s_dirty,
                        organization_id=org_id,
                        attempt_id=atts[0].id,
                        actor_user_id=r2,
                        actor_role="admin",
                        provider=DeterministicMockGSTFilingProvider(provider_store=pg_store),
                    )
            async with maker() as s_rec:
                polled, polled_d = await poll_gst_filing_status(
                    s_rec,
                    organization_id=org_id,
                    attempt_id=atts[0].id,
                    actor_user_id=r2,
                    actor_role="admin",
                    provider=DeterministicMockGSTFilingProvider(provider_store=pg_store),
                )
                assert polled.status == FilingAttemptStatus.failed
                assert polled_d.status == TaxFilingWorkflowStatus.approved

            # 2) PG post-dispatch crash after TX A2 + provider accept -> recover from session 3!
            async with maker() as s_post_crash:
                with pytest.raises(_PgCrashSim):
                    await submit_gst_return_filing(
                        s_post_crash,
                        organization_id=org_id,
                        draft_id=d_req.id,
                        idempotency_key="pg-post-crash",
                        actor_user_id=r2,
                        actor_role="admin",
                        provider=DeterministicMockGSTFilingProvider(provider_store=pg_store),
                        fault_injector=lambda stg: (
                            _raise_pg(stg)
                            if stg == "after_provider_response_before_reconcile"
                            else None
                        ),
                    )
            assert len(pg_store["submissions_by_idem"]) == 1
            async with maker() as s_chk2:
                atts2 = await list_filing_attempts_for_draft(
                    s_chk2, organization_id=org_id, draft_id=d_req.id
                )
                pending_att = next(a for a in atts2 if a.idempotency_key == "pg-post-crash")
                assert pending_att.dispatch_state == FilingDispatchState.dispatching
            async with maker() as s_rec2:
                done_att, done_d = await poll_gst_filing_status(
                    s_rec2,
                    organization_id=org_id,
                    attempt_id=pending_att.id,
                    actor_user_id=r2,
                    actor_role="admin",
                    provider=DeterministicMockGSTFilingProvider(provider_store=pg_store),
                )
                assert len(pg_store["submissions_by_idem"]) == 1
                assert done_att.status == FilingAttemptStatus.acknowledged
                assert done_d.status == TaxFilingWorkflowStatus.filed_and_acknowledged
        finally:
            await _cleanup_pg_tax_tenant(
                maker, schema=schema, org_id=org_id, user_ids=(c_id, r1, r2)
            )


def _raise_pg(stage: str) -> Any:
    raise _PgCrashSim(stage)


@pytest.mark.asyncio
async def test_postgres_tax_summary_readiness_and_prepare_across_all_filing_frequencies() -> None:
    """Verify monthly, quarterly (QRMP), composition, and none schemes on live PG 17."""
    from backend.core.errors import ValidationError
    from backend.db.tax.gst_returns import get_tax_period
    from backend.services.tax.gst_service import (
        compute_gst_period_summary,
        get_gst_readiness,
        run_gst_reconciliation,
    )

    period = "2026-12"
    async with _open_pg_maker() as (_engine, maker, schema):
        created: list[tuple[UUID, tuple[UUID, ...]]] = []
        try:
            for freq in ("monthly", "quarterly", "composition", "none"):
                org_id = uuid4()
                rev_id = uuid4()
                created.append((org_id, (rev_id,)))
                now = datetime.now(UTC)
                gstin_val = None if freq == "none" else _unique_org_gstin(org_id)
                async with maker() as s, s.begin():
                    await s.execute(
                        sa.insert(clients_table).values(
                            id=org_id,
                            name=f"PG Scheme {freq} {str(org_id)[:6]}",
                            gstin=gstin_val,
                            state_code="29",
                            business_type="pvt_ltd",
                            filing_frequency=freq,
                            is_active=True,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    await s.execute(
                        sa.insert(user_profiles_table).values(
                            id=rev_id,
                            organization_id=None,
                            role="reviewer",
                            display_name=f"Rev {freq}",
                            email=f"rev-{freq}-{str(rev_id)[:8]}@test.local",
                            is_active=True,
                            created_at=now,
                            updated_at=now,
                        )
                    )

                # GET readiness & summary on empty/unposted period must NOT write tax_periods rows
                async with maker() as s_ro, s_ro.begin():
                    readiness = await get_gst_readiness(
                        s_ro, organization_id=org_id, period=period, persist_period=False
                    )
                    summary = await compute_gst_period_summary(
                        s_ro, organization_id=org_id, period=period
                    )
                    tp_after_get = await get_tax_period(s_ro, organization_id=org_id, period=period)

                assert tp_after_get is None
                assert summary.tax_period is None
                assert summary.readiness.filing_frequency == freq
                assert readiness.filing_frequency == freq

                if freq in ("monthly", "quarterly"):
                    assert readiness.is_ready_for_preparation is True
                    async with maker() as s_prep, s_prep.begin():
                        draft = await prepare_gstr1_return(
                            s_prep,
                            organization_id=org_id,
                            period=period,
                            change_reason=f"Scheme {freq} test",
                            actor_user_id=rev_id,
                            actor_role="reviewer",
                        )
                        tp_after_prep = await get_tax_period(
                            s_prep, organization_id=org_id, period=period
                        )
                    assert draft.period == period
                    assert tp_after_prep is not None
                    expected_tp_freq = "monthly" if freq == "monthly" else "qrmp"
                    assert tp_after_prep.filing_frequency == expected_tp_freq
                elif freq == "composition":
                    assert readiness.is_ready_for_preparation is False
                    assert any("Composition Scheme" in b for b in readiness.blockers)
                    with pytest.raises(ValidationError, match="Composition Scheme"):
                        async with maker() as s_bad, s_bad.begin():
                            await prepare_gstr1_return(
                                s_bad,
                                organization_id=org_id,
                                period=period,
                                change_reason="Should fail",
                                actor_user_id=rev_id,
                                actor_role="reviewer",
                            )
                    with pytest.raises(ValidationError, match="Composition Scheme"):
                        async with maker() as s_rec, s_rec.begin():
                            await run_gst_reconciliation(
                                s_rec,
                                organization_id=org_id,
                                period=period,
                                actor_user_id=rev_id,
                            )
                    async with maker() as s_chk:
                        assert (
                            await get_tax_period(s_chk, organization_id=org_id, period=period)
                            is None
                        )
                else:  # none
                    assert readiness.is_ready_for_preparation is False
                    assert any("not GST-registered" in b for b in readiness.blockers)
                    assert not any("missing or invalid" in b.lower() for b in readiness.blockers)
                    with pytest.raises(ValidationError, match="not GST-registered"):
                        async with maker() as s_bad, s_bad.begin():
                            await prepare_gstr1_return(
                                s_bad,
                                organization_id=org_id,
                                period=period,
                                change_reason="Should fail",
                                actor_user_id=rev_id,
                                actor_role="reviewer",
                            )
                    async with maker() as s_chk:
                        assert (
                            await get_tax_period(s_chk, organization_id=org_id, period=period)
                            is None
                        )
        finally:
            for oid, uids in created:
                await _cleanup_pg_tax_tenant(maker, schema=schema, org_id=oid, user_ids=uids)
