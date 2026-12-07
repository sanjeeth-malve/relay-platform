"""Shared provider-independent LLM interface, retry runner, and Google GenAI / OpenAI routing."""

from __future__ import annotations

import asyncio
import base64
import binascii
import copy
import json
import logging
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

try:
    import httpx2 as _httpx2
except ImportError:  # pragma: no cover - optional transport used by google-genai
    _httpx2 = None  # type: ignore[assignment]

from backend.core.config import Settings, get_settings
from backend.core.errors import BadGatewayError, ServiceUnavailableError
from backend.core.events import collect_settings_secrets, sanitize_text

logger = logging.getLogger(__name__)

LLMProviderName = Literal["fake", "openai", "gemini", "openrouter"]

DEFAULT_LLM_TIMEOUT_SECONDS = 45.0
DEFAULT_LLM_MAX_RETRIES = 2
DEFAULT_LLM_RETRY_BACKOFF_SECONDS = 0.5
DEFAULT_LLM_MAX_BACKOFF_SECONDS = 8.0
DEFAULT_LLM_MAX_TOTAL_SECONDS = 90.0
DEFAULT_LLM_RETRY_JITTER_RATIO = 0.25
DEFAULT_LLM_MAX_OUTPUT_TOKENS = 4096

DEFAULT_AGENT_GEMINI_TIMEOUT_SECONDS = DEFAULT_LLM_TIMEOUT_SECONDS
DEFAULT_AGENT_GEMINI_MAX_RETRIES = DEFAULT_LLM_MAX_RETRIES
DEFAULT_AGENT_GEMINI_RETRY_BACKOFF_SECONDS = DEFAULT_LLM_RETRY_BACKOFF_SECONDS
DEFAULT_AGENT_GEMINI_MAX_BACKOFF_SECONDS = DEFAULT_LLM_MAX_BACKOFF_SECONDS
DEFAULT_AGENT_GEMINI_MAX_TOTAL_SECONDS = DEFAULT_LLM_MAX_TOTAL_SECONDS
DEFAULT_AGENT_GEMINI_RETRY_JITTER_RATIO = DEFAULT_LLM_RETRY_JITTER_RATIO
DEFAULT_AGENT_GEMINI_MAX_OUTPUT_TOKENS = DEFAULT_LLM_MAX_OUTPUT_TOKENS
_MAX_RETRY_AFTER_SECONDS = 30.0
_TRANSIENT_HTTP_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})
_T = TypeVar("_T")


def _read_secret_setting(cfg: Any, attr: str) -> str:
    val = getattr(cfg, attr, None)
    if val is None:
        return ""
    get_secret = getattr(val, "get_secret_value", None)
    if callable(get_secret):
        return str(get_secret() or "").strip()
    if isinstance(val, str):
        return val.strip()
    return ""


def _read_str_setting(cfg: Any, attr: str) -> str:
    val = getattr(cfg, attr, "")
    return val.strip() if isinstance(val, str) else ""


def resolve_llm_provider(settings: Settings | None = None) -> LLMProviderName:
    """Resolve active LLM provider from LLM_MODE and LLM_PROVIDER without silent fallback."""
    cfg = settings or get_settings()
    raw_mode = getattr(cfg, "LLM_MODE", None)
    if not isinstance(raw_mode, str) or not raw_mode.strip():
        raise LLMConfigurationError("LLM_MODE must be set to a supported provider mode.")
    norm_mode = raw_mode.strip().lower()
    if norm_mode == "fake":
        return "fake"
    if norm_mode in ("openai", "gemini", "openrouter"):
        return norm_mode  # type: ignore[return-value]
    if norm_mode == "real":
        raw_provider = getattr(cfg, "LLM_PROVIDER", None)
        if not isinstance(raw_provider, str) or not raw_provider.strip():
            raise LLMConfigurationError(
                "LLM_PROVIDER must be set when LLM_MODE=real ('openai', 'gemini', or 'openrouter')."
            )
        norm_provider = raw_provider.strip().lower()
        if norm_provider in ("openai", "gemini", "openrouter"):
            return norm_provider  # type: ignore[return-value]
        raise LLMConfigurationError(f"Unsupported LLM_PROVIDER '{raw_provider}'.")
    raise LLMConfigurationError(f"Unsupported LLM_MODE '{raw_mode}'.")


def resolve_persisted_llm_mode(settings: Settings | None = None) -> Literal["fake", "real"]:
    """Map provider mode onto Postgres CHECK-constrained llm_mode ('fake' or 'real')."""
    return "fake" if resolve_llm_provider(settings) == "fake" else "real"


def resolve_active_model_id(settings: Settings | None = None) -> str | None:
    """Return configured model ID for the active provider (never hardcoded across layers)."""
    cfg = settings or get_settings()
    provider = resolve_llm_provider(cfg)
    if provider == "openai":
        return _read_str_setting(cfg, "OPENAI_MODEL") or None
    if provider == "gemini":
        return _read_str_setting(cfg, "GEMINI_MODEL") or None
    if provider == "openrouter":
        return _read_str_setting(cfg, "OPENROUTER_MODEL") or None
    return None


def validate_llm_startup_settings(settings: Settings) -> list[str]:
    """Validate credentials & model configuration strictly for the selected live LLM provider."""
    try:
        provider = resolve_llm_provider(settings)
    except LLMConfigurationError as exc:
        return [str(exc)]
    if provider == "fake":
        return []
    raw_mode = getattr(settings, "LLM_MODE", "")
    issues: list[str] = []
    if provider == "openai":
        if not _read_secret_setting(settings, "OPENAI_API_KEY"):
            issues.append(f"LLM_MODE={raw_mode} (openai) requires OPENAI_API_KEY.")
        if not _read_str_setting(settings, "OPENAI_MODEL"):
            issues.append(f"LLM_MODE={raw_mode} (openai) requires OPENAI_MODEL.")
    elif provider == "gemini":
        if not _read_secret_setting(settings, "GEMINI_API_KEY"):
            issues.append(f"LLM_MODE={raw_mode} (gemini) requires GEMINI_API_KEY.")
        if not _read_str_setting(settings, "GEMINI_MODEL"):
            issues.append(f"LLM_MODE={raw_mode} (gemini) requires GEMINI_MODEL.")
    elif provider == "openrouter":
        if not _read_secret_setting(settings, "OPENROUTER_API_KEY"):
            issues.append(f"LLM_MODE={raw_mode} (openrouter) requires OPENROUTER_API_KEY.")
        model_id = _read_str_setting(settings, "OPENROUTER_MODEL")
        if not model_id:
            issues.append(f"LLM_MODE={raw_mode} (openrouter) requires OPENROUTER_MODEL.")
        else:
            from backend.core.openrouter_provider import validate_openrouter_explicit_model

            try:
                validate_openrouter_explicit_model(model_id, disallow_random_router=True)
            except LLMConfigurationError as exc:
                issues.append(str(exc))
        base_url = _read_str_setting(settings, "OPENROUTER_BASE_URL")
        if not base_url.startswith(("https://", "http://")):
            issues.append(f"LLM_MODE={raw_mode} (openrouter) requires valid OPENROUTER_BASE_URL.")
    else:
        issues.append(f"Unsupported LLM provider '{provider}'.")
    return issues


def strip_markdown_json_fences(raw: str) -> str:
    """Strip optional ```json ... ``` markdown fences safely."""
    stripped = raw.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def _strip_unambiguous_json_fence(raw: str) -> str:
    """Strip markdown JSON fences only when unambiguously wrapping the full payload."""
    stripped = raw.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if (
        len(lines) >= 2
        and lines[0].strip().lower() in ("```", "```json")
        and lines[-1].strip() == "```"
    ):
        return "\n".join(lines[1:-1]).strip()
    return stripped


class LLMConfigurationError(ServiceUnavailableError):
    """Raised when live LLM mode lacks required provider API key, model, or compatible schema."""


class LLMInvocationError(BadGatewayError):
    """Raised when an LLM provider request fails or returns unparseable output."""

    def __init__(
        self,
        message: str = "LLM invocation failed.",
        *,
        retryable: bool = True,
        error_category: str = "provider_error",
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.error_category = error_category


@dataclass(frozen=True)
class LLMErrorClassification:
    """Normalized provider error classification for bounded retries and redacted diagnostics."""

    category: str
    http_status: int | None
    retryable: bool
    retry_after_seconds: float | None = None
    provider: str = "unknown"


GeminiErrorClassification = LLMErrorClassification


class LLMToolDeclaration(BaseModel):
    """Function declaration exposed cleanly to live providers or fake model planner."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=1000)
    parameters_json_schema: dict[str, Any] = Field(default_factory=dict)


def _normalize_thought_signature_b64(raw: Any) -> str | None:
    """Convert raw Gemini bytes or base64 ASCII signature to JSON-safe canonical base64."""
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(raw)
        return base64.b64encode(raw_bytes).decode("ascii") if raw_bytes else None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            decoded = base64.b64decode(stripped.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
            raise ValueError("thought_signature must be a valid base64 ASCII string.") from exc
        return base64.b64encode(decoded).decode("ascii")
    raise ValueError(f"Unsupported thought_signature type: {type(raw).__name__}.")


def _decode_thought_signature_b64(sig: str | None) -> bytes | None:
    """Decode canonical base64 ASCII thought_signature back into raw SDK bytes."""
    if sig is None:
        return None
    return base64.b64decode(sig.encode("ascii"), validate=True)


class LLMToolCall(BaseModel):
    """Model-requested tool call to be intercepted by central Tool Executor."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    thought_signature: str | None = Field(default=None, max_length=65536)

    @field_validator("thought_signature", mode="before")
    @classmethod
    def _validate_thought_signature(cls, value: Any) -> str | None:
        return _normalize_thought_signature_b64(value)


class LLMToolResponse(BaseModel):
    """Sanitized tool execution output returned back to the model."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    call_id: str | None = None
    response: dict[str, Any] = Field(default_factory=dict)


class LLMImageInput(BaseModel):
    """In-memory encoded image attachment passed to vision-capable LLM providers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    data_bytes: bytes = Field(min_length=1)
    mime_type: Literal["image/png", "image/jpeg", "image/jpg", "image/webp"] = "image/png"
    detail: Literal["low", "high", "auto"] = "auto"


class LLMMessage(BaseModel):
    """Structured turn history entry for multimodal/tool-calling agent conversations."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["user", "model", "tool"]
    text: str | None = None
    images: list[LLMImageInput] = Field(default_factory=list)
    tool_calls: list[LLMToolCall] = Field(default_factory=list)
    tool_responses: list[LLMToolResponse] = Field(default_factory=list)


class LLMGenerationResult(BaseModel):
    """Normalized single-turn output from fake, OpenAI, or Google GenAI model clients."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str | None = None
    tool_calls: list[LLMToolCall] = Field(default_factory=list)
    structured_data: dict[str, Any] | None = None
    llm_mode: Literal["fake", "real"]
    provider: LLMProviderName = "fake"
    model_id: str
    token_usage: dict[str, int] = Field(default_factory=dict)
    latency_ms: int | None = None


class AgentModelClient(Protocol):
    """Protocol implemented by ScriptedFakeModelClient, OpenAI, and Gemini clients."""

    async def generate(
        self,
        *,
        system_instruction: str,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
        response_schema: type[BaseModel] | None = None,
    ) -> LLMGenerationResult: ...


def format_pydantic_validation_error(
    exc: ValidationError,
    *,
    settings: Settings | None = None,
    extra_secrets: Sequence[str] = (),
    max_len: int = 240,
) -> str:
    """Format Pydantic ValidationError without echoing untrusted input values or secrets."""
    parts: list[str] = []
    for err in exc.errors(include_url=False, include_context=False, include_input=False)[:3]:
        loc = ".".join(str(segment) for segment in err.get("loc", ())) or "root"
        msg = str(err.get("msg", "validation error"))
        err_type = str(err.get("type", "") or "").strip()
        suffix = f" [{err_type}]" if err_type else ""
        parts.append(f"{loc}: {msg}{suffix}")
    summary = "; ".join(parts) or "schema validation error"
    return sanitize_text(summary, settings=settings, extra_secrets=extra_secrets, max_len=max_len)


def extract_retry_after_seconds(
    exc: Exception,
    *,
    max_seconds: float = _MAX_RETRY_AFTER_SECONDS,
) -> float | None:
    """Parse numeric Retry-After seconds from SDK APIError response headers if present."""
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if not isinstance(headers, Mapping):
        return None
    raw_val: object = None
    for key, val in headers.items():
        if str(key).lower() == "retry-after":
            raw_val = val
            break
    if raw_val is None:
        return None
    try:
        parsed = float(str(raw_val).strip())
    except ValueError:
        return None
    if parsed < 0:
        return None
    return min(max_seconds, parsed)


_TIMEOUT_EXCEPTION_TYPES: tuple[type[BaseException], ...] = (
    (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException, _httpx2.TimeoutException)
    if _httpx2 is not None
    else (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)
)
_TRANSPORT_ERROR_TYPES: tuple[type[BaseException], ...] = (
    (httpx.TransportError, _httpx2.TransportError)
    if _httpx2 is not None
    else (httpx.TransportError,)
)


def classify_gemini_error(exc: Exception) -> LLMErrorClassification:
    """Classify Google GenAI exceptions cleanly without multiplying non-retryable errors."""
    if isinstance(exc, _TIMEOUT_EXCEPTION_TYPES):
        return LLMErrorClassification(
            category="timeout", http_status=None, retryable=True, provider="gemini"
        )
    if isinstance(exc, _TRANSPORT_ERROR_TYPES):
        return LLMErrorClassification(
            category="transport_error", http_status=None, retryable=True, provider="gemini"
        )

    from google.genai import errors as genai_errors

    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        http_status = code if isinstance(code, int) else None
        msg_lower = str(exc).lower()
        retry_after = extract_retry_after_seconds(exc)

        if http_status == 408:
            return LLMErrorClassification("timeout", 408, True, retry_after, provider="gemini")
        if http_status == 429:
            return LLMErrorClassification("rate_limit", 429, True, retry_after, provider="gemini")
        if http_status == 503:
            return LLMErrorClassification("unavailable", 503, True, retry_after, provider="gemini")
        if http_status == 504:
            return LLMErrorClassification(
                "deadline_exceeded", 504, True, retry_after, provider="gemini"
            )
        if http_status in (500, 502):
            return LLMErrorClassification(
                "server_error", http_status, True, retry_after, provider="gemini"
            )
        if http_status == 401 or "api_key_invalid" in msg_lower or "api key not valid" in msg_lower:
            return LLMErrorClassification(
                "invalid_credentials", http_status, False, None, provider="gemini"
            )
        if http_status == 403 or "permission_denied" in msg_lower:
            return LLMErrorClassification(
                "permission_denied", http_status, False, None, provider="gemini"
            )
        if http_status == 404 or "not_found" in msg_lower:
            return LLMErrorClassification(
                "model_not_found", http_status, False, None, provider="gemini"
            )
        if "schema" in msg_lower or "additionalproperties" in msg_lower:
            return LLMErrorClassification(
                "unsupported_schema", http_status, False, None, provider="gemini"
            )
        if http_status is not None and 400 <= http_status < 500:
            return LLMErrorClassification(
                "invalid_request", http_status, False, None, provider="gemini"
            )
        return LLMErrorClassification("provider_error", http_status, False, None, provider="gemini")

    return LLMErrorClassification(
        category="provider_error", http_status=None, retryable=False, provider="gemini"
    )


def compute_retry_delay_seconds(
    attempt: int,
    *,
    base_backoff_seconds: float,
    max_backoff_seconds: float,
    jitter_ratio: float,
    retry_after_seconds: float | None = None,
    remaining_budget_seconds: float | None = None,
    jitter_fn: Callable[[float, float], float] | None = None,
) -> float:
    """Compute bounded exponential backoff with jitter, honoring Retry-After and budget caps."""
    exp_delay = min(max_backoff_seconds, max(0.0, base_backoff_seconds) * (2**attempt))
    if exp_delay > 0.0 and jitter_ratio > 0.0:
        low = max(0.0, exp_delay * (1.0 - jitter_ratio))
        high = min(max_backoff_seconds, exp_delay * (1.0 + jitter_ratio))
        sampler = jitter_fn or random.uniform
        delay = max(0.0, float(sampler(low, high)))
    else:
        delay = exp_delay

    if retry_after_seconds is not None and retry_after_seconds > delay:
        delay = min(max_backoff_seconds, retry_after_seconds)
    if remaining_budget_seconds is not None:
        delay = min(delay, max(0.0, remaining_budget_seconds))
    return round(delay, 4)


def build_gemini_http_options(
    timeout_seconds: float,
    *,
    disable_sdk_retries: bool = True,
) -> Any:
    """Build explicit SDK transport HttpOptions with ms timeout and no retry multiplication."""
    from google.genai import types as genai_types

    timeout_ms = max(1000, int(round(max(1.0, timeout_seconds) * 1000)))
    kwargs: dict[str, Any] = {"timeout": timeout_ms}
    if disable_sdk_retries:
        kwargs["retry_options"] = genai_types.HttpRetryOptions(attempts=1)
    return genai_types.HttpOptions(**kwargs)


def build_gemini_client(
    api_key: str,
    *,
    timeout_seconds: float,
    client_factory: Callable[[str], Any] | None = None,
    disable_sdk_retries: bool = True,
) -> Any:
    """Construct an SDK client deterministically using explicit transport HttpOptions."""
    if client_factory is not None:
        return client_factory(api_key)
    from google import genai

    return genai.Client(
        api_key=api_key,
        http_options=build_gemini_http_options(
            timeout_seconds,
            disable_sdk_retries=disable_sdk_retries,
        ),
    )


def log_llm_diagnostic(
    *,
    component: str,
    event: str,
    model_id: str,
    attempt: int,
    max_attempts: int,
    duration_ms: int,
    provider: str | None = None,
    error_category: str | None = None,
    http_status: int | None = None,
    correlation_id: str | None = None,
    settings: Settings | None = None,
    extra_secrets: Sequence[str] = (),
) -> None:
    """Emit safe structured diagnostics without prompts, secrets, or raw model output."""
    payload: dict[str, Any] = {
        "component": component,
        "event": event,
        "model_id": model_id,
        "attempt": attempt,
        "max_attempts": max_attempts,
        "duration_ms": max(0, duration_ms),
        "error_category": error_category,
        "http_status": http_status,
        "correlation_id": correlation_id,
    }
    if provider is not None:
        payload["provider"] = provider
    encoded = sanitize_text(
        json.dumps(payload, sort_keys=True),
        settings=settings,
        extra_secrets=extra_secrets,
        max_len=400,
    )
    if error_category:
        logger.warning("%s", encoded)
    else:
        logger.info("%s", encoded)


def log_gemini_diagnostic(
    *,
    component: str,
    event: str,
    model_id: str,
    attempt: int,
    max_attempts: int,
    duration_ms: int,
    error_category: str | None = None,
    http_status: int | None = None,
    correlation_id: str | None = None,
    settings: Settings | None = None,
    extra_secrets: Sequence[str] = (),
) -> None:
    """Emit safe structured diagnostics for Google GenAI calls."""
    log_llm_diagnostic(
        component=component,
        event=event,
        model_id=model_id,
        attempt=attempt,
        max_attempts=max_attempts,
        duration_ms=duration_ms,
        provider="gemini",
        error_category=error_category,
        http_status=http_status,
        correlation_id=correlation_id,
        settings=settings,
        extra_secrets=extra_secrets,
    )


async def execute_with_bounded_retries(
    operation: Callable[[int], Awaitable[_T]],
    *,
    provider: str,
    component: str,
    model_id: str,
    classify_error: Callable[[Exception], LLMErrorClassification],
    build_failure: Callable[[Exception | None, LLMErrorClassification, str], Exception],
    timeout_seconds: float,
    max_retries: int,
    retry_backoff_seconds: float,
    max_backoff_seconds: float,
    max_total_duration_seconds: float,
    retry_jitter_ratio: float,
    jitter_fn: Callable[[float, float], float] | None,
    sleep_fn: Callable[[float], Awaitable[None]],
    correlation_id: str | None = None,
    settings: Settings | None = None,
    extra_secrets: Sequence[str] = (),
) -> tuple[_T, int]:
    """Execute an async LLM request with deadline-capped exponential retries and diagnostics."""
    last_exc: Exception | None = None
    last_class = LLMErrorClassification("provider_error", None, False, None, provider=provider)
    max_attempts = max(1, max_retries + 1)
    started_monotonic = time.monotonic()
    deadline = started_monotonic + max(0.0, max_total_duration_seconds)

    for attempt in range(max_attempts):
        attempt_start = time.monotonic()
        try:
            result = await asyncio.wait_for(
                operation(attempt),
                timeout=timeout_seconds + 1.0,
            )
            elapsed_ms = int((time.monotonic() - attempt_start) * 1000)
            log_llm_diagnostic(
                component=component,
                event=f"{provider}.request_succeeded",
                provider=provider,
                model_id=model_id,
                attempt=attempt + 1,
                max_attempts=max_attempts,
                duration_ms=elapsed_ms,
                correlation_id=correlation_id,
                settings=settings,
                extra_secrets=extra_secrets,
            )
            return result, elapsed_ms
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_exc = exc
            last_class = classify_error(exc)
            duration_ms = int((time.monotonic() - attempt_start) * 1000)
            remaining = deadline - time.monotonic()
            log_llm_diagnostic(
                component=component,
                event=f"{provider}.attempt_failed",
                provider=provider,
                model_id=model_id,
                attempt=attempt + 1,
                max_attempts=max_attempts,
                duration_ms=duration_ms,
                error_category=last_class.category,
                http_status=last_class.http_status,
                correlation_id=correlation_id,
                settings=settings,
                extra_secrets=extra_secrets,
            )
            if attempt < max_retries and last_class.retryable and remaining > 0.0:
                delay = compute_retry_delay_seconds(
                    attempt,
                    base_backoff_seconds=retry_backoff_seconds,
                    max_backoff_seconds=max_backoff_seconds,
                    jitter_ratio=retry_jitter_ratio,
                    retry_after_seconds=last_class.retry_after_seconds,
                    remaining_budget_seconds=remaining,
                    jitter_fn=jitter_fn,
                )
                await sleep_fn(delay)
                continue
            safe_msg = sanitize_text(
                str(exc) or exc.__class__.__name__,
                settings=settings,
                extra_secrets=extra_secrets,
                max_len=280,
            )
            raise build_failure(exc, last_class, safe_msg) from None

    safe_msg = sanitize_text(
        str(last_exc) if last_exc else "empty response",
        settings=settings,
        extra_secrets=extra_secrets,
        max_len=280,
    )
    raise build_failure(last_exc, last_class, safe_msg)


def _is_transient_gemini_error(exc: Exception) -> bool:
    return classify_gemini_error(exc).retryable


async def _close_genai_client(client: Any) -> None:
    try:
        aio_client = getattr(client, "aio", None)
        aclose = getattr(aio_client, "aclose", None)
        if callable(aclose):
            coro = aclose()
            if asyncio.iscoroutine(coro):
                await coro
    finally:
        sync_close = getattr(client, "close", None)
        if callable(sync_close):
            sync_close()


def _extract_usage_dict(response: Any) -> dict[str, int] | None:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return None
    out: dict[str, int] = {}
    for src, dest in (
        ("prompt_token_count", "prompt_tokens"),
        ("candidates_token_count", "candidates_tokens"),
        ("total_token_count", "total_tokens"),
    ):
        val = getattr(usage, src, None)
        if isinstance(val, int):
            out[dest] = val
    return out or None


_GEMINI_STRIP_METADATA_KEYS: frozenset[str] = frozenset(
    {"title", "$schema", "$id", "$comment", "readOnly", "writeOnly", "deprecated"}
)
_GEMINI_VALID_TYPES: frozenset[str] = frozenset(
    {"STRING", "NUMBER", "INTEGER", "BOOLEAN", "ARRAY", "OBJECT"}
)
_GEMINI_REF_ALLOWED_SIBLINGS: frozenset[str] = frozenset(
    {"description", "default", "example", "nullable"}
)
_GEMINI_UNION_WRAPPER_ALLOWED_KEYS: frozenset[str] = frozenset(
    {"anyOf", "description", "default", "example", "nullable"}
)
_GEMINI_UNSAFE_SCHEMA_KEYS: frozenset[str] = frozenset(
    {
        "not",
        "if",
        "then",
        "else",
        "dependentRequired",
        "dependentSchemas",
        "patternProperties",
        "unevaluatedProperties",
        "propertyNames",
        "contains",
        "minContains",
        "maxContains",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "uniqueItems",
        "prefixItems",
        "$dynamicRef",
        "$dynamicAnchor",
        "contentMediaType",
        "contentEncoding",
    }
)


def _clean_json_schema_for_gemini(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip safe Pydantic metadata and closed-object extra=forbid markers for Gemini."""
    clean = dict(schema)
    for meta_key in _GEMINI_STRIP_METADATA_KEYS:
        clean.pop(meta_key, None)

    if "examples" in clean:
        examples_val = clean.pop("examples")
        if (
            "example" not in clean
            and isinstance(examples_val, list)
            and examples_val
            and isinstance(examples_val[0], (str, int, float, bool))
        ):
            clean["example"] = examples_val[0]

    # Strip additionalProperties / additional_properties ONLY when False/None (extra="forbid").
    # Keep True or dict sub-schemas so unsafe map schemas fail closed unless overridden.
    for ap_key in ("additionalProperties", "additional_properties"):
        if ap_key in clean and (clean[ap_key] is False or clean[ap_key] is None):
            clean.pop(ap_key, None)

    if "properties" in clean and isinstance(clean["properties"], dict):
        clean["properties"] = {
            k: _clean_json_schema_for_gemini(v) if isinstance(v, dict) else v
            for k, v in clean["properties"].items()
        }
    if "items" in clean and isinstance(clean["items"], dict):
        clean["items"] = _clean_json_schema_for_gemini(clean["items"])
    if "prefixItems" in clean and isinstance(clean["prefixItems"], list):
        clean["prefixItems"] = [
            _clean_json_schema_for_gemini(item) if isinstance(item, dict) else item
            for item in clean["prefixItems"]
        ]
    for defs_key in ("$defs", "definitions"):
        if defs_key in clean and isinstance(clean[defs_key], dict):
            clean[defs_key] = {
                k: _clean_json_schema_for_gemini(v) if isinstance(v, dict) else v
                for k, v in clean[defs_key].items()
            }
    for combiner in ("anyOf", "oneOf", "allOf"):
        if combiner in clean and isinstance(clean[combiner], list):
            clean[combiner] = [
                _clean_json_schema_for_gemini(item) if isinstance(item, dict) else item
                for item in clean[combiner]
            ]
    return clean


@lru_cache(maxsize=1)
def _get_bounded_tool_field_overrides() -> dict[tuple[str, str], dict[str, Any]]:
    """Explicit bounded sub-schemas for tool inputs containing dynamic dict items."""
    from backend.schemas.bookkeeping import (
        ExtractedBankTransactionRow,
        ExtractedInvoiceLine,
    )

    return {
        ("bookkeeping.correct_extraction", "line_items"): _clean_json_schema_for_gemini(
            ExtractedInvoiceLine.model_json_schema()
        ),
        ("bookkeeping.correct_extraction", "bank_transactions"): _clean_json_schema_for_gemini(
            ExtractedBankTransactionRow.model_json_schema()
        ),
    }


def _find_unsafe_gemini_schema_constructs(node: Any, path: str = "$") -> list[str]:
    """Verify adapted schema contains no unsupported keys or unrepresented empty OBJECT nodes."""
    issues: list[str] = []
    if isinstance(node, dict):
        for bad_key in sorted(_GEMINI_UNSAFE_SCHEMA_KEYS):
            if bad_key in node:
                issues.append(f"{path}.{bad_key}: unsupported JSON Schema keyword '{bad_key}'")
        if "additionalProperties" in node or "additional_properties" in node:
            issues.append(f"{path}: unsupported additionalProperties")
        schema_type = str(node.get("type") or "").lower()
        if schema_type == "object" and not node.get("properties"):
            issues.append(f"{path}: empty object schema without properties")
        if "anyOf" in node:
            branches = node.get("anyOf")
            if not isinstance(branches, list) or not branches:
                issues.append(f"{path}.anyOf: empty or invalid anyOf union")
        for key, value in node.items():
            issues.extend(_find_unsafe_gemini_schema_constructs(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            issues.extend(_find_unsafe_gemini_schema_constructs(item, f"{path}[{idx}]"))
    return issues


def _find_gemini_wire_additional_properties(node: Any, path: str = "$") -> list[str]:
    """Ensure serialized google-genai Schema wire output has no additionalProperties fields."""
    hits: list[str] = []
    if isinstance(node, dict):
        if "additionalProperties" in node or "additional_properties" in node:
            hits.append(f"{path}: unexpected additional_properties in Gemini wire schema")
        for key, value in node.items():
            hits.extend(_find_gemini_wire_additional_properties(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            hits.extend(_find_gemini_wire_additional_properties(item, f"{path}[{idx}]"))
    return hits


def _validate_gemini_schema_meaningfulness(node: Any, path: str = "$") -> list[str]:
    """Ensure every schema node retains meaningful type, union, enum, or property constraints."""
    issues: list[str] = []
    if not isinstance(node, dict):
        return [f"{path}: schema node must be a dict"]

    for forbidden in (
        "additionalProperties",
        "additional_properties",
        "$defs",
        "definitions",
        "$ref",
        "ref",
    ):
        if forbidden in node:
            issues.append(f"{path}.{forbidden}: unexpected unexpanded or forbidden field")

    any_of = node.get("anyOf") if "anyOf" in node else node.get("any_of")
    schema_type = node.get("type")
    enum_vals = node.get("enum")

    if any_of is not None:
        if not isinstance(any_of, list) or not any_of:
            issues.append(f"{path}.anyOf: union must be a non-empty list")
        else:
            for idx, branch in enumerate(any_of):
                issues.extend(
                    _validate_gemini_schema_meaningfulness(branch, f"{path}.anyOf[{idx}]")
                )
        return issues

    if enum_vals is not None:
        if not isinstance(enum_vals, list) or not enum_vals:
            issues.append(f"{path}.enum: enum must be a non-empty list")
        elif not all(isinstance(v, str) for v in enum_vals):
            issues.append(f"{path}.enum: Gemini enums only support string values")
        if str(schema_type or "").upper() != "STRING":
            issues.append(f"{path}.type: string enum requires STRING type")
        return issues

    if schema_type is None:
        issues.append(f"{path}: schema node lost type/anyOf/enum constraints during adaptation")
        return issues

    norm_type = str(schema_type).upper()
    if norm_type not in _GEMINI_VALID_TYPES:
        issues.append(f"{path}.type: unsupported type '{schema_type}'")
        return issues

    if norm_type == "OBJECT":
        props = node.get("properties")
        if not isinstance(props, dict) or not props:
            issues.append(f"{path}: OBJECT schema must define non-empty properties")
        else:
            for prop_name, prop_schema in props.items():
                issues.extend(
                    _validate_gemini_schema_meaningfulness(
                        prop_schema, f"{path}.properties.{prop_name}"
                    )
                )
    elif norm_type == "ARRAY":
        items = node.get("items")
        if not isinstance(items, dict) or not items:
            issues.append(f"{path}: ARRAY schema must define non-empty items schema")
        else:
            issues.extend(_validate_gemini_schema_meaningfulness(items, f"{path}.items"))

    return issues


def _is_null_schema_branch(branch: dict[str, Any]) -> bool:
    """Return True if a JSON Schema branch represents strictly null."""
    if str(branch.get("type") or "").lower() == "null":
        return True
    non_meta = {k for k in branch if k not in ("description", "default", "example")}
    return non_meta == {"nullable"} and branch.get("nullable") is True


def _normalize_gemini_union_node(
    working: dict[str, Any],
    *,
    path: str,
    schema_name: str,
) -> dict[str, Any]:
    """Flatten pure nested anyOf unions and lift null branches onto nullable cleanly."""
    raw_branches = working.get("anyOf")
    if not isinstance(raw_branches, list) or not raw_branches:
        raise LLMConfigurationError(
            f"Response schema '{schema_name}' is incompatible with Gemini "
            f"({path}.anyOf: empty or invalid union)."
        )

    flattened: list[dict[str, Any]] = []
    is_nullable = bool(working.get("nullable"))

    def _collect_branches(branches: list[Any], branch_path: str) -> None:
        nonlocal is_nullable
        for idx, branch in enumerate(branches):
            if not isinstance(branch, dict):
                raise LLMConfigurationError(
                    f"Response schema '{schema_name}' is incompatible with Gemini "
                    f"({branch_path}[{idx}]: union branch must be a schema object)."
                )
            if _is_null_schema_branch(branch):
                is_nullable = True
                continue
            if "anyOf" in branch:
                disallowed_inner = sorted(set(branch.keys()) - _GEMINI_UNION_WRAPPER_ALLOWED_KEYS)
                if disallowed_inner:
                    raise LLMConfigurationError(
                        f"Response schema '{schema_name}' is incompatible with Gemini "
                        f"({branch_path}[{idx}]: nested anyOf with extra constraint(s) "
                        f"{disallowed_inner} cannot be flattened safely)."
                    )
                if branch.get("nullable") is True:
                    is_nullable = True
                if "description" in branch and "description" not in working:
                    working["description"] = branch["description"]
                inner_list = branch.get("anyOf")
                if not isinstance(inner_list, list) or not inner_list:
                    raise LLMConfigurationError(
                        f"Response schema '{schema_name}' is incompatible with Gemini "
                        f"({branch_path}[{idx}].anyOf: nested anyOf must be non-empty)."
                    )
                _collect_branches(inner_list, f"{branch_path}[{idx}].anyOf")
                continue
            flattened.append(branch)

    _collect_branches(raw_branches, f"{path}.anyOf")

    if not flattened:
        raise LLMConfigurationError(
            f"Response schema '{schema_name}' is incompatible with Gemini "
            f"({path}: nullable-only schema without a concrete non-null type)."
        )

    if len(flattened) == 1:
        single = copy.deepcopy(flattened[0])
        working.pop("anyOf", None)
        merged: dict[str, Any] = {**single}
        for meta_key in ("description", "default", "example"):
            if meta_key in working:
                merged[meta_key] = working[meta_key]
        if is_nullable or single.get("nullable") is True:
            merged["nullable"] = True
        return merged

    working["anyOf"] = flattened
    if is_nullable:
        working["nullable"] = True
    return working


def _resolve_gemini_response_schema_node(
    node: dict[str, Any],
    defs_map: Mapping[str, dict[str, Any]],
    *,
    path: str,
    visited_refs: frozenset[str],
    schema_name: str,
) -> dict[str, Any]:
    """Recursively inline $defs and normalize a JSON Schema node into Gemini-safe OpenAPI Schema."""
    for bad_key in sorted(_GEMINI_UNSAFE_SCHEMA_KEYS):
        if bad_key in node:
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.{bad_key}: unsupported JSON Schema keyword '{bad_key}')."
            )

    working = dict(node)

    if "$ref" in working:
        ref_val = working.pop("$ref")
        if not isinstance(ref_val, str):
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.$ref: non-string reference)."
            )
        disallowed_siblings = sorted(set(working.keys()) - _GEMINI_REF_ALLOWED_SIBLINGS)
        if disallowed_siblings:
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.$ref: unsupported sibling constraint(s) {disallowed_siblings} "
                f"alongside $ref)."
            )
        ref_name: str | None = None
        if ref_val.startswith("#/$defs/"):
            ref_name = ref_val[len("#/$defs/") :]
        elif ref_val.startswith("#/definitions/"):
            ref_name = ref_val[len("#/definitions/") :]
        if not ref_name or ref_name not in defs_map:
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.$ref: unresolved reference '{ref_val}')."
            )
        if ref_name in visited_refs:
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.$ref: recursive/cyclic reference '{ref_name}' is unsupported)."
            )
        resolved = _resolve_gemini_response_schema_node(
            copy.deepcopy(defs_map[ref_name]),
            defs_map,
            path=path,
            visited_refs=visited_refs | {ref_name},
            schema_name=schema_name,
        )
        # Preserve safe annotation siblings (description/default/example/nullable) on $ref wrapper.
        for sibling_key in _GEMINI_REF_ALLOWED_SIBLINGS:
            if sibling_key in working:
                resolved[sibling_key] = working[sibling_key]
        return resolved

    if "allOf" in working:
        branches = working.pop("allOf")
        if (
            not isinstance(branches, list)
            or len(branches) != 1
            or not isinstance(branches[0], dict)
        ):
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.allOf: multi-branch or invalid allOf cannot be represented safely)."
            )
        disallowed_siblings = sorted(set(working.keys()) - _GEMINI_REF_ALLOWED_SIBLINGS)
        if disallowed_siblings:
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.allOf: unsupported sibling constraint(s) {disallowed_siblings})."
            )
        merged = _resolve_gemini_response_schema_node(
            branches[0],
            defs_map,
            path=path,
            visited_refs=visited_refs,
            schema_name=schema_name,
        )
        for sibling_key in _GEMINI_REF_ALLOWED_SIBLINGS:
            if sibling_key in working:
                merged[sibling_key] = working[sibling_key]
        working = merged

    if "oneOf" in working:
        if "anyOf" in working:
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}: cannot combine oneOf and anyOf on the same node)."
            )
        working["anyOf"] = working.pop("oneOf")
        working.pop("discriminator", None)
    elif "discriminator" in working:
        if "anyOf" in working:
            working.pop("discriminator", None)
        else:
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.discriminator: discriminator without union branches is unsupported)."
            )

    if "const" in working:
        const_val = working.pop("const")
        if not isinstance(const_val, str):
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.const: non-string Literal constants are unsupported)."
            )
        working["type"] = "string"
        working["enum"] = [const_val]

    if "enum" in working:
        enum_vals = working["enum"]
        if not isinstance(enum_vals, list) or not enum_vals:
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.enum: enum must be a non-empty list of strings)."
            )
        if not all(isinstance(item, str) for item in enum_vals):
            raise LLMConfigurationError(
                f"Response schema '{schema_name}' is incompatible with Gemini "
                f"({path}.enum: Gemini response_schema only supports string enums)."
            )

    props = working.get("properties")
    if isinstance(props, dict):
        working["properties"] = {
            prop_name: _resolve_gemini_response_schema_node(
                prop_schema,
                defs_map,
                path=f"{path}.properties.{prop_name}",
                visited_refs=visited_refs,
                schema_name=schema_name,
            )
            if isinstance(prop_schema, dict)
            else prop_schema
            for prop_name, prop_schema in props.items()
        }

    items = working.get("items")
    if isinstance(items, dict):
        working["items"] = _resolve_gemini_response_schema_node(
            items,
            defs_map,
            path=f"{path}.items",
            visited_refs=visited_refs,
            schema_name=schema_name,
        )

    any_of = working.get("anyOf")
    if isinstance(any_of, list):
        working["anyOf"] = [
            _resolve_gemini_response_schema_node(
                branch,
                defs_map,
                path=f"{path}.anyOf[{idx}]",
                visited_refs=visited_refs,
                schema_name=schema_name,
            )
            if isinstance(branch, dict)
            else branch
            for idx, branch in enumerate(any_of)
        ]
        working = _normalize_gemini_union_node(
            working,
            path=path,
            schema_name=schema_name,
        )

    if isinstance(working.get("type"), str):
        working["type"] = working["type"].upper()

    return working


def _transform_response_schema_for_gemini(
    raw_schema: dict[str, Any],
    *,
    schema_name: str,
) -> dict[str, Any]:
    """Transform a Pydantic JSON Schema into a validated Gemini Developer API schema dict."""
    cleaned = _clean_json_schema_for_gemini(copy.deepcopy(raw_schema))
    defs_map: dict[str, dict[str, Any]] = {}
    for defs_key in ("$defs", "definitions"):
        raw_defs = cleaned.pop(defs_key, None)
        if isinstance(raw_defs, dict):
            for def_name, def_schema in raw_defs.items():
                if isinstance(def_schema, dict):
                    defs_map[def_name] = def_schema

    transformed = _resolve_gemini_response_schema_node(
        cleaned,
        defs_map,
        path="$",
        visited_refs=frozenset(),
        schema_name=schema_name,
    )

    issues = _find_unsafe_gemini_schema_constructs(transformed)
    if issues:
        raise LLMConfigurationError(
            f"Response schema '{schema_name}' is incompatible with Gemini ({issues[0]})."
        )

    pre_wire_issues = _validate_gemini_schema_meaningfulness(transformed)
    if pre_wire_issues:
        raise LLMConfigurationError(
            f"Response schema '{schema_name}' is incompatible with Gemini ({pre_wire_issues[0]})."
        )

    # Validate strictly via public google.genai.types.Schema & GenerateContentConfig only.
    try:
        from google.genai import types as genai_types

        sdk_schema = genai_types.Schema.model_validate(transformed)
        genai_types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=sdk_schema,
        )
        wire_dump = sdk_schema.model_dump(mode="json", by_alias=True, exclude_none=True)
    except LLMConfigurationError:
        raise
    except Exception as exc:
        raise LLMConfigurationError(
            f"Response schema '{schema_name}' is incompatible with Gemini ({exc})."
        ) from None

    wire_hits = _find_gemini_wire_additional_properties(wire_dump)
    if wire_hits:
        raise LLMConfigurationError(
            f"Response schema '{schema_name}' retained unsupported Gemini wire field "
            f"({wire_hits[0]})."
        )

    wire_meaning_issues = _validate_gemini_schema_meaningfulness(wire_dump)
    if wire_meaning_issues:
        raise LLMConfigurationError(
            f"Response schema '{schema_name}' lost constraints during Gemini serialization "
            f"({wire_meaning_issues[0]})."
        )

    return wire_dump


def _apply_tool_item_overrides(
    tool_name: str,
    schema: dict[str, Any],
) -> dict[str, Any]:
    overrides = _get_bounded_tool_field_overrides()
    adapted = dict(schema)
    props = adapted.get("properties")
    if not isinstance(props, dict):
        return adapted
    new_props = dict(props)
    for field_name, field_schema in new_props.items():
        if (tool_name, field_name) not in overrides or not isinstance(field_schema, dict):
            continue
        replacement_item = overrides[(tool_name, field_name)]
        updated = dict(field_schema)
        if "anyOf" in updated and isinstance(updated["anyOf"], list):
            new_branches = []
            for branch in updated["anyOf"]:
                if isinstance(branch, dict) and branch.get("type") == "array":
                    nb = dict(branch)
                    nb["items"] = replacement_item
                    new_branches.append(nb)
                else:
                    new_branches.append(branch)
            updated["anyOf"] = new_branches
        elif updated.get("type") == "array":
            updated["items"] = replacement_item
        new_props[field_name] = updated
    adapted["properties"] = new_props
    return adapted


def adapt_tool_declaration_for_gemini(tool: LLMToolDeclaration) -> Any:
    """Adapt an LLMToolDeclaration into a validated google-genai FunctionDeclaration."""
    from google.genai import types as genai_types

    cleaned = _clean_json_schema_for_gemini(tool.parameters_json_schema)
    cleaned = _apply_tool_item_overrides(tool.name, cleaned)

    # Validate unsafe keywords and constructs even before zero-arg shortcut.
    unsafe_keyword_issues = [
        issue
        for issue in _find_unsafe_gemini_schema_constructs(cleaned)
        if "empty object schema without properties" not in issue
    ]
    if unsafe_keyword_issues:
        raise LLMConfigurationError(
            f"Tool '{tool.name}' parameter schema is unsafe for Gemini "
            f"({unsafe_keyword_issues[0]})."
        )

    # Zero-parameter tools (empty root OBJECT properties) must omit parameters_json_schema cleanly.
    root_type = str(cleaned.get("type") or "").lower()
    root_props = cleaned.get("properties")
    if not cleaned or (root_type == "object" and isinstance(root_props, dict) and not root_props):
        return genai_types.FunctionDeclaration(
            name=tool.name,
            description=tool.description,
        )

    issues = _find_unsafe_gemini_schema_constructs(cleaned)
    if issues:
        raise LLMConfigurationError(
            f"Tool '{tool.name}' parameter schema is unsafe for Gemini ({issues[0]})."
        )

    return genai_types.FunctionDeclaration(
        name=tool.name,
        description=tool.description,
        parameters_json_schema=cleaned,
    )


class _GeminiDataEntry(BaseModel):
    """Bounded key-value JSON-encoded entry replacing dynamic dict[str, Any] for Gemini."""

    key: str = Field(min_length=1, max_length=80)
    value_json: str = Field(max_length=2000)


class _GeminiAgentFinalDecisionSchema(BaseModel):
    """Gemini Developer API compatible response schema matching AgentFinalDecision fields."""

    status: Literal["completed", "needs_review", "needs_information", "failed"] = "completed"
    summary: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    data_entries: list[_GeminiDataEntry] = Field(default_factory=list)
    evidence_notes: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    review_reason: str | None = None
    errors: list[str] = Field(default_factory=list)


_BoundedDataEntry = _GeminiDataEntry
_BoundedAgentFinalDecisionSchema = _GeminiAgentFinalDecisionSchema


def _decode_bounded_agent_decision(raw_dict: dict[str, Any]) -> dict[str, Any]:
    """Translate _BoundedAgentFinalDecisionSchema output back to canonical AgentFinalDecision."""
    if "data_entries" not in raw_dict and "evidence_notes" not in raw_dict:
        return raw_dict
    out: dict[str, Any] = {
        "status": raw_dict.get("status"),
        "summary": raw_dict.get("summary"),
        "confidence": raw_dict.get("confidence", 0.9),
        "missing_information": raw_dict.get("missing_information") or [],
        "review_reason": raw_dict.get("review_reason"),
        "errors": raw_dict.get("errors") or [],
    }
    decoded_data: dict[str, Any] = {}
    for entry in raw_dict.get("data_entries") or ():
        if not isinstance(entry, Mapping):
            continue
        k = str(entry.get("key") or "").strip()
        if not k:
            continue
        raw_val = entry.get("value_json")
        if isinstance(raw_val, str):
            try:
                decoded_data[k] = json.loads(raw_val)
            except ValueError:
                decoded_data[k] = raw_val
        else:
            decoded_data[k] = raw_val
    out["data"] = decoded_data
    out["evidence"] = list(raw_dict.get("evidence_notes") or ())
    return out


_decode_gemini_agent_decision = _decode_bounded_agent_decision


def adapt_response_schema_for_gemini(
    response_schema: type[BaseModel],
) -> tuple[dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]] | None]:
    """Return a Gemini-compatible schema dict plus decoder into the canonical Pydantic model."""
    if (
        response_schema.__name__ == "AgentFinalDecision"
        and "data" in response_schema.model_fields
        and "evidence" in response_schema.model_fields
    ):
        adapted_decision = _transform_response_schema_for_gemini(
            _GeminiAgentFinalDecisionSchema.model_json_schema(),
            schema_name=_GeminiAgentFinalDecisionSchema.__name__,
        )
        return adapted_decision, _decode_gemini_agent_decision

    adapted = _transform_response_schema_for_gemini(
        response_schema.model_json_schema(),
        schema_name=response_schema.__name__,
    )
    return adapted, None


def _correlate_gemini_tool_responses(
    tool_responses: Sequence[LLMToolResponse],
    pending_calls: Sequence[LLMToolCall],
) -> list[tuple[str | None, str, dict[str, Any]]]:
    """Correlate tool responses to originating FunctionCall IDs in call order."""
    if not tool_responses:
        return []
    if not pending_calls:
        return [(tr.call_id, tr.name, dict(tr.response)) for tr in tool_responses]

    remaining: dict[int, LLMToolResponse] = dict(enumerate(tool_responses))
    ordered: list[tuple[str | None, str, dict[str, Any]]] = []
    matched_call_indices: set[int] = set()

    # Pass 1: exact call_id match in originating FunctionCall order
    for call_idx, tc in enumerate(pending_calls):
        for resp_idx, tr in list(remaining.items()):
            if tr.call_id and tr.call_id == tc.id:
                ordered.append((tc.id, tr.name, dict(tr.response)))
                remaining.pop(resp_idx)
                matched_call_indices.add(call_idx)
                break

    # Pass 2: positional/name fallback when caller omitted call_id
    for call_idx, tc in enumerate(pending_calls):
        if call_idx in matched_call_indices:
            continue
        for resp_idx, tr in list(remaining.items()):
            if not tr.call_id and tr.name == tc.name:
                ordered.append((tc.id, tr.name, dict(tr.response)))
                remaining.pop(resp_idx)
                matched_call_indices.add(call_idx)
                break

    # Append any remaining unmatched responses deterministically
    for resp_idx in sorted(remaining):
        tr = remaining[resp_idx]
        ordered.append((tr.call_id, tr.name, dict(tr.response)))

    return ordered


def _build_gemini_contents(genai_types: Any, messages: Sequence[LLMMessage]) -> list[Any]:
    """Build Gemini Content history preserving part order, IDs, and thought signatures."""
    contents: list[Any] = []
    pending_tool_calls: list[LLMToolCall] = []

    for msg in messages:
        parts: list[Any] = []
        if msg.text:
            parts.append(genai_types.Part.from_text(text=msg.text))
        for img in msg.images:
            parts.append(genai_types.Part.from_bytes(data=img.data_bytes, mime_type=img.mime_type))
        if msg.tool_calls:
            for tc in msg.tool_calls:
                fc = genai_types.FunctionCall(
                    id=tc.id,
                    name=tc.name,
                    args=dict(tc.arguments),
                )
                part_kwargs: dict[str, Any] = {"function_call": fc}
                try:
                    sig_bytes = _decode_thought_signature_b64(tc.thought_signature)
                except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
                    raise LLMInvocationError(
                        f"Invalid stored thought_signature for tool call '{tc.name}'.",
                        retryable=False,
                        error_category="schema_validation",
                    ) from exc
                if sig_bytes is not None:
                    part_kwargs["thought_signature"] = sig_bytes
                parts.append(genai_types.Part(**part_kwargs))
            pending_tool_calls = list(msg.tool_calls)
        if msg.tool_responses:
            for corr_id, tr_name, tr_payload in _correlate_gemini_tool_responses(
                msg.tool_responses,
                pending_tool_calls,
            ):
                fr_kwargs: dict[str, Any] = {"name": tr_name, "response": tr_payload}
                if corr_id:
                    fr_kwargs["id"] = corr_id
                parts.append(
                    genai_types.Part(function_response=genai_types.FunctionResponse(**fr_kwargs))
                )
            pending_tool_calls = []
        if not parts:
            continue
        role = "user" if msg.role in ("user", "tool") else "model"
        contents.append(genai_types.Content(role=role, parts=parts))

    return contents


def _extract_gemini_response_parts(
    response: Any,
    *,
    existing_messages: Sequence[LLMMessage],
) -> tuple[str | None, list[LLMToolCall]]:
    """Extract ordered Gemini tool calls (with thought_signature) and non-thought text."""
    used_ids: set[str] = {tc.id for msg in existing_messages for tc in msg.tool_calls if tc.id}
    next_seq = len(used_ids) + 1

    def _next_call_id(raw_id: Any) -> str:
        nonlocal next_seq
        if raw_id is not None:
            candidate = str(raw_id).strip()
            if candidate:
                used_ids.add(candidate)
                return candidate
        while f"call_{next_seq}" in used_ids:
            next_seq += 1
        synthetic = f"call_{next_seq}"
        used_ids.add(synthetic)
        next_seq += 1
        return synthetic

    parsed_calls: list[LLMToolCall] = []
    text_fragments: list[str] = []

    candidates = getattr(response, "candidates", None)
    cand_parts: list[Any] | None = None
    if isinstance(candidates, Sequence) and not isinstance(candidates, (str, bytes)) and candidates:
        content = getattr(candidates[0], "content", None)
        raw_parts = getattr(content, "parts", None)
        if isinstance(raw_parts, Sequence) and not isinstance(raw_parts, (str, bytes)):
            cand_parts = list(raw_parts)

    if cand_parts is not None:
        for part in cand_parts:
            fc = getattr(part, "function_call", None)
            if fc is not None:
                fc_name = str(getattr(fc, "name", "") or "").strip()
                fc_args = dict(getattr(fc, "args", None) or {})
                fc_id = _next_call_id(getattr(fc, "id", None))
                try:
                    sig_b64 = _normalize_thought_signature_b64(
                        getattr(part, "thought_signature", None)
                    )
                except ValueError as exc:
                    raise LLMInvocationError(
                        "Gemini returned an invalid thought_signature on function_call part.",
                        retryable=False,
                        error_category="schema_validation",
                    ) from exc
                if fc_name:
                    parsed_calls.append(
                        LLMToolCall(
                            id=fc_id,
                            name=fc_name,
                            arguments=fc_args,
                            thought_signature=sig_b64,
                        )
                    )
                continue

            if bool(getattr(part, "thought", False)):
                continue
            part_text = getattr(part, "text", None)
            if isinstance(part_text, str) and part_text:
                text_fragments.append(part_text)

        raw_text = "\n".join(text_fragments).strip() or None
        return raw_text, parsed_calls

    raw_calls = getattr(response, "function_calls", None) or []
    for fc in raw_calls:
        fc_name = str(getattr(fc, "name", "") or "").strip()
        fc_args = dict(getattr(fc, "args", None) or {})
        fc_id = _next_call_id(getattr(fc, "id", None))
        try:
            sig_b64 = _normalize_thought_signature_b64(getattr(fc, "thought_signature", None))
        except ValueError as exc:
            raise LLMInvocationError(
                "Gemini returned an invalid thought_signature on function_call.",
                retryable=False,
                error_category="schema_validation",
            ) from exc
        if fc_name:
            parsed_calls.append(
                LLMToolCall(
                    id=fc_id,
                    name=fc_name,
                    arguments=fc_args,
                    thought_signature=sig_b64,
                )
            )

    raw_text = (getattr(response, "text", None) or "").strip() or None
    return raw_text, parsed_calls


class GeminiAgentModelClient:
    """Official google-genai async wrapper with HttpOptions timeouts and bounded retries."""

    handles_retries: bool = True

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client_factory: Callable[[str], Any] | None = None,
        timeout_seconds: float = DEFAULT_AGENT_GEMINI_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_AGENT_GEMINI_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_AGENT_GEMINI_RETRY_BACKOFF_SECONDS,
        max_backoff_seconds: float = DEFAULT_AGENT_GEMINI_MAX_BACKOFF_SECONDS,
        max_total_duration_seconds: float = DEFAULT_AGENT_GEMINI_MAX_TOTAL_SECONDS,
        retry_jitter_ratio: float = DEFAULT_AGENT_GEMINI_RETRY_JITTER_RATIO,
        jitter_fn: Callable[[float, float], float] | None = None,
        max_output_tokens: int = DEFAULT_AGENT_GEMINI_MAX_OUTPUT_TOKENS,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        correlation_id: str | None = None,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_backoff_seconds = max_backoff_seconds
        self._max_total_duration_seconds = max_total_duration_seconds
        self._retry_jitter_ratio = retry_jitter_ratio
        self._jitter_fn = jitter_fn
        self._max_output_tokens = max_output_tokens
        self._sleep_fn = sleep_fn
        self._correlation_id = correlation_id
        self._owned_client: Any = None

    async def __aenter__(self) -> GeminiAgentModelClient:
        if self._owned_client is None:
            api_key, _model_id, _secrets = self._resolve_credentials()
            self._owned_client = build_gemini_client(
                api_key,
                timeout_seconds=self._timeout_seconds,
                client_factory=self._client_factory,
            )
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close any reusable SDK client owned by this model wrapper."""
        if self._owned_client is not None:
            client = self._owned_client
            self._owned_client = None
            await _close_genai_client(client)

    def _resolve_credentials(self) -> tuple[str, str, list[str]]:
        cfg = self._settings or get_settings()
        api_key = cfg.GEMINI_API_KEY.get_secret_value().strip() if cfg.GEMINI_API_KEY else ""
        model_id = cfg.GEMINI_MODEL.strip()
        if not api_key or not model_id:
            raise LLMConfigurationError(
                "Real Gemini agent execution requires both GEMINI_API_KEY and "
                "verified GEMINI_MODEL."
            )
        collected = collect_settings_secrets(cfg)
        if api_key not in collected:
            collected.append(api_key)
        return api_key, model_id, collected

    @asynccontextmanager
    async def _use_client(self, api_key: str) -> AsyncIterator[Any]:
        if self._owned_client is not None:
            yield self._owned_client
            return
        client = build_gemini_client(
            api_key,
            timeout_seconds=self._timeout_seconds,
            client_factory=self._client_factory,
        )
        try:
            yield client
        finally:
            with suppress(Exception):
                await asyncio.shield(_close_genai_client(client))

    async def generate(
        self,
        *,
        system_instruction: str,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
        response_schema: type[BaseModel] | None = None,
    ) -> LLMGenerationResult:
        api_key, model_id, secrets_list = self._resolve_credentials()
        from google.genai import types as genai_types

        contents = _build_gemini_contents(genai_types, messages)

        sdk_tools: list[Any] | None = None
        if tools:
            declarations = [adapt_tool_declaration_for_gemini(tool) for tool in tools]
            sdk_tools = [genai_types.Tool(function_declarations=declarations)]

        schema_decoder: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_instruction,
            "temperature": 0.0,
            "max_output_tokens": self._max_output_tokens,
            "automatic_function_calling": genai_types.AutomaticFunctionCallingConfig(disable=True),
            "http_options": build_gemini_http_options(self._timeout_seconds),
        }
        if sdk_tools is not None:
            config_kwargs["tools"] = sdk_tools
        if response_schema is not None:
            adapted_schema, schema_decoder = adapt_response_schema_for_gemini(response_schema)
            if not tools:
                config_kwargs["response_mime_type"] = "application/json"
                config_kwargs["response_schema"] = adapted_schema

        config = genai_types.GenerateContentConfig(**config_kwargs)

        async with self._use_client(api_key) as client:
            response, elapsed_ms = await execute_with_bounded_retries(
                lambda _attempt: client.aio.models.generate_content(
                    model=model_id,
                    contents=contents,
                    config=config,
                ),
                provider="gemini",
                component="gemini_agent",
                model_id=model_id,
                classify_error=classify_gemini_error,
                build_failure=lambda _exc, cls, safe_msg: LLMInvocationError(
                    f"Gemini agent model call failed [{cls.category}] ({safe_msg}).",
                    retryable=cls.retryable,
                    error_category=cls.category,
                ),
                timeout_seconds=self._timeout_seconds,
                max_retries=self._max_retries,
                retry_backoff_seconds=self._retry_backoff_seconds,
                max_backoff_seconds=self._max_backoff_seconds,
                max_total_duration_seconds=self._max_total_duration_seconds,
                retry_jitter_ratio=self._retry_jitter_ratio,
                jitter_fn=self._jitter_fn,
                sleep_fn=self._sleep_fn,
                correlation_id=self._correlation_id,
                settings=self._settings,
                extra_secrets=secrets_list,
            )

        raw_text, parsed_calls = _extract_gemini_response_parts(
            response,
            existing_messages=messages,
        )
        structured_data: dict[str, Any] | None = None
        strict_structured_turn = response_schema is not None and not tools

        if raw_text is None and strict_structured_turn and not parsed_calls:
            raise LLMInvocationError(
                "Gemini structured response was empty.",
                retryable=False,
                error_category="malformed_json",
            )
        if raw_text and not parsed_calls:
            candidate_json = (
                _strip_unambiguous_json_fence(raw_text) if response_schema is not None else raw_text
            )
            json_parsed = False
            loaded: Any = None
            try:
                loaded = json.loads(candidate_json)
                json_parsed = True
            except (ValueError, TypeError):
                if strict_structured_turn:
                    raise LLMInvocationError(
                        "Gemini structured response was not valid JSON.",
                        retryable=False,
                        error_category="malformed_json",
                    ) from None
            if json_parsed:
                if not isinstance(loaded, dict):
                    if strict_structured_turn:
                        raise LLMInvocationError(
                            "Gemini structured response must be a JSON object.",
                            retryable=False,
                            error_category="schema_validation",
                        )
                else:
                    if schema_decoder is not None:
                        loaded = schema_decoder(loaded)
                    elif response_schema is not None and (
                        "data_entries" in loaded or "evidence_notes" in loaded
                    ):
                        loaded = _decode_gemini_agent_decision(loaded)
                    if response_schema is not None:
                        try:
                            response_schema.model_validate(loaded)
                        except ValidationError as exc:
                            safe_detail = format_pydantic_validation_error(
                                exc,
                                settings=self._settings,
                                extra_secrets=secrets_list,
                            )
                            raise LLMInvocationError(
                                f"Gemini structured response failed validation: {safe_detail}",
                                retryable=False,
                                error_category="schema_validation",
                            ) from None
                    structured_data = loaded

        return LLMGenerationResult(
            text=raw_text,
            tool_calls=parsed_calls,
            structured_data=structured_data,
            llm_mode="real",
            provider="gemini",
            model_id=model_id,
            token_usage=_extract_usage_dict(response) or {},
            latency_ms=elapsed_ms,
        )


FakeTurnHandler = Callable[
    [int, list[LLMMessage], list[LLMToolDeclaration]],
    LLMGenerationResult | Exception | Awaitable[LLMGenerationResult | Exception],
]


class ScriptedFakeModelClient:
    """Deterministic fake AgentModelClient used when LLM_MODE=fake or in automated tests."""

    handles_retries: bool = False

    def __init__(
        self,
        turns: Sequence[LLMGenerationResult | Exception] | None = None,
        *,
        handler: FakeTurnHandler | None = None,
        model_id: str = "fake-agent-model",
    ) -> None:
        self._turns = list(turns or ())
        self._handler = handler
        self._model_id = model_id
        self._step = 0

    async def generate(
        self,
        *,
        system_instruction: str,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
        response_schema: type[BaseModel] | None = None,
    ) -> LLMGenerationResult:
        del system_instruction, response_schema
        current_step = self._step
        self._step += 1

        if self._handler is not None:
            outcome = self._handler(current_step, messages, tools)
            if asyncio.iscoroutine(outcome):
                outcome = await outcome
        elif current_step < len(self._turns):
            outcome = self._turns[current_step]
        else:
            raise LLMInvocationError("Fake model script exhausted without final response.")

        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def resolve_agent_model_client(
    settings: Settings | None = None,
    *,
    model_client: AgentModelClient | None = None,
    default_fake_client: AgentModelClient | None = None,
    correlation_id: str | None = None,
) -> AgentModelClient:
    """Select fake, OpenAI, Gemini, or OpenRouter client strictly honoring provider."""
    cfg = settings or get_settings()
    if model_client is not None:
        return model_client
    provider = resolve_llm_provider(cfg)
    if provider == "fake":
        if default_fake_client is not None:
            return default_fake_client
        return ScriptedFakeModelClient()
    if provider == "openai":
        return OpenAIAgentModelClient(cfg, correlation_id=correlation_id)
    if provider == "gemini":
        return GeminiAgentModelClient(cfg, correlation_id=correlation_id)
    if provider == "openrouter":
        return OpenRouterAgentModelClient(cfg, correlation_id=correlation_id)
    raise LLMConfigurationError(f"Unsupported LLM provider '{provider}'.")


from backend.core.openai_provider import (  # noqa: E402, F401
    OpenAIAgentModelClient,
    adapt_response_schema_for_openai,
    adapt_tool_declaration_for_openai,
    build_openai_client,
    classify_openai_error,
    extract_openai_usage_dict,
)
from backend.core.openrouter_provider import (  # noqa: E402, F401
    OpenRouterAgentModelClient,
    adapt_response_schema_for_openrouter,
    adapt_tool_declaration_for_openrouter,
    build_openrouter_client,
    classify_openrouter_error,
    extract_openrouter_usage_dict,
)
