"""Offline regression tests for Gemini Developer API structured response schema adaptation."""

from __future__ import annotations

import enum
import json
import pathlib
from decimal import Decimal
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from uuid import uuid4

import pytest
from google import genai
from google.genai import models as genai_models
from google.genai import types as genai_types
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from backend.agents.framework.models import AgentFinalDecision
from backend.core.config import Settings
from backend.core.llm import (
    GeminiAgentModelClient,
    LLMConfigurationError,
    LLMInvocationError,
    LLMMessage,
    LLMToolDeclaration,
    _transform_response_schema_for_gemini,
    _validate_gemini_schema_meaningfulness,
    adapt_response_schema_for_gemini,
    adapt_tool_declaration_for_gemini,
)
from backend.core.openai_provider import adapt_response_schema_for_openai
from backend.core.openrouter_provider import adapt_response_schema_for_openrouter
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    Client,
    ExtractionMethod,
    GeminiExtractionOutput,
)
from backend.schemas.shared.enums import DocumentKind
from backend.services.document_extractors import GeminiDocumentExtractor
from backend.services.document_parsing import ParsedDocument, ParsedPage
from backend.services.document_validation import DocumentFormat


def _serialize_mldev_response_schema(adapted_schema: dict[str, Any]) -> dict[str, Any]:
    """Serialize adapted response_schema through google-genai's real mldev wire builder."""
    fake_api_client = genai.Client(api_key="AIzaFakeOfflineTestKeyOnly0000")._api_client
    cfg = genai_types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=adapted_schema,
        temperature=0.0,
    )
    body = genai_models._GenerateContentParameters_to_mldev(
        fake_api_client,
        {"model": "gemini-3.8-flash", "contents": "hi", "config": cfg},
    )
    rs = body["generationConfig"]["responseSchema"]
    return rs.model_dump(mode="json", by_alias=True, exclude_none=True)


def _assert_no_key_recursive(node: Any, forbidden: set[str], path: str = "$") -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            assert k not in forbidden, f"Forbidden key {k!r} found at {path}.{k}"
            _assert_no_key_recursive(v, forbidden, f"{path}.{k}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _assert_no_key_recursive(item, forbidden, f"{path}[{idx}]")


class _InvoiceCurrency(enum.StrEnum):
    INR = "INR"
    USD = "USD"


class _LineItemStrict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(description="Line description")
    quantity: int = Field(description="Item quantity")
    taxable_amount: Decimal = Field(description="Line taxable value")


class _PartyStrict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Legal entity name")
    gstin: str | None = Field(default=None, description="Optional GSTIN")


class _StrictNestedInvoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_number: str = Field(description="Tax invoice number")
    currency: _InvoiceCurrency = Field(description="Settlement currency")
    doc_tag: Literal["tax_invoice"] = "tax_invoice"
    supplier: _PartyStrict = Field(description="Supplier party block")
    buyer: _PartyStrict | None = Field(default=None, description="Optional buyer block")
    lines: list[_LineItemStrict] = Field(description="Ordered line items")
    grand_total: Decimal = Field(description="Invoice grand total")


def test_gemini_schema_repairs_extra_forbid_nested_arrays_enums_and_optional_fields() -> None:
    adapted, decoder = adapt_response_schema_for_gemini(_StrictNestedInvoice)
    assert decoder is None
    assert isinstance(adapted, dict)

    _assert_no_key_recursive(
        adapted,
        {
            "additionalProperties",
            "additional_properties",
            "$defs",
            "definitions",
            "$schema",
            "title",
        },
    )

    wire = _serialize_mldev_response_schema(adapted)
    _assert_no_key_recursive(
        wire,
        {"additionalProperties", "additional_properties", "$defs", "definitions"},
    )

    # Required fields preserved verbatim
    assert set(wire["required"]) == {
        "invoice_number",
        "currency",
        "supplier",
        "lines",
        "grand_total",
    }
    props = wire["properties"]

    # Enum + field description preserved
    assert props["currency"]["type"] == "STRING"
    assert props["currency"]["enum"] == ["INR", "USD"]
    assert props["currency"]["description"] == "Settlement currency"

    # String Literal const converted to string enum
    assert props["doc_tag"]["type"] == "STRING"
    assert props["doc_tag"]["enum"] == ["tax_invoice"]

    # Nested required object preserves properties, required, and wrapper description
    assert props["supplier"]["type"] == "OBJECT"
    assert props["supplier"]["description"] == "Supplier party block"
    assert props["supplier"]["required"] == ["name"]
    assert props["supplier"]["properties"]["gstin"]["nullable"] is True

    # Optional nested object preserves nullable=True and description
    assert props["buyer"]["type"] == "OBJECT"
    assert props["buyer"]["nullable"] is True
    assert props["buyer"]["description"] == "Optional buyer block"

    # Array of nested objects preserves items schema and required nested fields
    assert props["lines"]["type"] == "ARRAY"
    assert props["lines"]["items"]["type"] == "OBJECT"
    assert set(props["lines"]["items"]["required"]) == {"description", "quantity", "taxable_amount"}


async def test_gemini_agent_client_sends_clean_schema_and_keeps_strict_post_validation() -> None:
    captured: list[Any] = []

    class _FakeModels:
        async def generate_content(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "invoice_number": "INV-100",
                        "currency": "INR",
                        "doc_tag": "tax_invoice",
                        "supplier": {"name": "Supplier One", "gstin": None},
                        "buyer": None,
                        "lines": [{"description": "Paper", "quantity": 2, "taxable_amount": "500"}],
                        "grand_total": "590.00",
                        "unexpected_extra_field": "must_fail_pydantic",
                    }
                ),
                function_calls=None,
                usage_metadata=None,
            )

    class _FakeClient:
        def __init__(self) -> None:
            self.aio = SimpleNamespace(models=_FakeModels(), aclose=self._aclose)

        async def _aclose(self) -> None:
            return None

        def close(self) -> None:
            return None

    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="real",
        GEMINI_API_KEY=SecretStr("AIzaFakeOfflineTestKeyOnly0000"),
        GEMINI_MODEL="gemini-3.8-flash",
        _env_file=None,
    )
    client = GeminiAgentModelClient(cfg, client_factory=lambda _k: _FakeClient())

    with pytest.raises(LLMInvocationError) as err_info:
        await client.generate(
            system_instruction="Extract strictly.",
            messages=[LLMMessage(role="user", text="synthetic")],
            tools=[],
            response_schema=_StrictNestedInvoice,
        )
    assert err_info.value.error_category == "schema_validation"
    sent_cfg = captured[0]["config"]
    assert isinstance(sent_cfg.response_schema, dict)
    _assert_no_key_recursive(
        sent_cfg.response_schema, {"additionalProperties", "additional_properties"}
    )


def test_relay_agent_final_decision_and_extraction_schemas_serialize_cleanly() -> None:
    decision_schema, decision_decoder = adapt_response_schema_for_gemini(AgentFinalDecision)
    assert decision_decoder is not None
    decision_wire = _serialize_mldev_response_schema(decision_schema)
    _assert_no_key_recursive(decision_wire, {"additionalProperties", "additional_properties"})
    assert "summary" in decision_wire["required"]

    decoded = decision_decoder(
        {
            "status": "completed",
            "summary": "Monthly close verified",
            "confidence": 0.96,
            "data_entries": [{"key": "period", "value_json": '"2026-11"'}],
            "evidence_notes": ["Trial balance balanced"],
        }
    )
    validated_decision = AgentFinalDecision.model_validate(decoded)
    assert validated_decision.data == {"period": "2026-11"}

    extraction_schema, extraction_decoder = adapt_response_schema_for_gemini(GeminiExtractionOutput)
    assert extraction_decoder is None
    extraction_wire = _serialize_mldev_response_schema(extraction_schema)
    _assert_no_key_recursive(extraction_wire, {"additionalProperties", "additional_properties"})
    assert set(extraction_wire["required"]) == {"doc_type", "classification_confidence"}
    assert extraction_wire["properties"]["doc_type"]["enum"] == [
        item.value for item in BookkeepingDocType
    ]


async def test_gemini_document_extractor_uses_adapted_schema_and_validates_strictly() -> None:
    captured: list[Any] = []

    class _FakeModels:
        async def generate_content(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "doc_type": "other",
                        "classification_confidence": 0.91,
                        "invoice": None,
                        "expense": None,
                        "bank_statement": None,
                        "warnings": [],
                    }
                ),
                usage_metadata=None,
            )

    class _FakeClient:
        def __init__(self) -> None:
            self.aio = SimpleNamespace(models=_FakeModels(), aclose=self._aclose)

        async def _aclose(self) -> None:
            return None

        def close(self) -> None:
            return None

    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="real",
        GEMINI_API_KEY=SecretStr("AIzaFakeOfflineTestKeyOnly0000"),
        GEMINI_MODEL="gemini-3.8-flash",
        _env_file=None,
    )
    extractor = GeminiDocumentExtractor(cfg, client_factory=lambda _k: _FakeClient())
    parsed = ParsedDocument(
        format=DocumentFormat.pdf,
        page_count=1,
        extraction_method=ExtractionMethod.pdf_text,
        ocr_used=False,
        content_sha256="a" * 64,
        pages=(ParsedPage(1, "pdf_text", "Synthetic memo document.", None),),
    )
    doc = SimpleNamespace(
        id=uuid4(),
        kind=DocumentKind.other,
        original_filename="memo.pdf",
        content_type="application/pdf",
    )
    client_ctx = Client(
        id=uuid4(),
        name="Synthetic Co",
        gstin="29AAACB9999F1Z4",
        state_code="29",
        business_type="pvt_ltd",
        filing_frequency="monthly",
    )
    out = await extractor.extract(parsed, document=doc, client_context=client_ctx)  # type: ignore[arg-type]
    assert out.output.doc_type == BookkeepingDocType.other
    sent_schema = captured[0]["config"].response_schema
    assert isinstance(sent_schema, dict)
    _assert_no_key_recursive(sent_schema, {"additionalProperties", "additional_properties"})


def test_gemini_schema_fails_closed_on_unrepresentable_constructs() -> None:
    class _DynamicDictModel(BaseModel):
        metadata: dict[str, str]

    class _CyclicNode(BaseModel):
        label: str
        next_node: _CyclicNode | None = None

    class _ExclusiveConstraintModel(BaseModel):
        positive_qty: int = Field(gt=0)

    class _UniqueSetModel(BaseModel):
        tags: set[str]

    class _IntEnum(int, enum.Enum):
        ONE = 1
        TWO = 2

    class _IntEnumModel(BaseModel):
        num: _IntEnum

    class _IntLiteralModel(BaseModel):
        version: Literal[1]

    class _EmptyStrictModel(BaseModel):
        model_config = ConfigDict(extra="forbid")

    for unsupported_cls in (
        _DynamicDictModel,
        _CyclicNode,
        _ExclusiveConstraintModel,
        _UniqueSetModel,
        _IntEnumModel,
        _IntLiteralModel,
        _EmptyStrictModel,
    ):
        with pytest.raises(LLMConfigurationError):
            adapt_response_schema_for_gemini(unsupported_cls)


def test_openai_and_openrouter_schema_adapters_remain_strict_and_unaffected() -> None:
    oai_schema, oai_decoder = adapt_response_schema_for_openai(_StrictNestedInvoice)
    or_schema, or_decoder = adapt_response_schema_for_openrouter(_StrictNestedInvoice)
    assert oai_decoder is None
    assert or_decoder is None
    assert oai_schema.get("additionalProperties") is False
    assert or_schema.get("additionalProperties") is False
    assert oai_schema == or_schema


class _CatBranch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["cat"] = "cat"
    meows: int


class _DogBranch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["dog"] = "dog"
    barks: int


class _BirdBranch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["bird"] = "bird"
    chirps: int


class _NullableUnionsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opt_union: _CatBranch | _DogBranch | None = Field(default=None, description="Optional union")
    opt_discriminated_pet: (
        Annotated[_CatBranch | _DogBranch, Field(discriminator="kind")] | None
    ) = Field(default=None, description="Optional discriminated pet")
    nested_nullable_union: (
        Annotated[_CatBranch | _DogBranch, Field(discriminator="kind")] | _BirdBranch | None
    ) = Field(default=None, description="Nested nullable union")
    opt_multi_literal: Literal["alpha", "beta"] | None = None
    opt_single_literal: Literal["pinned"] | None = None
    opt_int: int | None = None
    req_nullable_str: str | None


def test_gemini_preserves_nullable_discriminated_and_nested_union_wire_schemas() -> None:
    adapted, decoder = adapt_response_schema_for_gemini(_NullableUnionsModel)
    assert decoder is None
    assert _validate_gemini_schema_meaningfulness(adapted) == []

    wire = _serialize_mldev_response_schema(adapted)
    assert _validate_gemini_schema_meaningfulness(wire) == []
    props = wire["properties"]

    # Optional[Union[Cat, Dog]] keeps both object branches and nullable=True
    assert props["opt_union"]["nullable"] is True
    assert props["opt_union"]["description"] == "Optional union"
    assert len(props["opt_union"]["anyOf"]) == 2
    assert {tuple(sorted(b["properties"].keys())) for b in props["opt_union"]["anyOf"]} == {
        ("kind", "meows"),
        ("barks", "kind"),
    }

    # Discriminated oneOf inside nullable outer field retains both branches (not collapsed!)
    assert props["opt_discriminated_pet"]["nullable"] is True
    assert props["opt_discriminated_pet"]["description"] == "Optional discriminated pet"
    assert len(props["opt_discriminated_pet"]["anyOf"]) == 2
    assert {
        tuple(sorted(b["properties"].keys())) for b in props["opt_discriminated_pet"]["anyOf"]
    } == {("kind", "meows"), ("barks", "kind")}

    # Nested nullable union preserves all 3 object branches + nullable=True
    assert props["nested_nullable_union"]["nullable"] is True
    assert len(props["nested_nullable_union"]["anyOf"]) == 3
    assert {
        tuple(sorted(b["properties"].keys())) for b in props["nested_nullable_union"]["anyOf"]
    } == {("kind", "meows"), ("barks", "kind"), ("chirps", "kind")}

    # Optional literals & nullable primitives keep exact types + nullable=True + required status
    assert props["opt_multi_literal"]["type"] == "STRING"
    assert props["opt_multi_literal"]["enum"] == ["alpha", "beta"]
    assert props["opt_multi_literal"]["nullable"] is True
    assert props["opt_single_literal"]["type"] == "STRING"
    assert props["opt_single_literal"]["enum"] == ["pinned"]
    assert props["opt_single_literal"]["nullable"] is True
    assert props["opt_int"]["type"] == "INTEGER"
    assert props["opt_int"]["nullable"] is True
    assert props["req_nullable_str"]["type"] == "STRING"
    assert props["req_nullable_str"]["nullable"] is True
    assert wire["required"] == ["req_nullable_str"]


def test_gemini_schema_rejects_degraded_constraintless_or_private_sdk_patterns() -> None:
    # No private google.genai._transformers usage in backend/core/llm.py
    llm_src = pathlib.Path("backend/core/llm.py").read_text(encoding="utf-8")
    assert "google.genai._transformers" not in llm_src
    assert "_transformers" not in llm_src

    # Degraded schema losing type/properties (bare nullable) must fail closed
    degraded = {
        "type": "object",
        "properties": {"broken": {"nullable": True}},
    }
    assert _validate_gemini_schema_meaningfulness(degraded)
    with pytest.raises(LLMConfigurationError):
        _transform_response_schema_for_gemini(degraded, schema_name="DegradedSchema")

    # Unsupported non-metadata sibling next to $ref must fail closed
    bad_ref_sibling = {
        "$defs": {"Inner": {"type": "object", "properties": {"a": {"type": "string"}}}},
        "type": "object",
        "properties": {
            "child": {
                "$ref": "#/$defs/Inner",
                "additionalProperties": True,
            }
        },
    }
    with pytest.raises(LLMConfigurationError):
        _transform_response_schema_for_gemini(bad_ref_sibling, schema_name="BadRefSibling")

    # Conflicting constraints alongside nested anyOf cannot be silently flattened
    bad_nested_union = {
        "type": "object",
        "properties": {
            "u": {
                "anyOf": [
                    {
                        "anyOf": [{"type": "string"}, {"type": "integer"}],
                        "minLength": 2,
                    },
                    {"type": "null"},
                ]
            }
        },
    }
    with pytest.raises(LLMConfigurationError):
        _transform_response_schema_for_gemini(bad_nested_union, schema_name="BadNestedUnion")


def test_gemini_tool_declarations_reject_unsafe_schema_keys() -> None:
    unsafe_gt_tool = LLMToolDeclaration(
        name="custom.gt_tool",
        description="Numeric exclusive bound",
        parameters_json_schema={
            "type": "object",
            "properties": {"amount": {"type": "integer", "exclusiveMinimum": 0}},
            "required": ["amount"],
        },
    )
    with pytest.raises(LLMConfigurationError):
        adapt_tool_declaration_for_gemini(unsafe_gt_tool)

    unsafe_set_tool = LLMToolDeclaration(
        name="custom.set_tool",
        description="Set constraint",
        parameters_json_schema={
            "type": "object",
            "properties": {
                "tags": {"type": "array", "items": {"type": "string"}, "uniqueItems": True}
            },
        },
    )
    with pytest.raises(LLMConfigurationError):
        adapt_tool_declaration_for_gemini(unsafe_set_tool)


async def test_gemini_agent_client_fail_closed_structured_and_tool_loop_behavior() -> None:
    class _SmallStrict(BaseModel):
        model_config = ConfigDict(extra="forbid")

        name: str
        total: Decimal

    valid_payload = {"name": "Northstar", "total": "2360.00"}

    def _make_client(response_obj: Any) -> GeminiAgentModelClient:
        class _Models:
            async def generate_content(self, **_kw: Any) -> Any:
                return response_obj

        fake = SimpleNamespace(
            aio=SimpleNamespace(models=_Models(), aclose=lambda: _async_noop()),
            close=lambda: None,
        )
        cfg = Settings(
            AUTH_MODE="dev",
            LLM_MODE="real",
            GEMINI_API_KEY=SecretStr("AIzaFakeOfflineTestKeyOnly0000"),
            GEMINI_MODEL="gemini-3.8-flash",
            _env_file=None,
        )
        return GeminiAgentModelClient(cfg, client_factory=lambda _k: fake)

    async def _async_noop() -> None:
        return None

    # 1. Valid structured JSON succeeds
    ok_res = await _make_client(
        SimpleNamespace(text=json.dumps(valid_payload), function_calls=None, usage_metadata=None)
    ).generate(
        system_instruction="sys",
        messages=[LLMMessage(role="user", text="hi")],
        tools=[],
        response_schema=_SmallStrict,
    )
    assert ok_res.structured_data == valid_payload

    # 2. Unambiguous ```json ... ``` fenced JSON succeeds and passes Pydantic validation
    fenced_res = await _make_client(
        SimpleNamespace(
            text=f"```json\n{json.dumps(valid_payload)}\n```",
            function_calls=None,
            usage_metadata=None,
        )
    ).generate(
        system_instruction="sys",
        messages=[LLMMessage(role="user", text="hi")],
        tools=[],
        response_schema=_SmallStrict,
    )
    assert fenced_res.structured_data == valid_payload

    # 3. Malformed text / prose / ambiguous non-json fence / empty text fail closed (malformed_json)
    for bad_text in (
        "Not JSON at all",
        "",
        'Here is output:\n```json\n{"name": "X", "total": "1"}\n```',
        '```python\n{"name": "X", "total": "1"}\n```',
    ):
        with pytest.raises(LLMInvocationError) as err_info:
            await _make_client(
                SimpleNamespace(text=bad_text, function_calls=None, usage_metadata=None)
            ).generate(
                system_instruction="sys",
                messages=[LLMMessage(role="user", text="hi")],
                tools=[],
                response_schema=_SmallStrict,
            )
        assert err_info.value.retryable is False
        assert err_info.value.error_category == "malformed_json"

    # 4. List JSON, scalar JSON, and missing required fields fail closed (schema_validation)
    for invalid_json_text in (
        '[{"name": "X", "total": "1"}]',
        '"plain string"',
        "42",
        "null",
        '{"name": "OnlyName"}',
    ):
        with pytest.raises(LLMInvocationError) as err_info:
            await _make_client(
                SimpleNamespace(text=invalid_json_text, function_calls=None, usage_metadata=None)
            ).generate(
                system_instruction="sys",
                messages=[LLMMessage(role="user", text="hi")],
                tools=[],
                response_schema=_SmallStrict,
            )
        assert err_info.value.retryable is False
        assert err_info.value.error_category == "schema_validation"

    # 5. Tool-enabled AgentLoop turn with response_schema=AgentFinalDecision preserves tool loop
    tool_decl = LLMToolDeclaration(
        name="bookkeeping.list_accounts",
        description="List accounts",
        parameters_json_schema={"type": "object", "properties": {}},
    )
    fc_turn = await _make_client(
        SimpleNamespace(
            text=None,
            function_calls=[SimpleNamespace(id="c1", name="bookkeeping.list_accounts", args={})],
            usage_metadata=None,
        )
    ).generate(
        system_instruction="sys",
        messages=[LLMMessage(role="user", text="hi")],
        tools=[tool_decl],
        response_schema=AgentFinalDecision,
    )
    assert len(fc_turn.tool_calls) == 1 and fc_turn.structured_data is None

    text_turn = await _make_client(
        SimpleNamespace(text="Working on step 1", function_calls=None, usage_metadata=None)
    ).generate(
        system_instruction="sys",
        messages=[LLMMessage(role="user", text="hi")],
        tools=[tool_decl],
        response_schema=AgentFinalDecision,
    )
    assert text_turn.text == "Working on step 1"
    assert text_turn.structured_data is None
