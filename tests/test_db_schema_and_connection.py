"""Tests for DB_SCHEMA validation, identifier quoting, and engine_connect_args."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.db.connection import engine_connect_args


@pytest.mark.parametrize(
    "valid_schema",
    ["relay_dev", "relay_lead", "relay_sanjeet", "relay_demo", "abc", "a_123"],
)
def test_valid_db_schema_names(valid_schema: str) -> None:
    assert validate_db_schema(valid_schema) == valid_schema
    assert quote_schema_ident(valid_schema) == f'"{valid_schema}"'
    settings = Settings(DB_SCHEMA=valid_schema, _env_file=None)
    assert valid_schema == settings.DB_SCHEMA
    assert engine_connect_args(settings) == {"server_settings": {"search_path": valid_schema}}


@pytest.mark.parametrize(
    "forbidden",
    ["public", "auth", "storage", "extensions", "pg_catalog", "information_schema"],
)
def test_forbidden_db_schemas_rejected(forbidden: str) -> None:
    with pytest.raises(ValueError, match="forbidden"):
        validate_db_schema(forbidden)
    with pytest.raises(ValueError, match="forbidden"):
        quote_schema_ident(forbidden)
    with pytest.raises(ValidationError):
        Settings(DB_SCHEMA=forbidden, _env_file=None)


@pytest.mark.parametrize(
    "bad_schema",
    [
        "ab",
        "1relay",
        "Relay_Dev",
        "relay-lead",
        "relay.lead",
        'relay"; DROP TABLE users;--',
        "a" * 42,
        "",
    ],
)
def test_invalid_db_schema_patterns_rejected(bad_schema: str) -> None:
    with pytest.raises(ValueError):
        validate_db_schema(bad_schema)
    with pytest.raises(ValueError):
        quote_schema_ident(bad_schema)
    with pytest.raises(ValidationError):
        Settings(DB_SCHEMA=bad_schema, _env_file=None)


def test_default_db_schema_and_connect_args() -> None:
    settings = Settings(_env_file=None)
    assert settings.DB_SCHEMA == "relay_dev"
    assert engine_connect_args(settings) == {"server_settings": {"search_path": "relay_dev"}}
