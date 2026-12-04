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
  createAccount,
  createParty,
  deleteAccount,
  describeError,
  listAccounts,
  listParties,
  postPartyOpeningBalance,
  seedDefaultAccounts,
} from "../../../lib/api";
import type { AccountOut, AccountType, PartyType } from "../../../types/api";
import { formatInr } from "../../../utils/inr";

export interface AccountsAndPartiesTabProps {
  organizationId?: string;
  isMockMode: boolean;
  isStaff: boolean;
}

export function AccountsAndPartiesTab({
  organizationId,
  isMockMode,
  isStaff,
}: AccountsAndPartiesTabProps) {
  const queryClient = useQueryClient();
  const [accTypeFilter, setAccTypeFilter] = useState<"all" | AccountType>("all");
  const [accCode, setAccCode] = useState("");
  const [accName, setAccName] = useState("");
  const [accType, setAccType] = useState<AccountType>("expense");

  const [partyFilter, setPartyFilter] = useState<"all" | PartyType>("all");
  const [partyName, setPartyName] = useState("");
  const [partyType, setPartyType] = useState<PartyType>("supplier");
  const [partyGstin, setPartyGstin] = useState("");
  const [partyOpeningBal, setPartyOpeningBal] = useState("0.00");

  const [confirmTarget, setConfirmTarget] = useState<
    | null
    | { kind: "deactivate_account"; account: AccountOut }
    | { kind: "post_opening"; partyId: string; partyName: string }
    | { kind: "seed_accounts" }
  >(null);

  const accountsQuery = useQuery({
    queryKey: ["bookkeeping", "accounts", accTypeFilter, organizationId],
    queryFn: () =>
      listAccounts(
        {
          account_type: accTypeFilter === "all" ? undefined : accTypeFilter,
          active_only: false,
        },
        { organizationId },
      ),
    enabled: !isMockMode,
  });

  const partiesQuery = useQuery({
    queryKey: ["bookkeeping", "parties", partyFilter, organizationId],
    queryFn: () =>
      listParties(
        {
          party_type: partyFilter === "all" ? undefined : partyFilter,
        },
        { organizationId },
      ),
    enabled: !isMockMode,
  });

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: ["bookkeeping", "accounts"] });
    void queryClient.invalidateQueries({ queryKey: ["bookkeeping", "parties"] });
  };

  const seedMutation = useMutation({
    mutationFn: () => seedDefaultAccounts("INR", { organizationId }),
    onSuccess: () => {
      setConfirmTarget(null);
      refreshAll();
    },
    onError: () => setConfirmTarget(null),
  });

  const createAccMutation = useMutation({
    mutationFn: () =>
      createAccount(
        {
          code: accCode.trim(),
          name: accName.trim(),
          account_type: accType,
          currency: "INR",
          is_system: false,
        },
        { organizationId },
      ),
    onSuccess: () => {
      setAccCode("");
      setAccName("");
      refreshAll();
    },
  });

  const deleteAccMutation = useMutation({
    mutationFn: (accountId: string) => deleteAccount(accountId, { organizationId }),
    onSuccess: () => {
      setConfirmTarget(null);
      refreshAll();
    },
    onError: () => setConfirmTarget(null),
  });

  const createPartyMutation = useMutation({
    mutationFn: () =>
      createParty(
        {
          name: partyName.trim(),
          party_type: partyType,
          gstin: partyGstin.trim() || null,
          opening_balance: partyOpeningBal.trim() || "0.00",
          opening_balance_currency: "INR",
          opening_balance_side:
            Number(partyOpeningBal) > 0
              ? partyType === "supplier"
                ? "credit"
                : "debit"
              : "none",
          allow_potential_duplicate: false,
        },
        { organizationId },
      ),
    onSuccess: () => {
      setPartyName("");
      setPartyGstin("");
      setPartyOpeningBal("0.00");
      refreshAll();
    },
  });

  const postOpeningMutation = useMutation({
    mutationFn: (partyId: string) => postPartyOpeningBalance(partyId, { organizationId }),
    onSuccess: () => {
      setConfirmTarget(null);
      refreshAll();
    },
    onError: () => setConfirmTarget(null),
  });

  const err =
    seedMutation.error ??
    createAccMutation.error ??
    deleteAccMutation.error ??
    createPartyMutation.error ??
    postOpeningMutation.error ??
    accountsQuery.error ??
    partiesQuery.error;

  const accounts = accountsQuery.data ?? [];
  const parties = partiesQuery.data ?? [];

  return (
    <div className="space-y-6">
      {Boolean(err) && (
        <ErrorBanner title="Accounts / Parties Error" {...describeError(err)} />
      )}

      {/* Chart of Accounts */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Chart of Accounts"
          subtitle={`${accounts.length} ledger accounts configured`}
          surface={1}
          className="lg:col-span-2"
          action={
            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label="Filter account type"
                value={accTypeFilter}
                onChange={(e) => setAccTypeFilter(e.target.value as "all" | AccountType)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 text-xs"
              >
                <option value="all">All Types</option>
                <option value="asset">Asset</option>
                <option value="liability">Liability</option>
                <option value="equity">Equity</option>
                <option value="income">Income</option>
                <option value="expense">Expense</option>
              </select>
              {isStaff && (
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={isMockMode || seedMutation.isPending}
                  onClick={() => setConfirmTarget({ kind: "seed_accounts" })}
                >
                  Seed Standard COA
                </Button>
              )}
            </div>
          }
        >
          {accountsQuery.isLoading ? (
            <Spinner size="sm" label="Loading Chart of Accounts..." />
          ) : accounts.length === 0 ? (
            <EmptyState
              title="No accounts yet"
              description="Seed Indian standard Chart of Accounts or add custom ledger accounts."
            />
          ) : (
            <div className="max-h-96 overflow-auto rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-border-default font-mono text-[10.5px] uppercase text-text-muted">
                    <th className="py-2 pr-3">Code</th>
                    <th className="py-2 pr-3">Account Name</th>
                    <th className="py-2 pr-3">Type</th>
                    <th className="py-2 pr-3">Normal</th>
                    <th className="py-2 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {accounts.map((acc) => (
                    <tr key={acc.id}>
                      <td className="py-2 pr-3 font-mono font-semibold">{acc.code}</td>
                      <td className="py-2 pr-3">
                        {acc.name}{" "}
                        {!acc.is_active && <Badge tone="neutral" label="inactive" />}
                      </td>
                      <td className="py-2 pr-3 font-mono">{acc.account_type}</td>
                      <td className="py-2 pr-3 font-mono">{acc.normal_balance}</td>
                      <td className="py-2 text-right">
                        {isStaff && !acc.is_system && acc.is_active && (
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={isMockMode}
                            onClick={() =>
                              setConfirmTarget({
                                kind: "deactivate_account",
                                account: acc,
                              })
                            }
                          >
                            Deactivate
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <Card title="Add Ledger Account" surface={2}>
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">Code</span>
              <input
                type="text"
                value={accCode}
                onChange={(e) => setAccCode(e.target.value)}
                placeholder="5090"
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 font-mono text-xs"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">Name</span>
              <input
                type="text"
                value={accName}
                onChange={(e) => setAccName(e.target.value)}
                placeholder="Cloud Hosting Expense"
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 text-xs"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">Type</span>
              <select
                value={accType}
                onChange={(e) => setAccType(e.target.value as AccountType)}
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2 text-xs"
              >
                <option value="asset">Asset</option>
                <option value="liability">Liability</option>
                <option value="equity">Equity</option>
                <option value="income">Income</option>
                <option value="expense">Expense</option>
              </select>
            </label>
            <Button
              variant="primary"
              size="sm"
              className="w-full"
              disabled={
                !isStaff ||
                isMockMode ||
                !accCode.trim() ||
                !accName.trim() ||
                createAccMutation.isPending
              }
              onClick={() => createAccMutation.mutate()}
            >
              {createAccMutation.isPending ? "Creating..." : "Add Account"}
            </Button>
          </div>
        </Card>
      </div>

      {/* Parties Directory */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Vendors & Customers (Parties)"
          subtitle="GSTIN profiles & opening balance ledgers"
          surface={1}
          className="lg:col-span-2"
          action={
            <select
              aria-label="Filter party type"
              value={partyFilter}
              onChange={(e) => setPartyFilter(e.target.value as "all" | PartyType)}
              className="h-8 rounded border border-border-default bg-surface-1 px-2 text-xs"
            >
              <option value="all">All Parties</option>
              <option value="supplier">Suppliers</option>
              <option value="customer">Customers</option>
              <option value="both">Both</option>
            </select>
          }
        >
          {partiesQuery.isLoading ? (
            <Spinner size="sm" label="Loading parties..." />
          ) : parties.length === 0 ? (
            <EmptyState
              title="No counterparties recorded"
              description="Add suppliers or customers with optional GSTIN and opening balance."
            />
          ) : (
            <ul className="space-y-2">
              {parties.map((party) => (
                <li
                  key={party.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded border border-border-default bg-surface-2 p-3 text-xs"
                >
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-text-primary">
                        {party.name}
                      </span>
                      <Badge tone="neutral" label={party.party_type} showDot={false} />
                    </div>
                    <div className="mt-0.5 font-mono text-[10.5px] text-text-muted">
                      GSTIN: {party.gstin ?? "Unregistered"} · Opening:{" "}
                      {formatInr(party.opening_balance)}
                    </div>
                  </div>
                  {isStaff && Number(party.opening_balance) !== 0 && (
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={isMockMode}
                      onClick={() =>
                        setConfirmTarget({
                          kind: "post_opening",
                          partyId: party.id,
                          partyName: party.name,
                        })
                      }
                    >
                      Post Opening Balance
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card title="Add Vendor / Customer" surface={2}>
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">Party Name</span>
              <input
                type="text"
                value={partyName}
                onChange={(e) => setPartyName(e.target.value)}
                placeholder="Sharma Steels Pvt Ltd"
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 text-xs"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">Type</span>
              <select
                value={partyType}
                onChange={(e) => setPartyType(e.target.value as PartyType)}
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2 text-xs"
              >
                <option value="supplier">Supplier / Vendor</option>
                <option value="customer">Customer</option>
                <option value="both">Both</option>
              </select>
            </label>
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">
                GSTIN (optional)
              </span>
              <input
                type="text"
                value={partyGstin}
                onChange={(e) => setPartyGstin(e.target.value)}
                placeholder="27AABCS1234F1Z5"
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 font-mono text-xs"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-mono text-[10.5px] text-text-muted">
                Opening Balance (INR)
              </span>
              <input
                type="text"
                value={partyOpeningBal}
                onChange={(e) => setPartyOpeningBal(e.target.value)}
                className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 font-mono text-xs"
              />
            </label>
            <Button
              variant="primary"
              size="sm"
              className="w-full"
              disabled={
                !isStaff ||
                isMockMode ||
                !partyName.trim() ||
                createPartyMutation.isPending
              }
              onClick={() => createPartyMutation.mutate()}
            >
              {createPartyMutation.isPending ? "Saving..." : "Create Party"}
            </Button>
          </div>
        </Card>
      </div>

      <ConfirmDialog
        open={confirmTarget?.kind === "seed_accounts"}
        title="Seed Default Chart of Accounts?"
        description="Creates standard Indian business ledger accounts (Assets, Liabilities, Equity, Revenue, Expenses, GST ledgers) if missing."
        confirmLabel="Seed Accounts"
        isPending={seedMutation.isPending}
        onCancel={() => setConfirmTarget(null)}
        onConfirm={() => seedMutation.mutate()}
      />

      <ConfirmDialog
        open={confirmTarget?.kind === "deactivate_account"}
        title="Deactivate Ledger Account?"
        description={
          confirmTarget?.kind === "deactivate_account"
            ? `Deactivate account ${confirmTarget.account.code} - ${confirmTarget.account.name}?`
            : ""
        }
        confirmLabel="Confirm Deactivate"
        confirmVariant="danger"
        isPending={deleteAccMutation.isPending}
        onCancel={() => setConfirmTarget(null)}
        onConfirm={() => {
          if (confirmTarget?.kind === "deactivate_account") {
            deleteAccMutation.mutate(confirmTarget.account.id);
          }
        }}
      />

      <ConfirmDialog
        open={confirmTarget?.kind === "post_opening"}
        title="Post Party Opening Balance Journal?"
        description={
          confirmTarget?.kind === "post_opening"
            ? `Posts opening balance journal entry for ${confirmTarget.partyName}.`
            : ""
        }
        confirmLabel="Post Opening Balance"
        isPending={postOpeningMutation.isPending}
        onCancel={() => setConfirmTarget(null)}
        onConfirm={() => {
          if (confirmTarget?.kind === "post_opening") {
            postOpeningMutation.mutate(confirmTarget.partyId);
          }
        }}
      />
    </div>
  );
}
