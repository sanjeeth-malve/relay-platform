import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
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
  createIdempotencyKey,
  createJournal,
  describeError,
  getGeneralLedger,
  getTrialBalance,
  listAccounts,
  listJournals,
  postJournal,
  reverseJournal,
} from "../../../lib/api";
import type { JournalEntryOut, JournalLineInput } from "../../../types/api";
import { formatInr } from "../../../utils/inr";
import { getPeriodDateBounds } from "../../../utils/periodUtils";

export interface JournalsAndReportsTabProps {
  organizationId?: string;
  selectedPeriodCode: string;
  isPeriodClosed: boolean;
  isMockMode: boolean;
  isStaff: boolean;
}

export function JournalsAndReportsTab({
  organizationId,
  selectedPeriodCode,
  isPeriodClosed,
  isMockMode,
  isStaff,
}: JournalsAndReportsTabProps) {
  const queryClient = useQueryClient();
  const periodDefaultDate = getPeriodDateBounds(selectedPeriodCode).defaultDate;
  const [entryDate, setEntryDate] = useState(periodDefaultDate);
  const [entryDateDirty, setEntryDateDirty] = useState(false);

  useEffect(() => {
    if (!entryDateDirty) {
      setEntryDate(periodDefaultDate);
    }
  }, [entryDateDirty, periodDefaultDate]);
  const [memo, setMemo] = useState("");
  const [lines, setLines] = useState<JournalLineInput[]>([
    { account_id: "", debit: "1000.00", credit: "0.00" },
    { account_id: "", debit: "0.00", credit: "1000.00" },
  ]);
  const [glAccountFilter, setGlAccountFilter] = useState("");
  const [draftIdempotencyKey, setDraftIdempotencyKey] = useState(() =>
    createIdempotencyKey("manual_jnl"),
  );
  const [confirmAction, setConfirmAction] = useState<
    | null
    | { kind: "post_journal"; journal: JournalEntryOut }
    | { kind: "reverse_journal"; journal: JournalEntryOut }
  >(null);

  const accountsQuery = useQuery({
    queryKey: ["bookkeeping", "accounts", "for-journals", organizationId],
    queryFn: () => listAccounts({ active_only: true }, { organizationId }),
    enabled: !isMockMode,
  });

  const journalsQuery = useQuery({
    queryKey: ["bookkeeping", "journals", selectedPeriodCode, organizationId],
    queryFn: () =>
      listJournals(
        { period: selectedPeriodCode || undefined, limit: 50 },
        { organizationId },
      ),
    enabled: !isMockMode,
  });

  const glQuery = useQuery({
    queryKey: [
      "bookkeeping",
      "general-ledger",
      selectedPeriodCode,
      glAccountFilter,
      organizationId,
    ],
    queryFn: () =>
      getGeneralLedger(
        {
          period: selectedPeriodCode || undefined,
          account_id: glAccountFilter || undefined,
          limit: 50,
        },
        { organizationId },
      ),
    enabled: !isMockMode,
  });

  const tbQuery = useQuery({
    queryKey: ["bookkeeping", "trial-balance", selectedPeriodCode, organizationId],
    queryFn: () =>
      getTrialBalance(
        { period: selectedPeriodCode || undefined, include_zero_balance: false },
        { organizationId },
      ),
    enabled: !isMockMode,
  });

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: ["bookkeeping"] });
  };

  const createMutation = useMutation({
    mutationFn: () =>
      createJournal(
        {
          entry_date: entryDate,
          period: selectedPeriodCode || undefined,
          memo: memo.trim(),
          currency: "INR",
          source_type: "manual_adjustment",
          idempotency_key: draftIdempotencyKey,
          auto_post: false,
          lines,
        },
        { organizationId },
      ),
    onSuccess: () => {
      setMemo("");
      setDraftIdempotencyKey(createIdempotencyKey("manual_jnl"));
      refreshAll();
    },
  });

  const postMutation = useMutation({
    mutationFn: (journalId: string) => postJournal(journalId, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const reverseMutation = useMutation({
    mutationFn: ({ journalId, reason }: { journalId: string; reason: string }) =>
      reverseJournal(journalId, { reason }, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const err =
    createMutation.error ??
    postMutation.error ??
    reverseMutation.error ??
    journalsQuery.error ??
    glQuery.error ??
    tbQuery.error;

  const accounts = accountsQuery.data ?? [];
  const journals = journalsQuery.data?.items ?? [];
  const gl = glQuery.data;
  const tb = tbQuery.data;

  const updateLine = (idx: number, patch: Partial<JournalLineInput>) => {
    setLines((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
  };

  return (
    <div className="space-y-6">
      {Boolean(err) && (
        <ErrorBanner title="Journals / Reports Error" {...describeError(err)} />
      )}

      {/* Trial Balance Summary */}
      <Card
        title="Trial Balance"
        subtitle={`Authoritative backend totals for period ${selectedPeriodCode || "All"}`}
        surface={2}
        action={
          tb && (
            <Badge
              tone={tb.is_balanced ? "success" : "danger"}
              label={
                tb.is_balanced
                  ? `Balanced (${tb.currency})`
                  : `Imbalance: ${formatInr(tb.imbalance_amount)}`
              }
            />
          )
        }
      >
        {tbQuery.isLoading ? (
          <Spinner size="sm" label="Loading Trial Balance..." />
        ) : !tb || (tb.rows?.length ?? 0) === 0 ? (
          <EmptyState
            title="No posted ledger activity yet"
            description="Post invoices, expenses, or journal entries to populate the Trial Balance."
          />
        ) : (
          <div className="space-y-3">
            <div className="flex flex-wrap gap-6 font-mono text-xs">
              <div>
                Total Debits:{" "}
                <strong className="text-text-primary">
                  {formatInr(tb.total_debits)}
                </strong>
              </div>
              <div>
                Total Credits:{" "}
                <strong className="text-text-primary">
                  {formatInr(tb.total_credits)}
                </strong>
              </div>
              <div>
                Net Debits / Credits:{" "}
                <strong className="text-text-primary">
                  {formatInr(tb.total_net_debits)} / {formatInr(tb.total_net_credits)}
                </strong>
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-border-default font-mono text-[10.5px] uppercase text-text-muted">
                    <th className="py-2 pr-3">Code</th>
                    <th className="py-2 pr-3">Account</th>
                    <th className="py-2 pr-3">Type</th>
                    <th className="py-2 pr-3 text-right">Debit</th>
                    <th className="py-2 pr-3 text-right">Credit</th>
                    <th className="py-2 pr-3 text-right">Net Debit</th>
                    <th className="py-2 text-right">Net Credit</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {tb.rows?.map((row) => (
                    <tr key={row.account_id}>
                      <td className="py-1.5 pr-3 font-mono">{row.account_code}</td>
                      <td className="py-1.5 pr-3">{row.account_name}</td>
                      <td className="py-1.5 pr-3 font-mono">{row.account_type}</td>
                      <td className="py-1.5 pr-3 text-right font-mono tabular-nums">
                        {formatInr(row.total_debit)}
                      </td>
                      <td className="py-1.5 pr-3 text-right font-mono tabular-nums">
                        {formatInr(row.total_credit)}
                      </td>
                      <td className="py-1.5 pr-3 text-right font-mono tabular-nums">
                        {formatInr(row.net_debit)}
                      </td>
                      <td className="py-1.5 text-right font-mono tabular-nums">
                        {formatInr(row.net_credit)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </Card>

      {/* Journals List & Manual Entry */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Journal Entries"
          subtitle={`${journals.length} journal entries`}
          surface={1}
          className="lg:col-span-2"
        >
          {journalsQuery.isLoading ? (
            <Spinner size="sm" label="Loading journals..." />
          ) : journals.length === 0 ? (
            <EmptyState
              title="No journals in this period"
              description="Draft or posted double-entry journals appear here."
            />
          ) : (
            <ul className="space-y-2.5">
              {journals.map((j) => (
                <li
                  key={j.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded border border-border-default bg-surface-2 p-3 text-xs"
                >
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono font-semibold text-text-primary">
                        {j.entry_number}
                      </span>
                      <Badge
                        tone={
                          j.status === "posted"
                            ? "success"
                            : j.status === "reversed"
                              ? "danger"
                              : "warning"
                        }
                        label={j.status}
                      />
                      <Badge tone="neutral" label={j.source_type} showDot={false} />
                    </div>
                    <p className="mt-0.5 text-text-secondary">{j.memo}</p>
                    <div className="mt-0.5 font-mono text-[10.5px] text-text-muted">
                      {j.entry_date} · Dr {formatInr(j.total_debit)} / Cr{" "}
                      {formatInr(j.total_credit)}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {isStaff && j.status === "draft" && (
                      <Button
                        variant="primary"
                        size="sm"
                        disabled={isMockMode || isPeriodClosed}
                        onClick={() =>
                          setConfirmAction({ kind: "post_journal", journal: j })
                        }
                      >
                        Post Journal
                      </Button>
                    )}
                    {isStaff && j.status === "posted" && !j.reversed_by_journal_id && (
                      <Button
                        variant="danger"
                        size="sm"
                        disabled={isMockMode || isPeriodClosed}
                        onClick={() =>
                          setConfirmAction({ kind: "reverse_journal", journal: j })
                        }
                      >
                        Reverse
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="New Manual Journal"
          subtitle="Draft entry validated by backend"
          surface={2}
        >
          <div className="space-y-2.5 text-xs">
            <input
              type="date"
              aria-label="Journal entry date"
              value={entryDate}
              onChange={(e) => {
                setEntryDateDirty(true);
                setEntryDate(e.target.value);
              }}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2 font-mono"
            />
            <input
              type="text"
              placeholder="Journal Memo (e.g. Monthly depreciation accrual)"
              value={memo}
              onChange={(e) => setMemo(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5"
            />
            <div className="space-y-2">
              {lines.map((line, idx) => (
                <div
                  key={idx}
                  className="grid grid-cols-3 gap-1.5 rounded border border-border-subtle bg-surface-1 p-2"
                >
                  <select
                    aria-label={`Line ${idx + 1} account`}
                    value={line.account_id}
                    onChange={(e) => updateLine(idx, { account_id: e.target.value })}
                    className="col-span-3 h-7 rounded border border-border-default bg-surface-elevated px-1.5 text-[11px]"
                  >
                    <option value="">Select Account...</option>
                    {accounts.map((acc) => (
                      <option key={acc.id} value={acc.id}>
                        {acc.code} · {acc.name}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    placeholder="Debit"
                    value={line.debit}
                    onChange={(e) => updateLine(idx, { debit: e.target.value })}
                    className="col-span-1 h-7 rounded border border-border-default bg-surface-elevated px-1.5 font-mono text-[11px]"
                  />
                  <input
                    type="text"
                    placeholder="Credit"
                    value={line.credit}
                    onChange={(e) => updateLine(idx, { credit: e.target.value })}
                    className="col-span-1 h-7 rounded border border-border-default bg-surface-elevated px-1.5 font-mono text-[11px]"
                  />
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={lines.length <= 2}
                    onClick={() => setLines((prev) => prev.filter((_, i) => i !== idx))}
                  >
                    Remove
                  </Button>
                </div>
              ))}
              <Button
                variant="ghost"
                size="sm"
                onClick={() =>
                  setLines((prev) => [
                    ...prev,
                    { account_id: "", debit: "0.00", credit: "0.00" },
                  ])
                }
              >
                + Add Line
              </Button>
            </div>
            <Button
              variant="primary"
              size="sm"
              className="w-full"
              disabled={
                !isStaff ||
                isMockMode ||
                !memo.trim() ||
                lines.some((l) => !l.account_id) ||
                createMutation.isPending
              }
              onClick={() => createMutation.mutate()}
            >
              {createMutation.isPending ? "Saving..." : "Save Draft Journal"}
            </Button>
          </div>
        </Card>
      </div>

      {/* General Ledger Table */}
      <Card
        title="General Ledger"
        subtitle={`Chronological posted movements (${gl?.total ?? 0} total rows)`}
        surface={1}
        action={
          <select
            aria-label="Filter GL by account"
            value={glAccountFilter}
            onChange={(e) => setGlAccountFilter(e.target.value)}
            className="h-8 rounded border border-border-default bg-surface-1 px-2 text-xs"
          >
            <option value="">All Accounts</option>
            {accounts.map((acc) => (
              <option key={acc.id} value={acc.id}>
                {acc.code} · {acc.name}
              </option>
            ))}
          </select>
        }
      >
        {glQuery.isLoading ? (
          <Spinner size="sm" label="Loading General Ledger..." />
        ) : !gl || (gl.rows?.length ?? 0) === 0 ? (
          <EmptyState
            title="No General Ledger postings"
            description="Posted journal lines for the selected period/account will appear here."
          />
        ) : (
          <div className="max-h-96 overflow-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-border-default font-mono text-[10.5px] uppercase text-text-muted">
                  <th className="py-2 pr-3">Date</th>
                  <th className="py-2 pr-3">Entry #</th>
                  <th className="py-2 pr-3">Account</th>
                  <th className="py-2 pr-3">Memo</th>
                  <th className="py-2 pr-3 text-right">Debit</th>
                  <th className="py-2 pr-3 text-right">Credit</th>
                  <th className="py-2 text-right">Running Bal</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-subtle">
                {gl.rows?.map((row) => (
                  <tr key={row.line_id}>
                    <td className="py-1.5 pr-3 font-mono">{row.entry_date}</td>
                    <td className="py-1.5 pr-3 font-mono">{row.entry_number}</td>
                    <td className="py-1.5 pr-3">
                      {row.account_code} {row.account_name}
                    </td>
                    <td className="py-1.5 pr-3 text-text-secondary">{row.memo}</td>
                    <td className="py-1.5 pr-3 text-right font-mono tabular-nums">
                      {formatInr(row.debit)}
                    </td>
                    <td className="py-1.5 pr-3 text-right font-mono tabular-nums">
                      {formatInr(row.credit)}
                    </td>
                    <td className="py-1.5 text-right font-mono font-semibold tabular-nums">
                      {formatInr(row.running_balance)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <ConfirmDialog
        open={confirmAction?.kind === "post_journal"}
        title="Post Draft Journal?"
        description={
          confirmAction?.kind === "post_journal"
            ? `Posts journal ${confirmAction.journal.entry_number} (${formatInr(confirmAction.journal.total_debit)}) permanently to the General Ledger.`
            : ""
        }
        confirmLabel="Confirm Post Journal"
        isPending={postMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction?.kind === "post_journal") {
            postMutation.mutate(confirmAction.journal.id);
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "reverse_journal"}
        title="Reverse Posted Journal?"
        description={
          confirmAction?.kind === "reverse_journal"
            ? `Creates a contra reversal entry for ${confirmAction.journal.entry_number}.`
            : ""
        }
        confirmLabel="Confirm Reverse Journal"
        confirmVariant="danger"
        reasonLabel="Reversal Reason"
        reasonRequired
        isPending={reverseMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={(reason) => {
          if (confirmAction?.kind === "reverse_journal") {
            reverseMutation.mutate({ journalId: confirmAction.journal.id, reason });
          }
        }}
      />
    </div>
  );
}
