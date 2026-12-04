"""Offline structural and contract tests for Migration 4 SQL (Bank Reconciliation)."""

from __future__ import annotations

import re

from backend.schemas.reconciliation import (
    BankStatementSourceType,
    BankTransactionMatchStatus,
    MatchKind,
    MatchTargetType,
    ReconciliationSessionStatus,
)
from scripts.migrate import DEFAULT_MIGRATIONS_DIR, discover_migrations, validate_migration_filename

EXPECTED_MIGRATION_4 = "20261202210000_sanjeet_bookkeeping_reconciliation.sql"
EXPECTED_MIGRATION_5 = "20261203020000_sanjeet_bookkeeping_audit_corrections.sql"


def _migration_4_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_4).read_text(encoding="utf-8")


def _migration_5_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_5).read_text(encoding="utf-8")


def test_reconciliation_migration_filename_and_discovery() -> None:
    discovered = [path.name for path in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    assert discovered[:5] == [
        "20261202165043_sanjeet_shared_tenancy_and_documents.sql",
        "20261202190000_sanjeet_bookkeeping_document_extractions.sql",
        "20261202200000_sanjeet_bookkeeping_accounting.sql",
        EXPECTED_MIGRATION_4,
        EXPECTED_MIGRATION_5,
    ]
    match = validate_migration_filename(EXPECTED_MIGRATION_4)
    assert match.group("owner") == "sanjeet"
    assert match.group("domain") == "bookkeeping"
    assert match.group("description") == "reconciliation"
    match5 = validate_migration_filename(EXPECTED_MIGRATION_5)
    assert match5.group("owner") == "sanjeet"
    assert match5.group("domain") == "bookkeeping"
    assert match5.group("description") == "audit_corrections"


def test_reconciliation_migration_tables_and_safety() -> None:
    sql = _migration_4_sql()
    created_tables = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created_tables == [
        "bank_accounts",
        "bank_statements",
        "reconciliation_sessions",
        "bank_transactions",
        "bank_match_links",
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
        r"\bFLOAT\b",
        r"\bDOUBLE PRECISION\b",
    ):
        assert not re.search(forbidden, non_comment, flags=re.IGNORECASE), f"Forbidden: {forbidden}"


def test_reconciliation_migration_enum_checks_and_constraints() -> None:
    sql = _migration_4_sql()
    for enum_cls in (
        BankStatementSourceType,
        BankTransactionMatchStatus,
        MatchTargetType,
        MatchKind,
        ReconciliationSessionStatus,
    ):
        for member in enum_cls:
            assert f"'{member.value}'" in sql
    assert "account_number_last4 TEXT NOT NULL" in sql
    assert "NUMERIC(14, 2)" in sql
    assert "ON DELETE RESTRICT" in sql


def test_audit_corrections_migration_5_constraints_and_safety() -> None:
    sql = _migration_5_sql()
    non_comment = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    for forbidden in (
        r"\bpublic\.",
        r"\brelay_sanjeet\.",
        r"\bCREATE SCHEMA\b",
        r"\bDROP\b",
        r"\bTRUNCATE\b",
        r"\bgen_random_uuid\b",
        r"\buuid_generate_v4\b",
    ):
        assert not re.search(forbidden, non_comment, flags=re.IGNORECASE), f"Forbidden: {forbidden}"
    assert "uq_bank_accounts_org_gl_active" in sql
    assert "fk_accounting_invoices_last_reversed_journal_org" in sql
    assert "fk_accounting_invoices_last_reversal_journal_org" in sql
    assert "fk_accounting_expenses_last_reversed_journal_org" in sql
    assert "fk_accounting_expenses_last_reversal_journal_org" in sql
    assert "ON DELETE RESTRICT" in sql
