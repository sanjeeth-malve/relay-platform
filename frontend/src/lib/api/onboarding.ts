import type {
  OnboardingLogoUploadOut,
  OnboardingRecoveryResponse,
  OnboardingRegistrationOut,
  OnboardingStatusOut,
  OnboardingSubmitResponse,
  RegistrationDraftUpsertRequest,
  RegistrationSubmitRequest,
} from "../../types/api";
import { apiFetchJson, apiUploadMultipart } from "./client";
import type { ApiCallOverrides } from "./endpoints";

export async function getOnboardingStatus(
  overrides: ApiCallOverrides = {},
): Promise<OnboardingStatusOut> {
  return apiFetchJson<OnboardingStatusOut>({
    path: "/api/v1/onboarding/status",
    method: "GET",
    accessToken: overrides.accessToken,
    organizationId: null,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler ?? true,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    fetchFn: overrides.fetchFn,
  });
}

export async function getOnboardingRegistration(
  overrides: ApiCallOverrides = {},
): Promise<OnboardingRegistrationOut> {
  return apiFetchJson<OnboardingRegistrationOut>({
    path: "/api/v1/onboarding/registration",
    method: "GET",
    accessToken: overrides.accessToken,
    organizationId: null,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    fetchFn: overrides.fetchFn,
  });
}

export async function saveOnboardingDraft(
  payload: RegistrationDraftUpsertRequest,
  overrides: ApiCallOverrides = {},
): Promise<OnboardingRegistrationOut> {
  return apiFetchJson<OnboardingRegistrationOut>({
    path: "/api/v1/onboarding/draft",
    method: "PUT",
    body: payload,
    accessToken: overrides.accessToken,
    organizationId: null,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    fetchFn: overrides.fetchFn,
  });
}

export async function submitOnboardingRegistration(
  payload: RegistrationSubmitRequest,
  overrides: ApiCallOverrides = {},
): Promise<OnboardingSubmitResponse> {
  return apiFetchJson<OnboardingSubmitResponse>({
    path: "/api/v1/onboarding/submit",
    method: "POST",
    body: payload,
    accessToken: overrides.accessToken,
    organizationId: null,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    fetchFn: overrides.fetchFn,
  });
}

export async function recoverOnboarding(
  overrides: ApiCallOverrides = {},
): Promise<OnboardingRecoveryResponse> {
  return apiFetchJson<OnboardingRecoveryResponse>({
    path: "/api/v1/onboarding/recover",
    method: "POST",
    accessToken: overrides.accessToken,
    organizationId: null,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    fetchFn: overrides.fetchFn,
  });
}

export async function uploadOnboardingLogo({
  file,
  onProgress,
  ...overrides
}: ApiCallOverrides & {
  file: File;
  onProgress?: (percent: number) => void;
}): Promise<OnboardingLogoUploadOut> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  return apiUploadMultipart<OnboardingLogoUploadOut>({
    path: "/api/v1/onboarding/logo",
    formData,
    accessToken: overrides.accessToken,
    organizationId: null,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    onProgress,
  });
}
