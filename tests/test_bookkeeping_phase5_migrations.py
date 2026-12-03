"""Offline contract and functional SQLite tests for Phase 5 Migrations 6 and 7."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from sqlite3 import IntegrityError as SqliteIntegrityError
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from backend.core.errors import NotFoundError
from backend.db.bookkeeping.masters import create_review_item, decide_review_item
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    bookkeeping_review_items_table,
)
from backend.db.document_extractions import document_extractions_table
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.schemas.accounting import BookkeepingReviewDecisionRequest
from scripts.migrate import DEFAULT_MIGRATIONS_DIR, discover_migrations, validate_migration_filename
from tests.helpers.fake_pg_session import SqliteAsyncSession

EXPECTED_MIGRATION_6 = "20261203030000_sanjeet_bookkeeping_phase5_concurrency_and_indexes.sql"
EXPECTED_MIGRATION_7 = "20261203040000_sanjeet_bookkeeping_phase5_review_entity_and_locks.sql"


def _migration_sql(filename: str) -> str:
    return (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8")


def _strip_comments(sql_text: str) -> str:
    return "\n".join(line for line in sql_text.splitlines() if not line.lstrip().startswith("--"))


def test_phase5_migrations_6_and_7_discovery_order_and_isolation() -> None:
    discovered = [path.name for path in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    assert EXPECTED_MIGRATION_6 in discovered
    assert EXPECTED_MIGRATION_7 in discovered
    assert discovered.index("20261203020000_sanjeet_bookkeeping_audit_corrections.sql") < (
        discovered.index(EXPECTED_MIGRATION_6)
    )
    assert discovered.index(EXPECTED_MIGRATION_6) < discovered.index(EXPECTED_MIGRATION_7)

    m6 = validate_migration_filename(EXPECTED_MIGRATION_6)
    m7 = validate_migration_filename(EXPECTED_MIGRATION_7)
    assert m6.group("owner") == "sanjeet" and m6.group("domain") == "bookkeeping"
    assert m7.group("owner") == "sanjeet" and m7.group("domain") == "bookkeeping"

    for fname in (EXPECTED_MIGRATION_6, EXPECTED_MIGRATION_7):
        non_comment = _strip_comments(_migration_sql(fname))
        for forbidden in (
            r"\bpublic\.",
            r"\brelay_sanjeet\.",
            r"\bCREATE SCHEMA\b",
            r"\bTRUNCATE\b",
            r"\bgen_random_uuid\b",
            r"\buuid_generate_v4\b",
        ):
            assert not re.search(forbidden, non_comment, flags=re.IGNORECASE), (
                f"{fname} contains forbidden SQL pattern: {forbidden}"
            )


def test_migration_6_duplicate_preflight_guards_precede_unique_indexes_without_pii() -> None:
    sql = _strip_comments(_migration_sql(EXPECTED_MIGRATION_6))

    do_pos = sql.find("DO $$")
    raise_exp_pos = sql.find("uq_accounting_expenses_extraction_not_null")
    create_exp_idx_pos = sql.find("CREATE UNIQUE INDEX uq_accounting_expenses_extraction_not_null")
    create_rev_idx_pos = sql.find("CREATE UNIQUE INDEX uq_bookkeeping_review_items_pending_dedup")

    assert do_pos != -1
    assert 0 <= do_pos < raise_exp_pos < create_exp_idx_pos < create_rev_idx_pos
    assert "RAISE EXCEPTION" in sql
    assert "expense_dupes" in sql
    assert "review_dupes" in sql
    assert "idx_accounting_expenses_org_extraction" in sql

    # Preflight error text must never embed business PII columns
    for pii_col in ("party_name", "vendor_name", "invoice_number", "summary", "email"):
        raise_block = sql[do_pos:create_exp_idx_pos]
        assert pii_col not in raise_block.lower()


def test_migration_7_review_entity_constraint_and_lock_indexes() -> None:
    sql = _strip_comments(_migration_sql(EXPECTED_MIGRATION_7))

    assert "DROP CONSTRAINT chk_bookkeeping_review_items_entity" in sql
    assert "ADD CONSTRAINT chk_bookkeeping_review_items_entity CHECK" in sql
    for allowed_entity in (
        "document",
        "document_extraction",
        "accounting_invoice",
        "accounting_expense",
        "journal_entry",
        "bank_transaction",
        "reconciliation_session",
    ):
        assert f"'{allowed_entity}'" in sql

    assert "idx_accounting_invoices_org_posted_journal" in sql
    assert "idx_accounting_expenses_org_posted_journal" in sql
    assert "idx_accounting_parties_org_opening_journal" in sql


@pytest.mark.asyncio
async def test_sqlite_enforces_migration_7_document_entity_constraint_and_m6_dedup() -> None:
    org_id = uuid4()
    reviewer_id = uuid4()
    doc_id = uuid4()
    ext_id = uuid4()

    # Before Migration 7 (migrations 1-3 only), entity_type='document' is rejected
    pre_m7 = SqliteAsyncSession(load_phase4=False)
    try:
        async with pre_m7.begin():
            await pre_m7.execute(
                sa.insert(clients_table).values(
                    id=org_id,
                    name="Migration Test Biz",
                    state_code="29",
                    business_type="pvt_ltd",
                    filing_frequency="monthly",
                    is_active=True,
                )
            )
            with pytest.raises((SqliteIntegrityError, IntegrityError)):
                await pre_m7.execute(
                    sa.insert(bookkeeping_review_items_table).values(
                        id=uuid4(),
                        organization_id=org_id,
                        entity_type="document",
                        entity_id=doc_id,
                        kind="duplicate_document_upload",
                        summary="Pre-M7 should fail",
                        evidence={},
                        suggested_action="Reject pre-M7",
                        status="pending",
                    )
                )
    finally:
        await pre_m7.close()

    # After Migrations 6 and 7, entity_type='document' succeeds, invalid values still fail,
    # and pending review dedup + non-rejected expense dedup indexes are active.
    post_m7 = SqliteAsyncSession(load_phase4=True)
    try:
        async with post_m7.begin():
            await post_m7.execute(
                sa.insert(clients_table).values(
                    id=org_id,
                    name="Migration Test Biz",
                    state_code="29",
                    business_type="pvt_ltd",
                    filing_frequency="monthly",
                    is_active=True,
                )
            )
            await post_m7.execute(
                sa.insert(user_profiles_table).values(
                    id=reviewer_id,
                    email="m7reviewer@example.com",
                    role="reviewer",
                    organization_id=None,
                    is_active=True,
                )
            )
            await post_m7.execute(
                sa.insert(documents_table).values(
                    id=doc_id,
                    organization_id=org_id,
                    staff_uploaded_by=reviewer_id,
                    staff_uploader_role="reviewer",
                    storage_path=f"{org_id}/m7_dup.png",
                    original_filename="m7_dup.png",
                    content_type="image/png",
                    size_bytes=123,
                    kind="invoice",
                    status="processed",
                )
            )
            await post_m7.execute(
                sa.insert(document_extractions_table).values(
                    id=ext_id,
                    organization_id=org_id,
                    document_id=doc_id,
                    extractor_version="v1",
                    doc_type="expense_receipt",
                    status="completed",
                    validation_status="valid",
                    llm_mode="fake",
                    prompt_version="v1",
                    extraction_method="fake",
                    content_sha256="a" * 64,
                    extracted_payload={},
                    validation_errors=[],
                    validation_warnings=[],
                    attempt_count=1,
                    idempotency_key=f"ext:{ext_id}",
                )
            )

            created = await create_review_item(
                post_m7,
                organization_id=org_id,
                entity_type="document",
                entity_id=doc_id,
                kind="duplicate_document_upload",
                summary="Duplicate upload document",
                evidence={"canonical_document_id": str(doc_id)},
                suggested_action="Confirm duplicate",
            )
            reused = await create_review_item(
                post_m7,
                organization_id=org_id,
                entity_type="document",
                entity_id=doc_id,
                kind="duplicate_document_upload",
                summary="Duplicate upload document",
                evidence={},
                suggested_action="Confirm duplicate",
            )
            assert reused.id == created.id

            # Bogus entity_type still rejected by chk_bookkeeping_review_items_entity
            with pytest.raises((SqliteIntegrityError, IntegrityError)):
                await post_m7.execute(
                    sa.insert(bookkeeping_review_items_table).values(
                        id=uuid4(),
                        organization_id=org_id,
                        entity_type="arbitrary_invalid_entity",
                        entity_id=doc_id,
                        kind="other",
                        summary="Must fail",
                        evidence={},
                        suggested_action="Fail",
                        status="pending",
                    )
                )

            # Decide prior review then verify new pending review is permitted
            await decide_review_item(
                post_m7,
                organization_id=org_id,
                review_id=created.id,
                decided_by=reviewer_id,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(status="approved", notes="Confirmed"),
            )
            next_pending = await create_review_item(
                post_m7,
                organization_id=org_id,
                entity_type="document",
                entity_id=doc_id,
                kind="duplicate_document_upload",
                summary="Follow-up pending",
                evidence={},
                suggested_action="Review",
            )
            assert next_pending.id != created.id

            # Migration 6 active-expense extraction dedup index check
            await post_m7.execute(
                sa.insert(accounting_expenses_table).values(
                    id=uuid4(),
                    organization_id=org_id,
                    extraction_id=ext_id,
                    expense_date=date(2026, 11, 10),
                    period="2026-11",
                    vendor_name="Vendor A",
                    expense_classification="business",
                    is_business_expense=True,
                    category_confidence=Decimal("0.9500"),
                    taxable_amount=Decimal("100.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    total_amount=Decimal("100.00"),
                    workflow_status="draft",
                )
            )
            with pytest.raises((SqliteIntegrityError, IntegrityError)):
                await post_m7.execute(
                    sa.insert(accounting_expenses_table).values(
                        id=uuid4(),
                        organization_id=org_id,
                        extraction_id=ext_id,
                        expense_date=date(2026, 11, 10),
                        period="2026-11",
                        vendor_name="Vendor A",
                        expense_classification="business",
                        is_business_expense=True,
                        category_confidence=Decimal("0.9500"),
                        taxable_amount=Decimal("100.00"),
                        cgst_amount=Decimal("0.00"),
                        sgst_amount=Decimal("0.00"),
                        igst_amount=Decimal("0.00"),
                        total_amount=Decimal("100.00"),
                        workflow_status="approved",
                    )
                )

            with pytest.raises(NotFoundError):
                await decide_review_item(
                    post_m7,
                    organization_id=org_id,
                    review_id=uuid4(),
                    decided_by=reviewer_id,
                    actor_role="reviewer",
                    payload=BookkeepingReviewDecisionRequest(status="approved", notes="Missing"),
                )
    finally:
        await post_m7.close()
