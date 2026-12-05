"""Pydantic v2 contracts for authenticated user profiles, avatars, and domain preferences."""

from __future__ import annotations

import re
import zoneinfo
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.schemas.bookkeeping import Client
from backend.schemas.reports import ReportExportFormat
from backend.schemas.shared.enums import Role, SupportedDocumentKind
from backend.schemas.shared.primitives import Period, UtcDatetime

DEFAULT_PROFILE_TIMEZONE = "Asia/Kolkata"

SUPPORTED_PROFILE_TIMEZONES: tuple[str, ...] = (
    "Asia/Kolkata",
    "UTC",
    "Asia/Dubai",
    "Asia/Singapore",
    "Asia/Tokyo",
    "Asia/Bangkok",
    "Asia/Colombo",
    "Asia/Dhaka",
    "Asia/Kathmandu",
    "Europe/London",
    "Europe/Berlin",
    "Europe/Paris",
    "Europe/Zurich",
    "America/New_York",
    "America/Chicago",
    "America/Denver",
    "America/Los_Angeles",
    "America/Toronto",
    "Australia/Sydney",
    "Pacific/Auckland",
)
_CURATED_TIMEZONE_SET: frozenset[str] = frozenset(SUPPORTED_PROFILE_TIMEZONES)
_CONTROL_OR_HTML_RE = re.compile(r"[\x00-\x1f\x7f<>]")


def _sanitize_profile_text(
    value: str, *, field_label: str, min_len: int = 2, max_len: int = 80
) -> str:
    collapsed = " ".join(value.strip().split())
    if _CONTROL_OR_HTML_RE.search(collapsed):
        raise ValueError(f"{field_label} contains unsupported control or markup characters.")
    if len(collapsed) < min_len:
        raise ValueError(f"{field_label} must be at least {min_len} characters.")
    if len(collapsed) > max_len:
        raise ValueError(f"{field_label} cannot exceed {max_len} characters.")
    return collapsed


def validate_profile_timezone(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or _CONTROL_OR_HTML_RE.search(cleaned):
        raise ValueError("Timezone contains invalid characters.")
    if len(cleaned) < 2 or len(cleaned) > 64:
        raise ValueError("Timezone must be between 2 and 64 characters.")
    if cleaned in _CURATED_TIMEZONE_SET:
        return cleaned
    system_zones = zoneinfo.available_timezones()
    if system_zones and cleaned in system_zones:
        return cleaned
    raise ValueError(
        f"Unsupported IANA timezone '{cleaned}'. "
        "Use a valid IANA zone such as 'Asia/Kolkata' or 'UTC'."
    )


class UserPreferences(BaseModel):
    """Persisted Bookkeeping and GST Tax Filing workspace preferences."""

    model_config = ConfigDict(extra="forbid")

    default_period: Period | None = None
    default_document_kind: SupportedDocumentKind = SupportedDocumentKind.invoice
    default_report_export_format: ReportExportFormat = ReportExportFormat.pdf
    default_gst_return_view: Literal["gstr1", "gstr3b"] = "gstr1"
    notify_approval_required: bool = True
    notify_gst_filing_updates: bool = True
    auto_scroll_sse_logs: bool = True
    compact_data_density: bool = False
    reduce_ui_motion: bool = False


class UserPreferencesUpdate(BaseModel):
    """Partial update payload for user Bookkeeping and GST preferences."""

    model_config = ConfigDict(extra="forbid")

    default_period: Period | None = None
    default_document_kind: SupportedDocumentKind | None = None
    default_report_export_format: ReportExportFormat | None = None
    default_gst_return_view: Literal["gstr1", "gstr3b"] | None = None
    notify_approval_required: bool | None = None
    notify_gst_filing_updates: bool | None = None
    auto_scroll_sse_logs: bool | None = None
    compact_data_density: bool | None = None
    reduce_ui_motion: bool | None = None

    @field_validator("default_period", mode="before")
    @classmethod
    def _normalize_empty_period(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _require_non_empty_patch(self) -> UserPreferencesUpdate:
        if not self.model_fields_set:
            raise ValueError("At least one preference field must be provided.")
        non_nullable = (
            "default_document_kind",
            "default_report_export_format",
            "default_gst_return_view",
            "notify_approval_required",
            "notify_gst_filing_updates",
            "auto_scroll_sse_logs",
            "compact_data_density",
            "reduce_ui_motion",
        )
        for field_name in non_nullable:
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null.")
        return self


class ProfileUpdateRequest(BaseModel):
    """Strictly scoped editable fields for `PATCH /api/v1/profile` (`extra="forbid"`)."""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = None
    job_title: str | None = None
    timezone: str | None = None
    preferences: UserPreferencesUpdate | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _sanitize_profile_text(value, field_label="Display name", min_len=2, max_len=80)

    @field_validator("job_title", mode="before")
    @classmethod
    def _validate_job_title(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Job title must be a string or null.")
        if not value.strip():
            return None
        return _sanitize_profile_text(value, field_label="Job title", min_len=2, max_len=80)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_profile_timezone(value)

    @model_validator(mode="after")
    def _validate_patch_fields(self) -> ProfileUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("At least one editable profile field must be provided.")
        if "display_name" in self.model_fields_set and self.display_name is None:
            raise ValueError("display_name cannot be null or empty.")
        if "timezone" in self.model_fields_set and self.timezone is None:
            raise ValueError("timezone cannot be null or empty.")
        if "preferences" in self.model_fields_set and self.preferences is None:
            raise ValueError("preferences cannot be null.")
        return self


class UserProfileOut(BaseModel):
    """Authenticated user's profile, tenant identity, session provider, and preferences."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    email: str | None = None
    display_name: str
    job_title: str | None = None
    timezone: str = DEFAULT_PROFILE_TIMEZONE
    role: Role
    is_active: bool = True
    organization_id: UUID | None = None
    client: Client | None = None
    authorized_organizations: list[Client] = Field(default_factory=list)
    avatar_url: str | None = None
    has_avatar: bool = False
    auth_mode: Literal["dev", "prod"]
    auth_provider: str | None = None
    email_verified: bool | None = None
    preferences: UserPreferences = Field(default_factory=UserPreferences)
    updated_at: UtcDatetime | None = None


class AvatarUploadOut(BaseModel):
    """Response payload for `POST /api/v1/profile/avatar`."""

    model_config = ConfigDict(extra="forbid")

    avatar_url: str
    has_avatar: bool = True
    content_type: str
    size_bytes: int
    updated_at: UtcDatetime
