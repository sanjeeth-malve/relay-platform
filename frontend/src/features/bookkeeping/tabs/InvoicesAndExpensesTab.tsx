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
  approveAccountingInvoice,
  approveExpense,
  createAccountingInvoice,
  createExpense,
  describeError,
  listAccountingInvoices,
  listExpenses,
  postAccountingInvoice,
  postExpense,
} from "../../../lib/api";
import type { AccountingInvoiceOut, ExpenseOut } from "../../../types/api";
import { formatInr } from "../../../utils/inr";

export interface InvoicesAndExpensesTabProps {
  organizationId?: string;
  selectedPeriodCode: string;
  isPeriodClosed: boolean;
  isMockMode: boolean;
  isStaff: boolean;
}

export function InvoicesAndExpensesTab({
  organizationId,
  selectedPeriodCode,
  isPeriodClosed,
  isMockMode,
  isStaff,
}: InvoicesAndExpensesTabProps) {
  const queryClient = useQueryClient();

  // Invoice create form (submits string amounts directly; backend validates GST/math deterministically)
  const [invDirection, setInvDirection] = useState<"purchase" | "sales">("purchase");
  const [invNumber, setInvNumber] = useState("");
  const [invDate, setInvDate] = useState("2026-11-10");
  const [invPartyName, setInvPartyName] = useState("");
  const [invTaxable, setInvTaxable] = useState("1000.00");
  const [invCgst, setInvCgst] = useState("90.00");
  const [invSgst, setInvSgst] = useState("90.00");
  const [invGrandTotal, setInvGrandTotal] = useState("1180.00");

  // Expense create form
  const [expVendor, setExpVendor] = useState("");
  const [expDate, setExpDate] = useState("2026-11-10");
  const [expTaxable, setExpTaxable] = useState("500.00");
  const [expTotal, setExpTotal] = useState("590.00");

  const [confirmAction, setConfirmAction] = useState<
    | null
    | { kind: "approve_invoice"; invoice: AccountingInvoiceOut }
    | { kind: "post_invoice"; invoice: AccountingInvoiceOut }
    | { kind: "approve_expense"; expense: ExpenseOut }
    | { kind: "post_expense"; expense: ExpenseOut }
  >(null);

  const invoicesQuery = useQuery({
    queryKey: ["bookkeeping", "invoices", selectedPeriodCode, organizationId],
    queryFn: () =>
      listAccountingInvoices(
        { period: selectedPeriodCode || undefined, limit: 50 },
        { organizationId },
      ),
    enabled: !isMockMode,
  });

  const expensesQuery = useQuery({
    queryKey: ["bookkeeping", "expenses", selectedPeriodCode, organizationId],
    queryFn: () =>
      listExpenses(
        { period: selectedPeriodCode || undefined, limit: 50 },
        { organizationId },
      ),
    enabled: !isMockMode,
  });

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: ["bookkeeping"] });
  };

  const createInvMutation = useMutation({
    mutationFn: () =>
      createAccountingInvoice(
        {
          direction: invDirection,
          document_kind: "invoice",
          invoice_number: invNumber.trim(),
          invoice_date: invDate,
          period: selectedPeriodCode || undefined,
          currency: "INR",
          taxable_total: invTaxable.trim(),
          cgst_total: invCgst.trim() || "0.00",
          sgst_total: invSgst.trim() || "0.00",
          igst_total: "0.00",
          cess_total: "0.00",
          round_off: "0.00",
          tcs_amount: "0.00",
          grand_total: invGrandTotal.trim(),
          is_reverse_charge: false,
          allow_duplicate_for_review: true,
          party: { name: invPartyName.trim() },
        },
        { organizationId },
      ),
    onSuccess: () => {
      setInvNumber("");
      setInvPartyName("");
      refreshAll();
    },
  });

  const approveInvMutation = useMutation({
    mutationFn: (id: string) => approveAccountingInvoice(id, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const postInvMutation = useMutation({
    mutationFn: (id: string) => postAccountingInvoice(id, {}, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const createExpMutation = useMutation({
    mutationFn: () =>
      createExpense(
        {
          vendor_name: expVendor.trim(),
          expense_date: expDate,
          period: selectedPeriodCode || undefined,
          currency: "INR",
          taxable_amount: expTaxable.trim(),
          cgst_amount: "0.00",
          sgst_amount: "0.00",
          igst_amount: "0.00",
          total_amount: expTotal.trim(),
          is_business_expense: true,
          expense_classification: "business",
          category_confidence: 1,
        },
        { organizationId },
      ),
    onSuccess: () => {
      setExpVendor("");
      refreshAll();
    },
  });

  const approveExpMutation = useMutation({
    mutationFn: (id: string) => approveExpense(id, {}, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const postExpMutation = useMutation({
    mutationFn: (id: string) => postExpense(id, { organizationId }),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const err =
    createInvMutation.error ??
    approveInvMutation.error ??
    postInvMutation.error ??
    createExpMutation.error ??
    approveExpMutation.error ??
    postExpMutation.error ??
    invoicesQuery.error ??
    expensesQuery.error;

  const invoices = invoicesQuery.data?.items ?? [];
  const expenses = expensesQuery.data?.items ?? [];

  return (
    <div className="space-y-6">
      {isPeriodClosed && (
        <div
          role="status"
          className="rounded-[var(--radius-panel)] border border-warning-border bg-section-ochre/65 px-4 py-2.5 text-xs text-text-primary"
        >
          Period <code>{selectedPeriodCode}</code> is <strong>closed</strong>. Posting
          invoices or expenses into this period is locked until reopened.
        </div>
      )}

      {Boolean(err) && (
        <ErrorBanner title="Invoices / Expenses Error" {...describeError(err)} />
      )}

      {/* Invoices Section */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Sales & Purchase Invoices"
          subtitle={`${invoices.length} invoices loaded (amounts verified by backend GST rules)`}
          surface={1}
          className="lg:col-span-2"
        >
          {invoicesQuery.isLoading ? (
            <Spinner size="sm" label="Loading invoices..." />
          ) : invoices.length === 0 ? (
            <EmptyState
              title="No accounting invoices in this period"
              description="Invoices promoted from extraction or entered manually appear here."
            />
          ) : (
            <ul className="space-y-2.5">
              {invoices.map((inv) => (
                <li
                  key={inv.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-3 text-xs"
                >
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono font-semibold text-text-primary">
                        {inv.invoice_number}
                      </span>
                      <span className="font-medium text-text-primary">
                        {inv.party_name}
                      </span>
                      <Badge tone="neutral" label={inv.direction} showDot={false} />
                      <Badge
                        tone={
                          inv.workflow_status === "posted" ||
                          inv.workflow_status === "paid"
                            ? "success"
                            : inv.workflow_status === "needs_review"
                              ? "warning"
                              : "info"
                        }
                        label={inv.workflow_status}
                      />
                    </div>
                    <div className="font-mono text-[10.5px] text-text-muted">
                      Date {inv.invoice_date} · Taxable {formatInr(inv.taxable_total)} ·
                      Grand Total{" "}
                      <strong className="text-text-primary">
                        {formatInr(inv.grand_total)}
                      </strong>{" "}
                      ({inv.currency})
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {isStaff &&
                      (inv.workflow_status === "draft" ||
                        inv.workflow_status === "needs_review") && (
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={isMockMode}
                          onClick={() =>
                            setConfirmAction({ kind: "approve_invoice", invoice: inv })
                          }
                        >
                          Approve Invoice
                        </Button>
                      )}
                    {isStaff &&
                      (inv.workflow_status === "approved" ||
                        inv.workflow_status === "draft") && (
                        <Button
                          variant="primary"
                          size="sm"
                          disabled={isMockMode || isPeriodClosed}
                          onClick={() =>
                            setConfirmAction({ kind: "post_invoice", invoice: inv })
                          }
                        >
                          Post to Ledger
                        </Button>
                      )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="Record Draft Invoice"
          subtitle="Validated deterministically on save"
          surface={2}
        >
          <div className="space-y-2.5 text-xs">
            <select
              aria-label="Invoice direction"
              value={invDirection}
              onChange={(e) => setInvDirection(e.target.value as "purchase" | "sales")}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2"
            >
              <option value="purchase">Purchase Bill</option>
              <option value="sales">Sales Invoice</option>
            </select>
            <input
              type="text"
              placeholder="Invoice Number (e.g. INV-2026-01)"
              value={invNumber}
              onChange={(e) => setInvNumber(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 font-mono"
            />
            <input
              type="text"
              placeholder="Party / Vendor Name"
              value={invPartyName}
              onChange={(e) => setInvPartyName(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5"
            />
            <input
              type="date"
              aria-label="Invoice date"
              value={invDate}
              onChange={(e) => setInvDate(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2 font-mono"
            />
            <div className="grid grid-cols-2 gap-2">
              <input
                type="text"
                aria-label="Taxable total"
                placeholder="Taxable"
                value={invTaxable}
                onChange={(e) => setInvTaxable(e.target.value)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono"
              />
              <input
                type="text"
                aria-label="CGST total"
                placeholder="CGST"
                value={invCgst}
                onChange={(e) => setInvCgst(e.target.value)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono"
              />
              <input
                type="text"
                aria-label="SGST total"
                placeholder="SGST"
                value={invSgst}
                onChange={(e) => setInvSgst(e.target.value)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono"
              />
              <input
                type="text"
                aria-label="Grand total"
                placeholder="Grand Total"
                value={invGrandTotal}
                onChange={(e) => setInvGrandTotal(e.target.value)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono"
              />
            </div>
            <Button
              variant="primary"
              size="sm"
              className="w-full"
              disabled={
                isMockMode ||
                !invNumber.trim() ||
                !invPartyName.trim() ||
                createInvMutation.isPending
              }
              onClick={() => createInvMutation.mutate()}
            >
              {createInvMutation.isPending ? "Saving..." : "Create Draft Invoice"}
            </Button>
          </div>
        </Card>
      </div>

      {/* Expenses Section */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Expenses"
          subtitle={`${expenses.length} expense items`}
          surface={1}
          className="lg:col-span-2"
        >
          {expensesQuery.isLoading ? (
            <Spinner size="sm" label="Loading expenses..." />
          ) : expenses.length === 0 ? (
            <EmptyState
              title="No expenses recorded"
              description="Direct expenses for the selected period appear here for approval and posting."
            />
          ) : (
            <ul className="space-y-2.5">
              {expenses.map((exp) => (
                <li
                  key={exp.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-3 text-xs"
                >
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-text-primary">
                        {exp.vendor_name}
                      </span>
                      <Badge
                        tone="neutral"
                        label={exp.expense_classification}
                        showDot={false}
                      />
                      <Badge
                        tone={
                          exp.workflow_status === "posted"
                            ? "success"
                            : exp.workflow_status === "rejected"
                              ? "danger"
                              : "info"
                        }
                        label={exp.workflow_status}
                      />
                    </div>
                    <div className="font-mono text-[10.5px] text-text-muted">
                      {exp.expense_date} · Total {formatInr(exp.total_amount)} (
                      {exp.currency})
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {isStaff &&
                      exp.workflow_status !== "posted" &&
                      exp.workflow_status !== "approved" && (
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={isMockMode}
                          onClick={() =>
                            setConfirmAction({ kind: "approve_expense", expense: exp })
                          }
                        >
                          Approve Expense
                        </Button>
                      )}
                    {isStaff &&
                      (exp.workflow_status === "approved" ||
                        exp.workflow_status === "draft") && (
                        <Button
                          variant="primary"
                          size="sm"
                          disabled={isMockMode || isPeriodClosed}
                          onClick={() =>
                            setConfirmAction({ kind: "post_expense", expense: exp })
                          }
                        >
                          Post Expense
                        </Button>
                      )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card title="Record Draft Expense" surface={2}>
          <div className="space-y-2.5 text-xs">
            <input
              type="text"
              placeholder="Vendor Name"
              value={expVendor}
              onChange={(e) => setExpVendor(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5"
            />
            <input
              type="date"
              aria-label="Expense date"
              value={expDate}
              onChange={(e) => setExpDate(e.target.value)}
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2 font-mono"
            />
            <div className="grid grid-cols-2 gap-2">
              <input
                type="text"
                aria-label="Expense taxable"
                placeholder="Taxable"
                value={expTaxable}
                onChange={(e) => setExpTaxable(e.target.value)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono"
              />
              <input
                type="text"
                aria-label="Expense total"
                placeholder="Total"
                value={expTotal}
                onChange={(e) => setExpTotal(e.target.value)}
                className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono"
              />
            </div>
            <Button
              variant="primary"
              size="sm"
              className="w-full"
              disabled={isMockMode || !expVendor.trim() || createExpMutation.isPending}
              onClick={() => createExpMutation.mutate()}
            >
              {createExpMutation.isPending ? "Saving..." : "Create Draft Expense"}
            </Button>
          </div>
        </Card>
      </div>

      {/* Confirmation Dialogs */}
      <ConfirmDialog
        open={confirmAction?.kind === "approve_invoice"}
        title="Approve Invoice?"
        description={
          confirmAction?.kind === "approve_invoice"
            ? `Approve ${confirmAction.invoice.invoice_number} (${formatInr(confirmAction.invoice.grand_total)}) for ledger posting?`
            : ""
        }
        confirmLabel="Confirm Approve Invoice"
        isPending={approveInvMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction?.kind === "approve_invoice") {
            approveInvMutation.mutate(confirmAction.invoice.id);
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "post_invoice"}
        title="Post Invoice to Double-Entry Ledger?"
        description={
          confirmAction?.kind === "post_invoice"
            ? `Posts balanced journal entry for ${confirmAction.invoice.invoice_number} (${formatInr(confirmAction.invoice.grand_total)}).`
            : ""
        }
        confirmLabel="Confirm Post Invoice"
        isPending={postInvMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction?.kind === "post_invoice") {
            postInvMutation.mutate(confirmAction.invoice.id);
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "approve_expense"}
        title="Approve Expense?"
        description={
          confirmAction?.kind === "approve_expense"
            ? `Approve expense for ${confirmAction.expense.vendor_name} (${formatInr(confirmAction.expense.total_amount)})?`
            : ""
        }
        confirmLabel="Confirm Approve Expense"
        isPending={approveExpMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction?.kind === "approve_expense") {
            approveExpMutation.mutate(confirmAction.expense.id);
          }
        }}
      />

      <ConfirmDialog
        open={confirmAction?.kind === "post_expense"}
        title="Post Expense to Double-Entry Ledger?"
        description={
          confirmAction?.kind === "post_expense"
            ? `Posts balanced journal entry for ${confirmAction.expense.vendor_name} (${formatInr(confirmAction.expense.total_amount)}).`
            : ""
        }
        confirmLabel="Confirm Post Expense"
        isPending={postExpMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction?.kind === "post_expense") {
            postExpMutation.mutate(confirmAction.expense.id);
          }
        }}
      />
    </div>
  );
}
