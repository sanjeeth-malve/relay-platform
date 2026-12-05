import {
  mockDeleteAvatar,
  mockGetProfile,
  mockUpdateProfile,
  mockUploadAvatar,
} from "../../mocks/mockAdapter";
import type {
  AvatarUploadOut,
  ProfileUpdateRequest,
  UserProfileOut,
} from "../../types/api";
import { apiFetchJson, apiUploadMultipart } from "./client";
import { isMockModeEnabled } from "./config";
import type { ApiCallOverrides } from "./endpoints";

export async function getMyProfile(
  overrides: ApiCallOverrides = {},
): Promise<UserProfileOut> {
  if (isMockModeEnabled()) {
    return mockGetProfile();
  }
  return apiFetchJson<UserProfileOut>({
    path: "/api/v1/profile",
    method: "GET",
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    fetchFn: overrides.fetchFn,
  });
}

export async function updateMyProfile(
  payload: ProfileUpdateRequest,
  overrides: ApiCallOverrides = {},
): Promise<UserProfileOut> {
  if (isMockModeEnabled()) {
    return mockUpdateProfile(payload);
  }
  return apiFetchJson<UserProfileOut>({
    path: "/api/v1/profile",
    method: "PATCH",
    body: payload,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    fetchFn: overrides.fetchFn,
  });
}

export async function uploadMyAvatar({
  file,
  onProgress,
  ...overrides
}: ApiCallOverrides & {
  file: File;
  onProgress?: (percent: number) => void;
}): Promise<AvatarUploadOut> {
  if (isMockModeEnabled()) {
    return mockUploadAvatar(file);
  }
  const formData = new FormData();
  formData.append("file", file, file.name);
  return apiUploadMultipart<AvatarUploadOut>({
    path: "/api/v1/profile/avatar",
    formData,
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    onProgress,
  });
}

export async function deleteMyAvatar(overrides: ApiCallOverrides = {}): Promise<void> {
  if (isMockModeEnabled()) {
    return mockDeleteAvatar();
  }
  await apiFetchJson<null>({
    path: "/api/v1/profile/avatar",
    method: "DELETE",
    accessToken: overrides.accessToken,
    organizationId: overrides.organizationId,
    skipUnauthorizedHandler: overrides.skipUnauthorizedHandler,
    devRole: overrides.devRole,
    includeDevRole: overrides.includeDevRole,
    baseUrlOverride: overrides.baseUrlOverride,
    signal: overrides.signal,
    timeoutMs: overrides.timeoutMs,
    fetchFn: overrides.fetchFn,
  });
}
