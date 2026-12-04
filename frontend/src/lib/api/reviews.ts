import {
  mockDecideReview,
  mockGetReview,
  mockListReviews,
} from "../../mocks/mockAdapter";
import type {
  ReviewApproveRequest,
  ReviewCategory,
  ReviewClaimRequest,
  ReviewDetailBundleOut,
  ReviewDetailOut,
  ReviewEvidenceOut,
  ReviewHistoryResponse,
  ReviewItem,
  ReviewLifecycleStatus,
  ReviewProposalVersionOut,
  ReviewQueuePageOut,
  ReviewReassignRequest,
  ReviewRejectRequest,
  ReviewReleaseRequest,
  ReviewRequestChangesInput,
  ReviewRequestInfoInput,
  ReviewRespondInfoInput,
  ReviewRiskLevel,
} from "../../types/api";
import { apiFetchJson } from "./client";
import { isMockModeEnabled } from "./config";
import type { ApiCallOverrides } from "./endpoints";

function toEvidenceRecord(
  value: Record<string, unknown> | unknown[] | undefined,
): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value;
  }
  return Array.isArray(value) ? { items: value } : {};
}

function toMockReviewDetail(item: ReviewItem): ReviewDetailOut {
  const now = item.created_at ?? new Date().toISOString();
  const status: ReviewLifecycleStatus =
    item.status === "pending"
      ? "pending"
      : item.status === "rejected"
        ? "rejected"
        : item.status === "approved" || item.status === "modified"
          ? "approved"
          : "pending";
  const evidenceRecord = toEvidenceRecord(item.evidence);
  return {
    id: item.id,
    organization_id: "00000000-0000-4000-8000-000000000001",
    task_id: item.task_id,
    entity_type: "bookkeeping",
    entity_id: item.id,
    kind: item.kind,
    action_type: item.kind,
    title: item.summary,
    summary: item.summary,
    explanation: item.summary,
    suggested_action: item.suggested_action,
    status,
    review_category: "general_bookkeeping",
    risk_level: "medium",
    required_permission: "reviewer",
    proposed_version: 1,
    proposed_payload_hash: "mock-payload-hash",
    proposed_payload: evidenceRecord,
    evidence: evidenceRecord,
    evidence_refs: [],
    related_document_ids: [],
    decision: item.decision ?? null,
    decided_by: item.decided_by ?? null,
    decided_at: null,
    created_at: now,
    updated_at: item.updated_at ?? now,
  };
}

export interface ReviewQueueQuery {
  limit?: number;
  cursor?: string;
  status?: ReviewLifecycleStatus;
  task_id?: string;
  organization_id?: string;
  category?: ReviewCategory;
  risk_level?: ReviewRiskLevel;
  assigned_to_me?: boolean;
  claimed_by_me?: boolean;
  completed_only?: boolean;
  date_from?: string;
  date_to?: string;
}

export async function listReviewQueue(
  query: ReviewQueueQuery = {},
  overrides: ApiCallOverrides = {},
): Promise<ReviewQueuePageOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const page = await mockListReviews({
      task_id: query.task_id,
      status: query.status,
      limit: query.limit,
    });
    const items = page.items.map(toMockReviewDetail);
    return {
      items,
      total: items.length,
      limit: query.limit ?? 20,
      has_more: false,
      next_cursor: null,
    };
  }
  return apiFetchJson<ReviewQueuePageOut>({
    path: "/api/v1/reviews/queue",
    method: "GET",
    query: {
      limit: query.limit,
      cursor: query.cursor,
      status: query.status,
      task_id: query.task_id,
      organization_id: query.organization_id,
      category: query.category,
      risk_level: query.risk_level,
      assigned_to_me: query.assigned_to_me ? "true" : undefined,
      claimed_by_me: query.claimed_by_me ? "true" : undefined,
      completed_only: query.completed_only ? "true" : undefined,
      date_from: query.date_from,
      date_to: query.date_to,
    },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function getReviewDetailBundle(
  reviewId: string,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailBundleOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const detail = toMockReviewDetail(await mockGetReview(reviewId));
    return {
      review: detail,
      evidence_bundle: {
        review_id: detail.id,
        organization_id: detail.organization_id,
        task_id: detail.task_id,
        evidence: detail.evidence ?? {},
        evidence_refs: [],
        related_documents: [],
        entity_snapshot: {},
        extractions: [],
        agent_runs: [],
        tool_executions: [],
      },
      information_requests: [],
      proposal_versions: [
        {
          id: `${detail.id}-v1`,
          organization_id: detail.organization_id,
          review_item_id: detail.id,
          entity_type: detail.entity_type,
          entity_id: detail.entity_id,
          action_type: detail.action_type,
          version_number: detail.proposed_version,
          payload: detail.proposed_payload ?? {},
          payload_hash: detail.proposed_payload_hash,
          change_reason: "Initial agent proposal",
          created_by_role: "agent",
          created_at: detail.created_at,
        },
      ],
    };
  }
  return apiFetchJson<ReviewDetailBundleOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/detail`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function getReviewEvidence(
  reviewId: string,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewEvidenceOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const item = await mockGetReview(reviewId);
    return {
      review_id: item.id,
      organization_id: "00000000-0000-4000-8000-000000000001",
      task_id: item.task_id,
      evidence: toEvidenceRecord(item.evidence),
      evidence_refs: [],
      related_documents: [],
      entity_snapshot: {},
    };
  }
  return apiFetchJson<ReviewEvidenceOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/evidence`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function getReviewHistory(
  reviewId: string,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewHistoryResponse> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const detail = toMockReviewDetail(await mockGetReview(reviewId));
    return {
      review: detail as unknown as Record<string, unknown>,
      audit_events: [],
      proposal_versions: [],
      information_requests: [],
      task_events: [],
      tool_executions: [],
    };
  }
  return apiFetchJson<ReviewHistoryResponse>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/history`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function listReviewVersions(
  reviewId: string,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewProposalVersionOut[]> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    return [];
  }
  return apiFetchJson<ReviewProposalVersionOut[]>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/versions`,
    method: "GET",
    query: { organization_id: overrides.organizationId },
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function claimReview(
  reviewId: string,
  payload: Partial<ReviewClaimRequest> = {},
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const detail = toMockReviewDetail(await mockGetReview(reviewId));
    return {
      ...detail,
      status: "claimed",
      claimed_by: "mock-reviewer",
      claimed_at: new Date().toISOString(),
    };
  }
  return apiFetchJson<ReviewDetailOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/claim`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function releaseReview(
  reviewId: string,
  payload: ReviewReleaseRequest = {},
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const detail = toMockReviewDetail(await mockGetReview(reviewId));
    return {
      ...detail,
      status: "pending",
      claimed_by: null,
      claimed_at: null,
    };
  }
  return apiFetchJson<ReviewDetailOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/release`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function reassignReview(
  reviewId: string,
  payload: ReviewReassignRequest,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const detail = toMockReviewDetail(await mockGetReview(reviewId));
    return {
      ...detail,
      assigned_reviewer_id: payload.assignee_user_id,
    };
  }
  return apiFetchJson<ReviewDetailOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/reassign`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function approveReview(
  reviewId: string,
  payload: ReviewApproveRequest,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const decided = await mockDecideReview(reviewId, {
      status: "approved",
      notes: payload.notes ?? undefined,
    });
    return toMockReviewDetail(decided);
  }
  return apiFetchJson<ReviewDetailOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/approve`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function rejectReview(
  reviewId: string,
  payload: ReviewRejectRequest,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailOut> {
  if (isMockModeEnabled(overrides.useMocksOverride)) {
    const decided = await mockDecideReview(reviewId, {
      status: "rejected",
      notes: payload.reason,
    });
    return toMockReviewDetail(decided);
  }
  return apiFetchJson<ReviewDetailOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/reject`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function requestReviewChanges(
  reviewId: string,
  payload: ReviewRequestChangesInput,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailOut> {
  return apiFetchJson<ReviewDetailOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/request-changes`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function requestReviewInfo(
  reviewId: string,
  payload: ReviewRequestInfoInput,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailOut> {
  return apiFetchJson<ReviewDetailOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/request-info`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}

export async function respondToReviewInfo(
  reviewId: string,
  payload: ReviewRespondInfoInput,
  overrides: ApiCallOverrides & { organizationId?: string } = {},
): Promise<ReviewDetailOut> {
  return apiFetchJson<ReviewDetailOut>({
    path: `/api/v1/reviews/${encodeURIComponent(reviewId)}/respond-info`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: payload,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    accessToken: overrides.accessToken,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    fetchFn: overrides.fetchFn,
  });
}
