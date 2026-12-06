import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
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
import { TabsBar } from "../../components/ui/FormPrimitives";
import {
  ApiError,
  approveReview,
  claimReview,
  describeError,
  getReviewDetailBundle,
  getReviewHistory,
  listReviewVersions,
  reassignReview,
  rejectReview,
  releaseReview,
  requestReviewChanges,
  requestReviewInfo,
} from "../../lib/api";
import type {
  DocumentKind,
  ReviewChangeFieldSpec,
  ReviewLifecycleStatus,
} from "../../types/api";
import { DOCUMENT_KIND_OPTIONS } from "../../types/documents";

type ActiveTab = "proposal" | "evidence" | "history";
type PendingConfirmKind =
  | null
  | "approve"
  | "reject"
  | "release"
  | "reassign"
  | "request_changes"
  | "request_info";

const DECIDABLE_STATUSES = new Set<ReviewLifecycleStatus>([
  "pending",
  "claimed",
  "changes_requested",
  "information_requested",
]);

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function ReviewDetailPage() {
  const { reviewId = "" } = useParams();
  const { role, user, selectedOrganizationId, hasReviewerPermission } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const queryClient = useQueryClient();

  const isStaff = role === "reviewer" || role === "admin";
  const isAdmin = role === "admin";
  const canApproveReview = hasReviewerPermission("review.approve");

  const [activeTab, setActiveTab] = useState<ActiveTab>("proposal");
  const [confirmKind, setConfirmKind] = useState<PendingConfirmKind>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);

  // Claim / Reassign state
  const [claimTtlMinutes, setClaimTtlMinutes] = useState(30);
  const [reassignUserId, setReassignUserId] = useState("");
  const [reassignTtlMinutes, setReassignTtlMinutes] = useState(60);

  // Approve / Reject notes
  const [approveNotes, setApproveNotes] = useState("");
  const [rejectDisposition, setRejectDisposition] = useState("policy_violation");

  // Request Changes state
  const [changesComments, setChangesComments] = useState("");
  const [changeFields, setChangeFields] = useState<ReviewChangeFieldSpec[]>([
    { field: "", previous_value: "", requested_value: "", reason: "", required: true },
  ]);

  // Request Info state
  const [infoQuestion, setInfoQuestion] = useState("");
  const [infoExplanation, setInfoExplanation] = useState("");
  const [infoRequiredDocKind, setInfoRequiredDocKind] = useState<"" | DocumentKind>("");
  const [infoRequiredFieldsCsv, setInfoRequiredFieldsCsv] = useState("");
  const [infoResponderPolicy, setInfoResponderPolicy] = useState<
    "client_only" | "staff_only" | "client_or_staff"
  >("client_or_staff");

  const bundleQuery = useQuery({
    queryKey: ["reviews", "bundle", reviewId, organizationId],
    queryFn: () => getReviewDetailBundle(reviewId, { organizationId }),
    enabled: Boolean(reviewId) && isStaff,
  });

  const historyQuery = useQuery({
    queryKey: ["reviews", "history", reviewId, organizationId],
    queryFn: () => getReviewHistory(reviewId, { organizationId }),
    enabled: Boolean(reviewId) && isStaff && activeTab === "history",
  });

  const versionsQuery = useQuery({
    queryKey: ["reviews", "versions", reviewId, organizationId],
    queryFn: () => listReviewVersions(reviewId, { organizationId }),
    enabled: Boolean(reviewId) && isStaff,
  });

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: ["reviews"] });
    void queryClient.invalidateQueries({ queryKey: ["tasks"] });
  };

  const handleMutationError = (err: unknown) => {
    setConfirmKind(null);
    setActionSuccess(null);
    setActionError(err);
    if (
      err instanceof ApiError &&
      (err.status === 409 || err.status === 410 || err.code === "REVIEW_GONE")
    ) {
      // Automatically pull latest review version/hash so a stale proposal cannot be retried blindly.
      void queryClient.invalidateQueries({
        queryKey: ["reviews", "bundle", reviewId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["reviews", "versions", reviewId],
      });
    }
  };

  const claimMutation = useMutation({
    mutationFn: () =>
      claimReview(
        reviewId,
        {
          expected_version: bundleQuery.data?.review.proposed_version ?? null,
          ttl_minutes: claimTtlMinutes,
        },
        { organizationId },
      ),
    onSuccess: () => {
      setActionError(null);
      setActionSuccess(`Claimed review for ${claimTtlMinutes} minutes.`);
      refreshAll();
    },
    onError: handleMutationError,
  });

  const releaseMutation = useMutation({
    mutationFn: (reason: string) =>
      releaseReview(reviewId, { reason: reason.trim() || null }, { organizationId }),
    onSuccess: () => {
      setConfirmKind(null);
      setActionError(null);
      setActionSuccess("Released active review claim back to queue.");
      refreshAll();
    },
    onError: handleMutationError,
  });

  const reassignMutation = useMutation({
    mutationFn: (reason: string) =>
      reassignReview(
        reviewId,
        {
          assignee_user_id: reassignUserId.trim(),
          ttl_minutes: reassignTtlMinutes,
          reason,
        },
        { organizationId },
      ),
    onSuccess: () => {
      setConfirmKind(null);
      setActionError(null);
      setActionSuccess(`Reassigned review to staff user ${reassignUserId.trim()}.`);
      refreshAll();
    },
    onError: handleMutationError,
  });

  const approveMutation = useMutation({
    mutationFn: (reason: string) => {
      const rev = bundleQuery.data?.review;
      if (!rev) throw new Error("Review bundle not loaded.");
      return approveReview(
        reviewId,
        {
          expected_version: rev.proposed_version,
          expected_payload_hash: rev.proposed_payload_hash,
          notes: reason.trim() || approveNotes.trim() || null,
        },
        { organizationId },
      );
    },
    onSuccess: () => {
      setConfirmKind(null);
      setActionError(null);
      setActionSuccess(
        "Review approved with version & payload-hash verification. Consequential execution unblocked.",
      );
      refreshAll();
    },
    onError: handleMutationError,
  });

  const rejectMutation = useMutation({
    mutationFn: (reason: string) => {
      const rev = bundleQuery.data?.review;
      if (!rev) throw new Error("Review bundle not loaded.");
      return rejectReview(
        reviewId,
        {
          expected_version: rev.proposed_version,
          reason,
          disposition: rejectDisposition.trim() || null,
        },
        { organizationId },
      );
    },
    onSuccess: () => {
      setConfirmKind(null);
      setActionError(null);
      setActionSuccess("Review rejected cleanly.");
      refreshAll();
    },
    onError: handleMutationError,
  });

  const requestChangesMutation = useMutation({
    mutationFn: () => {
      const rev = bundleQuery.data?.review;
      if (!rev) throw new Error("Review bundle not loaded.");
      const cleaned = changeFields
        .filter((f) => f.field.trim().length > 0 && f.reason.trim().length > 0)
        .map((f) => ({
          ...f,
          field: f.field.trim(),
          reason: f.reason.trim(),
        }));
      return requestReviewChanges(
        reviewId,
        {
          expected_version: rev.proposed_version,
          changes: cleaned,
          comments: changesComments.trim(),
        },
        { organizationId },
      );
    },
    onSuccess: () => {
      setConfirmKind(null);
      setActionError(null);
      setActionSuccess("Structured change request recorded.");
      refreshAll();
    },
    onError: handleMutationError,
  });

  const requestInfoMutation = useMutation({
    mutationFn: () => {
      const rev = bundleQuery.data?.review;
      if (!rev) throw new Error("Review bundle not loaded.");
      const fields = infoRequiredFieldsCsv
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      return requestReviewInfo(
        reviewId,
        {
          expected_version: rev.proposed_version,
          question: infoQuestion.trim(),
          explanation: infoExplanation.trim(),
          required_document_kind: infoRequiredDocKind || null,
          required_fields: fields,
          responder_policy: infoResponderPolicy,
        },
        { organizationId },
      );
    },
    onSuccess: () => {
      setConfirmKind(null);
      setActionError(null);
      setActionSuccess(
        "Information request dispatched to customer workflow (`/requests`).",
      );
      refreshAll();
    },
    onError: handleMutationError,
  });

  if (!isStaff) {
    return (
      <div className="space-y-4">
        <PageHeader
          eyebrow="Human Governance"
          title="Reviewer Workspace Restricted"
          description="Only reviewers or administrators can inspect review governance controls."
        />
        <Link
          to={`/requests/${reviewId}`}
          className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs font-medium text-brand-forest hover:bg-surface-hover"
        >
          Open Customer Information Request View →
        </Link>
      </div>
    );
  }

  if (bundleQuery.isLoading) {
    return <Spinner size="lg" label="Loading canonical review workspace..." />;
  }

  if (bundleQuery.error || !bundleQuery.data) {
    return (
      <div className="space-y-4">
        <PageHeader
          eyebrow="Review Detail"
          title="Review Unavailable"
          actions={
            <Link
              to="/reviews"
              className="text-xs font-medium text-brand-forest hover:underline"
            >
              ← Back to Queue
            </Link>
          }
        />
        <ErrorBanner
          title="Could not load review bundle"
          {...describeError(bundleQuery.error ?? new Error("Review item missing"))}
        />
      </div>
    );
  }

  const {
    review,
    evidence_bundle,
    information_requests = [],
    proposal_versions: bundleVersions = [],
  } = bundleQuery.data;
  const versions =
    (versionsQuery.data && versionsQuery.data.length > 0
      ? versionsQuery.data
      : bundleVersions) ?? [];

  const isDecidable = DECIDABLE_STATUSES.has(review.status) && !review.invalidated_at;
  const blockedByAdminGate = review.required_permission === "admin" && !isAdmin;
  const isConflictOrGoneError =
    actionError instanceof ApiError &&
    (actionError.status === 410 ||
      actionError.status === 409 ||
      actionError.code === "REVIEW_GONE");

  const updateChangeField = (idx: number, patch: Partial<ReviewChangeFieldSpec>) => {
    setChangeFields((prev) =>
      prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)),
    );
  };

  const validChangeFieldsCount = changeFields.filter(
    (f) => f.field.trim().length > 0 && f.reason.trim().length > 0,
  ).length;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Canonical HITL Review"
        title={review.title}
        description={review.explanation || review.summary}
        badge={
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              tone={
                review.status === "approved" ||
                review.status === "modified" ||
                review.status === "consumed"
                  ? "success"
                  : review.status === "rejected" ||
                      review.status === "expired" ||
                      review.status === "invalidated"
                    ? "danger"
                    : "warning"
              }
              label={review.status}
            />
            <Badge
              tone={
                review.risk_level === "consequential" || review.risk_level === "high"
                  ? "danger"
                  : "neutral"
              }
              label={`risk: ${review.risk_level}`}
            />
            <Badge tone="neutral" label={`v${review.proposed_version}`} showDot={false} />
            {review.required_permission === "admin" && (
              <Badge tone="danger" label="admin_only" showDot={false} />
            )}
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/reviews"
              className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs font-medium text-text-primary hover:bg-surface-hover"
            >
              ← Queue
            </Link>
            {review.task_id && (
              <Link
                to={`/tasks/${review.task_id}`}
                className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs font-medium text-brand-forest hover:bg-surface-hover"
              >
                Open Task →
              </Link>
            )}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => void bundleQuery.refetch()}
            >
              Reload Version
            </Button>
          </div>
        }
      />

      {Boolean(actionError) && (
        <ErrorBanner
          title={
            isConflictOrGoneError
              ? "Review version changed or review already resolved (reload required)"
              : "Review action failed"
          }
          {...describeError(actionError)}
          onRetry={isConflictOrGoneError ? () => void bundleQuery.refetch() : undefined}
        />
      )}

      {actionSuccess && (
        <div
          role="status"
          className="rounded-[var(--radius-panel)] border border-success/40 bg-success/10 px-4 py-3 text-xs text-success"
        >
          {actionSuccess}
        </div>
      )}

      {(review.invalidated_at ||
        review.status === "expired" ||
        review.status === "consumed") && (
        <div
          role="status"
          className="rounded-[var(--radius-panel)] border border-border-default bg-surface-2 px-4 py-3 text-xs text-text-secondary"
        >
          <strong className="text-text-primary">Lifecycle Notice:</strong> Status is{" "}
          <code>{review.status}</code>
          {review.invalidated_reason ? ` — ${review.invalidated_reason}` : ""}
          {review.consumed_at
            ? ` (consumed at ${new Date(review.consumed_at).toLocaleString("en-IN")})`
            : ""}
          . Consequential actions are locked.
        </div>
      )}

      {/* Claim / Lease / Reassign Bar */}
      <Card
        title="Claim & Assignment Governance"
        subtitle={`Hash: ${review.proposed_payload_hash.slice(0, 16)}... · Category: ${review.review_category} · Required Permission: ${review.required_permission}`}
        surface={2}
      >
        <div className="flex flex-wrap items-center justify-between gap-4 text-xs">
          <div className="min-w-0 space-y-1">
            <div className="break-all">
              <span className="text-text-muted">Claimed By:</span>{" "}
              <span className="font-mono text-text-primary">
                {review.claimed_by ?? "Unclaimed"}
              </span>
              {review.claim_expires_at && (
                <span className="ml-2 text-text-muted">
                  (expires {new Date(review.claim_expires_at).toLocaleString("en-IN")})
                </span>
              )}
            </div>
            <div className="break-all">
              <span className="text-text-muted">Assigned Reviewer:</span>{" "}
              <span className="font-mono text-text-primary">
                {review.assigned_reviewer_id ?? "Queue Pool"}
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <input
              type="number"
              aria-label="Claim TTL minutes"
              min={5}
              max={240}
              value={claimTtlMinutes}
              onChange={(e) => setClaimTtlMinutes(Number(e.target.value) || 30)}
              className="h-8 w-20 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2 font-mono text-xs"
            />
            <Button
              variant="secondary"
              size="sm"
              disabled={!isDecidable || claimMutation.isPending}
              onClick={() => claimMutation.mutate()}
            >
              {claimMutation.isPending ? "Claiming..." : "Claim Lock"}
            </Button>
            {review.claimed_by && (
              <Button
                variant="secondary"
                size="sm"
                disabled={!isDecidable || releaseMutation.isPending}
                onClick={() => setConfirmKind("release")}
              >
                Release Claim
              </Button>
            )}
            {isAdmin && (
              <Button
                variant="secondary"
                size="sm"
                disabled={!isDecidable || reassignMutation.isPending}
                onClick={() => setConfirmKind("reassign")}
              >
                Reassign (Admin)
              </Button>
            )}
          </div>
        </div>
      </Card>

      {/* Main Split: Evidence/Proposal Tabs vs Decision Controls */}
      <div className="grid gap-6 lg:grid-cols-12">
        {/* Left 7 cols: Tabs */}
        <div className="min-w-0 space-y-4 lg:col-span-7">
          <TabsBar
            ariaLabel="Review detail sections"
            tabs={[
              {
                id: "proposal",
                label: `Proposal Payload (v${review.proposed_version})`,
              },
              { id: "evidence", label: "Evidence Bundle" },
              { id: "history", label: "History & Info Requests" },
            ]}
            activeTab={activeTab}
            onChange={(nextTab) => setActiveTab(nextTab)}
          />

          {activeTab === "proposal" && (
            <Card
              title="Proposed Consequential Payload"
              subtitle="Bound cryptographically via expected_version and expected_payload_hash on approval."
              surface={1}
            >
              <pre className="max-h-96 overflow-auto rounded bg-surface-2 p-3 font-mono text-[11px] text-text-primary">
                {JSON.stringify(review.proposed_payload ?? {}, null, 2)}
              </pre>

              {versions.length > 0 && (
                <div className="mt-4 space-y-2 border-t border-border-subtle pt-4">
                  <div className="font-mono text-[10px] font-semibold uppercase tracking-[0.07em] text-text-muted">
                    Proposal Version History ({versions.length})
                  </div>
                  <ul className="space-y-2">
                    {versions.map((ver) => (
                      <li
                        key={ver.id}
                        className="rounded-[var(--radius-control)] border border-border-default bg-surface-2 p-2.5 text-xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-mono font-semibold text-text-primary">
                            v{ver.version_number} · {ver.action_type}
                          </span>
                          <span className="font-mono text-[10.5px] text-text-muted">
                            hash: {ver.payload_hash.slice(0, 12)}
                          </span>
                        </div>
                        <p className="mt-1 text-text-secondary">{ver.change_reason}</p>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </Card>
          )}

          {activeTab === "evidence" && (
            <Card
              title="Linked Evidence & Execution Context"
              subtitle="Source documents, deterministic validations, agent confidence, and tool audit."
              surface={1}
            >
              <div className="space-y-4 text-xs">
                {(evidence_bundle.related_documents?.length ?? 0) > 0 && (
                  <div className="space-y-1.5">
                    <div className="font-mono text-[10px] font-semibold uppercase text-text-muted">
                      Related Documents
                    </div>
                    <ul className="space-y-1">
                      {evidence_bundle.related_documents?.map((doc) => (
                        <li key={doc.id}>
                          <Link
                            to={`/documents/${doc.id}`}
                            className="font-medium text-brand-forest hover:underline"
                          >
                            {doc.original_filename ?? doc.id} ({doc.kind} · {doc.status})
                          </Link>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                <div>
                  <div className="mb-1 font-mono text-[10px] font-semibold uppercase text-text-muted">
                    Entity Snapshot & Evidence
                  </div>
                  <pre className="max-h-80 overflow-auto rounded bg-surface-2 p-3 font-mono text-[11px] text-text-secondary">
                    {JSON.stringify(
                      {
                        entity_snapshot: evidence_bundle.entity_snapshot,
                        evidence: evidence_bundle.evidence ?? review.evidence,
                        extractions: evidence_bundle.extractions,
                      },
                      null,
                      2,
                    )}
                  </pre>
                </div>
              </div>
            </Card>
          )}

          {activeTab === "history" && (
            <Card
              title="Review Audit Events & Info Requests"
              subtitle="Full persisted governance log from GET /api/v1/reviews/{id}/history."
              surface={1}
            >
              {historyQuery.isLoading ? (
                <Spinner size="sm" label="Loading audit history..." />
              ) : (
                <div className="space-y-4 text-xs">
                  {information_requests.length > 0 && (
                    <div className="space-y-2">
                      <div className="font-mono text-[10px] font-semibold uppercase text-text-muted">
                        Customer Info Requests ({information_requests.length})
                      </div>
                      {information_requests.map((ir) => (
                        <div
                          key={ir.id}
                          className="rounded border border-border-default bg-surface-2 p-2.5"
                        >
                          <div className="font-semibold text-text-primary">
                            {ir.question}
                          </div>
                          {ir.response_text && (
                            <p className="mt-1 text-text-secondary">
                              Response: {ir.response_text}
                            </p>
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                  <div>
                    <div className="mb-1 font-mono text-[10px] font-semibold uppercase text-text-muted">
                      Audit Events ({historyQuery.data?.audit_events.length ?? 0})
                    </div>
                    <pre className="max-h-80 overflow-auto rounded bg-surface-2 p-3 font-mono text-[11px] text-text-secondary">
                      {JSON.stringify(historyQuery.data?.audit_events ?? [], null, 2)}
                    </pre>
                  </div>
                </div>
              )}
            </Card>
          )}
        </div>

        {/* Right 5 cols: Canonical Decision Workbench */}
        <div className="min-w-0 space-y-6 lg:col-span-5">
          <Card
            title="Decision Workbench"
            subtitle={
              blockedByAdminGate
                ? "Admin role required to decide this item."
                : "Every consequential action confirms version & payload hash."
            }
            surface={2}
          >
            {!isDecidable ? (
              <div className="space-y-3 text-xs">
                <p className="text-text-secondary">
                  This review is already in state{" "}
                  <strong className="text-text-primary">{review.status}</strong>.
                </p>
                {review.decision && (
                  <pre className="overflow-auto rounded bg-surface-1 p-2.5 font-mono text-[11px] text-text-primary">
                    {JSON.stringify(review.decision, null, 2)}
                  </pre>
                )}
              </div>
            ) : (
              <div className="space-y-5">
                {blockedByAdminGate && (
                  <ErrorBanner
                    tone="warning"
                    title="Admin Authorization Required"
                    message="Switch to an Admin session/role to approve or reject this high-privilege item."
                  />
                )}

                {/* Primary Approve / Reject */}
                <div className="space-y-2">
                  <label className="block space-y-1 text-xs">
                    <span className="font-mono text-[10.5px] text-text-muted">
                      Approval / Decision Notes (optional)
                    </span>
                    <textarea
                      rows={2}
                      value={approveNotes}
                      onChange={(e) => setApproveNotes(e.target.value)}
                      placeholder="Optional audit remarks..."
                      className="w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-2 text-xs text-text-primary"
                    />
                  </label>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    <Button
                      variant="primary"
                      disabled={
                        blockedByAdminGate ||
                        !canApproveReview ||
                        approveMutation.isPending
                      }
                      title={
                        !canApproveReview
                          ? "Requires review.approve permission for this organization."
                          : undefined
                      }
                      onClick={() => setConfirmKind("approve")}
                    >
                      Approve
                    </Button>
                    <Button
                      variant="danger"
                      disabled={blockedByAdminGate || rejectMutation.isPending}
                      onClick={() => setConfirmKind("reject")}
                    >
                      Reject
                    </Button>
                  </div>
                </div>

                {/* Request Changes */}
                <div className="space-y-2 border-t border-border-subtle pt-4 text-xs">
                  <div className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.06em] text-text-muted">
                    Request Structured Changes
                  </div>
                  <input
                    type="text"
                    aria-label="Overall change comments"
                    value={changesComments}
                    onChange={(e) => setChangesComments(e.target.value)}
                    placeholder="Overall change summary (min 3 chars)"
                    className="h-8 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs"
                  />
                  {changeFields.map((spec, idx) => (
                    <div
                      key={idx}
                      className="grid grid-cols-1 gap-2 rounded border border-border-subtle bg-surface-1 p-2 sm:grid-cols-2"
                    >
                      <input
                        type="text"
                        aria-label={`Change field path ${idx + 1}`}
                        value={spec.field}
                        onChange={(e) =>
                          updateChangeField(idx, { field: e.target.value })
                        }
                        placeholder="Field (e.g. supplier_gstin)"
                        className="h-8 rounded border border-border-default bg-surface-elevated px-2 font-mono text-[11px]"
                      />
                      <input
                        type="text"
                        aria-label={`Requested value ${idx + 1}`}
                        value={String(spec.requested_value ?? "")}
                        onChange={(e) =>
                          updateChangeField(idx, { requested_value: e.target.value })
                        }
                        placeholder="Requested value"
                        className="h-8 rounded border border-border-default bg-surface-elevated px-2 text-[11px]"
                      />
                      <input
                        type="text"
                        aria-label={`Change reason ${idx + 1}`}
                        value={spec.reason}
                        onChange={(e) =>
                          updateChangeField(idx, { reason: e.target.value })
                        }
                        placeholder="Reason for this field change"
                        className="h-8 rounded border border-border-default bg-surface-elevated px-2 text-[11px] sm:col-span-2"
                      />
                    </div>
                  ))}
                  <div className="flex items-center justify-between gap-2">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() =>
                        setChangeFields((prev) => [
                          ...prev,
                          {
                            field: "",
                            previous_value: "",
                            requested_value: "",
                            reason: "",
                            required: true,
                          },
                        ])
                      }
                    >
                      + Add Field Spec
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={
                        blockedByAdminGate ||
                        changesComments.trim().length < 3 ||
                        validChangeFieldsCount === 0 ||
                        requestChangesMutation.isPending
                      }
                      onClick={() => setConfirmKind("request_changes")}
                    >
                      Request Changes
                    </Button>
                  </div>
                </div>

                {/* Request Customer Information */}
                <div className="space-y-2 border-t border-border-subtle pt-4 text-xs">
                  <div className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.06em] text-text-muted">
                    Request Information (Pauses Task)
                  </div>
                  <input
                    type="text"
                    aria-label="Info request question"
                    value={infoQuestion}
                    onChange={(e) => setInfoQuestion(e.target.value)}
                    placeholder="Question for customer or staff..."
                    className="h-8 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs"
                  />
                  <input
                    type="text"
                    aria-label="Info request explanation"
                    value={infoExplanation}
                    onChange={(e) => setInfoExplanation(e.target.value)}
                    placeholder="Why this info is required..."
                    className="h-8 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 text-xs"
                  />
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    <select
                      aria-label="Required document kind"
                      value={infoRequiredDocKind}
                      onChange={(e) =>
                        setInfoRequiredDocKind(e.target.value as "" | DocumentKind)
                      }
                      className="h-8 rounded border border-border-default bg-surface-1 px-2 text-xs"
                    >
                      <option value="">No required doc kind</option>
                      {DOCUMENT_KIND_OPTIONS.map((opt) => (
                        <option key={opt.kind} value={opt.kind}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                    <select
                      aria-label="Responder policy"
                      value={infoResponderPolicy}
                      onChange={(e) =>
                        setInfoResponderPolicy(
                          e.target.value as
                            "client_only" | "staff_only" | "client_or_staff",
                        )
                      }
                      className="h-8 rounded border border-border-default bg-surface-1 px-2 text-xs"
                    >
                      <option value="client_or_staff">Client or Staff</option>
                      <option value="client_only">Client Only</option>
                      <option value="staff_only">Staff Only</option>
                    </select>
                  </div>
                  <input
                    type="text"
                    aria-label="Required fields CSV"
                    value={infoRequiredFieldsCsv}
                    onChange={(e) => setInfoRequiredFieldsCsv(e.target.value)}
                    placeholder="Required fields CSV (e.g. supplier_gstin, invoice_no)"
                    className="h-8 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-2.5 font-mono text-[11px]"
                  />
                  <div className="flex justify-end">
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={
                        blockedByAdminGate ||
                        infoQuestion.trim().length < 3 ||
                        infoExplanation.trim().length < 3 ||
                        requestInfoMutation.isPending
                      }
                      onClick={() => setConfirmKind("request_info")}
                    >
                      Request Info
                    </Button>
                  </div>
                </div>
              </div>
            )}
          </Card>
        </div>
      </div>

      {/* Confirmation Dialogs */}
      <ConfirmDialog
        open={confirmKind === "approve"}
        title="Confirm Version-Locked Approval"
        description={`Approve review v${review.proposed_version} (hash ${review.proposed_payload_hash.slice(0, 12)}) and permit execution?`}
        confirmLabel="Confirm Approve"
        isPending={approveMutation.isPending}
        reasonLabel="Approval Notes (optional)"
        initialReason={approveNotes}
        onCancel={() => setConfirmKind(null)}
        onConfirm={(reason) => approveMutation.mutate(reason)}
      />

      <ConfirmDialog
        open={confirmKind === "reject"}
        title="Confirm Rejection"
        description="Rejecting halts this proposed consequential action. Provide an audit reason."
        confirmLabel="Confirm Reject"
        confirmVariant="danger"
        isPending={rejectMutation.isPending}
        reasonLabel="Rejection Reason"
        reasonRequired
        onCancel={() => setConfirmKind(null)}
        onConfirm={(reason) => rejectMutation.mutate(reason)}
      >
        <label className="block space-y-1 text-xs">
          <span className="font-mono text-[10.5px] text-text-muted">Disposition</span>
          <input
            type="text"
            value={rejectDisposition}
            onChange={(e) => setRejectDisposition(e.target.value)}
            className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 text-xs"
          />
        </label>
      </ConfirmDialog>

      <ConfirmDialog
        open={confirmKind === "release"}
        title="Release Claim Lock?"
        description="Returns this item to the unassigned reviewer pool."
        confirmLabel="Confirm Release"
        isPending={releaseMutation.isPending}
        reasonLabel="Release Reason (optional)"
        onCancel={() => setConfirmKind(null)}
        onConfirm={(reason) => releaseMutation.mutate(reason)}
      />

      <ConfirmDialog
        open={confirmKind === "reassign"}
        title="Reassign Review (Admin)"
        description="No backend staff-directory lookup endpoint is available yet; enter the target staff user UUID directly."
        confirmLabel="Confirm Reassign"
        isPending={reassignMutation.isPending}
        reasonLabel="Reassignment Reason"
        reasonRequired
        onCancel={() => setConfirmKind(null)}
        onConfirm={(reason) => {
          if (!UUID_PATTERN.test(reassignUserId.trim())) {
            setActionError(new Error("Assignee User ID must be a valid UUID."));
            setConfirmKind(null);
            return;
          }
          reassignMutation.mutate(reason);
        }}
      >
        <div className="space-y-2 text-xs">
          <label className="block space-y-1">
            <span className="font-mono text-[10.5px] text-text-muted">
              Assignee Staff User UUID
            </span>
            <input
              type="text"
              value={reassignUserId}
              onChange={(e) => setReassignUserId(e.target.value)}
              placeholder="xxxxxxxx-xxxx-4xxx-8xxx-xxxxxxxxxxxx"
              className="h-8 w-full rounded border border-border-default bg-surface-1 px-2.5 font-mono text-xs"
            />
          </label>
          <label className="block space-y-1">
            <span className="font-mono text-[10.5px] text-text-muted">TTL Minutes</span>
            <input
              type="number"
              min={5}
              max={480}
              value={reassignTtlMinutes}
              onChange={(e) => setReassignTtlMinutes(Number(e.target.value) || 60)}
              className="h-8 w-24 rounded border border-border-default bg-surface-1 px-2 font-mono text-xs"
            />
          </label>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={confirmKind === "request_changes"}
        title="Dispatch Structured Change Request?"
        description={`Send ${validChangeFieldsCount} field-level correction request(s) for version v${review.proposed_version}.`}
        confirmLabel="Confirm Request Changes"
        isPending={requestChangesMutation.isPending}
        onCancel={() => setConfirmKind(null)}
        onConfirm={() => requestChangesMutation.mutate()}
      />

      <ConfirmDialog
        open={confirmKind === "request_info"}
        title="Request Additional Information?"
        description="Transitions review to information_requested and pauses associated workflow execution."
        confirmLabel="Confirm Request Info"
        isPending={requestInfoMutation.isPending}
        onCancel={() => setConfirmKind(null)}
        onConfirm={() => requestInfoMutation.mutate()}
      />
    </div>
  );
}
