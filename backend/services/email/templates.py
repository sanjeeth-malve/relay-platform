"""Centralized, versioned, escaping-safe email template registry and renderer."""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from backend.core.errors import BadRequestError

_SAFE_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)
_PERIOD_RE = re.compile(r"^20\d{2}-(?:0[1-9]|1[0-2])$")
_FORBIDDEN_PLAIN_VAR_KEYS: frozenset[str] = frozenset(
    {
        "raw_token",
        "token",
        "invitation_url",
        "secret",
        "password",
        "api_key",
        "authorization",
        "bearer",
    }
)


class UnknownTemplateError(BadRequestError):
    code = "UNKNOWN_EMAIL_TEMPLATE"


class TemplateValidationError(BadRequestError):
    code = "INVALID_EMAIL_TEMPLATE_VARIABLES"


class EmailTemplateId(StrEnum):
    reviewer_invitation = "reviewer_invitation"
    organization_notification = "organization_notification"
    onboarding_welcome = "onboarding_welcome"
    bookkeeping_notification = "bookkeeping_notification"


def _strip_crlf(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").strip()


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


class ReviewerInvitationVars(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_name: str = Field(min_length=1, max_length=200)
    inviter_display_name: str = Field(min_length=1, max_length=200)
    invited_role: str = Field(default="reviewer", min_length=1, max_length=32)
    expires_at_iso: str = Field(min_length=1, max_length=64)

    @field_validator("organization_name", "inviter_display_name", "invited_role", "expires_at_iso")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Template variable cannot be blank.")
        return cleaned


class ReviewerInvitationSensitiveContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invitation_url: str = Field(min_length=10, max_length=2048)

    @field_validator("invitation_url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not _SAFE_URL_RE.match(cleaned):
            raise ValueError("invitation_url must be a valid http(s) URL.")
        return cleaned


class OrganizationNotificationVars(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_name: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=4000)
    action_label: str | None = Field(default=None, max_length=100)


class OnboardingWelcomeVars(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_name: str = Field(min_length=1, max_length=200)
    recipient_name: str = Field(min_length=1, max_length=200)


class BookkeepingNotificationVars(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_name: str = Field(min_length=1, max_length=200)
    period: str = Field(min_length=7, max_length=7)
    summary: str = Field(min_length=1, max_length=4000)
    status_label: str = Field(min_length=1, max_length=64)

    @field_validator("period")
    @classmethod
    def _validate_period(cls, value: str) -> str:
        if not _PERIOD_RE.match(value.strip()):
            raise ValueError("period must be in YYYY-MM format.")
        return value.strip()


class RenderedEmail(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    template_id: str
    template_version: str
    subject: str
    text_body: str
    html_body: str


@dataclass(frozen=True, slots=True)
class EmailTemplateSpec:
    template_id: str
    version: str
    variables_schema: type[BaseModel]
    sensitive_schema: type[BaseModel] | None
    render_fn: Callable[[BaseModel, BaseModel | None], RenderedEmail]


def _render_reviewer_invitation(
    vars_model: BaseModel, sensitive_model: BaseModel | None
) -> RenderedEmail:
    v = vars_model  # ReviewerInvitationVars
    assert isinstance(v, ReviewerInvitationVars)
    assert isinstance(sensitive_model, ReviewerInvitationSensitiveContext)
    subject = _strip_crlf(f"Invitation to review {v.organization_name} on RELAY")
    escaped_url = _esc(sensitive_model.invitation_url)
    text_body = (
        f"Hello,\n\n"
        f"{v.inviter_display_name} has invited you to join {v.organization_name} on RELAY "
        f"as a {v.invited_role}.\n\n"
        f"Accept your invitation here:\n{sensitive_model.invitation_url}\n\n"
        f"Account & security instructions:\n"
        f"- Sign in with the invited email address and explicitly confirm acceptance.\n"
        f"- Do not forward this invitation link.\n"
        f"- If you were not expecting this invitation, you can safely ignore this email.\n\n"
        f"This invitation expires at {v.expires_at_iso}.\n"
    )
    html_body = (
        '<!DOCTYPE html><html><body style="font-family:Arial,sans-serif;color:#111827;">'
        f"<h2>Reviewer Invitation — {_esc(v.organization_name)}</h2>"
        "<p>Hello,</p>"
        f"<p><strong>{_esc(v.inviter_display_name)}</strong> has invited you to join "
        f"<strong>{_esc(v.organization_name)}</strong> on RELAY as a "
        f"<strong>{_esc(v.invited_role)}</strong>.</p>"
        f'<p><a href="{escaped_url}" '
        'style="display:inline-block;padding:10px 18px;background:#111827;color:#ffffff;'
        'text-decoration:none;border-radius:6px;">Accept Invitation</a></p>'
        '<p style="font-size:13px;color:#374151;">If the button above does not work, '
        f'copy and open this link in your browser:<br><a href="{escaped_url}">{escaped_url}</a></p>'
        '<p style="font-size:12px;color:#4b5563;">Sign in with the email address that received '
        "this invitation and explicitly confirm acceptance. Do not forward this link; if you were "
        "not expecting it, you can safely ignore this email.</p>"
        f'<p style="font-size:12px;color:#6b7280;">Expires: {_esc(v.expires_at_iso)}</p>'
        "</body></html>"
    )
    return RenderedEmail(
        template_id="reviewer_invitation",
        template_version="v1",
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def _render_organization_notification(
    vars_model: BaseModel, _sensitive: BaseModel | None
) -> RenderedEmail:
    assert isinstance(vars_model, OrganizationNotificationVars)
    subject = _strip_crlf(f"[{vars_model.organization_name}] {vars_model.title}")
    action_line = f"\nAction: {vars_model.action_label}\n" if vars_model.action_label else ""
    text_body = (
        f"{vars_model.title}\n"
        f"Organization: {vars_model.organization_name}\n\n"
        f"{vars_model.message}\n"
        f"{action_line}"
    )
    action_html = (
        f"<p><em>Action: {_esc(vars_model.action_label)}</em></p>"
        if vars_model.action_label
        else ""
    )
    html_body = (
        '<!DOCTYPE html><html><body style="font-family:Arial,sans-serif;color:#111827;">'
        f"<h2>{_esc(vars_model.title)}</h2>"
        f'<p style="font-size:13px;color:#4b5563;">Organization: '
        f"<strong>{_esc(vars_model.organization_name)}</strong></p>"
        f"<p>{_esc(vars_model.message)}</p>"
        f"{action_html}"
        "</body></html>"
    )
    return RenderedEmail(
        template_id="organization_notification",
        template_version="v1",
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def _render_onboarding_welcome(
    vars_model: BaseModel, _sensitive: BaseModel | None
) -> RenderedEmail:
    assert isinstance(vars_model, OnboardingWelcomeVars)
    subject = _strip_crlf(f"Welcome to RELAY — {vars_model.organization_name}")
    text_body = (
        f"Hello {vars_model.recipient_name},\n\n"
        f"Your organization {vars_model.organization_name} is now set up on RELAY.\n"
    )
    html_body = (
        '<!DOCTYPE html><html><body style="font-family:Arial,sans-serif;color:#111827;">'
        f"<h2>Welcome to RELAY, {_esc(vars_model.recipient_name)}</h2>"
        f"<p>Your organization <strong>{_esc(vars_model.organization_name)}</strong> "
        "is now configured and ready.</p>"
        "</body></html>"
    )
    return RenderedEmail(
        template_id="onboarding_welcome",
        template_version="v1",
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def _render_bookkeeping_notification(
    vars_model: BaseModel, _sensitive: BaseModel | None
) -> RenderedEmail:
    assert isinstance(vars_model, BookkeepingNotificationVars)
    subject = _strip_crlf(
        f"[{vars_model.organization_name}] Bookkeeping {vars_model.period} — "
        f"{vars_model.status_label}"
    )
    text_body = (
        f"Organization: {vars_model.organization_name}\n"
        f"Period: {vars_model.period}\n"
        f"Status: {vars_model.status_label}\n\n"
        f"{vars_model.summary}\n"
    )
    html_body = (
        '<!DOCTYPE html><html><body style="font-family:Arial,sans-serif;color:#111827;">'
        f"<h2>Bookkeeping Update ({_esc(vars_model.period)})</h2>"
        f"<p>Organization: <strong>{_esc(vars_model.organization_name)}</strong> | "
        f"Status: <strong>{_esc(vars_model.status_label)}</strong></p>"
        f"<p>{_esc(vars_model.summary)}</p>"
        "</body></html>"
    )
    return RenderedEmail(
        template_id="bookkeeping_notification",
        template_version="v1",
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


_TEMPLATE_REGISTRY: dict[tuple[str, str], EmailTemplateSpec] = {
    ("reviewer_invitation", "v1"): EmailTemplateSpec(
        template_id="reviewer_invitation",
        version="v1",
        variables_schema=ReviewerInvitationVars,
        sensitive_schema=ReviewerInvitationSensitiveContext,
        render_fn=_render_reviewer_invitation,
    ),
    ("organization_notification", "v1"): EmailTemplateSpec(
        template_id="organization_notification",
        version="v1",
        variables_schema=OrganizationNotificationVars,
        sensitive_schema=None,
        render_fn=_render_organization_notification,
    ),
    ("onboarding_welcome", "v1"): EmailTemplateSpec(
        template_id="onboarding_welcome",
        version="v1",
        variables_schema=OnboardingWelcomeVars,
        sensitive_schema=None,
        render_fn=_render_onboarding_welcome,
    ),
    ("bookkeeping_notification", "v1"): EmailTemplateSpec(
        template_id="bookkeeping_notification",
        version="v1",
        variables_schema=BookkeepingNotificationVars,
        sensitive_schema=None,
        render_fn=_render_bookkeeping_notification,
    ),
}


def get_template_spec(template_id: str, template_version: str = "v1") -> EmailTemplateSpec:
    """Resolve a registered versioned template or raise UnknownTemplateError."""
    spec = _TEMPLATE_REGISTRY.get((template_id.strip(), template_version.strip()))
    if spec is None:
        raise UnknownTemplateError(
            f"Email template '{template_id}' version '{template_version}' is not registered."
        )
    return spec


def validate_template_variables(
    template_id: str,
    template_vars: Mapping[str, Any],
    *,
    template_version: str = "v1",
) -> BaseModel:
    """Validate ordinary non-secret template variables against the template schema."""
    for key in template_vars:
        if str(key).strip().lower() in _FORBIDDEN_PLAIN_VAR_KEYS:
            raise TemplateValidationError(
                f"Sensitive variable '{key}' is forbidden in ordinary template_vars."
            )
    spec = get_template_spec(template_id, template_version)
    try:
        return spec.variables_schema.model_validate(dict(template_vars))
    except ValidationError as exc:
        raise TemplateValidationError(
            f"Invalid variables for template '{template_id}@{template_version}': "
            f"{exc.error_count()} validation error(s)."
        ) from exc


def render_email_template(
    template_id: str,
    template_vars: Mapping[str, Any],
    *,
    template_version: str = "v1",
    sensitive_context: Mapping[str, Any] | None = None,
) -> RenderedEmail:
    """Validate and render both plain-text and HTML email bodies safely."""
    spec = get_template_spec(template_id, template_version)
    validated_vars = validate_template_variables(
        template_id, template_vars, template_version=template_version
    )
    validated_sensitive: BaseModel | None = None
    if spec.sensitive_schema is not None:
        if sensitive_context is None:
            raise TemplateValidationError(
                f"Template '{template_id}@{template_version}' requires decrypted sensitive_context."
            )
        try:
            validated_sensitive = spec.sensitive_schema.model_validate(dict(sensitive_context))
        except ValidationError as exc:
            raise TemplateValidationError(
                f"Invalid sensitive context for template '{template_id}@{template_version}'."
            ) from exc
    elif sensitive_context is not None:
        raise TemplateValidationError(
            f"Template '{template_id}@{template_version}' does not accept sensitive_context."
        )

    return spec.render_fn(validated_vars, validated_sensitive)
