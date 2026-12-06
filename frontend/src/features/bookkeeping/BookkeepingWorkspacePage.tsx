import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import { Badge, PageHeader } from "../../components/ui";
import { CONTROL_SELECT_CLASS, TabsBar } from "../../components/ui/FormPrimitives";
import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import { useUserProfile } from "../../hooks/useUserProfile";
import { describeError, isMockModeEnabled, listFinancialPeriods } from "../../lib/api";
import { AccountsAndPartiesTab } from "./tabs/AccountsAndPartiesTab";
import { InvoicesAndExpensesTab } from "./tabs/InvoicesAndExpensesTab";
import { JournalsAndReportsTab } from "./tabs/JournalsAndReportsTab";
import { PeriodsAndCloseTab } from "./tabs/PeriodsAndCloseTab";
import { ReconciliationTab } from "./tabs/ReconciliationTab";
import { ReportsTab } from "./tabs/ReportsTab";

type BookkeepingTabId =
  "periods" | "accounts" | "invoices" | "journals" | "reconciliation" | "reports";

const TABS: { id: BookkeepingTabId; label: string }[] = [
  { id: "periods", label: "Periods & Close" },
  { id: "accounts", label: "COA & Parties" },
  { id: "invoices", label: "Invoices & Expenses" },
  { id: "journals", label: "Journals, GL & Trial Balance" },
  { id: "reconciliation", label: "Bank Reconciliation" },
  { id: "reports", label: "Reports & Exports" },
];

export function BookkeepingWorkspacePage() {
  const { tab } = useParams();
  const [searchParams] = useSearchParams();
  const urlPeriod = searchParams.get("period") ?? "";
  const navigate = useNavigate();
  const { role, user, selectedOrganizationId } = useAuthRole();
  const { preferences } = useUserProfile();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const isMockMode = isMockModeEnabled();
  const isStaff = role === "reviewer" || role === "admin";

  const activeTab: BookkeepingTabId = TABS.some((t) => t.id === tab)
    ? (tab as BookkeepingTabId)
    : "periods";

  const periodsQuery = useQuery({
    queryKey: ["bookkeeping", "periods", organizationId],
    queryFn: () => listFinancialPeriods({ organizationId }),
    enabled: !isMockMode,
  });

  const periods = useMemo(
    () => (Array.isArray(periodsQuery.data) ? periodsQuery.data : []),
    [periodsQuery.data],
  );
  const [selectedPeriodCode, setSelectedPeriodCode] = useState("");
  const appliedUrlPeriodRef = useRef<string | null>(null);
  const {
    selectedPeriod: shellSelectedPeriod,
    setSelectedPeriod: setShellSelectedPeriod,
    setLivePeriods,
    periodsStatus,
  } = useWorkspaceShell();

  useEffect(() => {
    if (periodsStatus !== "idle" || periods.length === 0) return;
    setLivePeriods(
      periods.map((p) => ({
        id: p.period_code,
        label: `${p.name} (${p.period_code})`,
        shortLabel: p.period_code,
        fiscalQuarterLabel: p.status,
      })),
    );
    return () => {
      setLivePeriods(null);
    };
  }, [periods, periodsStatus, setLivePeriods]);

  const selectPeriod = (nextPeriod: string) => {
    setSelectedPeriodCode(nextPeriod);
    setShellSelectedPeriod(nextPeriod);
  };

  useEffect(() => {
    if (periods.length === 0) return;
    if (urlPeriod && urlPeriod !== appliedUrlPeriodRef.current) {
      const matched = periods.find((p) => p.period_code === urlPeriod);
      appliedUrlPeriodRef.current = urlPeriod;
      if (matched) {
        setSelectedPeriodCode(matched.period_code);
        setShellSelectedPeriod(matched.period_code);
        return;
      }
    }
    if (!selectedPeriodCode) {
      const shellMatch =
        periodsStatus === "ready" && shellSelectedPeriod
          ? periods.find((p) => p.period_code === shellSelectedPeriod)
          : undefined;
      const preferred = preferences.default_period
        ? periods.find((p) => p.period_code === preferences.default_period)
        : undefined;
      const open =
        shellMatch ?? periods.find((p) => p.status === "open") ?? preferred ?? periods[0];
      if (open) {
        setSelectedPeriodCode(open.period_code);
        setShellSelectedPeriod(open.period_code);
      }
    }
  }, [
    periods,
    selectedPeriodCode,
    preferences.default_period,
    periodsStatus,
    shellSelectedPeriod,
    urlPeriod,
    setShellSelectedPeriod,
  ]);

  useEffect(() => {
    if (
      selectedPeriodCode &&
      shellSelectedPeriod &&
      shellSelectedPeriod !== selectedPeriodCode &&
      periods.some((p) => p.period_code === shellSelectedPeriod)
    ) {
      setSelectedPeriodCode(shellSelectedPeriod);
    }
  }, [shellSelectedPeriod, selectedPeriodCode, periods]);

  const activePeriod = periods.find((p) => p.period_code === selectedPeriodCode);
  const isPeriodClosed = activePeriod?.status === "closed";

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Books and Reports"
        title="Bookkeeping & Ledger Workspace"
        description="Manage financial periods, Chart of Accounts, GST-validated invoices and expenses, balanced double-entry journals, Trial Balance, and Bank Reconciliation."
        badge={
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              tone={isMockMode ? "warning" : "success"}
              label={isMockMode ? "Mock Mode" : "Live Ledger"}
            />
            {selectedPeriodCode && (
              <Badge
                tone={isPeriodClosed ? "neutral" : "info"}
                label={`Period ${selectedPeriodCode} (${activePeriod?.status ?? "open"})`}
              />
            )}
          </div>
        }
        actions={
          periods.length > 0 ? (
            <select
              aria-label="Active financial period"
              value={selectedPeriodCode}
              onChange={(e) => selectPeriod(e.target.value)}
              className={`${CONTROL_SELECT_CLASS} w-auto max-w-[260px] font-mono text-xs`}
            >
              {periods.map((p) => (
                <option key={p.id} value={p.period_code}>
                  {p.period_code} · {p.name} ({p.status})
                </option>
              ))}
            </select>
          ) : undefined
        }
      />

      {isMockMode && (
        <ErrorBanner
          tone="warning"
          title="Mock Mode Active"
          message="Bookkeeping ledger tabs require live backend endpoints (`VITE_USE_MOCKS=false`). Read-only UI layout is rendered without fabricated ledger rows."
        />
      )}

      {periodsQuery.error && (
        <ErrorBanner
          title="Could not load financial periods"
          {...describeError(periodsQuery.error)}
        />
      )}

      {/* Workspace Tabs */}
      <TabsBar
        ariaLabel="Bookkeeping sections"
        mode="buttons"
        tabs={TABS}
        activeTab={activeTab}
        onChange={(tabId) => navigate(`/bookkeeping/${tabId}`)}
      />

      {activeTab === "periods" && (
        <PeriodsAndCloseTab
          organizationId={organizationId}
          periods={periods}
          selectedPeriodCode={selectedPeriodCode}
          onSelectPeriodCode={selectPeriod}
          isMockMode={isMockMode}
          isStaff={isStaff}
        />
      )}

      {activeTab === "accounts" && (
        <AccountsAndPartiesTab
          organizationId={organizationId}
          isMockMode={isMockMode}
          isStaff={isStaff}
        />
      )}

      {activeTab === "invoices" && (
        <InvoicesAndExpensesTab
          organizationId={organizationId}
          selectedPeriodCode={selectedPeriodCode}
          isPeriodClosed={isPeriodClosed}
          isMockMode={isMockMode}
          isStaff={isStaff}
        />
      )}

      {activeTab === "journals" && (
        <JournalsAndReportsTab
          organizationId={organizationId}
          selectedPeriodCode={selectedPeriodCode}
          isPeriodClosed={isPeriodClosed}
          isMockMode={isMockMode}
          isStaff={isStaff}
        />
      )}

      {activeTab === "reconciliation" && (
        <ReconciliationTab
          organizationId={organizationId}
          selectedPeriodCode={selectedPeriodCode}
          isPeriodClosed={isPeriodClosed}
          isMockMode={isMockMode}
          isStaff={isStaff}
        />
      )}

      {activeTab === "reports" && (
        <ReportsTab
          organizationId={organizationId}
          selectedPeriodCode={selectedPeriodCode}
          isMockMode={isMockMode}
        />
      )}
    </div>
  );
}
