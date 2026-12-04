"""OpenRouter Chat Completions API provider adapter, schema helpers, and error classification."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from backend.core.config import DEFAULT_OPENROUTER_BASE_URL, Settings, get_settings
from backend.core.events import collect_settings_secrets, sanitize_text
from backend.core.llm import (
    DEFAULT_LLM_MAX_BACKOFF_SECONDS,
    DEFAULT_LLM_MAX_OUTPUT_TOKENS,
    DEFAULT_LLM_MAX_RETRIES,
    DEFAULT_LLM_MAX_TOTAL_SECONDS,
    DEFAULT_LLM_RETRY_BACKOFF_SECONDS,
    DEFAULT_LLM_RETRY_JITTER_RATIO,
    DEFAULT_LLM_TIMEOUT_SECONDS,
    LLMConfigurationError,
    LLMErrorClassification,
    LLMGenerationResult,
    LLMInvocationError,
    LLMMessage,
    LLMToolCall,
    LLMToolDeclaration,
    execute_with_bounded_retries,
    extract_retry_after_seconds,
    format_pydantic_validation_error,
    strip_markdown_json_fences,
)
from backend.core.openai_provider import (
    _close_openai_client,
    adapt_response_schema_for_openai,
    adapt_tool_declaration_for_openai,
)

DEFAULT_OPENROUTER_TIMEOUT_SECONDS = DEFAULT_LLM_TIMEOUT_SECONDS
DEFAULT_OPENROUTER_MAX_RETRIES = DEFAULT_LLM_MAX_RETRIES
DEFAULT_OPENROUTER_RETRY_BACKOFF_SECONDS = DEFAULT_LLM_RETRY_BACKOFF_SECONDS
DEFAULT_OPENROUTER_MAX_BACKOFF_SECONDS = DEFAULT_LLM_MAX_BACKOFF_SECONDS
DEFAULT_OPENROUTER_MAX_TOTAL_SECONDS = DEFAULT_LLM_MAX_TOTAL_SECONDS
DEFAULT_OPENROUTER_RETRY_JITTER_RATIO = DEFAULT_LLM_RETRY_JITTER_RATIO
DEFAULT_OPENROUTER_MAX_OUTPUT_TOKENS = DEFAULT_LLM_MAX_OUTPUT_TOKENS
OPENROUTER_RANDOM_ROUTER_SLUG = "openrouter/free"


def validate_openrouter_explicit_model(
    model_id: str,
    *,
    disallow_random_router: bool = True,
) -> str:
    """Validate that an explicit OpenRouter model ID is set (rejecting random routing in evals)."""
    cleaned = model_id.strip()
    if not cleaned:
        raise LLMConfigurationError("OpenRouter requires an explicit OPENROUTER_MODEL.")
    if disallow_random_router and cleaned.lower() == OPENROUTER_RANDOM_ROUTER_SLUG:
        raise LLMConfigurationError(
            "Automatic random router 'openrouter/free' is disallowed; configure an explicit model."
        )
    return cleaned


def classify_openrouter_error(exc: Exception) -> LLMErrorClassification:
    """Normalize OpenRouter SDK & transport errors into bounded retry classifications."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        return LLMErrorClassification(
            category="timeout", http_status=None, retryable=True, provider="openrouter"
        )
    if isinstance(exc, httpx.TransportError):
        return LLMErrorClassification(
            category="transport_error", http_status=None, retryable=True, provider="openrouter"
        )

    import openai

    if isinstance(exc, openai.APITimeoutError):
        return LLMErrorClassification(
            category="timeout", http_status=408, retryable=True, provider="openrouter"
        )
    if isinstance(exc, openai.APIConnectionError):
        return LLMErrorClassification(
            category="transport_error", http_status=None, retryable=True, provider="openrouter"
        )
    if isinstance(exc, openai.APIStatusError):
        status_code = getattr(exc, "status_code", None)
        http_status = status_code if isinstance(status_code, int) else None
        msg_lower = str(exc).lower()
        retry_after = extract_retry_after_seconds(exc)

        if http_status == 402:
            return LLMErrorClassification(
                "billing_or_credits_exhausted", 402, False, None, provider="openrouter"
            )
        if http_status == 408:
            return LLMErrorClassification("timeout", 408, True, retry_after, provider="openrouter")
        if http_status == 429:
            return LLMErrorClassification(
                "rate_limit", 429, True, retry_after, provider="openrouter"
            )
        if http_status == 503:
            return LLMErrorClassification(
                "unavailable", 503, True, retry_after, provider="openrouter"
            )
        if http_status == 504:
            return LLMErrorClassification(
                "deadline_exceeded", 504, True, retry_after, provider="openrouter"
            )
        if http_status in (500, 502):
            return LLMErrorClassification(
                "server_error", http_status, True, retry_after, provider="openrouter"
            )
        if http_status == 401 or isinstance(exc, openai.AuthenticationError):
            return LLMErrorClassification(
                "invalid_credentials", http_status or 401, False, None, provider="openrouter"
            )
        if http_status == 403 or isinstance(exc, openai.PermissionDeniedError):
            return LLMErrorClassification(
                "permission_denied", http_status or 403, False, None, provider="openrouter"
            )
        if (
            http_status == 404
            or isinstance(exc, openai.NotFoundError)
            or (
                "model" in msg_lower
                and ("not found" in msg_lower or "no endpoints found" in msg_lower)
            )
        ):
            return LLMErrorClassification(
                "model_not_found", http_status or 404, False, None, provider="openrouter"
            )
        if "schema" in msg_lower or "response_format" in msg_lower:
            return LLMErrorClassification(
                "unsupported_schema", http_status, False, None, provider="openrouter"
            )
        if http_status is not None and 400 <= http_status < 500:
            return LLMErrorClassification(
                "invalid_request", http_status, False, None, provider="openrouter"
            )
        return LLMErrorClassification(
            "provider_error", http_status, False, None, provider="openrouter"
        )

    return LLMErrorClassification(
        category="provider_error", http_status=None, retryable=False, provider="openrouter"
    )


def _build_openrouter_headers(settings: Settings | None) -> dict[str, str]:
    headers: dict[str, str] = {}
    if settings is None:
        return headers
    referer = settings.OPENROUTER_HTTP_REFERER.strip()
    title = settings.OPENROUTER_APP_TITLE.strip()
    if referer:
        headers["HTTP-Referer"] = referer
    if title:
        headers["X-Title"] = title
    return headers


def build_openrouter_client(
    api_key: str,
    *,
    base_url: str = DEFAULT_OPENROUTER_BASE_URL,
    timeout_seconds: float,
    default_headers: dict[str, str] | None = None,
    client_factory: Callable[[str], Any] | None = None,
    disable_sdk_retries: bool = True,
) -> Any:
    """Construct AsyncOpenAI targeting OpenRouter with disabled SDK retry multiplication."""
    if client_factory is not None:
        return client_factory(api_key)
    from openai import AsyncOpenAI

    kwargs: dict[str, Any] = {
        "api_key": api_key,
        "base_url": base_url.strip() or DEFAULT_OPENROUTER_BASE_URL,
        "timeout": max(1.0, float(timeout_seconds)),
        "max_retries": 0 if disable_sdk_retries else 2,
    }
    if default_headers:
        kwargs["default_headers"] = default_headers
    return AsyncOpenAI(**kwargs)


def extract_openrouter_usage_dict(response: Any) -> dict[str, int] | None:
    """Normalize Chat Completions token counts into RELAY canonical usage keys."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    out: dict[str, int] = {}
    for src, dest in (
        ("prompt_tokens", "prompt_tokens"),
        ("completion_tokens", "candidates_tokens"),
        ("total_tokens", "total_tokens"),
    ):
        val = getattr(usage, src, None)
        if isinstance(val, int):
            out[dest] = val
    return out or None


def adapt_tool_declaration_for_openrouter(tool: LLMToolDeclaration) -> dict[str, Any]:
    """Convert an LLMToolDeclaration into an OpenRouter Chat Completions function tool."""
    responses_tool = adapt_tool_declaration_for_openai(tool)
    return {
        "type": "function",
        "function": {
            "name": responses_tool["name"],
            "description": responses_tool["description"],
            "parameters": responses_tool["parameters"],
            "strict": True,
        },
    }


def adapt_response_schema_for_openrouter(
    response_schema: type[BaseModel],
) -> tuple[dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]] | None]:
    """Convert a Pydantic model into an OpenRouter Chat Completions json_schema payload."""
    return adapt_response_schema_for_openai(response_schema)


def _build_openrouter_chat_messages(
    *,
    system_instruction: str,
    messages: list[LLMMessage],
) -> list[dict[str, Any]]:
    """Convert canonical RELAY conversation history to Chat Completions message list."""
    out: list[dict[str, Any]] = []
    if system_instruction.strip():
        out.append({"role": "system", "content": system_instruction})

    for msg in messages:
        if msg.role == "user":
            if msg.images:
                blocks: list[dict[str, Any]] = []
                if msg.text:
                    blocks.append({"type": "text", "text": msg.text})
                for img in msg.images:
                    b64 = base64.b64encode(img.data_bytes).decode("ascii")
                    blocks.append(
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{img.mime_type};base64,{b64}",
                                "detail": img.detail,
                            },
                        }
                    )
                out.append({"role": "user", "content": blocks})
            elif msg.text is not None:
                out.append({"role": "user", "content": msg.text})
        elif msg.role == "model":
            assistant_msg: dict[str, Any] = {"role": "assistant"}
            if msg.tool_calls:
                assistant_msg["content"] = msg.text or None
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, sort_keys=True),
                        },
                    }
                    for tc in msg.tool_calls
                ]
            else:
                assistant_msg["content"] = msg.text or ""
            out.append(assistant_msg)
        elif msg.role == "tool":
            for tr in msg.tool_responses:
                if not tr.call_id or not tr.call_id.strip():
                    raise LLMInvocationError(
                        f"Tool response for '{tr.name}' missing required call_id correlation.",
                        retryable=False,
                        error_category="invalid_tool_correlation",
                    )
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": tr.call_id,
                        "content": json.dumps(tr.response, sort_keys=True, default=str),
                    }
                )
    return out


def _extract_message_text(content: Any) -> str | None:
    if isinstance(content, str):
        return content.strip() or None
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                text_val = getattr(item, "text", None)
                if isinstance(text_val, str):
                    parts.append(text_val)
        joined = "\n".join(parts).strip()
        return joined or None
    return None


def parse_openrouter_chat_response(
    response: Any,
    *,
    settings: Settings | None = None,
    secrets_list: list[str] | tuple[str, ...] = (),
) -> tuple[str | None, list[LLMToolCall]]:
    """Extract validated assistant text and tool calls from Chat Completions payload."""
    err_obj = getattr(response, "error", None)
    if err_obj is not None:
        detail = sanitize_text(
            str(getattr(err_obj, "message", None) or err_obj),
            settings=settings,
            extra_secrets=secrets_list,
            max_len=240,
        )
        raise LLMInvocationError(
            f"OpenRouter response contained inline error ({detail}).",
            retryable=False,
            error_category="provider_error",
        )

    choices = getattr(response, "choices", None) or []
    if not choices:
        raise LLMInvocationError(
            "OpenRouter returned empty choices list.",
            retryable=False,
            error_category="empty_output",
        )

    first = choices[0]
    finish_reason = str(getattr(first, "finish_reason", None) or "").strip().lower()
    if finish_reason == "length":
        raise LLMInvocationError(
            "OpenRouter response truncated due to max token limit (finish_reason=length).",
            retryable=False,
            error_category="incomplete_response",
        )
    if finish_reason == "content_filter":
        raise LLMInvocationError(
            "OpenRouter refused response (finish_reason=content_filter).",
            retryable=False,
            error_category="refusal",
        )

    message = getattr(first, "message", None)
    if message is None:
        raise LLMInvocationError(
            "OpenRouter choice missing assistant message.",
            retryable=False,
            error_category="empty_output",
        )

    refusal_val = getattr(message, "refusal", None)
    if isinstance(refusal_val, str) and refusal_val.strip():
        safe_ref = sanitize_text(
            refusal_val, settings=settings, extra_secrets=secrets_list, max_len=240
        )
        raise LLMInvocationError(
            f"OpenRouter refused request: {safe_ref}",
            retryable=False,
            error_category="refusal",
        )

    parsed_calls: list[LLMToolCall] = []
    seen_calls: dict[str, tuple[str, str]] = {}
    raw_tool_calls = getattr(message, "tool_calls", None) or []
    for tc in raw_tool_calls:
        tc_id = str(getattr(tc, "id", None) or "").strip()
        func = getattr(tc, "function", None)
        fc_name = str(getattr(func, "name", "") or "").strip()
        raw_args = getattr(func, "arguments", None)
        if not tc_id or not fc_name:
            raise LLMInvocationError(
                "OpenRouter tool_call missing id or function name.",
                retryable=False,
                error_category="malformed_function_arguments",
            )
        if isinstance(raw_args, dict):
            fc_args = raw_args
            canonical_args = json.dumps(fc_args, sort_keys=True)
        elif isinstance(raw_args, str):
            try:
                loaded_args = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError as exc:
                raise LLMInvocationError(
                    f"OpenRouter tool_call '{fc_name}' returned invalid JSON arguments.",
                    retryable=False,
                    error_category="malformed_function_arguments",
                ) from exc
            if not isinstance(loaded_args, dict):
                raise LLMInvocationError(
                    f"OpenRouter tool_call '{fc_name}' arguments must decode to a JSON object.",
                    retryable=False,
                    error_category="malformed_function_arguments",
                )
            fc_args = loaded_args
            canonical_args = json.dumps(fc_args, sort_keys=True)
        elif raw_args is None:
            fc_args = {}
            canonical_args = "{}"
        else:
            raise LLMInvocationError(
                f"OpenRouter tool_call '{fc_name}' returned unsupported arguments type.",
                retryable=False,
                error_category="malformed_function_arguments",
            )

        existing = seen_calls.get(tc_id)
        if existing is not None:
            if existing == (fc_name, canonical_args):
                continue
            raise LLMInvocationError(
                f"Conflicting duplicate OpenRouter tool_call id '{tc_id}'.",
                retryable=False,
                error_category="malformed_function_arguments",
            )
        seen_calls[tc_id] = (fc_name, canonical_args)
        parsed_calls.append(LLMToolCall(id=tc_id, name=fc_name, arguments=fc_args))

    raw_text = _extract_message_text(getattr(message, "content", None))
    return raw_text, parsed_calls


class OpenRouterAgentModelClient:
    """Isolated OpenAI-SDK Chat Completions adapter targeting OpenRouter."""

    handles_retries: bool = True

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client_factory: Callable[[str], Any] | None = None,
        timeout_seconds: float = DEFAULT_OPENROUTER_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_OPENROUTER_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_OPENROUTER_RETRY_BACKOFF_SECONDS,
        max_backoff_seconds: float = DEFAULT_OPENROUTER_MAX_BACKOFF_SECONDS,
        max_total_duration_seconds: float = DEFAULT_OPENROUTER_MAX_TOTAL_SECONDS,
        retry_jitter_ratio: float = DEFAULT_OPENROUTER_RETRY_JITTER_RATIO,
        jitter_fn: Callable[[float, float], float] | None = None,
        max_output_tokens: int = DEFAULT_OPENROUTER_MAX_OUTPUT_TOKENS,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        correlation_id: str | None = None,
        require_parameters: bool = False,
        disallow_random_router: bool = True,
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
        self._require_parameters = require_parameters
        self._disallow_random_router = disallow_random_router
        self._owned_client: Any = None

    async def __aenter__(self) -> OpenRouterAgentModelClient:
        if self._owned_client is None:
            api_key, _model_id, base_url, headers, _secrets = self._resolve_credentials()
            self._owned_client = build_openrouter_client(
                api_key,
                base_url=base_url,
                timeout_seconds=self._timeout_seconds,
                default_headers=headers,
                client_factory=self._client_factory,
            )
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owned_client is not None:
            client = self._owned_client
            self._owned_client = None
            await _close_openai_client(client)

    def _resolve_credentials(self) -> tuple[str, str, str, dict[str, str], list[str]]:
        cfg = self._settings or get_settings()
        api_key = (
            cfg.OPENROUTER_API_KEY.get_secret_value().strip() if cfg.OPENROUTER_API_KEY else ""
        )
        raw_model = cfg.OPENROUTER_MODEL.strip()
        base_url = cfg.OPENROUTER_BASE_URL.strip() or DEFAULT_OPENROUTER_BASE_URL
        if not api_key or not raw_model:
            raise LLMConfigurationError(
                "Live OpenRouter execution requires both OPENROUTER_API_KEY and OPENROUTER_MODEL."
            )
        if not base_url.startswith(("https://", "http://")):
            raise LLMConfigurationError("OPENROUTER_BASE_URL must start with https:// or http://.")
        model_id = validate_openrouter_explicit_model(
            raw_model, disallow_random_router=self._disallow_random_router
        )
        collected = collect_settings_secrets(cfg)
        if api_key not in collected:
            collected.append(api_key)
        return api_key, model_id, base_url, _build_openrouter_headers(cfg), collected

    @asynccontextmanager
    async def _use_client(
        self, api_key: str, base_url: str, headers: dict[str, str]
    ) -> AsyncIterator[Any]:
        if self._owned_client is not None:
            yield self._owned_client
            return
        client = build_openrouter_client(
            api_key,
            base_url=base_url,
            timeout_seconds=self._timeout_seconds,
            default_headers=headers,
            client_factory=self._client_factory,
        )
        try:
            yield client
        finally:
            with suppress(Exception):
                await asyncio.shield(_close_openai_client(client))

    async def generate(
        self,
        *,
        system_instruction: str,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
        response_schema: type[BaseModel] | None = None,
    ) -> LLMGenerationResult:
        api_key, model_id, base_url, headers, secrets_list = self._resolve_credentials()
        chat_messages = _build_openrouter_chat_messages(
            system_instruction=system_instruction,
            messages=messages,
        )

        request_kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": chat_messages,
            "temperature": 0.0,
            "max_tokens": self._max_output_tokens,
        }
        if tools:
            request_kwargs["tools"] = [adapt_tool_declaration_for_openrouter(t) for t in tools]
        if self._require_parameters:
            request_kwargs["extra_body"] = {"provider": {"require_parameters": True}}

        schema_decoder: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        if response_schema is not None and not tools:
            adapted_schema, schema_decoder = adapt_response_schema_for_openrouter(response_schema)
            request_kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": response_schema.__name__,
                    "strict": True,
                    "schema": adapted_schema,
                },
            }

        async with self._use_client(api_key, base_url, headers) as client:
            response, elapsed_ms = await execute_with_bounded_retries(
                lambda _attempt: client.chat.completions.create(**request_kwargs),
                provider="openrouter",
                component="openrouter_agent",
                model_id=model_id,
                classify_error=classify_openrouter_error,
                build_failure=lambda _exc, cls, safe_msg: LLMInvocationError(
                    f"OpenRouter agent model call failed [{cls.category}] ({safe_msg}).",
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

        raw_text, parsed_calls = parse_openrouter_chat_response(
            response,
            settings=self._settings,
            secrets_list=secrets_list,
        )

        structured_data: dict[str, Any] | None = None
        if raw_text and not parsed_calls:
            candidate_json = strip_markdown_json_fences(raw_text)
            try:
                loaded = json.loads(candidate_json)
            except (ValueError, TypeError):
                if response_schema is not None and not tools:
                    raise LLMInvocationError(
                        "OpenRouter structured response was not valid JSON.",
                        retryable=False,
                        error_category="malformed_json",
                    ) from None
                loaded = None
            if loaded is not None:
                if not isinstance(loaded, dict):
                    if response_schema is not None and not tools:
                        raise LLMInvocationError(
                            "OpenRouter structured response must be a JSON object.",
                            retryable=False,
                            error_category="schema_validation",
                        )
                else:
                    if schema_decoder is not None:
                        loaded = schema_decoder(loaded)
                    elif response_schema is not None and (
                        "data_entries" in loaded or "evidence_notes" in loaded
                    ):
                        from backend.core.llm import _decode_bounded_agent_decision

                        loaded = _decode_bounded_agent_decision(loaded)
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
                                f"OpenRouter structured response failed validation: {safe_detail}",
                                retryable=False,
                                error_category="schema_validation",
                            ) from None
                    structured_data = loaded

        resolved_model = str(getattr(response, "model", None) or "").strip() or model_id
        return LLMGenerationResult(
            text=raw_text,
            tool_calls=parsed_calls,
            structured_data=structured_data,
            llm_mode="real",
            provider="openrouter",
            model_id=resolved_model,
            token_usage=extract_openrouter_usage_dict(response) or {},
            latency_ms=elapsed_ms,
        )
