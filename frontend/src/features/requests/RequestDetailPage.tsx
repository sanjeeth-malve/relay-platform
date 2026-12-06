import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type ChangeEvent } from "react";
import { Link, useParams } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  PageHeader,
  Spinner,
} from "../../components/ui";
import {
  describeError,
  getReviewDetailBundle,
  listDocuments,
  respondToReviewInfo,
  uploadDocuments,
} from "../../lib/api";
import type { DocumentKind } from "../../types/api";
import { DOCUMENT_KIND_OPTIONS, validateDocumentUploadFile } from "../../types/documents";

export function RequestDetailPage() {
  const { reviewId = "" } = useParams();
  const { role, user, selectedOrganizationId } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const queryClient = useQueryClient();

  const [responseText, setResponseText] = useState("");
  const [fieldValues, setFieldValues] = useState<Record<string, string>>({});
  const [linkedDocIds, setLinkedDocIds] = useState<string[]>([]);
  const [uploadKind, setUploadKind] = useState<DocumentKind>("invoice");
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  const [uploadValidationError, setUploadValidationError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [hasSubmittedLocally, setHasSubmittedLocally] = useState(false);

  const responseTextareaId = useId();
  const fileUploadId = useId();

  const detailQuery = useQuery({
    queryKey: ["reviews", "request-detail", reviewId, organizationId],
    queryFn: () => getReviewDetailBundle(reviewId, { organizationId }),
    enabled: Boolean(reviewId),
  });

  const documentsQuery = useQuery({
    queryKey: ["documents", "for-request", organizationId],
    queryFn: () => listDocuments({ limit: 40 }, { organizationId }),
  });

  const uploadMutation = useMutation({
    mutationFn: async (file: File) =>
      uploadDocuments({ files: [file], kind: uploadKind, organizationId }),
    onSuccess: (uploaded) => {
      const created = uploaded[0];
      if (created) {
        setLinkedDocIds((prev) =>
          prev.includes(created.id) ? prev : [...prev, created.id],
        );
        setUploadNotice(
          `Attached "${created.original_filename ?? created.id}" to this response.`,
        );
      }
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
    },
  });

  const respondMutation = useMutation({
    mutationFn: () => {
      const responseData: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(fieldValues)) {
        if (v.trim().length > 0) {
          responseData[k] = v.trim();
        }
      }
      return respondToReviewInfo(
        reviewId,
        {
          response_text: responseText.trim(),
          response_data: responseData,
          linked_document_ids: linkedDocIds,
        },
        { organizationId },
      );
    },
    onSuccess: () => {
      setConfirmOpen(false);
      setHasSubmittedLocally(true);
      void queryClient.invalidateQueries({ queryKey: ["reviews"] });
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
    },
    onError: () => {
      setConfirmOpen(false);
    },
  });

  const handleFilePick = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setUploadNotice(null);
    const validationMsg = validateDocumentUploadFile(file);
    if (validationMsg) {
      setUploadValidationError(validationMsg);
      event.target.value = "";
      return;
    }
    setUploadValidationError(null);
    uploadMutation.mutate(file);
    event.target.value = "";
  };

  if (detailQuery.isLoading) {
    return <Spinner size="lg" label="Loading customer information request..." />;
  }

  if (detailQuery.error || !detailQuery.data) {
    return (
      <div className="space-y-4">
        <PageHeader
          eyebrow="Information Request"
          title="Request Unavailable"
          actions={
            <Link
              to="/requests"
              className="text-xs font-medium text-brand-forest hover:underline"
            >
              ← Back to Requests
            </Link>
          }
        />
        <ErrorBanner
          title="Could not load information request"
          {...describeError(detailQuery.error ?? new Error("Request not found"))}
        />
      </div>
    );
  }

  const { review, evidence_bundle, information_requests = [] } = detailQuery.data;
  const openInfoReq =
    information_requests.find((req) => !req.responded_at) ??
    information_requests[information_requests.length - 1];

  const isExpired =
    review.status === "expired" ||
    (Boolean(review.expires_at) && new Date(review.expires_at!).getTime() < Date.now());
  const isOpen =
    review.status === "information_requested" &&
    !hasSubmittedLocally &&
    !isExpired &&
    (!openInfoReq || !openInfoReq.responded_at);
  const blockedByPolicy =
    openInfoReq?.responder_policy === "staff_only" && role === "client";

  const requiredDocKind = openInfoReq?.required_document_kind ?? null;
  const requiredFields = openInfoReq?.required_fields ?? [];
  const availableDocs = documentsQuery.data?.items ?? [];

  const toggleDoc = (docId: string) => {
    setLinkedDocIds((prev) =>
      prev.includes(docId) ? prev.filter((id) => id !== docId) : [...prev, docId],
    );
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Customer Clarification"
        title={review.title}
        description={review.explanation || review.summary}
        badge={
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              tone={
                review.status === "information_requested"
                  ? "warning"
                  : review.status === "approved" || review.status === "consumed"
                    ? "success"
                    : review.status === "expired" || review.status === "rejected"
                      ? "danger"
                      : "info"
              }
              label={review.status}
            />
            {isExpired && <Badge tone="danger" label="expired" />}
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/requests"
              className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs font-medium text-text-primary hover:bg-surface-hover"
            >
              ← All Requests
            </Link>
            {review.task_id && (
              <Link
                to={`/tasks/${review.task_id}`}
                className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs font-medium text-brand-forest hover:bg-surface-hover"
              >
                Open Linked Task →
              </Link>
            )}
          </div>
        }
      />

      {uploadValidationError && (
        <ErrorBanner
          title="File validation failed"
          code="CLIENT_VALIDATION_ERROR"
          message={uploadValidationError}
          onDismiss={() => setUploadValidationError(null)}
        />
      )}
      {respondMutation.error && (
        <ErrorBanner
          title="Could not submit response"
          {...describeError(respondMutation.error)}
        />
      )}
      {uploadMutation.error && (
        <ErrorBanner
          title="File upload failed"
          {...describeError(uploadMutation.error)}
        />
      )}

      {hasSubmittedLocally && (
        <div
          role="status"
          className="rounded-[var(--radius-panel)] border border-success/40 bg-success/10 px-4 py-3 text-xs text-success"
        >
          Your response has been recorded. Duplicate submissions are locked while the
          workflow resumes.
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="min-w-0 space-y-6 lg:col-span-2">
          {/* Request Question */}
          <Card
            title="What Was Requested"
            subtitle={
              openInfoReq
                ? `Responder Policy: ${openInfoReq.responder_policy}`
                : "Review context"
            }
            surface={2}
          >
            {openInfoReq ? (
              <div className="space-y-3 text-xs">
                <p className="text-sm font-medium text-text-primary">
                  {openInfoReq.question}
                </p>
                {openInfoReq.explanation && (
                  <p className="text-text-secondary">{openInfoReq.explanation}</p>
                )}
                <div className="flex flex-wrap gap-2 pt-1">
                  {requiredDocKind && (
                    <Badge
                      tone="warning"
                      label={`Required document: ${requiredDocKind}`}
                    />
                  )}
                  {requiredFields.map((field) => (
                    <Badge
                      key={field}
                      tone="neutral"
                      label={`Field: ${field}`}
                      showDot={false}
                    />
                  ))}
                </div>
              </div>
            ) : (
              <p className="text-xs text-text-secondary">{review.suggested_action}</p>
            )}
          </Card>

          {/* Response Form OR Resolved View */}
          {isOpen && !blockedByPolicy ? (
            <Card
              title="Submit Clarification & Supporting Files"
              subtitle="Provides requested facts and documents directly to POST /reviews/{id}/respond-info."
              surface={1}
            >
              <div className="space-y-4">
                <div>
                  <label
                    htmlFor={responseTextareaId}
                    className="mb-1.5 block font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-muted"
                  >
                    Explanation / Clarification (required)
                  </label>
                  <textarea
                    id={responseTextareaId}
                    rows={4}
                    value={responseText}
                    onChange={(e) => setResponseText(e.target.value)}
                    placeholder="Provide clear details, GSTIN, invoice clarifications, or context for the requested items..."
                    className="w-full rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-3 text-xs text-text-primary focus:border-border-focus focus:outline-none"
                  />
                </div>

                {requiredFields.length > 0 && (
                  <div className="space-y-3 rounded-[var(--radius-control)] border border-border-subtle bg-surface-2 p-3">
                    <div className="font-mono text-[10px] font-semibold uppercase tracking-[0.07em] text-text-muted">
                      Requested Structured Fields
                    </div>
                    <div className="grid gap-3 sm:grid-cols-2">
                      {requiredFields.map((field) => (
                        <label key={field} className="space-y-1 text-xs">
                          <span className="font-mono text-[11px] text-text-primary">
                            {field}
                          </span>
                          <input
                            type="text"
                            aria-label={field}
                            value={fieldValues[field] ?? ""}
                            onChange={(e) =>
                              setFieldValues((prev) => ({
                                ...prev,
                                [field]: e.target.value,
                              }))
                            }
                            className="h-9 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs text-text-primary focus:border-border-focus focus:outline-none"
                          />
                        </label>
                      ))}
                    </div>
                  </div>
                )}

                {/* Upload & Attach Supporting Documents */}
                <div className="space-y-3 rounded-[var(--radius-control)] border border-border-subtle bg-surface-2 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.07em] text-text-muted">
                      Attach Documents ({linkedDocIds.length} selected)
                    </span>
                    <div className="flex flex-wrap items-center gap-2">
                      <select
                        aria-label="Upload document kind"
                        value={uploadKind}
                        onChange={(e) => setUploadKind(e.target.value as DocumentKind)}
                        className="h-8 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2 text-xs text-text-primary"
                      >
                        {DOCUMENT_KIND_OPTIONS.map((opt) => (
                          <option key={opt.kind} value={opt.kind}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                      <label
                        htmlFor={fileUploadId}
                        className="inline-flex h-8 cursor-pointer items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-2.5 text-xs font-medium text-text-primary hover:bg-surface-hover"
                      >
                        {uploadMutation.isPending ? "Uploading..." : "Upload File"}
                      </label>
                      <input
                        id={fileUploadId}
                        type="file"
                        accept=".pdf,.png,.jpg,.jpeg,.webp"
                        className="hidden"
                        disabled={uploadMutation.isPending}
                        onChange={handleFilePick}
                      />
                    </div>
                  </div>

                  {uploadNotice && (
                    <p role="status" className="text-xs text-success">
                      {uploadNotice}
                    </p>
                  )}

                  {availableDocs.length > 0 && (
                    <div className="grid max-h-36 gap-1.5 overflow-y-auto sm:grid-cols-2">
                      {availableDocs.map((doc) => {
                        const checked = linkedDocIds.includes(doc.id);
                        return (
                          <label
                            key={doc.id}
                            className={`flex cursor-pointer items-center gap-2 rounded border px-2.5 py-1.5 text-xs ${
                              checked
                                ? "border-brand-forest bg-surface-1 font-medium text-text-primary"
                                : "border-border-subtle bg-surface-1/60 text-text-secondary"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleDoc(doc.id)}
                            />
                            <span className="truncate">
                              {doc.original_filename ??
                                doc.filename ??
                                doc.id.slice(0, 12)}
                            </span>
                            <span className="ml-auto font-mono text-[10px] text-text-muted">
                              {doc.kind}
                            </span>
                          </label>
                        );
                      })}
                    </div>
                  )}
                </div>

                <div className="flex justify-end">
                  <Button
                    variant="primary"
                    disabled={
                      responseText.trim().length === 0 || respondMutation.isPending
                    }
                    onClick={() => setConfirmOpen(true)}
                  >
                    {respondMutation.isPending ? "Submitting..." : "Submit Information"}
                  </Button>
                </div>
              </div>
            </Card>
          ) : blockedByPolicy ? (
            <Card title="Staff Response Only" surface={2}>
              <p className="text-xs text-text-secondary">
                This request specifies responder policy <code>staff_only</code>. A staff
                reviewer or administrator must supply the response.
              </p>
            </Card>
          ) : (
            <Card title="Request History & Submitted Details" surface={1}>
              {information_requests.length === 0 ? (
                <p className="text-xs text-text-secondary">
                  This request is currently in status <code>{review.status}</code> and is
                  not accepting customer responses.
                </p>
              ) : (
                <ul className="space-y-3">
                  {information_requests.map((req) => (
                    <li
                      key={req.id}
                      className="space-y-2 rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-3 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-text-primary">
                          {req.question}
                        </span>
                        <Badge
                          tone={req.responded_at ? "success" : "danger"}
                          label={req.responded_at ? "Responded" : review.status}
                        />
                      </div>
                      {req.response_text && (
                        <p className="rounded bg-surface-1 p-2.5 text-text-primary">
                          {req.response_text}
                        </p>
                      )}
                      {req.response_data && Object.keys(req.response_data).length > 0 && (
                        <pre className="overflow-auto rounded bg-surface-1 p-2 font-mono text-[10.5px] text-text-secondary">
                          {JSON.stringify(req.response_data, null, 2)}
                        </pre>
                      )}
                      {req.responded_at && (
                        <p className="font-mono text-[10.5px] text-text-muted">
                          Submitted at{" "}
                          {new Date(req.responded_at).toLocaleString("en-IN")} (
                          {req.responded_by_role ?? "user"})
                        </p>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          )}
        </div>

        {/* Evidence sidebar */}
        <div className="space-y-6">
          <Card title="Referenced Evidence" surface={2}>
            {(evidence_bundle.related_documents?.length ?? 0) > 0 && (
              <div className="mb-3 space-y-1.5">
                <div className="font-mono text-[10px] font-semibold uppercase tracking-[0.07em] text-text-muted">
                  Related Documents
                </div>
                <ul className="space-y-1.5">
                  {evidence_bundle.related_documents?.map((doc) => (
                    <li key={doc.id}>
                      <Link
                        to={`/documents/${doc.id}`}
                        className="block truncate rounded border border-border-default bg-surface-1 px-2.5 py-1.5 text-xs font-medium text-brand-forest hover:underline"
                      >
                        {doc.original_filename ?? doc.id} ({doc.kind})
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <pre className="max-h-72 overflow-auto rounded bg-surface-1 p-2.5 font-mono text-[10.5px] text-text-secondary">
              {JSON.stringify(evidence_bundle.evidence ?? review.evidence ?? {}, null, 2)}
            </pre>
          </Card>
        </div>
      </div>

      <ConfirmDialog
        open={confirmOpen}
        title="Submit Customer Information?"
        description="Once submitted, your clarification and attached document links are persisted in the audit trail and returned to the workflow."
        confirmLabel="Confirm Submission"
        isPending={respondMutation.isPending}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => respondMutation.mutate()}
      />
    </div>
  );
}
