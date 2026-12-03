"""Shared Google GenAI SDK wrapper and deterministic fake LLM interface (CR-010)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.core.config import Settings, get_settings
from backend.core.errors import BadGatewayError, ServiceUnavailableError
from backend.core.events import collect_settings_secrets, sanitize_text

DEFAULT_AGENT_GEMINI_TIMEOUT_SECONDS = 45.0
DEFAULT_AGENT_GEMINI_MAX_RETRIES = 2
DEFAULT_AGENT_GEMINI_RETRY_BACKOFF_SECONDS = 0.5
DEFAULT_AGENT_GEMINI_MAX_OUTPUT_TOKENS = 4096
_TRANSIENT_HTTP_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})


class LLMConfigurationError(ServiceUnavailableError):
    """Raised when LLM_MODE=real lacks required GEMINI_API_KEY or verified GEMINI_MODEL."""


class LLMInvocationError(BadGatewayError):
    """Raised when an LLM provider request fails or returns unparseable output."""


class LLMToolDeclaration(BaseModel):
    """Function declaration exposed cleanly to Gemini or fake model planner."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=1000)
    parameters_json_schema: dict[str, Any] = Field(default_factory=dict)


class LLMToolCall(BaseModel):
    """Model-requested tool call to be intercepted by central Tool Executor."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)


class LLMToolResponse(BaseModel):
    """Sanitized tool execution output returned back to the model."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    call_id: str | None = None
    response: dict[str, Any] = Field(default_factory=dict)


class LLMMessage(BaseModel):
    """Structured turn history entry for tool-calling agent conversations."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["user", "model", "tool"]
    text: str | None = None
    tool_calls: list[LLMToolCall] = Field(default_factory=list)
    tool_responses: list[LLMToolResponse] = Field(default_factory=list)


class LLMGenerationResult(BaseModel):
    """Normalized single-turn output from fake or real Google GenAI model client."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str | None = None
    tool_calls: list[LLMToolCall] = Field(default_factory=list)
    structured_data: dict[str, Any] | None = None
    llm_mode: Literal["fake", "real"]
    model_id: str
    token_usage: dict[str, int] = Field(default_factory=dict)


class AgentModelClient(Protocol):
    """Protocol implemented by ScriptedFakeModelClient and GeminiAgentModelClient."""

    async def generate(
        self,
        *,
        system_instruction: str,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
        response_schema: type[BaseModel] | None = None,
    ) -> LLMGenerationResult: ...


def _is_transient_gemini_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, httpx.TransportError)):
        return True
    from google.genai import errors as genai_errors

    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if isinstance(code, int) and code in _TRANSIENT_HTTP_CODES:
            return True
    return False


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


def _extract_usage_dict(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return {}
    out: dict[str, int] = {}
    for src, dest in (
        ("prompt_token_count", "prompt_tokens"),
        ("candidates_token_count", "candidates_tokens"),
        ("total_token_count", "total_tokens"),
    ):
        val = getattr(usage, src, None)
        if isinstance(val, int):
            out[dest] = val
    return out


def _clean_json_schema_for_gemini(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip Pydantic metadata keys unsupported by Gemini JSON Schema subsets."""
    clean = dict(schema)
    clean.pop("title", None)
    clean.pop("$schema", None)
    clean.pop("additionalProperties", None)
    if "properties" in clean and isinstance(clean["properties"], dict):
        clean["properties"] = {
            k: _clean_json_schema_for_gemini(v) if isinstance(v, dict) else v
            for k, v in clean["properties"].items()
        }
    if "items" in clean and isinstance(clean["items"], dict):
        clean["items"] = _clean_json_schema_for_gemini(clean["items"])
    if "$defs" in clean and isinstance(clean["$defs"], dict):
        clean["$defs"] = {
            k: _clean_json_schema_for_gemini(v) if isinstance(v, dict) else v
            for k, v in clean["$defs"].items()
        }
    for combiner in ("anyOf", "oneOf", "allOf"):
        if combiner in clean and isinstance(clean[combiner], list):
            clean[combiner] = [
                _clean_json_schema_for_gemini(item) if isinstance(item, dict) else item
                for item in clean[combiner]
            ]
    return clean


class GeminiAgentModelClient:
    """Official google-genai async wrapper supporting tool declarations & disabled auto-exec."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client_factory: Callable[[str], Any] | None = None,
        timeout_seconds: float = DEFAULT_AGENT_GEMINI_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_AGENT_GEMINI_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_AGENT_GEMINI_RETRY_BACKOFF_SECONDS,
        max_output_tokens: int = DEFAULT_AGENT_GEMINI_MAX_OUTPUT_TOKENS,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_output_tokens = max_output_tokens
        self._sleep_fn = sleep_fn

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
        if self._client_factory is not None:
            client = self._client_factory(api_key)
        else:
            from google import genai

            client = genai.Client(api_key=api_key)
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

        contents: list[Any] = []
        for msg in messages:
            parts: list[Any] = []
            if msg.text:
                parts.append(genai_types.Part.from_text(text=msg.text))
            for tc in msg.tool_calls:
                parts.append(genai_types.Part.from_function_call(name=tc.name, args=tc.arguments))
            for tr in msg.tool_responses:
                parts.append(
                    genai_types.Part.from_function_response(name=tr.name, response=tr.response)
                )
            role = "user" if msg.role in ("user", "tool") else "model"
            contents.append(genai_types.Content(role=role, parts=parts))

        sdk_tools: list[Any] | None = None
        if tools:
            declarations = [
                genai_types.FunctionDeclaration(
                    name=tool.name,
                    description=tool.description,
                    parameters_json_schema=_clean_json_schema_for_gemini(
                        tool.parameters_json_schema
                    ),
                )
                for tool in tools
            ]
            sdk_tools = [genai_types.Tool(function_declarations=declarations)]

        config_kwargs: dict[str, Any] = {
            "system_instruction": system_instruction,
            "temperature": 0.0,
            "max_output_tokens": self._max_output_tokens,
            "automatic_function_calling": genai_types.AutomaticFunctionCallingConfig(disable=True),
        }
        if sdk_tools is not None:
            config_kwargs["tools"] = sdk_tools
        if response_schema is not None and not tools:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_schema"] = response_schema

        config = genai_types.GenerateContentConfig(**config_kwargs)

        response: Any = None
        last_exc: Exception | None = None
        async with self._use_client(api_key) as client:
            for attempt in range(self._max_retries + 1):
                try:
                    response = await asyncio.wait_for(
                        client.aio.models.generate_content(
                            model=model_id,
                            contents=contents,
                            config=config,
                        ),
                        timeout=self._timeout_seconds,
                    )
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    if attempt < self._max_retries and _is_transient_gemini_error(exc):
                        await self._sleep_fn(self._retry_backoff_seconds * (2**attempt))
                        continue
                    safe_msg = sanitize_text(
                        str(exc) or exc.__class__.__name__,
                        settings=self._settings,
                        extra_secrets=secrets_list,
                        max_len=280,
                    )
                    raise LLMInvocationError(
                        f"Gemini agent model call failed ({safe_msg})."
                    ) from None

        if response is None:
            safe_msg = sanitize_text(
                str(last_exc) if last_exc else "empty response",
                settings=self._settings,
                extra_secrets=secrets_list,
                max_len=280,
            )
            raise LLMInvocationError(f"Gemini agent model call failed ({safe_msg}).")

        raw_calls = getattr(response, "function_calls", None) or []
        parsed_calls: list[LLMToolCall] = []
        for idx, fc in enumerate(raw_calls):
            fc_name = str(getattr(fc, "name", "") or "").strip()
            fc_args = dict(getattr(fc, "args", None) or {})
            fc_id = str(getattr(fc, "id", None) or f"call_{idx + 1}")
            if fc_name:
                parsed_calls.append(LLMToolCall(id=fc_id, name=fc_name, arguments=fc_args))

        raw_text = (getattr(response, "text", None) or "").strip() or None
        structured_data: dict[str, Any] | None = None
        if raw_text and not parsed_calls:
            with suppress(ValueError, TypeError):
                loaded = json.loads(raw_text)
                if isinstance(loaded, dict):
                    if response_schema is not None:
                        try:
                            response_schema.model_validate(loaded)
                        except ValidationError as exc:
                            raise LLMInvocationError(
                                f"Gemini structured response failed validation: {exc.errors()[0]}"
                            ) from None
                    structured_data = loaded

        return LLMGenerationResult(
            text=raw_text,
            tool_calls=parsed_calls,
            structured_data=structured_data,
            llm_mode="real",
            model_id=model_id,
            token_usage=_extract_usage_dict(response),
        )


FakeTurnHandler = Callable[
    [int, list[LLMMessage], list[LLMToolDeclaration]],
    LLMGenerationResult | Exception | Awaitable[LLMGenerationResult | Exception],
]


class ScriptedFakeModelClient:
    """Deterministic fake AgentModelClient used when LLM_MODE=fake or in automated tests."""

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
) -> AgentModelClient:
    """Select real Gemini or fake AgentModelClient strictly honoring LLM_MODE."""
    cfg = settings or get_settings()
    if model_client is not None:
        return model_client
    if cfg.LLM_MODE == "fake":
        if default_fake_client is not None:
            return default_fake_client
        return ScriptedFakeModelClient()
    return GeminiAgentModelClient(cfg)
