import { formatInr, type FormatInrOptions } from "../utils/inr";

export type MoneyAmountTone = "neutral" | "positive" | "negative" | "forest";

export interface MoneyAmountProps extends FormatInrOptions {
  /** Decimal string matching numeric(14,2), e.g. `"1482500.00"`. */
  amount: string;
  tone?: MoneyAmountTone;
  /** Optional display typography style for prominent summary headlines. */
  variant?: "mono" | "display";
  className?: string;
}

const TONE_CLASSES: Record<MoneyAmountTone, string> = {
  neutral: "text-text-primary",
  positive: "text-success",
  negative: "text-danger",
  forest: "text-brand-forest",
};

/**
 * Displays an Indian Rupee (`INR`) monetary figure from a `Decimal` string using
 * tabular numerals and strict string-only formatting.
 */
export function MoneyAmount({
  amount,
  tone = "neutral",
  variant = "mono",
  prefix = "symbol",
  showPositiveSign = false,
  decimals = 2,
  className = "",
}: MoneyAmountProps) {
  const formatted = formatInr(amount, { prefix, showPositiveSign, decimals });
  const fontClass =
    variant === "display" ? "rl-display-figure" : "rl-figure-tabular";

  return (
    <span
      className={`${fontClass} ${TONE_CLASSES[tone]} ${className}`.trim()}
    >
      {formatted}
    </span>
  );
}
