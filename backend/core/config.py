"""Application configuration loaded from environment variables / .env."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from backend.schemas.shared.enums import Role

DB_SCHEMA_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_DB_POOL_SIZE = 5
DEFAULT_DB_MAX_OVERFLOW = 10
FORBIDDEN_DB_SCHEMAS: frozenset[str] = frozenset(
    {
        "public",
        "auth",
        "storage",
        "extensions",
        "pg_catalog",
        "information_schema",
    }
)


def validate_db_schema(value: str) -> str:
    """Validate and return a safe Postgres schema name."""
    if not isinstance(value, str):
        raise ValueError("DB_SCHEMA must be a string.")
    schema = value.strip()
    if schema in FORBIDDEN_DB_SCHEMAS:
        raise ValueError(
            f"DB_SCHEMA '{schema}' is forbidden; use a dedicated schema like "
            "'relay_lead', 'relay_sanjeet', or 'relay_demo'."
        )
    if not DB_SCHEMA_RE.match(schema):
        raise ValueError(f"Invalid DB_SCHEMA '{schema}'. Must match ^[a-z][a-z0-9_]{{2,40}}$.")
    return schema


def quote_schema_ident(schema: str) -> str:
    """Return a safely double-quoted SQL identifier after strict schema validation."""
    validated = validate_db_schema(schema)
    return f'"{validated}"'


def _parse_cors_origins(value: object) -> list[str]:
    """Parse CORS_ORIGINS from comma-separated text or list."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ValueError("CORS_ORIGINS must be a comma-separated string or list of strings")


class Settings(BaseSettings):
    """Runtime settings for the RELAY modular monolith."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    AUTH_MODE: Literal["dev", "prod"] = "dev"
    DEV_USER_ROLE: Role = Role.client
    LLM_MODE: Literal["fake", "openai", "gemini", "openrouter", "real"] = "fake"
    LLM_PROVIDER: Literal["openai", "gemini", "openrouter"] = "openai"

    DATABASE_URL: SecretStr | None = None
    DB_SCHEMA: str = "relay_dev"
    DB_POOL_SIZE: int = Field(default=DEFAULT_DB_POOL_SIZE, ge=1, le=50)
    DB_MAX_OVERFLOW: int = Field(default=DEFAULT_DB_MAX_OVERFLOW, ge=0, le=100)

    SUPABASE_URL: str = ""
    SUPABASE_PUBLISHABLE_KEY: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_PUBLISHABLE_KEY", "SUPABASE_ANON_KEY"),
    )
    SUPABASE_SECRET_KEY: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_SECRET_KEY", "SUPABASE_SERVICE_ROLE_KEY"),
    )
    SUPABASE_JWKS_URL: str | None = None
    SUPABASE_JWT_SECRET: SecretStr | None = None

    OPENAI_API_KEY: SecretStr | None = None
    OPENAI_MODEL: str = DEFAULT_OPENAI_MODEL

    GEMINI_API_KEY: SecretStr | None = None
    GEMINI_MODEL: str = ""

    OPENROUTER_API_KEY: SecretStr | None = None
    OPENROUTER_MODEL: str = ""
    OPENROUTER_BASE_URL: str = DEFAULT_OPENROUTER_BASE_URL
    OPENROUTER_HTTP_REFERER: str = ""
    OPENROUTER_APP_TITLE: str = "RELAY"

    STORAGE_BUCKET: str = "documents"

    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    LOG_LEVEL: str = "INFO"

    @field_validator("DB_SCHEMA", mode="before")
    @classmethod
    def validate_schema_name(cls, value: object) -> str:
        """Validate DB_SCHEMA against allowed identifier pattern and reserved names."""
        if not isinstance(value, str):
            raise ValueError("DB_SCHEMA must be a string.")
        return validate_db_schema(value)

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def validate_cors_origins(cls, value: object) -> list[str]:
        """Normalize CORS_ORIGINS from env string or list."""
        return _parse_cors_origins(value)

    def secret_values(self) -> list[str]:
        """Return non-empty raw secret values for log redaction filters."""
        candidates = (
            self.DATABASE_URL,
            self.SUPABASE_PUBLISHABLE_KEY,
            self.SUPABASE_SECRET_KEY,
            self.SUPABASE_JWT_SECRET,
            self.OPENAI_API_KEY,
            self.GEMINI_API_KEY,
            self.OPENROUTER_API_KEY,
        )
        return [
            secret.get_secret_value()
            for secret in candidates
            if secret is not None and secret.get_secret_value()
        ]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
