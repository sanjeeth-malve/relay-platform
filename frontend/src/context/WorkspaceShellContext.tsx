import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import {
  ACCOUNTING_PERIOD_OPTIONS,
  DEMO_BUSINESS_PROFILE,
  OVERVIEW_DEMO_SNAPSHOTS,
} from "../data/overviewDemoFixtures";
import type {
  AccountingPeriodId,
  AccountingPeriodOption,
  BusinessDemoProfile,
  MonthlyCloseDemoSnapshot,
} from "../types/shell";

export interface WorkspaceShellContextValue {
  businessProfile: BusinessDemoProfile;
  selectedPeriod: AccountingPeriodId;
  setSelectedPeriod: (period: AccountingPeriodId) => void;
  periodOptions: readonly AccountingPeriodOption[];
  activePeriodOption: AccountingPeriodOption;
  snapshot: MonthlyCloseDemoSnapshot;
}

const DEFAULT_PERIOD_ID: AccountingPeriodId = "2026-11";

const DEFAULT_VALUE: WorkspaceShellContextValue = {
  businessProfile: DEMO_BUSINESS_PROFILE,
  selectedPeriod: DEFAULT_PERIOD_ID,
  setSelectedPeriod: () => {},
  periodOptions: ACCOUNTING_PERIOD_OPTIONS,
  activePeriodOption: ACCOUNTING_PERIOD_OPTIONS[0],
  snapshot: OVERVIEW_DEMO_SNAPSHOTS[DEFAULT_PERIOD_ID],
};

const WorkspaceShellContext =
  createContext<WorkspaceShellContextValue | null>(null);

export interface WorkspaceShellProviderProps {
  initialPeriod?: AccountingPeriodId;
  children: ReactNode;
}

/**
 * Provides frontend-only accounting period and demonstration business identity
 * state across the authenticated application shell (zero backend or auth calls).
 */
export function WorkspaceShellProvider({
  initialPeriod = DEFAULT_PERIOD_ID,
  children,
}: WorkspaceShellProviderProps) {
  const [selectedPeriod, setSelectedPeriod] =
    useState<AccountingPeriodId>(initialPeriod);

  const value = useMemo<WorkspaceShellContextValue>(() => {
    const activePeriodOption =
      ACCOUNTING_PERIOD_OPTIONS.find((opt) => opt.id === selectedPeriod) ??
      ACCOUNTING_PERIOD_OPTIONS[0];

    return {
      businessProfile: DEMO_BUSINESS_PROFILE,
      selectedPeriod,
      setSelectedPeriod,
      periodOptions: ACCOUNTING_PERIOD_OPTIONS,
      activePeriodOption,
      snapshot: OVERVIEW_DEMO_SNAPSHOTS[selectedPeriod],
    };
  }, [selectedPeriod]);

  return (
    <WorkspaceShellContext.Provider value={value}>
      {children}
    </WorkspaceShellContext.Provider>
  );
}

/**
 * Reads shell business/period context, safely falling back to defaults when
 * components are rendered standalone (e.g., isolated unit or visual specs).
 */
export function useWorkspaceShell(): WorkspaceShellContextValue {
  return useContext(WorkspaceShellContext) ?? DEFAULT_VALUE;
}
