"""SQLAlchemy Core table definitions and helpers for Bookkeeping Phase 3 & Phase 4."""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, NotFoundError
from backend.db.documents import clients_table

bookkeeping_metadata = sa.MetaData()

accounts_table = sa.Table(
    "accounts",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("code", sa.Text(), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("account_type", sa.Text(), nullable=False),
    sa.Column("normal_balance", sa.Text(), nullable=False),
    sa.Column("parent_id", sa.Uuid(), nullable=True),
    sa.Column("description", sa.Text(), nullable=True),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("is_system", sa.Boolean(), nullable=False),
    sa.Column("is_active", sa.Boolean(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

financial_periods_table = sa.Table(
    "financial_periods",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("period_code", sa.Text(), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("start_date", sa.Date(), nullable=False),
    sa.Column("end_date", sa.Date(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("closed_by", sa.Uuid(), nullable=True),
    sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reopened_by", sa.Uuid(), nullable=True),
    sa.Column("reopen_reason", sa.Text(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

accounting_parties_table = sa.Table(
    "accounting_parties",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("party_type", sa.Text(), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("normalized_name", sa.Text(), nullable=False),
    sa.Column("gstin", sa.Text(), nullable=True),
    sa.Column("state_code", sa.Text(), nullable=True),
    sa.Column("email", sa.Text(), nullable=True),
    sa.Column("phone", sa.Text(), nullable=True),
    sa.Column("address", sa.Text(), nullable=True),
    sa.Column("default_account_id", sa.Uuid(), nullable=True),
    sa.Column("opening_balance", sa.Numeric(14, 2), nullable=False),
    sa.Column("opening_balance_side", sa.Text(), nullable=False),
    sa.Column("opening_balance_currency", sa.Text(), nullable=False),
    sa.Column("opening_balance_date", sa.Date(), nullable=True),
    sa.Column("opening_balance_journal_id", sa.Uuid(), nullable=True),
    sa.Column("is_active", sa.Boolean(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

journal_entries_table = sa.Table(
    "journal_entries",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("entry_number", sa.Text(), nullable=False),
    sa.Column("entry_date", sa.Date(), nullable=False),
    sa.Column("period", sa.Text(), nullable=False),
    sa.Column("period_id", sa.Uuid(), nullable=False),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("source_type", sa.Text(), nullable=False),
    sa.Column("source_id", sa.Uuid(), nullable=False),
    sa.Column("memo", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("idempotency_key", sa.Text(), nullable=False),
    sa.Column("reversal_of_journal_id", sa.Uuid(), nullable=True),
    sa.Column("reversed_by_journal_id", sa.Uuid(), nullable=True),
    sa.Column("created_by", sa.Uuid(), nullable=True),
    sa.Column("approved_by", sa.Uuid(), nullable=True),
    sa.Column("posted_by", sa.Uuid(), nullable=True),
    sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

ledger_entries_table = sa.Table(
    "ledger_entries",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("journal_id", sa.Uuid(), nullable=False),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("line_no", sa.Integer(), nullable=False),
    sa.Column("entry_date", sa.Date(), nullable=False),
    sa.Column("period", sa.Text(), nullable=False),
    sa.Column("account_id", sa.Uuid(), nullable=False),
    sa.Column("account_code", sa.Text(), nullable=False),
    sa.Column("party_id", sa.Uuid(), nullable=True),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("debit", sa.Numeric(14, 2), nullable=False),
    sa.Column("credit", sa.Numeric(14, 2), nullable=False),
    sa.Column("source_type", sa.Text(), nullable=False),
    sa.Column("source_id", sa.Uuid(), nullable=False),
    sa.Column("memo", sa.Text(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

accounting_invoices_table = sa.Table(
    "accounting_invoices",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("direction", sa.Text(), nullable=False),
    sa.Column("document_kind", sa.Text(), nullable=False),
    sa.Column("related_invoice_id", sa.Uuid(), nullable=True),
    sa.Column("document_id", sa.Uuid(), nullable=True),
    sa.Column("extraction_id", sa.Uuid(), nullable=True),
    sa.Column("party_id", sa.Uuid(), nullable=True),
    sa.Column("party_name", sa.Text(), nullable=False),
    sa.Column("party_gstin", sa.Text(), nullable=True),
    sa.Column("party_state_code", sa.Text(), nullable=True),
    sa.Column("place_of_supply", sa.Text(), nullable=True),
    sa.Column("invoice_number", sa.Text(), nullable=False),
    sa.Column("normalized_invoice_number", sa.Text(), nullable=False),
    sa.Column("invoice_date", sa.Date(), nullable=False),
    sa.Column("due_date", sa.Date(), nullable=True),
    sa.Column("period", sa.Text(), nullable=False),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("is_reverse_charge", sa.Boolean(), nullable=False),
    sa.Column("lines", JSONB(), nullable=False),
    sa.Column("extracted_snapshot", JSONB(), nullable=True),
    sa.Column("taxable_total", sa.Numeric(14, 2), nullable=False),
    sa.Column("cgst_total", sa.Numeric(14, 2), nullable=False),
    sa.Column("sgst_total", sa.Numeric(14, 2), nullable=False),
    sa.Column("igst_total", sa.Numeric(14, 2), nullable=False),
    sa.Column("cess_total", sa.Numeric(14, 2), nullable=False),
    sa.Column("tcs_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("round_off", sa.Numeric(14, 2), nullable=False),
    sa.Column("grand_total", sa.Numeric(14, 2), nullable=False),
    sa.Column("paid_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("field_confidence", sa.Numeric(5, 4), nullable=False),
    sa.Column("validation_status", sa.Text(), nullable=False),
    sa.Column("validation_issues", JSONB(), nullable=False),
    sa.Column("workflow_status", sa.Text(), nullable=False),
    sa.Column("posted_journal_id", sa.Uuid(), nullable=True),
    sa.Column("last_reversed_journal_id", sa.Uuid(), nullable=True),
    sa.Column("last_reversal_journal_id", sa.Uuid(), nullable=True),
    sa.Column("last_reversed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reversal_count", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("reviewed_by", sa.Uuid(), nullable=True),
    sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

accounting_expenses_table = sa.Table(
    "accounting_expenses",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("document_id", sa.Uuid(), nullable=True),
    sa.Column("extraction_id", sa.Uuid(), nullable=True),
    sa.Column("party_id", sa.Uuid(), nullable=True),
    sa.Column("vendor_name", sa.Text(), nullable=False),
    sa.Column("expense_date", sa.Date(), nullable=False),
    sa.Column("period", sa.Text(), nullable=False),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("expense_account_id", sa.Uuid(), nullable=True),
    sa.Column("payment_account_id", sa.Uuid(), nullable=True),
    sa.Column("taxable_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("cgst_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("sgst_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("igst_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("cess_amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
    sa.Column("round_off", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
    sa.Column("total_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("expense_classification", sa.Text(), nullable=False),
    sa.Column("is_business_expense", sa.Boolean(), nullable=False),
    sa.Column("category_confidence", sa.Numeric(5, 4), nullable=False),
    sa.Column("workflow_status", sa.Text(), nullable=False),
    sa.Column("posted_journal_id", sa.Uuid(), nullable=True),
    sa.Column("last_reversed_journal_id", sa.Uuid(), nullable=True),
    sa.Column("last_reversal_journal_id", sa.Uuid(), nullable=True),
    sa.Column("last_reversed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reversal_count", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("notes", sa.Text(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

bookkeeping_review_items_table = sa.Table(
    "bookkeeping_review_items",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("task_id", sa.Uuid(), nullable=True),
    sa.Column("entity_type", sa.Text(), nullable=False),
    sa.Column("entity_id", sa.Uuid(), nullable=False),
    sa.Column("kind", sa.Text(), nullable=False),
    sa.Column("summary", sa.Text(), nullable=False),
    sa.Column("evidence", JSONB(), nullable=False),
    sa.Column("suggested_action", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("decision", JSONB(), nullable=True),
    sa.Column("decided_by", sa.Uuid(), nullable=True),
    sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

bookkeeping_audit_events_table = sa.Table(
    "bookkeeping_audit_events",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("actor_user_id", sa.Uuid(), nullable=True),
    sa.Column("actor_role", sa.Text(), nullable=True),
    sa.Column("event_type", sa.Text(), nullable=False),
    sa.Column("entity_type", sa.Text(), nullable=False),
    sa.Column("entity_id", sa.Uuid(), nullable=False),
    sa.Column("details", JSONB(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

bank_accounts_table = sa.Table(
    "bank_accounts",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("account_name", sa.Text(), nullable=False),
    sa.Column("bank_name", sa.Text(), nullable=False),
    sa.Column("account_number_last4", sa.Text(), nullable=False),
    sa.Column("ifsc_code", sa.Text(), nullable=True),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("gl_account_id", sa.Uuid(), nullable=False),
    sa.Column("opening_balance", sa.Numeric(14, 2), nullable=False),
    sa.Column("opening_balance_date", sa.Date(), nullable=True),
    sa.Column("is_active", sa.Boolean(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

bank_statements_table = sa.Table(
    "bank_statements",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("bank_account_id", sa.Uuid(), nullable=False),
    sa.Column("source_type", sa.Text(), nullable=False),
    sa.Column("document_id", sa.Uuid(), nullable=True),
    sa.Column("extraction_id", sa.Uuid(), nullable=True),
    sa.Column("file_sha256", sa.Text(), nullable=True),
    sa.Column("original_filename", sa.Text(), nullable=True),
    sa.Column("period_start", sa.Date(), nullable=True),
    sa.Column("period_end", sa.Date(), nullable=True),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("statement_opening_balance", sa.Numeric(14, 2), nullable=True),
    sa.Column("statement_closing_balance", sa.Numeric(14, 2), nullable=True),
    sa.Column("imported_count", sa.Integer(), nullable=False),
    sa.Column("skipped_duplicate_count", sa.Integer(), nullable=False),
    sa.Column("continuity_warnings", JSONB(), nullable=False),
    sa.Column("created_by", sa.Uuid(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

reconciliation_sessions_table = sa.Table(
    "reconciliation_sessions",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("bank_account_id", sa.Uuid(), nullable=False),
    sa.Column("period", sa.Text(), nullable=False),
    sa.Column("period_id", sa.Uuid(), nullable=False),
    sa.Column("statement_id", sa.Uuid(), nullable=True),
    sa.Column("period_start", sa.Date(), nullable=False),
    sa.Column("period_end", sa.Date(), nullable=False),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("statement_opening_balance", sa.Numeric(14, 2), nullable=False),
    sa.Column("statement_closing_balance", sa.Numeric(14, 2), nullable=False),
    sa.Column("book_closing_balance", sa.Numeric(14, 2), nullable=False),
    sa.Column("reconciled_book_balance", sa.Numeric(14, 2), nullable=False),
    sa.Column("difference_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("summary_snapshot", JSONB(), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("completed_by", sa.Uuid(), nullable=True),
    sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reopened_by", sa.Uuid(), nullable=True),
    sa.Column("reopen_reason", sa.Text(), nullable=True),
    sa.Column("created_by", sa.Uuid(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

bank_transactions_table = sa.Table(
    "bank_transactions",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("bank_account_id", sa.Uuid(), nullable=False),
    sa.Column("statement_id", sa.Uuid(), nullable=False),
    sa.Column("row_index", sa.Integer(), nullable=False),
    sa.Column("transaction_date", sa.Date(), nullable=False),
    sa.Column("value_date", sa.Date(), nullable=True),
    sa.Column("period", sa.Text(), nullable=False),
    sa.Column("narration", sa.Text(), nullable=False),
    sa.Column("normalized_narration", sa.Text(), nullable=False),
    sa.Column("reference", sa.Text(), nullable=True),
    sa.Column("counterparty_name", sa.Text(), nullable=True),
    sa.Column("direction", sa.Text(), nullable=False),
    sa.Column("amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("balance", sa.Numeric(14, 2), nullable=True),
    sa.Column("currency", sa.Text(), nullable=False),
    sa.Column("raw_row_json", JSONB(), nullable=True),
    sa.Column("dedup_fingerprint", sa.Text(), nullable=False),
    sa.Column("occurrence_index", sa.Integer(), nullable=False),
    sa.Column("match_status", sa.Text(), nullable=False),
    sa.Column("matched_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("matched_invoice_id", sa.Uuid(), nullable=True),
    sa.Column("adjustment_journal_id", sa.Uuid(), nullable=True),
    sa.Column("reconciled_session_id", sa.Uuid(), nullable=True),
    sa.Column("is_reconciled", sa.Boolean(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

bank_match_links_table = sa.Table(
    "bank_match_links",
    bookkeeping_metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("bank_transaction_id", sa.Uuid(), nullable=False),
    sa.Column("target_type", sa.Text(), nullable=False),
    sa.Column("target_id", sa.Uuid(), nullable=False),
    sa.Column("allocated_amount", sa.Numeric(14, 2), nullable=False),
    sa.Column("match_kind", sa.Text(), nullable=False),
    sa.Column("confidence", sa.Numeric(5, 4), nullable=False),
    sa.Column("match_reasons", JSONB(), nullable=False),
    sa.Column("settlement_journal_id", sa.Uuid(), nullable=True),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("created_by", sa.Uuid(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reversed_by", sa.Uuid(), nullable=True),
)


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def as_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def extract_pg_constraint_name(exc: Exception) -> str | None:
    orig = getattr(exc, "orig", exc)
    name = getattr(orig, "constraint_name", None)
    if name:
        return str(name)
    diag = getattr(orig, "diag", None)
    if diag is not None and getattr(diag, "constraint_name", None):
        return str(diag.constraint_name)
    return None


async def acquire_org_advisory_lock(
    session: AsyncSession,
    *,
    namespace: str,
    organization_id: UUID,
) -> None:
    """Acquire a transaction-scoped advisory lock in PostgreSQL without extra extensions."""
    bind = session.get_bind() if hasattr(session, "get_bind") else None
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect_name != "postgresql":
        return
    digest = hashlib.blake2b(f"{namespace}:{organization_id}".encode(), digest_size=8).digest()
    key1, key2 = struct.unpack(">ii", digest)
    await session.execute(
        sa.text("SELECT pg_advisory_xact_lock(:k1, :k2)"),
        {"k1": key1, "k2": key2},
    )


async def ensure_active_client_exists(
    session: AsyncSession, organization_id: UUID
) -> Mapping[str, Any]:
    row = (
        (
            await session.execute(
                sa.select(clients_table).where(clients_table.c.id == organization_id)
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Client organization {organization_id} was not found.")
    if not row["is_active"]:
        raise ConflictError(f"Client organization {organization_id} is inactive.")
    return row
