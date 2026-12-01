"""Smoke-test Google GenAI (Gemini) access, vision JSON, and function calling."""

from __future__ import annotations

import argparse
import json

from google import genai
from google.genai import types
from PIL import Image, ImageDraw

from backend.core.config import get_settings
from backend.core.logging import redact_secrets


def _build_sample_invoice_image() -> Image.Image:
    """Create a synthetic invoice-like image in memory using Pillow."""
    img = Image.new("RGB", (600, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    lines = [
        "TAX INVOICE",
        "Seller: Bharat Paper Mills Pvt Ltd",
        "GSTIN: 27AAACB1234F1Z5",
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
    """Return GST rate for a given HSN code."""
    return f"HSN {hsn_code}: 18%"


def run_checks(*, list_only: bool = False) -> int:
    settings = get_settings()
    api_key = settings.GEMINI_API_KEY.get_secret_value().strip() if settings.GEMINI_API_KEY else ""
    model_id = settings.GEMINI_MODEL.strip()

    if not api_key:
        print("FAIL: GEMINI_API_KEY is not set.")
        return 1

    client = genai.Client(api_key=api_key)
    all_passed = True

    # (a) List available models
    try:
        model_names = [m.name for m in client.models.list() if getattr(m, "name", None)]
        print(f"PASS [models.list]: found {len(model_names)} models")
        if list_only:
            for name in model_names:
                print(f"  - {name}")
            return 0
    except Exception as exc:
        print(f"FAIL [models.list]: {redact_secrets(str(exc), [api_key])}")
        return 1

    if not model_id:
        print(
            "FAIL [config]: GEMINI_MODEL is not set. Run with --list and set GEMINI_MODEL in .env."
        )
        return 1

    # (b) Text generation
    try:
        text_resp = client.models.generate_content(
            model=model_id,
            contents="Reply with the single word READY.",
        )
        reply = (text_resp.text or "").strip()
        if reply:
            print(f"PASS [text]: model={model_id} replied ({reply[:40]})")
        else:
            print("FAIL [text]: empty response")
            all_passed = False
    except Exception as exc:
        print(f"FAIL [text]: {redact_secrets(str(exc), [api_key])}")
        all_passed = False

    # (c) Image-to-JSON
    try:
        invoice_img = _build_sample_invoice_image()
        img_resp = client.models.generate_content(
            model=model_id,
            contents=[
                invoice_img,
                (
                    "Extract the seller name and total from this invoice image. "
                    'Return strict JSON with keys "seller" and "total".'
                ),
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.0,
            ),
        )
        parsed = json.loads((img_resp.text or "").strip())
        if "seller" in parsed and "total" in parsed:
            print(f"PASS [image-to-json]: seller={parsed['seller']!r}, total={parsed['total']!r}")
        else:
            print(f"FAIL [image-to-json]: missing keys in {parsed!r}")
            all_passed = False
    except Exception as exc:
        print(f"FAIL [image-to-json]: {redact_secrets(str(exc), [api_key])}")
        all_passed = False

    # (d) Function calling
    try:
        fc_resp = client.models.generate_content(
            model=model_id,
            contents="Look up the GST rate for HSN code 4802 using the available tool.",
            config=types.GenerateContentConfig(
                tools=[_lookup_hsn_rate],
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                temperature=0.0,
            ),
        )
        calls = fc_resp.function_calls or []
        if calls:
            first = calls[0]
            print(f"PASS [function-calling]: {first.name}({first.args})")
        else:
            print("FAIL [function-calling]: model did not emit a function call")
            all_passed = False
    except Exception as exc:
        print(f"FAIL [function-calling]: {redact_secrets(str(exc), [api_key])}")
        all_passed = False

    return 0 if all_passed else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify Gemini API access, vision, and function calling."
    )
    parser.add_argument(
        "--list", action="store_true", help="List available Gemini model names only."
    )
    args = parser.parse_args()
    raise SystemExit(run_checks(list_only=args.list))


if __name__ == "__main__":
    main()
