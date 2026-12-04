"""Pydantic v2 contracts for Phase 11D self-service business onboarding & provisioning."""

from __future__ import annotations

import re
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.rules.gst.india_gst import is_valid_state_code, normalize_gstin, normalize_state_code
from backend.rules.gst.onboarding_rules import (
    current_indian_financial_year,
    mask_pan,
    normalize_and_validate_pan,
    normalize_mobile_number,
    normalize_pin_code,
    validate_financial_year_code,
    validate_onboarding_gst_rules,
)
from backend.schemas.bookkeeping import Client
from backend.schemas.shared.enums import Role
from backend.schemas.shared.primitives import UtcDatetime

_SIMPLE_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_LOGO_PATH_RE = re.compile(r"^[a-z0-9_./-]{3,240}\.(png|jpg|jpeg|webp)$", re.IGNORECASE)


class OnboardingLifecycleState(StrEnum):
    unauthenticated = "unauthenticated"
    authenticated_unregistered = "authenticated_unregistered"
    onboarding_in_progress = "onboarding_in_progress"
    onboarding_completed = "onboarding_completed"
    onboarding_recovery_required = "onboarding_recovery_required"
    inactive_or_blocked = "inactive_or_blocked"


class OnboardingRegistrationStatus(StrEnum):
    draft = "draft"
    submitting = "submitting"
    completed = "completed"
    blocked = "blocked"


class BusinessTypeOption(StrEnum):
    retail_shop = "retail_shop"
    wholesale_distribution = "wholesale_distribution"
    service_business = "service_business"
    manufacturing = "manufacturing"
    professional_services = "professional_services"
    other = "other"


class BusinessConstitution(StrEnum):
    sole_proprietorship = "sole_proprietorship"
    partnership = "partnership"
    llp = "llp"
    private_limited = "private_limited"
    public_limited = "public_limited"
    one_person_company = "one_person_company"
    huf = "huf"
    trust_society = "trust_society"
    other = "other"


class AccountingBasis(StrEnum):
    accrual = "accrual"
    cash = "cash"


class OnboardingFilingFrequency(StrEnum):
    monthly = "monthly"
    quarterly = "quarterly"
    composition = "composition"
    none = "none"


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _validate_safe_logo_path(raw: str | None) -> str | None:
    cleaned = _strip_optional(raw)
    if cleaned is None:
        return None
    lower = cleaned.lower()
    if (
        ".." in cleaned
        or "://" in cleaned
        or lower.startswith("data:")
        or lower.startswith("javascript:")
        or lower.endswith(".svg")
    ):
        raise ValueError("Logo reference must be a safe PNG, JPEG, or WebP object key.")
    if not _LOGO_PATH_RE.match(cleaned):
        raise ValueError("Logo reference must point to a sanitized PNG, JPEG, or WebP file.")
    return cleaned


class AddressInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line1: str = Field(min_length=2, max_length=200)
    line2: str | None = Field(default=None, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    state: str = Field(min_length=2, max_length=100)
    state_code: str = Field(min_length=2, max_length=2)
    pin_code: str = Field(min_length=6, max_length=6)
    country: str = Field(default="IN", min_length=2, max_length=2)

    @field_validator("line1", "city", "state")
    @classmethod
    def _clean_required_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Address field must not be blank.")
        return stripped

    @field_validator("line2", mode="before")
    @classmethod
    def _clean_line2(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("state_code", mode="before")
    @classmethod
    def _check_state_code(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("State code is required.")
        normalized = normalize_state_code(value)
        if not normalized or not is_valid_state_code(normalized):
            raise ValueError("Select a valid 2-digit Indian state or UT code.")
        return normalized

    @field_validator("pin_code", mode="before")
    @classmethod
    def _check_pin_code(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("PIN code is required.")
        normalized = normalize_pin_code(value)
        assert normalized is not None
        return normalized

    @field_validator("country", mode="before")
    @classmethod
    def _check_country(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Country code is required.")
        upper = value.strip().upper()
        if upper != "IN":
            raise ValueError("Only India ('IN') is supported for RELAY business registration.")
        return upper


class AddressDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line1: str | None = Field(default=None, max_length=200)
    line2: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    state_code: str | None = Field(default=None, max_length=2)
    pin_code: str | None = Field(default=None, max_length=10)
    country: str | None = Field(default="IN", max_length=2)

    @field_validator("line1", "line2", "city", "state", mode="before")
    @classmethod
    def _clean_opt(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("state_code", mode="before")
    @classmethod
    def _check_state_code_opt(cls, value: str | None) -> str | None:
        cleaned = _strip_optional(value)
        if cleaned is None:
            return None
        if not is_valid_state_code(cleaned):
            raise ValueError("Select a valid 2-digit Indian state or UT code.")
        return cleaned

    @field_validator("pin_code", mode="before")
    @classmethod
    def _check_pin_opt(cls, value: str | None) -> str | None:
        return normalize_pin_code(_strip_optional(value))

    @field_validator("country", mode="before")
    @classmethod
    def _check_country_opt(cls, value: str | None) -> str:
        cleaned = _strip_optional(value)
        if not cleaned:
            return "IN"
        upper = cleaned.upper()
        if upper != "IN":
            raise ValueError("Only India ('IN') is supported.")
        return upper


class RegistrationDraftUpsertRequest(BaseModel):
    """Partial draft update payload persisted server-side per authenticated user."""

    model_config = ConfigDict(extra="forbid")

    # Step 1: Owner info
    owner_full_name: str | None = Field(default=None, max_length=160)
    owner_email: str | None = Field(default=None, max_length=200)
    owner_mobile: str | None = Field(default=None, max_length=30)
    owner_designation: str | None = Field(default=None, max_length=100)
    owner_alt_contact: str | None = Field(default=None, max_length=30)

    # Step 2: Business identity
    business_display_name: str | None = Field(default=None, max_length=200)
    legal_business_name: str | None = Field(default=None, max_length=200)
    business_type: BusinessTypeOption | None = None
    industry_category: str | None = Field(default=None, max_length=120)
    business_constitution: BusinessConstitution | None = None
    business_description: str | None = Field(default=None, max_length=500)
    logo_storage_path: str | None = Field(default=None, max_length=260)

    # Step 3: GST & tax
    gst_registered: bool | None = None
    gstin: str | None = Field(default=None, max_length=20)
    gst_state_code: str | None = Field(default=None, max_length=4)
    composition_scheme: bool | None = None
    pan: str | None = Field(default=None, max_length=20)

    # Step 4: Addresses
    principal_address: AddressDraftInput | None = None
    billing_same_as_principal: bool | None = None
    billing_address: AddressDraftInput | None = None

    # Step 5: Bookkeeping setup
    financial_year: str | None = Field(default=None, max_length=12)
    accounting_basis: AccountingBasis | None = None
    base_currency: str | None = Field(default=None, max_length=3)
    filing_frequency: OnboardingFilingFrequency | None = None

    # Step 6: Review & consent flags
    accuracy_confirmed: bool | None = None
    terms_accepted: bool | None = None
    privacy_acknowledged: bool | None = None
    consent_version: str | None = Field(default=None, max_length=32)

    @field_validator(
        "owner_full_name",
        "owner_designation",
        "business_display_name",
        "legal_business_name",
        "industry_category",
        "business_description",
        "consent_version",
        mode="before",
    )
    @classmethod
    def _clean_text(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("owner_email", mode="before")
    @classmethod
    def _clean_email(cls, value: str | None) -> str | None:
        cleaned = _strip_optional(value)
        if cleaned is None:
            return None
        lower = cleaned.lower()
        if not _SIMPLE_EMAIL_RE.match(lower):
            raise ValueError("Enter a valid contact email address.")
        return lower

    @field_validator("owner_mobile", "owner_alt_contact", mode="before")
    @classmethod
    def _clean_mobile(cls, value: str | None) -> str | None:
        return normalize_mobile_number(_strip_optional(value))

    @field_validator("logo_storage_path", mode="before")
    @classmethod
    def _clean_logo(cls, value: str | None) -> str | None:
        return _validate_safe_logo_path(value)

    @field_validator("gstin", mode="before")
    @classmethod
    def _clean_gstin(cls, value: str | None) -> str | None:
        return normalize_gstin(value)

    @field_validator("gst_state_code", mode="before")
    @classmethod
    def _clean_gst_state(cls, value: str | None) -> str | None:
        cleaned = normalize_state_code(value)
        if cleaned is not None and not is_valid_state_code(cleaned):
            raise ValueError("Invalid 2-digit Indian GST state code.")
        return cleaned

    @field_validator("pan", mode="before")
    @classmethod
    def _clean_pan(cls, value: str | None) -> str | None:
        return normalize_and_validate_pan(_strip_optional(value))

    @field_validator("financial_year", mode="before")
    @classmethod
    def _clean_fy(cls, value: str | None) -> str | None:
        return validate_financial_year_code(_strip_optional(value))

    @field_validator("base_currency", mode="before")
    @classmethod
    def _clean_currency(cls, value: str | None) -> str | None:
        cleaned = _strip_optional(value)
        if cleaned is None:
            return None
        upper = cleaned.upper()
        if upper != "INR":
            raise ValueError("Only INR is supported as the base currency.")
        return upper


class RegistrationSubmitRequest(BaseModel):
    """Complete, strictly validated business registration submission payload."""

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=8, max_length=128)

    # Step 1: Owner
    owner_full_name: str = Field(min_length=2, max_length=160)
    owner_email: str | None = Field(default=None, max_length=200)
    owner_mobile: str = Field(min_length=10, max_length=30)
    owner_designation: str = Field(min_length=2, max_length=100)
    owner_alt_contact: str | None = Field(default=None, max_length=30)

    # Step 2: Business identity
    business_display_name: str = Field(min_length=2, max_length=200)
    legal_business_name: str | None = Field(default=None, max_length=200)
    business_type: BusinessTypeOption
    industry_category: str = Field(min_length=2, max_length=120)
    business_constitution: BusinessConstitution
    business_description: str | None = Field(default=None, max_length=500)
    logo_storage_path: str | None = Field(default=None, max_length=260)

    # Step 3: GST & tax
    gst_registered: bool
    gstin: str | None = Field(default=None, max_length=20)
    gst_state_code: str | None = Field(default=None, max_length=4)
    composition_scheme: bool = False
    pan: str | None = Field(default=None, max_length=20)

    # Step 4: Addresses
    principal_address: AddressInput
    billing_same_as_principal: bool = True
    billing_address: AddressInput | None = None

    # Step 5: Bookkeeping setup
    financial_year: str = Field(default_factory=current_indian_financial_year, max_length=12)
    accounting_basis: AccountingBasis = AccountingBasis.accrual
    base_currency: str = Field(default="INR", min_length=3, max_length=3)
    filing_frequency: OnboardingFilingFrequency | None = None

    # Step 6: Legal consent
    accuracy_confirmed: bool
    terms_accepted: bool
    privacy_acknowledged: bool
    consent_version: str = Field(default="2026-12-v1", min_length=3, max_length=32)

    @field_validator("idempotency_key")
    @classmethod
    def _clean_idem(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 8:
            raise ValueError("idempotency_key must contain at least 8 non-space characters.")
        return stripped

    @field_validator(
        "owner_full_name",
        "owner_designation",
        "business_display_name",
        "industry_category",
        "consent_version",
    )
    @classmethod
    def _clean_required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Required field must not be blank.")
        return stripped

    @field_validator("legal_business_name", "business_description", mode="before")
    @classmethod
    def _clean_optional_text(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("owner_email", mode="before")
    @classmethod
    def _clean_email(cls, value: str | None) -> str | None:
        cleaned = _strip_optional(value)
        if cleaned is None:
            return None
        lower = cleaned.lower()
        if not _SIMPLE_EMAIL_RE.match(lower):
            raise ValueError("Enter a valid contact email address.")
        return lower

    @field_validator("owner_mobile", mode="before")
    @classmethod
    def _validate_mobile(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Owner mobile number is required.")
        normalized = normalize_mobile_number(value)
        if not normalized:
            raise ValueError("Owner mobile number is required.")
        return normalized

    @field_validator("owner_alt_contact", mode="before")
    @classmethod
    def _validate_alt_contact(cls, value: str | None) -> str | None:
        return normalize_mobile_number(_strip_optional(value))

    @field_validator("logo_storage_path", mode="before")
    @classmethod
    def _validate_logo(cls, value: str | None) -> str | None:
        return _validate_safe_logo_path(value)

    @field_validator("pan", mode="before")
    @classmethod
    def _validate_pan(cls, value: str | None) -> str | None:
        return normalize_and_validate_pan(_strip_optional(value))

    @field_validator("financial_year", mode="before")
    @classmethod
    def _validate_fy(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Financial year is required.")
        normalized = validate_financial_year_code(value)
        if not normalized:
            raise ValueError("Financial year is required.")
        return normalized

    @field_validator("base_currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Base currency is required.")
        upper = value.strip().upper()
        if upper != "INR":
            raise ValueError("Only INR is supported as the base currency.")
        return upper

    @model_validator(mode="after")
    def _validate_cross_field_rules(self) -> RegistrationSubmitRequest:
        if not self.billing_same_as_principal and self.billing_address is None:
            raise ValueError(
                "Provide a billing address or mark billing address as same as principal place."
            )
        if self.billing_same_as_principal:
            self.billing_address = None

        norm_gstin, effective_state, effective_freq = validate_onboarding_gst_rules(
            gst_registered=self.gst_registered,
            gstin=self.gstin,
            gst_state_code=self.gst_state_code,
            composition_scheme=self.composition_scheme,
            filing_frequency=self.filing_frequency.value if self.filing_frequency else None,
            principal_state_code=self.principal_address.state_code,
            pan=self.pan,
        )
        self.gstin = norm_gstin
        self.gst_state_code = effective_state
        self.filing_frequency = OnboardingFilingFrequency(effective_freq)

        if (
            self.business_constitution != BusinessConstitution.sole_proprietorship
            and not self.legal_business_name
        ):
            self.legal_business_name = self.business_display_name

        if not (self.accuracy_confirmed and self.terms_accepted and self.privacy_acknowledged):
            raise ValueError(
                "Confirm accuracy, accept the Terms of Service, and acknowledge "
                "the Privacy Policy before submitting."
            )
        return self

    def pan_masked_value(self) -> str | None:
        return mask_pan(self.pan)


class OnboardingRegistrationOut(BaseModel):
    """Sanitized registration record returned to the authenticated owner (never exposes raw PAN)."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    user_id: UUID
    organization_id: UUID | None = None
    status: OnboardingRegistrationStatus
    lifecycle_state: OnboardingLifecycleState

    owner_full_name: str | None = None
    owner_email: str | None = None
    owner_email_verified: bool = False
    owner_mobile: str | None = None
    owner_designation: str | None = None
    owner_alt_contact: str | None = None

    business_display_name: str | None = None
    legal_business_name: str | None = None
    business_type: str | None = None
    industry_category: str | None = None
    business_constitution: str | None = None
    business_description: str | None = None
    logo_storage_path: str | None = None

    gst_registered: bool | None = None
    gstin: str | None = None
    gst_state_code: str | None = None
    composition_scheme: bool = False
    gst_format_validated_only: bool = True
    pan_provided: bool = False
    pan_masked: str | None = None

    principal_address: dict[str, object] | None = None
    billing_same_as_principal: bool = True
    billing_address: dict[str, object] | None = None

    financial_year: str | None = None
    accounting_basis: str | None = None
    base_currency: str = "INR"
    filing_frequency: str | None = None

    accuracy_confirmed: bool = False
    terms_accepted: bool = False
    privacy_acknowledged: bool = False
    consent_version: str | None = None
    accepted_at: UtcDatetime | None = None

    completed_at: UtcDatetime | None = None
    blocked_reason: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class OnboardingStatusOut(BaseModel):
    """Authoritative backend onboarding state resolved for the authenticated caller."""

    model_config = ConfigDict(extra="forbid")

    lifecycle_state: OnboardingLifecycleState
    user_id: UUID
    verified_email: str | None = None
    email_verified: bool = False
    suggested_full_name: str | None = None
    has_profile: bool
    role: Role | None = None
    is_active: bool = True
    organization_id: UUID | None = None
    client: Client | None = None
    registration: OnboardingRegistrationOut | None = None
    can_register: bool
    recovery_available: bool = False
    redirect_to: str
    message: str


class OnboardingSubmitResponse(BaseModel):
    """Result returned on atomic self-service registration and provisioning."""

    model_config = ConfigDict(extra="forbid")

    lifecycle_state: OnboardingLifecycleState
    registration: OnboardingRegistrationOut
    client: Client
    organization_id: UUID
    auth_me_refresh_required: bool = True
    idempotent_replay: bool = False
    welcome_message: str
    redirect_to: str = "/app"


class OnboardingRecoveryResponse(BaseModel):
    """Result of controlled recovery reconciliation for interrupted provisioning."""

    model_config = ConfigDict(extra="forbid")

    lifecycle_state: OnboardingLifecycleState
    recovered: bool
    client: Client | None = None
    organization_id: UUID | None = None
    registration: OnboardingRegistrationOut | None = None
    message: str


class OnboardingLogoUploadOut(BaseModel):
    """Validated private object key returned after safe image-only logo upload."""

    model_config = ConfigDict(extra="forbid")

    logo_storage_path: str
    content_type: str
    size_bytes: int
