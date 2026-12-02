"""Deterministic CSV bank statement parsing, normalization, deduplication, and matching rules."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

from backend.schemas.reconciliation import (
    BankAdjustmentSuggestionOut,
    BankCsvColumnMap,
    MatchCandidateOut,
    MatchKind,
    MatchTargetType,
)

MAX_CSV_STATEMENT_BYTES = 10 * 1024 * 1024  # 10 MiB
MAX_CSV_STATEMENT_ROWS = 25_000

_TWO_PLACES = Decimal("0.01")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")
_UTR_REF_RE = re.compile(
    r"\b(?:UTR|NEFT|IMPS|RTGS|UPI|CHQ|REF|TXN|IMPSAB|NEFTR)[-:/\s]*([A-Z0-9]{4,30})\b",
    re.IGNORECASE,
)
_ALNUM_TOKEN_RE = re.compile(r"[A-Z0-9]{3,}")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d %B %Y",
    "%Y/%m/%d",
)


@dataclass(frozen=True)
class NormalizedStatementRow:
    row_index: int
    transaction_date: date
    value_date: date | None
    period: str
    narration: str
    normalized_narration: str
    reference: str | None
    counterparty_name: str | None
    direction: Literal["debit", "credit"]
    amount: Decimal
    balance: Decimal | None
    currency: str
    dedup_fingerprint: str
    raw_row_json: dict[str, Any]


@dataclass(frozen=True)
class ParsedBankCsvResult:
    rows: list[NormalizedStatementRow]
    file_sha256: str
    period_start: date | None
    period_end: date | None
    opening_balance: Decimal | None
    closing_balance: Decimal | None
    warnings: list[str]


def _q(val: Decimal) -> Decimal:
    return val.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def sanitize_untrusted_bank_text(raw: str, *, max_len: int = 400) -> tuple[str, bool]:
    """Strip control bytes and neutralize CSV/Excel formula injection prefixes safely."""
    cleaned = _CONTROL_CHARS_RE.sub(" ", raw or "")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    formula_sanitized = False
    if (
        cleaned
        and cleaned[0] in _CSV_FORMULA_PREFIXES
        and (cleaned[0] in ("=", "@", "\t", "\r") or not re.match(r"^[+-]\d+(?:\.\d+)?$", cleaned))
    ):
        cleaned = cleaned.lstrip("=+-\t\r@ ").strip() or "[SANITIZED]"
        formula_sanitized = True
    return cleaned[:max_len], formula_sanitized


def csv_safe_export_cell(value: str) -> str:
    """Escape formula-prefix characters when exporting text into CSV reports."""
    if value and value[0] in _CSV_FORMULA_PREFIXES:
        return "'" + value
    return value


def extract_reference_token(narration: str, explicit_ref: str | None = None) -> str | None:
    if explicit_ref and explicit_ref.strip():
        clean_ref = re.sub(r"\s+", "", explicit_ref.strip().upper())
        if clean_ref not in {"NA", "NONE", "-", "NIL", "--"}:
            return clean_ref[:64]
    match = _UTR_REF_RE.search(narration)
    if match:
        return match.group(1).upper()[:64]
    return None


def extract_counterparty_hint(narration: str) -> str | None:
    tokens = [
        tok
        for tok in re.split(r"[^A-Za-z]+", narration.upper())
        if len(tok) >= 3
        and tok
        not in {
            "NEFT",
            "IMPS",
            "RTGS",
            "UPI",
            "UTR",
            "CHQ",
            "TRF",
            "TRANSFER",
            "PAYMENT",
            "PAID",
            "BANK",
            "WITHDRAWAL",
            "DEPOSIT",
            "THE",
            "LTD",
            "PVT",
            "LLP",
            "FROM",
            "FOR",
        }
    ]
    if not tokens:
        return None
    return " ".join(tokens[:4])[:120]


def normalize_narration_for_fingerprint(narration: str) -> str:
    return _WHITESPACE_RE.sub(" ", narration.strip().lower())


def compute_bank_txn_fingerprint(
    *,
    transaction_date: date,
    direction: Literal["debit", "credit"],
    amount: Decimal,
    balance: Decimal | None,
    normalized_narration: str,
    reference: str | None,
) -> str:
    """Compute a stable SHA-256 deduplication fingerprint across overlapping statements."""
    bal_str = f"{_q(balance):.2f}" if balance is not None else ""
    canonical = "|".join(
        [
            transaction_date.isoformat(),
            direction,
            f"{_q(amount):.2f}",
            bal_str,
            normalized_narration,
            (reference or "").strip().upper(),
        ]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_bank_date(raw: str) -> date:
    cleaned = _WHITESPACE_RE.sub(" ", (raw or "").strip())
    if not cleaned:
        raise ValueError("Blank date value.")
    # Strip trailing timestamp if ISO datetime like 2026-11-15T10:30:00
    if "T" in cleaned and len(cleaned) >= 10 and cleaned[4] == "-":
        cleaned = cleaned[:10]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unsupported or invalid bank statement date '{raw}'.")


def parse_bank_decimal(raw: str | None, *, allow_blank: bool = True) -> Decimal | None:
    if raw is None:
        if allow_blank:
            return None
        raise ValueError("Missing numeric amount.")
    cleaned = raw.strip()
    if not cleaned or cleaned in {"-", "--", "NA", "N/A", "nil", "NIL"}:
        if allow_blank:
            return None
        raise ValueError(f"Empty numeric field '{raw}'.")
    # Remove common currency symbols & thousands separators
    cleaned = (
        cleaned.replace(",", "")
        .replace("INR", "")
        .replace("Rs.", "")
        .replace("Rs", "")
        .replace("₹", "")
        .strip()
    )
    trailing_marker: str | None = None
    upper = cleaned.upper()
    if upper.endswith("CR"):
        trailing_marker = "CR"
        cleaned = cleaned[:-2].strip()
    elif upper.endswith("DR"):
        trailing_marker = "DR"
        cleaned = cleaned[:-2].strip()

    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary amount in CSV cell: {raw!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite monetary value: {raw!r}")
    if trailing_marker == "DR" and dec > Decimal("0.00"):
        dec = -dec
    return _q(dec)


def decode_csv_bytes(raw_bytes: bytes) -> str:
    """Validate CSV payload boundaries (non-empty, non-binary, max 10 MiB) and decode cleanly."""
    if not raw_bytes:
        raise ValueError("Uploaded CSV statement is empty.")
    if len(raw_bytes) > MAX_CSV_STATEMENT_BYTES:
        raise ValueError(f"CSV statement exceeds maximum size of {MAX_CSV_STATEMENT_BYTES} bytes.")
    if b"\x00" in raw_bytes:
        raise ValueError("Binary NUL bytes detected; invalid CSV bank statement.")
    for magic in (b"%PDF-", b"PK\x03\x04", b"\x7fELF", b"MZ"):
        if raw_bytes.startswith(magic):
            raise ValueError("File signature indicates a binary/archive file, not a CSV statement.")

    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("Unable to decode CSV statement with supported encodings.")


def _find_header(
    headers_norm: dict[str, str], explicit: str | None, candidates: tuple[str, ...]
) -> str | None:
    if explicit is not None:
        norm_exp = _WHITESPACE_RE.sub(" ", explicit.strip().lower())
        if norm_exp in headers_norm:
            return headers_norm[norm_exp]
        raise ValueError(f"Configured CSV column '{explicit}' was not found in statement header.")
    for cand in candidates:
        if cand in headers_norm:
            return headers_norm[cand]
    return None


def check_running_balance_continuity(
    rows: list[tuple[date, Literal["debit", "credit"], Decimal, Decimal | None]],
) -> tuple[bool | None, Decimal | None, Decimal | None, list[str]]:
    """Verify running balance continuity allowing chronological OR reverse-chronological order."""
    with_bal = [r for r in rows if r[3] is not None]
    if len(with_bal) == 0:
        return None, None, None, []
    if len(with_bal) == 1:
        only = with_bal[0]
        assert only[3] is not None
        signed = only[2] if only[1] == "credit" else -only[2]
        return False, _q(only[3] - signed), _q(only[3]), []

    def _breaks(seq: list[tuple[date, Literal["debit", "credit"], Decimal, Decimal | None]]) -> int:
        breaks = 0
        for idx in range(1, len(seq)):
            prev_bal = seq[idx - 1][3]
            _, direction, amt, curr_bal = seq[idx]
            if prev_bal is None or curr_bal is None:
                continue
            delta = amt if direction == "credit" else -amt
            if _q(prev_bal + delta) != _q(curr_bal):
                breaks += 1
        return breaks

    asc_breaks = _breaks(with_bal)
    if asc_breaks == 0:
        first_tx = with_bal[0]
        signed_first = first_tx[2] if first_tx[1] == "credit" else -first_tx[2]
        assert first_tx[3] is not None
        open_bal = _q(first_tx[3] - signed_first)
        close_bal = with_bal[-1][3]
        return False, open_bal, close_bal, []

    rev = list(reversed(with_bal))
    rev_breaks = _breaks(rev)
    if rev_breaks == 0:
        first_tx = rev[0]
        signed_first = first_tx[2] if first_tx[1] == "credit" else -first_tx[2]
        assert first_tx[3] is not None
        open_bal = _q(first_tx[3] - signed_first)
        close_bal = rev[-1][3]
        return True, open_bal, close_bal, []

    return (
        None,
        with_bal[0][3],
        with_bal[-1][3],
        [
            f"Running balance continuity breaks detected across {len(with_bal)} rows "
            f"(ascending breaks={asc_breaks}, reverse breaks={rev_breaks})."
        ],
    )


def parse_csv_bank_statement(
    *,
    raw_bytes: bytes,
    default_currency: str = "INR",
    column_map: BankCsvColumnMap | None = None,
) -> ParsedBankCsvResult:
    """Deterministically parse and normalize an Indian/standard bank CSV statement."""
    text = decode_csv_bytes(raw_bytes)
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    # Strip trailing empty preamble lines if bank export has title banner before header?
    reader = csv.reader(io.StringIO(text))
    raw_lines = list(reader)
    non_empty_lines = [row for row in raw_lines if any(cell.strip() for cell in row)]
    if len(non_empty_lines) < 2:
        raise ValueError(
            "CSV statement must contain a header row and at least one transaction row."
        )
    if len(non_empty_lines) - 1 > MAX_CSV_STATEMENT_ROWS:
        raise ValueError(f"CSV statement exceeds maximum {MAX_CSV_STATEMENT_ROWS} rows.")

    header_row = non_empty_lines[0]
    headers_norm: dict[str, str] = {}
    for col in header_row:
        norm_col = _WHITESPACE_RE.sub(" ", col.strip().lower())
        if norm_col and norm_col not in headers_norm:
            headers_norm[norm_col] = col

    cmap = column_map or BankCsvColumnMap()
    date_col = _find_header(
        headers_norm,
        cmap.date_column,
        ("transaction date", "txn date", "date", "tran date", "posting date"),
    )
    val_date_col = _find_header(headers_norm, cmap.value_date_column, ("value date", "val date"))
    narration_col = _find_header(
        headers_norm,
        cmap.narration_column,
        ("narration", "description", "particulars", "remarks", "transaction remarks", "details"),
    )
    ref_col = _find_header(
        headers_norm,
        cmap.reference_column,
        ("reference", "ref no", "chq / ref no", "chq/ref number", "utr", "cheque no"),
    )
    debit_col = _find_header(
        headers_norm,
        cmap.debit_column,
        ("debit", "withdrawal", "withdrawal amt", "withdrawal amt.", "debit amount", "dr"),
    )
    credit_col = _find_header(
        headers_norm,
        cmap.credit_column,
        ("credit", "deposit", "deposit amt", "deposit amt.", "credit amount", "cr"),
    )
    amount_col = _find_header(headers_norm, cmap.amount_column, ("amount", "txn amount"))
    dir_col = _find_header(
        headers_norm, cmap.direction_column, ("direction", "type", "dr/cr", "debit/credit")
    )
    bal_col = _find_header(
        headers_norm,
        cmap.balance_column,
        ("balance", "closing balance", "running balance", "available balance"),
    )
    curr_col = _find_header(headers_norm, cmap.currency_column, ("currency", "ccy"))

    if date_col is None or narration_col is None:
        raise ValueError("CSV statement is missing required Date or Narration/Description column.")
    if (debit_col is None and credit_col is None) and amount_col is None:
        raise ValueError("CSV statement must include Debit/Credit columns or an Amount column.")

    warnings: list[str] = []
    parsed_rows: list[NormalizedStatementRow] = []
    formula_count = 0
    skipped_zero_rows = 0

    col_index = {col: idx for idx, col in enumerate(header_row)}

    def _cell(row: list[str], col_name: str | None) -> str:
        if col_name is None:
            return ""
        idx = col_index[col_name]
        return row[idx] if idx < len(row) else ""

    for row_no, raw_row in enumerate(non_empty_lines[1:], start=1):
        raw_date = _cell(raw_row, date_col)
        tx_date = parse_bank_date(raw_date)
        raw_val_date = _cell(raw_row, val_date_col)
        val_date = parse_bank_date(raw_val_date) if raw_val_date.strip() else None

        raw_narr = _cell(raw_row, narration_col)
        clean_narr, had_formula = sanitize_untrusted_bank_text(raw_narr)
        if had_formula:
            formula_count += 1
        if not clean_narr:
            raise ValueError(f"Row {row_no} has an empty narration.")

        raw_ref = _cell(raw_row, ref_col)
        clean_ref, ref_formula = sanitize_untrusted_bank_text(raw_ref, max_len=64)
        if ref_formula:
            formula_count += 1

        row_currency = _cell(raw_row, curr_col).strip().upper() or default_currency
        if len(row_currency) != 3 or not row_currency.isalpha():
            raise ValueError(f"Row {row_no} has invalid currency '{row_currency}'.")
        if row_currency != default_currency:
            raise ValueError(
                f"Row {row_no} currency '{row_currency}' does not match bank "
                f"account currency '{default_currency}'."
            )

        direction: Literal["debit", "credit"]
        amount: Decimal
        if debit_col is not None or credit_col is not None:
            dr_val = parse_bank_decimal(_cell(raw_row, debit_col), allow_blank=True)
            cr_val = parse_bank_decimal(_cell(raw_row, credit_col), allow_blank=True)
            if (dr_val is not None and dr_val < Decimal("0.00")) or (
                cr_val is not None and cr_val < Decimal("0.00")
            ):
                raise ValueError(f"Row {row_no} contains negative debit or credit amount.")
            dr_pos = dr_val is not None and dr_val > Decimal("0.00")
            cr_pos = cr_val is not None and cr_val > Decimal("0.00")
            if dr_pos and cr_pos:
                raise ValueError(f"Row {row_no} has both debit and credit values non-zero.")
            if dr_pos:
                assert dr_val is not None
                direction = "debit"
                amount = _q(dr_val)
            elif cr_pos:
                assert cr_val is not None
                direction = "credit"
                amount = _q(cr_val)
            else:
                skipped_zero_rows += 1
                continue
        else:
            amt_val = parse_bank_decimal(_cell(raw_row, amount_col), allow_blank=False)
            assert amt_val is not None
            if _q(amt_val) == Decimal("0.00"):
                skipped_zero_rows += 1
                continue
            dir_text = _cell(raw_row, dir_col).strip().lower()
            if dir_text in {"d", "dr", "debit", "withdrawal"}:
                direction = "debit"
                amount = _q(abs(amt_val))
            elif dir_text in {"c", "cr", "credit", "deposit"}:
                direction = "credit"
                amount = _q(abs(amt_val))
            elif amt_val < Decimal("0.00"):
                direction = "debit"
                amount = _q(abs(amt_val))
            elif amt_val > Decimal("0.00"):
                direction = "credit"
                amount = _q(amt_val)
            else:
                skipped_zero_rows += 1
                continue
            if amount <= Decimal("0.00"):
                raise ValueError(f"Row {row_no} amount must be strictly positive.")

        bal_val = parse_bank_decimal(_cell(raw_row, bal_col), allow_blank=True)
        norm_narr = normalize_narration_for_fingerprint(clean_narr)
        ref_token = extract_reference_token(clean_narr, clean_ref or None)
        cp_hint = extract_counterparty_hint(clean_narr)
        fp = compute_bank_txn_fingerprint(
            transaction_date=tx_date,
            direction=direction,
            amount=amount,
            balance=bal_val,
            normalized_narration=norm_narr,
            reference=ref_token,
        )

        parsed_rows.append(
            NormalizedStatementRow(
                row_index=row_no,
                transaction_date=tx_date,
                value_date=val_date,
                period=f"{tx_date.year:04d}-{tx_date.month:02d}",
                narration=clean_narr,
                normalized_narration=norm_narr,
                reference=ref_token,
                counterparty_name=cp_hint,
                direction=direction,
                amount=amount,
                balance=bal_val,
                currency=row_currency,
                dedup_fingerprint=fp,
                raw_row_json={
                    "row_index": row_no,
                    "date": raw_date.strip(),
                    "narration": clean_narr,
                    "reference": clean_ref or None,
                    "direction": direction,
                    "amount": f"{amount:.2f}",
                    "balance": f"{bal_val:.2f}" if bal_val is not None else None,
                },
            )
        )

    if formula_count > 0:
        warnings.append(
            "CSV_FORMULA_PREFIX_SANITIZED: stripped unsafe formula prefixes "
            f"from {formula_count} cell(s)."
        )
    if skipped_zero_rows > 0:
        warnings.append(
            "CSV_ZERO_AMOUNT_ROWS_SKIPPED: skipped "
            f"{skipped_zero_rows} non-financial zero-amount informational row(s)."
        )
    if not parsed_rows:
        raise ValueError("CSV statement contains zero non-zero financial transaction rows.")

    is_reversed_order, open_bal, close_bal, cont_warnings = check_running_balance_continuity(
        [(r.transaction_date, r.direction, r.amount, r.balance) for r in parsed_rows]
    )
    warnings.extend(cont_warnings)
    if is_reversed_order:
        warnings.append("STATEMENT_ORDER_REVERSE_CHRONOLOGICAL")

    all_dates = [r.transaction_date for r in parsed_rows]
    return ParsedBankCsvResult(
        rows=parsed_rows,
        file_sha256=file_sha256,
        period_start=min(all_dates) if all_dates else None,
        period_end=max(all_dates) if all_dates else None,
        opening_balance=open_bal,
        closing_balance=close_bal,
        warnings=warnings,
    )


def score_match_candidate(
    *,
    txn_id: UUID,
    txn_date: date,
    txn_direction: Literal["debit", "credit"],
    txn_remaining: Decimal,
    txn_narration: str,
    txn_reference: str | None,
    txn_currency: str,
    target_type: MatchTargetType,
    target_id: UUID,
    target_label: str,
    target_date: date,
    target_direction_expected: Literal["debit", "credit"],
    target_remaining: Decimal,
    target_currency: str,
    target_party_name: str,
    date_tolerance_days: int,
) -> MatchCandidateOut | None:
    """Score one accounting candidate with strict tenant/currency/direction guards."""
    if txn_currency != target_currency:
        return None
    if txn_direction != target_direction_expected:
        return None
    if target_remaining <= Decimal("0.00") or txn_remaining <= Decimal("0.00"):
        return None

    delta_days = abs((txn_date - target_date).days)
    norm_narr_up = txn_narration.upper()
    norm_label_up = target_label.strip().upper()

    ref_hit = False
    if (
        norm_label_up
        and len(norm_label_up) >= 3
        and (
            norm_label_up in norm_narr_up
            or txn_reference
            and norm_label_up == txn_reference.upper()
            or txn_reference
            and re.sub(r"[^A-Z0-9]", "", norm_label_up) in re.sub(r"[^A-Z0-9]", "", norm_narr_up)
        )
    ):
        ref_hit = True

    narr_tokens = set(_ALNUM_TOKEN_RE.findall(norm_narr_up))
    party_tokens = {
        tok
        for tok in _ALNUM_TOKEN_RE.findall(target_party_name.upper())
        if tok not in {"PVT", "LTD", "LLP", "INC", "CORP", "THE", "AND", "PRIVATE", "LIMITED"}
    }
    token_overlap = bool(party_tokens and (narr_tokens & party_tokens))

    # Partial vs exact amount
    exact_amount = _q(txn_remaining) == _q(target_remaining)
    partial_amount = _q(txn_remaining) < _q(target_remaining)

    max_window = date_tolerance_days * 2 if ref_hit else date_tolerance_days
    if delta_days > max_window:
        return None

    reasons: list[str] = []
    if exact_amount and ref_hit:
        reasons.append(f"Exact amount {txn_remaining:.2f} and reference match '{target_label}'.")
        return MatchCandidateOut(
            target_type=target_type,
            target_id=target_id,
            reference_label=target_label,
            target_date=target_date,
            remaining_amount=target_remaining,
            currency=target_currency,
            suggested_kind=MatchKind.reference_utr if txn_reference else MatchKind.exact,
            confidence=0.98 if delta_days <= date_tolerance_days else 0.94,
            reasons=reasons,
        )

    if exact_amount and token_overlap and delta_days <= date_tolerance_days:
        reasons.append(
            f"Exact amount {txn_remaining:.2f}, counterparty overlap "
            f"'{target_party_name}', date delta {delta_days}d."
        )
        return MatchCandidateOut(
            target_type=target_type,
            target_id=target_id,
            reference_label=target_label,
            target_date=target_date,
            remaining_amount=target_remaining,
            currency=target_currency,
            suggested_kind=MatchKind.exact,
            confidence=0.92,
            reasons=reasons,
        )

    if exact_amount and delta_days <= min(3, date_tolerance_days):
        reasons.append(
            f"Exact amount {txn_remaining:.2f} within {delta_days}d "
            "without counterparty/reference match."
        )
        return MatchCandidateOut(
            target_type=target_type,
            target_id=target_id,
            reference_label=target_label,
            target_date=target_date,
            remaining_amount=target_remaining,
            currency=target_currency,
            suggested_kind=MatchKind.strong_candidate,
            confidence=0.72,
            reasons=reasons,
        )

    if partial_amount and (ref_hit or (token_overlap and delta_days <= date_tolerance_days)):
        reasons.append(
            f"Partial settlement candidate ({txn_remaining:.2f} of {target_remaining:.2f}) "
            f"matching '{target_label}'."
        )
        return MatchCandidateOut(
            target_type=target_type,
            target_id=target_id,
            reference_label=target_label,
            target_date=target_date,
            remaining_amount=target_remaining,
            currency=target_currency,
            suggested_kind=MatchKind.partial,
            confidence=0.80 if ref_hit else 0.72,
            reasons=reasons,
        )

    return None


def suggest_bank_only_adjustment(
    *,
    bank_transaction_id: UUID,
    narration: str,
    direction: Literal["debit", "credit"],
) -> BankAdjustmentSuggestionOut:
    """Deterministically suggest GL offset account classification for a bank-only entry."""
    upper = narration.upper()
    if direction == "debit":
        if any(
            kw in upper
            for kw in (
                "BANK CHG",
                "SMS CHG",
                "AMC",
                "FOLIO CHG",
                "NEFT CHG",
                "IMPS CHG",
                "CHQ RET",
                "MIN BAL",
                "FEE",
                "CHARGE",
            )
        ):
            return BankAdjustmentSuggestionOut(
                bank_transaction_id=bank_transaction_id,
                suggested_account_code="5200",
                suggested_account_name="Bank Charges",
                classification_label="bank_charges",
                confidence=0.90,
                rationale="Narration contains explicit bank fee/charge keywords.",
            )
        if any(
            kw in upper for kw in ("DRAWING", "PERSONAL", "OWNER", "SELF WITHDRAWAL", "ATM CASH")
        ):
            return BankAdjustmentSuggestionOut(
                bank_transaction_id=bank_transaction_id,
                suggested_account_code="3010",
                suggested_account_name="Owner Drawings",
                classification_label="owner_drawings",
                confidence=0.78,
                rationale=(
                    "Narration suggests owner withdrawal/personal draw requiring confirmation."
                ),
            )
        return BankAdjustmentSuggestionOut(
            bank_transaction_id=bank_transaction_id,
            suggested_account_code="5900",
            suggested_account_name="Other Expenses",
            classification_label="unclassified_debit",
            confidence=0.50,
            rationale="Unrecognized bank debit; human review required before posting.",
        )

    # Credit
    if any(kw in upper for kw in ("INT.PD", "INTEREST CR", "INTEREST", "INT CREDIT", "DIVIDEND")):
        return BankAdjustmentSuggestionOut(
            bank_transaction_id=bank_transaction_id,
            suggested_account_code="4900",
            suggested_account_name="Other Income",
            classification_label="bank_interest_income",
            confidence=0.90,
            rationale="Narration indicates bank interest or dividend credit.",
        )
    if any(kw in upper for kw in ("CAPITAL", "OWNER DEPOSIT", "PROPRIETOR")):
        return BankAdjustmentSuggestionOut(
            bank_transaction_id=bank_transaction_id,
            suggested_account_code="3000",
            suggested_account_name="Owner Capital",
            classification_label="owner_capital_infusion",
            confidence=0.78,
            rationale="Narration suggests owner capital contribution.",
        )
    return BankAdjustmentSuggestionOut(
        bank_transaction_id=bank_transaction_id,
        suggested_account_code="4900",
        suggested_account_name="Other Income",
        classification_label="unclassified_credit",
        confidence=0.50,
        rationale="Unrecognized bank credit; human review required before posting.",
    )
