"""Bounded opt-in evaluation & live smoke probe across RELAY LLM providers."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Literal
from uuid import UUID

from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict

from backend.agents.framework.models import AgentFinalDecision
from backend.core.config import Settings, get_settings
from backend.core.llm import (
    AgentModelClient,
    GeminiAgentModelClient,
    LLMImageInput,
    LLMMessage,
    LLMToolDeclaration,
    resolve_llm_provider,
)
from backend.core.logging import redact_secrets
from backend.core.openai_provider import OpenAIAgentModelClient
from backend.core.openrouter_provider import (
    OpenRouterAgentModelClient,
    validate_openrouter_explicit_model,
)
from backend.rules.bookkeeping.validation import validate_extracted_document
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.bookkeeping import Client, ExtractionMethod, RawExtractionProviderResult
from backend.schemas.shared.enums import DocumentKind
from backend.services.document_extractors import (
    DocumentExtractor,
    GeminiDocumentExtractor,
    OpenAIDocumentExtractor,
    OpenRouterDocumentExtractor,
)
from backend.services.document_parsing import ParsedDocument, ParsedPage
from backend.services.document_validation import DocumentFormat
from backend.tools.framework.registry import discover_tools

_SYNTHETIC_CLIENT_ID = UUID("99999999-9999-4999-8999-999999999999")
_SYNTHETIC_DOC_ID = UUID("88888888-8888-4888-8888-888888888888")
_RELAY_EVAL_TOOL_NAMES: tuple[str, ...] = (
    "bookkeeping.list_accounts",
    "bookkeeping.get_trial_balance",
    "tax.get_gst_readiness",
)


class _SyntheticInvoiceSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor_name: str
    invoice_number: str
    invoice_date: str
    taxable_amount: Decimal
    gst_amount: Decimal
    grand_total: Decimal


_ESTIMATED_RATES_PER_1M: dict[str, tuple[Decimal, Decimal]] = {
    "gpt-5.4-mini": (Decimal("0.75"), Decimal("4.50")),
    "gpt-6.2-sol": (Decimal("2.00"), Decimal("10.00")),
    "gpt-4.1": (Decimal("2.00"), Decimal("8.00")),
}


@dataclass(frozen=True)
class ProviderProbeOutcome:
    provider: str
    capability: str
    passed: bool
    classification: str
    attempts: int
    elapsed_seconds: float
    token_usage: dict[str, int]
    estimated_cost_usd: str | None
    detail: str


def estimate_cost_usd(model_id: str, token_usage: dict[str, int]) -> str | None:
    """Return advisory USD cost string when list pricing is known for model_id."""
    rates = _ESTIMATED_RATES_PER_1M.get(model_id.strip().lower())
    if rates is None or not token_usage:
        return None
    in_tokens = Decimal(token_usage.get("prompt_tokens", 0))
    out_tokens = Decimal(token_usage.get("candidates_tokens", 0))
    in_cost = (in_tokens / Decimal(1_000_000)) * rates[0]
    out_cost = (out_tokens / Decimal(1_000_000)) * rates[1]
    return f"{(in_cost + out_cost).quantize(Decimal('0.000001'))}"


def _valid_gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def build_synthetic_eval_fixtures() -> tuple[Client, Any, ParsedDocument, ParsedDocument]:
    """Create 100% synthetic evaluation client, doc metadata, text PDF, and PNG invoice."""
    supplier_gstin = _valid_gstin("29AAACV1234F1Z")
    buyer_gstin = _valid_gstin("29AAACS9999B1Z")
    client_ctx = Client(
        id=_SYNTHETIC_CLIENT_ID,
        name="Synthetic Evaluation Traders Pvt Ltd",
        gstin=buyer_gstin,
        state_code="29",
        business_type="pvt_ltd",
        filing_frequency="monthly",
    )
    invoice_text = (
        "TAX INVOICE (SYNTHETIC EVALUATION FIXTURE)\n"
        "Supplier: Bharat Synthetic Paper Mills Pvt Ltd\n"
        f"Supplier GSTIN: {supplier_gstin}\n"
        f"Buyer: Synthetic Evaluation Traders Pvt Ltd (GSTIN: {buyer_gstin})\n"
        "Invoice No: INV-SYN-2026-01\n"
        "Invoice Date: 2026-11-18\n"
        "Place of Supply: 29\n"
        "Item: A4 Printing Paper Reams | HSN: 4802 | Qty: 10 | Rate: 1000.00\n"
        "Taxable Value: 10000.00 | CGST 9%: 900.00 | SGST 9%: 900.00 | IGST: 0.00\n"
        "Grand Total: INR 11800.00\n"
    )
    png_bytes = build_synthetic_invoice_png_bytes(
        supplier_gstin=supplier_gstin,
        buyer_gstin=buyer_gstin,
    )
    doc_meta = SimpleNamespace(
        id=_SYNTHETIC_DOC_ID,
        kind=DocumentKind.invoice,
        original_filename="synthetic_eval_invoice.png",
        content_type="image/png",
    )
    doc_text_meta = SimpleNamespace(
        id=_SYNTHETIC_DOC_ID,
        kind=DocumentKind.invoice,
        original_filename="synthetic_eval_invoice.pdf",
        content_type="application/pdf",
    )
    parsed_text = ParsedDocument(
        format=DocumentFormat.pdf,
        page_count=1,
        extraction_method=ExtractionMethod.pdf_text,
        ocr_used=False,
        content_sha256=hashlib.sha256(invoice_text.encode("utf-8")).hexdigest(),
        pages=(ParsedPage(1, "pdf_text", invoice_text, None),),
    )
    parsed_png = ParsedDocument(
        format=DocumentFormat.png,
        page_count=1,
        extraction_method=ExtractionMethod.ocr_vision,
        ocr_used=True,
        content_sha256=hashlib.sha256(png_bytes).hexdigest(),
        pages=(ParsedPage(1, "ocr_vision", None, png_bytes),),
    )
    return client_ctx, (doc_text_meta, doc_meta), parsed_text, parsed_png


def build_synthetic_invoice_png_bytes(
    *,
    supplier_gstin: str = "29AAACV1234F1Z0",
    buyer_gstin: str = "29AAACS9999B1Z0",
) -> bytes:
    """Create a crisp synthetic invoice PNG in memory for vision evaluation."""
    if len(supplier_gstin) == 15:
        supplier_gstin = _valid_gstin(supplier_gstin[:14])
    if len(buyer_gstin) == 15:
        buyer_gstin = _valid_gstin(buyer_gstin[:14])
    img = Image.new("RGB", (760, 320), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    lines = [
        "TAX INVOICE (SYNTHETIC EVALUATION)",
        f"Seller: Bharat Synthetic Paper Mills Pvt Ltd  GSTIN: {supplier_gstin}",
        f"Buyer: Synthetic Evaluation Traders Pvt Ltd  GSTIN: {buyer_gstin}",
        "Invoice No: INV-SYN-2026-01   Date: 2026-11-18   POS: 29",
        "Item: A4 Paper (HSN 4802) Qty 10 x 1000.00 = Taxable 10000.00",
        "CGST 9%: 900.00   SGST 9%: 900.00   IGST: 0.00",
        "Grand Total: INR 11800.00",
    ]
    y = 20
    for line in lines:
        draw.text((20, y), line, fill=(0, 0, 0))
        y += 40
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def get_relay_eval_tool_declarations() -> list[LLMToolDeclaration]:
    """Return actual RELAY Bookkeeping + Tax tool declarations for evaluation."""
    registry = discover_tools()
    specs = [registry.get(name) for name in _RELAY_EVAL_TOOL_NAMES]
    return registry.to_llm_declarations(specs)


def _extract_creds_for_provider(
    provider: Literal["openai", "gemini", "openrouter"],
    cfg: Settings,
) -> tuple[str, str]:
    if provider == "openai":
        api_key = cfg.OPENAI_API_KEY.get_secret_value().strip() if cfg.OPENAI_API_KEY else ""
        return api_key, cfg.OPENAI_MODEL.strip()
    if provider == "gemini":
        api_key = cfg.GEMINI_API_KEY.get_secret_value().strip() if cfg.GEMINI_API_KEY else ""
        return api_key, cfg.GEMINI_MODEL.strip()
    api_key = cfg.OPENROUTER_API_KEY.get_secret_value().strip() if cfg.OPENROUTER_API_KEY else ""
    return api_key, cfg.OPENROUTER_MODEL.strip()


def _build_eval_clients(
    provider: Literal["openai", "gemini", "openrouter"],
    cfg: Settings,
    *,
    timeout_seconds: float,
    max_retries: int,
) -> tuple[AgentModelClient, DocumentExtractor]:
    if provider == "openai":
        return (
            OpenAIAgentModelClient(cfg, timeout_seconds=timeout_seconds, max_retries=max_retries),
            OpenAIDocumentExtractor(cfg, timeout_seconds=timeout_seconds, max_retries=max_retries),
        )
    if provider == "gemini":
        return (
            GeminiAgentModelClient(cfg, timeout_seconds=timeout_seconds, max_retries=max_retries),
            GeminiDocumentExtractor(cfg, timeout_seconds=timeout_seconds, max_retries=max_retries),
        )
    validate_openrouter_explicit_model(cfg.OPENROUTER_MODEL, disallow_random_router=True)
    return (
        OpenRouterAgentModelClient(cfg, timeout_seconds=timeout_seconds, max_retries=max_retries),
        OpenRouterDocumentExtractor(cfg, timeout_seconds=timeout_seconds, max_retries=max_retries),
    )


async def evaluate_provider_capabilities(
    *,
    provider: Literal["openai", "gemini", "openrouter"],
    cfg: Settings,
    run_text: bool = True,
    run_structured: bool = True,
    run_image: bool = True,
    run_tools: bool = True,
    run_relay_suite: bool = False,
    timeout_seconds: float = 20.0,
    max_retries: int = 1,
    agent_client: AgentModelClient | None = None,
    extractor: DocumentExtractor | None = None,
) -> list[ProviderProbeOutcome]:
    """Run bounded checks using RELAY's real AgentModelClient & DocumentExtractor interfaces."""
    api_key, model_id = _extract_creds_for_provider(provider, cfg)
    if (agent_client is None or extractor is None) and (not api_key or not model_id):
        return [
            ProviderProbeOutcome(
                provider=provider,
                capability="config",
                passed=False,
                classification="missing_config",
                attempts=0,
                elapsed_seconds=0.0,
                token_usage={},
                estimated_cost_usd=None,
                detail=f"{provider.upper()} API key or explicit model is not configured.",
            )
        ]

    if provider == "openrouter" and agent_client is None:
        validate_openrouter_explicit_model(model_id, disallow_random_router=True)

    resolved_agent, resolved_extractor = (
        (agent_client, extractor)
        if agent_client is not None and extractor is not None
        else _build_eval_clients(
            provider,
            cfg,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
    )

    client_ctx, (doc_text, doc_png), parsed_text, parsed_png = build_synthetic_eval_fixtures()
    outcomes: list[ProviderProbeOutcome] = []

    async def _run_all() -> None:
        if run_text:
            outcomes.append(
                await _timed_agent_check(
                    provider=provider,
                    model_id=model_id,
                    capability="text",
                    api_key=api_key,
                    coro_fn=lambda: resolved_agent.generate(
                        system_instruction="Respond concisely.",
                        messages=[
                            LLMMessage(role="user", text="Reply with the single word READY.")
                        ],
                        tools=[],
                    ),
                    validator=lambda res: bool(res.text and "ready" in res.text.lower()),
                )
            )
        if run_structured:
            outcomes.append(
                await _timed_agent_check(
                    provider=provider,
                    model_id=model_id,
                    capability="structured_json",
                    api_key=api_key,
                    coro_fn=lambda: resolved_agent.generate(
                        system_instruction="Extract invoice fields into JSON matching the schema.",
                        messages=[
                            LLMMessage(
                                role="user",
                                text=(
                                    "Vendor: Northstar Office Supplies LLP\n"
                                    "Invoice No: INV-SYN-0042\n"
                                    "Date: 2026-11-20\n"
                                    "Taxable Value: 2000.00\n"
                                    "GST (18%): 360.00\n"
                                    "Grand Total: 2360.00\n"
                                ),
                            )
                        ],
                        tools=[],
                        response_schema=_SyntheticInvoiceSchema,
                    ),
                    validator=lambda res: (
                        isinstance(res.structured_data, dict)
                        and Decimal(str(res.structured_data["grand_total"])) == Decimal("2360.00")
                    ),
                )
            )
        if run_image:
            png_bytes = parsed_png.pages[0].image_png_bytes or b""
            outcomes.append(
                await _timed_agent_check(
                    provider=provider,
                    model_id=model_id,
                    capability="image",
                    api_key=api_key,
                    coro_fn=lambda: resolved_agent.generate(
                        system_instruction="Read the synthetic invoice PNG carefully.",
                        messages=[
                            LLMMessage(
                                role="user",
                                text="State the grand total shown on the synthetic invoice image.",
                                images=[
                                    LLMImageInput(
                                        data_bytes=png_bytes, mime_type="image/png", detail="high"
                                    )
                                ],
                            )
                        ],
                        tools=[],
                    ),
                    validator=lambda res: bool(res.text and "11800" in res.text.replace(",", "")),
                )
            )
        if run_tools:
            tool = LLMToolDeclaration(
                name="lookup_hsn_rate",
                description="Return synthetic GST rate for an HSN code.",
                parameters_json_schema={
                    "type": "object",
                    "properties": {"hsn_code": {"type": "string"}},
                    "required": ["hsn_code"],
                    "additionalProperties": False,
                },
            )
            outcomes.append(
                await _timed_agent_check(
                    provider=provider,
                    model_id=model_id,
                    capability="function_calling",
                    api_key=api_key,
                    coro_fn=lambda: resolved_agent.generate(
                        system_instruction="Call lookup_hsn_rate before answering.",
                        messages=[LLMMessage(role="user", text="Look up HSN 4802.")],
                        tools=[tool],
                    ),
                    validator=lambda res: (
                        len(res.tool_calls) >= 1 and res.tool_calls[0].name == "lookup_hsn_rate"
                    ),
                )
            )
        if run_relay_suite:
            relay_tools = get_relay_eval_tool_declarations()
            outcomes.append(
                await _timed_agent_check(
                    provider=provider,
                    model_id=model_id,
                    capability="relay_agent_tools",
                    api_key=api_key,
                    coro_fn=lambda: resolved_agent.generate(
                        system_instruction=(
                            "Select one appropriate RELAY tool for checking 2026-11 GST readiness."
                        ),
                        messages=[
                            LLMMessage(
                                role="user",
                                text="Check GST readiness for synthetic period 2026-11.",
                            )
                        ],
                        tools=relay_tools,
                        response_schema=AgentFinalDecision,
                    ),
                    validator=lambda res: (
                        len(res.tool_calls) >= 1
                        and res.tool_calls[0].name in _RELAY_EVAL_TOOL_NAMES
                    ),
                )
            )
            outcomes.append(
                await _timed_agent_check(
                    provider=provider,
                    model_id=model_id,
                    capability="relay_agent_final_decision",
                    api_key=api_key,
                    coro_fn=lambda: resolved_agent.generate(
                        system_instruction=(
                            "Return AgentFinalDecision JSON concluding that synthetic period "
                            "2026-11 readiness checks passed."
                        ),
                        messages=[
                            LLMMessage(
                                role="user",
                                text="Conclude with status completed and summary for 2026-11.",
                            )
                        ],
                        tools=[],
                        response_schema=AgentFinalDecision,
                    ),
                    validator=lambda res: (
                        isinstance(res.structured_data, dict)
                        and AgentFinalDecision.model_validate(res.structured_data).status
                        == "completed"
                    ),
                )
            )
            outcomes.append(
                await _timed_extractor_check(
                    provider=provider,
                    model_id=model_id,
                    capability="relay_extract_text",
                    api_key=api_key,
                    coro_fn=lambda: resolved_extractor.extract(
                        parsed_text, document=doc_text, client_context=client_ctx
                    ),
                    client_ctx=client_ctx,
                )
            )
            outcomes.append(
                await _timed_extractor_check(
                    provider=provider,
                    model_id=model_id,
                    capability="relay_extract_vision",
                    api_key=api_key,
                    coro_fn=lambda: resolved_extractor.extract(
                        parsed_png, document=doc_png, client_context=client_ctx
                    ),
                    client_ctx=client_ctx,
                )
            )

    try:
        await _run_all()
    finally:
        for obj in (resolved_agent, resolved_extractor):
            aclose = getattr(obj, "aclose", None)
            if callable(aclose):
                res = aclose()
                if asyncio.iscoroutine(res):
                    await res
    return outcomes


async def _timed_agent_check(
    *,
    provider: str,
    model_id: str,
    capability: str,
    api_key: str,
    coro_fn: Callable[[], Awaitable[Any]],
    validator: Callable[[Any], bool],
) -> ProviderProbeOutcome:
    started = time.monotonic()
    try:
        res = await coro_fn()
        elapsed = round(time.monotonic() - started, 3)
        ok = validator(res)
        return ProviderProbeOutcome(
            provider=provider,
            capability=capability,
            passed=ok,
            classification="success" if ok else "validation_mismatch",
            attempts=1,
            elapsed_seconds=elapsed,
            token_usage=dict(res.token_usage or {}),
            estimated_cost_usd=estimate_cost_usd(model_id, res.token_usage or {}),
            detail=f"model={model_id}",
        )
    except Exception as exc:
        elapsed = round(time.monotonic() - started, 3)
        category = getattr(exc, "error_category", None) or "provider_error"
        detail = redact_secrets(str(exc), [api_key] if api_key else ())[:220]
        return ProviderProbeOutcome(
            provider=provider,
            capability=capability,
            passed=False,
            classification=category,
            attempts=1,
            elapsed_seconds=elapsed,
            token_usage={},
            estimated_cost_usd=None,
            detail=detail,
        )


async def _timed_extractor_check(
    *,
    provider: str,
    model_id: str,
    capability: str,
    api_key: str,
    coro_fn: Callable[[], Awaitable[RawExtractionProviderResult]],
    client_ctx: Client,
) -> ProviderProbeOutcome:
    started = time.monotonic()
    try:
        res = await coro_fn()
        elapsed = round(time.monotonic() - started, 3)
        validation = validate_extracted_document(res.output, client=client_ctx)
        inv = res.output.invoice
        grand_total_ok = inv is not None and inv.grand_total == Decimal("11800.00")
        ok = grand_total_ok and len(validation.errors) == 0
        return ProviderProbeOutcome(
            provider=provider,
            capability=capability,
            passed=ok,
            classification="success" if ok else "validation_mismatch",
            attempts=1,
            elapsed_seconds=elapsed,
            token_usage=dict(res.token_usage or {}),
            estimated_cost_usd=estimate_cost_usd(model_id, res.token_usage or {}),
            detail=(
                f"model={res.model_id or model_id} "
                f"status={validation.validation_status.value} "
                f"total={inv.grand_total if inv else 'none'}"
            ),
        )
    except Exception as exc:
        elapsed = round(time.monotonic() - started, 3)
        category = getattr(exc, "error_category", None) or "provider_error"
        detail = redact_secrets(str(exc), [api_key] if api_key else ())[:220]
        return ProviderProbeOutcome(
            provider=provider,
            capability=capability,
            passed=False,
            classification=category,
            attempts=1,
            elapsed_seconds=elapsed,
            token_usage={},
            estimated_cost_usd=None,
            detail=detail,
        )


def run_probe_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bounded opt-in live LLM probe & RELAY contract evaluator."
    )
    parser.add_argument(
        "--provider", choices=("auto", "openai", "gemini", "openrouter"), default="auto"
    )
    parser.add_argument("--text", action="store_true")
    parser.add_argument("--structured-json", action="store_true")
    parser.add_argument("--image", action="store_true")
    parser.add_argument("--function-calling", action="store_true")
    parser.add_argument("--relay-eval", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--retries", type=int, default=1)
    args = parser.parse_args(argv)

    cfg = get_settings()
    chosen: Literal["fake", "openai", "gemini", "openrouter"] = (
        resolve_llm_provider(cfg) if args.provider == "auto" else args.provider  # type: ignore[assignment]
    )
    if chosen == "fake":
        print("NO-OP: Pass --provider openai|gemini|openrouter or set LLM_MODE.")
        return 2

    run_text = args.text or args.all
    run_structured = args.structured_json or args.all
    run_image = args.image or args.all
    run_tools = args.function_calling or args.all
    run_relay_suite = args.relay_eval or args.all
    if not (run_text or run_structured or run_image or run_tools or run_relay_suite):
        print(
            "NO-OP: Pass --text, --structured-json, --image, --function-calling, "
            "--relay-eval, or --all."
        )
        return 2

    outcomes = asyncio.run(
        evaluate_provider_capabilities(
            provider=chosen,
            cfg=cfg,
            run_text=run_text,
            run_structured=run_structured,
            run_image=run_image,
            run_tools=run_tools,
            run_relay_suite=run_relay_suite,
            timeout_seconds=max(5.0, float(args.timeout)),
            max_retries=max(0, min(2, int(args.retries))),
        )
    )
    for o in outcomes:
        status_label = "PASS" if o.passed else "FAIL"
        print(
            f"{status_label} [{o.provider}:{o.capability}] class={o.classification} "
            f"elapsed={o.elapsed_seconds}s usage={o.token_usage} "
            f"cost={o.estimated_cost_usd} -> {o.detail}"
        )
    return 0 if all(o.passed for o in outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(run_probe_cli())
