"""Unit tests for Phase 4 Task 4.3: AEAD encryption, templates, and email providers."""

from __future__ import annotations

import base64
import json
import logging
import os
from uuid import uuid4

import httpx
import pytest

from backend.core.config import Settings
from backend.core.logging import redact_secrets
from backend.integrations.email_provider import (
    EmailDeliveryOutcome,
    EmailMessage,
    EmailProviderConfigError,
    MockEmailProvider,
    ResendEmailProvider,
    get_email_provider,
)
from backend.services.email.crypto import (
    EmailEncryptionError,
    decrypt_email_context,
    encrypt_email_context,
    reencrypt_email_context,
)
from backend.services.email.templates import (
    TemplateValidationError,
    UnknownTemplateError,
    render_email_template,
)


def _b64_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _crypto_settings(
    *,
    active_key_id: str = "k1",
    keys: dict[str, str] | None = None,
) -> Settings:
    key_map = keys if keys is not None else {active_key_id: _b64_key()}
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        EMAIL_PAYLOAD_ENCRYPTION_KEY_ID=active_key_id,
        EMAIL_PAYLOAD_ENCRYPTION_KEYS=json.dumps(key_map),
        _env_file=None,
    )


def test_aes_gcm_roundtrip_aad_binding_and_tamper_rejection() -> None:
    s = _crypto_settings()
    outbox_id = uuid4()
    org_id = uuid4()
    inv_id = uuid4()
    secret_url = "https://app.relay.local/invitations/accept?token=raw_secret_123"

    envelope, key_id = encrypt_email_context(
        {"invitation_url": secret_url},
        outbox_id=outbox_id,
        organization_id=org_id,
        correlation_type="invitation",
        correlation_id=inv_id,
        settings=s,
    )
    assert key_id == "k1"
    assert envelope.startswith("v1:k1:")
    assert secret_url not in envelope

    decrypted = decrypt_email_context(
        envelope,
        outbox_id=outbox_id,
        organization_id=org_id,
        correlation_type="invitation",
        correlation_id=inv_id,
        settings=s,
        expected_key_id="k1",
    )
    assert decrypted == {"invitation_url": secret_url}

    # Cross-organization AAD mismatch -> rejected
    with pytest.raises(EmailEncryptionError, match="authentication failed"):
        decrypt_email_context(
            envelope,
            outbox_id=outbox_id,
            organization_id=uuid4(),
            correlation_type="invitation",
            correlation_id=inv_id,
            settings=s,
        )

    # Cross-outbox AAD mismatch -> rejected
    with pytest.raises(EmailEncryptionError, match="authentication failed"):
        decrypt_email_context(
            envelope,
            outbox_id=uuid4(),
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=inv_id,
            settings=s,
        )

    # Cross-correlation AAD mismatch -> rejected
    with pytest.raises(EmailEncryptionError, match="authentication failed"):
        decrypt_email_context(
            envelope,
            outbox_id=outbox_id,
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=uuid4(),
            settings=s,
        )


def test_encryption_fails_closed_when_keys_missing_or_malformed() -> None:
    outbox_id = uuid4()
    org_id = uuid4()

    # Missing keys (no in-memory fallback even in dev)
    with pytest.raises(EmailEncryptionError):
        encrypt_email_context(
            {"invitation_url": "https://app.relay.local/x"},
            outbox_id=outbox_id,
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=uuid4(),
            settings=Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None),
        )

    # Wrong key length (16 bytes instead of 32)
    short_key = base64.b64encode(b"too-short-16byte").decode("ascii")
    with pytest.raises(EmailEncryptionError, match="32 bytes"):
        encrypt_email_context(
            {"invitation_url": "https://app.relay.local/x"},
            outbox_id=outbox_id,
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=uuid4(),
            settings=_crypto_settings(active_key_id="k1", keys={"k1": short_key}),
        )

    # Active key ID not in keyring
    with pytest.raises(EmailEncryptionError, match="not present"):
        encrypt_email_context(
            {"invitation_url": "https://app.relay.local/x"},
            outbox_id=outbox_id,
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=uuid4(),
            settings=_crypto_settings(active_key_id="k2", keys={"k1": _b64_key()}),
        )


def test_key_rotation_and_retirement_safety() -> None:
    k1 = _b64_key()
    k2 = _b64_key()
    outbox_id = uuid4()
    org_id = uuid4()
    inv_id = uuid4()

    s_v1 = _crypto_settings(active_key_id="k1", keys={"k1": k1})
    env_v1, _ = encrypt_email_context(
        {"invitation_url": "https://app.relay.local/inv/1"},
        outbox_id=outbox_id,
        organization_id=org_id,
        correlation_type="invitation",
        correlation_id=inv_id,
        settings=s_v1,
    )

    # Rotate active key to k2 while retaining k1 in keyring
    s_v2 = _crypto_settings(active_key_id="k2", keys={"k1": k1, "k2": k2})
    assert decrypt_email_context(
        env_v1,
        outbox_id=outbox_id,
        organization_id=org_id,
        correlation_type="invitation",
        correlation_id=inv_id,
        settings=s_v2,
    ) == {"invitation_url": "https://app.relay.local/inv/1"}

    env_v2, new_kid = reencrypt_email_context(
        env_v1,
        outbox_id=outbox_id,
        organization_id=org_id,
        correlation_type="invitation",
        correlation_id=inv_id,
        settings=s_v2,
    )
    assert new_kid == "k2"
    assert env_v2.startswith("v1:k2:")

    # Retire k1: k1 envelope fails closed, k2 envelope succeeds
    s_retired = _crypto_settings(active_key_id="k2", keys={"k2": k2})
    with pytest.raises(EmailEncryptionError, match="not available"):
        decrypt_email_context(
            env_v1,
            outbox_id=outbox_id,
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=inv_id,
            settings=s_retired,
        )
    assert decrypt_email_context(
        env_v2,
        outbox_id=outbox_id,
        organization_id=org_id,
        correlation_type="invitation",
        correlation_id=inv_id,
        settings=s_retired,
    ) == {"invitation_url": "https://app.relay.local/inv/1"}


def test_templates_render_escape_and_validate() -> None:
    rendered = render_email_template(
        "reviewer_invitation",
        {
            "organization_name": 'Acme <script>alert("xss")</script> Pvt Ltd',
            "inviter_display_name": "Priya\r\nBcc: evil@attacker.test",
            "invited_role": "reviewer",
            "expires_at_iso": "2026-12-09T00:00:00Z",
        },
        sensitive_context={"invitation_url": "https://app.relay.local/invitations/accept?token=t1"},
    )
    assert "\r" not in rendered.subject and "\n" not in rendered.subject
    assert "<script>" not in rendered.html_body
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in rendered.html_body
    assert "https://app.relay.local/invitations/accept?token=t1" in rendered.text_body
    assert "https://app.relay.local/invitations/accept?token=t1" in rendered.html_body

    # Unknown template
    with pytest.raises(UnknownTemplateError):
        render_email_template("nonexistent_template", {})

    # Missing required variable
    with pytest.raises(TemplateValidationError):
        render_email_template("onboarding_welcome", {"organization_name": "Acme"})

    # Unexpected variable
    with pytest.raises(TemplateValidationError):
        render_email_template(
            "onboarding_welcome",
            {"organization_name": "Acme", "recipient_name": "A", "extra_field": "bad"},
        )

    # Secret variable in ordinary template_vars
    with pytest.raises(TemplateValidationError, match="forbidden"):
        render_email_template(
            "reviewer_invitation",
            {
                "organization_name": "Acme",
                "inviter_display_name": "Priya",
                "expires_at_iso": "2026-12-09T00:00:00Z",
                "invitation_url": "https://app.relay.local/bad",
            },
            sensitive_context={"invitation_url": "https://app.relay.local/good"},
        )

    # Missing sensitive_context for reviewer_invitation
    with pytest.raises(TemplateValidationError, match="sensitive_context"):
        render_email_template(
            "reviewer_invitation",
            {
                "organization_name": "Acme",
                "inviter_display_name": "Priya",
                "expires_at_iso": "2026-12-09T00:00:00Z",
            },
        )


def _sample_message(*, recipient: str = "rev@example.com") -> EmailMessage:
    return EmailMessage(
        outbox_id=uuid4(),
        organization_id=uuid4(),
        recipient_email=recipient,
        from_email="noreply@relay.local",
        from_name="RELAY",
        subject="Test Subject",
        text_body="Hello plain",
        html_body="<p>Hello html</p>",
        provider_idempotency_key=f"relay:test-{uuid4().hex[:8]}",
    )


async def test_mock_email_provider_outcomes() -> None:
    provider = MockEmailProvider(
        scripted_outcomes={
            "ok@example.com": EmailDeliveryOutcome.sent,
            "temp@example.com": EmailDeliveryOutcome.transient_failure,
            "perm@example.com": EmailDeliveryOutcome.permanent_failure,
            "unc@example.com": EmailDeliveryOutcome.uncertain,
        }
    )
    r_ok = await provider.send(_sample_message(recipient="ok@example.com"))
    assert r_ok.outcome == EmailDeliveryOutcome.sent
    assert r_ok.provider_message_id is not None

    r_temp = await provider.send(_sample_message(recipient="temp@example.com"))
    assert r_temp.outcome == EmailDeliveryOutcome.transient_failure

    r_perm = await provider.send(_sample_message(recipient="perm@example.com"))
    assert r_perm.outcome == EmailDeliveryOutcome.permanent_failure

    r_unc = await provider.send(_sample_message(recipient="unc@example.com"))
    assert r_unc.outcome == EmailDeliveryOutcome.uncertain


async def test_resend_provider_headers_classification_and_secret_redaction(
    caplog: pytest.LogCaptureFixture,
) -> None:
    captured_requests: list[tuple[dict[str, str], bytes]] = []
    api_key = "re_test_super_secret_key_999"

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append((dict(request.headers), request.content))
        return httpx.Response(200, json={"id": "re_msg_123"})

    msg = _sample_message()
    resend_ok = ResendEmailProvider(api_key=api_key, transport=httpx.MockTransport(_ok_handler))
    res_ok = await resend_ok.send(msg)
    assert res_ok.outcome == EmailDeliveryOutcome.sent
    assert res_ok.provider_message_id == "re_msg_123"
    assert len(captured_requests) == 1
    assert captured_requests[0][0]["idempotency-key"] == msg.provider_idempotency_key
    assert captured_requests[0][0]["authorization"] == f"Bearer {api_key}"

    # Retry preserves identical payload & idempotency key
    await resend_ok.send(msg)
    assert captured_requests[0][1] == captured_requests[1][1]
    assert captured_requests[0][0]["idempotency-key"] == captured_requests[1][0]["idempotency-key"]

    # Timeout -> uncertain (never sent, never transient_failure)
    def _timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out reading response")

    with caplog.at_level(logging.WARNING):
        resend_to = ResendEmailProvider(
            api_key=api_key, transport=httpx.MockTransport(_timeout_handler)
        )
        res_to = await resend_to.send(msg)
    assert res_to.outcome == EmailDeliveryOutcome.uncertain
    assert api_key not in (res_to.error_message or "")
    assert api_key not in caplog.text

    # Confirmed pre-dispatch exceptions -> transient_failure (no secret/body leakage)
    for exc_cls in (
        httpx.ConnectError,
        httpx.ProxyError,
        httpx.UnsupportedProtocol,
        httpx.LocalProtocolError,
    ):
        caplog.clear()

        def _pre_dispatch_handler(
            _request: httpx.Request, cls: type[httpx.RequestError] = exc_cls
        ) -> httpx.Response:
            raise cls(f"pre-dispatch {api_key} secret_body")

        with caplog.at_level(logging.WARNING):
            p = ResendEmailProvider(
                api_key=api_key, transport=httpx.MockTransport(_pre_dispatch_handler)
            )
            out = await p.send(msg)
        assert out.outcome == EmailDeliveryOutcome.transient_failure
        assert api_key not in (out.error_message or "")
        assert api_key not in caplog.text
        assert "secret_body" not in caplog.text

    # Potentially post-dispatch / ambiguous exceptions -> uncertain (never transient_failure)
    for exc_cls in (
        httpx.WriteError,
        httpx.CloseError,
        httpx.DecodingError,
        httpx.ReadError,
        httpx.RemoteProtocolError,
    ):
        caplog.clear()

        def _ambiguous_handler(
            _request: httpx.Request, cls: type[httpx.RequestError] = exc_cls
        ) -> httpx.Response:
            raise cls(f"ambiguous {api_key} secret_body")

        with caplog.at_level(logging.WARNING):
            p = ResendEmailProvider(
                api_key=api_key, transport=httpx.MockTransport(_ambiguous_handler)
            )
            out = await p.send(msg)
        assert out.outcome == EmailDeliveryOutcome.uncertain
        assert api_key not in (out.error_message or "")
        assert api_key not in caplog.text
        assert "secret_body" not in caplog.text

    # 504 -> uncertain; 503 & 429 -> transient; 422 -> permanent
    for status_code, expected in (
        (504, EmailDeliveryOutcome.uncertain),
        (503, EmailDeliveryOutcome.transient_failure),
        (429, EmailDeliveryOutcome.transient_failure),
        (422, EmailDeliveryOutcome.permanent_failure),
        (401, EmailDeliveryOutcome.permanent_failure),
    ):
        transport = httpx.MockTransport(
            lambda _req, sc=status_code: httpx.Response(sc, json={"message": "err"})
        )
        p = ResendEmailProvider(api_key=api_key, transport=transport)
        out = await p.send(msg)
        assert out.outcome == expected

    # Ambiguous 200 without id -> uncertain
    ambig = ResendEmailProvider(
        api_key=api_key,
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="not-json")),
    )
    assert (await ambig.send(msg)).outcome == EmailDeliveryOutcome.uncertain


def test_get_email_provider_and_settings_redaction() -> None:
    with pytest.raises(EmailProviderConfigError):
        get_email_provider(Settings(AUTH_MODE="prod", EMAIL_PROVIDER="mock", _env_file=None))
    with pytest.raises(EmailProviderConfigError):
        get_email_provider(Settings(AUTH_MODE="prod", EMAIL_PROVIDER="disabled", _env_file=None))
    with pytest.raises(EmailProviderConfigError):
        get_email_provider(Settings(AUTH_MODE="prod", EMAIL_PROVIDER="resend", _env_file=None))

    assert isinstance(
        get_email_provider(Settings(AUTH_MODE="dev", EMAIL_PROVIDER="mock", _env_file=None)),
        MockEmailProvider,
    )

    s = Settings(
        RESEND_API_KEY="re_secret_abc",
        EMAIL_PAYLOAD_ENCRYPTION_KEYS='{"k1":"secret_val"}',
        _env_file=None,
    )
    redacted = redact_secrets("key=re_secret_abc", s.secret_values())
    assert "re_secret_abc" not in redacted
