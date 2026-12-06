import { useMemo } from "react";
import type { ShellPeriodsStatus } from "../context/WorkspaceShellContext";
import type { AccountingPeriodId, AccountingPeriodOption } from "../types/shell";
import { SelectDropdown } from "./SelectDropdown";

export interface PeriodSelectorProps {
  id?: string;
  value: AccountingPeriodId;
  options?: readonly AccountingPeriodOption[];
  status?: ShellPeriodsStatus;
  onChange: (periodId: AccountingPeriodId) => void;
  fullWidth?: boolean;
  size?: "compact" | "header";
  className?: string;
}

/**
 * Reusable `"YYYY-MM"` accounting period picker built directly over the
 * accessible `SelectDropdown` combobox primitive. Never falls back to static
 * demo periods when live period loading/empty/error states are active.
 */
export function PeriodSelector({
  id = "shell-accounting-period",
  value,
  options = [],
  status = "idle",
  onChange,
  fullWidth = false,
  size = "compact",
  className = "",
}: PeriodSelectorProps) {
  const optionLabels = useMemo(() => options.map((item) => item.label), [options]);

  const emptyPlaceholder =
    status === "loading"
      ? "Loading periods..."
      : status === "error"
        ? "Periods unavailable"
        : `No periods (${value})`;

  const selectedLabel = useMemo(
    () =>
      options.find((item) => item.id === value)?.label ??
      options[0]?.label ??
      emptyPlaceholder,
    [emptyPlaceholder, options, value],
  );

  const handleLabelChange = (nextLabel: string) => {
    const matched = options.find((item) => item.label === nextLabel);
    if (matched) {
      onChange(matched.id);
    }
  };

  if (options.length === 0) {
    return (
      <div
        id={id}
        aria-label="Accounting Period"
        className={`inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs text-text-secondary ${
          fullWidth ? "w-full" : ""
        } ${className}`}
      >
        <span className="font-mono text-[10.5px] uppercase tracking-[0.06em] text-text-metadata mr-1.5">
          Period
        </span>
        <span className="truncate font-medium">{emptyPlaceholder}</span>
      </div>
    );
  }

  return (
    <SelectDropdown
      id={id}
      label="Accounting Period"
      inlineLabel="Period"
      value={selectedLabel}
      options={optionLabels}
      onChange={handleLabelChange}
      fullWidth={fullWidth}
      size={size}
      className={className}
      menuClassName="min-w-[230px]"
    />
  );
}
