"""Deterministic Indian business registration, GSTIN, PAN, PIN, and fiscal year rules."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime

from backend.rules.gst.india_gst import (
    is_valid_state_code,
    normalize_gstin,
    normalize_state_code,
    validate_gstin,
)

# Official CBIC 2-digit GST State / Union Territory codes -> English display name.
INDIAN_STATES_AND_UTS: dict[str, str] = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
}

_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_VALID_PAN_ENTITY_CODES: frozenset[str] = frozenset(
    {"A", "B", "C", "F", "G", "H", "J", "L", "P", "T"}
)
_PIN_RE = re.compile(r"^[1-9][0-9]{5}$")
_FY_RE = re.compile(r"^([0-9]{4})-([0-9]{2})$")


def normalize_mobile_number(raw: str | None) -> str | None:
    """Normalize an Indian 10-digit mobile number to E.164 `+91XXXXXXXXXX`."""
    if raw is None:
        return None
    digits = re.sub(r"[\s\-\(\)]+", "", raw.strip())
    if not digits:
        return None
    if digits.startswith("+91"):
        digits = digits[3:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if not re.fullmatch(r"[6-9][0-9]{9}", digits):
        raise ValueError("Enter a valid 10-digit Indian mobile number starting with 6, 7, 8, or 9.")
    return f"+91{digits}"


def normalize_pin_code(raw: str | None) -> str | None:
    """Validate and normalize a 6-digit Indian PIN code."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if not _PIN_RE.match(cleaned):
        raise ValueError("Enter a valid 6-digit Indian PIN code.")
    return cleaned


def normalize_and_validate_pan(raw: str | None) -> str | None:
    """Validate Indian PAN format without treating format checks as statutory verification."""
    if raw is None:
        return None
    cleaned = raw.strip().upper()
    if not cleaned:
        return None
    if not _PAN_RE.match(cleaned):
        raise ValueError(
            "PAN must match 10-character format (5 letters, 4 digits, 1 letter, e.g. ABCDE1234F)."
        )
    if cleaned[3] not in _VALID_PAN_ENTITY_CODES:
        raise ValueError(
            f"PAN entity indicator '{cleaned[3]}' is not a recognized Indian PAN holder category."
        )
    return cleaned


def mask_pan(normalized_pan: str | None) -> str | None:
    """Return a masked PAN string for safe UI summary/storage display."""
    if not normalized_pan:
        return None
    cleaned = normalized_pan.strip().upper()
    if len(cleaned) != 10:
        return None
    return f"{cleaned[:2]}******{cleaned[-2:]}"


def hash_pan(normalized_pan: str | None) -> str | None:
    """Return SHA-256 hex digest of normalized PAN (never stores raw PAN in logs/history)."""
    if not normalized_pan:
        return None
    cleaned = normalized_pan.strip().upper()
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def validate_financial_year_code(raw: str | None) -> str | None:
    """Validate Indian April-March financial year format (`YYYY-YY`, e.g. `2026-27`)."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    match = _FY_RE.match(cleaned)
    if not match:
        raise ValueError("Financial year must use YYYY-YY format (for example, 2026-27).")
    start_year = int(match.group(1))
    end_suffix = int(match.group(2))
    expected_suffix = (start_year + 1) % 100
    if start_year < 2000 or start_year > 2100 or end_suffix != expected_suffix:
        raise ValueError(
            f"Financial year '{cleaned}' must represent consecutive years "
            f"(expected '{start_year}-{expected_suffix:02d}')."
        )
    return cleaned


def current_indian_financial_year(now: datetime | None = None) -> str:
    """Return the active Indian Apr-Mar FY (`YYYY-YY`) for the current UTC date."""
    ref = now or datetime.now(UTC)
    start_year = ref.year if ref.month >= 4 else ref.year - 1
    return f"{start_year}-{(start_year + 1) % 100:02d}"


def current_period_code(now: datetime | None = None) -> str:
    """Return current accounting period code in canonical `YYYY-MM` format."""
    ref = now or datetime.now(UTC)
    return f"{ref.year:04d}-{ref.month:02d}"


def normalize_and_validate_business_name(raw: str | None) -> str:
    """Validate and normalize canonical organization display name (2..120 chars, no controls)."""
    if raw is None or not isinstance(raw, str):
        raise ValueError("Business name is required.")
    cleaned = raw.strip()
    if len(cleaned) < 2:
        raise ValueError("Business name must be at least 2 characters.")
    if len(cleaned) > 120:
        raise ValueError("Business name must not exceed 120 characters.")
    for ch in cleaned:
        code = ord(ch)
        if code < 32 or code == 127 or code in (0x202A, 0x202B, 0x202C, 0x202D, 0x202E):
            raise ValueError("Business name contains unsupported control characters.")
    if re.search(r"[<>]", cleaned):
        raise ValueError("Business name must not contain '<' or '>' characters.")
    return cleaned


def validate_onboarding_gst_rules(
    *,
    gst_registered: bool,
    gstin: str | None,
    gst_state_code: str | None,
    composition_scheme: bool,
    filing_frequency: str | None,
    principal_state_code: str | None,
    pan: str | None = None,
) -> tuple[str | None, str, str]:
    """Deterministically normalize and validate onboarding GST/state/frequency rules.

    Returns `(normalized_gstin, effective_state_code, normalized_filing_frequency)`.
    Note: GSTIN Mod-36 checksum & structure validation never constitutes government GSTN
    registration verification.
    """
    norm_gstin = normalize_gstin(gstin)
    norm_gst_state = normalize_state_code(gst_state_code)
    norm_principal_state = normalize_state_code(principal_state_code)
    norm_pan = normalize_and_validate_pan(pan)
    norm_freq = (
        filing_frequency.strip().lower()
        if isinstance(filing_frequency, str) and filing_frequency.strip()
        else None
    )

    if not gst_registered:
        if norm_gstin is not None:
            raise ValueError("Remove the GSTIN or mark the business as GST-registered.")
        if composition_scheme:
            raise ValueError("Composition scheme applies only when the business is GST-registered.")
        effective_state = norm_gst_state or norm_principal_state
        if not effective_state or not is_valid_state_code(effective_state):
            raise ValueError(
                "A valid 2-digit Indian state code is required on the principal business address."
            )
        if norm_freq not in (None, "none"):
            raise ValueError(
                "Non-GST registered businesses must use 'none' as the GST filing frequency."
            )
        return None, effective_state, "none"

    if norm_gstin is None:
        raise ValueError("GSTIN is required when the business is marked GST-registered.")

    gstin_result = validate_gstin(norm_gstin)
    if not gstin_result.is_valid or not gstin_result.normalized or not gstin_result.state_code:
        raise ValueError(gstin_result.message or "Invalid Indian GSTIN.")

    resolved_state = norm_gst_state or gstin_result.state_code
    if not is_valid_state_code(resolved_state):
        raise ValueError(f"GST registration state code '{resolved_state}' is invalid.")
    if resolved_state != gstin_result.state_code:
        raise ValueError(
            f"GST registration state code '{resolved_state}' must match GSTIN prefix "
            f"'{gstin_result.state_code}'."
        )

    if norm_pan is not None and gstin_result.normalized[2:12] != norm_pan:
        raise ValueError(
            "Provided PAN does not match the 10-character PAN embedded in the supplied GSTIN."
        )

    if composition_scheme:
        if norm_freq not in (None, "composition"):
            raise ValueError(
                "Composition-scheme businesses must use 'composition' filing frequency."
            )
        effective_freq = "composition"
    else:
        effective_freq = norm_freq or "monthly"
        if effective_freq not in ("monthly", "quarterly"):
            raise ValueError(
                "GST-registered non-composition businesses must select "
                "'monthly' or 'quarterly' filing."
            )

    return gstin_result.normalized, resolved_state, effective_freq
