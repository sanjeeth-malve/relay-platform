"""Unit tests for Phase 10.5.2 worker dev/prod database startup validation."""

from __future__ import annotations

from backend.core.config import Settings
from backend.workers.__main__ import validate_worker_startup_settings


def test_worker_startup_dev_mode_allows_local_postgres_and_blocks_remote_hosts() -> None:
    local_dev = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        EMAIL_PROVIDER="mock",
        DATABASE_URL="postgresql+asyncpg://relay_test:devpass@127.0.0.1:5432/relay_test",
        DB_SCHEMA="relay_test_integration",
        _env_file=None,
    )
    assert validate_worker_startup_settings(local_dev) == []

    missing_db = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DATABASE_URL=None,
        DB_SCHEMA="relay_test_integration",
        _env_file=None,
    )
    missing_issues = validate_worker_startup_settings(missing_db)
    assert any("DATABASE_URL is required" in issue for issue in missing_issues)

    remote_dev = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DATABASE_URL="postgresql+asyncpg://user:pass@db.prod.supabase.co:5432/postgres?sslmode=require",
        DB_SCHEMA="relay_test_integration",
        _env_file=None,
    )
    remote_issues = validate_worker_startup_settings(remote_dev)
    assert any(
        "remote DATABASE_URL hosts are forbidden in dev mode" in issue for issue in remote_issues
    )


def test_worker_startup_prod_mode_retains_all_production_safety_checks() -> None:
    unsafe_prod = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DATABASE_URL="postgresql+asyncpg://user:pass@db.prod.supabase.co:5432/postgres",
        DB_SCHEMA="relay_prod",
        SUPABASE_URL="",
        SUPABASE_SECRET_KEY=None,
        _env_file=None,
    )
    issues = validate_worker_startup_settings(unsafe_prod)
    assert any("sslmode=require" in issue for issue in issues)
    assert any("SUPABASE_URL" in issue for issue in issues)
    assert any("SUPABASE_SECRET_KEY" in issue for issue in issues)
