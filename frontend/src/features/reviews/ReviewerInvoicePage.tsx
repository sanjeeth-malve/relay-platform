import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import { Badge, Button, Card, PageHeader, Spinner } from "../../components/ui";
import {
  approveAccountingInvoice,
  correctAccountingInvoice,
  describeError,
  getAccountingInvoice,
  getDocumentDetail,
  postAccountingInvoice,
  revalidateAccountingInvoice,
} from "../../lib/api";
import { formatInr } from "../../utils/inr";

/**
 * Phase 6 Task 6.4 — Reviewer Invoice Review Page (`/reviews/invoices/:invoiceId`).
 *
 * Displays invoice details, validation status/issues, source vs corrected values,
 * supporting document evidence (read-only), and permission-gated Correction,
 * Revalidation, Approval, and Posting actions.
 */
export function ReviewerInvoicePage() {
  const { invoiceId = "" } = useParams();
  const { role, user, selectedOrganizationId, hasReviewerPermission } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const queryClient = useQueryClient();

  const isStaff = role === "reviewer" || role === "admin";
  const canCorrect = hasReviewerPermission("review.correct");
  const canRevalidate = hasReviewerPermission("review.revalidate");
  const canApprove = hasReviewerPermission("review.approve");
  const canPost = hasReviewerPermission("accounting.post");

  const [correctionReason, setCorrectionReason] = useState("");
  const [partyNameInput, setPartyNameInput] = useState("");
  const [invoiceNumberInput, setInvoiceNumberInput] = useState("");
  const [feedback, setFeedback] = useState<string | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);

  const invoiceQuery = useQuery({
    queryKey: ["reviews", "invoice", invoiceId, organizationId],
    enabled: Boolean(invoiceId) && isStaff,
    queryFn: () => getAccountingInvoice(invoiceId, { organizationId }),
  });

  const documentId = invoiceQuery.data?.document_id ?? null;
  const documentQuery = useQuery({
    queryKey: ["reviews", "invoice-document", documentId, organizationId],
    enabled: Boolean(documentId) && isStaff,
    retry: false,
    queryFn: () => getDocumentDetail(documentId!, { organizationId }),
  });

  const invalidateInvoice = () => {
    void queryClient.invalidateQueries({ queryKey: ["reviews"] });
    void queryClient.invalidateQueries({ queryKey: ["bookkeeping"] });
  };

  const correctMutation = useMutation({
    mutationFn: () =>
      correctAccountingInvoice(
        invoiceId,
        {
          reason: correctionReason.trim() || "Reviewer invoice correction",
          party_name: partyNameInput.trim() || undefined,
          invoice_number: invoiceNumberInput.trim() || undefined,
        },
        { organizationId },
      ),
    onSuccess: () => {
      setActionError(null);
      setFeedback("Correction saved and deterministic validation updated.");
      setCorrectionReason("");
      invalidateInvoice();
    },
    onError: (err) => {
      setFeedback(null);
      setActionError(err);
    },
  });

  const revalidateMutation = useMutation({
    mutationFn: () => revalidateAccountingInvoice(invoiceId, { organizationId }),
    onSuccess: (updated) => {
      setActionError(null);
      setFeedback(`Revalidation completed (${updated.validation_status}).`);
      invalidateInvoice();
    },
    onError: (err) => {
      setFeedback(null);
      setActionError(err);
    },
  });

  const approveMutation = useMutation({
    mutationFn: () => approveAccountingInvoice(invoiceId, { organizationId }),
    onSuccess: () => {
      setActionError(null);
      setFeedback("Invoice approved for posting.");
      invalidateInvoice();
    },
    onError: (err) => {
      setFeedback(null);
      setActionError(err);
    },
  });

  const postMutation = useMutation({
    mutationFn: () => postAccountingInvoice(invoiceId, {}, { organizationId }),
    onSuccess: () => {
      setActionError(null);
      setFeedback("Invoice posted to the General Ledger.");
      invalidateInvoice();
    },
    onError: (err) => {
      setFeedback(null);
      setActionError(err);
    },
  });

  if (!isStaff) {
    return (
      <div className="space-y-4">
        <PageHeader
          eyebrow="Reviewer Workspace"
          title="Invoice Review Restricted"
          description="Reviewer permissions are required to inspect or act on invoice reviews."
        />
      </div>
    );
  }

  const inv = invoiceQuery.data;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Invoice Review"
        title={inv ? `Invoice ${inv.invoice_number}` : "Invoice Review"}
        description="Inspect extracted vs corrected data, supporting evidence, and permission-gated review actions."
        actions={
          <Link
            to="/reviews"
            className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 text-xs font-medium text-text-primary hover:bg-surface-hover"
          >
            Back to Review Work
          </Link>
        }
      />

      {invoiceQuery.isLoading ? (
        <div className="flex items-center gap-2 py-8 text-sm text-text-secondary">
          <Spinner />
          <span>Loading invoice...</span>
        </div>
      ) : invoiceQuery.isError ? (
        <ErrorBanner
          title="Could not load invoice"
          message={describeError(invoiceQuery.error).message}
          code={describeError(invoiceQuery.error).code}
        />
      ) : inv ? (
        <div className="space-y-5">
          <Card className="p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="text-base font-semibold text-text-primary">
                  {inv.party_name}
                </p>
                <p className="mt-0.5 font-mono text-xs text-text-secondary">
                  {inv.invoice_number} · Date {inv.invoice_date} · Period {inv.period} ·{" "}
                  {inv.party_gstin ?? "No GSTIN"}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Badge
                  tone={
                    inv.workflow_status === "approved" || inv.workflow_status === "posted"
                      ? "success"
                      : "warning"
                  }
                  label={inv.workflow_status}
                />
                <Badge
                  tone={inv.validation_status === "valid" ? "success" : "danger"}
                  label={`validation: ${inv.validation_status}`}
                />
              </div>
            </div>

            <div className="mt-4 grid grid-cols-2 gap-4 border-t border-border-default pt-4 sm:grid-cols-4">
              <div>
                <p className="text-[11px] uppercase tracking-[0.06em] text-text-metadata">
                  Taxable
                </p>
                <p className="mt-1 font-mono text-sm font-semibold text-text-primary">
                  {formatInr(inv.taxable_total)}
                </p>
              </div>
              <div>
                <p className="text-[11px] uppercase tracking-[0.06em] text-text-metadata">
                  CGST + SGST
                </p>
                <p className="mt-1 font-mono text-sm text-text-primary">
                  {formatInr(inv.cgst_total)} / {formatInr(inv.sgst_total)}
                </p>
              </div>
              <div>
                <p className="text-[11px] uppercase tracking-[0.06em] text-text-metadata">
                  IGST
                </p>
                <p className="mt-1 font-mono text-sm text-text-primary">
                  {formatInr(inv.igst_total)}
                </p>
              </div>
              <div>
                <p className="text-[11px] uppercase tracking-[0.06em] text-text-metadata">
                  Grand Total
                </p>
                <p className="mt-1 font-mono text-sm font-semibold text-text-primary">
                  {formatInr(inv.grand_total)}
                </p>
              </div>
            </div>

            {inv.validation_issues && inv.validation_issues.length > 0 && (
              <div className="mt-4 rounded-[var(--radius-control)] border border-warning/30 bg-warning/10 p-3">
                <p className="text-xs font-semibold text-text-primary">
                  Validation issues ({inv.validation_issues.length})
                </p>
                <ul className="mt-1.5 list-disc pl-4 text-xs text-text-secondary">
                  {inv.validation_issues.map((issue: unknown, idx: number) => (
                    <li key={idx}>
                      {typeof issue === "string"
                        ? issue
                        : ((issue as { message?: string }).message ??
                          JSON.stringify(issue))}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </Card>

          {/* Supporting Evidence (Read-Only) */}
          <Card className="p-5">
            <h2 className="text-sm font-semibold text-text-primary">
              Supporting Document Evidence
            </h2>
            {!documentId ? (
              <p className="mt-1.5 text-xs text-text-secondary">
                No source document is linked to this invoice.
              </p>
            ) : documentQuery.isLoading ? (
              <p className="mt-2 text-xs text-text-secondary">Loading evidence...</p>
            ) : documentQuery.isError ? (
              <p className="mt-2 text-xs text-danger">
                Supporting document is unavailable (
                {describeError(documentQuery.error).message}).
              </p>
            ) : documentQuery.data ? (
              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-text-secondary">
                <span>
                  Document:{" "}
                  <strong className="text-text-primary">
                    {documentQuery.data.original_filename}
                  </strong>{" "}
                  ({documentQuery.data.kind} · {documentQuery.data.status})
                </span>
                {documentQuery.data.signed_url && (
                  <a
                    href={documentQuery.data.signed_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="font-medium text-brand-forest underline"
                  >
                    Open source file
                  </a>
                )}
              </div>
            ) : null}
          </Card>

          {/* Source Snapshot vs Current Values */}
          {inv.extracted_snapshot && (
            <Card className="p-5">
              <h2 className="text-sm font-semibold text-text-primary">
                Original Source Snapshot
              </h2>
              <pre className="mt-2 max-h-48 overflow-auto rounded bg-surface-2 p-3 font-mono text-[11px] text-text-secondary">
                {JSON.stringify(inv.extracted_snapshot, null, 2)}
              </pre>
            </Card>
          )}

          {/* Permission-Separated Actions */}
          <Card className="p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-text-primary">Review Actions</h2>
              <div className="flex flex-wrap gap-1.5">
                <Badge
                  tone={canCorrect ? "info" : "neutral"}
                  label={`Correct: ${canCorrect ? "Allowed" : "Denied"}`}
                />
                <Badge
                  tone={canRevalidate ? "info" : "neutral"}
                  label={`Revalidate: ${canRevalidate ? "Allowed" : "Denied"}`}
                />
                <Badge
                  tone={canApprove ? "info" : "neutral"}
                  label={`Approve: ${canApprove ? "Allowed" : "Denied"}`}
                />
                <Badge
                  tone={canPost ? "success" : "neutral"}
                  label={`Post: ${canPost ? "Allowed" : "Denied"}`}
                />
              </div>
            </div>

            {feedback && (
              <div className="rounded-[var(--radius-control)] border border-success/30 bg-success/10 px-3 py-2 text-xs font-medium text-success">
                {feedback}
              </div>
            )}
            {actionError !== null && (
              <ErrorBanner
                title="Action failed"
                message={describeError(actionError).message}
                code={describeError(actionError).code}
              />
            )}

            {canCorrect && inv.posted_journal_id === null && (
              <div className="grid grid-cols-1 gap-3 border-t border-border-default pt-3 sm:grid-cols-3">
                <input
                  type="text"
                  placeholder="Party name override (optional)"
                  value={partyNameInput}
                  onChange={(e) => setPartyNameInput(e.target.value)}
                  className="h-9 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-xs text-text-primary"
                />
                <input
                  type="text"
                  placeholder="Invoice number override (optional)"
                  value={invoiceNumberInput}
                  onChange={(e) => setInvoiceNumberInput(e.target.value)}
                  className="h-9 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-xs text-text-primary"
                />
                <input
                  type="text"
                  placeholder="Correction reason"
                  value={correctionReason}
                  onChange={(e) => setCorrectionReason(e.target.value)}
                  className="h-9 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-xs text-text-primary"
                />
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2.5">
              {canCorrect && inv.posted_journal_id === null && (
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  disabled={correctMutation.isPending}
                  onClick={() => correctMutation.mutate()}
                >
                  {correctMutation.isPending ? "Saving..." : "Apply Correction"}
                </Button>
              )}
              {canRevalidate && inv.posted_journal_id === null && (
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  disabled={revalidateMutation.isPending}
                  onClick={() => revalidateMutation.mutate()}
                >
                  {revalidateMutation.isPending ? "Revalidating..." : "Revalidate"}
                </Button>
              )}
              {canApprove &&
                inv.posted_journal_id === null &&
                inv.workflow_status !== "approved" && (
                  <Button
                    type="button"
                    variant="primary"
                    size="sm"
                    disabled={approveMutation.isPending}
                    onClick={() => approveMutation.mutate()}
                  >
                    {approveMutation.isPending ? "Approving..." : "Approve Invoice"}
                  </Button>
                )}
              {canPost &&
                inv.posted_journal_id === null &&
                inv.workflow_status === "approved" && (
                  <Button
                    type="button"
                    variant="primary"
                    size="sm"
                    disabled={postMutation.isPending}
                    onClick={() => postMutation.mutate()}
                  >
                    {postMutation.isPending ? "Posting..." : "Post to Ledger"}
                  </Button>
                )}
            </div>
          </Card>
        </div>
      ) : null}
    </div>
  );
}
