import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ChangeEvent } from "react";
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
  approveBankAdjustment,
  completeReconciliationSession,
  createBankAccount,
  createManualMatch,
  createReconciliationSession,
  describeError,
  getBankAdjustmentSuggestion,
  getReconciliationReport,
  importBankCsvStatement,
  listBankAccounts,
  listBankTransactions,
  listReconciliationSessions,
  proposeBankAdjustment,
  reopenReconciliationSession,
  runBankMatching,
  unmatchBankTransaction,
} from "../../../lib/api";
import type {
  BankAdjustmentSuggestionOut,
  BankTransactionMatchStatus,
  BankTransactionOut,
  MatchTargetType,
  ReconciliationSessionOut,
} from "../../../types/api";
import { formatInr } from "../../../utils/inr";

export interface ReconciliationTabProps {
  organizationId?: string;
  selectedPeriodCode: string;
  isPeriodClosed: boolean;
  isMockMode: boolean;
  isStaff: boolean;
}

export function ReconciliationTab({
  organizationId,
  selectedPeriodCode,
  isPeriodClosed,
  isMockMode,
  isStaff,
}: ReconciliationTabProps) {
  const queryClient = useQueryClient();

  const [selectedBankId, setSelectedBankId] = useState("");
  const [matchStatusFilter, setMatchStatusFilter] = useState<
    "all" | BankTransactionMatchStatus
  >("all");

  // Create Bank Account
  const [bankAcctName, setBankAcctName] = useState("");
  const [bankName, setBankName] = useState("");
  const [last4, setLast4] = useState("");

  // Session Create
  const [stmtClosingBal, setStmtClosingBal] = useState("0.00");
  const [selectedSessionId, setSelectedSessionId] = useState("");

  // Manual match inputs
  const [manualTx, setManualTx] = useState<BankTransactionOut | null>(null);
  const [matchTargetType, setMatchTargetType] = useState<MatchTargetType>("invoice");
  const [matchTargetId, setMatchTargetId] = useState("");

  // AI suggestion state
  const [suggestion, setSuggestion] = useState<BankAdjustmentSuggestionOut | null>(null);

  const [confirmAction, setConfirmAction] = useState<
    | null
    | { kind: "unmatch"; tx: BankTransactionOut }
    | { kind: "manual_match"; tx: BankTransactionOut }
    | { kind: "approve_adjustment"; tx: BankTransactionOut }
    | { kind: "complete_session"; session: ReconciliationSessionOut }
    | { kind: "reopen_session"; session: ReconciliationSessionOut }
  >(null);

  const bankAccountsQuery = useQuery({
    queryKey: ["reconciliation", "bank-accounts", organizationId],
    queryFn: () => listBankAccounts({}, { organizationId }),
    enabled: !isMockMode,
  });

  const activeBankId = selectedBankId || bankAccountsQuery.data?.[0]?.id || "";

  const transactionsQuery = useQuery({
    queryKey: [
      "reconciliation",
      "transactions",
      activeBankId,
      selectedPeriodCode,
      matchStatusFilter,
      organizationId,
    ],
    queryFn: () =>
      listBankTransactions(
        {
          bank_account_id: activeBankId || undefined,
          period: selectedPeriodCode || undefined,
          match_status: matchStatusFilter === "all" ? undefined : matchStatusFilter,
          limit: 50,
        },
        { organizationId },
      ),
    enabled: !isMockMode && Boolean(activeBankId),
  });

  const sessionsQuery = useQuery({
    queryKey: [
      "reconciliation",
      "sessions",
      activeBankId,
      selectedPeriodCode,
      organizationId,
    ],
    queryFn: () =>
      listReconciliationSessions(
        {
          bank_account_id: activeBankId || undefined,
          period: selectedPeriodCode || undefined,
        },
        { organizationId },
      ),
    enabled: !isMockMode && Boolean(activeBankId),
  });

  const activeSessionId = selectedSessionId || sessionsQuery.data?.[0]?.id || "";

  const reportQuery = useQuery({
    queryKey: ["reconciliation", "report", activeSessionId, organizationId],
    queryFn: () => getReconciliationReport(activeSessionId, { organizationId }),
    enabled: !isMockMode && Boolean(activeSessionId),
  });

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: ["reconciliation"] });
    void queryClient.invalidateQueries({ queryKey: ["bookkeeping"] });
  };

  const createBankMutation = useMutation({
    mutationFn: () =>
      createBankAccount(
        {
          account_name: bankAcctName.trim(),
          bank_name: bankName.trim(),
          account_number_last4: last4.trim(),
          currency: "INR",
          opening_balance: "0.00",
        },
        { organizationId },
      ),
    onSuccess: (created) => {
      setBankAcctName("");
      setBankName("");
      setLast4("");
      setSelectedBankId(created.id);
      refreshAll();
    },
  });

  const importCsvMutation = useMutation({
    mutationFn: (file: File) =>
      importBankCsvStatement(activeBankId, file, undefined, { organizationId }),
    onSuccess: refreshAll,
  });

  const runMatchMutation = useMutation({
    mutationFn: () =>
      runBankMatching(
        activeBankId,
        {
          period: selectedPeriodCode || undefined,
          auto_apply_exact: true,
          date_tolerance_days: 14,
        },
        { organizationId },
      ),
    onSuccess: refreshAll,
  });

  const manualMatchMutation = useMutation({
    mutationFn: (txId: string) =>
      createManualMatch(
        {
          bank_transaction_id: txId,
          target_type: matchTargetType,
          target_id: matchTargetId.trim(),
          allow_partial: false,
          post_settlement_journal: true,
        },
        { organizationId },
      ),
    onSuccess: () => {
      setConfirmAction(null);
      setManualTx(null);
      setMatchTargetId("");
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const unmatchMutation = useMutation({
    mutationFn: ({ txId, reason }: { txId: string; reason: string }) =>
      unmatchBankTransaction(txId, reason, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const suggestAdjustmentMutation = useMutation({
    mutationFn: (txId: string) => getBankAdjustmentSuggestion(txId, { organizationId }),
    onSuccess: (data) => setSuggestion(data),
  });

  const proposeAdjustmentMutation = useMutation({
    mutationFn: (txId: string) => proposeBankAdjustment(txId, {}, { organizationId }),
    onSuccess: refreshAll,
  });

  const approveAdjustmentMutation = useMutation({
    mutationFn: ({ txId, reason }: { txId: string; reason: string }) =>
      approveBankAdjustment(txId, { notes: reason || null }, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      setSuggestion(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const createSessionMutation = useMutation({
    mutationFn: () =>
      createReconciliationSession(
        {
          bank_account_id: activeBankId,
          period: selectedPeriodCode,
          statement_closing_balance: stmtClosingBal.trim(),
        },
        { organizationId },
      ),
    onSuccess: (created) => {
      setSelectedSessionId(created.id);
      refreshAll();
    },
  });

  const completeSessionMutation = useMutation({
    mutationFn: (sessionId: string) =>
      completeReconciliationSession(sessionId, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const reopenSessionMutation = useMutation({
    mutationFn: ({ sessionId, reason }: { sessionId: string; reason: string }) =>
      reopenReconciliationSession(sessionId, reason, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const handleCsvChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !activeBankId) return;
    importCsvMutation.mutate(file);
    e.target.value = "";
  };

  const err =
    createBankMutation.error ??
    importCsvMutation.error ??
    runMatchMutation.error ??
    manualMatchMutation.error ??
    unmatchMutation.error ??
    suggestAdjustmentMutation.error ??
    proposeAdjustmentMutation.error ??
    approveAdjustmentMutation.error ??
    createSessionMutation.error ??
    completeSessionMutation.error ??
    reopenSessionMutation.error ??
    bankAccountsQuery.error ??
    transactionsQuery.error ??
    sessionsQuery.error;

  const bankAccounts = bankAccountsQuery.data ?? [];
  const transactions = transactionsQuery.data?.items ?? [];
  const sessions = sessionsQuery.data ?? [];
  const report = reportQuery.data;

  return (
    <div className="space-y-6">
      {Boolean(err) && (
        <ErrorBanner title="Reconciliation Error" {...describeError(err)} />
      )}

      {/* Bank Account Selector + CSV Import + Match Engine */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Bank Accounts & Statement Actions"
          subtitle="Separate `/api/v1/reconciliation/*` domain runtime"
          surface={2}
          className="lg:col-span-2"
        >
          {bankAccountsQuery.isLoading ? (
            <Spinner size="sm" label="Loading bank accounts..." />
          ) : bankAccounts.length === 0 ? (
            <EmptyState
              title="No bank accounts configured"
              description="Add a bank account on the right to import CSV statements and run matching."
            />
          ) : (
            <div className="space-y-4 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <select
                  aria-label="Select bank account"
                  value={activeBankId}
                  onChange={(e) => {
                    setSelectedBankId(e.target.value);
                    setSelectedSessionId("");
                  }}
                  className="h-9 rounded border border-border-default bg-surface-1 px-2.5 text-xs"
                >
                  {bankAccounts.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.account_name} · {b.bank_name} (••{b.account_number_last4})
                    </option>
                  ))}
                </select>

                <label className="inline-flex h-9 cursor-pointer items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-3 font-medium text-text-primary hover:bg-surface-hover">
                  {importCsvMutation.isPending
                    ? "Importing CSV..."
                    : "Import CSV Statement"}
                  <input
                    type="file"
                    accept=".csv"
                    className="hidden"
                    disabled={isMockMode || importCsvMutation.isPending}
                    onChange={handleCsvChange}
                  />
                </label>

                {isStaff && (
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={isMockMode || runMatchMutation.isPending}
                    onClick={() => runMatchMutation.mutate()}
                  >
                    {runMatchMutation.isPending ? "Matching..." : "Run Auto-Match"}
                  </Button>
                )}
              </div>

              {runMatchMutation.data && (
                <div className="rounded border border-success/40 bg-success/10 p-2.5 text-xs text-success">
                  Matching run complete: auto-applied exact matches updated in database.
                </div>
              )}
            </div>
          )}
        </Card>

        <Card title="Add Bank Account" surface={2}>
          <div className="space-y-2.5 text-xs">
            <input
              type="text"
              placeholder="Account Name (e.g. HDFC Operating)"
              value={bankAcctName}
              onChange={(e) => setBankAcctName(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5"
            />
            <input
              type="text"
              placeholder="Bank Name (e.g. HDFC Bank)"
              value={bankName}
              onChange={(e) => setBankName(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5"
            />
            <input
              type="text"
              placeholder="Last 4 digits (e.g. 4321)"
              maxLength={4}
              value={last4}
              onChange={(e) => setLast4(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 font-mono"
            />
            <Button
              variant="primary"
              size="sm"
              className="w-full"
              disabled={
                !isStaff ||
                isMockMode ||
                !bankAcctName.trim() ||
                !bankName.trim() ||
                !/^\d{4}$/.test(last4.trim()) ||
                createBankMutation.isPending
              }
              onClick={() => createBankMutation.mutate()}
            >
              {createBankMutation.isPending ? "Adding..." : "Create Bank Account"}
            </Button>
          </div>
        </Card>
      </div>

      {/* Transactions */}
      <Card
        title="Bank Statement Transactions"
        subtitle={`Showing ${transactions.length} transactions for period ${selectedPeriodCode || "All"}`}
        surface={1}
        action={
          <select
            aria-label="Filter match status"
            value={matchStatusFilter}
            onChange={(e) =>
              setMatchStatusFilter(e.target.value as "all" | BankTransactionMatchStatus)
            }
            className="h-8 rounded border border-border-default bg-surface-1 px-2 text-xs"
          >
            <option value="all">All Statuses</option>
            <option value="unmatched">Unmatched</option>
            <option value="matched">Matched</option>
            <option value="partially_matched">Partially Matched</option>
            <option value="adjusted">Adjusted</option>
            <option value="ambiguous">Ambiguous</option>
          </select>
        }
      >
        {transactionsQuery.isLoading ? (
          <Spinner size="sm" label="Loading statement lines..." />
        ) : transactions.length === 0 ? (
          <EmptyState
            title="No statement transactions found"
            description="Import a CSV statement or select a different match status / period filter."
          />
        ) : (
          <ul className="space-y-2.5">
            {transactions.map((tx) => (
              <li
                key={tx.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded border border-border-default bg-surface-2 p-3 text-xs"
              >
                <div className="min-w-0 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono font-semibold text-text-primary">
                      {tx.transaction_date}
                    </span>
                    <Badge
                      tone={
                        tx.match_status === "matched" || tx.match_status === "adjusted"
                          ? "success"
                          : tx.match_status === "ambiguous"
                            ? "danger"
                            : "warning"
                      }
                      label={tx.match_status}
                    />
                    <Badge tone="neutral" label={tx.direction} showDot={false} />
                    <span className="font-mono font-semibold text-text-primary">
                      {formatInr(tx.amount)}
                    </span>
                  </div>
                  <p className="truncate text-text-secondary">{tx.narration}</p>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  {isStaff && tx.match_status === "matched" && (
                    <Button
                      variant="danger"
                      size="sm"
                      disabled={isMockMode || isPeriodClosed}
                      onClick={() => setConfirmAction({ kind: "unmatch", tx })}
                    >
                      Unmatch
                    </Button>
                  )}
                  {(tx.match_status === "unmatched" ||
                    tx.match_status === "ambiguous" ||
                    tx.match_status === "partially_matched") && (
                    <>
                      {isStaff && (
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={isMockMode || isPeriodClosed}
                          onClick={() => setManualTx(tx)}
                        >
                          Manual Match
                        </Button>
                      )}
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={isMockMode}
                        onClick={() => suggestAdjustmentMutation.mutate(tx.id)}
                      >
                        AI Suggest
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={isMockMode || isPeriodClosed}
                        onClick={() => proposeAdjustmentMutation.mutate(tx.id)}
                      >
                        Propose Adj
                      </Button>
                      {isStaff && (
                        <Button
                          variant="primary"
                          size="sm"
                          disabled={isMockMode || isPeriodClosed}
                          onClick={() =>
                            setConfirmAction({ kind: "approve_adjustment", tx })
                          }
                        >
                          Approve Adj
                        </Button>
                      )}
                    </>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}

        {manualTx && (
          <div className="mt-4 space-y-2 rounded border border-border-strong bg-surface-1 p-3 text-xs">
            <div className="font-semibold text-text-primary">
              Manual Match for {manualTx.transaction_date} ({formatInr(manualTx.amount)})
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <select
                value={matchTargetType}
                onChange={(e) => setMatchTargetType(e.target.value as MatchTargetType)}
                className="h-8 rounded border border-border-default bg-surface-2 px-2 text-xs"
              >
                <option value="invoice">Invoice</option>
                <option value="expense">Expense</option>
                <option value="journal_entry">Journal Entry</option>
              </select>
              <input
                type="text"
                placeholder="Target entity UUID..."
                value={matchTargetId}
                onChange={(e) => setMatchTargetId(e.target.value)}
                className="h-8 flex-1 rounded border border-border-default bg-surface-2 px-2.5 font-mono text-xs"
              />
              <Button
                variant="primary"
                size="sm"
                disabled={!matchTargetId.trim()}
                onClick={() => setConfirmAction({ kind: "manual_match", tx: manualTx })}
              >
                Confirm Match
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setManualTx(null)}>
                Cancel
              </Button>
            </div>
          </div>
        )}

        {suggestion && (
          <div className="mt-4 rounded border border-border-default bg-surface-1 p-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <strong>
                Suggested Only (Not Posted or Approved): {suggestion.classification_label}
              </strong>
              <div className="flex items-center gap-1.5">
                <Badge tone="warning" label="Suggestion Only" showDot={false} />
                <Badge
                  tone="info"
                  label={`conf ${(suggestion.confidence * 100).toFixed(0)}%`}
                />
              </div>
            </div>
            <p className="mt-1 text-text-secondary">{suggestion.rationale}</p>
          </div>
        )}
      </Card>

      {/* Reconciliation Sessions & Report */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Reconciliation Sessions & Report"
          surface={1}
          className="lg:col-span-2"
        >
          {sessions.length === 0 ? (
            <EmptyState
              title="No reconciliation session for period"
              description="Start a session with your bank statement closing balance to compute reconciliation readiness."
            />
          ) : (
            <div className="space-y-4 text-xs">
              <ul className="space-y-2">
                {sessions.map((s) => (
                  <li
                    key={s.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded border border-border-default bg-surface-2 p-3"
                  >
                    <div>
                      <button
                        type="button"
                        onClick={() => setSelectedSessionId(s.id)}
                        className="font-semibold text-text-primary hover:underline"
                      >
                        Session {s.period} ({s.id.slice(0, 8)})
                      </button>
                      <Badge tone="neutral" label={s.status} className="ml-2" />
                      <div className="mt-0.5 font-mono text-[10.5px] text-text-muted">
                        Statement Closing {formatInr(s.statement_closing_balance)} · Book{" "}
                        {formatInr(s.book_closing_balance)} · Diff{" "}
                        {formatInr(s.difference_amount)}
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      {isStaff && s.status !== "completed" && (
                        <Button
                          variant="primary"
                          size="sm"
                          disabled={isMockMode || isPeriodClosed}
                          onClick={() =>
                            setConfirmAction({ kind: "complete_session", session: s })
                          }
                        >
                          Complete Session
                        </Button>
                      )}
                      {isStaff && s.status === "completed" && (
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={isMockMode || isPeriodClosed}
                          onClick={() =>
                            setConfirmAction({ kind: "reopen_session", session: s })
                          }
                        >
                          Reopen Session
                        </Button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>

              {report && (
                <div className="rounded border border-border-default bg-surface-2 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <strong>Reconciliation Report</strong>
                    <Badge
                      tone={report.ready_to_complete ? "success" : "warning"}
                      label={report.ready_to_complete ? "Ready to Complete" : "Blocked"}
                    />
                  </div>
                  <div className="mt-2 grid grid-cols-2 gap-2 font-mono text-[11px] sm:grid-cols-4">
                    <div>Matched: {report.matched_count}</div>
                    <div>Unmatched: {report.unmatched_count}</div>
                    <div>Ambiguous: {report.ambiguous_count}</div>
                    <div>Diff: {formatInr(report.unexplained_difference)}</div>
                  </div>
                  {(report.blocking_reasons?.length ?? 0) > 0 && (
                    <ul className="mt-2 list-disc pl-5 text-danger">
                      {report.blocking_reasons?.map((r, i) => (
                        <li key={i}>{r}</li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          )}
        </Card>

        <Card title="Start Reconciliation Session" surface={2}>
          <div className="space-y-2.5 text-xs">
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">
                Statement Closing Balance (INR)
              </span>
              <input
                type="text"
                value={stmtClosingBal}
                onChange={(e) => setStmtClosingBal(e.target.value)}
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 font-mono"
              />
            </label>
            <Button
              variant="primary"
              size="sm"
              className="w-full"
              disabled={
                !isStaff ||
                isMockMode ||
                !activeBankId ||
                !selectedPeriodCode ||
                createSessionMutation.isPending
              }
              onClick={() => createSessionMutation.mutate()}
            >
              {createSessionMutation.isPending ? "Creating..." : "Create Session"}
            </Button>
          </div>
        </Card>
      </div>

      {/* Confirmation Dialogs */}
      <ConfirmDialog
        open={confirmAction?.kind === "manual_match"}
        title="Confirm Manual Match?"
        description="Creates match link and posts settlement journal if enabled."
        confirmLabel="Confirm Manual Match"
        isPending={manualMatchMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction?.kind === "manual_match") {
            manualMatchMutation.mutate(confirmAction.tx.id);
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "unmatch"}
        title="Unmatch Bank Transaction?"
        description="Removes match allocation and reverses settlement if needed."
        confirmLabel="Confirm Unmatch"
        confirmVariant="danger"
        reasonLabel="Unmatch Reason"
        reasonRequired
        isPending={unmatchMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={(reason) => {
          if (confirmAction?.kind === "unmatch") {
            unmatchMutation.mutate({ txId: confirmAction.tx.id, reason });
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "approve_adjustment"}
        title="Approve Bank Adjustment & Post Journal?"
        description="Creates and posts an adjustment journal for this unmatched bank line."
        confirmLabel="Confirm Adjustment"
        reasonLabel="Notes (optional)"
        isPending={approveAdjustmentMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={(reason) => {
          if (confirmAction?.kind === "approve_adjustment") {
            approveAdjustmentMutation.mutate({
              txId: confirmAction.tx.id,
              reason,
            });
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "complete_session"}
        title="Complete Bank Reconciliation Session?"
        description="Locks reconciled lines for this period."
        confirmLabel="Confirm Complete Session"
        isPending={completeSessionMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction?.kind === "complete_session") {
            completeSessionMutation.mutate(confirmAction.session.id);
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "reopen_session"}
        title="Reopen Reconciliation Session?"
        description="Permits further matching adjustments for this period."
        confirmLabel="Confirm Reopen"
        reasonLabel="Audit Reason"
        reasonRequired
        isPending={reopenSessionMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={(reason) => {
          if (confirmAction?.kind === "reopen_session") {
            reopenSessionMutation.mutate({
              sessionId: confirmAction.session.id,
              reason,
            });
          }
        }}
      />
    </div>
  );
}
