"""Authorized Indian GST filing provider interface and fail-closed boundary.

Supports:
- Protocol-based external GSP / IRP integration boundary (`GSTFilingProvider`).
- `DeterministicMockGSTFilingProvider` (`is_live_statutory_filing = False`) for
  offline development, simulation (`simulated_actions`), and deterministic tests.
- Fail-closed live provider resolution (`UnconfiguredGSTProviderError` -> HTTP 503)
  whenever live statutory filing is requested without verified GSP credentials.

No GSTN portal scraping or credential fabrication is ever performed.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.core.errors import ServiceUnavailableError
from backend.schemas.tax import GstReturnType

MockProviderScenario = Literal[
    "success",
    "validation_error",
    "timeout_uncertain",
    "delayed_ack",
    "provider_rejected",
]


class UnconfiguredGSTProviderError(ServiceUnavailableError):
    """Raised fail-closed when live GSTN/GSP filing is requested without credentials."""

    code = "GST_PROVIDER_UNCONFIGURED"


def resolve_trusted_live_provenance(
    provider: Any,
    reported_live: Any = None,
) -> bool:
    """Resolve statutory live filing provenance fail-closed from trusted provider config.

    Never infers live status from `provider_name` strings; missing, malformed, sandbox,
    or mock provenance ALWAYS resolves strictly to `False`.
    """
    if isinstance(provider, DeterministicMockGSTFilingProvider):
        return False
    if getattr(provider, "is_sandbox", False) is True:
        return False
    provider_flag = getattr(provider, "is_live_statutory_filing", None)
    if type(provider_flag) is not bool or not provider_flag:
        return False
    return not (
        reported_live is not None and (type(reported_live) is not bool or not reported_live)
    )


class GSTProviderAuthResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authenticated: bool
    provider_name: str
    is_live_statutory_filing: bool
    session_token_ref: str
    expires_at: datetime | None = None


class GSTProviderValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    provider_name: str
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class GSTProviderSubmissionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_name: str
    is_live_statutory_filing: bool
    status: Literal["submitted", "uncertain", "failed", "acknowledged"]
    provider_reference_id: str | None = None
    acknowledgement_number: str | None = None
    acknowledged_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    raw_response: dict[str, Any] = Field(default_factory=dict)


class GSTProviderStatusResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_name: str
    is_live_statutory_filing: bool
    status: Literal["pending", "submitted", "uncertain", "failed", "acknowledged"]
    provider_reference_id: str
    acknowledgement_number: str | None = None
    acknowledged_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    raw_response: dict[str, Any] = Field(default_factory=dict)


class GSTProviderAcknowledgementResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_name: str
    is_live_statutory_filing: bool
    provider_reference_id: str
    acknowledgement_number: str
    acknowledged_at: datetime
    return_type: GstReturnType
    period: str
    gstin: str
    raw_response: dict[str, Any] = Field(default_factory=dict)


@runtime_checkable
class GSTFilingProvider(Protocol):
    """Provider abstraction for authorized GST return validation and submission."""

    provider_name: str
    is_live_statutory_filing: bool

    async def authenticate(
        self,
        *,
        organization_id: UUID,
        gstin: str,
    ) -> GSTProviderAuthResult: ...

    async def validate_return(
        self,
        *,
        gstin: str,
        return_type: GstReturnType,
        period: str,
        payload: dict[str, Any],
    ) -> GSTProviderValidationResult: ...

    async def submit_return(
        self,
        *,
        gstin: str,
        return_type: GstReturnType,
        period: str,
        payload: dict[str, Any],
        payload_hash: str,
        idempotency_key: str,
    ) -> GSTProviderSubmissionResult: ...

    async def get_filing_status(
        self,
        *,
        gstin: str,
        return_type: GstReturnType,
        period: str,
        provider_reference_id: str | None,
        idempotency_key: str,
    ) -> GSTProviderStatusResult: ...

    async def get_acknowledgement(
        self,
        *,
        gstin: str,
        return_type: GstReturnType,
        period: str,
        provider_reference_id: str,
    ) -> GSTProviderAcknowledgementResult: ...


class DeterministicMockGSTFilingProvider:
    """Explicit sandbox/mock GST filing provider (`is_live_statutory_filing=False`).

    Produces repeatable deterministic reference IDs, acknowledgement numbers, and
    configurable test scenarios (`success`, `validation_error`, `timeout_uncertain`,
    `delayed_ack`, `provider_rejected`) without calling any external service.
    """

    provider_name = "deterministic_mock_gsp"
    is_live_statutory_filing = False

    def __init__(
        self,
        *,
        scenario: MockProviderScenario = "success",
        resolve_uncertain_to: Literal["acknowledged", "failed", "uncertain"] = "acknowledged",
        provider_store: dict[str, Any] | None = None,
        on_submit_received: Callable[[str, str], None] | None = None,
    ) -> None:
        self.scenario: MockProviderScenario = scenario
        self.resolve_uncertain_to = resolve_uncertain_to
        self._store = provider_store if provider_store is not None else {}
        self._submissions_by_idem: dict[str, GSTProviderSubmissionResult] = self._store.setdefault(
            "submissions_by_idem", {}
        )
        self._records_by_ref: dict[str, dict[str, Any]] = self._store.setdefault(
            "records_by_ref", {}
        )
        self._records_by_idem: dict[str, dict[str, Any]] = self._store.setdefault(
            "records_by_idem", {}
        )
        self._on_submit_received = on_submit_received

    @staticmethod
    def _derive_ref(gstin: str, return_type: GstReturnType, period: str, idem: str) -> str:
        digest = (
            hashlib.sha256(f"{gstin}:{return_type.value}:{period}:{idem}".encode())
            .hexdigest()[:12]
            .upper()
        )
        return f"MOCK-REF-{digest}"

    @staticmethod
    def _derive_arn(gstin: str, return_type: GstReturnType, period: str, ref: str) -> str:
        digest = (
            hashlib.sha256(f"ARN:{gstin}:{return_type.value}:{period}:{ref}".encode())
            .hexdigest()[:15]
            .upper()
        )
        return f"MOCK-ARN-{digest}"

    async def authenticate(
        self,
        *,
        organization_id: UUID,
        gstin: str,
    ) -> GSTProviderAuthResult:
        token_hash = hashlib.sha256(f"{organization_id}:{gstin}".encode()).hexdigest()[:16]
        return GSTProviderAuthResult(
            authenticated=True,
            provider_name=self.provider_name,
            is_live_statutory_filing=False,
            session_token_ref=f"mock-sess-{token_hash}",
            expires_at=datetime.now(UTC),
        )

    async def validate_return(
        self,
        *,
        gstin: str,
        return_type: GstReturnType,
        period: str,
        payload: dict[str, Any],
    ) -> GSTProviderValidationResult:
        del payload
        if self.scenario == "validation_error":
            return GSTProviderValidationResult(
                valid=False,
                provider_name=self.provider_name,
                errors=[
                    f"Mock GSP schema check failed for {return_type.value.upper()} "
                    f"({gstin} / {period})."
                ],
                warnings=[],
            )
        return GSTProviderValidationResult(
            valid=True,
            provider_name=self.provider_name,
            errors=[],
            warnings=["Mock/sandbox validation only — not a live GSTN portal submission."],
        )

    async def submit_return(
        self,
        *,
        gstin: str,
        return_type: GstReturnType,
        period: str,
        payload: dict[str, Any],
        payload_hash: str,
        idempotency_key: str,
    ) -> GSTProviderSubmissionResult:
        del payload
        existing = self._submissions_by_idem.get(idempotency_key)
        if existing is not None:
            return existing

        ref = self._derive_ref(gstin, return_type, period, idempotency_key)
        arn = self._derive_arn(gstin, return_type, period, ref)
        now = datetime.now(UTC)

        if self.scenario == "validation_error":
            result = GSTProviderSubmissionResult(
                provider_name=self.provider_name,
                is_live_statutory_filing=False,
                status="failed",
                provider_reference_id=ref,
                error_code="MOCK_GSP_VALIDATION_ERROR",
                error_message="Provider schema validation failed during mock filing.",
                raw_response={
                    "mode": "mock",
                    "scenario": self.scenario,
                    "payload_hash": payload_hash,
                },
            )
        elif self.scenario == "provider_rejected":
            result = GSTProviderSubmissionResult(
                provider_name=self.provider_name,
                is_live_statutory_filing=False,
                status="failed",
                provider_reference_id=ref,
                error_code="MOCK_GSP_REJECTED",
                error_message="Mock GSP rejected return submission for period mismatch.",
                raw_response={
                    "mode": "mock",
                    "scenario": self.scenario,
                    "payload_hash": payload_hash,
                },
            )
        elif self.scenario == "timeout_uncertain":
            result = GSTProviderSubmissionResult(
                provider_name=self.provider_name,
                is_live_statutory_filing=False,
                status="uncertain",
                provider_reference_id=ref,
                error_code="MOCK_PROVIDER_TIMEOUT",
                error_message=(
                    "Mock GSP request timed out after dispatch; status is uncertain until polled."
                ),
                raw_response={
                    "mode": "mock",
                    "scenario": self.scenario,
                    "payload_hash": payload_hash,
                },
            )
            self._records_by_ref[ref] = {
                "gstin": gstin,
                "return_type": return_type,
                "period": period,
                "ref": ref,
                "arn": arn,
                "scenario": self.scenario,
                "status": "uncertain",
            }
            self._records_by_idem[idempotency_key] = self._records_by_ref[ref]
        elif self.scenario == "delayed_ack":
            result = GSTProviderSubmissionResult(
                provider_name=self.provider_name,
                is_live_statutory_filing=False,
                status="submitted",
                provider_reference_id=ref,
                raw_response={
                    "mode": "mock",
                    "scenario": self.scenario,
                    "payload_hash": payload_hash,
                },
            )
            self._records_by_ref[ref] = {
                "gstin": gstin,
                "return_type": return_type,
                "period": period,
                "ref": ref,
                "arn": arn,
                "scenario": self.scenario,
                "status": "submitted",
            }
            self._records_by_idem[idempotency_key] = self._records_by_ref[ref]
        else:
            result = GSTProviderSubmissionResult(
                provider_name=self.provider_name,
                is_live_statutory_filing=False,
                status="acknowledged",
                provider_reference_id=ref,
                acknowledgement_number=arn,
                acknowledged_at=now,
                raw_response={
                    "mode": "mock",
                    "scenario": "success",
                    "is_live_statutory_filing": False,
                    "arn": arn,
                    "payload_hash": payload_hash,
                },
            )
            self._records_by_ref[ref] = {
                "gstin": gstin,
                "return_type": return_type,
                "period": period,
                "ref": ref,
                "arn": arn,
                "acknowledged_at": now,
                "scenario": self.scenario,
                "status": "acknowledged",
            }
            self._records_by_idem[idempotency_key] = self._records_by_ref[ref]

        self._submissions_by_idem[idempotency_key] = result
        if self._on_submit_received is not None:
            self._on_submit_received(idempotency_key, ref)
        return result

    async def get_filing_status(
        self,
        *,
        gstin: str,
        return_type: GstReturnType,
        period: str,
        provider_reference_id: str | None,
        idempotency_key: str,
    ) -> GSTProviderStatusResult:
        rec = (
            self._records_by_ref.get(provider_reference_id) if provider_reference_id else None
        ) or self._records_by_idem.get(idempotency_key)
        resolved_ref = (
            (rec["ref"] if rec is not None and "ref" in rec else None)
            or provider_reference_id
            or ""
        )
        # Never fabricate an acknowledgement when no reference ID was recorded and no
        # idempotent submission record exists upstream (crash/manual-reconcile boundary).
        if rec is None and not provider_reference_id:
            return GSTProviderStatusResult(
                provider_name=self.provider_name,
                is_live_statutory_filing=False,
                status="uncertain",
                provider_reference_id="",
                error_code="MOCK_PROVIDER_RECORD_NOT_FOUND",
                error_message=(
                    "No upstream mock submission record found for idempotency_key; "
                    "status cannot be confirmed automatically."
                ),
                raw_response={"mode": "mock", "idempotency_key": idempotency_key, "found": False},
            )

        arn = (
            rec["arn"]
            if rec is not None
            else self._derive_arn(gstin, return_type, period, resolved_ref)
        )
        now = datetime.now(UTC)

        if self.scenario == "timeout_uncertain":
            if self.resolve_uncertain_to == "uncertain":
                return GSTProviderStatusResult(
                    provider_name=self.provider_name,
                    is_live_statutory_filing=False,
                    status="uncertain",
                    provider_reference_id=resolved_ref,
                    error_code="MOCK_PROVIDER_STILL_UNCERTAIN",
                    error_message="Mock GSP status still pending upstream confirmation.",
                    raw_response={"mode": "mock", "scenario": self.scenario},
                )
            if self.resolve_uncertain_to == "failed":
                return GSTProviderStatusResult(
                    provider_name=self.provider_name,
                    is_live_statutory_filing=False,
                    status="failed",
                    provider_reference_id=resolved_ref,
                    error_code="MOCK_PROVIDER_FAILED_AFTER_TIMEOUT",
                    error_message="Mock GSP confirmed the timed-out submission failed.",
                    raw_response={"mode": "mock", "scenario": self.scenario},
                )

        if self.scenario in ("provider_rejected", "validation_error"):
            return GSTProviderStatusResult(
                provider_name=self.provider_name,
                is_live_statutory_filing=False,
                status="failed",
                provider_reference_id=resolved_ref,
                error_code="MOCK_GSP_REJECTED",
                error_message="Mock GSP submission failed.",
                raw_response={"mode": "mock", "scenario": self.scenario},
            )

        return GSTProviderStatusResult(
            provider_name=self.provider_name,
            is_live_statutory_filing=False,
            status="acknowledged",
            provider_reference_id=resolved_ref,
            acknowledgement_number=arn,
            acknowledged_at=now,
            raw_response={
                "mode": "mock",
                "is_live_statutory_filing": False,
                "arn": arn,
                "scenario": self.scenario,
            },
        )

    async def get_acknowledgement(
        self,
        *,
        gstin: str,
        return_type: GstReturnType,
        period: str,
        provider_reference_id: str,
    ) -> GSTProviderAcknowledgementResult:
        arn = self._derive_arn(gstin, return_type, period, provider_reference_id)
        now = datetime.now(UTC)
        return GSTProviderAcknowledgementResult(
            provider_name=self.provider_name,
            is_live_statutory_filing=False,
            provider_reference_id=provider_reference_id,
            acknowledgement_number=arn,
            acknowledged_at=now,
            return_type=return_type,
            period=period,
            gstin=gstin,
            raw_response={
                "mode": "mock",
                "is_live_statutory_filing": False,
                "acknowledgement_number": arn,
            },
        )


def get_gst_filing_provider(
    *,
    mode: str | None = None,
    mock_scenario: MockProviderScenario = "success",
) -> GSTFilingProvider:
    """Resolve the active GST filing provider fail-closed.

    Live mode requires verified GSP credentials (`GST_GSP_CLIENT_ID`,
    `GST_GSP_CLIENT_SECRET`, `GST_GSP_BASE_URL`) and raises
    `UnconfiguredGSTProviderError` (HTTP 503) if any are missing.
    """
    resolved_mode = (mode or os.environ.get("GST_FILING_MODE") or "mock").strip().lower()
    if resolved_mode == "live":
        missing = [
            key
            for key in ("GST_GSP_CLIENT_ID", "GST_GSP_CLIENT_SECRET", "GST_GSP_BASE_URL")
            if not os.environ.get(key, "").strip()
        ]
        if missing:
            raise UnconfiguredGSTProviderError(
                "Live GSTN/GSP filing provider is not configured in this environment "
                f"(missing {', '.join(missing)}). Statutory GST portal filing is disabled; "
                "use export JSON or sandbox mock mode only.",
                details={"missing_env_vars": missing},
            )
        raise UnconfiguredGSTProviderError(
            "No live GSP transport adapter is enabled in this build; live statutory "
            "filing remains fail-closed pending authorized GSP API activation."
        )
    if resolved_mode in ("mock", "sandbox", ""):
        return DeterministicMockGSTFilingProvider(scenario=mock_scenario)
    raise UnconfiguredGSTProviderError(
        f"Unsupported GST_FILING_MODE '{resolved_mode}'; expected 'mock' or 'live'."
    )
