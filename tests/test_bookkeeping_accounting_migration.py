"""Offline structural and contract tests for Migration 3 SQL (Bookkeeping Phase 3 Accounting)."""

from __future__ import annotations

import re

from backend.schemas.accounting import (
    AccountingInvoiceWorkflowStatus,
    AccountType,
    BookkeepingReviewStatus,
    ExpenseClassification,
    ExpenseWorkflowStatus,
    FinancialPeriodStatus,
    InvoiceDocumentKind,
    JournalSourceType,
    JournalStatus,
    NormalBalance,
    OpeningBalanceSide,
    PartyType,
)
from scripts.migrate import DEFAULT_MIGRATIONS_DIR, discover_migrations, validate_migration_filename

EXPECTED_MIGRATION_3 = "20261202200000_sanjeet_bookkeeping_accounting.sql"


def _migration_3_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_3).read_text(encoding="utf-8")


def test_accounting_migration_filename_and_discovery() -> None:
    discovered = [path.name for path in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    assert EXPECTED_MIGRATION_3 in discovered
    match = validate_migration_filename(EXPECTED_MIGRATION_3)
    assert match.group("owner") == "sanjeet"
    assert match.group("domain") == "bookkeeping"
    assert match.group("description") == "accounting"


def test_accounting_migration_tables_and_isolation() -> None:
    sql = _migration_3_sql()
    created_tables = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created_tables == [
        "accounts",
        "financial_periods",
        "accounting_parties",
        "journal_entries",
        "ledger_entries",
        "accounting_invoices",
        "accounting_expenses",
        "bookkeeping_review_items",
        "bookkeeping_audit_events",
    ]
    assert not re.search(r"\bALTER TABLE\b", sql, flags=re.IGNORECASE)
    non_comment = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    for forbidden in (
        r"\bpublic\.",
        r"\brelay_sanjeet\.",
        r"\bCREATE SCHEMA\b",
        r"\bCREATE TYPE\b",
        r"\bCREATE TRIGGER\b",
        r"\bgen_random_uuid\b",
        r"\buuid_generate_v4\b",
        r"REFERENCES\s+tasks\b",
        r"REFERENCES\s+review_items\b",
        r"REFERENCES\s+agent_runs\b",
        r"\bFLOAT\b",
        r"\bDOUBLE PRECISION\b",
    ):
        assert not re.search(forbidden, non_comment, flags=re.IGNORECASE), f"Forbidden: {forbidden}"


def test_accounting_migration_enum_checks_match_schemas() -> None:
    sql = _migration_3_sql()
    for enum_cls in (
        AccountType,
        NormalBalance,
        FinancialPeriodStatus,
        PartyType,
        OpeningBalanceSide,
        JournalSourceType,
        JournalStatus,
        InvoiceDocumentKind,
        AccountingInvoiceWorkflowStatus,
        ExpenseClassification,
        ExpenseWorkflowStatus,
        BookkeepingReviewStatus,
    ):
        for member in enum_cls:
            assert f"'{member.value}'" in sql
    assert "NUMERIC(14, 2)" in sql
    assert "(debit > 0.00 AND credit = 0.00)" in sql
    assert "ON DELETE RESTRICT" in sql
