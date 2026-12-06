import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ErrorBanner } from "../../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  Spinner,
} from "../../../components/ui";
import {
  closeFinancialPeriod,
  createFinancialPeriod,
  describeError,
  getMonthlyCloseStatus,
  reopenFinancialPeriod,
  runMonthlyClose,
} from "../../../lib/api";
import type { FinancialPeriodOut, MonthlyCloseRunResult } from "../../../types/api";
import { formatInr } from "../../../utils/inr";

export interface PeriodsAndCloseTabProps {
  organizationId?: string;
  periods: readonly FinancialPeriodOut[];
  selectedPeriodCode: string;
  onSelectPeriodCode: (code: string) => void;
  isMockMode: boolean;
  isStaff: boolean;
}

export function PeriodsAndCloseTab({
  organizationId,
  periods,
  selectedPeriodCode,
  onSelectPeriodCode,
  isMockMode,
  isStaff,
}: PeriodsAndCloseTabProps) {
  const queryClient = useQueryClient();
  const [newName, setNewName] = useState("");
  const [newCode, setNewCode] = useState("");
  const [newStartDate, setNewStartDate] = useState("");
  const [newEndDate, setNewEndDate] = useState("");
  const [autoPostEligible, setAutoPostEligible] = useState(false);
  const [completeReconIfReady, setCompleteReconIfReady] = useState(false);
  const [lastCloseResult, setLastCloseResult] = useState<MonthlyCloseRunResult | null>(
    null,
  );
  const [confirmAction, setConfirmAction] = useState<
    | null
    | { kind: "close_period"; period: FinancialPeriodOut }
    | { kind: "reopen_period"; period: FinancialPeriodOut }
    | { kind: "run_monthly_close" }
  >(null);

  const selectedPeriodObj = periods.find((p) => p.period_code === selectedPeriodCode);

  const closeStatusQuery = useQuery({
    queryKey: ["bookkeeping", "close-status", selectedPeriodCode, organizationId],
    queryFn: () => getMonthlyCloseStatus(selectedPeriodCode, {}, { organizationId }),
    enabled: !isMockMode && Boolean(selectedPeriodCode),
  });

  const invalidateAll = () => {
    void queryClient.invalidateQueries({ queryKey: ["bookkeeping"] });
  };

  const createPeriodMutation = useMutation({
    mutationFn: () =>
      createFinancialPeriod(
        {
          name: newName.trim(),
          period_code: newCode.trim(),
          start_date: newStartDate,
          end_date: newEndDate,
        },
        { organizationId },
      ),
    onSuccess: (created) => {
      setNewName("");
      setNewCode("");
      setNewStartDate("");
      setNewEndDate("");
      onSelectPeriodCode(created.period_code);
      invalidateAll();
    },
  });

  const closePeriodMutation = useMutation({
    mutationFn: (periodId: string) => closeFinancialPeriod(periodId, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      invalidateAll();
    },
    onError: () => setConfirmAction(null),
  });

  const reopenPeriodMutation = useMutation({
    mutationFn: ({ periodId, reason }: { periodId: string; reason: string }) =>
      reopenFinancialPeriod(periodId, reason, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      invalidateAll();
    },
    onError: () => setConfirmAction(null),
  });

  const runCloseMutation = useMutation({
    mutationFn: () =>
      runMonthlyClose(
        selectedPeriodCode,
        {
          currency: "INR",
          auto_post_eligible: autoPostEligible,
          complete_reconciliation_if_ready: completeReconIfReady,
        },
        { organizationId },
      ),
    onSuccess: (result) => {
      setConfirmAction(null);
      setLastCloseResult(result);
      invalidateAll();
    },
    onError: () => setConfirmAction(null),
  });

  const activeError =
    createPeriodMutation.error ??
    closePeriodMutation.error ??
    reopenPeriodMutation.error ??
    runCloseMutation.error ??
    closeStatusQuery.error;

  const summary = closeStatusQuery.data;

  return (
    <div className="space-y-6">
      {Boolean(activeError) && (
        <ErrorBanner
          title="Period / Monthly Close Error"
          {...describeError(activeError)}
        />
      )}

      {/* Monthly Close Readiness */}
      <Card
        title={`Monthly Close Readiness (${selectedPeriodCode || "Select Period"})`}
        subtitle="Backend-computed readiness counters, blocking reasons, and Trial Balance summary."
        surface={2}
        action={
          selectedPeriodCode && (
            <Button
              variant="primary"
              size="sm"
              disabled={
                !isStaff ||
                isMockMode ||
                selectedPeriodObj?.status === "closed" ||
                runCloseMutation.isPending
              }
              onClick={() => setConfirmAction({ kind: "run_monthly_close" })}
            >
              {runCloseMutation.isPending ? "Running..." : "Run Monthly Close"}
            </Button>
          )
        }
      >
        {!selectedPeriodCode ? (
          <EmptyState
            title="No financial period selected"
            description="Create a period below or select an existing period from the table."
          />
        ) : closeStatusQuery.isLoading ? (
          <Spinner size="sm" label="Computing close readiness..." />
        ) : summary ? (
          <div className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
              <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                <div className="text-text-muted">Period Status</div>
                <div className="mt-1">
                  <Badge
                    tone={selectedPeriodObj?.status === "closed" ? "neutral" : "success"}
                    label={
                      selectedPeriodObj?.status ??
                      (summary.period_status.is_closed ? "closed" : "open")
                    }
                  />
                </div>
              </div>
              <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                <div className="text-text-muted">Unposted Journals</div>
                <div className="mt-1 font-mono text-base font-semibold tabular-nums text-text-primary">
                  {summary.unposted_journals_count}
                </div>
              </div>
              <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                <div className="text-text-muted">Bookkeeping Reviews (Period)</div>
                <div className="mt-1 font-mono text-base font-semibold tabular-nums text-text-primary">
                  {summary.pending_review_count}
                </div>
              </div>
              <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                <div className="text-text-muted">Failed Docs / Extractions</div>
                <div className="mt-1 font-mono text-base font-semibold tabular-nums text-text-primary">
                  {summary.failed_documents_count} / {summary.failed_extractions_count}
                </div>
              </div>
              <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                <div className="text-text-muted">
                  Trial Balance ({summary.trial_balance.currency})
                </div>
                <div className="mt-1 font-mono text-xs font-semibold text-text-primary">
                  Dr {formatInr(summary.trial_balance.total_debits)} · Cr{" "}
                  {formatInr(summary.trial_balance.total_credits)}
                </div>
                <div className="mt-0.5 font-mono text-[10px] text-text-muted">
                  {summary.trial_balance.is_balanced
                    ? "Balanced"
                    : `Imbalance: ${formatInr(summary.trial_balance.imbalance_amount)}`}
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-4 border-t border-border-subtle pt-3 text-xs text-text-secondary">
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={autoPostEligible}
                  onChange={(e) => setAutoPostEligible(e.target.checked)}
                />
                <span>Auto-post eligible approved entries</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={completeReconIfReady}
                  onChange={(e) => setCompleteReconIfReady(e.target.checked)}
                />
                <span>Complete bank reconciliation if ready</span>
              </label>
            </div>

            {lastCloseResult && (
              <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-text-primary">
                    Last Monthly Close Run:
                  </span>
                  <Badge
                    tone={
                      (lastCloseResult.blocking_reasons?.length ?? 0) === 0
                        ? "success"
                        : "warning"
                    }
                    label={
                      (lastCloseResult.blocking_reasons?.length ?? 0) === 0
                        ? "Ready / Clean"
                        : `${lastCloseResult.blocking_reasons?.length} Blocker(s)`
                    }
                  />
                </div>
                {(lastCloseResult.blocking_reasons?.length ?? 0) > 0 && (
                  <ul className="mt-2 list-disc space-y-1 pl-5 text-danger">
                    {lastCloseResult.blocking_reasons?.map((reason, idx) => (
                      <li key={idx}>{reason}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </div>
        ) : null}
      </Card>

      {/* Financial Periods List + Create */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Financial Periods"
          subtitle="Open and closed accounting periods"
          surface={1}
          className="lg:col-span-2"
        >
          {periods.length === 0 ? (
            <EmptyState
              title="No financial periods created"
              description="Create your first monthly period (e.g. 2026-11) to begin posting."
            />
          ) : (
            <ul className="space-y-2.5">
              {periods.map((period) => {
                const isSelected = period.period_code === selectedPeriodCode;
                return (
                  <li
                    key={period.id}
                    className={`flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-control)] border p-3 text-xs ${
                      isSelected
                        ? "border-brand-forest bg-surface-2"
                        : "border-border-default bg-surface-1"
                    }`}
                  >
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => onSelectPeriodCode(period.period_code)}
                          className="font-semibold text-text-primary hover:text-brand-forest hover:underline"
                        >
                          {period.name} ({period.period_code})
                        </button>
                        <Badge
                          tone={period.status === "open" ? "success" : "neutral"}
                          label={period.status}
                        />
                      </div>
                      <div className="font-mono text-[10.5px] text-text-muted">
                        {period.start_date} → {period.end_date}
                        {period.reopen_reason
                          ? ` · Reopened: ${period.reopen_reason}`
                          : ""}
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      {isStaff && period.status === "open" && (
                        <Button
                          variant="danger"
                          size="sm"
                          disabled={isMockMode}
                          onClick={() =>
                            setConfirmAction({ kind: "close_period", period })
                          }
                        >
                          Close Period
                        </Button>
                      )}
                      {isStaff && period.status === "closed" && (
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={isMockMode}
                          onClick={() =>
                            setConfirmAction({ kind: "reopen_period", period })
                          }
                        >
                          Reopen Period
                        </Button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card
          title="Create Financial Period"
          subtitle="YYYY-MM period configuration"
          surface={2}
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">Period Name</span>
              <input
                type="text"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="November 2026"
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 text-xs"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">
                Period Code (YYYY-MM)
              </span>
              <input
                type="text"
                value={newCode}
                onChange={(e) => setNewCode(e.target.value)}
                placeholder="2026-11"
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 font-mono text-xs"
              />
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label className="block space-y-1">
                <span className="font-mono text-[10.5px] text-text-muted">
                  Start Date
                </span>
                <input
                  type="date"
                  value={newStartDate}
                  onChange={(e) => setNewStartDate(e.target.value)}
                  className="h-8 w-full rounded border border-border-default bg-surface-1 px-2 font-mono text-xs"
                />
              </label>
              <label className="block space-y-1">
                <span className="font-mono text-[10.5px] text-text-muted">End Date</span>
                <input
                  type="date"
                  value={newEndDate}
                  onChange={(e) => setNewEndDate(e.target.value)}
                  className="h-8 w-full rounded border border-border-default bg-surface-1 px-2 font-mono text-xs"
                />
              </label>
            </div>
            <Button
              variant="primary"
              size="sm"
              className="w-full"
              disabled={
                !isStaff ||
                isMockMode ||
                !newName.trim() ||
                !/^\d{4}-\d{2}$/.test(newCode.trim()) ||
                !newStartDate ||
                !newEndDate ||
                createPeriodMutation.isPending
              }
              onClick={() => createPeriodMutation.mutate()}
            >
              {createPeriodMutation.isPending ? "Creating..." : "Create Period"}
            </Button>
          </div>
        </Card>
      </div>

      {/* Confirmation Dialogs */}
      <ConfirmDialog
        open={confirmAction?.kind === "close_period"}
        title="Close Financial Period?"
        description={
          confirmAction?.kind === "close_period"
            ? `Closing ${confirmAction.period.period_code} locks all posting actions (invoices, expenses, journals, reconciliation) until explicitly reopened.`
            : ""
        }
        confirmLabel="Confirm Close Period"
        confirmVariant="danger"
        isPending={closePeriodMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction?.kind === "close_period") {
            closePeriodMutation.mutate(confirmAction.period.id);
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "reopen_period"}
        title="Reopen Closed Period?"
        description={
          confirmAction?.kind === "reopen_period"
            ? `Reopening ${confirmAction.period.period_code} logs an audit entry and permits postings again.`
            : ""
        }
        confirmLabel="Confirm Reopen Period"
        reasonLabel="Audit Reason for Reopening"
        reasonRequired
        isPending={reopenPeriodMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={(reason) => {
          if (confirmAction?.kind === "reopen_period") {
            reopenPeriodMutation.mutate({ periodId: confirmAction.period.id, reason });
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "run_monthly_close"}
        title="Run Bookkeeping Monthly Close?"
        description={`Execute deterministic close checks for period ${selectedPeriodCode}?`}
        confirmLabel="Confirm Run Close"
        isPending={runCloseMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => runCloseMutation.mutate()}
      />
    </div>
  );
}
