"""Safe opt-in smoke test for Google GenAI (Gemini) capabilities and diagnostics."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from google.genai import types
from PIL import Image, ImageDraw
from pydantic import BaseModel

from backend.core.config import Settings, get_settings
from backend.core.llm import (
    build_gemini_client,
    classify_gemini_error,
    compute_retry_delay_seconds,
)
from backend.core.logging import redact_secrets


class _SyntheticInvoiceSchema(BaseModel):
    vendor_name: str
    invoice_number: str
    invoice_date: str
    taxable_amount: Decimal
    gst_amount: Decimal
    grand_total: Decimal


@dataclass(frozen=True)
class CapabilityOutcome:
    name: str
    passed: bool
    classification: str
    attempts: int
    elapsed_seconds: float
    detail: str


def _build_sample_invoice_image() -> Image.Image:
    """Create a synthetic invoice-like image in memory using Pillow."""
    img = Image.new("RGB", (600, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    lines = [
        "TAX INVOICE (SYNTHETIC)",
        "Seller: Bharat Synthetic Paper Mills Pvt Ltd",
        "GSTIN: 27AAACB9999F1Z5",
        "Date: 2026-11-18",
        "Item: A4 Printing Paper (HSN 4802)",
        "Total: INR 11800.00",
    ]
    y = 20
    for line in lines:
        draw.text((20, y), line, fill=(0, 0, 0))
        y += 35
    return img


def _lookup_hsn_rate(hsn_code: str) -> str:
    """Harmless local function returning fixed GST rate without external/DB side effects."""
    return f"HSN {hsn_code}: 18% (synthetic local fixture)"


def _map_outcome_label(category: str, http_status: int | None) -> str:
    if category == "model_not_found":
        return "model_not_found"
    if category == "invalid_credentials":
        return "invalid_credentials"
    if category in ("permission_denied", "rate_limit") or http_status in (403, 429):
        return "permission_or_quota"
    if category == "unsupported_schema":
        return "unsupported_schema"
    if category in ("unavailable", "deadline_exceeded", "server_error"):
        return "transient_503_504"
    if category in ("timeout", "transport_error"):
        return "timeout"
    return category


def _execute_bounded_check(
    name: str,
    *,
    api_key: str,
    max_retries: int,
    backoff_seconds: float,
    fn: Callable[[], str],
) -> CapabilityOutcome:
    started = time.monotonic()
    max_attempts = max(1, max_retries + 1)
    last_label = "unknown"
    last_detail = ""
    attempts_used = 0

    for attempt in range(max_attempts):
        attempts_used = attempt + 1
        try:
            detail = fn()
            return CapabilityOutcome(
                name=name,
                passed=True,
                classification="success",
                attempts=attempts_used,
                elapsed_seconds=round(time.monotonic() - started, 2),
                detail=detail,
            )
        except Exception as exc:
            cls = classify_gemini_error(exc)
            last_label = _map_outcome_label(cls.category, cls.http_status)
            last_detail = redact_secrets(str(exc) or exc.__class__.__name__, [api_key])[:220]
            if attempt < max_attempts - 1 and cls.retryable:
                delay = compute_retry_delay_seconds(
                    attempt,
                    base_backoff_seconds=backoff_seconds,
                    max_backoff_seconds=8.0,
                    jitter_ratio=0.25,
                    retry_after_seconds=cls.retry_after_seconds,
                )
                time.sleep(delay)
                continue
            break

    return CapabilityOutcome(
        name=name,
        passed=False,
        classification=last_label,
        attempts=attempts_used,
        elapsed_seconds=round(time.monotonic() - started, 2),
        detail=last_detail,
    )


def run_checks(
    *,
    list_only: bool = False,
    run_text: bool = False,
    run_structured_json: bool = False,
    run_image: bool = False,
    run_function_calling: bool = False,
    run_all: bool = False,
    timeout_seconds: float = 20.0,
    max_retries: int = 1,
    backoff_seconds: float = 0.5,
    settings: Settings | None = None,
) -> int:
    cfg = settings or get_settings()
    api_key = cfg.GEMINI_API_KEY.get_secret_value().strip() if cfg.GEMINI_API_KEY else ""
    model_id = cfg.GEMINI_MODEL.strip()

    if not api_key:
        print("FAIL [config]: GEMINI_API_KEY is not configured.")
        return 1

    if run_all:
        run_text = True
        run_structured_json = True
        run_image = True
        run_function_calling = True

    if not list_only and not (run_text or run_structured_json or run_image or run_function_calling):
        print(
            "NO-OP: Live Gemini checks require an explicit opt-in flag "
            "(--list, --text, --structured-json, --image, --function-calling, or --all)."
        )
        return 2

    client: Any = build_gemini_client(api_key, timeout_seconds=timeout_seconds)
    try:
        if list_only:
            try:
                model_names = [m.name for m in client.models.list() if getattr(m, "name", None)]
                print(f"PASS [models.list]: found {len(model_names)} models")
                for name in model_names:
                    print(f"  - {name}")
                return 0
            except Exception as exc:
                cls = classify_gemini_error(exc)
                label = _map_outcome_label(cls.category, cls.http_status)
                safe_err = redact_secrets(str(exc), [api_key])[:220]
                print(f"FAIL [models.list] ({label}): {safe_err}")
                return 1

        if not model_id:
            print("FAIL [config]: GEMINI_MODEL is not set. Run with --list and set GEMINI_MODEL.")
            return 1

        # Verify model metadata first without silently substituting any model
        try:
            info = client.models.get(model=model_id)
            print(
                f"INFO [model.metadata]: verified name={getattr(info, 'name', model_id)!r} "
                f"display_name={getattr(info, 'display_name', '')!r}"
            )
        except Exception as exc:
            cls = classify_gemini_error(exc)
            label = _map_outcome_label(cls.category, cls.http_status)
            safe_err = redact_secrets(str(exc), [api_key])[:220]
            print(f"FAIL [model.metadata] ({label}): model={model_id!r} -> {safe_err}")
            return 1

        outcomes: list[CapabilityOutcome] = []

        if run_text:

            def _check_text() -> str:
                resp = client.models.generate_content(
                    model=model_id,
                    contents="Reply with the single word READY.",
                )
                reply = (resp.text or "").strip()
                if not reply:
                    raise ValueError("Empty text response from model.")
                return f"model={model_id} replied={reply[:40]!r}"

            outcomes.append(
                _execute_bounded_check(
                    "text",
                    api_key=api_key,
                    max_retries=max_retries,
                    backoff_seconds=backoff_seconds,
                    fn=_check_text,
                )
            )

        if run_structured_json:

            def _check_structured_json() -> str:
                resp = client.models.generate_content(
                    model=model_id,
                    contents=(
                        "Parse this synthetic invoice text into JSON:\n"
                        "Vendor: Northstar Office Supplies LLP\n"
                        "Invoice No: INV-SYN-0042\n"
                        "Date: 2026-11-20\n"
                        "Taxable Value: 2000.00\n"
                        "GST (18%): 360.00\n"
                        "Grand Total: 2360.00\n"
                    ),
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=_SyntheticInvoiceSchema,
                        temperature=0.0,
                        max_output_tokens=1024,
                    ),
                )
                parsed = _SyntheticInvoiceSchema.model_validate_json((resp.text or "").strip())
                return f"vendor={parsed.vendor_name!r}, total={str(parsed.grand_total)!r}"

            outcomes.append(
                _execute_bounded_check(
                    "structured_json",
                    api_key=api_key,
                    max_retries=max_retries,
                    backoff_seconds=backoff_seconds,
                    fn=_check_structured_json,
                )
            )

        if run_image:

            def _check_image() -> str:
                invoice_img = _build_sample_invoice_image()
                try:
                    resp = client.models.generate_content(
                        model=model_id,
                        contents=[
                            invoice_img,
                            (
                                "Extract the seller name and total from this synthetic invoice "
                                'image. Return strict JSON with keys "seller" and "total".'
                            ),
                        ],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.0,
                        ),
                    )
                finally:
                    invoice_img.close()
                parsed = json.loads((resp.text or "").strip())
                if not isinstance(parsed, dict) or "seller" not in parsed or "total" not in parsed:
                    raise ValueError("Missing expected 'seller'/'total' JSON keys.")
                return f"seller={parsed['seller']!r}, total={parsed['total']!r}"

            outcomes.append(
                _execute_bounded_check(
                    "image",
                    api_key=api_key,
                    max_retries=max_retries,
                    backoff_seconds=backoff_seconds,
                    fn=_check_image,
                )
            )

        if run_function_calling:

            def _check_fc() -> str:
                resp = client.models.generate_content(
                    model=model_id,
                    contents="Look up the GST rate for HSN code 4802 using _lookup_hsn_rate.",
                    config=types.GenerateContentConfig(
                        tools=[_lookup_hsn_rate],
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(
                            disable=True
                        ),
                        temperature=0.0,
                    ),
                )
                calls = resp.function_calls or []
                if not calls:
                    raise ValueError("Model did not emit a function call.")
                first = calls[0]
                local_res = _lookup_hsn_rate(str((first.args or {}).get("hsn_code", "4802")))
                return f"call={first.name}({dict(first.args or {})}) -> {local_res}"

            outcomes.append(
                _execute_bounded_check(
                    "function_calling",
                    api_key=api_key,
                    max_retries=max_retries,
                    backoff_seconds=backoff_seconds,
                    fn=_check_fc,
                )
            )

        for item in outcomes:
            prefix = "PASS" if item.passed else "FAIL"
            print(
                f"{prefix} [{item.name}] classification={item.classification} "
                f"attempts={item.attempts} elapsed={item.elapsed_seconds}s: {item.detail}"
            )

        passed_count = sum(1 for o in outcomes if o.passed)
        print(f"SUMMARY: {passed_count}/{len(outcomes)} checks passed for model={model_id!r}")
        return 0 if passed_count == len(outcomes) else 1
    finally:
        with suppress(Exception):
            client.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Safe opt-in Gemini API capability verification utility."
    )
    parser.add_argument(
        "--list", action="store_true", help="List available Gemini model names only."
    )
    parser.add_argument("--text", action="store_true", help="Run simple text generation check.")
    parser.add_argument(
        "--structured-json",
        action="store_true",
        help="Run structured synthetic invoice JSON schema check.",
    )
    parser.add_argument(
        "--image", action="store_true", help="Run synthetic Pillow invoice vision check."
    )
    parser.add_argument(
        "--function-calling",
        action="store_true",
        help="Run harmless local function calling check.",
    )
    parser.add_argument(
        "--all", action="store_true", help="Run all 4 capability checks independently."
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="SDK HTTP request timeout in seconds (default: 20.0).",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=1,
        help="Bounded transient retries per capability check (default: 1).",
    )
    args = parser.parse_args()
    try:
        raise SystemExit(
            run_checks(
                list_only=args.list,
                run_text=args.text,
                run_structured_json=args.structured_json,
                run_image=args.image,
                run_function_calling=args.function_calling,
                run_all=args.all,
                timeout_seconds=args.timeout,
                max_retries=args.retries,
            )
        )
    except KeyboardInterrupt:
        print("CANCELLED: Interrupted by user.")
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
