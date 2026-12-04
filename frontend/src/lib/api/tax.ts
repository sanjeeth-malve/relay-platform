import type {
  ExternalGstr2bRecord,
  GstFilingPollResponse,
  GstFilingSubmitResponse,
  GstPeriodListResponse,
  GstPeriodSummaryResponse,
  GstReadinessOut,
  GstReconciliationRunRequest,
  GstRequestApprovalResponse,
  GstReturnDraftListResponse,
  GstReturnVersionListResponse,
  TaxAcknowledgementOut,
  TaxDiscrepancyOut,
  TaxDiscrepancyResolveRequest,
  TaxFilingAttemptOut,
  TaxReconciliationOut,
  TaxReturnDraftOut,
  TaxReturnPreparationRequest,
  TaxSubmitReturnRequest,
} from "../../types/api";
import { apiFetchJson, buildApiEndpointUrl } from "./client";
import { buildAuthHeaders, notifyUnauthorizedResponse } from "./config";
import type { ApiCallOverrides } from "./endpoints";
import { parseApiErrorEnvelope } from "./errors";

type OrgScoped = ApiCallOverrides & { organizationId?: string };

export interface DownloadedGstExportFile {
  blob: Blob;
  filename: string;
  mediaType: string;
}

function extractFilenameFromDisposition(
  headerValue: string | null,
  fallback: string,
): string {
  if (!headerValue) return fallback;
  const match = /filename="?([^";\r\n]+)"?/i.exec(headerValue);
  const raw = match?.[1]?.trim();
  if (!raw) return fallback;
  const safe = raw.replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^[.-]+|[.-]+$/g, "");
  return safe || fallback;
}

export async function listTaxPeriods(
  overrides: OrgScoped & { limit?: number } = {},
): Promise<GstPeriodListResponse> {
  return apiFetchJson<GstPeriodListResponse>({
    path: "/api/v1/tax/gst/periods",
    query: {
      organization_id: overrides.organizationId,
      limit: overrides.limit,
    },
    ...overrides,
  });
}

export async function getGstPeriodSummary(
  period: string,
  overrides: OrgScoped = {},
): Promise<GstPeriodSummaryResponse> {
  return apiFetchJson<GstPeriodSummaryResponse>({
    path: "/api/v1/tax/gst/summary",
    query: {
      period,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function getGstReadiness(
  period: string,
  overrides: OrgScoped = {},
): Promise<GstReadinessOut> {
  return apiFetchJson<GstReadinessOut>({
    path: "/api/v1/tax/gst/readiness",
    query: {
      period,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function runGstReconciliation(
  period: string,
  gstr2bRecords: ExternalGstr2bRecord[] = [],
  overrides: OrgScoped = {},
): Promise<TaxReconciliationOut> {
  const body: GstReconciliationRunRequest = {
    period,
    gstr2b_records: gstr2bRecords,
  };
  return apiFetchJson<TaxReconciliationOut>({
    path: "/api/v1/tax/gst/reconcile",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body,
    ...overrides,
  });
}

export async function listGstDiscrepancies(
  period: string,
  onlyLatest = true,
  overrides: OrgScoped = {},
): Promise<TaxDiscrepancyOut[]> {
  return apiFetchJson<TaxDiscrepancyOut[]>({
    path: "/api/v1/tax/gst/discrepancies",
    query: {
      period,
      only_latest: onlyLatest,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function resolveGstDiscrepancy(
  discrepancyId: string,
  body: TaxDiscrepancyResolveRequest,
  overrides: OrgScoped = {},
): Promise<TaxDiscrepancyOut> {
  return apiFetchJson<TaxDiscrepancyOut>({
    path: `/api/v1/tax/gst/discrepancies/${encodeURIComponent(discrepancyId)}/resolve`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body,
    ...overrides,
  });
}

export async function prepareGstr1Return(
  body: TaxReturnPreparationRequest,
  overrides: OrgScoped = {},
): Promise<TaxReturnDraftOut> {
  return apiFetchJson<TaxReturnDraftOut>({
    path: "/api/v1/tax/gst/returns/gstr1/prepare",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body,
    ...overrides,
  });
}

export async function prepareGstr3bReturn(
  body: TaxReturnPreparationRequest,
  overrides: OrgScoped = {},
): Promise<TaxReturnDraftOut> {
  return apiFetchJson<TaxReturnDraftOut>({
    path: "/api/v1/tax/gst/returns/gstr3b/prepare",
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body,
    ...overrides,
  });
}

export async function listGstReturnDrafts(
  period?: string,
  overrides: OrgScoped = {},
): Promise<GstReturnDraftListResponse> {
  return apiFetchJson<GstReturnDraftListResponse>({
    path: "/api/v1/tax/gst/returns",
    query: {
      period,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function getGstReturnDraft(
  draftId: string,
  overrides: OrgScoped = {},
): Promise<TaxReturnDraftOut> {
  return apiFetchJson<TaxReturnDraftOut>({
    path: `/api/v1/tax/gst/returns/${encodeURIComponent(draftId)}`,
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function listGstReturnVersions(
  draftId: string,
  overrides: OrgScoped = {},
): Promise<GstReturnVersionListResponse> {
  return apiFetchJson<GstReturnVersionListResponse>({
    path: `/api/v1/tax/gst/returns/${encodeURIComponent(draftId)}/versions`,
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function validateGstReturnDraft(
  draftId: string,
  overrides: OrgScoped = {},
): Promise<TaxReturnDraftOut> {
  return apiFetchJson<TaxReturnDraftOut>({
    path: `/api/v1/tax/gst/returns/${encodeURIComponent(draftId)}/validate`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function requestGstReturnApproval(
  draftId: string,
  summary?: string,
  overrides: OrgScoped = {},
): Promise<GstRequestApprovalResponse> {
  return apiFetchJson<GstRequestApprovalResponse>({
    path: `/api/v1/tax/gst/returns/${encodeURIComponent(draftId)}/request-approval`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body: summary ? { summary } : {},
    ...overrides,
  });
}

export async function submitGstReturn(
  draftId: string,
  body: TaxSubmitReturnRequest,
  overrides: OrgScoped = {},
): Promise<GstFilingSubmitResponse> {
  return apiFetchJson<GstFilingSubmitResponse>({
    path: `/api/v1/tax/gst/returns/${encodeURIComponent(draftId)}/submit`,
    method: "POST",
    query: { organization_id: overrides.organizationId },
    body,
    ...overrides,
  });
}

export async function pollGstFilingStatus(
  attemptId: string,
  providerMode?: string,
  overrides: OrgScoped = {},
): Promise<GstFilingPollResponse> {
  return apiFetchJson<GstFilingPollResponse>({
    path: `/api/v1/tax/gst/filing-attempts/${encodeURIComponent(attemptId)}/poll`,
    method: "POST",
    query: {
      provider_mode: providerMode,
      organization_id: overrides.organizationId,
    },
    ...overrides,
  });
}

export async function listGstFilingAttempts(
  draftId: string,
  overrides: OrgScoped = {},
): Promise<TaxFilingAttemptOut[]> {
  return apiFetchJson<TaxFilingAttemptOut[]>({
    path: `/api/v1/tax/gst/returns/${encodeURIComponent(draftId)}/attempts`,
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function getGstAcknowledgement(
  draftId: string,
  overrides: OrgScoped = {},
): Promise<TaxAcknowledgementOut> {
  return apiFetchJson<TaxAcknowledgementOut>({
    path: `/api/v1/tax/gst/returns/${encodeURIComponent(draftId)}/acknowledgement`,
    query: { organization_id: overrides.organizationId },
    ...overrides,
  });
}

export async function downloadGstReturnJson(
  draftId: string,
  overrides: OrgScoped = {},
): Promise<DownloadedGstExportFile> {
  const url = buildApiEndpointUrl(
    `/api/v1/tax/gst/returns/${encodeURIComponent(draftId)}/export`,
    { organization_id: overrides.organizationId },
    overrides.baseUrlOverride,
  );
  const headers = await buildAuthHeaders(
    {
      accessToken: overrides.accessToken,
      organizationId: overrides.organizationId,
      devRole: overrides.devRole,
      includeDevRole: overrides.includeDevRole,
    },
    { Accept: "application/json" },
  );
  const fetchFn = overrides.fetchFn ?? fetch;
  const response = await fetchFn(url, {
    method: "GET",
    headers,
    signal: overrides.signal,
  });
  if (!response.ok) {
    if (response.status === 401) {
      notifyUnauthorizedResponse({
        skip: overrides.skipUnauthorizedHandler,
        hadBearerToken: headers.has("Authorization"),
      });
    }
    const errText = await response.text();
    throw parseApiErrorEnvelope(response.status, errText);
  }
  const blob = await response.blob();
  const contentType = response.headers?.get("content-type") ?? "application/json";
  const filename = extractFilenameFromDisposition(
    response.headers?.get("content-disposition") ?? null,
    `gst-return-${draftId}.json`,
  );
  return { blob, filename, mediaType: contentType };
}
