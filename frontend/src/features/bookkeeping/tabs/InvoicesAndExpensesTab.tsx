import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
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
  correctAccountingInvoice,
  createAccountingInvoice,
  createExpense,
  describeError,
  listAccountingInvoices,
  listExpenses,
  postAccountingInvoice,
  postExpense,
} from "../../../lib/api";
import type {
  AccountingInvoiceCorrectionRequest,
  AccountingInvoiceOut,
  ExpenseOut,
} from "../../../types/api";
import { formatInr } from "../../../utils/inr";
import { getPeriodDateBounds } from "../../../utils/periodUtils";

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
  const [searchParams] = useSearchParams();
  const initialInvoiceId = searchParams.get("invoiceId") ?? "";

  const [invStatusFilter, setInvStatusFilter] = useState<string>("all");
  const [invSearch, setInvSearch] = useState<string>("");
  const [expStatusFilter, setExpStatusFilter] = useState<string>("all");
  const [expSearch, setExpSearch] = useState<string>("");
  const [expandedInvoiceId, setExpandedInvoiceId] = useState<string | null>(
    initialInvoiceId || null,
  );
  const [editingInvoiceId, setEditingInvoiceId] = useState<string | null>(null);
  const [corrPartyName, setCorrPartyName] = useState("");
  const [corrPartyGstin, setCorrPartyGstin] = useState("");
  const [corrPartyState, setCorrPartyState] = useState("");
  const [corrInvNumber, setCorrInvNumber] = useState("");
  const [corrInvDate, setCorrInvDate] = useState("");
  const [corrTaxable, setCorrTaxable] = useState("");
  const [corrCgst, setCorrCgst] = useState("");
  const [corrSgst, setCorrSgst] = useState("");
  const [corrIgst, setCorrIgst] = useState("");
  const [corrGrandTotal, setCorrGrandTotal] = useState("");
  const [corrReason, setCorrReason] = useState("");
  const [actionBanner, setActionBanner] = useState<{
    tone: "success" | "danger";
    message: string;
  } | null>(null);

  useEffect(() => {
    if (initialInvoiceId) {
      setExpandedInvoiceId(initialInvoiceId);
    }
  }, [initialInvoiceId]);

  const startEditingInvoice = (inv: AccountingInvoiceOut) => {
    setExpandedInvoiceId(inv.id);
    setEditingInvoiceId(inv.id);
    setCorrPartyName(inv.party_name);
    setCorrPartyGstin(inv.party_gstin ?? "");
    setCorrPartyState(inv.party_state_code ?? "");
    setCorrInvNumber(inv.invoice_number);
    setCorrInvDate(inv.invoice_date);
    setCorrTaxable(inv.taxable_total);
    setCorrCgst(inv.cgst_total);
    setCorrSgst(inv.sgst_total);
    setCorrIgst(inv.igst_total);
    setCorrGrandTotal(inv.grand_total);
    setCorrReason("");
  };

  // Invoice create form (submits string amounts directly; backend validates GST/math deterministically)
  const periodDefaultDate = getPeriodDateBounds(selectedPeriodCode).defaultDate;
  const [invDirection, setInvDirection] = useState<"purchase" | "sales">("purchase");
  const [invNumber, setInvNumber] = useState("");
  const [invDate, setInvDate] = useState(periodDefaultDate);
  const [invDateDirty, setInvDateDirty] = useState(false);
  const [invPartyName, setInvPartyName] = useState("");
  const [invTaxable, setInvTaxable] = useState("1000.00");
  const [invCgst, setInvCgst] = useState("90.00");
  const [invSgst, setInvSgst] = useState("90.00");
  const [invGrandTotal, setInvGrandTotal] = useState("1180.00");

  // Expense create form
  const [expVendor, setExpVendor] = useState("");
  const [expDate, setExpDate] = useState(periodDefaultDate);
  const [expDateDirty, setExpDateDirty] = useState(false);
  const [expTaxable, setExpTaxable] = useState("500.00");
  const [expTotal, setExpTotal] = useState("590.00");

  useEffect(() => {
    if (!invDateDirty) {
      setInvDate(periodDefaultDate);
    }
    if (!expDateDirty) {
      setExpDate(periodDefaultDate);
    }
  }, [expDateDirty, invDateDirty, periodDefaultDate]);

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
    onMutate: () => setActionBanner(null),
    onSuccess: (inv) => {
      setConfirmAction(null);
      setActionBanner({
        tone: "success",
        message: `Approved invoice ${inv.invoice_number} (${inv.workflow_status}). Post to Ledger separately when ready.`,
      });
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const correctInvMutation = useMutation({
    mutationFn: ({
      id,
      payload,
    }: {
      id: string;
      payload: AccountingInvoiceCorrectionRequest;
    }) => correctAccountingInvoice(id, payload, { organizationId }),
    onMutate: () => setActionBanner(null),
    onSuccess: (inv) => {
      setEditingInvoiceId(null);
      setCorrReason("");
      setActionBanner({
        tone: inv.validation_status === "valid" ? "success" : "danger",
        message:
          inv.validation_status === "valid"
            ? `Corrected invoice ${inv.invoice_number} — validation is now valid (${inv.workflow_status}).`
            : `Updated invoice ${inv.invoice_number}, but validation remains ${inv.validation_status}: ${(inv.validation_issues ?? []).join(", ")}.`,
      });
      refreshAll();
    },
  });

  const postInvMutation = useMutation({
    mutationFn: (id: string) => postAccountingInvoice(id, {}, { organizationId }),
    onMutate: () => setActionBanner(null),
    onSuccess: (res) => {
      setConfirmAction(null);
      setActionBanner({
        tone: "success",
        message: `Posted invoice ${res.invoice.invoice_number} to General Ledger (Journal ${res.journal_entry.id}).`,
      });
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
          cess_amount: "0.00",
          round_off: "0.00",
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
    onMutate: () => setActionBanner(null),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const postExpMutation = useMutation({
    mutationFn: (id: string) => postExpense(id, { organizationId }),
    onMutate: () => setActionBanner(null),
    onSuccess: () => {
      setConfirmAction(null);
      refreshAll();
    },
    onError: () => setConfirmAction(null),
  });

  const err =
    createInvMutation.error ??
    correctInvMutation.error ??
    approveInvMutation.error ??
    postInvMutation.error ??
    createExpMutation.error ??
    approveExpMutation.error ??
    postExpMutation.error ??
    invoicesQuery.error ??
    expensesQuery.error;

  const invoices = Array.isArray(invoicesQuery.data?.items)
    ? invoicesQuery.data.items
    : [];
  const expenses = Array.isArray(expensesQuery.data?.items)
    ? expensesQuery.data.items
    : [];

  const filteredInvoices = invoices.filter((inv) => {
    if (invStatusFilter !== "all" && inv.workflow_status !== invStatusFilter) {
      return false;
    }
    if (invSearch.trim()) {
      const q = invSearch.trim().toLowerCase();
      const hay =
        `${inv.invoice_number} ${inv.party_name} ${inv.party_gstin ?? ""} ${inv.id}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const filteredExpenses = expenses.filter((exp) => {
    if (expStatusFilter !== "all" && exp.workflow_status !== expStatusFilter) {
      return false;
    }
    if (expSearch.trim()) {
      const q = expSearch.trim().toLowerCase();
      const hay = `${exp.vendor_name} ${exp.id}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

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

      {actionBanner && (
        <div
          role={actionBanner.tone === "danger" ? "alert" : "status"}
          className={`rounded-[var(--radius-control)] border px-4 py-2.5 text-xs ${
            actionBanner.tone === "danger"
              ? "border-danger/40 bg-danger/10 text-danger"
              : "border-success/40 bg-success/10 text-success"
          }`}
        >
          {actionBanner.message}
        </div>
      )}

      {Boolean(err) && (
        <ErrorBanner title="Invoices / Expenses Error" {...describeError(err)} />
      )}

      {/* Invoices Section */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Sales & Purchase Invoices"
          subtitle={`${filteredInvoices.length} of ${invoices.length} invoices (amounts verified by backend GST rules)`}
          surface={1}
          className="lg:col-span-2"
        >
          <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
            <select
              aria-label="Filter invoices by status"
              value={invStatusFilter}
              onChange={(e) => setInvStatusFilter(e.target.value)}
              className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono"
            >
              <option value="all">All statuses</option>
              <option value="needs_review">needs_review</option>
              <option value="draft">draft</option>
              <option value="approved">approved</option>
              <option value="posted">posted</option>
              <option value="partially_paid">partially_paid</option>
              <option value="paid">paid</option>
              <option value="voided">voided</option>
            </select>
            <input
              type="search"
              aria-label="Search invoices"
              placeholder="Search invoice #, party, GSTIN, ID..."
              value={invSearch}
              onChange={(e) => setInvSearch(e.target.value)}
              className="h-8 min-w-[200px] flex-1 rounded border border-border-default bg-surface-1 px-2.5"
            />
          </div>

          {invoicesQuery.isLoading ? (
            <Spinner size="sm" label="Loading invoices..." />
          ) : filteredInvoices.length === 0 ? (
            <EmptyState
              title="No matching accounting invoices"
              description={
                invoices.length === 0
                  ? "Invoices promoted from extraction or entered manually appear here."
                  : "Adjust your status filter or search query to view invoices."
              }
            />
          ) : (
            <ul className="space-y-2.5">
              {filteredInvoices.map((inv) => {
                const isExpanded = expandedInvoiceId === inv.id;
                const isEditing = editingInvoiceId === inv.id;
                const isInvalid = inv.validation_status === "invalid";
                const validationIssues = Array.isArray(inv.validation_issues)
                  ? inv.validation_issues
                  : [];
                const invoiceLines = Array.isArray(inv.lines) ? inv.lines : [];
                const hasDuplicateIssue = validationIssues.some((issue) =>
                  issue.toUpperCase().includes("DUPLICATE"),
                );
                const canEditOrReview =
                  isStaff &&
                  inv.workflow_status !== "posted" &&
                  inv.workflow_status !== "paid" &&
                  inv.workflow_status !== "partially_paid" &&
                  inv.workflow_status !== "voided";
                const canApprove =
                  isStaff &&
                  (inv.workflow_status === "draft" ||
                    inv.workflow_status === "needs_review");
                const canPost =
                  isStaff && inv.workflow_status === "approved" && !inv.posted_journal_id;

                return (
                  <li
                    key={inv.id}
                    className="space-y-3 rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono font-semibold text-text-primary">
                            {inv.invoice_number}
                          </span>
                          <span className="font-medium text-text-primary">
                            {inv.party_name}
                          </span>
                          {inv.party_gstin && (
                            <span className="font-mono text-[10.5px] text-text-metadata">
                              GSTIN {inv.party_gstin}
                            </span>
                          )}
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
                          <Badge
                            tone={
                              inv.validation_status === "valid"
                                ? "success"
                                : inv.validation_status === "invalid"
                                  ? "danger"
                                  : "warning"
                            }
                            label={`validation: ${inv.validation_status}`}
                            showDot={false}
                          />
                        </div>
                        <div className="font-mono text-[10.5px] text-text-muted">
                          Date {inv.invoice_date} · Period {inv.period} · Taxable{" "}
                          {formatInr(inv.taxable_total)} · CGST{" "}
                          {formatInr(inv.cgst_total)} · SGST {formatInr(inv.sgst_total)} ·
                          IGST {formatInr(inv.igst_total)} · Grand Total{" "}
                          <strong className="text-text-primary">
                            {formatInr(inv.grand_total)}
                          </strong>{" "}
                          ({inv.currency})
                        </div>
                        <div className="flex flex-wrap items-center gap-3 font-mono text-[10.5px] text-text-metadata">
                          {inv.document_id && (
                            <Link
                              to={`/documents/${encodeURIComponent(inv.document_id)}`}
                              className="underline hover:text-text-primary"
                            >
                              Document {inv.document_id.slice(0, 8)} ↗
                            </Link>
                          )}
                          {inv.extraction_id && (
                            <span>Extraction {inv.extraction_id.slice(0, 8)}</span>
                          )}
                          {inv.posted_journal_id && (
                            <Link
                              to="/bookkeeping/journals"
                              className="font-semibold text-success underline"
                            >
                              Journal {inv.posted_journal_id.slice(0, 8)} ↗
                            </Link>
                          )}
                          {inv.reviewed_at && (
                            <span>
                              Reviewed at {inv.reviewed_at}
                              {inv.reviewed_by
                                ? ` by ${inv.reviewed_by.slice(0, 8)}`
                                : ""}
                            </span>
                          )}
                        </div>
                        {validationIssues.length > 0 && (
                          <div
                            className={`mt-1 rounded border px-2.5 py-1.5 font-mono text-[11px] ${
                              isInvalid
                                ? "border-danger/35 bg-danger/10 text-danger"
                                : "border-warning/40 bg-warning/10 text-text-primary"
                            }`}
                          >
                            {hasDuplicateIssue
                              ? "Duplicate / Validation: "
                              : "Validation: "}
                            {validationIssues.join(" · ")}
                          </div>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => setExpandedInvoiceId(isExpanded ? null : inv.id)}
                        >
                          {isExpanded ? "Hide Details" : "Details"}
                        </Button>
                        {canEditOrReview && (
                          <Button
                            variant="secondary"
                            size="sm"
                            disabled={isMockMode || correctInvMutation.isPending}
                            onClick={() =>
                              isEditing
                                ? setEditingInvoiceId(null)
                                : startEditingInvoice(inv)
                            }
                          >
                            {isEditing ? "Cancel Edit" : "Correct & Revalidate"}
                          </Button>
                        )}
                        {canApprove && (
                          <Button
                            variant="secondary"
                            size="sm"
                            disabled={
                              isMockMode || isInvalid || approveInvMutation.isPending
                            }
                            title={
                              isInvalid
                                ? "Resolve validation errors before approving"
                                : undefined
                            }
                            onClick={() =>
                              setConfirmAction({ kind: "approve_invoice", invoice: inv })
                            }
                          >
                            Approve Invoice
                          </Button>
                        )}
                        {canPost && (
                          <Button
                            variant="primary"
                            size="sm"
                            disabled={
                              isMockMode || isPeriodClosed || postInvMutation.isPending
                            }
                            onClick={() =>
                              setConfirmAction({ kind: "post_invoice", invoice: inv })
                            }
                          >
                            Post to Ledger
                          </Button>
                        )}
                      </div>
                    </div>

                    {isExpanded && (
                      <div className="space-y-3 border-t border-border-default pt-3">
                        {invoiceLines.length > 0 && (
                          <div className="overflow-x-auto rounded border border-border-default bg-surface-1">
                            <table className="w-full min-w-[520px] border-collapse text-left text-[11px]">
                              <thead>
                                <tr className="border-b border-border-default font-mono uppercase text-text-metadata">
                                  <th className="px-2.5 py-1.5">Description</th>
                                  <th className="px-2.5 py-1.5">HSN</th>
                                  <th className="px-2.5 py-1.5 text-right">Qty</th>
                                  <th className="px-2.5 py-1.5 text-right">Taxable</th>
                                  <th className="px-2.5 py-1.5 text-right">GST</th>
                                  <th className="px-2.5 py-1.5 text-right">CGST</th>
                                  <th className="px-2.5 py-1.5 text-right">SGST</th>
                                  <th className="px-2.5 py-1.5 text-right">IGST</th>
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-border-default font-mono">
                                {invoiceLines.map((ln, idx) => (
                                  <tr key={idx}>
                                    <td className="px-2.5 py-1.5 font-sans">
                                      {ln.description}
                                    </td>
                                    <td className="px-2.5 py-1.5">
                                      {ln.hsn_code ?? "—"}
                                    </td>
                                    <td className="px-2.5 py-1.5 text-right">
                                      {ln.quantity}
                                    </td>
                                    <td className="px-2.5 py-1.5 text-right">
                                      {formatInr(ln.taxable_value)}
                                    </td>
                                    <td className="px-2.5 py-1.5 text-right">
                                      {ln.gst_rate}%
                                    </td>
                                    <td className="px-2.5 py-1.5 text-right">
                                      {formatInr(ln.cgst)}
                                    </td>
                                    <td className="px-2.5 py-1.5 text-right">
                                      {formatInr(ln.sgst)}
                                    </td>
                                    <td className="px-2.5 py-1.5 text-right">
                                      {formatInr(ln.igst)}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}

                        {inv.extracted_snapshot && (
                          <details className="rounded border border-border-default bg-surface-1 p-2.5">
                            <summary className="cursor-pointer font-mono text-[11px] text-text-secondary">
                              Preserved Extracted Snapshot
                            </summary>
                            <pre className="mt-2 overflow-x-auto font-mono text-[10.5px] text-text-metadata">
                              {JSON.stringify(inv.extracted_snapshot, null, 2)}
                            </pre>
                          </details>
                        )}

                        {isEditing && canEditOrReview && (
                          <div className="space-y-2.5 rounded border border-border-strong bg-surface-1 p-3">
                            <div className="font-mono text-[11px] font-semibold uppercase text-brand-forest">
                              Staff Correction & Revalidation
                            </div>
                            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                              <input
                                type="text"
                                aria-label="Correct party name"
                                placeholder="Party Name"
                                value={corrPartyName}
                                onChange={(e) => setCorrPartyName(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2"
                              />
                              <input
                                type="text"
                                aria-label="Correct party GSTIN"
                                placeholder="Party GSTIN"
                                value={corrPartyGstin}
                                onChange={(e) => setCorrPartyGstin(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                              <input
                                type="text"
                                aria-label="Correct party state code"
                                placeholder="State Code (e.g. 29)"
                                value={corrPartyState}
                                onChange={(e) => setCorrPartyState(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                              <input
                                type="text"
                                aria-label="Correct invoice number"
                                placeholder="Invoice Number"
                                value={corrInvNumber}
                                onChange={(e) => setCorrInvNumber(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                              <input
                                type="date"
                                aria-label="Correct invoice date"
                                value={corrInvDate}
                                onChange={(e) => setCorrInvDate(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                              <input
                                type="text"
                                aria-label="Correct taxable total"
                                placeholder="Taxable Total"
                                value={corrTaxable}
                                onChange={(e) => setCorrTaxable(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                              <input
                                type="text"
                                aria-label="Correct CGST total"
                                placeholder="CGST Total"
                                value={corrCgst}
                                onChange={(e) => setCorrCgst(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                              <input
                                type="text"
                                aria-label="Correct SGST total"
                                placeholder="SGST Total"
                                value={corrSgst}
                                onChange={(e) => setCorrSgst(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                              <input
                                type="text"
                                aria-label="Correct IGST total"
                                placeholder="IGST Total"
                                value={corrIgst}
                                onChange={(e) => setCorrIgst(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                              <input
                                type="text"
                                aria-label="Correct grand total"
                                placeholder="Grand Total"
                                value={corrGrandTotal}
                                onChange={(e) => setCorrGrandTotal(e.target.value)}
                                className="h-8 rounded border border-border-default bg-surface-2 px-2 font-mono"
                              />
                            </div>
                            <input
                              type="text"
                              aria-label="Correction reason"
                              placeholder="Correction reason (min 3 chars)"
                              value={corrReason}
                              onChange={(e) => setCorrReason(e.target.value)}
                              className="h-8 w-full rounded border border-border-default bg-surface-2 px-2.5"
                            />
                            <div className="flex justify-end gap-2">
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => setEditingInvoiceId(null)}
                              >
                                Cancel
                              </Button>
                              <Button
                                variant="primary"
                                size="sm"
                                disabled={
                                  corrReason.trim().length < 3 ||
                                  correctInvMutation.isPending
                                }
                                onClick={() =>
                                  correctInvMutation.mutate({
                                    id: inv.id,
                                    payload: {
                                      reason: corrReason.trim(),
                                      party_name: corrPartyName.trim() || null,
                                      party_gstin: corrPartyGstin.trim() || null,
                                      party_state_code: corrPartyState.trim() || null,
                                      invoice_number: corrInvNumber.trim() || null,
                                      invoice_date: corrInvDate.trim() || null,
                                      taxable_total: corrTaxable.trim() || null,
                                      cgst_total: corrCgst.trim() || null,
                                      sgst_total: corrSgst.trim() || null,
                                      igst_total: corrIgst.trim() || null,
                                      grand_total: corrGrandTotal.trim() || null,
                                    },
                                  })
                                }
                              >
                                {correctInvMutation.isPending
                                  ? "Revalidating..."
                                  : "Save & Revalidate"}
                              </Button>
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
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
              onChange={(e) => {
                setInvDateDirty(true);
                setInvDate(e.target.value);
              }}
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
          subtitle={`${filteredExpenses.length} of ${expenses.length} expense items`}
          surface={1}
          className="lg:col-span-2"
        >
          <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
            <select
              aria-label="Filter expenses by status"
              value={expStatusFilter}
              onChange={(e) => setExpStatusFilter(e.target.value)}
              className="h-8 rounded border border-border-default bg-surface-1 px-2 font-mono"
            >
              <option value="all">All statuses</option>
              <option value="needs_review">needs_review</option>
              <option value="draft">draft</option>
              <option value="approved">approved</option>
              <option value="posted">posted</option>
              <option value="rejected">rejected</option>
            </select>
            <input
              type="search"
              aria-label="Search expenses"
              placeholder="Search vendor or ID..."
              value={expSearch}
              onChange={(e) => setExpSearch(e.target.value)}
              className="h-8 min-w-[200px] flex-1 rounded border border-border-default bg-surface-1 px-2.5"
            />
          </div>

          {expensesQuery.isLoading ? (
            <Spinner size="sm" label="Loading expenses..." />
          ) : filteredExpenses.length === 0 ? (
            <EmptyState
              title="No matching expenses recorded"
              description="Direct or extraction-promoted expenses for the selected period appear here."
            />
          ) : (
            <ul className="space-y-2.5">
              {filteredExpenses.map((exp) => (
                <li
                  key={exp.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-3 text-xs"
                >
                  <div className="space-y-0.5">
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
                              : exp.workflow_status === "needs_review"
                                ? "warning"
                                : "info"
                        }
                        label={exp.workflow_status}
                      />
                    </div>
                    <div className="font-mono text-[10.5px] text-text-muted">
                      {exp.expense_date} · Total {formatInr(exp.total_amount)} (
                      {exp.currency})
                      {exp.posted_journal_id && (
                        <>
                          {" · "}
                          <Link
                            to="/bookkeeping/journals"
                            className="font-semibold text-success underline"
                          >
                            Journal {exp.posted_journal_id.slice(0, 8)} ↗
                          </Link>
                        </>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {isStaff &&
                      (exp.workflow_status === "draft" ||
                        exp.workflow_status === "needs_review") && (
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={isMockMode || approveExpMutation.isPending}
                          onClick={() =>
                            setConfirmAction({ kind: "approve_expense", expense: exp })
                          }
                        >
                          Approve Expense
                        </Button>
                      )}
                    {isStaff &&
                      exp.workflow_status === "approved" &&
                      !exp.posted_journal_id && (
                        <Button
                          variant="primary"
                          size="sm"
                          disabled={
                            isMockMode || isPeriodClosed || postExpMutation.isPending
                          }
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
              onChange={(e) => {
                setExpDateDirty(true);
                setExpDate(e.target.value);
              }}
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
