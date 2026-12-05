import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useAuthRole } from "../app/roleContext";
import { useOptionalMotionPreference } from "../context/MotionPreferenceContext";
import { useWorkspaceShell } from "../context/WorkspaceShellContext";
import {
  deleteMyAvatar,
  getMyProfile,
  isDevAuthModeEnabled,
  isMockModeEnabled,
  updateMyProfile,
  uploadMyAvatar,
} from "../lib/api";
import type {
  AvatarUploadOut,
  ProfileUpdateRequest,
  UserPreferences,
  UserProfileOut,
} from "../types/api";
import type { AccountingPeriodId } from "../types/shell";

export const DEFAULT_USER_PREFERENCES: UserPreferences = {
  default_period: null,
  default_document_kind: "invoice",
  default_report_export_format: "pdf",
  default_gst_return_view: "gstr1",
  notify_approval_required: true,
  notify_gst_filing_updates: true,
  auto_scroll_sse_logs: true,
  compact_data_density: false,
  reduce_ui_motion: false,
};

const VALID_SHELL_PERIODS = new Set<string>(["2026-11", "2026-10", "2026-09", "2026-08"]);

export function buildUserProfileQueryKey(params: {
  userId?: string | null;
  role: string;
  organizationId?: string | null;
  authStatus: string;
}): readonly unknown[] {
  return [
    "profile",
    "me",
    params.userId ?? "anon",
    params.role,
    params.organizationId ?? "none",
    params.authStatus,
  ];
}

export function useUserProfile() {
  const queryClient = useQueryClient();
  const {
    hasAuthProvider,
    role,
    user,
    authStatus,
    selectedOrganizationId,
    refreshAuthMe,
  } = useAuthRole();
  const isMock = isMockModeEnabled();
  const isDevAuth = isDevAuthModeEnabled();

  const shouldFetchProfile = isMock
    ? !hasAuthProvider || authStatus === "mock"
    : hasAuthProvider && (authStatus === "authenticated" || (isDevAuth && user !== null));

  const queryKey = buildUserProfileQueryKey({
    userId: user?.user_id,
    role,
    organizationId: selectedOrganizationId ?? user?.organization_id,
    authStatus,
  });

  const profileQuery = useQuery<UserProfileOut>({
    queryKey,
    queryFn: async () => {
      const data = await getMyProfile();
      if (
        !data ||
        typeof data.user_id !== "string" ||
        !data.preferences ||
        typeof data.preferences !== "object"
      ) {
        throw new Error("Profile response from backend was incomplete.");
      }
      return data;
    },
    enabled: shouldFetchProfile,
    staleTime: 60_000,
    retry: false,
  });

  const updateMutation = useMutation<UserProfileOut, unknown, ProfileUpdateRequest>({
    mutationFn: (payload) => updateMyProfile(payload),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKey, updated);
      void queryClient.invalidateQueries({ queryKey: ["profile", "me"] });
      void refreshAuthMe();
    },
  });

  const uploadAvatarMutation = useMutation<
    AvatarUploadOut,
    unknown,
    { file: File; onProgress?: (percent: number) => void }
  >({
    mutationFn: ({ file, onProgress }) => uploadMyAvatar({ file, onProgress }),
    onSuccess: (avatarOut) => {
      queryClient.setQueryData<UserProfileOut | undefined>(queryKey, (prev) =>
        prev
          ? {
              ...prev,
              avatar_url: avatarOut.avatar_url,
              has_avatar: true,
              updated_at: avatarOut.updated_at,
            }
          : prev,
      );
      void queryClient.invalidateQueries({ queryKey: ["profile", "me"] });
    },
  });

  const deleteAvatarMutation = useMutation<void, unknown, void>({
    mutationFn: () => deleteMyAvatar(),
    onSuccess: () => {
      queryClient.setQueryData<UserProfileOut | undefined>(queryKey, (prev) =>
        prev
          ? {
              ...prev,
              avatar_url: null,
              has_avatar: false,
            }
          : prev,
      );
      void queryClient.invalidateQueries({ queryKey: ["profile", "me"] });
    },
  });

  const preferences: UserPreferences =
    profileQuery.data?.preferences ?? DEFAULT_USER_PREFERENCES;

  return {
    profile: profileQuery.data ?? null,
    preferences,
    profileQuery,
    queryKey,
    shouldFetchProfile,
    isLoading: shouldFetchProfile && profileQuery.isLoading,
    isFetching: profileQuery.isFetching,
    isError: shouldFetchProfile && profileQuery.isError,
    error: profileQuery.error,
    refetch: profileQuery.refetch,
    updateProfile: updateMutation.mutateAsync,
    isUpdating: updateMutation.isPending,
    uploadAvatar: uploadAvatarMutation.mutateAsync,
    isUploadingAvatar: uploadAvatarMutation.isPending,
    removeAvatar: deleteAvatarMutation.mutateAsync,
    isRemovingAvatar: deleteAvatarMutation.isPending,
  };
}

/**
 * Keeps runtime shell preferences (`reduce_ui_motion`, `compact_data_density`,
 * and shell `default_period`) synchronized with the user's persisted profile.
 */
export function UserPreferencesSync() {
  const { profile } = useUserProfile();
  const motion = useOptionalMotionPreference();
  const { setSelectedPeriod } = useWorkspaceShell();
  const setAppReducedMotion = motion?.setAppReducedMotion;

  useEffect(() => {
    const prefs = profile?.preferences;
    if (!prefs) return;
    if (setAppReducedMotion) {
      setAppReducedMotion(Boolean(prefs.reduce_ui_motion));
    }
    if (typeof document !== "undefined") {
      if (prefs.compact_data_density) {
        document.documentElement.setAttribute("data-density", "compact");
      } else {
        document.documentElement.removeAttribute("data-density");
      }
    }
    const preferredPeriod = prefs.default_period;
    if (preferredPeriod && VALID_SHELL_PERIODS.has(preferredPeriod)) {
      setSelectedPeriod(preferredPeriod as AccountingPeriodId);
    }
  }, [profile, setAppReducedMotion, setSelectedPeriod]);

  return null;
}
