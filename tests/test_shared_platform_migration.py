"""Offline structural, constraint, and SQLite parity checks for Migration 8."""

from __future__ import annotations

import re

from backend.schemas.shared.enums import EventType, TaskStatus, TaskType
from scripts.migrate import DEFAULT_MIGRATIONS_DIR, discover_migrations, validate_migration_filename
from tests.helpers.fake_pg_session import SqliteAsyncSession

EXPECTED_MIGRATION_8_NAME = "20261203050000_sanjeet_shared_platform_runtime.sql"
EXPECTED_MIGRATION_9_NAME = "20261203060000_sanjeet_shared_platform_hardening.sql"
EXPECTED_MIGRATION_10_NAME = "20261203070000_sanjeet_phase6_hitl_reviews.sql"
EXPECTED_MIGRATION_11_NAME = "20261203090000_sanjeet_tax_gst_compliance.sql"
EXPECTED_MIGRATION_12_NAME = "20261203100000_sanjeet_tax_gst_hardening.sql"
EXPECTED_MIGRATION_13_NAME = "20261204073500_sanjeet_staff_organization_memberships.sql"


def _migration_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_8_NAME).read_text(encoding="utf-8")


def _migration_9_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_9_NAME).read_text(encoding="utf-8")


def _migration_10_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_10_NAME).read_text(encoding="utf-8")


def test_migration_8_discovery_and_schema_agnostic_ddl() -> None:
    validate_migration_filename(EXPECTED_MIGRATION_8_NAME)
    validate_migration_filename(EXPECTED_MIGRATION_9_NAME)
    validate_migration_filename(EXPECTED_MIGRATION_10_NAME)
    validate_migration_filename(EXPECTED_MIGRATION_11_NAME)
    validate_migration_filename(EXPECTED_MIGRATION_12_NAME)
    validate_migration_filename(EXPECTED_MIGRATION_13_NAME)
    discovered = [p.name for p in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    assert len(discovered) >= 13
    assert discovered[7:13] == [
        EXPECTED_MIGRATION_8_NAME,
        EXPECTED_MIGRATION_9_NAME,
        EXPECTED_MIGRATION_10_NAME,
        EXPECTED_MIGRATION_11_NAME,
        EXPECTED_MIGRATION_12_NAME,
        EXPECTED_MIGRATION_13_NAME,
    ]
    sql_12 = (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_12_NAME).read_text(encoding="utf-8")
    assert "CREATE SCHEMA" not in sql_12.upper()
    assert "relay_sanjeet." not in sql_12
    assert "public." not in sql_12
    assert "relay_test_integration." not in sql_12

    sql = _migration_sql()
    assert "CREATE SCHEMA" not in sql.upper()
    assert "relay_sanjeet." not in sql
    assert "public." not in sql
    assert "relay_test_integration." not in sql

    created_tables = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created_tables == [
        "tasks",
        "task_documents",
        "task_events",
        "agent_runs",
        "tool_executions",
        "review_items",
        "audit_events",
        "simulated_actions",
        "workflow_checkpoints",
    ]


def test_migration_8_enum_checks_composite_fks_and_indexes() -> None:
    sql = _migration_sql()
    for task_type in TaskType:
        assert f"'{task_type.value}'" in sql
    for task_status in TaskStatus:
        assert f"'{task_status.value}'" in sql
    for ev_type in EventType:
        assert f"'{ev_type.value}'" in sql

    assert "uq_tasks_org_idempotency" in sql
    assert "uq_task_events_task_seq" in sql
    assert "uq_tool_executions_org_tool_idem" in sql
    assert "uq_review_items_pending_action_dedup" in sql
    assert "chk_review_items_no_self_approval" in sql
    assert "fk_document_extractions_task_org" in sql
    assert "fk_document_extractions_agent_run_org" in sql
    assert "fk_bookkeeping_review_items_task_org" in sql
    assert "ON DELETE RESTRICT" in sql


async def test_sqlite_loads_all_8_migrations_cleanly() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        rows = session.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
        table_names = {r["name"] for r in rows}
        for expected in (
            "tasks",
            "task_documents",
            "task_events",
            "agent_runs",
            "tool_executions",
            "review_items",
            "review_proposal_versions",
            "review_information_requests",
            "audit_events",
            "simulated_actions",
            "workflow_checkpoints",
        ):
            assert expected in table_names
    finally:
        await session.close()


def test_migration_9_hardening_ddl() -> None:
    sql = _migration_9_sql()
    assert "CREATE SCHEMA" not in sql.upper()
    assert "relay_sanjeet." not in sql
    assert "public." not in sql
    assert "relay_test_integration." not in sql
    assert "lease_fencing_token" in sql
    assert "chk_tasks_fencing_nonneg" in sql
    assert "reservation_expires_at" in sql
    assert "uq_tool_executions_org_tool_idem_active" in sql
    assert "status IN ('started', 'succeeded')" in sql


def test_migration_10_phase6_hitl_ddl() -> None:
    sql = _migration_10_sql()
    assert "CREATE SCHEMA" not in sql.upper()
    assert "relay_sanjeet." not in sql
    assert "public." not in sql
    assert "relay_test_integration." not in sql

    created_tables = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created_tables == [
        "review_proposal_versions",
        "review_information_requests",
    ]
    for st in (
        "'pending'",
        "'claimed'",
        "'approved'",
        "'rejected'",
        "'modified'",
        "'changes_requested'",
        "'information_requested'",
        "'expired'",
        "'cancelled'",
        "'superseded'",
        "'invalidated'",
        "'consumed'",
    ):
        assert st in sql
    assert "chk_review_items_claim_consistency" in sql
    assert "chk_review_items_no_self_claim" in sql
    assert "chk_review_items_consumed_consistency" in sql
    assert "uq_review_items_active_action_dedup" in sql
    assert "uq_review_prop_ver_entity" in sql
    assert "uq_review_info_req_open" in sql
    assert "raw_extracted_payload" in sql
    assert "correction_history" in sql
