import type { FinancialPeriodOut } from "../types/api";
import type { AccountingPeriodOption } from "../types/shell";

export const PERIOD_CODE_RE = /^\d{4}-(0[1-9]|1[0-2])$/;

const MONTH_SHORT_NAMES = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
] as const;

export function isValidPeriodCode(value: unknown): value is string {
  return typeof value === "string" && PERIOD_CODE_RE.test(value.trim());
}

/**
 * Compute the actual current calendar month (`YYYY-MM`).
 * Defaults to UTC to match backend `current_period_code()`, while supporting
 * explicit IANA timezones (such as `Asia/Kolkata`) when configured.
 */
export function getCurrentCalendarPeriodCode(
  now: Date = new Date(),
  timeZone = "UTC",
): string {
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone,
      year: "numeric",
      month: "2-digit",
    }).formatToParts(now);
    const year = parts.find((p) => p.type === "year")?.value;
    const month = parts.find((p) => p.type === "month")?.value;
    if (year && month && PERIOD_CODE_RE.test(`${year}-${month}`)) {
      return `${year}-${month}`;
    }
  } catch {
    // Fallback to UTC getters if Intl timezone formatting fails.
  }
  const y = now.getUTCFullYear();
  const m = String(now.getUTCMonth() + 1).padStart(2, "0");
  return `${y}-${m}`;
}

export function formatPeriodShortLabel(periodCode: string): string {
  if (!isValidPeriodCode(periodCode)) return periodCode;
  const [yearStr, monthStr] = periodCode.split("-");
  const monthIdx = Number(monthStr) - 1;
  return `${MONTH_SHORT_NAMES[monthIdx] ?? monthStr} ${yearStr}`;
}

export function formatIndianFiscalQuarter(periodCode: string): string {
  if (!isValidPeriodCode(periodCode)) return "FY";
  const [yearStr, monthStr] = periodCode.split("-");
  const year = Number(yearStr);
  const month = Number(monthStr);
  const fyStart = month >= 4 ? year : year - 1;
  const fyEndSuffix = String((fyStart + 1) % 100).padStart(2, "0");
  const quarter =
    month >= 4 && month <= 6
      ? "Q1"
      : month >= 7 && month <= 9
        ? "Q2"
        : month >= 10 && month <= 12
          ? "Q3"
          : "Q4";
  return `FY ${fyStart}–${fyEndSuffix} · ${quarter}`;
}

export function sortFinancialPeriodsDesc(
  periods: readonly FinancialPeriodOut[],
): FinancialPeriodOut[] {
  return [...periods].sort((a, b) => {
    const byStart = b.start_date.localeCompare(a.start_date);
    if (byStart !== 0) return byStart;
    return b.period_code.localeCompare(a.period_code);
  });
}

export function financialPeriodsToOptions(
  periods: readonly FinancialPeriodOut[],
): AccountingPeriodOption[] {
  return sortFinancialPeriodsDesc(periods).map((p) => ({
    id: p.period_code,
    label: `${p.name} (${p.period_code})`,
    shortLabel: formatPeriodShortLabel(p.period_code),
    fiscalQuarterLabel: `${formatIndianFiscalQuarter(p.period_code)} · ${p.status}`,
  }));
}

export type PeriodSelectionSource =
  "url" | "preference" | "open" | "available" | "calendar_fallback";

export interface ResolvedPeriodSelection {
  period: string;
  source: PeriodSelectionSource;
  openPeriodsCount: number;
  hasMultipleOpenPeriods: boolean;
  invalidUrlPeriod: string | null;
  invalidPreferredPeriod: string | null;
}

/**
 * Deterministic period selection priority for an organization:
 * 1. Valid `?period=YYYY-MM` URL parameter present in organization's periods.
 * 2. Organization's open period (most recent if multiple open periods exist, flagging ambiguity).
 * 3. Valid user preference (`default_period`) present in organization's periods (when no open period exists).
 * 4. Safe available period (most recent period when all are closed and no valid preference exists).
 * 5. Actual current calendar month when the organization has zero periods.
 */
export function resolveInitialAccountingPeriod(params: {
  periods: readonly FinancialPeriodOut[];
  urlPeriod?: string | null;
  preferredPeriod?: string | null;
  now?: Date;
  timeZone?: string;
}): ResolvedPeriodSelection {
  const sorted = sortFinancialPeriodsDesc(params.periods);
  const openPeriods = sorted.filter((p) => p.status === "open");
  const openPeriodsCount = openPeriods.length;
  const hasMultipleOpenPeriods = openPeriodsCount > 1;

  const rawUrl = params.urlPeriod?.trim() || null;
  const urlMatches =
    rawUrl !== null &&
    isValidPeriodCode(rawUrl) &&
    sorted.some((p) => p.period_code === rawUrl);
  const invalidUrlPeriod = rawUrl !== null && !urlMatches ? rawUrl : null;

  const rawPref = params.preferredPeriod?.trim() || null;
  const prefMatches =
    rawPref !== null &&
    isValidPeriodCode(rawPref) &&
    sorted.some((p) => p.period_code === rawPref);
  const invalidPreferredPeriod = rawPref !== null && !prefMatches ? rawPref : null;

  if (urlMatches && rawUrl) {
    return {
      period: rawUrl,
      source: "url",
      openPeriodsCount,
      hasMultipleOpenPeriods,
      invalidUrlPeriod: null,
      invalidPreferredPeriod,
    };
  }

  if (openPeriods.length > 0) {
    return {
      period: openPeriods[0].period_code,
      source: "open",
      openPeriodsCount,
      hasMultipleOpenPeriods,
      invalidUrlPeriod,
      invalidPreferredPeriod,
    };
  }

  if (prefMatches && rawPref) {
    return {
      period: rawPref,
      source: "preference",
      openPeriodsCount,
      hasMultipleOpenPeriods,
      invalidUrlPeriod,
      invalidPreferredPeriod: null,
    };
  }

  if (sorted.length > 0) {
    return {
      period: sorted[0].period_code,
      source: "available",
      openPeriodsCount,
      hasMultipleOpenPeriods,
      invalidUrlPeriod,
      invalidPreferredPeriod,
    };
  }

  return {
    period: getCurrentCalendarPeriodCode(params.now, params.timeZone),
    source: "calendar_fallback",
    openPeriodsCount: 0,
    hasMultipleOpenPeriods: false,
    invalidUrlPeriod,
    invalidPreferredPeriod,
  };
}

export interface PeriodDateBounds {
  periodCode: string;
  startDate: string;
  endDate: string;
  defaultDate: string;
}

/**
 * Compute start, end, and mid-period default ISO dates (`YYYY-MM-DD`) for a
 * financial period code (`YYYY-MM`), falling back dynamically to the current
 * calendar month when `periodCode` is empty or invalid.
 */
export function getPeriodDateBounds(
  periodCode?: string | null,
  now?: Date,
): PeriodDateBounds {
  const trimmed = periodCode?.trim() ?? "";
  const resolvedPeriod = isValidPeriodCode(trimmed)
    ? trimmed
    : getCurrentCalendarPeriodCode(now);
  const [yearStr, monthStr] = resolvedPeriod.split("-");
  const year = Number(yearStr);
  const month = Number(monthStr);
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const endDay = String(daysInMonth).padStart(2, "0");

  return {
    periodCode: resolvedPeriod,
    startDate: `${resolvedPeriod}-01`,
    endDate: `${resolvedPeriod}-${endDay}`,
    defaultDate: `${resolvedPeriod}-10`,
  };
}
