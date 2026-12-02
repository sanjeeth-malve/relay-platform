"""Bookkeeping Phase 3 escalation thresholds aligned with docs/DECISIONS.md."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

KEY_FIELD_CONFIDENCE_THRESHOLD: float = 0.80
CATEGORY_CONFIDENCE_THRESHOLD: float = 0.70
UNMATCHED_BANK_DEBIT_REVIEW_THRESHOLD: Decimal = Decimal("5000.00")
DEFAULT_BOOKKEEPING_CURRENCY: str = "INR"


@dataclass(frozen=True)
class DebitThresholdEvaluation:
    """Deterministic result of checking the high-value unmatched bank debit threshold."""

    exceeds_threshold: bool
    threshold_applied: Decimal | None
    skipped_reason: str | None = None


def evaluate_unmatched_bank_debit_threshold(
    *, currency: str, unmatched_amount: Decimal
) -> DebitThresholdEvaluation:
    """Apply the INR 5,000.00 high-value debit escalation threshold only to INR transactions.

    Non-INR transactions are intentionally not compared numerically against the INR
    threshold because cross-currency FX conversion is not enabled in MVP.
    """
    norm_currency = currency.strip().upper()
    if norm_currency != DEFAULT_BOOKKEEPING_CURRENCY:
        return DebitThresholdEvaluation(
            exceeds_threshold=False,
            threshold_applied=None,
            skipped_reason=(
                f"High-value debit threshold ({DEFAULT_BOOKKEEPING_CURRENCY} "
                f"{UNMATCHED_BANK_DEBIT_REVIEW_THRESHOLD:.2f}) applies strictly to INR; "
                f"currency '{norm_currency}' skipped without FX conversion."
            ),
        )
    return DebitThresholdEvaluation(
        exceeds_threshold=unmatched_amount >= UNMATCHED_BANK_DEBIT_REVIEW_THRESHOLD,
        threshold_applied=UNMATCHED_BANK_DEBIT_REVIEW_THRESHOLD,
        skipped_reason=None,
    )
