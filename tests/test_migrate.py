"""Unit tests for SQL migration filename validation and ordering (no DB required)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.migrate import discover_migrations, validate_migration_filename


def test_valid_migration_filenames_and_ordering(tmp_path: Path) -> None:
    names = [
        "20261201120000_lead_shared_core_tables.sql",
        "20261201100000_lead_shared_init.sql",
        "20261202090000_sanjeet_tax_returns.sql",
    ]
    for name in names:
        validate_migration_filename(name)
        (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")

    # Non-.sql files like .gitkeep should be ignored
    (tmp_path / ".gitkeep").write_text("", encoding="utf-8")

    discovered = [p.name for p in discover_migrations(tmp_path)]
    assert discovered == [
        "20261201100000_lead_shared_init.sql",
        "20261201120000_lead_shared_core_tables.sql",
        "20261202090000_sanjeet_tax_returns.sql",
    ]


@pytest.mark.parametrize(
    "bad_name",
    [
        "0001_initial.sql",
        "20261201_lead_shared_init.sql",
        "20261201100000_Lead_shared_init.sql",
        "20261201100000_lead_init.sql",
        "20261201100000_lead_shared_BadName.sql",
    ],
)
def test_invalid_migration_filename_rejected(tmp_path: Path, bad_name: str) -> None:
    (tmp_path / bad_name).write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid migration filename"):
        discover_migrations(tmp_path)
