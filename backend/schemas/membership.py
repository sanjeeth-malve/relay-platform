"""Domain types for global identity and organization memberships (Phase 1)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BusinessRole(StrEnum):
    """Finalized organization-level business roles (Phase 1)."""

    client = "client"
    reviewer = "reviewer"


class ReviewerPermission(StrEnum):
    """Granular, independently enforced Reviewer permissions (Phase 6)."""

    review_correct = "review.correct"
    review_revalidate = "review.revalidate"
    review_approve = "review.approve"
    accounting_post = "accounting.post"


DEFAULT_REVIEWER_PERMISSIONS: tuple[ReviewerPermission, ...] = (
    ReviewerPermission.review_correct,
    ReviewerPermission.review_revalidate,
    ReviewerPermission.review_approve,
)


class MembershipStatus(StrEnum):
    """Lifecycle states for an organization membership."""

    active = "active"
    suspended = "suspended"
    revoked = "revoked"


class WorkspaceType(StrEnum):
    """Target UI/API workspace types derived from active memberships."""

    my_business = "my_business"
    review_work = "review_work"


class AccountAuthState(StrEnum):
    """Explicit backend authentication and onboarding state model (Phase 2)."""

    email_unverified = "email_unverified"
    profile_incomplete = "profile_incomplete"
    no_active_membership = "no_active_membership"
    onboarding_incomplete = "onboarding_incomplete"
    active_client = "active_client"
    active_reviewer = "active_reviewer"
    dual_role = "dual_role"
    membership_suspended_or_revoked = "membership_suspended_or_revoked"


class OrganizationMembership(BaseModel):
    """Authoritative organization membership record."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    user_id: UUID
    organization_id: UUID
    role: BusinessRole
    is_owner: bool = False
    status: MembershipStatus = MembershipStatus.active
    granted_by: UUID | None = None
    permissions: list[ReviewerPermission] | None = None
    created_at: datetime
    updated_at: datetime
    revoked_at: datetime | None = None

    @property
    def effective_permissions(self) -> set[ReviewerPermission]:
        """Return the explicit permission set for active Reviewer memberships.

        - Client memberships never hold Reviewer/accounting staff permissions.
        - Suspended or revoked memberships hold zero effective permissions.
        - Reviewer memberships with `permissions=None` receive the default
          non-posting Reviewer set (`review.correct`, `review.revalidate`, `review.approve`).
        - Explicit `permissions` lists grant ONLY the listed permissions.
        """
        if self.status != MembershipStatus.active or self.role != BusinessRole.reviewer:
            return set()
        if self.permissions is None:
            return set(DEFAULT_REVIEWER_PERMISSIONS)
        return set(self.permissions)

    @model_validator(mode="after")
    def _validate_invariants(self) -> OrganizationMembership:
        if self.is_owner and self.role != BusinessRole.client:
            raise ValueError("Only a client membership may hold organization ownership.")
        if self.role == BusinessRole.client and self.permissions is not None:
            raise ValueError("Client memberships cannot hold Reviewer permissions.")
        if self.granted_by is not None and self.granted_by == self.user_id:
            raise ValueError("A user cannot grant a membership to themselves.")
        if self.status == MembershipStatus.revoked and self.revoked_at is None:
            raise ValueError("Revoked memberships must record revoked_at.")
        if self.status != MembershipStatus.revoked and self.revoked_at is not None:
            raise ValueError("Non-revoked memberships must have revoked_at=None.")
        return self


class MembershipCollection(BaseModel):
    """All memberships (active or historical) belonging to a global user."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    memberships: list[OrganizationMembership] = Field(default_factory=list)

    @property
    def active_memberships(self) -> list[OrganizationMembership]:
        return [m for m in self.memberships if m.status == MembershipStatus.active]

    @property
    def client_membership(self) -> OrganizationMembership | None:
        return next(
            (m for m in self.active_memberships if m.role == BusinessRole.client),
            None,
        )

    @property
    def reviewer_memberships(self) -> list[OrganizationMembership]:
        return [m for m in self.active_memberships if m.role == BusinessRole.reviewer]

    @property
    def has_client_workspace(self) -> bool:
        return self.client_membership is not None

    @property
    def has_reviewer_workspace(self) -> bool:
        return len(self.reviewer_memberships) > 0

    @property
    def available_workspaces(self) -> list[WorkspaceType]:
        workspaces: list[WorkspaceType] = []
        if self.has_client_workspace:
            workspaces.append(WorkspaceType.my_business)
        if self.has_reviewer_workspace:
            workspaces.append(WorkspaceType.review_work)
        return workspaces

    @property
    def authorized_organization_ids(self) -> list[UUID]:
        return [m.organization_id for m in self.active_memberships]

    def for_organization(self, organization_id: UUID) -> OrganizationMembership | None:
        return next(
            (m for m in self.active_memberships if m.organization_id == organization_id),
            None,
        )


class OrganizationAccessContext(BaseModel):
    """Resolved per-request organization authorization derived from DB membership."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    organization_id: UUID
    membership_id: UUID
    role: BusinessRole
    is_owner: bool = False
    status: MembershipStatus = MembershipStatus.active


class LegacyAdminRecord(BaseModel):
    """Preserved legacy `admin` record surfaced during backfill without auto-promotion."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    organization_id: UUID | None = None
    source: str
    is_active: bool
    note: str = "Preserved in legacy tables; not automatically promoted to reviewer."


class MembershipBackfillReport(BaseModel):
    """Structured diagnostic summary from membership backfill."""

    model_config = ConfigDict(extra="forbid")

    clients_backfilled: int = 0
    reviewers_backfilled: int = 0
    skipped_existing: int = 0
    owners_synchronized: int = 0
    preserved_legacy_admins: list[LegacyAdminRecord] = Field(default_factory=list)
