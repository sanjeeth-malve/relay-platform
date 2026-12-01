"""Application configuration loaded from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from backend.schemas.shared.enums import Role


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
    LLM_MODE: Literal["fake", "real"] = "fake"

    DATABASE_URL: SecretStr | None = None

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

    GEMINI_API_KEY: SecretStr | None = None
    GEMINI_MODEL: str = ""

    STORAGE_BUCKET: str = "documents"

    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    LOG_LEVEL: str = "INFO"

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
            self.GEMINI_API_KEY,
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
