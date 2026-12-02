"""Deterministic Indian GSTIN format, Mod-36 checksum, and state-code validation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

_GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_STATE_CODE_RE = re.compile(r"^[0-9]{2}$")
_MOD36_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# CBIC 2-digit Indian GST state and territory codes (includes historical code 25).
INDIAN_GST_STATE_CODES: frozenset[str] = frozenset(
    {f"{code:02d}" for code in range(1, 39)} | {"97", "99"}
)

# Common CBIC Indian GST slab rates (%). Special notified / composite rates outside this set
# are flagged for review rather than rejected outright.
COMMON_INDIAN_GST_RATES: frozenset[Decimal] = frozenset(
    {
        Decimal("0"),
        Decimal("0.1"),
        Decimal("0.25"),
        Decimal("1"),
        Decimal("1.5"),
        Decimal("3"),
        Decimal("5"),
        Decimal("6"),
        Decimal("7.5"),
        Decimal("12"),
        Decimal("18"),
        Decimal("28"),
    }
)


def is_common_gst_rate(rate: Decimal) -> bool:
    """Return True if rate matches a common Indian CBIC GST slab (comparing numerically)."""
    if not rate.is_finite():
        return False
    normalized = rate.normalize()
    return any(normalized == slab for slab in COMMON_INDIAN_GST_RATES)


@dataclass(frozen=True)
class GstinValidationResult:
    """Result of deterministic Indian GSTIN validation."""

    is_valid: bool
    normalized: str | None
    state_code: str | None
    error_code: str | None
    message: str | None


def normalize_state_code(value: str | None) -> str | None:
    """Normalize a 2-digit Indian state code string or return None if empty."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def is_valid_state_code(state_code: str | None) -> bool:
    """Return True if state_code is a valid 2-digit CBIC Indian GST state/territory code."""
    normalized = normalize_state_code(state_code)
    if normalized is None or not _STATE_CODE_RE.match(normalized):
        return False
    return normalized in INDIAN_GST_STATE_CODES


def normalize_gstin(gstin: str | None) -> str | None:
    """Normalize GSTIN string by stripping whitespace and uppercasing."""
    if gstin is None:
        return None
    cleaned = gstin.strip().upper()
    return cleaned if cleaned else None


def compute_gstin_check_digit(prefix14: str) -> str:
    """Compute the official Mod-36 check character for the first 14 GSTIN characters."""
    if len(prefix14) != 14:
        raise ValueError("prefix14 must be exactly 14 characters long.")
    total = 0
    for idx, ch in enumerate(prefix14):
        if ch not in _MOD36_ALPHABET:
            raise ValueError(f"Unsupported GSTIN character: {ch!r}")
        code_point = _MOD36_ALPHABET.index(ch)
        factor = 2 if idx % 2 else 1
        product = code_point * factor
        total += (product // 36) + (product % 36)
    check_idx = (36 - (total % 36)) % 36
    return _MOD36_ALPHABET[check_idx]


def validate_gstin(gstin: str | None) -> GstinValidationResult:
    """Validate Indian GSTIN structure, state code, and Mod-36 check digit."""
    normalized = normalize_gstin(gstin)
    if normalized is None:
        return GstinValidationResult(
            is_valid=False,
            normalized=None,
            state_code=None,
            error_code="GSTIN_MISSING",
            message="GSTIN is empty.",
        )
    if not _GSTIN_RE.match(normalized):
        return GstinValidationResult(
            is_valid=False,
            normalized=normalized,
            state_code=None,
            error_code="GSTIN_INVALID_FORMAT",
            message=f"GSTIN '{normalized}' does not match 15-character Indian GSTIN format.",
        )
    state_code = normalized[:2]
    if state_code not in INDIAN_GST_STATE_CODES:
        return GstinValidationResult(
            is_valid=False,
            normalized=normalized,
            state_code=state_code,
            error_code="GSTIN_INVALID_STATE_CODE",
            message=f"GSTIN state prefix '{state_code}' is not a valid Indian GST state code.",
        )
    expected_check = compute_gstin_check_digit(normalized[:14])
    if normalized[14] != expected_check:
        return GstinValidationResult(
            is_valid=False,
            normalized=normalized,
            state_code=state_code,
            error_code="GSTIN_INVALID_CHECKSUM",
            message=(
                f"GSTIN '{normalized}' failed Mod-36 checksum verification "
                f"(expected check digit '{expected_check}')."
            ),
        )
    return GstinValidationResult(
        is_valid=True,
        normalized=normalized,
        state_code=state_code,
        error_code=None,
        message=None,
    )
