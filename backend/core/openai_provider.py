"""OpenAI Responses API provider adapter, strict schema helpers, and error classification."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from backend.core.config import Settings, get_settings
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
    _apply_tool_item_overrides,
    _BoundedAgentFinalDecisionSchema,
    _decode_bounded_agent_decision,
    execute_with_bounded_retries,
    extract_retry_after_seconds,
    format_pydantic_validation_error,
)

DEFAULT_AGENT_OPENAI_TIMEOUT_SECONDS = DEFAULT_LLM_TIMEOUT_SECONDS
DEFAULT_AGENT_OPENAI_MAX_RETRIES = DEFAULT_LLM_MAX_RETRIES
DEFAULT_AGENT_OPENAI_RETRY_BACKOFF_SECONDS = DEFAULT_LLM_RETRY_BACKOFF_SECONDS
DEFAULT_AGENT_OPENAI_MAX_BACKOFF_SECONDS = DEFAULT_LLM_MAX_BACKOFF_SECONDS
DEFAULT_AGENT_OPENAI_MAX_TOTAL_SECONDS = DEFAULT_LLM_MAX_TOTAL_SECONDS
DEFAULT_AGENT_OPENAI_RETRY_JITTER_RATIO = DEFAULT_LLM_RETRY_JITTER_RATIO
DEFAULT_AGENT_OPENAI_MAX_OUTPUT_TOKENS = DEFAULT_LLM_MAX_OUTPUT_TOKENS

_REASONING_PREFIXES: tuple[str, ...] = ("gpt-5", "gpt-6", "o1", "o3", "o4")


def model_supports_temperature(model_id: str) -> bool:
    """Omit sampling parameters on reasoning-generation OpenAI models (GPT-5/6, o-series)."""
    normalized = model_id.strip().lower()
    return not any(normalized.startswith(prefix) for prefix in _REASONING_PREFIXES)


def classify_openai_error(exc: Exception) -> LLMErrorClassification:
    """Normalize OpenAI SDK & transport errors into bounded retry classifications."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        return LLMErrorClassification(
            category="timeout", http_status=None, retryable=True, provider="openai"
        )
    if isinstance(exc, httpx.TransportError):
        return LLMErrorClassification(
            category="transport_error", http_status=None, retryable=True, provider="openai"
        )

    import openai

    if isinstance(exc, openai.APITimeoutError):
        return LLMErrorClassification(
            category="timeout", http_status=408, retryable=True, provider="openai"
        )
    if isinstance(exc, openai.APIConnectionError):
        return LLMErrorClassification(
            category="transport_error", http_status=None, retryable=True, provider="openai"
        )
    if isinstance(exc, openai.APIStatusError):
        status_code = getattr(exc, "status_code", None)
        http_status = status_code if isinstance(status_code, int) else None
        msg_lower = str(exc).lower()
        retry_after = extract_retry_after_seconds(exc)

        if http_status == 408:
            return LLMErrorClassification("timeout", 408, True, retry_after, provider="openai")
        if http_status == 429:
            return LLMErrorClassification("rate_limit", 429, True, retry_after, provider="openai")
        if http_status == 503:
            return LLMErrorClassification("unavailable", 503, True, retry_after, provider="openai")
        if http_status == 504:
            return LLMErrorClassification(
                "deadline_exceeded", 504, True, retry_after, provider="openai"
            )
        if http_status in (500, 502):
            return LLMErrorClassification(
                "server_error", http_status, True, retry_after, provider="openai"
            )
        if http_status == 401 or isinstance(exc, openai.AuthenticationError):
            return LLMErrorClassification(
                "invalid_credentials", http_status or 401, False, None, provider="openai"
            )
        if http_status == 403 or isinstance(exc, openai.PermissionDeniedError):
            return LLMErrorClassification(
                "permission_denied", http_status or 403, False, None, provider="openai"
            )
        if (
            http_status == 404
            or isinstance(exc, openai.NotFoundError)
            or (
                "model" in msg_lower and ("not found" in msg_lower or "does not exist" in msg_lower)
            )
        ):
            return LLMErrorClassification(
                "model_not_found", http_status or 404, False, None, provider="openai"
            )
        if "schema" in msg_lower or "additionalproperties" in msg_lower:
            return LLMErrorClassification(
                "unsupported_schema", http_status, False, None, provider="openai"
            )
        if http_status is not None and 400 <= http_status < 500:
            return LLMErrorClassification(
                "invalid_request", http_status, False, None, provider="openai"
            )
        return LLMErrorClassification("provider_error", http_status, False, None, provider="openai")

    return LLMErrorClassification(
        category="provider_error", http_status=None, retryable=False, provider="openai"
    )


def build_openai_client(
    api_key: str,
    *,
    timeout_seconds: float,
    client_factory: Callable[[str], Any] | None = None,
    disable_sdk_retries: bool = True,
) -> Any:
    """Construct AsyncOpenAI with explicit timeout and disabled SDK retry multiplication."""
    if client_factory is not None:
        return client_factory(api_key)
    from openai import AsyncOpenAI

    return AsyncOpenAI(
        api_key=api_key,
        timeout=max(1.0, float(timeout_seconds)),
        max_retries=0 if disable_sdk_retries else 2,
    )


async def _close_openai_client(client: Any) -> None:
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        outcome = close_fn()
        if asyncio.iscoroutine(outcome):
            await outcome


def extract_openai_usage_dict(response: Any) -> dict[str, int] | None:
    """Normalize OpenAI Responses API usage fields into RELAY canonical token counts."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    out: dict[str, int] = {}
    for src, dest in (
        ("input_tokens", "prompt_tokens"),
        ("output_tokens", "candidates_tokens"),
        ("total_tokens", "total_tokens"),
    ):
        val = getattr(usage, src, None)
        if isinstance(val, int):
            out[dest] = val
    return out or None


def _strictify_json_schema_for_openai(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize a raw JSON schema dictionary to obey OpenAI strict=True constraints."""
    from openai.lib._pydantic import _ensure_strict_json_schema

    cloned = copy.deepcopy(schema)
    cloned.pop("$schema", None)
    strictified = _ensure_strict_json_schema(cloned, path=(), root=cloned)
    return strictified


def find_non_strict_openai_schema_constructs(node: Any, path: str = "$") -> list[str]:
    """Verify adapted JSON schema satisfies OpenAI strict=True object/required invariants."""
    issues: list[str] = []
    if isinstance(node, dict):
        if node.get("type") == "object":
            if node.get("additionalProperties") is not False:
                ap = node.get("additionalProperties")
                issues.append(f"{path}: additionalProperties must be false (got {ap!r})")
            props = node.get("properties")
            if isinstance(props, dict):
                required = set(node.get("required") or [])
                missing = sorted(set(props.keys()) - required)
                if missing:
                    issues.append(f"{path}: properties missing from required: {missing}")
        for key, value in node.items():
            issues.extend(find_non_strict_openai_schema_constructs(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            issues.extend(find_non_strict_openai_schema_constructs(item, f"{path}[{idx}]"))
    return issues


def adapt_tool_declaration_for_openai(tool: LLMToolDeclaration) -> dict[str, Any]:
    """Convert an LLMToolDeclaration into an OpenAI Responses API strict function tool."""
    overridden = _apply_tool_item_overrides(tool.name, tool.parameters_json_schema)
    root_type = str(overridden.get("type") or "").lower()
    root_props = overridden.get("properties")
    if not overridden or (
        root_type == "object" and isinstance(root_props, dict) and not root_props
    ):
        parameters: dict[str, Any] = {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        }
    else:
        parameters = _strictify_json_schema_for_openai(overridden)

    issues = find_non_strict_openai_schema_constructs(parameters)
    if issues:
        raise LLMConfigurationError(
            f"Tool '{tool.name}' parameter schema is incompatible with OpenAI strict mode "
            f"({issues[0]})."
        )

    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": parameters,
        "strict": True,
    }


def adapt_response_schema_for_openai(
    response_schema: type[BaseModel],
) -> tuple[dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]] | None]:
    """Convert a Pydantic model to an OpenAI strict json_schema plus optional decoder."""
    from openai.lib._pydantic import to_strict_json_schema

    if (
        response_schema.__name__ == "AgentFinalDecision"
        and "data" in response_schema.model_fields
        and "evidence" in response_schema.model_fields
    ):
        strict_schema = to_strict_json_schema(_BoundedAgentFinalDecisionSchema)
        return strict_schema, _decode_bounded_agent_decision

    strict_schema = to_strict_json_schema(response_schema)
    issues = find_non_strict_openai_schema_constructs(strict_schema)
    if issues:
        raise LLMConfigurationError(
            f"Response schema '{response_schema.__name__}' is incompatible with OpenAI strict mode "
            f"({issues[0]})."
        )
    return strict_schema, None


def _build_responses_input_items(messages: list[LLMMessage]) -> list[dict[str, Any]]:
    """Convert canonical LLMMessage turns into OpenAI Responses API input items."""
    items: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "user":
            blocks: list[dict[str, Any]] = []
            if msg.text:
                blocks.append({"type": "input_text", "text": msg.text})
            for img in msg.images:
                b64 = base64.b64encode(img.data_bytes).decode("ascii")
                blocks.append(
                    {
                        "type": "input_image",
                        "image_url": f"data:{img.mime_type};base64,{b64}",
                        "detail": img.detail,
                    }
                )
            if blocks:
                items.append({"role": "user", "content": blocks})
        elif msg.role == "model":
            if msg.text:
                items.append({"role": "assistant", "content": msg.text})
            for tc in msg.tool_calls:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tc.id,
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments, sort_keys=True),
                    }
                )
        elif msg.role == "tool":
            for tr in msg.tool_responses:
                if not tr.call_id or not tr.call_id.strip():
                    raise LLMInvocationError(
                        f"Tool response for '{tr.name}' missing required call_id correlation.",
                        retryable=False,
                        error_category="invalid_tool_correlation",
                    )
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": tr.call_id,
                        "output": json.dumps(tr.response, sort_keys=True, default=str),
                    }
                )
    return items


def parse_openai_response(
    response: Any,
    *,
    settings: Settings | None = None,
    secrets_list: list[str] = (),  # type: ignore[assignment]
) -> tuple[str | None, list[LLMToolCall]]:
    """Extract validated text and tool calls from an OpenAI Response object."""
    err_obj = getattr(response, "error", None)
    if err_obj is not None:
        detail = sanitize_text(
            str(getattr(err_obj, "message", None) or err_obj),
            settings=settings,
            extra_secrets=secrets_list,
            max_len=240,
        )
        raise LLMInvocationError(
            f"OpenAI response contained error object ({detail}).",
            retryable=False,
            error_category="provider_error",
        )

    status = getattr(response, "status", None)
    if status == "incomplete":
        inc_details = getattr(response, "incomplete_details", None)
        reason = getattr(inc_details, "reason", None) or "incomplete"
        raise LLMInvocationError(
            f"OpenAI response was incomplete (reason={reason}).",
            retryable=False,
            error_category="incomplete_response",
        )
    if status in ("failed", "cancelled"):
        raise LLMInvocationError(
            f"OpenAI response ended with non-completed status '{status}'.",
            retryable=False,
            error_category="provider_error",
        )

    parsed_calls: list[LLMToolCall] = []
    seen_calls: dict[str, tuple[str, str]] = {}
    text_fragments: list[str] = []

    output_items = getattr(response, "output", None) or []
    for item in output_items:
        item_type = getattr(item, "type", None)
        if item_type == "refusal":
            refusal_msg = sanitize_text(
                str(getattr(item, "refusal", None) or "Model refused the request."),
                settings=settings,
                extra_secrets=secrets_list,
                max_len=240,
            )
            raise LLMInvocationError(
                f"OpenAI refused request: {refusal_msg}",
                retryable=False,
                error_category="refusal",
            )
        if item_type == "function_call":
            fc_name = str(getattr(item, "name", "") or "").strip()
            fc_id = str(getattr(item, "call_id", None) or getattr(item, "id", None) or "").strip()
            raw_args = getattr(item, "arguments", None)
            if not fc_name or not fc_id:
                raise LLMInvocationError(
                    "OpenAI function_call missing name or call_id.",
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
                        f"OpenAI function_call '{fc_name}' returned invalid JSON arguments.",
                        retryable=False,
                        error_category="malformed_function_arguments",
                    ) from exc
                if not isinstance(loaded_args, dict):
                    raise LLMInvocationError(
                        f"OpenAI function_call '{fc_name}' arguments must decode to a JSON object.",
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
                    f"OpenAI function_call '{fc_name}' returned unsupported arguments type.",
                    retryable=False,
                    error_category="malformed_function_arguments",
                )

            existing = seen_calls.get(fc_id)
            if existing is not None:
                if existing == (fc_name, canonical_args):
                    continue
                raise LLMInvocationError(
                    f"Conflicting duplicate OpenAI call_id '{fc_id}' for '{fc_name}'.",
                    retryable=False,
                    error_category="malformed_function_arguments",
                )
            seen_calls[fc_id] = (fc_name, canonical_args)
            parsed_calls.append(LLMToolCall(id=fc_id, name=fc_name, arguments=fc_args))
            continue

        if item_type == "message":
            content_blocks = getattr(item, "content", None) or []
            for block in content_blocks:
                block_type = getattr(block, "type", None)
                refusal_val = getattr(block, "refusal", None)
                if block_type == "refusal" or (
                    isinstance(refusal_val, str) and refusal_val.strip()
                ):
                    refusal_msg = sanitize_text(
                        str(refusal_val or "Model refused the request."),
                        settings=settings,
                        extra_secrets=secrets_list,
                        max_len=240,
                    )
                    raise LLMInvocationError(
                        f"OpenAI refused request: {refusal_msg}",
                        retryable=False,
                        error_category="refusal",
                    )
                text_val = getattr(block, "text", None)
                if isinstance(text_val, str) and text_val:
                    text_fragments.append(text_val)

    raw_text = "\n".join(text_fragments).strip() if text_fragments else None
    if not raw_text and not parsed_calls:
        fallback_text = getattr(response, "output_text", None)
        if isinstance(fallback_text, str) and fallback_text.strip():
            raw_text = fallback_text.strip()

    return raw_text, parsed_calls


class OpenAIAgentModelClient:
    """Official AsyncOpenAI Responses API wrapper matching AgentModelClient protocol."""

    handles_retries: bool = True

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client_factory: Callable[[str], Any] | None = None,
        timeout_seconds: float = DEFAULT_AGENT_OPENAI_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_AGENT_OPENAI_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_AGENT_OPENAI_RETRY_BACKOFF_SECONDS,
        max_backoff_seconds: float = DEFAULT_AGENT_OPENAI_MAX_BACKOFF_SECONDS,
        max_total_duration_seconds: float = DEFAULT_AGENT_OPENAI_MAX_TOTAL_SECONDS,
        retry_jitter_ratio: float = DEFAULT_AGENT_OPENAI_RETRY_JITTER_RATIO,
        jitter_fn: Callable[[float, float], float] | None = None,
        max_output_tokens: int = DEFAULT_AGENT_OPENAI_MAX_OUTPUT_TOKENS,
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

    async def __aenter__(self) -> OpenAIAgentModelClient:
        if self._owned_client is None:
            api_key, _model_id, _secrets = self._resolve_credentials()
            self._owned_client = build_openai_client(
                api_key,
                timeout_seconds=self._timeout_seconds,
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

    def _resolve_credentials(self) -> tuple[str, str, list[str]]:
        cfg = self._settings or get_settings()
        api_key = cfg.OPENAI_API_KEY.get_secret_value().strip() if cfg.OPENAI_API_KEY else ""
        model_id = cfg.OPENAI_MODEL.strip()
        if not api_key or not model_id:
            raise LLMConfigurationError(
                "Live OpenAI execution requires both OPENAI_API_KEY and OPENAI_MODEL."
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
        client = build_openai_client(
            api_key,
            timeout_seconds=self._timeout_seconds,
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
        api_key, model_id, secrets_list = self._resolve_credentials()
        input_items = _build_responses_input_items(messages)

        request_kwargs: dict[str, Any] = {
            "model": model_id,
            "instructions": system_instruction,
            "input": input_items,
            "max_output_tokens": self._max_output_tokens,
            "store": False,
        }
        if model_supports_temperature(model_id):
            request_kwargs["temperature"] = 0.0
        if tools:
            request_kwargs["tools"] = [adapt_tool_declaration_for_openai(tool) for tool in tools]

        schema_decoder: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        if response_schema is not None:
            adapted_schema, schema_decoder = adapt_response_schema_for_openai(response_schema)
            request_kwargs["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": response_schema.__name__,
                    "strict": True,
                    "schema": adapted_schema,
                }
            }

        async with self._use_client(api_key) as client:
            response, elapsed_ms = await execute_with_bounded_retries(
                lambda _attempt: client.responses.create(**request_kwargs),
                provider="openai",
                component="openai_agent",
                model_id=model_id,
                classify_error=classify_openai_error,
                build_failure=lambda _exc, cls, safe_msg: LLMInvocationError(
                    f"OpenAI agent model call failed [{cls.category}] ({safe_msg}).",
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

        raw_text, parsed_calls = parse_openai_response(
            response,
            settings=self._settings,
            secrets_list=secrets_list,
        )

        structured_data: dict[str, Any] | None = None
        if raw_text and not parsed_calls:
            try:
                loaded = json.loads(raw_text)
            except (ValueError, TypeError):
                if response_schema is not None:
                    raise LLMInvocationError(
                        "OpenAI structured response was not valid JSON.",
                        retryable=False,
                        error_category="malformed_json",
                    ) from None
                loaded = None
            if loaded is not None:
                if not isinstance(loaded, dict):
                    if response_schema is not None:
                        raise LLMInvocationError(
                            "OpenAI structured response must be a JSON object.",
                            retryable=False,
                            error_category="schema_validation",
                        )
                else:
                    if schema_decoder is not None:
                        loaded = schema_decoder(loaded)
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
                                f"OpenAI structured response failed validation: {safe_detail}",
                                retryable=False,
                                error_category="schema_validation",
                            ) from None
                    structured_data = loaded

        return LLMGenerationResult(
            text=raw_text,
            tool_calls=parsed_calls,
            structured_data=structured_data,
            llm_mode="real",
            provider="openai",
            model_id=model_id,
            token_usage=extract_openai_usage_dict(response) or {},
            latency_ms=elapsed_ms,
        )
