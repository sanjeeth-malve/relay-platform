import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";
import { useLocation } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import { isMockModeEnabled, listFinancialPeriods } from "../../lib/api";
import {
  financialPeriodsToOptions,
  getCurrentCalendarPeriodCode,
  isValidPeriodCode,
  resolveInitialAccountingPeriod,
} from "../../utils/periodUtils";

/**
 * Synchronizes `WorkspaceShellContext` with live organization-specific periods
 * from `GET /api/v1/bookkeeping/periods`, enforcing deterministic selection
 * priority (URL `?period=` -> user preference -> open period -> available ->
 * current calendar month) and resetting stale state on organization switches.
 */
export function WorkspacePeriodSync() {
  const { selectedOrganizationId, user, authStatus, isDevOrMockMode } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const location = useLocation();
  const isMock = isMockModeEnabled();

  const {
    selectedPeriod,
    setSelectedPeriod,
    setLivePeriods,
    preferredPeriod,
    syncOrganizationPeriods,
  } = useWorkspaceShell();

  const urlPeriod = useMemo(
    () => new URLSearchParams(location.search).get("period"),
    [location.search],
  );

  const canFetchLive =
    !isMock &&
    Boolean(organizationId) &&
    (authStatus === "authenticated" || isDevOrMockMode);

  const periodsQuery = useQuery({
    queryKey: ["bookkeeping", "periods", "shell", organizationId],
    queryFn: () => listFinancialPeriods({ organizationId }),
    enabled: canFetchLive,
  });

  const lastOrgRef = useRef<string | undefined>(undefined);
  const lastAppliedUrlPeriodRef = useRef<string | null>(null);
  const lastAppliedPrefRef = useRef<string | null>(null);
  const initializedOrgRef = useRef<string | undefined>(undefined);

  // Immediately clear stale previous-organization periods on org change
  useEffect(() => {
    if (!canFetchLive) return;
    if (lastOrgRef.current !== organizationId) {
      lastOrgRef.current = organizationId;
      initializedOrgRef.current = undefined;
      lastAppliedUrlPeriodRef.current = null;
      lastAppliedPrefRef.current = null;
      setLivePeriods([]);
      syncOrganizationPeriods({
        organizationId: organizationId ?? null,
        periods: [],
        status: "loading",
        error: null,
        hasMultipleOpenPeriods: false,
      });
    }
  }, [canFetchLive, organizationId, setLivePeriods, syncOrganizationPeriods]);

  // Synchronize live query state -> WorkspaceShellContext
  useEffect(() => {
    if (!canFetchLive || !organizationId) {
      if (isMock) {
        setLivePeriods(null);
      }
      return;
    }

    if (periodsQuery.isLoading || periodsQuery.isPending) {
      setLivePeriods([]);
      syncOrganizationPeriods({
        organizationId,
        periods: [],
        status: "loading",
        error: null,
        hasMultipleOpenPeriods: false,
      });
      return;
    }

    if (periodsQuery.isError) {
      setLivePeriods([]);
      syncOrganizationPeriods({
        organizationId,
        periods: [],
        status: "error",
        error: periodsQuery.error,
        hasMultipleOpenPeriods: false,
      });
      if (initializedOrgRef.current !== organizationId) {
        initializedOrgRef.current = organizationId;
        setSelectedPeriod(getCurrentCalendarPeriodCode());
      }
      return;
    }

    const periods = Array.isArray(periodsQuery.data) ? periodsQuery.data : [];
    const options = financialPeriodsToOptions(periods);
    const resolution = resolveInitialAccountingPeriod({
      periods,
      urlPeriod,
      preferredPeriod,
    });

    setLivePeriods(options);
    syncOrganizationPeriods({
      organizationId,
      periods,
      status: periods.length > 0 ? "ready" : "empty",
      error: null,
      hasMultipleOpenPeriods: resolution.hasMultipleOpenPeriods,
    });

    const isOrgFirstResolve = initializedOrgRef.current !== organizationId;
    const urlChanged = urlPeriod !== lastAppliedUrlPeriodRef.current;
    const prefJustLoaded =
      preferredPeriod !== null && preferredPeriod !== lastAppliedPrefRef.current;
    const currentStillValid =
      periods.length > 0
        ? periods.some((p) => p.period_code === selectedPeriod)
        : isValidPeriodCode(selectedPeriod);

    if (urlChanged && resolution.source === "url") {
      lastAppliedUrlPeriodRef.current = urlPeriod;
      initializedOrgRef.current = organizationId;
      if (selectedPeriod !== resolution.period) {
        setSelectedPeriod(resolution.period);
      }
      return;
    }

    if (isOrgFirstResolve || !currentStillValid) {
      initializedOrgRef.current = organizationId;
      lastAppliedUrlPeriodRef.current = urlPeriod;
      lastAppliedPrefRef.current = preferredPeriod;
      if (selectedPeriod !== resolution.period) {
        setSelectedPeriod(resolution.period);
      }
      return;
    }

    if (prefJustLoaded && resolution.source === "preference") {
      lastAppliedPrefRef.current = preferredPeriod;
      if (selectedPeriod !== resolution.period) {
        setSelectedPeriod(resolution.period);
      }
    }
  }, [
    canFetchLive,
    isMock,
    organizationId,
    periodsQuery.data,
    periodsQuery.error,
    periodsQuery.isError,
    periodsQuery.isLoading,
    periodsQuery.isPending,
    preferredPeriod,
    selectedPeriod,
    setLivePeriods,
    setSelectedPeriod,
    syncOrganizationPeriods,
    urlPeriod,
  ]);

  return null;
}
