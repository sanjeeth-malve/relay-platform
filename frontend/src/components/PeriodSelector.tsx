import { useMemo } from "react";
import { ACCOUNTING_PERIOD_OPTIONS } from "../data/overviewDemoFixtures";
import type { AccountingPeriodId, AccountingPeriodOption } from "../types/shell";
import { SelectDropdown } from "./SelectDropdown";

export interface PeriodSelectorProps {
  id?: string;
  value: AccountingPeriodId;
  options?: readonly AccountingPeriodOption[];
  onChange: (periodId: AccountingPeriodId) => void;
  fullWidth?: boolean;
  size?: "compact" | "header";
  className?: string;
}

/**
 * Reusable `"YYYY-MM"` accounting period picker built directly over the
 * accessible `SelectDropdown` combobox primitive.
 */
export function PeriodSelector({
  id = "shell-accounting-period",
  value,
  options = ACCOUNTING_PERIOD_OPTIONS,
  onChange,
  fullWidth = false,
  size = "compact",
  className = "",
}: PeriodSelectorProps) {
  const optionLabels = useMemo(() => options.map((item) => item.label), [options]);

  const selectedLabel = useMemo(
    () => options.find((item) => item.id === value)?.label ?? options[0].label,
    [options, value],
  );

  const handleLabelChange = (nextLabel: string) => {
    const matched = options.find((item) => item.label === nextLabel);
    if (matched) {
      onChange(matched.id);
    }
  };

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
