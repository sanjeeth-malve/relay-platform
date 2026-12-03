"""Opt-in live PostgreSQL integration tests for concurrency, locks, and DB CHECK/UNIQUE rules.

Runs ONLY when RELAY_TEST_POSTGRES_URL is explicitly configured and targets a schema whose
name includes 'test' (never public, auth, storage, or user developer/prod schemas).
"""

from __future__ import annotations

import asyncio
import os
import re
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
from backend.core.errors import ConflictError, ForbiddenError
from backend.db.bookkeeping.accounting import (
    create_journal_entry,
    get_accounting_expense,
    get_accounting_invoice,
    list_accounting_expenses_keyset,
    list_accounting_invoices_keyset,
    reverse_journal_entry,
)
from backend.db.bookkeeping.masters import (
    create_financial_period,
    create_review_item,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.reconciliation import create_bank_account
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    bank_match_links_table,
    bank_transactions_table,
    bookkeeping_review_items_table,
    journal_entries_table,
)
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.document_extractions import document_extractions_table
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceWorkflowStatus,
    FinancialPeriodCreate,
    JournalEntryCreate,
    JournalLineInput,
)
from backend.schemas.bookkeeping import PartyInfo
from backend.schemas.bookkeeping_workflow import (
    ApplyBankReconciliationMatchesInput,
    PostApprovedExpenseInput,
    PostApprovedInvoiceInput,
    PrepareExpenseFromExtractionInput,
    PrepareInvoiceFromExtractionInput,
)
from backend.schemas.reconciliation import (
    BankAccountCreate,
    ManualMatchCreateRequest,
    MatchRunRequest,
    MatchTargetType,
    ReconciliationSessionCreate,
)
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    approve_accounting_invoice,
    create_accounting_invoice,
    post_accounting_expense,
    post_accounting_invoice,
)
from backend.services.bookkeeping.monthly_close import (
    tool_apply_bank_reconciliation_matches,
    tool_post_approved_expense,
    tool_post_approved_invoice,
    tool_prepare_expense_from_extraction,
    tool_prepare_invoice_from_extraction,
)
from backend.services.bookkeeping.reconciliation import (
    apply_manual_match,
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
    four_digits = f"{(org_id.int % 9000) + 1000}"
    gstin_prefix = f"29AABCT{four_digits}A1Z"
    unique_gstin = f"{gstin_prefix}{compute_gstin_check_digit(gstin_prefix)}"
    async with maker() as s, s.begin():
        await s.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name=f"PG Test Co {str(org_id)[:8]}",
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
        "simulated_actions",
        "audit_events",
        "workflow_checkpoints",
        "review_information_requests",
        "review_proposal_versions",
        "review_items",
        "tool_executions",
        "agent_runs",
        "task_events",
        "task_documents",
        "tasks",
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
        "document_extractions",
        "documents",
    )
    async with maker() as s, s.begin():
        for extra_stmt in (
            (
                f"UPDATE {quoted}.review_items "
                "SET predecessor_review_id = NULL "
                "WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.review_proposal_versions "
                "SET predecessor_version_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.tool_executions "
                "SET review_item_id = NULL WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.document_extractions "
                "SET task_id = NULL, agent_run_id = NULL, corrected_by = NULL "
                "WHERE organization_id = :org"
            ),
            (
                f"UPDATE {quoted}.bookkeeping_review_items "
                "SET task_id = NULL WHERE organization_id = :org"
            ),
        ):
            await s.execute(sa.text(extra_stmt), {"org": org_id})
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.accounting_invoices "
                "SET posted_journal_id = NULL, last_reversed_journal_id = NULL, "
                "last_reversal_journal_id = NULL, extraction_id = NULL, document_id = NULL "
                "WHERE organization_id = :org"
            ),
            {"org": org_id},
        )
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.accounting_expenses "
                "SET posted_journal_id = NULL, last_reversed_journal_id = NULL, "
                "last_reversal_journal_id = NULL, extraction_id = NULL, document_id = NULL "
                "WHERE organization_id = :org"
            ),
            {"org": org_id},
        )
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.bank_statements "
                "SET extraction_id = NULL, document_id = NULL WHERE organization_id = :org"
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
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.accounting_parties "
                "SET opening_balance_journal_id = NULL WHERE organization_id = :org"
            ),
            {"org": org_id},
        )
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.bank_transactions "
                "SET adjustment_journal_id = NULL WHERE organization_id = :org"
            ),
            {"org": org_id},
        )
        await s.execute(
            sa.text(
                f"UPDATE {quoted}.bank_match_links "
                "SET settlement_journal_id = NULL WHERE organization_id = :org"
            ),
            {"org": org_id},
        )
        await s.execute(
            sa.text(f"UPDATE {quoted}.accounts SET parent_id = NULL WHERE organization_id = :org"),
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


async def test_postgres_phase5_concurrency_and_lock_guarantees() -> None:
    """Verify PostgreSQL advisory locks, partial unique indexes, and posting races under PG."""
    async with _isolated_pg_env() as (_engine, maker, schema):
        org_id, reviewer_id = await _seed_temp_tenant(maker)
        try:
            now = datetime(2026, 11, 15, tzinfo=UTC)
            inv_doc_id = uuid4()
            exp_doc_id = uuid4()
            inv_ext_id = uuid4()
            exp_ext_id = uuid4()

            async with maker() as s, s.begin():
                accts = await seed_default_chart_of_accounts(s, organization_id=org_id)
                by_code = {a.code: a for a in accts}
                await create_financial_period(
                    s,
                    organization_id=org_id,
                    payload=FinancialPeriodCreate(
                        period_code="2026-11",
                        start_date=date(2026, 11, 1),
                        end_date=date(2026, 11, 30),
                    ),
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                bank_acct = await create_bank_account(
                    s,
                    organization_id=org_id,
                    payload=BankAccountCreate(
                        account_name="PG Phase5 Bank",
                        bank_name="HDFC",
                        account_number_last4="8899",
                        gl_account_id=by_code["1010"].id,
                        currency="INR",
                        opening_balance=Decimal("0.00"),
                    ),
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                await s.execute(
                    sa.insert(documents_table).values(
                        [
                            {
                                "id": inv_doc_id,
                                "organization_id": org_id,
                                "client_uploaded_by": None,
                                "client_uploader_role": None,
                                "staff_uploaded_by": reviewer_id,
                                "staff_uploader_role": "reviewer",
                                "kind": "invoice",
                                "storage_path": f"{schema}/{org_id}/{inv_doc_id}/inv.png",
                                "status": "processed",
                                "original_filename": "inv.png",
                                "content_type": "image/png",
                                "size_bytes": 128,
                                "uploaded_at": now,
                                "created_at": now,
                                "updated_at": now,
                            },
                            {
                                "id": exp_doc_id,
                                "organization_id": org_id,
                                "client_uploaded_by": None,
                                "client_uploader_role": None,
                                "staff_uploaded_by": reviewer_id,
                                "staff_uploader_role": "reviewer",
                                "kind": "other",
                                "storage_path": f"{schema}/{org_id}/{exp_doc_id}/exp.png",
                                "status": "processed",
                                "original_filename": "exp.png",
                                "content_type": "image/png",
                                "size_bytes": 128,
                                "uploaded_at": now,
                                "created_at": now,
                                "updated_at": now,
                            },
                        ]
                    )
                )
                await s.execute(
                    sa.insert(document_extractions_table).values(
                        [
                            {
                                "id": inv_ext_id,
                                "organization_id": org_id,
                                "document_id": inv_doc_id,
                                "idempotency_key": f"{inv_doc_id}:{'a' * 64}:bookkeeping_v1",
                                "content_sha256": "a" * 64,
                                "extractor_version": "bookkeeping_v1",
                                "llm_mode": "fake",
                                "prompt_version": "bookkeeping_extract_v1",
                                "extraction_method": "fake",
                                "ocr_used": False,
                                "status": "completed",
                                "doc_type": "sales_invoice",
                                "overall_confidence": Decimal("0.9600"),
                                "validation_status": "valid",
                                "extracted_payload": {
                                    "direction": "sales",
                                    "invoice_number": "PG-P5-INV-1",
                                    "invoice_date": "2026-11-10",
                                    "period": "2026-11",
                                    "supplier": {"name": "Sharma", "state_code": "29"},
                                    "buyer": {"name": "Buyer", "state_code": "29"},
                                    "place_of_supply": "29",
                                    "lines": [
                                        {
                                            "description": "Service",
                                            "quantity": "1",
                                            "unit_price": "1000.00",
                                            "taxable_value": "1000.00",
                                            "gst_rate": "18.00",
                                            "cgst": "90.00",
                                            "sgst": "90.00",
                                            "igst": "0.00",
                                        }
                                    ],
                                    "taxable_total": "1000.00",
                                    "cgst_total": "90.00",
                                    "sgst_total": "90.00",
                                    "igst_total": "0.00",
                                    "grand_total": "1180.00",
                                    "currency": "INR",
                                },
                                "field_confidences": {
                                    "invoice_number": 0.96,
                                    "invoice_date": 0.96,
                                    "grand_total": 0.96,
                                },
                                "source_evidence": [],
                                "validation_errors": [],
                                "validation_warnings": [],
                                "attempt_count": 1,
                                "created_at": now,
                                "updated_at": now,
                            },
                            {
                                "id": exp_ext_id,
                                "organization_id": org_id,
                                "document_id": exp_doc_id,
                                "idempotency_key": f"{exp_doc_id}:{'b' * 64}:bookkeeping_v1",
                                "content_sha256": "b" * 64,
                                "extractor_version": "bookkeeping_v1",
                                "llm_mode": "fake",
                                "prompt_version": "bookkeeping_extract_v1",
                                "extraction_method": "fake",
                                "ocr_used": False,
                                "status": "completed",
                                "doc_type": "expense_receipt",
                                "overall_confidence": Decimal("0.9600"),
                                "validation_status": "valid",
                                "extracted_payload": {
                                    "merchant_name": "PG Vendor",
                                    "merchant_state_code": "29",
                                    "place_of_supply": "29",
                                    "receipt_number": "PG-R1",
                                    "receipt_date": "2026-11-11",
                                    "period": "2026-11",
                                    "category_hint": "Operating Expenses",
                                    "category_confidence": 0.95,
                                    "is_business_expense_ambiguous": False,
                                    "lines": [
                                        {
                                            "description": "Cloud",
                                            "quantity": "1",
                                            "unit_price": "500.00",
                                            "taxable_value": "500.00",
                                            "gst_rate": "18.00",
                                            "cgst": "45.00",
                                            "sgst": "45.00",
                                            "igst": "0.00",
                                        }
                                    ],
                                    "taxable_total": "500.00",
                                    "cgst_total": "45.00",
                                    "sgst_total": "45.00",
                                    "igst_total": "0.00",
                                    "grand_total": "590.00",
                                    "currency": "INR",
                                },
                                "field_confidences": {
                                    "invoice_number": 0.96,
                                    "invoice_date": 0.96,
                                    "grand_total": 0.96,
                                },
                                "source_evidence": [],
                                "validation_errors": [],
                                "validation_warnings": [],
                                "attempt_count": 1,
                                "created_at": now,
                                "updated_at": now,
                            },
                        ]
                    )
                )

            # 1. Concurrent prepare_invoice_from_extraction & prepare_expense_from_extraction
            async def _stage_inv() -> UUID:
                async with maker() as s:
                    out = await tool_prepare_invoice_from_extraction(
                        s,
                        PrepareInvoiceFromExtractionInput(
                            organization_id=org_id,
                            extraction_id=inv_ext_id,
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )
                    return out.invoice.id

            async def _stage_exp() -> UUID:
                async with maker() as s:
                    out = await tool_prepare_expense_from_extraction(
                        s,
                        PrepareExpenseFromExtractionInput(
                            organization_id=org_id,
                            extraction_id=exp_ext_id,
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )
                    return out.expense.id

            inv_ids = await asyncio.gather(_stage_inv(), _stage_inv())
            exp_ids = await asyncio.gather(_stage_exp(), _stage_exp())
            assert len(set(inv_ids)) == 1
            assert len(set(exp_ids)) == 1
            async with maker() as s, s.begin():
                all_invs = await list_accounting_invoices_keyset(s, organization_id=org_id)
                all_exps = await list_accounting_expenses_keyset(s, organization_id=org_id)
                assert len(all_invs) == 1 and len(all_exps) == 1

            # 2. Concurrent create_review_item dedup via PG partial unique index
            async def _create_rev() -> UUID:
                async with maker() as s, s.begin():
                    item = await create_review_item(
                        s,
                        organization_id=org_id,
                        entity_type="accounting_invoice",
                        entity_id=inv_ids[0],
                        kind="pg_concurrent_review",
                        summary="Concurrent PG review",
                        evidence={},
                        suggested_action="Review",
                    )
                    return item.id

            rev_ids = await asyncio.gather(_create_rev(), _create_rev())
            assert len(set(rev_ids)) == 1

            # 3. Late pending review item blocks tool_post_approved_invoice under write lock
            async with maker() as s:
                with pytest.raises(ConflictError):
                    await tool_post_approved_invoice(
                        s,
                        PostApprovedInvoiceInput(
                            organization_id=org_id,
                            invoice_id=inv_ids[0],
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )

            # Resolve review, approve & post invoice, then verify concurrent approved bank matching
            quoted = quote_schema_ident(schema)
            async with maker() as s, s.begin():
                await s.execute(
                    sa.text(
                        f"UPDATE {quoted}.bookkeeping_review_items SET status = 'approved' "
                        "WHERE id = :rid"
                    ),
                    {"rid": rev_ids[0]},
                )
                await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv_ids[0],
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
            async with maker() as s:
                await tool_post_approved_invoice(
                    s,
                    PostApprovedInvoiceInput(
                        organization_id=org_id,
                        invoice_id=inv_ids[0],
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    ),
                )
            async with maker() as s, s.begin():
                await import_csv_bank_statement(
                    s,
                    organization_id=org_id,
                    bank_account_id=bank_acct.id,
                    raw_bytes=(
                        b"Date,Narration,Credit,Balance\n"
                        b"2026-11-12,NEFT PG-P5-INV-1 Buyer,1180.00,1180.00\n"
                    ),
                )

            async with maker() as s:
                with pytest.raises(ForbiddenError):
                    await tool_apply_bank_reconciliation_matches(
                        s,
                        ApplyBankReconciliationMatchesInput(
                            organization_id=org_id,
                            bank_account_id=bank_acct.id,
                            period="2026-11",
                            human_approved=False,
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )

            async def _apply_approved() -> int:
                async with maker() as s:
                    res = await tool_apply_bank_reconciliation_matches(
                        s,
                        ApplyBankReconciliationMatchesInput(
                            organization_id=org_id,
                            bank_account_id=bank_acct.id,
                            period="2026-11",
                            post_settlement_journal=True,
                            human_approved=True,
                            approved_by=reviewer_id,
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )
                    return res.auto_matched_count

            apply_counts = await asyncio.gather(_apply_approved(), _apply_approved())
            assert sorted(apply_counts) == [0, 1]
        finally:
            await _cleanup_temp_tenant(maker, org_id=org_id, reviewer_id=reviewer_id, schema=schema)


async def _wait_for_ungranted_advisory_lock(
    maker: async_sessionmaker[AsyncSession], *, min_waiting: int = 1, timeout: float = 5.0
) -> None:
    """Poll pg_locks until another session is actively queued on a PostgreSQL advisory lock."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        async with maker() as probe:
            waiting = int(
                (
                    await probe.execute(
                        sa.text(
                            "SELECT COUNT(*) FROM pg_locks "
                            "WHERE locktype = 'advisory' AND NOT granted"
                        )
                    )
                ).scalar_one()
            )
            if waiting >= min_waiting:
                return
        await asyncio.sleep(0.01)
    raise AssertionError(
        "Timed out waiting for concurrent session to contend on pg_locks advisory lock"
    )


async def test_postgres_phase5_final_barrier_lock_ordering_and_review_post_races(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove ABBA deadlock freedom, SQLSTATEs, and READ COMMITTED review/posting races on PG."""
    import backend.db.bookkeeping.masters as masters_db_mod
    import backend.services.bookkeeping.accounting as accounting_svc_mod

    async with _isolated_pg_env() as (_engine, maker, schema):
        org_id, reviewer_id = await _seed_temp_tenant(maker)
        quoted = quote_schema_ident(schema)
        try:
            now = datetime(2026, 11, 15, tzinfo=UTC)
            async with maker() as s, s.begin():
                accts = await seed_default_chart_of_accounts(s, organization_id=org_id)
                by_code = {a.code: a for a in accts}
                await create_financial_period(
                    s,
                    organization_id=org_id,
                    payload=FinancialPeriodCreate(
                        period_code="2026-11",
                        start_date=date(2026, 11, 1),
                        end_date=date(2026, 11, 30),
                    ),
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                bank_acct = await create_bank_account(
                    s,
                    organization_id=org_id,
                    payload=BankAccountCreate(
                        account_name="PG Lock Order Bank",
                        bank_name="HDFC",
                        account_number_last4="5566",
                        gl_account_id=by_code["1010"].id,
                        currency="INR",
                        opening_balance=Decimal("0.00"),
                    ),
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                imp = await import_csv_bank_statement(
                    s,
                    organization_id=org_id,
                    bank_account_id=bank_acct.id,
                    raw_bytes=(
                        b"Date,Narration,Credit,Balance\n"
                        b"2026-11-12,NEFT INV-BARRIER-1,1180.00,1180.00\n"
                        b"2026-11-14,NEFT INV-BARRIER-2,590.00,1770.00\n"
                    ),
                )
                inv_match = await create_accounting_invoice(
                    s,
                    organization_id=org_id,
                    payload=AccountingInvoiceCreate(
                        direction="sales",
                        party=PartyInfo(name="PG Buyer A", state_code="29"),
                        place_of_supply="29",
                        invoice_number="INV-BARRIER-1",
                        invoice_date=date(2026, 11, 10),
                        period="2026-11",
                        taxable_total=Decimal("1000.00"),
                        cgst_total=Decimal("90.00"),
                        sgst_total=Decimal("90.00"),
                        grand_total=Decimal("1180.00"),
                    ),
                )
                await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv_match.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                _, j_match = await post_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv_match.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )

                inv_match_atomic = await create_accounting_invoice(
                    s,
                    organization_id=org_id,
                    payload=AccountingInvoiceCreate(
                        direction="sales",
                        party=PartyInfo(name="PG Buyer Atomic", state_code="29"),
                        place_of_supply="29",
                        invoice_number="INV-BARRIER-2",
                        invoice_date=date(2026, 11, 13),
                        period="2026-11",
                        taxable_total=Decimal("500.00"),
                        cgst_total=Decimal("45.00"),
                        sgst_total=Decimal("45.00"),
                        grand_total=Decimal("590.00"),
                    ),
                )
                await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv_match_atomic.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                await post_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv_match_atomic.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )

            # 1. Reversal vs Manual Match & Settlement Posting under barrier (zero deadlocks)
            start_barrier_1 = asyncio.Barrier(2)

            async def _reverse_task() -> str:
                async with maker() as s, s.begin():
                    await start_barrier_1.wait()
                    try:
                        await reverse_journal_entry(
                            s,
                            organization_id=org_id,
                            journal_id=j_match.id,
                            reversal_date=date(2026, 11, 20),
                            reason="Concurrent reversal test",
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        )
                        return "reversed"
                    except ConflictError:
                        return "blocked"

            async def _manual_match_task() -> str:
                async with maker() as s, s.begin():
                    await start_barrier_1.wait()
                    try:
                        await apply_manual_match(
                            s,
                            organization_id=org_id,
                            request=ManualMatchCreateRequest(
                                bank_transaction_id=imp.transactions[0].id,
                                target_type=MatchTargetType.invoice,
                                target_id=inv_match.id,
                                post_settlement_journal=True,
                            ),
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        )
                        return "matched"
                    except ConflictError:
                        return "blocked"

            outcome_pair = await asyncio.gather(_reverse_task(), _manual_match_task())
            assert sorted(outcome_pair) in (["blocked", "matched"], ["blocked", "reversed"])

            # 1B. Bank reconciliation concurrency + settlement atomicity (asyncio.Barrier(2))
            match_barrier = asyncio.Barrier(2)

            async def _concurrent_manual_match() -> str:
                async with maker() as s, s.begin():
                    await match_barrier.wait()
                    try:
                        await apply_manual_match(
                            s,
                            organization_id=org_id,
                            request=ManualMatchCreateRequest(
                                bank_transaction_id=imp.transactions[1].id,
                                target_type=MatchTargetType.invoice,
                                target_id=inv_match_atomic.id,
                                post_settlement_journal=True,
                            ),
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        )
                        return "matched"
                    except ConflictError:
                        return "conflict"

            m_outcomes = await asyncio.gather(
                _concurrent_manual_match(), _concurrent_manual_match()
            )
            assert sorted(m_outcomes) == ["conflict", "matched"]
            async with maker() as s:
                links_cnt = int(
                    (
                        await s.execute(
                            sa.select(sa.func.count())
                            .select_from(bank_match_links_table)
                            .where(
                                bank_match_links_table.c.bank_transaction_id
                                == imp.transactions[1].id,
                                bank_match_links_table.c.status == "active",
                            )
                        )
                    ).scalar_one()
                )
                settle_j_cnt = int(
                    (
                        await s.execute(
                            sa.select(sa.func.count())
                            .select_from(journal_entries_table)
                            .where(
                                journal_entries_table.c.organization_id == org_id,
                                journal_entries_table.c.source_type == "bank_transaction",
                                journal_entries_table.c.source_id == imp.transactions[1].id,
                            )
                        )
                    ).scalar_one()
                )
                txn_row = (
                    (
                        await s.execute(
                            sa.select(bank_transactions_table).where(
                                bank_transactions_table.c.id == imp.transactions[1].id
                            )
                        )
                    )
                    .mappings()
                    .one()
                )
                assert links_cnt == 1 and settle_j_cnt == 1
                assert txn_row["match_status"] == "matched"
                assert txn_row["matched_amount"] == Decimal("590.00")

            # 2. Barrier-synchronized extraction staging + review dedup + SQLSTATE checks
            doc_race = uuid4()
            ext_race_a = uuid4()
            ext_race_inv = uuid4()
            ext_race_exp_a = uuid4()
            ext_race_b = uuid4()
            ext_race_exp_post = uuid4()
            async with maker() as s, s.begin():
                await s.execute(
                    sa.insert(documents_table).values(
                        id=doc_race,
                        organization_id=org_id,
                        staff_uploaded_by=reviewer_id,
                        staff_uploader_role="reviewer",
                        kind="invoice",
                        storage_path=f"{schema}/{org_id}/{doc_race}/race.png",
                        status="processed",
                        original_filename="race.png",
                        content_type="image/png",
                        size_bytes=64,
                        uploaded_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await s.execute(
                    sa.insert(document_extractions_table).values(
                        [
                            {
                                "id": ext_race_a,
                                "organization_id": org_id,
                                "document_id": doc_race,
                                "idempotency_key": f"{doc_race}:{'c' * 64}:v1",
                                "content_sha256": "c" * 64,
                                "extractor_version": "v1",
                                "llm_mode": "fake",
                                "prompt_version": "p1",
                                "extraction_method": "fake",
                                "ocr_used": False,
                                "status": "completed",
                                "doc_type": "sales_invoice",
                                "overall_confidence": Decimal("0.9600"),
                                "validation_status": "valid",
                                "extracted_payload": {
                                    "direction": "sales",
                                    "invoice_number": "INV-EXT-BARRIER",
                                    "invoice_date": "2026-11-11",
                                    "period": "2026-11",
                                    "supplier": {"name": "Sharma", "state_code": "29"},
                                    "buyer": {"name": "Ext Buyer", "state_code": "29"},
                                    "place_of_supply": "29",
                                    "lines": [
                                        {
                                            "description": "Svc",
                                            "quantity": "1",
                                            "unit_price": "300.00",
                                            "taxable_value": "300.00",
                                            "gst_rate": "0.00",
                                        }
                                    ],
                                    "taxable_total": "300.00",
                                    "grand_total": "300.00",
                                    "currency": "INR",
                                },
                            },
                            {
                                "id": ext_race_inv,
                                "organization_id": org_id,
                                "document_id": doc_race,
                                "idempotency_key": f"{doc_race}:{'e' * 64}:v2",
                                "content_sha256": "e" * 64,
                                "extractor_version": "v2",
                                "llm_mode": "fake",
                                "prompt_version": "p1",
                                "extraction_method": "fake",
                                "ocr_used": False,
                                "status": "completed",
                                "doc_type": "expense_receipt",
                                "overall_confidence": Decimal("0.9600"),
                                "validation_status": "valid",
                                "extracted_payload": {
                                    "merchant_name": "PG Barrier Expense 1",
                                    "receipt_date": "2026-11-14",
                                    "period": "2026-11",
                                    "category_confidence": 0.96,
                                    "lines": [
                                        {
                                            "description": "Supplies",
                                            "quantity": "1",
                                            "unit_price": "250.00",
                                            "taxable_value": "250.00",
                                            "gst_rate": "0.00",
                                        }
                                    ],
                                    "taxable_total": "250.00",
                                    "grand_total": "250.00",
                                    "currency": "INR",
                                },
                            },
                            {
                                "id": ext_race_exp_a,
                                "organization_id": org_id,
                                "document_id": doc_race,
                                "idempotency_key": f"{doc_race}:{'f' * 64}:v3",
                                "content_sha256": "f" * 64,
                                "extractor_version": "v3",
                                "llm_mode": "fake",
                                "prompt_version": "p1",
                                "extraction_method": "fake",
                                "ocr_used": False,
                                "status": "completed",
                                "doc_type": "expense_receipt",
                                "overall_confidence": Decimal("0.9600"),
                                "validation_status": "valid",
                                "extracted_payload": {
                                    "merchant_name": "PG Barrier Expense 2",
                                    "receipt_date": "2026-11-15",
                                    "period": "2026-11",
                                    "category_confidence": 0.96,
                                    "lines": [
                                        {
                                            "description": "Supplies 2",
                                            "quantity": "1",
                                            "unit_price": "150.00",
                                            "taxable_value": "150.00",
                                            "gst_rate": "0.00",
                                        }
                                    ],
                                    "taxable_total": "150.00",
                                    "grand_total": "150.00",
                                    "currency": "INR",
                                },
                            },
                            {
                                "id": ext_race_exp_post,
                                "organization_id": org_id,
                                "document_id": doc_race,
                                "idempotency_key": f"{doc_race}:{'9' * 64}:v4",
                                "content_sha256": "9" * 64,
                                "extractor_version": "v4",
                                "llm_mode": "fake",
                                "prompt_version": "p1",
                                "extraction_method": "fake",
                                "ocr_used": False,
                                "status": "completed",
                                "doc_type": "expense_receipt",
                                "overall_confidence": Decimal("0.9600"),
                                "validation_status": "valid",
                                "extracted_payload": {
                                    "merchant_name": "PG Barrier Expense 3",
                                    "receipt_date": "2026-11-16",
                                    "period": "2026-11",
                                    "category_confidence": 0.96,
                                    "lines": [
                                        {
                                            "description": "Supplies 3",
                                            "quantity": "1",
                                            "unit_price": "400.00",
                                            "taxable_value": "400.00",
                                            "gst_rate": "0.00",
                                        }
                                    ],
                                    "taxable_total": "400.00",
                                    "grand_total": "400.00",
                                    "currency": "INR",
                                },
                            },
                        ]
                    )
                )

            # Barrier-synchronized concurrent staging (invoice, expense, and pending review)
            stage_inv_barrier = asyncio.Barrier(2)
            stage_exp_barrier = asyncio.Barrier(2)
            rev_dedup_barrier = asyncio.Barrier(2)

            async def _barrier_stage_inv() -> UUID:
                async with maker() as s:
                    await stage_inv_barrier.wait()
                    out = await tool_prepare_invoice_from_extraction(
                        s,
                        PrepareInvoiceFromExtractionInput(
                            organization_id=org_id,
                            extraction_id=ext_race_a,
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )
                    return out.invoice.id

            async def _barrier_stage_exp() -> UUID:
                async with maker() as s:
                    await stage_exp_barrier.wait()
                    out = await tool_prepare_expense_from_extraction(
                        s,
                        PrepareExpenseFromExtractionInput(
                            organization_id=org_id,
                            extraction_id=ext_race_inv,
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )
                    return out.expense.id

            staged_inv_ids = await asyncio.gather(_barrier_stage_inv(), _barrier_stage_inv())
            staged_exp_ids = await asyncio.gather(_barrier_stage_exp(), _barrier_stage_exp())
            assert len(set(staged_inv_ids)) == 1 and len(set(staged_exp_ids)) == 1

            async def _barrier_create_rev() -> UUID:
                async with maker() as s, s.begin():
                    await rev_dedup_barrier.wait()
                    item = await create_review_item(
                        s,
                        organization_id=org_id,
                        entity_type="document",
                        entity_id=doc_race,
                        kind="pg_barrier_dup_doc",
                        summary="Barrier review dedup",
                        evidence={},
                        suggested_action="Deduplicate",
                    )
                    return item.id

            doc_rev_ids = await asyncio.gather(_barrier_create_rev(), _barrier_create_rev())
            assert len(set(doc_rev_ids)) == 1

            # Explicit SQLSTATE checks (23505 & 23514) with savepoint recovery
            async with maker() as s, s.begin():
                with pytest.raises(IntegrityError) as dup_exp_exc:
                    async with s.begin_nested():
                        await s.execute(
                            sa.insert(accounting_expenses_table).values(
                                id=uuid4(),
                                organization_id=org_id,
                                extraction_id=ext_race_inv,
                                expense_date=date(2026, 11, 14),
                                period="2026-11",
                                vendor_name="Dup Exp",
                                expense_classification="business",
                                is_business_expense=True,
                                category_confidence=Decimal("0.9500"),
                                taxable_amount=Decimal("250.00"),
                                cgst_amount=Decimal("0.00"),
                                sgst_amount=Decimal("0.00"),
                                igst_amount=Decimal("0.00"),
                                total_amount=Decimal("250.00"),
                                workflow_status="draft",
                            )
                        )
                assert getattr(dup_exp_exc.value.orig, "sqlstate", None) == "23505"
                with pytest.raises(IntegrityError) as bad_ent_exc:
                    async with s.begin_nested():
                        await s.execute(
                            sa.insert(bookkeeping_review_items_table).values(
                                id=uuid4(),
                                organization_id=org_id,
                                entity_type="nonexistent_entity_type",
                                entity_id=doc_race,
                                kind="bad_ent",
                                summary="Invalid entity",
                                evidence={},
                                suggested_action="Fail",
                                status="pending",
                            )
                        )
                assert getattr(bad_ent_exc.value.orig, "sqlstate", None) == "23514"

            async with maker() as s, s.begin():
                inv_race_a = await create_accounting_invoice(
                    s,
                    organization_id=org_id,
                    payload=AccountingInvoiceCreate(
                        direction="sales",
                        party=PartyInfo(name="PG Race Buyer A", state_code="29"),
                        place_of_supply="29",
                        invoice_number="INV-RACE-A",
                        invoice_date=date(2026, 11, 12),
                        period="2026-11",
                        taxable_total=Decimal("500.00"),
                        cgst_total=Decimal("45.00"),
                        sgst_total=Decimal("45.00"),
                        grand_total=Decimal("590.00"),
                    ),
                )
                await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv_race_a.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                inv_race_b = await create_accounting_invoice(
                    s,
                    organization_id=org_id,
                    payload=AccountingInvoiceCreate(
                        direction="sales",
                        party=PartyInfo(name="PG Race Buyer B", state_code="29"),
                        place_of_supply="29",
                        invoice_number="INV-RACE-B",
                        invoice_date=date(2026, 11, 13),
                        period="2026-11",
                        taxable_total=Decimal("700.00"),
                        cgst_total=Decimal("63.00"),
                        sgst_total=Decimal("63.00"),
                        grand_total=Decimal("826.00"),
                    ),
                )
                await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv_race_b.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                exp_race_a_prep = await tool_prepare_expense_from_extraction(
                    s,
                    PrepareExpenseFromExtractionInput(
                        organization_id=org_id,
                        extraction_id=ext_race_exp_a,
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    ),
                )
                await approve_accounting_expense(
                    s,
                    organization_id=org_id,
                    expense_id=exp_race_a_prep.expense.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )
                exp_post_prep = await tool_prepare_expense_from_extraction(
                    s,
                    PrepareExpenseFromExtractionInput(
                        organization_id=org_id,
                        extraction_id=ext_race_exp_post,
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    ),
                )
                await approve_accounting_expense(
                    s,
                    organization_id=org_id,
                    expense_id=exp_post_prep.expense.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )

            # Case 2A: Invoice Review wins lock BEFORE posting (pg_locks verified) -> ConflictError
            posting_waiting_a = asyncio.Event()
            release_review_a = asyncio.Event()
            orig_create_rev = masters_db_mod.create_review_item

            async def _paused_create_rev(sess: AsyncSession, **kwargs: object) -> object:
                res = await orig_create_rev(sess, **kwargs)  # type: ignore[arg-type]
                if kwargs.get("entity_id") in (inv_race_a.id, exp_race_a_prep.expense.id):
                    posting_waiting_a.set()
                    await release_review_a.wait()
                return res

            monkeypatch.setattr(masters_db_mod, "create_review_item", _paused_create_rev)

            async def _review_a_first() -> None:
                async with maker() as s, s.begin():
                    await masters_db_mod.create_review_item(
                        s,
                        organization_id=org_id,
                        entity_type="accounting_invoice",
                        entity_id=inv_race_a.id,
                        kind="pre_post_race_check",
                        summary="Review wins lock before invoice posting",
                        evidence={},
                        suggested_action="Hold invoice from posting",
                    )

            async def _post_a_blocked() -> str:
                await posting_waiting_a.wait()
                async with maker() as s:
                    try:
                        await tool_post_approved_invoice(
                            s,
                            PostApprovedInvoiceInput(
                                organization_id=org_id,
                                invoice_id=inv_race_a.id,
                                actor_user_id=reviewer_id,
                                actor_role="reviewer",
                            ),
                        )
                        return "posted"
                    except ConflictError:
                        return "blocked"

            t_rev_a = asyncio.create_task(_review_a_first())
            t_post_a = asyncio.create_task(_post_a_blocked())
            await posting_waiting_a.wait()
            await _wait_for_ungranted_advisory_lock(maker)
            release_review_a.set()
            _, post_a_outcome = await asyncio.gather(t_rev_a, t_post_a)
            assert post_a_outcome == "blocked"
            async with maker() as s:
                reloaded_a = await get_accounting_invoice(
                    s, organization_id=org_id, invoice_id=inv_race_a.id
                )
                assert reloaded_a is not None and reloaded_a.posted_journal_id is None

            # Case 2A-Expense: Expense Review wins BEFORE posting -> ConflictError
            posting_waiting_a.clear()
            release_review_a.clear()

            async def _review_exp_a_first() -> None:
                async with maker() as s, s.begin():
                    await masters_db_mod.create_review_item(
                        s,
                        organization_id=org_id,
                        entity_type="accounting_expense",
                        entity_id=exp_race_a_prep.expense.id,
                        kind="pre_exp_post_race_check",
                        summary="Review wins lock before expense posting",
                        evidence={},
                        suggested_action="Hold expense from posting",
                    )

            async def _post_exp_a_blocked() -> str:
                await posting_waiting_a.wait()
                async with maker() as s:
                    try:
                        await tool_post_approved_expense(
                            s,
                            PostApprovedExpenseInput(
                                organization_id=org_id,
                                expense_id=exp_race_a_prep.expense.id,
                                actor_user_id=reviewer_id,
                                actor_role="reviewer",
                            ),
                        )
                        return "posted"
                    except ConflictError:
                        return "blocked"

            t_rev_ea = asyncio.create_task(_review_exp_a_first())
            t_post_ea = asyncio.create_task(_post_exp_a_blocked())
            await posting_waiting_a.wait()
            await _wait_for_ungranted_advisory_lock(maker)
            release_review_a.set()
            _, exp_a_outcome = await asyncio.gather(t_rev_ea, t_post_ea)
            monkeypatch.setattr(masters_db_mod, "create_review_item", orig_create_rev)
            assert exp_a_outcome == "blocked"
            async with maker() as s:
                reloaded_ea = await get_accounting_expense(
                    s, organization_id=org_id, expense_id=exp_race_a_prep.expense.id
                )
                assert reloaded_ea is not None and reloaded_ea.posted_journal_id is None

            # Case 2B: Invoice posting holds locks and commits BEFORE create_review_item wakes up
            posting_in_flight = asyncio.Event()
            release_posting = asyncio.Event()
            orig_get_inv = accounting_svc_mod.get_accounting_invoice

            async def _paused_get_inv(sess: AsyncSession, **kwargs: object) -> object:
                res = await orig_get_inv(sess, **kwargs)  # type: ignore[arg-type]
                if kwargs.get("invoice_id") == inv_race_b.id and kwargs.get("for_update"):
                    posting_in_flight.set()
                    await release_posting.wait()
                return res

            monkeypatch.setattr(accounting_svc_mod, "get_accounting_invoice", _paused_get_inv)

            async def _run_post_b() -> UUID:
                async with maker() as s:
                    res = await tool_post_approved_invoice(
                        s,
                        PostApprovedInvoiceInput(
                            organization_id=org_id,
                            invoice_id=inv_race_b.id,
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )
                    assert res.journal_entry is not None
                    return res.journal_entry.id

            async def _late_review_after_post() -> dict[str, object]:
                await posting_in_flight.wait()
                async with maker() as s, s.begin():
                    rev = await create_review_item(
                        s,
                        organization_id=org_id,
                        entity_type="accounting_invoice",
                        entity_id=inv_race_b.id,
                        kind="late_post_race_check",
                        summary="Late review concurrent with posting",
                        evidence={},
                        suggested_action="Verify posted journal",
                    )
                    return dict(rev.evidence)

            t_post = asyncio.create_task(_run_post_b())
            t_rev = asyncio.create_task(_late_review_after_post())
            await posting_in_flight.wait()
            await _wait_for_ungranted_advisory_lock(maker)
            release_posting.set()
            posted_j_id, rev_ev = await asyncio.gather(t_post, t_rev)
            monkeypatch.setattr(accounting_svc_mod, "get_accounting_invoice", orig_get_inv)

            assert rev_ev["posted_before_review"] is True
            assert rev_ev["posted_journal_id"] == str(posted_j_id)
            assert rev_ev["requires_journal_reversal_check"] is True

            # Verify Migration 7 'document' review entity constraint works on live PostgreSQL too
            async with maker() as s, s.begin():
                doc_rev = await create_review_item(
                    s,
                    organization_id=org_id,
                    entity_type="document",
                    entity_id=doc_race,
                    kind="duplicate_document_upload",
                    summary="PG M7 document entity review",
                    evidence={},
                    suggested_action="Confirm duplicate",
                )
                assert doc_rev.entity_type == "document"

            # Verify expense review-vs-posting race on live PG
            async with maker() as s, s.begin():
                await s.execute(
                    sa.insert(document_extractions_table).values(
                        id=ext_race_b,
                        organization_id=org_id,
                        document_id=doc_race,
                        idempotency_key=f"{doc_race}:{'d' * 64}:v1",
                        content_sha256="d" * 64,
                        extractor_version="v1",
                        llm_mode="fake",
                        prompt_version="p1",
                        extraction_method="fake",
                        ocr_used=False,
                        status="completed",
                        doc_type="expense_receipt",
                        validation_status="valid",
                        extracted_payload={
                            "merchant_name": "PG Race Expense",
                            "receipt_date": "2026-11-14",
                            "period": "2026-11",
                            "category_confidence": 0.96,
                            "lines": [
                                {
                                    "description": "Supplies",
                                    "quantity": "1",
                                    "unit_price": "200.00",
                                    "taxable_value": "200.00",
                                    "gst_rate": "0.00",
                                }
                            ],
                            "taxable_total": "200.00",
                            "cgst_total": "0.00",
                            "sgst_total": "0.00",
                            "igst_total": "0.00",
                            "grand_total": "200.00",
                            "currency": "INR",
                        },
                    )
                )
                prep_exp = await tool_prepare_expense_from_extraction(
                    s,
                    PrepareExpenseFromExtractionInput(
                        organization_id=org_id,
                        extraction_id=ext_race_b,
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    ),
                )
                await approve_accounting_expense(
                    s,
                    organization_id=org_id,
                    expense_id=prep_exp.expense.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )

            exp_in_flight = asyncio.Event()
            release_exp = asyncio.Event()
            orig_get_exp = accounting_svc_mod.get_accounting_expense

            async def _paused_get_exp(sess: AsyncSession, **kwargs: object) -> object:
                res = await orig_get_exp(sess, **kwargs)  # type: ignore[arg-type]
                if kwargs.get("expense_id") == prep_exp.expense.id and kwargs.get("for_update"):
                    exp_in_flight.set()
                    await release_exp.wait()
                return res

            monkeypatch.setattr(accounting_svc_mod, "get_accounting_expense", _paused_get_exp)

            async def _post_exp_b() -> UUID:
                async with maker() as s:
                    res = await tool_post_approved_expense(
                        s,
                        PostApprovedExpenseInput(
                            organization_id=org_id,
                            expense_id=prep_exp.expense.id,
                            actor_user_id=reviewer_id,
                            actor_role="reviewer",
                        ),
                    )
                    assert res.journal_entry is not None
                    return res.journal_entry.id

            async def _late_exp_review() -> dict[str, object]:
                await exp_in_flight.wait()
                async with maker() as s, s.begin():
                    rev = await create_review_item(
                        s,
                        organization_id=org_id,
                        entity_type="accounting_expense",
                        entity_id=prep_exp.expense.id,
                        kind="late_exp_post_race_check",
                        summary="Late expense review concurrent with posting",
                        evidence={},
                        suggested_action="Verify posted expense journal",
                    )
                    return dict(rev.evidence)

            t_ep = asyncio.create_task(_post_exp_b())
            t_er = asyncio.create_task(_late_exp_review())
            await exp_in_flight.wait()
            await _wait_for_ungranted_advisory_lock(maker)
            release_exp.set()
            exp_j_id, exp_rev_ev = await asyncio.gather(t_ep, t_er)
            monkeypatch.setattr(accounting_svc_mod, "get_accounting_expense", orig_get_exp)
            assert exp_rev_ev["posted_before_review"] is True
            assert exp_rev_ev["posted_journal_id"] == str(exp_j_id)

            # 3. Reversal vs Invoice Posting & Reversal vs Expense Posting (barrier, 0 deadlocks)
            async with maker() as s, s.begin():
                inv_post_rev = await create_accounting_invoice(
                    s,
                    organization_id=org_id,
                    payload=AccountingInvoiceCreate(
                        direction="sales",
                        party=PartyInfo(name="PG Buyer Rev-Post", state_code="29"),
                        place_of_supply="29",
                        invoice_number="INV-REV-POST-1",
                        invoice_date=date(2026, 11, 17),
                        period="2026-11",
                        taxable_total=Decimal("200.00"),
                        grand_total=Decimal("200.00"),
                    ),
                )
                await approve_accounting_invoice(
                    s,
                    organization_id=org_id,
                    invoice_id=inv_post_rev.id,
                    actor_user_id=reviewer_id,
                    actor_role="reviewer",
                )

            rev_inv_barrier = asyncio.Barrier(2)

            async def _reverse_posted_b() -> str:
                async with maker() as s, s.begin():
                    await rev_inv_barrier.wait()
                    await reverse_journal_entry(
                        s,
                        organization_id=org_id,
                        journal_id=posted_j_id,
                        reversal_date=date(2026, 11, 21),
                        reason="Barrier reversal vs invoice post",
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    )
                    return "reversed"

            async def _post_concurrent_inv() -> str:
                async with maker() as s, s.begin():
                    await rev_inv_barrier.wait()
                    await post_accounting_invoice(
                        s,
                        organization_id=org_id,
                        invoice_id=inv_post_rev.id,
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    )
                    return "posted"

            assert await asyncio.gather(_reverse_posted_b(), _post_concurrent_inv()) == [
                "reversed",
                "posted",
            ]

            rev_exp_barrier = asyncio.Barrier(2)

            async def _reverse_posted_exp() -> str:
                async with maker() as s, s.begin():
                    await rev_exp_barrier.wait()
                    await reverse_journal_entry(
                        s,
                        organization_id=org_id,
                        journal_id=exp_j_id,
                        reversal_date=date(2026, 11, 22),
                        reason="Barrier reversal vs expense post",
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    )
                    return "reversed"

            async def _post_concurrent_exp() -> str:
                async with maker() as s, s.begin():
                    await rev_exp_barrier.wait()
                    await post_accounting_expense(
                        s,
                        organization_id=org_id,
                        expense_id=exp_post_prep.expense.id,
                        actor_user_id=reviewer_id,
                        actor_role="reviewer",
                    )
                    return "posted"

            assert await asyncio.gather(_reverse_posted_exp(), _post_concurrent_exp()) == [
                "reversed",
                "posted",
            ]
            _ = quoted
        finally:
            await _cleanup_temp_tenant(maker, org_id=org_id, reviewer_id=reviewer_id, schema=schema)


async def test_postgres_phase5_final_migration6_duplicate_preflight_without_pii() -> None:
    """Verify Migration 6 DO $$ preflight fails with SQLSTATE P0001 and zero PII via pg_temp."""
    url, _base_schema = _resolve_live_test_config()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    m6_path = (
        DEFAULT_MIGRATIONS_DIR
        / "20261203030000_sanjeet_bookkeeping_phase5_concurrency_and_indexes.sql"
    )
    m6_sql = m6_path.read_text(encoding="utf-8")
    do_match = re.search(r"DO\s+\$\$.*?END\s+\$\$\s*;", m6_sql, flags=re.IGNORECASE | re.DOTALL)
    assert do_match is not None
    do_block = do_match.group(0)

    conn = await asyncpg.connect(raw_dsn)
    try:
        # Execute inside session-private pg_temp (zero writes outside relay_test_integration)
        async with conn.transaction():
            await conn.execute("SET LOCAL search_path TO pg_temp;")
            await conn.execute(
                "CREATE TEMP TABLE accounting_expenses ("
                "organization_id UUID, extraction_id UUID, workflow_status TEXT, vendor_name TEXT"
                ") ON COMMIT DROP;"
            )
            await conn.execute(
                "CREATE TEMP TABLE bookkeeping_review_items ("
                "organization_id UUID, entity_type TEXT, entity_id UUID, kind TEXT, "
                "status TEXT, summary TEXT"
                ") ON COMMIT DROP;"
            )
            org_id, ext_id = uuid4(), uuid4()
            await conn.execute(
                "INSERT INTO accounting_expenses VALUES "
                "($1, $2, 'draft', 'SECRET_VENDOR_PII'), "
                "($1, $2, 'approved', 'SECRET_VENDOR_PII');",
                org_id,
                ext_id,
            )
            with pytest.raises(asyncpg.RaiseError) as exc_exp:
                await conn.execute(do_block)
            assert exc_exp.value.sqlstate == "P0001"
            msg1 = str(exc_exp.value)
            assert "uq_accounting_expenses_extraction_not_null" in msg1
            assert "SECRET_VENDOR_PII" not in msg1

        async with conn.transaction():
            await conn.execute("SET LOCAL search_path TO pg_temp;")
            await conn.execute(
                "CREATE TEMP TABLE accounting_expenses ("
                "organization_id UUID, extraction_id UUID, workflow_status TEXT"
                ") ON COMMIT DROP;"
            )
            await conn.execute(
                "CREATE TEMP TABLE bookkeeping_review_items ("
                "organization_id UUID, entity_type TEXT, entity_id UUID, kind TEXT, "
                "status TEXT, summary TEXT"
                ") ON COMMIT DROP;"
            )
            org_id, ent_id = uuid4(), uuid4()
            await conn.execute(
                "INSERT INTO bookkeeping_review_items VALUES "
                "($1, 'accounting_invoice', $2, 'k1', 'pending', 'SECRET_SUMMARY_PII'), "
                "($1, 'accounting_invoice', $2, 'k1', 'pending', 'SECRET_SUMMARY_PII');",
                org_id,
                ent_id,
            )
            with pytest.raises(asyncpg.RaiseError) as exc_rev:
                await conn.execute(do_block)
            assert exc_rev.value.sqlstate == "P0001"
            msg2 = str(exc_rev.value)
            assert "uq_bookkeeping_review_items_pending_dedup" in msg2
            assert "SECRET_SUMMARY_PII" not in msg2
    finally:
        await conn.close()
