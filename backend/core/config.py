"""Application configuration loaded from environment variables / .env."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from backend.schemas.shared.enums import Role

DB_SCHEMA_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_DB_POOL_SIZE = 5
DEFAULT_DB_MAX_OVERFLOW = 10
DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "https://relay-kzld.onrender.com",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)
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


def _normalize_origin(raw: str) -> str:
    cleaned = raw.strip().strip("\"'")
    if cleaned != "*":
        cleaned = cleaned.rstrip("/")
    return cleaned


def _parse_cors_origins(value: object) -> list[str]:
    """Parse CORS_ORIGINS from comma-separated text, JSON array string, or list."""
    if value is None or value == "":
        return []
    raw_items: list[str]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "CORS_ORIGINS JSON value must be a valid array of origin strings."
                ) from exc
            if not isinstance(parsed, list):
                raise ValueError("CORS_ORIGINS JSON value must be a list of strings.")
            raw_items = [str(item) for item in parsed]
        else:
            raw_items = text.split(",")
    elif isinstance(value, list):
        raw_items = [str(item) for item in value]
    else:
        raise ValueError("CORS_ORIGINS must be a comma-separated string or list of strings")

    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        origin = _normalize_origin(item)
        if origin and origin not in seen:
            seen.add(origin)
            normalized.append(origin)
    return normalized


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

    EMAIL_PROVIDER: Literal["mock", "resend", "disabled"] = "disabled"
    EMAIL_FROM_ADDRESS: str = "noreply@relay.local"
    EMAIL_FROM_NAME: str = "RELAY"
    EMAIL_REQUEST_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0.0, le=60.0)
    RESEND_API_KEY: SecretStr | None = None
    RESEND_BASE_URL: str = "https://api.resend.com"
    EMAIL_PAYLOAD_ENCRYPTION_KEY_ID: str = ""
    EMAIL_PAYLOAD_ENCRYPTION_KEYS: SecretStr | None = None

    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_CORS_ORIGINS)
    )
    FRONTEND_APP_URL: str = ""
    WORKER_ORGANIZATION_ID: UUID | None = None
    LOG_LEVEL: str = "INFO"

    @field_validator("FRONTEND_APP_URL", mode="before")
    @classmethod
    def validate_frontend_app_url(cls, value: object) -> str:
        """Normalize optional public frontend base URL for email links."""
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("FRONTEND_APP_URL must be a string.")
        return _normalize_origin(value)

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

    @field_validator("WORKER_ORGANIZATION_ID", mode="before")
    @classmethod
    def validate_worker_organization_id(cls, value: object) -> UUID | None:
        """Validate optional WORKER_ORGANIZATION_ID strictly as a UUID or None."""
        if value is None:
            return None
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                return None
            try:
                return UUID(cleaned)
            except ValueError as exc:
                raise ValueError(
                    "WORKER_ORGANIZATION_ID must be a valid UUID string or unset."
                ) from exc
        raise ValueError("WORKER_ORGANIZATION_ID must be a valid UUID string or unset.")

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
            self.RESEND_API_KEY,
            self.EMAIL_PAYLOAD_ENCRYPTION_KEYS,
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
