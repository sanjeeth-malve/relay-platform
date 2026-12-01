/**
 * Deterministic string-based Indian Rupee (INR) formatting utilities.
 *
 * Accepts `Decimal`-serialized strings (per `AGENTS.md` Section 4 and
 * `docs/DATA_CONTRACTS.md`, money is never stored or calculated as JS `float`).
 */

const DECIMAL_STRING_PATTERN = /^(-)?(\d+)(?:\.(\d+))?$/;

export interface FormatInrOptions {
  /** Include the currency symbol prefix (`₹`) or `INR ` prefix. Defaults to `"symbol"`. */
  prefix?: "symbol" | "code" | "none";
  /** Show an explicit `+` sign on strictly positive values. */
  showPositiveSign?: boolean;
  /** Number of decimal digits (0–2). Defaults to `2`. */
  decimals?: 0 | 2;
}

function groupIndianDigits(integerDigits: string): string {
  const cleaned = integerDigits.replace(/^0+(?=\d)/, "");
  if (cleaned.length <= 3) return cleaned;
  const lastThree = cleaned.slice(-3);
  const leading = cleaned.slice(0, -3);
  const groupedLeading = leading.replace(/\B(?=(\d{2})+(?!\d))/g, ",");
  return `${groupedLeading},${lastThree}`;
}

/**
 * Formats a Decimal JSON string (e.g. `"1482500.00"`, `"-48250.5"`) using
 * exact string manipulation and Indian numbering (lakhs/crores: `XX,XX,XXX.XX`).
 */
export function formatInr(
  decimalAmount: string,
  {
    prefix = "symbol",
    showPositiveSign = false,
    decimals = 2,
  }: FormatInrOptions = {},
): string {
  const trimmed = decimalAmount.trim();
  const match = DECIMAL_STRING_PATTERN.exec(trimmed);
  if (!match) {
    return trimmed;
  }

  const isNegative = Boolean(match[1]);
  const rawInt = match[2];
  const rawFrac = (match[3] ?? "").slice(0, 2).padEnd(2, "0");

  const isZero = /^0+$/.test(rawInt) && rawFrac === "00";
  const sign = isNegative && !isZero
    ? "-"
    : !isNegative && showPositiveSign && !isZero
      ? "+"
      : "";

  const groupedInt = groupIndianDigits(rawInt);
  const numberPart =
    decimals === 0 ? groupedInt : `${groupedInt}.${rawFrac}`;

  const currencyPrefix =
    prefix === "symbol" ? "₹" : prefix === "code" ? "INR " : "";

  return `${sign}${currencyPrefix}${numberPart}`;
}
