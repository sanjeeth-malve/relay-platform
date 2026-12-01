"""Verify committed docs/contracts/openapi.json matches a fresh FastAPI export."""

from __future__ import annotations

from scripts.export_openapi import OPENAPI_PATH, generate_openapi_text


def test_openapi_contract_is_up_to_date() -> None:
    assert OPENAPI_PATH.exists(), (
        "docs/contracts/openapi.json is missing. Run `python scripts/export_openapi.py`."
    )
    committed = OPENAPI_PATH.read_text(encoding="utf-8")
    fresh = generate_openapi_text()
    assert committed == fresh, (
        "docs/contracts/openapi.json is stale. Run `python scripts/export_openapi.py` "
        "and commit the updated file."
    )
