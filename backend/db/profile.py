"""Database repository for authenticated user profiles, avatars, and preferences."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, MetaData, Table, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, ForbiddenError
from backend.db.runtime.tables import utcnow
from backend.db.runtime.tools import record_runtime_audit_event
from backend.db.tenancy import is_postgresql_session
from backend.schemas.profile import (
    DEFAULT_PROFILE_TIMEZONE,
    ProfileUpdateRequest,
    UserPreferences,
)
from backend.schemas.shared.enums import Role

_METADATA = MetaData()

user_profiles_extended_table = Table(
    "user_profiles",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column(
        "organization_id",
        PG_UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("role", Text, nullable=False),
    Column("display_name", Text, nullable=False),
    Column("email", Text, nullable=True),
    Column("job_title", Text, nullable=True),
    Column("timezone", Text, nullable=False),
    Column("avatar_storage_path", Text, nullable=True),
    Column(
        "preferences_json",
        sa.JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
    ),
    Column("is_active", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


@dataclass(frozen=True, slots=True)
class UserProfileRecord:
    """Strongly typed projection of an active row in `user_profiles`."""

    user_id: UUID
    organization_id: UUID | None
    role: Role
    display_name: str
    email: str | None
    job_title: str | None
    timezone: str
    avatar_storage_path: str | None
    preferences: UserPreferences
    is_active: bool
    updated_at: datetime | None


def _coerce_preferences(raw: object) -> UserPreferences:
    if not isinstance(raw, dict):
        return UserPreferences()
    try:
        return UserPreferences.model_validate(raw)
    except ValidationError:
        cleaned: dict[str, Any] = {}
        defaults = UserPreferences().model_dump(mode="python")
        for key in defaults:
            if key in raw:
                try:
                    candidate = UserPreferences.model_validate({key: raw[key]})
                    cleaned[key] = getattr(candidate, key)
                except ValidationError:
                    continue
        return UserPreferences.model_validate(cleaned)


def _row_to_profile_record(row: sa.RowMapping) -> UserProfileRecord:
    raw_role = str(row["role"])
    timezone_val = row.get("timezone")
    cleaned_tz = (
        str(timezone_val).strip()
        if isinstance(timezone_val, str) and timezone_val.strip()
        else DEFAULT_PROFILE_TIMEZONE
    )
    raw_email = row.get("email")
    raw_job = row.get("job_title")
    raw_avatar = row.get("avatar_storage_path")
    return UserProfileRecord(
        user_id=UUID(str(row["id"])),
        organization_id=(
            UUID(str(row["organization_id"])) if row.get("organization_id") is not None else None
        ),
        role=Role(raw_role),
        display_name=str(row["display_name"]),
        email=str(raw_email) if isinstance(raw_email, str) and raw_email.strip() else None,
        job_title=str(raw_job) if isinstance(raw_job, str) and raw_job.strip() else None,
        timezone=cleaned_tz,
        avatar_storage_path=(
            str(raw_avatar).strip() if isinstance(raw_avatar, str) and raw_avatar.strip() else None
        ),
        preferences=_coerce_preferences(row.get("preferences_json")),
        is_active=bool(row["is_active"]),
        updated_at=row.get("updated_at"),
    )


async def get_user_profile_record(
    session: AsyncSession,
    *,
    user_id: UUID,
    for_update: bool = False,
) -> UserProfileRecord | None:
    """Load an active user's full profile record strictly by authenticated `user_id`."""
    stmt = sa.select(user_profiles_extended_table).where(
        user_profiles_extended_table.c.id == user_id,
        user_profiles_extended_table.c.is_active.is_(True),
    )
    if for_update and is_postgresql_session(session):
        stmt = stmt.with_for_update(of=[user_profiles_extended_table])
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        return None
    return _row_to_profile_record(row)


async def update_user_profile_record(
    session: AsyncSession,
    *,
    user_id: UUID,
    payload: ProfileUpdateRequest,
    audit_organization_id: UUID | None,
) -> UserProfileRecord:
    """Atomically update permitted profile fields and merged preferences in PostgreSQL."""
    current = await get_user_profile_record(session, user_id=user_id, for_update=True)
    if current is None:
        raise ForbiddenError("User account is not provisioned or is inactive.")

    values: dict[str, Any] = {}
    changed_fields: list[str] = []

    if (
        "display_name" in payload.model_fields_set
        and payload.display_name is not None
        and payload.display_name != current.display_name
    ):
        values["display_name"] = payload.display_name
        changed_fields.append("display_name")

    if "job_title" in payload.model_fields_set and payload.job_title != current.job_title:
        values["job_title"] = payload.job_title
        changed_fields.append("job_title")

    if (
        "timezone" in payload.model_fields_set
        and payload.timezone is not None
        and payload.timezone != current.timezone
    ):
        values["timezone"] = payload.timezone
        changed_fields.append("timezone")

    if "preferences" in payload.model_fields_set and payload.preferences is not None:
        patch_prefs = payload.preferences.model_dump(mode="json", exclude_unset=True)
        existing_prefs = current.preferences.model_dump(mode="json")
        merged = {**existing_prefs, **patch_prefs}
        validated_prefs = UserPreferences.model_validate(merged).model_dump(mode="json")
        if validated_prefs != existing_prefs:
            values["preferences_json"] = validated_prefs
            for key, new_val in patch_prefs.items():
                if existing_prefs.get(key) != new_val:
                    changed_fields.append(f"preferences.{key}")

    if not values:
        return current

    now = utcnow()
    values["updated_at"] = now
    upd_stmt = (
        sa.update(user_profiles_extended_table)
        .where(
            user_profiles_extended_table.c.id == user_id,
            user_profiles_extended_table.c.is_active.is_(True),
        )
        .values(**values)
        .returning(user_profiles_extended_table)
    )
    updated_row = (await session.execute(upd_stmt)).mappings().first()
    if updated_row is None:
        raise ConflictError("User profile could not be updated concurrently. Please retry.")

    if audit_organization_id is not None:
        await record_runtime_audit_event(
            session,
            organization_id=audit_organization_id,
            actor_user_id=user_id,
            actor_role=current.role.value,
            event_type="user_profile.updated",
            entity_type="user_profile",
            entity_id=user_id,
            details={"changed_fields": changed_fields},
        )
    return _row_to_profile_record(updated_row)


async def set_user_avatar_storage_path(
    session: AsyncSession,
    *,
    user_id: UUID,
    avatar_storage_path: str | None,
    audit_organization_id: UUID | None,
) -> tuple[UserProfileRecord, str | None]:
    """Update `user_profiles.avatar_storage_path` atomically and return `(record, old_path)`."""
    current = await get_user_profile_record(session, user_id=user_id, for_update=True)
    if current is None:
        raise ForbiddenError("User account is not provisioned or is inactive.")

    previous_path = current.avatar_storage_path
    if avatar_storage_path == previous_path:
        return current, previous_path

    now = utcnow()
    upd_stmt = (
        sa.update(user_profiles_extended_table)
        .where(
            user_profiles_extended_table.c.id == user_id,
            user_profiles_extended_table.c.is_active.is_(True),
        )
        .values(avatar_storage_path=avatar_storage_path, updated_at=now)
        .returning(user_profiles_extended_table)
    )
    updated_row = (await session.execute(upd_stmt)).mappings().first()
    if updated_row is None:
        raise ConflictError("User profile avatar could not be updated concurrently. Please retry.")

    if audit_organization_id is not None:
        event_type = (
            "user_profile.avatar_updated"
            if avatar_storage_path is not None
            else "user_profile.avatar_removed"
        )
        await record_runtime_audit_event(
            session,
            organization_id=audit_organization_id,
            actor_user_id=user_id,
            actor_role=current.role.value,
            event_type=event_type,
            entity_type="user_profile",
            entity_id=user_id,
            details={
                "has_avatar": avatar_storage_path is not None,
                "replaced_previous": previous_path is not None,
            },
        )

    return _row_to_profile_record(updated_row), previous_path
