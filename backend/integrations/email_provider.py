"""Provider-independent transactional email interface, mock double, and Resend adapter."""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field

from backend.core.config import Settings
from backend.core.errors import ServiceUnavailableError
from backend.core.logging import redact_secrets

logger = logging.getLogger(__name__)


class EmailProviderConfigError(ServiceUnavailableError):
    """Raised when no valid email provider is configured for the active runtime mode."""

    code = "EMAIL_PROVIDER_NOT_CONFIGURED"


class EmailDeliveryOutcome(StrEnum):
    """Canonical provider delivery classification (never claims exactly-once)."""

    sent = "sent"
    transient_failure = "transient_failure"
    permanent_failure = "permanent_failure"
    uncertain = "uncertain"


class EmailMessage(BaseModel):
    """Provider-agnostic transactional email payload."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outbox_id: UUID
    organization_id: UUID
    recipient_email: str = Field(min_length=5, max_length=254)
    from_email: str = Field(min_length=5, max_length=254)
    from_name: str = Field(min_length=1, max_length=120)
    subject: str = Field(min_length=1, max_length=500)
    text_body: str = Field(min_length=1)
    html_body: str = Field(min_length=1)
    provider_idempotency_key: str = Field(min_length=1, max_length=256)
    metadata: dict[str, str] = Field(default_factory=dict)


class EmailSendResult(BaseModel):
    """Structured outcome returned by any EmailProvider implementation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EmailDeliveryOutcome
    provider_name: str = Field(min_length=1, max_length=64)
    provider_message_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    http_status: int | None = None


class EmailProvider(Protocol):
    """Provider-independent transactional email delivery contract."""

    provider_name: str

    async def send(
        self,
        message: EmailMessage,
        *,
        timeout_seconds: float = 10.0,
    ) -> EmailSendResult: ...


class MockEmailProvider:
    """Deterministic in-memory provider double for tests and local dev (zero network)."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        default_outcome: EmailDeliveryOutcome = EmailDeliveryOutcome.sent,
        scripted_outcomes: dict[str, EmailDeliveryOutcome] | None = None,
    ) -> None:
        self._default_outcome = default_outcome
        self._scripted_outcomes = dict(scripted_outcomes or {})
        self.sent_messages: list[EmailMessage] = []
        self._idempotency_cache: dict[str, EmailSendResult] = {}

    async def send(
        self,
        message: EmailMessage,
        *,
        timeout_seconds: float = 10.0,
    ) -> EmailSendResult:
        _ = timeout_seconds
        self.sent_messages.append(message)
        if message.provider_idempotency_key in self._idempotency_cache:
            return self._idempotency_cache[message.provider_idempotency_key]

        outcome = self._scripted_outcomes.get(message.recipient_email, self._default_outcome)
        if outcome == EmailDeliveryOutcome.sent:
            res = EmailSendResult(
                outcome=EmailDeliveryOutcome.sent,
                provider_name=self.provider_name,
                provider_message_id=f"mock_{uuid4().hex[:16]}",
                http_status=200,
            )
            self._idempotency_cache[message.provider_idempotency_key] = res
            return res
        if outcome == EmailDeliveryOutcome.transient_failure:
            return EmailSendResult(
                outcome=EmailDeliveryOutcome.transient_failure,
                provider_name=self.provider_name,
                error_code="MOCK_TRANSIENT_503",
                error_message="Mock transient provider failure.",
                http_status=503,
            )
        if outcome == EmailDeliveryOutcome.permanent_failure:
            return EmailSendResult(
                outcome=EmailDeliveryOutcome.permanent_failure,
                provider_name=self.provider_name,
                error_code="MOCK_PERMANENT_422",
                error_message="Mock permanent provider rejection.",
                http_status=422,
            )
        return EmailSendResult(
            outcome=EmailDeliveryOutcome.uncertain,
            provider_name=self.provider_name,
            error_code="MOCK_UNCERTAIN_TIMEOUT",
            error_message="Mock uncertain provider timeout.",
            http_status=None,
        )


class ResendEmailProvider:
    """Resend HTTP API adapter with 24h Idempotency-Key support and explicit timeout handling.

    Note: Resend retains Idempotency-Key values for 24 hours and requires identical payloads;
    RELAY therefore treats delivery as durable at-least-once with 24h duplicate mitigation,
    not exactly-once.
    """

    provider_name = "resend"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.resend.com",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise EmailProviderConfigError("RESEND_API_KEY cannot be blank.")
        self._api_key = cleaned_key
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    def _redact(self, text: str) -> str:
        return redact_secrets(text, (self._api_key,))

    @staticmethod
    def build_request_payload(message: EmailMessage) -> dict[str, Any]:
        """Construct canonical Resend JSON payload (identical across retries)."""
        from_header = f"{message.from_name} <{message.from_email}>"
        return {
            "from": from_header,
            "to": [message.recipient_email],
            "subject": message.subject,
            "html": message.html_body,
            "text": message.text_body,
        }

    async def send(
        self,
        message: EmailMessage,
        *,
        timeout_seconds: float = 10.0,
    ) -> EmailSendResult:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Idempotency-Key": message.provider_idempotency_key,
        }
        payload = self.build_request_payload(message)

        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.post("/emails", json=payload, headers=headers)
        except (
            httpx.ConnectError,
            httpx.ProxyError,
            httpx.UnsupportedProtocol,
            httpx.LocalProtocolError,
        ) as exc:
            logger.warning(
                "Resend pre-dispatch failure (outbox_id=%s err=%s)",
                message.outbox_id,
                exc.__class__.__name__,
            )
            return EmailSendResult(
                outcome=EmailDeliveryOutcome.transient_failure,
                provider_name=self.provider_name,
                error_code="PROVIDER_NETWORK_ERROR",
                error_message=self._redact(
                    f"Pre-dispatch provider network error ({exc.__class__.__name__})."
                ),
            )
        except (
            httpx.TimeoutException,
            httpx.WriteError,
            httpx.CloseError,
            httpx.DecodingError,
            httpx.ReadError,
            httpx.RemoteProtocolError,
            httpx.RequestError,
        ) as exc:
            logger.warning(
                "Resend request outcome uncertain (outbox_id=%s err=%s)",
                message.outbox_id,
                exc.__class__.__name__,
            )
            return EmailSendResult(
                outcome=EmailDeliveryOutcome.uncertain,
                provider_name=self.provider_name,
                error_code="PROVIDER_TIMEOUT_UNCERTAIN",
                error_message=self._redact(
                    f"Uncertain provider outcome ({exc.__class__.__name__}); "
                    "verify or retry within 24h idempotency window."
                ),
            )

        status = response.status_code
        if status in (200, 201):
            try:
                body = response.json()
                msg_id = body.get("id") if isinstance(body, dict) else None
            except ValueError:
                msg_id = None
            if isinstance(msg_id, str) and msg_id.strip():
                return EmailSendResult(
                    outcome=EmailDeliveryOutcome.sent,
                    provider_name=self.provider_name,
                    provider_message_id=msg_id.strip(),
                    http_status=status,
                )
            return EmailSendResult(
                outcome=EmailDeliveryOutcome.uncertain,
                provider_name=self.provider_name,
                error_code="PROVIDER_AMBIGUOUS_2XX",
                error_message="Provider returned 2xx without a valid message id.",
                http_status=status,
            )

        if status == 504:
            return EmailSendResult(
                outcome=EmailDeliveryOutcome.uncertain,
                provider_name=self.provider_name,
                error_code="PROVIDER_GATEWAY_TIMEOUT",
                error_message="Provider returned HTTP 504 Gateway Timeout (outcome uncertain).",
                http_status=status,
            )

        if status == 429 or 500 <= status < 600:
            return EmailSendResult(
                outcome=EmailDeliveryOutcome.transient_failure,
                provider_name=self.provider_name,
                error_code=f"PROVIDER_HTTP_{status}",
                error_message=f"Transient provider HTTP {status}.",
                http_status=status,
            )

        return EmailSendResult(
            outcome=EmailDeliveryOutcome.permanent_failure,
            provider_name=self.provider_name,
            error_code=f"PROVIDER_HTTP_{status}",
            error_message=f"Permanent provider rejection (HTTP {status}).",
            http_status=status,
        )


def get_email_provider(settings: Settings) -> EmailProvider:
    """Resolve configured EmailProvider; fail closed in prod when unconfigured or mock."""
    provider = settings.EMAIL_PROVIDER
    if provider == "mock":
        if settings.AUTH_MODE == "prod":
            raise EmailProviderConfigError("MockEmailProvider is forbidden when AUTH_MODE=prod.")
        return MockEmailProvider()
    if provider == "resend":
        if (
            settings.RESEND_API_KEY is None
            or not settings.RESEND_API_KEY.get_secret_value().strip()
        ):
            raise EmailProviderConfigError("RESEND_API_KEY is required when EMAIL_PROVIDER=resend.")
        return ResendEmailProvider(
            api_key=settings.RESEND_API_KEY.get_secret_value(),
            base_url=settings.RESEND_BASE_URL,
        )
    raise EmailProviderConfigError("Email provider is disabled or not configured.")
