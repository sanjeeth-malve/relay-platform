"""Durable email outbox delivery processor with lease fencing, backoff, and safe shutdown."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend.core.config import Settings, get_settings
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets
from backend.db.email_outbox import (
    StaleEmailOutboxLeaseError,
    claim_next_email_outbox_batch,
    mark_email_outbox_dead_letter,
    mark_email_outbox_retry_scheduled,
    mark_email_outbox_sent,
    mark_email_outbox_uncertain,
    reconcile_expired_email_outbox_leases,
)
from backend.db.invitations import sync_invitation_delivery_status_from_outbox
from backend.db.runtime.tables import utcnow
from backend.integrations.email_provider import (
    EmailDeliveryOutcome,
    EmailMessage,
    EmailProvider,
    EmailProviderConfigError,
    EmailSendResult,
    get_email_provider,
)
from backend.schemas.email import EmailErrorClassification, EmailOutboxClaimedRecord
from backend.schemas.invitation import InvitationDeliveryStatus
from backend.services.email.crypto import EmailEncryptionError, decrypt_email_context
from backend.services.email.templates import (
    TemplateValidationError,
    UnknownTemplateError,
    render_email_template,
)

logger = logging.getLogger(__name__)


class DeliveryBatchOutcome(BaseModel):
    """Structured summary of a single outbox delivery batch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claimed: int = 0
    sent: int = 0
    retried: int = 0
    dead_lettered: int = 0
    uncertain: int = 0
    stale_lease_conflicts: int = 0


def compute_retry_backoff_seconds(
    attempt_count: int,
    *,
    base_seconds: float = 5.0,
    max_seconds: float = 900.0,
    jitter_fn: Callable[[float], float] | None = None,
) -> float:
    """Compute bounded exponential backoff with equal jitter (>= 1s, <= max_seconds)."""
    exponent = max(0, attempt_count - 1)
    ceiling = min(max_seconds, max(1.0, base_seconds) * (2**exponent))
    if jitter_fn is not None:
        raw = float(jitter_fn(ceiling))
    else:
        raw = random.uniform(0.5 * ceiling, ceiling)
    return max(1.0, min(max_seconds, raw))


async def _deliver_single_record(
    session_factory: Callable[[], Any],
    *,
    record: EmailOutboxClaimedRecord,
    worker_id: str,
    settings: Settings,
    provider: EmailProvider | None,
    provider_config_error: str | None,
    retry_base_seconds: float,
    retry_max_seconds: float,
    jitter_fn: Callable[[float], float] | None,
    now_fn: Callable[[], datetime],
    secrets: tuple[str, ...],
) -> str:
    outbox = record.outbox
    fencing_token = record.lease_fencing_token
    ts = now_fn()

    # 1. Decrypt sensitive context if present (bound to outbox + org + correlation AAD)
    sensitive_context: dict[str, Any] | None = None
    if record.encrypted_context is not None:
        try:
            sensitive_context = decrypt_email_context(
                record.encrypted_context,
                outbox_id=outbox.id,
                organization_id=outbox.organization_id,
                correlation_type=outbox.correlation_type,
                correlation_id=outbox.correlation_id,
                settings=settings,
                expected_key_id=record.encryption_key_id,
            )
        except EmailEncryptionError as exc:
            safe_err = redact_secrets(str(exc), secrets)
            async with session_factory() as s, s.begin():
                await mark_email_outbox_dead_letter(
                    s,
                    organization_id=outbox.organization_id,
                    outbox_id=outbox.id,
                    expected_worker_id=worker_id,
                    expected_fencing_token=fencing_token,
                    error_code="DECRYPTION_FAILED",
                    error_classification=EmailErrorClassification.permanent,
                    error_message=safe_err,
                    now=ts,
                )
            logger.error(
                "Email outbox decryption failed; moved to dead_letter "
                "(outbox_id=%s organization_id=%s attempt=%d)",
                outbox.id,
                outbox.organization_id,
                outbox.attempt_count,
            )
            return "dead_lettered"

    # 2. Render template (strict validation + escaping)
    try:
        rendered = render_email_template(
            outbox.template_id,
            outbox.template_vars,
            template_version=outbox.template_version,
            sensitive_context=sensitive_context,
        )
    except (UnknownTemplateError, TemplateValidationError) as exc:
        safe_err = redact_secrets(str(exc), secrets)
        async with session_factory() as s, s.begin():
            await mark_email_outbox_dead_letter(
                s,
                organization_id=outbox.organization_id,
                outbox_id=outbox.id,
                expected_worker_id=worker_id,
                expected_fencing_token=fencing_token,
                error_code="TEMPLATE_RENDER_FAILED",
                error_classification=EmailErrorClassification.permanent,
                error_message=safe_err,
                now=ts,
            )
        logger.error(
            "Email outbox template rendering failed; moved to dead_letter "
            "(outbox_id=%s organization_id=%s attempt=%d)",
            outbox.id,
            outbox.organization_id,
            outbox.attempt_count,
        )
        return "dead_lettered"
    finally:
        sensitive_context = None

    # 3. Check provider availability
    if provider is None:
        delay = compute_retry_backoff_seconds(
            outbox.attempt_count,
            base_seconds=retry_base_seconds,
            max_seconds=retry_max_seconds,
            jitter_fn=jitter_fn,
        )
        async with session_factory() as s, s.begin():
            updated = await mark_email_outbox_retry_scheduled(
                s,
                organization_id=outbox.organization_id,
                outbox_id=outbox.id,
                expected_worker_id=worker_id,
                expected_fencing_token=fencing_token,
                error_code="PROVIDER_NOT_CONFIGURED",
                error_message=provider_config_error or "Email provider is not configured.",
                next_attempt_at=ts + timedelta(seconds=delay),
                now=ts,
            )
        return "dead_lettered" if updated.status.value == "dead_letter" else "retried"

    # 4. Send via EmailProvider abstraction
    message = EmailMessage(
        outbox_id=outbox.id,
        organization_id=outbox.organization_id,
        recipient_email=outbox.recipient_email,
        from_email=settings.EMAIL_FROM_ADDRESS,
        from_name=settings.EMAIL_FROM_NAME,
        subject=rendered.subject,
        text_body=rendered.text_body,
        html_body=rendered.html_body,
        provider_idempotency_key=record.provider_idempotency_key,
    )
    try:
        result = await provider.send(
            message, timeout_seconds=settings.EMAIL_REQUEST_TIMEOUT_SECONDS
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        result = EmailSendResult(
            outcome=EmailDeliveryOutcome.uncertain,
            provider_name=getattr(provider, "provider_name", "unknown"),
            error_code="PROVIDER_UNEXPECTED_EXCEPTION",
            error_message=redact_secrets(
                f"Unexpected provider exception ({exc.__class__.__name__}).", secrets
            ),
        )

    # 5. Persist outcome under lease fencing
    done_ts = now_fn()
    safe_msg = redact_secrets(result.error_message or "", secrets)
    async with session_factory() as s, s.begin():
        if result.outcome == EmailDeliveryOutcome.sent:
            await mark_email_outbox_sent(
                s,
                organization_id=outbox.organization_id,
                outbox_id=outbox.id,
                expected_worker_id=worker_id,
                expected_fencing_token=fencing_token,
                provider_name=result.provider_name,
                provider_message_id=result.provider_message_id,
                now=done_ts,
            )
            if outbox.correlation_type == "invitation" and outbox.correlation_id is not None:
                await sync_invitation_delivery_status_from_outbox(
                    s,
                    organization_id=outbox.organization_id,
                    invitation_id=outbox.correlation_id,
                    outbox_id=outbox.id,
                    delivery_status=InvitationDeliveryStatus.sent,
                    delivery_error=None,
                    sent_at=done_ts,
                    now=done_ts,
                )
            logger.info(
                "Email outbox delivered (outbox_id=%s organization_id=%s attempt=%d provider=%s)",
                outbox.id,
                outbox.organization_id,
                outbox.attempt_count,
                result.provider_name,
            )
            return "sent"

        if result.outcome == EmailDeliveryOutcome.transient_failure:
            delay = compute_retry_backoff_seconds(
                outbox.attempt_count,
                base_seconds=retry_base_seconds,
                max_seconds=retry_max_seconds,
                jitter_fn=jitter_fn,
            )
            updated = await mark_email_outbox_retry_scheduled(
                s,
                organization_id=outbox.organization_id,
                outbox_id=outbox.id,
                expected_worker_id=worker_id,
                expected_fencing_token=fencing_token,
                error_code=result.error_code or "PROVIDER_TRANSIENT_ERROR",
                error_message=safe_msg or "Transient provider failure.",
                next_attempt_at=done_ts + timedelta(seconds=delay),
                provider_name=result.provider_name,
                now=done_ts,
            )
            is_dl = updated.status.value == "dead_letter"
            if (
                is_dl
                and outbox.correlation_type == "invitation"
                and outbox.correlation_id is not None
            ):
                await sync_invitation_delivery_status_from_outbox(
                    s,
                    organization_id=outbox.organization_id,
                    invitation_id=outbox.correlation_id,
                    outbox_id=outbox.id,
                    delivery_status=InvitationDeliveryStatus.failed,
                    delivery_error=safe_msg or "Transient email delivery retries exhausted.",
                    now=done_ts,
                )
            logger.warning(
                "Email outbox transient failure (outbox_id=%s organization_id=%s "
                "attempt=%d status=%s retry_in_s=%.1f)",
                outbox.id,
                outbox.organization_id,
                outbox.attempt_count,
                updated.status.value,
                0.0 if is_dl else delay,
            )
            return "dead_lettered" if is_dl else "retried"

        if result.outcome == EmailDeliveryOutcome.permanent_failure:
            await mark_email_outbox_dead_letter(
                s,
                organization_id=outbox.organization_id,
                outbox_id=outbox.id,
                expected_worker_id=worker_id,
                expected_fencing_token=fencing_token,
                error_code=result.error_code or "PROVIDER_PERMANENT_ERROR",
                error_classification=EmailErrorClassification.permanent,
                error_message=safe_msg or "Permanent provider rejection.",
                provider_name=result.provider_name,
                now=done_ts,
            )
            if outbox.correlation_type == "invitation" and outbox.correlation_id is not None:
                await sync_invitation_delivery_status_from_outbox(
                    s,
                    organization_id=outbox.organization_id,
                    invitation_id=outbox.correlation_id,
                    outbox_id=outbox.id,
                    delivery_status=InvitationDeliveryStatus.failed,
                    delivery_error=safe_msg or "Permanent email provider rejection.",
                    now=done_ts,
                )
            logger.error(
                "Email outbox permanent failure; moved to dead_letter "
                "(outbox_id=%s organization_id=%s attempt=%d error_code=%s)",
                outbox.id,
                outbox.organization_id,
                outbox.attempt_count,
                result.error_code,
            )
            return "dead_lettered"

        # Uncertain outcome: halt auto-retry and retain encrypted_context
        await mark_email_outbox_uncertain(
            s,
            organization_id=outbox.organization_id,
            outbox_id=outbox.id,
            expected_worker_id=worker_id,
            expected_fencing_token=fencing_token,
            error_code=result.error_code or "PROVIDER_OUTCOME_UNCERTAIN",
            error_message=safe_msg or "Uncertain provider outcome.",
            provider_name=result.provider_name,
            provider_message_id=result.provider_message_id,
            now=done_ts,
        )
        if outbox.correlation_type == "invitation" and outbox.correlation_id is not None:
            await sync_invitation_delivery_status_from_outbox(
                s,
                organization_id=outbox.organization_id,
                invitation_id=outbox.correlation_id,
                outbox_id=outbox.id,
                delivery_status=InvitationDeliveryStatus.uncertain,
                delivery_error=safe_msg or "Uncertain provider outcome.",
                now=done_ts,
            )
        logger.warning(
            "Email outbox delivery uncertain; auto-retry halted "
            "(outbox_id=%s organization_id=%s attempt=%d error_code=%s)",
            outbox.id,
            outbox.organization_id,
            outbox.attempt_count,
            result.error_code,
        )
        return "uncertain"


async def process_email_outbox_batch(
    session_factory: Callable[[], Any],
    *,
    worker_id: str,
    settings: Settings | None = None,
    email_provider: EmailProvider | None = None,
    batch_size: int = 10,
    lease_seconds: float = 60.0,
    retry_base_seconds: float = 5.0,
    retry_max_seconds: float = 900.0,
    organization_id: UUID | None = None,
    stop_event: asyncio.Event | None = None,
    jitter_fn: Callable[[float], float] | None = None,
    now_fn: Callable[[], datetime] = utcnow,
    run_maintenance: bool = False,
) -> DeliveryBatchOutcome:
    """Claim and process a bounded batch of due email_outbox entries safely."""
    cfg = settings or get_settings()
    secrets = tuple(collect_redaction_secrets(cfg))
    ts = now_fn()

    if run_maintenance:
        async with session_factory() as ms, ms.begin():
            await reconcile_expired_email_outbox_leases(ms, organization_id=organization_id, now=ts)

    if stop_event is not None and stop_event.is_set():
        return DeliveryBatchOutcome()

    resolved_provider: EmailProvider | None = email_provider
    if resolved_provider is None:
        try:
            resolved_provider = get_email_provider(cfg)
        except EmailProviderConfigError:
            logger.warning(
                "Email provider unavailable or misconfigured; skipping outbox claim "
                "(organization_id=%s)",
                organization_id,
            )
            return DeliveryBatchOutcome()

    async with session_factory() as cs, cs.begin():
        claimed = await claim_next_email_outbox_batch(
            cs,
            worker_id=worker_id,
            batch_size=batch_size,
            lease_seconds=lease_seconds,
            organization_id=organization_id,
            now=ts,
        )

    if not claimed:
        return DeliveryBatchOutcome()

    provider_err: str | None = None

    counts = {
        "sent": 0,
        "retried": 0,
        "dead_lettered": 0,
        "uncertain": 0,
        "stale_lease_conflicts": 0,
    }
    for record in claimed:
        if stop_event is not None and stop_event.is_set():
            break
        if organization_id is not None and record.outbox.organization_id != organization_id:
            raise RuntimeError(
                f"Worker scope violation: outbox {record.outbox.id} org "
                f"{record.outbox.organization_id} != {organization_id}."
            )
        try:
            key = await _deliver_single_record(
                session_factory,
                record=record,
                worker_id=worker_id,
                settings=cfg,
                provider=resolved_provider,
                provider_config_error=provider_err,
                retry_base_seconds=retry_base_seconds,
                retry_max_seconds=retry_max_seconds,
                jitter_fn=jitter_fn,
                now_fn=now_fn,
                secrets=secrets,
            )
            counts[key] += 1
        except StaleEmailOutboxLeaseError:
            counts["stale_lease_conflicts"] += 1
            logger.warning(
                "Email outbox stale lease conflict (outbox_id=%s organization_id=%s worker_id=%s)",
                record.outbox.id,
                record.outbox.organization_id,
                worker_id,
            )

    return DeliveryBatchOutcome(claimed=len(claimed), **counts)
