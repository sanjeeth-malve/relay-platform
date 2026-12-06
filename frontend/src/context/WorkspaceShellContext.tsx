import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  ACCOUNTING_PERIOD_OPTIONS,
  DEMO_BUSINESS_PROFILE,
  OVERVIEW_DEMO_SNAPSHOTS,
} from "../data/overviewDemoFixtures";
import type { FinancialPeriodOut } from "../types/api";
import type {
  AccountingPeriodId,
  AccountingPeriodOption,
  BusinessDemoProfile,
  MonthlyCloseDemoSnapshot,
} from "../types/shell";
import {
  formatIndianFiscalQuarter,
  formatPeriodShortLabel,
  getCurrentCalendarPeriodCode,
} from "../utils/periodUtils";

export type ShellPeriodsStatus = "idle" | "loading" | "ready" | "empty" | "error";

export interface WorkspaceShellContextValue {
  businessProfile: BusinessDemoProfile;
  selectedPeriod: AccountingPeriodId;
  setSelectedPeriod: (period: AccountingPeriodId) => void;
  periodOptions: readonly AccountingPeriodOption[];
  setLivePeriods: (options: readonly AccountingPeriodOption[] | null) => void;
  rawPeriods: readonly FinancialPeriodOut[];
  activePeriodRecord: FinancialPeriodOut | null;
  periodsStatus: ShellPeriodsStatus;
  periodsError: unknown;
  hasMultipleOpenPeriods: boolean;
  preferredPeriod: string | null;
  setPreferredPeriod: (period: string | null) => void;
  syncOrganizationPeriods: (payload: {
    organizationId: string | null;
    periods: readonly FinancialPeriodOut[];
    status: ShellPeriodsStatus;
    error: unknown;
    hasMultipleOpenPeriods: boolean;
  }) => void;
  syncedOrganizationId: string | null;
  activePeriodOption: AccountingPeriodOption;
  snapshot: MonthlyCloseDemoSnapshot;
}

function buildFallbackPeriodOption(periodCode: string): AccountingPeriodOption {
  return {
    id: periodCode,
    label: `${formatPeriodShortLabel(periodCode)} (${periodCode})`,
    shortLabel: formatPeriodShortLabel(periodCode),
    fiscalQuarterLabel: formatIndianFiscalQuarter(periodCode),
  };
}

function buildDefaultSnapshot(periodCode: string): MonthlyCloseDemoSnapshot {
  return (
    OVERVIEW_DEMO_SNAPSHOTS[periodCode] ?? {
      periodId: periodCode,
      periodDisplayName: formatPeriodShortLabel(periodCode),
      hasData: false,
      closeStatus: "queued",
      closeStatusLabel: `Active (${periodCode})`,
      closeSummary: `Accounting period ${periodCode}.`,
      lastUpdatedLabel: "Live",
      documentsProcessedCount: 0,
      documentsPendingCount: 0,
      pendingReviewCount: 0,
      steps: [],
      metrics: [],
      attentionItems: [],
      recentActivity: [],
    }
  );
}

const WorkspaceShellContext = createContext<WorkspaceShellContextValue | null>(null);

export interface WorkspaceShellProviderProps {
  initialPeriod?: AccountingPeriodId;
  children: ReactNode;
}

/**
 * Provides authoritative accounting-period state across the authenticated
 * application shell, synchronizing live organization-specific periods without
 * falling back to static demo fixtures in live API mode.
 */
export function WorkspaceShellProvider({
  initialPeriod,
  children,
}: WorkspaceShellProviderProps) {
  const fallbackCalendarPeriod = useMemo(
    () => initialPeriod ?? getCurrentCalendarPeriodCode(),
    [initialPeriod],
  );
  const [selectedPeriod, setSelectedPeriodState] =
    useState<AccountingPeriodId>(fallbackCalendarPeriod);
  const [livePeriods, setLivePeriods] = useState<
    readonly AccountingPeriodOption[] | null
  >(null);
  const [rawPeriods, setRawPeriods] = useState<readonly FinancialPeriodOut[]>([]);
  const [periodsStatus, setPeriodsStatus] = useState<ShellPeriodsStatus>("idle");
  const [periodsError, setPeriodsError] = useState<unknown>(null);
  const [hasMultipleOpenPeriods, setHasMultipleOpenPeriods] = useState(false);
  const [preferredPeriod, setPreferredPeriod] = useState<string | null>(null);
  const [syncedOrganizationId, setSyncedOrganizationId] = useState<string | null>(null);

  const setSelectedPeriod = useCallback((period: AccountingPeriodId) => {
    setSelectedPeriodState(period);
  }, []);

  const syncOrganizationPeriods = useCallback(
    (payload: {
      organizationId: string | null;
      periods: readonly FinancialPeriodOut[];
      status: ShellPeriodsStatus;
      error: unknown;
      hasMultipleOpenPeriods: boolean;
    }) => {
      setSyncedOrganizationId(payload.organizationId);
      setRawPeriods(payload.periods);
      setPeriodsStatus(payload.status);
      setPeriodsError(payload.error);
      setHasMultipleOpenPeriods(payload.hasMultipleOpenPeriods);
    },
    [],
  );

  const value = useMemo<WorkspaceShellContextValue>(() => {
    const hasLiveSync = periodsStatus !== "idle";
    const periodOptions =
      livePeriods !== null ? livePeriods : hasLiveSync ? [] : ACCOUNTING_PERIOD_OPTIONS;

    const activePeriodRecord =
      rawPeriods.find((p) => p.period_code === selectedPeriod) ?? null;

    const activePeriodOption =
      periodOptions.find((opt) => opt.id === selectedPeriod) ??
      periodOptions[0] ??
      buildFallbackPeriodOption(selectedPeriod);

    const snapshot: MonthlyCloseDemoSnapshot = hasLiveSync
      ? {
          ...buildDefaultSnapshot(selectedPeriod),
          closeStatus:
            activePeriodRecord?.status === "closed"
              ? "completed"
              : activePeriodRecord
                ? "waiting_approval"
                : "queued",
          closeStatusLabel: activePeriodRecord
            ? activePeriodRecord.status === "closed"
              ? `Closed (${activePeriodRecord.period_code})`
              : `Open (${activePeriodRecord.period_code})`
            : periodsStatus === "loading"
              ? "Loading Periods..."
              : periodsStatus === "error"
                ? "Periods Unavailable"
                : `No Period (${selectedPeriod})`,
        }
      : buildDefaultSnapshot(selectedPeriod);

    return {
      businessProfile: DEMO_BUSINESS_PROFILE,
      selectedPeriod,
      setSelectedPeriod,
      periodOptions,
      setLivePeriods,
      rawPeriods,
      activePeriodRecord,
      periodsStatus,
      periodsError,
      hasMultipleOpenPeriods,
      preferredPeriod,
      setPreferredPeriod,
      syncOrganizationPeriods,
      syncedOrganizationId,
      activePeriodOption,
      snapshot,
    };
  }, [
    hasMultipleOpenPeriods,
    livePeriods,
    periodsError,
    periodsStatus,
    preferredPeriod,
    rawPeriods,
    selectedPeriod,
    setSelectedPeriod,
    syncOrganizationPeriods,
    syncedOrganizationId,
  ]);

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
  return (
    useContext(WorkspaceShellContext) ?? {
      businessProfile: DEMO_BUSINESS_PROFILE,
      selectedPeriod: getCurrentCalendarPeriodCode(),
      setSelectedPeriod: () => {},
      periodOptions: ACCOUNTING_PERIOD_OPTIONS,
      setLivePeriods: () => {},
      rawPeriods: [],
      activePeriodRecord: null,
      periodsStatus: "idle",
      periodsError: null,
      hasMultipleOpenPeriods: false,
      preferredPeriod: null,
      setPreferredPeriod: () => {},
      syncOrganizationPeriods: () => {},
      syncedOrganizationId: null,
      activePeriodOption: ACCOUNTING_PERIOD_OPTIONS[0],
      snapshot: buildDefaultSnapshot(getCurrentCalendarPeriodCode()),
    }
  );
}
