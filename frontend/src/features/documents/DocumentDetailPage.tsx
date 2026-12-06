import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  PageHeader,
  Spinner,
} from "../../components/ui";
import { useAuthRole } from "../../app/roleContext";
import {
  ApiError,
  correctDocumentExtraction,
  createExpenseFromExtraction,
  createInvoiceFromExtraction,
  describeError,
  extractBookkeepingDocument,
  getDocument,
  isMockModeEnabled,
  listAccountingInvoices,
  listDocumentExtractions,
  listExpenses,
} from "../../lib/api";
import type {
  AccountingInvoiceOut,
  BookkeepingDocType,
  DocumentExtractionOut,
  ExpenseOut,
  ExtractionCorrectionRequest,
} from "../../types/api";
import { formatInr } from "../../utils/inr";

const INVOICE_ELIGIBLE_DOC_TYPES = new Set<BookkeepingDocType>([
  "purchase_invoice",
  "sales_invoice",
]);

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function readExtractedParty(
  payload: Record<string, unknown>,
  role: "supplier" | "buyer",
): { name: string | null; gstin: string | null; stateCode: string | null } {
  const nested = asRecord(payload[role]);
  if (role === "supplier") {
    return {
      name:
        asString(nested?.name) ??
        asString(payload.vendor_name) ??
        asString(payload.party_name),
      gstin:
        asString(nested?.gstin) ??
        asString(payload.supplier_gstin) ??
        asString(payload.party_gstin),
      stateCode: asString(nested?.state_code) ?? asString(payload.party_state_code),
    };
  }
  return {
    name: asString(nested?.name) ?? asString(payload.customer_name),
    gstin: asString(nested?.gstin) ?? asString(payload.buyer_gstin),
    stateCode: asString(nested?.state_code),
  };
}

function readAmountField(
  payload: Record<string, unknown>,
  primaryKey: string,
  fallbackKey?: string,
): unknown {
  if (payload[primaryKey] !== undefined && payload[primaryKey] !== null) {
    return payload[primaryKey];
  }
  if (
    fallbackKey &&
    payload[fallbackKey] !== undefined &&
    payload[fallbackKey] !== null
  ) {
    return payload[fallbackKey];
  }
  return undefined;
}

function asText(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return "—";
}

function asMoney(value: unknown, currency = "INR"): string {
  if (typeof value === "string" || typeof value === "number") {
    return formatInr(String(value), { prefix: currency === "INR" ? "symbol" : "code" });
  }
  return "—";
}

function extractionStatusTone(
  status: DocumentExtractionOut["status"],
): "success" | "warning" | "danger" | "planning" | "info" {
  switch (status) {
    case "completed":
      return "success";
    case "needs_review":
      return "warning";
    case "failed":
      return "danger";
    case "processing":
      return "planning";
    default:
      return "info";
  }
}

export function DocumentDetailPage() {
  const { documentId = "" } = useParams<{ documentId: string }>();
  const { role, user, selectedOrganizationId } = useAuthRole();
  const isStaff = role === "reviewer" || role === "admin";
  const orgId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const queryClient = useQueryClient();

  const [actionBanner, setActionBanner] = useState<{
    tone: "success" | "danger";
    message: string;
  } | null>(null);

  const docQuery = useQuery({
    queryKey: ["document", documentId, orgId],
    enabled: Boolean(documentId),
    queryFn: () => getDocument(documentId, { organizationId: orgId }),
  });

  const extractionsQuery = useQuery({
    queryKey: ["document-extractions", documentId, orgId],
    enabled: Boolean(documentId),
    queryFn: () =>
      listDocumentExtractions(
        documentId,
        { limit: 20, offset: 0 },
        { organizationId: orgId },
      ),
  });

  const isMockMode = isMockModeEnabled();

  const extractMutation = useMutation({
    mutationFn: () =>
      extractBookkeepingDocument(documentId, {}, { organizationId: orgId }),
    onMutate: () => setActionBanner(null),
    onSuccess: (res) => {
      setActionBanner({
        tone: "success",
        message: res.reused_cached
          ? `Loaded cached extraction ${res.extraction.id} (${res.extraction.status}).`
          : `Extraction finished with status "${res.extraction.status}".`,
      });
      void queryClient.invalidateQueries({ queryKey: ["document", documentId] });
      void queryClient.invalidateQueries({
        queryKey: ["document-extractions", documentId],
      });
    },
    onError: (err) => {
      setActionBanner({
        tone: "danger",
        message:
          err instanceof ApiError
            ? `${err.code}: ${err.message}`
            : "Extraction trigger failed.",
      });
    },
  });

  const latestExtraction: DocumentExtractionOut | undefined = extractionsQuery.data?.[0];

  const isInvoiceDocType =
    latestExtraction !== undefined &&
    INVOICE_ELIGIBLE_DOC_TYPES.has(latestExtraction.doc_type);
  const isReceiptDocType = latestExtraction?.doc_type === "expense_receipt";

  const invoicesQuery = useQuery({
    queryKey: ["bookkeeping", "invoices", "by-extraction", orgId],
    enabled: Boolean(latestExtraction && isInvoiceDocType && !isMockMode),
    queryFn: () => listAccountingInvoices({ limit: 100 }, { organizationId: orgId }),
  });

  const expensesQuery = useQuery({
    queryKey: ["bookkeeping", "expenses", "by-extraction", orgId],
    enabled: Boolean(latestExtraction && isReceiptDocType && !isMockMode),
    queryFn: () => listExpenses({ limit: 100 }, { organizationId: orgId }),
  });

  const [createdInvoice, setCreatedInvoice] = useState<AccountingInvoiceOut | null>(null);
  const [createdExpense, setCreatedExpense] = useState<ExpenseOut | null>(null);

  const convertInvoiceMutation = useMutation({
    mutationFn: (extractionId: string) =>
      createInvoiceFromExtraction(
        {
          extraction_id: extractionId,
          document_kind: "invoice",
          allow_duplicate_for_review: true,
        },
        { organizationId: orgId },
      ),
    onMutate: () => setActionBanner(null),
    onSuccess: (inv) => {
      setCreatedInvoice(inv);
      setActionBanner({
        tone: "success",
        message: `Accounting invoice ${inv.invoice_number} (${inv.id}) is staged with status "${inv.workflow_status}".`,
      });
      void queryClient.invalidateQueries({ queryKey: ["bookkeeping", "invoices"] });
    },
    onError: (err) => {
      void queryClient.invalidateQueries({ queryKey: ["bookkeeping", "invoices"] });
      void invoicesQuery.refetch();
      const desc = describeError(err);
      setActionBanner({
        tone: "danger",
        message: `${desc.code ? `${desc.code}: ` : ""}${desc.message}`,
      });
    },
  });

  const convertExpenseMutation = useMutation({
    mutationFn: (extractionId: string) =>
      createExpenseFromExtraction(
        {
          extraction_id: extractionId,
        },
        { organizationId: orgId },
      ),
    onMutate: () => setActionBanner(null),
    onSuccess: (exp) => {
      setCreatedExpense(exp);
      setActionBanner({
        tone: "success",
        message: `Expense draft for ${exp.vendor_name} (${exp.id}) is staged with status "${exp.workflow_status}".`,
      });
      void queryClient.invalidateQueries({ queryKey: ["bookkeeping", "expenses"] });
    },
    onError: (err) => {
      void queryClient.invalidateQueries({ queryKey: ["bookkeeping", "expenses"] });
      void expensesQuery.refetch();
      const desc = describeError(err);
      setActionBanner({
        tone: "danger",
        message: `${desc.code ? `${desc.code}: ` : ""}${desc.message}`,
      });
    },
  });

  // Correction state scoped cleanly to active extraction
  const [showCorrectForm, setShowCorrectForm] = useState(false);
  const [confirmCorrectOpen, setConfirmCorrectOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [docTypeOverride, setDocTypeOverride] = useState<string>("");
  const [invoiceNumber, setInvoiceNumber] = useState("");
  const [invoiceDate, setInvoiceDate] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [vendorName, setVendorName] = useState("");
  const [customerName, setCustomerName] = useState("");
  const [supplierGstin, setSupplierGstin] = useState("");
  const [buyerGstin, setBuyerGstin] = useState("");
  const [taxableAmount, setTaxableAmount] = useState("");
  const [cgstAmount, setCgstAmount] = useState("");
  const [sgstAmount, setSgstAmount] = useState("");
  const [igstAmount, setIgstAmount] = useState("");
  const [totalAmount, setTotalAmount] = useState("");
  const [currency, setCurrency] = useState("INR");
  const lastPopulatedIdRef = useRef<string | null>(null);

  const reasonInputId = useId();

  useEffect(() => {
    if (!latestExtraction || lastPopulatedIdRef.current === latestExtraction.id) {
      return;
    }
    lastPopulatedIdRef.current = latestExtraction.id;
    const p = latestExtraction.extracted_payload ?? {};
    const supplier = readExtractedParty(p, "supplier");
    const buyer = readExtractedParty(p, "buyer");
    const rawTaxable = readAmountField(p, "taxable_total", "taxable_amount");
    const rawCgst = readAmountField(p, "cgst_total", "cgst_amount");
    const rawSgst = readAmountField(p, "sgst_total", "sgst_amount");
    const rawIgst = readAmountField(p, "igst_total", "igst_amount");
    const rawTotal = readAmountField(p, "grand_total", "total_amount");

    setDocTypeOverride(latestExtraction.doc_type);
    setInvoiceNumber(typeof p.invoice_number === "string" ? p.invoice_number : "");
    setInvoiceDate(typeof p.invoice_date === "string" ? p.invoice_date : "");
    setDueDate(typeof p.due_date === "string" ? p.due_date : "");
    setVendorName(supplier.name ?? "");
    setCustomerName(buyer.name ?? "");
    setSupplierGstin(supplier.gstin ?? "");
    setBuyerGstin(buyer.gstin ?? "");
    setTaxableAmount(rawTaxable !== undefined ? String(rawTaxable) : "");
    setCgstAmount(rawCgst !== undefined ? String(rawCgst) : "");
    setSgstAmount(rawSgst !== undefined ? String(rawSgst) : "");
    setIgstAmount(rawIgst !== undefined ? String(rawIgst) : "");
    setTotalAmount(rawTotal !== undefined ? String(rawTotal) : "");
    setCurrency(typeof p.currency === "string" && p.currency ? p.currency : "INR");
  }, [latestExtraction]);

  const correctionMutation = useMutation({
    mutationFn: (confirmReason: string) => {
      if (!latestExtraction) {
        throw new Error("No extraction selected.");
      }
      const payload: ExtractionCorrectionRequest = {
        reason: confirmReason,
        doc_type: (docTypeOverride || undefined) as BookkeepingDocType | undefined,
        invoice_number: invoiceNumber.trim() || null,
        invoice_date: invoiceDate.trim() || null,
        due_date: dueDate.trim() || null,
        vendor_name: vendorName.trim() || null,
        customer_name: customerName.trim() || null,
        supplier_gstin: supplierGstin.trim() || null,
        buyer_gstin: buyerGstin.trim() || null,
        taxable_amount: taxableAmount.trim() || null,
        cgst_amount: cgstAmount.trim() || null,
        sgst_amount: sgstAmount.trim() || null,
        igst_amount: igstAmount.trim() || null,
        total_amount: totalAmount.trim() || null,
        currency: currency.trim() || "INR",
      };
      return correctDocumentExtraction(latestExtraction.id, payload, {
        organizationId: orgId,
      });
    },
    onMutate: () => setActionBanner(null),
    onSuccess: (updated) => {
      setConfirmCorrectOpen(false);
      setShowCorrectForm(false);
      setReason("");
      lastPopulatedIdRef.current = null;
      setActionBanner({
        tone: "success",
        message: `Saved extraction correction (${updated.validation_status}). Ledger records remain unchanged until downstream approval & posting.`,
      });
      void queryClient.invalidateQueries({
        queryKey: ["document-extractions", documentId],
      });
    },
    onError: (err) => {
      setConfirmCorrectOpen(false);
      setActionBanner({
        tone: "danger",
        message:
          err instanceof ApiError
            ? `${err.code}: ${err.message}`
            : "Extraction correction failed.",
      });
    },
  });

  if (docQuery.isLoading) {
    return (
      <div className="mx-auto flex w-full max-w-[1160px] items-center gap-2 py-8 text-xs text-text-secondary">
        <Spinner label="Loading document detail" />
        <span>Loading document {documentId}...</span>
      </div>
    );
  }

  if (docQuery.isError || !docQuery.data) {
    return (
      <div className="mx-auto w-full max-w-[960px] space-y-4">
        <Link
          to="/documents"
          className="inline-flex items-center gap-1.5 font-mono text-xs text-text-secondary hover:text-text-primary"
        >
          ← Back to Documents
        </Link>
        <ErrorBanner
          title={`Document ${documentId} unavailable`}
          message={
            docQuery.error instanceof Error
              ? docQuery.error.message
              : "Could not load document metadata."
          }
        />
      </div>
    );
  }

  const doc = docQuery.data;
  const displayName =
    doc.original_filename ?? doc.filename ?? `Document ${doc.id.slice(0, 8)}`;
  const extracted = latestExtraction?.extracted_payload ?? {};
  const rawExtracted = latestExtraction?.raw_extracted_payload ?? null;
  const supplierInfo = readExtractedParty(extracted, "supplier");
  const buyerInfo = readExtractedParty(extracted, "buyer");
  const extractedDirection =
    asString(extracted.direction) ??
    (latestExtraction?.doc_type === "purchase_invoice"
      ? "purchase"
      : latestExtraction?.doc_type === "sales_invoice"
        ? "sales"
        : null);
  const taxableVal = readAmountField(extracted, "taxable_total", "taxable_amount");
  const cgstVal = readAmountField(extracted, "cgst_total", "cgst_amount");
  const sgstVal = readAmountField(extracted, "sgst_total", "sgst_amount");
  const igstVal = readAmountField(extracted, "igst_total", "igst_amount");
  const cessVal = readAmountField(extracted, "cess_total", "cess_amount");
  const grandTotalVal = readAmountField(extracted, "grand_total", "total_amount");
  const lineItems = Array.isArray(extracted.lines)
    ? (extracted.lines as Array<Record<string, unknown>>)
    : Array.isArray(extracted.line_items)
      ? (extracted.line_items as Array<Record<string, unknown>>)
      : [];
  const docCurrency = typeof extracted.currency === "string" ? extracted.currency : "INR";
  const allExtractions = extractionsQuery.data ?? [];
  const sourceEvidence = latestExtraction?.source_evidence ?? [];

  const invoiceList = Array.isArray(invoicesQuery.data?.items)
    ? invoicesQuery.data.items
    : [];
  const expenseList = Array.isArray(expensesQuery.data?.items)
    ? expensesQuery.data.items
    : [];
  const existingInvoice =
    createdInvoice && createdInvoice.extraction_id === latestExtraction?.id
      ? createdInvoice
      : latestExtraction
        ? (invoiceList.find((inv) => inv.extraction_id === latestExtraction.id) ?? null)
        : null;
  const existingExpense =
    createdExpense && createdExpense.extraction_id === latestExtraction?.id
      ? createdExpense
      : latestExtraction
        ? (expenseList.find((exp) => exp.extraction_id === latestExtraction.id) ?? null)
        : null;
  const extractionInFlight =
    extractMutation.isPending || latestExtraction?.status === "processing";

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link
          to="/documents"
          className="inline-flex items-center gap-1.5 font-mono text-xs text-text-secondary hover:text-text-primary"
        >
          ← Back to Documents
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          {doc.download_url && (
            <a
              href={doc.download_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] hover:bg-surface-hover"
            >
              Download source file ↗
            </a>
          )}
          <Button
            variant="primary"
            size="sm"
            disabled={extractionInFlight}
            onClick={() => extractMutation.mutate()}
          >
            {extractMutation.isPending
              ? "Extracting..."
              : latestExtraction
                ? "Refresh Extraction"
                : "Run Extraction"}
          </Button>
        </div>
      </div>

      <PageHeader
        eyebrow={`Document · ${doc.kind}`}
        title={displayName}
        description={`Content-Type: ${doc.content_type ?? "unknown"} · Uploaded: ${doc.uploaded_at ?? doc.created_at ?? "—"}`}
        badge={
          <Badge
            tone={
              doc.status === "processed"
                ? "success"
                : doc.status === "failed"
                  ? "danger"
                  : doc.status === "processing"
                    ? "planning"
                    : "info"
            }
            label={doc.status}
          />
        }
      />

      {actionBanner && (
        <div
          role={actionBanner.tone === "danger" ? "alert" : "status"}
          className={`rounded-[var(--radius-control)] border px-3.5 py-2.5 text-xs ${
            actionBanner.tone === "danger"
              ? "border-danger/40 bg-danger/10 text-danger"
              : "border-success/40 bg-success/10 text-success"
          }`}
        >
          {actionBanner.message}
        </div>
      )}

      {doc.status === "failed" && (
        <ErrorBanner
          tone="danger"
          title="Document rejected or processing failed"
          message="The backend marked this document as failed. Inspect extraction errors below or re-upload a valid file."
        />
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <div className="min-w-0 space-y-5 lg:col-span-5">
          <Card
            title="Document Metadata"
            subtitle="Authoritative metadata returned by GET /api/v1/documents/{id}."
            surface="elevated"
          >
            <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 text-xs">
              <dt className="font-mono text-text-metadata">Document ID</dt>
              <dd className="break-all font-mono text-text-primary">{doc.id}</dd>
              <dt className="font-mono text-text-metadata">Kind</dt>
              <dd className="font-mono text-text-primary">{doc.kind}</dd>
              <dt className="font-mono text-text-metadata">Status</dt>
              <dd className="font-mono text-text-primary">{doc.status}</dd>
              <dt className="font-mono text-text-metadata">Size</dt>
              <dd className="font-mono text-text-primary">
                {doc.size_bytes !== null && doc.size_bytes !== undefined
                  ? `${doc.size_bytes} B`
                  : "—"}
              </dd>
              <dt className="font-mono text-text-metadata">Download URL</dt>
              <dd className="font-mono text-text-primary">
                {doc.download_url ? "Signed URL available" : "Not provided"}
              </dd>
            </dl>
          </Card>

          {latestExtraction && (
            <Card
              title="Validation & Confidence"
              subtitle={`Extraction ${latestExtraction.id.slice(0, 8)} · Validation: ${latestExtraction.validation_status}`}
              surface="clay"
            >
              <div className="space-y-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge
                    tone={extractionStatusTone(latestExtraction.status)}
                    label={`status: ${latestExtraction.status}`}
                  />
                  <Badge
                    tone={
                      latestExtraction.validation_status === "valid"
                        ? "success"
                        : latestExtraction.validation_status === "invalid"
                          ? "danger"
                          : "warning"
                    }
                    label={`validation: ${latestExtraction.validation_status}`}
                  />
                  {latestExtraction.overall_confidence !== null &&
                    latestExtraction.overall_confidence !== undefined && (
                      <Badge
                        tone="neutral"
                        label={`confidence ${(latestExtraction.overall_confidence * 100).toFixed(0)}%`}
                        showDot={false}
                      />
                    )}
                </div>

                {latestExtraction.error_message && (
                  <ErrorBanner
                    title={latestExtraction.error_code ?? "Extraction Error"}
                    message={latestExtraction.error_message}
                  />
                )}

                {(latestExtraction.validation_errors?.length ?? 0) > 0 && (
                  <div className="space-y-1.5">
                    <div className="font-mono text-[11px] font-semibold text-danger">
                      Validation Errors ({latestExtraction.validation_errors?.length})
                    </div>
                    <ul className="space-y-1">
                      {latestExtraction.validation_errors?.map((issue, idx) => (
                        <li
                          key={`${issue.code}-${idx}`}
                          className="rounded border border-danger/35 bg-danger/10 px-2.5 py-1.5 text-danger"
                        >
                          <span className="font-mono font-semibold">{issue.code}</span>
                          {issue.field_path ? ` (${issue.field_path})` : ""}:{" "}
                          {issue.message}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {(latestExtraction.validation_warnings?.length ?? 0) > 0 && (
                  <div className="space-y-1.5">
                    <div className="font-mono text-[11px] font-semibold text-warning">
                      Warnings ({latestExtraction.validation_warnings?.length})
                    </div>
                    <ul className="space-y-1">
                      {latestExtraction.validation_warnings?.map((issue, idx) => (
                        <li
                          key={`${issue.code}-${idx}`}
                          className="rounded border border-warning/40 bg-warning/10 px-2.5 py-1.5 text-text-primary"
                        >
                          <span className="font-mono font-semibold">{issue.code}</span>
                          {issue.field_path ? ` (${issue.field_path})` : ""}:{" "}
                          {issue.message}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {latestExtraction.corrected_at && (
                  <div className="rounded border border-brand-forest/30 bg-brand-forest/5 px-3 py-2">
                    <div className="font-mono text-[11px] font-semibold text-brand-forest">
                      Human-Corrected Extraction
                    </div>
                    <div className="text-text-secondary">
                      Corrected at {latestExtraction.corrected_at} (history entries:{" "}
                      {latestExtraction.correction_history?.length ?? 0}). Raw AI output
                      remains preserved separately.
                    </div>
                  </div>
                )}
              </div>
            </Card>
          )}

          {latestExtraction && (
            <Card
              title="Accounting Conversion"
              subtitle="Promote extracted bookkeeping data into a staged draft without auto-posting to the ledger."
              surface="elevated"
            >
              {isInvoiceDocType ? (
                existingInvoice ? (
                  <div className="space-y-3 text-xs">
                    {createdInvoice && createdInvoice.id === existingInvoice.id && (
                      <div
                        role="status"
                        className="rounded border border-success/40 bg-success/10 px-2.5 py-2 text-success"
                      >
                        Draft invoice {existingInvoice.invoice_number} created (status:{" "}
                        <strong>{existingInvoice.workflow_status}</strong>).
                      </div>
                    )}
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge
                        tone={
                          existingInvoice.workflow_status === "posted" ||
                          existingInvoice.workflow_status === "paid"
                            ? "success"
                            : existingInvoice.workflow_status === "needs_review"
                              ? "warning"
                              : "info"
                        }
                        label={`Invoice: ${existingInvoice.workflow_status}`}
                      />
                      <Badge
                        tone={
                          existingInvoice.validation_status === "valid"
                            ? "success"
                            : existingInvoice.validation_status === "invalid"
                              ? "danger"
                              : "warning"
                        }
                        label={`validation: ${existingInvoice.validation_status}`}
                      />
                    </div>
                    <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5 font-mono text-[11px]">
                      <dt className="text-text-metadata">Invoice ID</dt>
                      <dd className="break-all text-text-primary">
                        {existingInvoice.id}
                      </dd>
                      <dt className="text-text-metadata">Invoice No.</dt>
                      <dd className="text-text-primary">
                        {existingInvoice.invoice_number}
                      </dd>
                      <dt className="text-text-metadata">Grand Total</dt>
                      <dd className="text-text-primary">
                        {formatInr(existingInvoice.grand_total)}
                      </dd>
                    </dl>
                    <Link
                      to={`/bookkeeping/invoices?invoiceId=${encodeURIComponent(existingInvoice.id)}&period=${encodeURIComponent(existingInvoice.period)}`}
                      className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-2 px-3 text-xs font-medium text-text-primary hover:bg-surface-hover"
                    >
                      Open Draft Invoice in Books & Reports →
                    </Link>
                  </div>
                ) : (
                  <div className="space-y-3 text-xs">
                    <p className="text-text-secondary">
                      {latestExtraction.validation_status === "invalid"
                        ? "This extraction has validation errors (such as GSTIN checksum failures). Creating a draft will stage a needs_review accounting invoice for staff correction and approval."
                        : "Convert this validated extraction into a draft accounting invoice. Posting to the General Ledger remains a separate staff action."}
                    </p>
                    {convertInvoiceMutation.isPending && (
                      <div
                        role="status"
                        className="flex items-center gap-2 rounded border border-border-default bg-surface-1 px-2.5 py-2 text-text-secondary"
                      >
                        <Spinner size="sm" label="Creating draft invoice..." />
                        <span>Creating draft invoice...</span>
                      </div>
                    )}
                    {Boolean(convertInvoiceMutation.error) && (
                      <div role="alert" className="space-y-1.5">
                        <ErrorBanner
                          title="Draft invoice conversion failed"
                          {...describeError(convertInvoiceMutation.error)}
                        />
                        {convertInvoiceMutation.error instanceof ApiError &&
                          convertInvoiceMutation.error.code === "NETWORK_ERROR" && (
                            <p className="font-mono text-[11px] text-text-secondary">
                              A network or timeout error does not mean the backend failed.
                              Existing drafts are refreshed automatically; retrying is
                              idempotent.
                            </p>
                          )}
                      </div>
                    )}
                    <Button
                      variant="primary"
                      size="sm"
                      disabled={
                        isMockMode ||
                        extractionInFlight ||
                        latestExtraction.status === "failed" ||
                        convertInvoiceMutation.isPending ||
                        invoicesQuery.isLoading
                      }
                      onClick={() => convertInvoiceMutation.mutate(latestExtraction.id)}
                    >
                      {convertInvoiceMutation.isPending
                        ? "Creating draft invoice..."
                        : "Create Draft Invoice"}
                    </Button>
                  </div>
                )
              ) : isReceiptDocType ? (
                existingExpense ? (
                  <div className="space-y-3 text-xs">
                    {createdExpense && createdExpense.id === existingExpense.id && (
                      <div
                        role="status"
                        className="rounded border border-success/40 bg-success/10 px-2.5 py-2 text-success"
                      >
                        Draft expense created (status:{" "}
                        <strong>{existingExpense.workflow_status}</strong>).
                      </div>
                    )}
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge
                        tone={
                          existingExpense.workflow_status === "posted"
                            ? "success"
                            : existingExpense.workflow_status === "needs_review"
                              ? "warning"
                              : "info"
                        }
                        label={`Expense: ${existingExpense.workflow_status}`}
                      />
                    </div>
                    <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5 font-mono text-[11px]">
                      <dt className="text-text-metadata">Expense ID</dt>
                      <dd className="break-all text-text-primary">
                        {existingExpense.id}
                      </dd>
                      <dt className="text-text-metadata">Vendor</dt>
                      <dd className="text-text-primary">{existingExpense.vendor_name}</dd>
                      <dt className="text-text-metadata">Total</dt>
                      <dd className="text-text-primary">
                        {formatInr(existingExpense.total_amount)}
                      </dd>
                    </dl>
                    <Link
                      to="/bookkeeping/invoices"
                      className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-2 px-3 text-xs font-medium text-text-primary hover:bg-surface-hover"
                    >
                      Open Expense in Books & Reports →
                    </Link>
                  </div>
                ) : (
                  <div className="space-y-3 text-xs">
                    <p className="text-text-secondary">
                      Promote this expense receipt extraction into a staged expense draft.
                    </p>
                    {convertExpenseMutation.isPending && (
                      <div
                        role="status"
                        className="flex items-center gap-2 rounded border border-border-default bg-surface-1 px-2.5 py-2 text-text-secondary"
                      >
                        <Spinner size="sm" label="Creating draft expense..." />
                        <span>Creating draft expense...</span>
                      </div>
                    )}
                    {Boolean(convertExpenseMutation.error) && (
                      <div role="alert">
                        <ErrorBanner
                          title="Draft expense conversion failed"
                          {...describeError(convertExpenseMutation.error)}
                        />
                      </div>
                    )}
                    <Button
                      variant="primary"
                      size="sm"
                      disabled={
                        isMockMode ||
                        extractionInFlight ||
                        latestExtraction.status === "failed" ||
                        convertExpenseMutation.isPending ||
                        expensesQuery.isLoading
                      }
                      onClick={() => convertExpenseMutation.mutate(latestExtraction.id)}
                    >
                      {convertExpenseMutation.isPending
                        ? "Creating draft expense..."
                        : "Create Draft Expense"}
                    </Button>
                  </div>
                )
              ) : (
                <p className="text-xs text-text-muted">
                  Document type{" "}
                  <code className="font-mono">{latestExtraction.doc_type}</code> cannot be
                  converted directly into an accounting invoice or expense draft.
                </p>
              )}
            </Card>
          )}
        </div>

        <div className="min-w-0 space-y-5 lg:col-span-7">
          <Card
            title="Extracted Fields & Correction"
            subtitle="Structured bookkeeping extraction; edits only update extraction via POST /extractions/{id}/correct (never direct ledger writes)."
            surface="elevated"
            action={
              latestExtraction && isStaff ? (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setShowCorrectForm((prev) => !prev)}
                >
                  {showCorrectForm ? "Close Correction Form" : "Correct Extracted Fields"}
                </Button>
              ) : latestExtraction ? (
                <Badge tone="neutral" label="Reviewer required to edit" showDot={false} />
              ) : undefined
            }
          >
            {extractionsQuery.isLoading ? (
              <div className="flex items-center gap-2 py-6 text-xs text-text-secondary">
                <Spinner label="Loading extractions" />
                <span>Loading extraction records...</span>
              </div>
            ) : extractionsQuery.isError ? (
              <ErrorBanner
                title="Could not load extractions"
                message={
                  extractionsQuery.error instanceof Error
                    ? extractionsQuery.error.message
                    : "Failed to query document extractions."
                }
                onRetry={() => void extractionsQuery.refetch()}
              />
            ) : !latestExtraction ? (
              <EmptyState
                badgeLabel="No Extraction Yet"
                title="Document has not been extracted"
                description="Click 'Run / Refresh Extraction' above to run Bookkeeping Document Intelligence for this file."
              />
            ) : (
              <div className="space-y-5">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                    <div className="font-mono text-[10px] uppercase tracking-[0.06em] text-text-metadata">
                      Parties & Identifiers
                    </div>
                    <dl className="mt-2 space-y-1.5">
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">Doc Type / Direction</dt>
                        <dd className="font-mono">
                          {latestExtraction.doc_type}
                          {extractedDirection ? ` (${extractedDirection})` : ""}
                        </dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">Supplier / Vendor</dt>
                        <dd>{asText(supplierInfo.name)}</dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">Customer / Buyer</dt>
                        <dd>{asText(buyerInfo.name)}</dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">Supplier GSTIN</dt>
                        <dd className="font-mono">{asText(supplierInfo.gstin)}</dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">Buyer GSTIN</dt>
                        <dd className="font-mono">{asText(buyerInfo.gstin)}</dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">Invoice No.</dt>
                        <dd className="font-mono">{asText(extracted.invoice_number)}</dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">Invoice / Due Date</dt>
                        <dd className="font-mono">
                          {asText(extracted.invoice_date)} / {asText(extracted.due_date)}
                        </dd>
                      </div>
                    </dl>
                  </div>

                  <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                    <div className="font-mono text-[10px] uppercase tracking-[0.06em] text-text-metadata">
                      Monetary & GST Summary ({docCurrency})
                    </div>
                    <dl className="mt-2 space-y-1.5">
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">Taxable Total</dt>
                        <dd className="font-mono">{asMoney(taxableVal, docCurrency)}</dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">CGST</dt>
                        <dd className="font-mono">{asMoney(cgstVal, docCurrency)}</dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">SGST</dt>
                        <dd className="font-mono">{asMoney(sgstVal, docCurrency)}</dd>
                      </div>
                      <div className="flex justify-between gap-2">
                        <dt className="text-text-metadata">IGST</dt>
                        <dd className="font-mono">{asMoney(igstVal, docCurrency)}</dd>
                      </div>
                      {cessVal !== undefined && (
                        <div className="flex justify-between gap-2">
                          <dt className="text-text-metadata">Cess</dt>
                          <dd className="font-mono">{asMoney(cessVal, docCurrency)}</dd>
                        </div>
                      )}
                      <div className="flex justify-between gap-2 border-t border-border-default pt-1.5 font-medium">
                        <dt className="text-text-primary">Grand Total</dt>
                        <dd className="font-mono text-text-primary">
                          {asMoney(grandTotalVal, docCurrency)}
                        </dd>
                      </div>
                    </dl>
                  </div>
                </div>

                {lineItems.length > 0 && (
                  <div className="space-y-2">
                    <div className="font-mono text-[11px] font-semibold uppercase tracking-[0.06em] text-text-metadata">
                      Extracted Line Items ({lineItems.length})
                    </div>
                    <div className="overflow-x-auto rounded-[var(--radius-control)] border border-border-default">
                      <table className="w-full min-w-[640px] border-collapse text-left text-xs">
                        <thead>
                          <tr className="border-b border-border-default bg-surface-2/80 font-mono text-[10.5px] uppercase text-text-metadata">
                            <th className="px-3 py-2">Description</th>
                            <th className="px-3 py-2">HSN</th>
                            <th className="px-3 py-2 text-right">Qty</th>
                            <th className="px-3 py-2 text-right">Rate</th>
                            <th className="px-3 py-2 text-right">Taxable</th>
                            <th className="px-3 py-2 text-right">GST</th>
                            <th className="px-3 py-2 text-right">CGST</th>
                            <th className="px-3 py-2 text-right">SGST</th>
                            <th className="px-3 py-2 text-right">IGST</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-border-default">
                          {lineItems.map((line, i) => (
                            <tr key={i}>
                              <td className="px-3 py-2">{asText(line.description)}</td>
                              <td className="px-3 py-2 font-mono">
                                {asText(line.hsn_code)}
                              </td>
                              <td className="px-3 py-2 text-right font-mono">
                                {asText(line.quantity)}
                              </td>
                              <td className="px-3 py-2 text-right font-mono">
                                {asMoney(line.unit_price, docCurrency)}
                              </td>
                              <td className="px-3 py-2 text-right font-mono">
                                {asMoney(line.taxable_value, docCurrency)}
                              </td>
                              <td className="px-3 py-2 text-right font-mono">
                                {asText(line.gst_rate)}%
                              </td>
                              <td className="px-3 py-2 text-right font-mono">
                                {asMoney(line.cgst, docCurrency)}
                              </td>
                              <td className="px-3 py-2 text-right font-mono">
                                {asMoney(line.sgst, docCurrency)}
                              </td>
                              <td className="px-3 py-2 text-right font-mono">
                                {asMoney(line.igst, docCurrency)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {sourceEvidence.length > 0 && (
                  <details className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                    <summary className="cursor-pointer font-mono text-[11px] font-medium text-text-secondary">
                      Field Provenance ({sourceEvidence.length} traces)
                    </summary>
                    <ul className="mt-2 space-y-1.5">
                      {sourceEvidence.map((trace, idx) => (
                        <li
                          key={`${trace.field_path}-${idx}`}
                          className="rounded border border-border-default bg-surface-2 px-2.5 py-1.5 font-mono text-[11px]"
                        >
                          <span className="font-semibold text-text-primary">
                            {trace.field_path}
                          </span>{" "}
                          <span className="text-text-metadata">
                            (p.{trace.source_page ?? "?"}, {trace.source_method})
                          </span>
                          {trace.source_excerpt ? `: ${trace.source_excerpt}` : ""}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}

                {allExtractions.length > 1 && (
                  <details className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                    <summary className="cursor-pointer font-mono text-[11px] font-medium text-text-secondary">
                      Extraction History ({allExtractions.length} attempts)
                    </summary>
                    <ul className="mt-2 space-y-1">
                      {allExtractions.map((ext) => (
                        <li
                          key={ext.id}
                          className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]"
                        >
                          <span>
                            {ext.id.slice(0, 8)} · attempt #{ext.attempt_count} ·{" "}
                            {ext.status} ({ext.validation_status})
                          </span>
                          <span className="text-text-metadata">{ext.created_at}</span>
                        </li>
                      ))}
                    </ul>
                  </details>
                )}

                {rawExtracted && latestExtraction.corrected_at && (
                  <details className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3 text-xs">
                    <summary className="cursor-pointer font-mono text-[11px] font-medium text-text-secondary">
                      Compare original AI-extracted snapshot (pre-correction)
                    </summary>
                    <pre className="mt-2 overflow-x-auto font-mono text-[11px] text-text-metadata">
                      {JSON.stringify(rawExtracted, null, 2)}
                    </pre>
                  </details>
                )}

                {showCorrectForm && (
                  <div className="space-y-3 rounded-[var(--radius-control)] border border-border-strong bg-surface-1 p-4 text-xs">
                    <div className="font-mono text-[11px] font-semibold uppercase tracking-[0.06em] text-brand-forest">
                      Correction Submission (POST /extractions/{"{id}"}/correct)
                    </div>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Invoice Number
                        </span>
                        <input
                          type="text"
                          value={invoiceNumber}
                          onChange={(e) => setInvoiceNumber(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Vendor / Supplier Name
                        </span>
                        <input
                          type="text"
                          value={vendorName}
                          onChange={(e) => setVendorName(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Customer Name
                        </span>
                        <input
                          type="text"
                          value={customerName}
                          onChange={(e) => setCustomerName(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Supplier GSTIN
                        </span>
                        <input
                          type="text"
                          value={supplierGstin}
                          onChange={(e) => setSupplierGstin(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5 font-mono"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Buyer GSTIN
                        </span>
                        <input
                          type="text"
                          value={buyerGstin}
                          onChange={(e) => setBuyerGstin(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5 font-mono"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Invoice Date (YYYY-MM-DD)
                        </span>
                        <input
                          type="text"
                          value={invoiceDate}
                          onChange={(e) => setInvoiceDate(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5 font-mono"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Due Date (YYYY-MM-DD)
                        </span>
                        <input
                          type="text"
                          value={dueDate}
                          onChange={(e) => setDueDate(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5 font-mono"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Taxable Amount
                        </span>
                        <input
                          type="text"
                          value={taxableAmount}
                          onChange={(e) => setTaxableAmount(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5 font-mono"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          CGST / SGST / IGST
                        </span>
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                          <input
                            aria-label="CGST amount"
                            type="text"
                            value={cgstAmount}
                            onChange={(e) => setCgstAmount(e.target.value)}
                            placeholder="CGST"
                            className="w-full rounded border border-border-default bg-surface-elevated px-2 py-1.5 font-mono"
                          />
                          <input
                            aria-label="SGST amount"
                            type="text"
                            value={sgstAmount}
                            onChange={(e) => setSgstAmount(e.target.value)}
                            placeholder="SGST"
                            className="w-full rounded border border-border-default bg-surface-elevated px-2 py-1.5 font-mono"
                          />
                          <input
                            aria-label="IGST amount"
                            type="text"
                            value={igstAmount}
                            onChange={(e) => setIgstAmount(e.target.value)}
                            placeholder="IGST"
                            className="w-full rounded border border-border-default bg-surface-elevated px-2 py-1.5 font-mono"
                          />
                        </div>
                      </label>
                      <label className="space-y-1">
                        <span className="font-mono text-[11px] text-text-metadata">
                          Total Amount ({currency})
                        </span>
                        <input
                          type="text"
                          value={totalAmount}
                          onChange={(e) => setTotalAmount(e.target.value)}
                          className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5 font-mono"
                        />
                      </label>
                    </div>
                    <label htmlFor={reasonInputId} className="block space-y-1">
                      <span className="font-mono text-[11px] text-text-primary">
                        Correction Reason (required, min 3 chars)
                      </span>
                      <input
                        id={reasonInputId}
                        type="text"
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                        placeholder="e.g. Fixed supplier GSTIN digit from PDF scan"
                        className="w-full rounded border border-border-default bg-surface-elevated px-2.5 py-1.5"
                      />
                    </label>
                    <div className="flex justify-end gap-2">
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setShowCorrectForm(false)}
                      >
                        Cancel
                      </Button>
                      <Button
                        variant="primary"
                        size="sm"
                        disabled={
                          reason.trim().length < 3 || correctionMutation.isPending
                        }
                        onClick={() => setConfirmCorrectOpen(true)}
                      >
                        Review & Submit Correction
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </Card>
        </div>
      </div>

      <ConfirmDialog
        open={confirmCorrectOpen}
        title="Confirm Extraction Correction"
        description={`Apply human correction to extraction ${latestExtraction?.id ?? ""}? Original extracted snapshot will be retained in correction_history. Accounting ledger entries are not modified directly.`}
        confirmLabel="Submit Correction"
        isPending={correctionMutation.isPending}
        reasonLabel="Audit Reason"
        reasonRequired
        initialReason={reason}
        onCancel={() => setConfirmCorrectOpen(false)}
        onConfirm={(confirmedReason) => correctionMutation.mutate(confirmedReason)}
      />
    </div>
  );
}
