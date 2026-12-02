"""Shared primitive types: Money (Decimal serialized as string), Period (YYYY-MM), UtcDatetime."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, PlainSerializer, WithJsonSchema

_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_TWO_PLACES = Decimal("0.01")


def _parse_money(value: object) -> Decimal:
    """Parse Money from Decimal, str, or int, rejecting float values."""
    if isinstance(value, float):
        raise ValueError("Money must not be a float; use Decimal or string.")
    if isinstance(value, bool):
        raise ValueError("Money must not be a boolean.")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid monetary value: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError("Money must be a finite Decimal.")
    return dec.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _serialize_money(value: Decimal) -> str:
    return f"{value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP):.2f}"


Money = Annotated[
    Decimal,
    BeforeValidator(_parse_money),
    PlainSerializer(_serialize_money, return_type=str, when_used="always"),
    WithJsonSchema({"type": "string", "pattern": r"^-?\d+\.\d{2}$", "example": "1000.00"}),
]


def _validate_period(value: str) -> str:
    if not _PERIOD_RE.match(value):
        raise ValueError("Period must be in 'YYYY-MM' format (month 01-12).")
    return value


Period = Annotated[
    str,
    AfterValidator(_validate_period),
    WithJsonSchema({"type": "string", "pattern": r"^\d{4}-(0[1-9]|1[0-2])$", "example": "2026-11"}),
]


def _validate_tz_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetime must be timezone-aware (ISO-8601 with offset or 'Z').")
    return value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_validate_tz_aware)]
