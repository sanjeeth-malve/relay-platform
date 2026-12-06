import type { Session } from "@supabase/supabase-js";
import { QueryClientContext } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ConfirmDialog } from "../components/ui/ConfirmDialog";
import {
  ApiError,
  getAuthMe,
  getDevRole,
  getOnboardingStatus,
  isBackendApiConfigured,
  isDevAuthModeEnabled,
  isMockModeEnabled,
  registerAuthTokenProvider,
  registerOrganizationIdProvider,
  registerUnauthorizedHandler,
  setDevRole,
} from "../lib/api";
import {
  MOCK_CLIENT_BUSINESS,
  MOCK_CLIENT_ID,
  MOCK_CLIENT_USER_ID,
} from "../mocks/fixtures";
import {
  getSupabaseClient,
  isOAuthCallbackExchangeInFlight,
  isOAuthCallbackUrl,
  isSupabaseAuthConfigured,
  signOutSupabaseSession,
  subscribeToSupabaseAuthChanges,
} from "../services/supabaseAuth";
import type {
  AuthMeResponse,
  ClientBusiness,
  OnboardingStatusOut,
  OrganizationMembership,
  ReviewerPermission,
  UserRole,
  WorkspaceType,
} from "../types/api";
import { setVerifiedSessionState } from "../utils/authSession";

export type AuthStatus =
  | "idle"
  | "initializing"
  | "mock"
  | "authenticated"
  | "email_verification_required"
  | "onboarding_required"
  | "unauthenticated"
  | "missing_profile"
  | "inactive_account"
  | "no_organization_access"
  | "prod_auth_unavailable"
  | "error";

export interface AuthSessionMetadata {
  provider: string | null;
  emailVerified: boolean | null;
  expiresAt: string | null;
  lastSignInAt: string | null;
}

export interface AuthRoleContextValue {
  hasAuthProvider: boolean;
  role: UserRole;
  user: AuthMeResponse | null;
  authStatus: AuthStatus;
  authError: string | null;
  onboardingStatus: OnboardingStatusOut | null;
  onboardingWelcomeMessage: string | null;
  isLoadingUser: boolean;
  isDevOrMockMode: boolean;
  isSupabaseConfigured: boolean;
  sessionEmail: string | null;
  sessionMetadata: AuthSessionMetadata | null;
  sessionEpoch: number;
  selectedOrganizationId: string | null;
  selectedOrganization: ClientBusiness | null;
  authorizedOrganizations: readonly ClientBusiness[];
  reviewerOrganizations: readonly ClientBusiness[];
  requiresOrganizationSelection: boolean;
  activeWorkspace: WorkspaceType;
  availableWorkspaces: readonly WorkspaceType[];
  activeMembership: OrganizationMembership | null;
  reviewerPermissions: readonly ReviewerPermission[];
  hasReviewerPermission: (permission: ReviewerPermission) => boolean;
  isOwner: boolean;
  switchDevRole: (nextRole: UserRole) => void;
  selectOrganization: (orgId: string) => void;
  switchWorkspace: (workspace: WorkspaceType) => boolean;
  refreshAuthMe: (sessionOverride?: Session | null) => Promise<AuthStatus | void>;
  refreshOnboardingStatus: () => Promise<OnboardingStatusOut | null>;
  completeOnboardingSession: (welcomeMessage?: string) => Promise<void>;
  applyUpdatedClientProfile: (updatedClient: ClientBusiness) => void;
  dismissOnboardingWelcome: () => void;
  requestLogout: () => void;
  logout: () => Promise<void>;
}

const ORG_SELECTION_STORAGE_PREFIX = "relay_selected_org:";
const WORKSPACE_STORAGE_PREFIX = "relay_selected_workspace:";

const DEFAULT_MOCK_USER: AuthMeResponse = {
  user_id: MOCK_CLIENT_USER_ID,
  organization_id: MOCK_CLIENT_ID,
  role: "client",
  is_active: true,
  email_verified: true,
  is_owner: true,
  profile_completed: true,
  client: MOCK_CLIENT_BUSINESS,
  authorized_organizations: [MOCK_CLIENT_BUSINESS],
  available_workspaces: ["my_business"],
  display_name: "Rohan Mehta (Business Owner)",
  email: "owner@aaravindustrial.in",
};

const DEFAULT_ROLE_CONTEXT: AuthRoleContextValue = {
  hasAuthProvider: false,
  role: "client",
  user: null,
  authStatus: "idle",
  authError: null,
  onboardingStatus: null,
  onboardingWelcomeMessage: null,
  isLoadingUser: false,
  isDevOrMockMode: false,
  isSupabaseConfigured: false,
  sessionEmail: null,
  sessionMetadata: null,
  sessionEpoch: 0,
  selectedOrganizationId: null,
  selectedOrganization: null,
  authorizedOrganizations: [],
  reviewerOrganizations: [],
  requiresOrganizationSelection: false,
  activeWorkspace: "my_business",
  availableWorkspaces: [],
  activeMembership: null,
  reviewerPermissions: [],
  hasReviewerPermission: () => false,
  isOwner: false,
  switchDevRole: () => {},
  selectOrganization: () => {},
  switchWorkspace: () => false,
  refreshAuthMe: async () => {},
  refreshOnboardingStatus: async () => null,
  completeOnboardingSession: async () => {},
  applyUpdatedClientProfile: () => {},
  dismissOnboardingWelcome: () => {},
  requestLogout: () => {},
  logout: async () => {},
};

const AuthRoleContext = createContext<AuthRoleContextValue | null>(null);

function orgStorageKey(userId: string): string {
  return `${ORG_SELECTION_STORAGE_PREFIX}${userId}`;
}

function readPersistedOrgSelection(userId: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(orgStorageKey(userId));
    return raw && raw.trim().length > 0 ? raw.trim() : null;
  } catch {
    return null;
  }
}

function writePersistedOrgSelection(userId: string, orgId: string): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(orgStorageKey(userId), orgId);
  } catch {
    // Ignore storage write errors in restricted browsing contexts.
  }
}

function workspaceStorageKey(userId: string): string {
  return `${WORKSPACE_STORAGE_PREFIX}${userId}`;
}

function readPersistedWorkspace(userId: string): WorkspaceType | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(workspaceStorageKey(userId));
    return raw === "my_business" || raw === "review_work" ? raw : null;
  } catch {
    return null;
  }
}

function writePersistedWorkspace(userId: string, workspace: WorkspaceType): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(workspaceStorageKey(userId), workspace);
  } catch {
    // Ignore storage write errors in restricted browsing contexts.
  }
}

function clearPersistedOrgSelection(userId?: string | null): void {
  if (typeof window === "undefined") return;
  try {
    if (userId) {
      window.sessionStorage.removeItem(orgStorageKey(userId));
      window.sessionStorage.removeItem(workspaceStorageKey(userId));
      return;
    }
    const keysToRemove: string[] = [];
    for (let i = 0; i < window.sessionStorage.length; i += 1) {
      const k = window.sessionStorage.key(i);
      if (
        k &&
        (k.startsWith(ORG_SELECTION_STORAGE_PREFIX) ||
          k.startsWith(WORKSPACE_STORAGE_PREFIX))
      ) {
        keysToRemove.push(k);
      }
    }
    for (const key of keysToRemove) {
      window.sessionStorage.removeItem(key);
    }
  } catch {
    // Ignore storage cleanup errors cleanly.
  }
}

function deriveAvailableWorkspaces(me: AuthMeResponse): readonly WorkspaceType[] {
  if (Array.isArray(me.available_workspaces) && me.available_workspaces.length > 0) {
    return me.available_workspaces;
  }
  if (me.role === "client") {
    return ["my_business"];
  }
  if (me.role === "reviewer") {
    return ["review_work"];
  }
  return [];
}

function deriveClientOrganizationId(
  me: AuthMeResponse,
  orgList: readonly ClientBusiness[],
): string | null {
  const clientMembership = me.memberships?.find(
    (m) => m.role === "client" && m.status === "active",
  );
  if (clientMembership) {
    return clientMembership.organization_id;
  }
  return me.organization_id ?? orgList[0]?.id ?? null;
}

function deriveReviewerOrganizations(
  me: AuthMeResponse,
  orgList: readonly ClientBusiness[],
): readonly ClientBusiness[] {
  if (me.memberships && me.memberships.length > 0) {
    const reviewerOrgIds = new Set(
      me.memberships
        .filter((m) => m.role === "reviewer" && m.status === "active")
        .map((m) => m.organization_id),
    );
    return orgList.filter((org) => reviewerOrgIds.has(org.id));
  }
  return orgList;
}

function isValidAuthMeResponse(value: unknown): value is AuthMeResponse {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Partial<AuthMeResponse>;
  if (typeof candidate.user_id !== "string" || candidate.user_id.trim().length === 0) {
    return false;
  }
  if (
    candidate.role !== "client" &&
    candidate.role !== "reviewer" &&
    candidate.role !== "admin"
  ) {
    return false;
  }
  if (
    candidate.authorized_organizations !== undefined &&
    !Array.isArray(candidate.authorized_organizations)
  ) {
    return false;
  }
  return true;
}

function resolveAuthorizedOrgsList(me: AuthMeResponse): ClientBusiness[] {
  if (
    Array.isArray(me.authorized_organizations) &&
    me.authorized_organizations.length > 0
  ) {
    return me.authorized_organizations;
  }
  if (me.client) {
    return [me.client];
  }
  return [];
}

function classifyBackendAuthFailure(err: unknown): {
  status: AuthStatus;
  message: string;
} {
  if (err instanceof ApiError) {
    const lower = err.message.toLowerCase();
    if (err.status === 501 || err.status === 503) {
      return {
        status: "prod_auth_unavailable",
        message:
          err.message || "Backend authentication service is temporarily unavailable.",
      };
    }
    if (err.status === 403) {
      if (lower.includes("inactive")) {
        return {
          status: "inactive_account",
          message: err.message,
        };
      }
      if (lower.includes("not provisioned") || lower.includes("profile")) {
        return {
          status: "missing_profile",
          message: err.message,
        };
      }
      return {
        status: "missing_profile",
        message:
          err.message || "Your RELAY account does not have active workspace access.",
      };
    }
    if (err.status === 401) {
      if (lower.includes("inactive")) {
        return {
          status: "inactive_account",
          message: err.message,
        };
      }
      if (lower.includes("not provisioned") || lower.includes("no relay profile")) {
        return {
          status: "missing_profile",
          message: err.message,
        };
      }
      return {
        status: "unauthenticated",
        message: err.message || "Your session has expired. Please sign in again.",
      };
    }
    return {
      status: "error",
      message: err.message || "Unable to verify RELAY workspace permissions.",
    };
  }
  return {
    status: "error",
    message:
      err instanceof Error ? err.message : "Unable to reach the RELAY backend API.",
  };
}

export function AuthRoleProvider({ children }: { children: ReactNode }) {
  const queryClient = useContext(QueryClientContext) ?? null;
  const isMock = isMockModeEnabled();
  const isDevAuth = isDevAuthModeEnabled();
  const supabaseConfigured = isSupabaseAuthConfigured();
  const isDevOrMockMode = isMock || (!supabaseConfigured && isDevAuth);
  const apiConfigured = isBackendApiConfigured();

  const [role, setRole] = useState<UserRole>(() =>
    isDevOrMockMode ? getDevRole() : "client",
  );
  const [user, setUser] = useState<AuthMeResponse | null>(() =>
    isMock ? DEFAULT_MOCK_USER : null,
  );
  const [authStatus, setAuthStatus] = useState<AuthStatus>(() => {
    if (isMock) return "mock";
    if (supabaseConfigured) return "initializing";
    return "idle";
  });
  const [authError, setAuthError] = useState<string | null>(null);
  const [onboardingStatus, setOnboardingStatus] = useState<OnboardingStatusOut | null>(
    null,
  );
  const [onboardingWelcomeMessage, setOnboardingWelcomeMessage] = useState<string | null>(
    null,
  );
  const [isLoadingUser, setIsLoadingUser] = useState<boolean>(
    () => !isMock && supabaseConfigured,
  );
  const [sessionEmail, setSessionEmail] = useState<string | null>(null);
  const [sessionMetadata, setSessionMetadata] = useState<AuthSessionMetadata | null>(
    null,
  );
  const [sessionEpoch, setSessionEpoch] = useState(0);
  const [selectedOrganizationId, setSelectedOrganizationId] = useState<string | null>(
    () => (isMock ? MOCK_CLIENT_ID : null),
  );
  const [authorizedOrganizations, setAuthorizedOrganizations] = useState<
    readonly ClientBusiness[]
  >(() => (isMock ? [MOCK_CLIENT_BUSINESS] : []));
  const [activeWorkspace, setActiveWorkspace] = useState<WorkspaceType>(() =>
    isDevOrMockMode && getDevRole() === "reviewer" ? "review_work" : "my_business",
  );
  const [isSignOutDialogOpen, setIsSignOutDialogOpen] = useState(false);
  const [isLoggingOut, setIsLoggingOut] = useState(false);

  const accessTokenRef = useRef<string | null>(null);
  const staffOrgHeaderRef = useRef<string | null>(null);
  const activeSupabaseUserIdRef = useRef<string | null>(null);
  const resolveSequenceRef = useRef(0);
  const handling401Ref = useRef(false);
  const logoutInFlightRef = useRef(false);
  const authStatusRef = useRef<AuthStatus>(authStatus);
  authStatusRef.current = authStatus;

  const applyResolvedAuthMe = useCallback(
    (me: AuthMeResponse, { mockMode }: { mockMode: boolean }): AuthStatus => {
      const orgList = resolveAuthorizedOrgsList(me);
      const workspaces = deriveAvailableWorkspaces(me);
      const persistedWorkspace = readPersistedWorkspace(me.user_id);
      const resolvedWorkspace: WorkspaceType =
        persistedWorkspace && workspaces.includes(persistedWorkspace)
          ? persistedWorkspace
          : me.role === "reviewer" && workspaces.includes("review_work")
            ? "review_work"
            : workspaces.includes("my_business")
              ? "my_business"
              : (workspaces[0] ?? (me.role === "client" ? "my_business" : "review_work"));

      setOnboardingStatus(null);
      setUser(me);
      setAuthorizedOrganizations(orgList);

      if (
        !mockMode &&
        (me.email_verified === false || me.account_state === "email_unverified")
      ) {
        staffOrgHeaderRef.current = null;
        setRole(me.role);
        setActiveWorkspace(resolvedWorkspace);
        setSelectedOrganizationId(null);
        setVerifiedSessionState(false);
        setAuthStatus("email_verification_required");
        setAuthError("Verify your email address before accessing RELAY workspaces.");
        return "email_verification_required";
      }

      if (me.is_active === false) {
        staffOrgHeaderRef.current = null;
        setRole(me.role);
        setActiveWorkspace(resolvedWorkspace);
        setSelectedOrganizationId(null);
        clearPersistedOrgSelection(me.user_id);
        setVerifiedSessionState(true);
        setAuthStatus("inactive_account");
        setAuthError("Your RELAY user profile is inactive. Contact your administrator.");
        return "inactive_account";
      }

      if (resolvedWorkspace === "my_business" && me.role !== "admin") {
        const boundOrg = deriveClientOrganizationId(me, orgList);
        const isDualRole = workspaces.includes("review_work");
        staffOrgHeaderRef.current = isDualRole ? boundOrg : null;
        setRole("client");
        setActiveWorkspace("my_business");
        setSelectedOrganizationId(boundOrg);
        if (!boundOrg) {
          setVerifiedSessionState(true);
          setAuthStatus("no_organization_access");
          setAuthError(
            "Your client account is not bound to an active business organization.",
          );
          return "no_organization_access";
        }
        setVerifiedSessionState(true);
        const nextStatus: AuthStatus = mockMode ? "mock" : "authenticated";
        setAuthStatus(nextStatus);
        setAuthError(null);
        return nextStatus;
      }

      const staffOrgs =
        me.role === "admin" ? orgList : deriveReviewerOrganizations(me, orgList);
      setRole(me.role === "admin" ? "admin" : "reviewer");
      setActiveWorkspace("review_work");

      if (staffOrgs.length === 0) {
        staffOrgHeaderRef.current = null;
        setSelectedOrganizationId(null);
        clearPersistedOrgSelection(me.user_id);
        setVerifiedSessionState(true);
        setAuthStatus("no_organization_access");
        setAuthError(
          me.role === "reviewer"
            ? "No active client organizations are assigned to your reviewer account yet. Accept an organization invitation or ask a client owner to invite you."
            : "No client organizations are assigned to your account yet.",
        );
        return "no_organization_access";
      }

      let nextOrgId: string | null;
      if (staffOrgs.length === 1) {
        nextOrgId = staffOrgs[0].id;
        writePersistedOrgSelection(me.user_id, nextOrgId);
      } else {
        const persisted = readPersistedOrgSelection(me.user_id);
        if (persisted && staffOrgs.some((org) => org.id === persisted)) {
          nextOrgId = persisted;
        } else {
          if (persisted) {
            window.sessionStorage.removeItem(orgStorageKey(me.user_id));
          }
          nextOrgId = null;
        }
      }

      staffOrgHeaderRef.current = nextOrgId;
      setSelectedOrganizationId(nextOrgId);
      setVerifiedSessionState(true);
      const nextStatus: AuthStatus = mockMode ? "mock" : "authenticated";
      setAuthStatus(nextStatus);
      setAuthError(null);
      return nextStatus;
    },
    [],
  );

  const clearSessionState = useCallback(
    ({
      nextStatus = "unauthenticated",
      nextError = null,
    }: {
      nextStatus?: AuthStatus;
      nextError?: string | null;
    } = {}) => {
      resolveSequenceRef.current += 1;
      const previousUserId = activeSupabaseUserIdRef.current;
      activeSupabaseUserIdRef.current = null;
      accessTokenRef.current = null;
      staffOrgHeaderRef.current = null;
      setVerifiedSessionState(false);
      clearPersistedOrgSelection(previousUserId);
      setUser(null);
      setRole("client");
      setActiveWorkspace("my_business");
      setSessionEmail(null);
      setSessionMetadata(null);
      setSelectedOrganizationId(null);
      setAuthorizedOrganizations([]);
      setOnboardingStatus(null);
      setOnboardingWelcomeMessage(null);
      setAuthStatus(nextStatus);
      setAuthError(nextError);
      setIsSignOutDialogOpen(false);
      setIsLoadingUser(false);
      setSessionEpoch((prev) => prev + 1);
      queryClient?.clear();
    },
    [queryClient],
  );

  const resolveSupabaseSession = useCallback(
    async (session: Session | null): Promise<AuthStatus> => {
      const seq = (resolveSequenceRef.current += 1);
      if (!session || !session.access_token) {
        clearSessionState({ nextStatus: "unauthenticated", nextError: null });
        return "unauthenticated";
      }

      if (!apiConfigured) {
        accessTokenRef.current = session.access_token;
        activeSupabaseUserIdRef.current = session.user?.id ?? null;
        setSessionEmail(session.user?.email ?? null);
        setVerifiedSessionState(false);
        setAuthStatus("prod_auth_unavailable");
        setAuthError("VITE_API_BASE_URL is not configured.");
        setIsLoadingUser(false);
        return "prod_auth_unavailable";
      }

      const prevUid = activeSupabaseUserIdRef.current;
      const nextUid = session.user?.id ?? null;
      if (prevUid && nextUid && prevUid !== nextUid) {
        clearPersistedOrgSelection(prevUid);
        queryClient?.clear();
        setSessionEpoch((prev) => prev + 1);
      }

      activeSupabaseUserIdRef.current = nextUid;
      accessTokenRef.current = session.access_token;
      setSessionEmail(session.user?.email ?? null);
      const rawProvider =
        typeof session.user?.app_metadata?.provider === "string"
          ? session.user.app_metadata.provider.trim().toLowerCase()
          : null;
      const emailVerified = Boolean(session.user?.email_confirmed_at);
      const expiresAt =
        typeof session.expires_at === "number" && Number.isFinite(session.expires_at)
          ? new Date(session.expires_at * 1000).toISOString()
          : null;
      const lastSignInAt =
        typeof session.user?.last_sign_in_at === "string"
          ? session.user.last_sign_in_at
          : null;
      setSessionMetadata({
        provider: rawProvider || "email",
        emailVerified,
        expiresAt,
        lastSignInAt,
      });
      setIsLoadingUser(true);
      setAuthError(null);
      if (
        authStatusRef.current === "unauthenticated" ||
        authStatusRef.current === "idle"
      ) {
        setAuthStatus("initializing");
      }

      try {
        const me = await getAuthMe({
          accessToken: session.access_token,
          organizationId: null,
          includeDevRole: false,
          devRole: null,
          skipUnauthorizedHandler: true,
        });
        if (seq !== resolveSequenceRef.current) return authStatusRef.current;
        if (!isValidAuthMeResponse(me)) {
          staffOrgHeaderRef.current = null;
          setSelectedOrganizationId(null);
          setUser(null);
          setVerifiedSessionState(false);
          setAuthStatus("error");
          setAuthError("Backend returned a malformed /api/v1/auth/me response.");
          return "error";
        }
        return applyResolvedAuthMe(me, { mockMode: false });
      } catch (err) {
        if (seq !== resolveSequenceRef.current) return authStatusRef.current;
        const mapped = classifyBackendAuthFailure(err);
        staffOrgHeaderRef.current = null;
        setSelectedOrganizationId(null);
        setAuthorizedOrganizations([]);
        setUser(null);
        if (mapped.status === "unauthenticated") {
          setVerifiedSessionState(false);
          setOnboardingStatus(null);
          accessTokenRef.current = null;
          if (!isOAuthCallbackExchangeInFlight() && !isOAuthCallbackUrl()) {
            await signOutSupabaseSession();
          }
        } else if (mapped.status === "missing_profile") {
          setVerifiedSessionState(true);
          try {
            const ob = await getOnboardingStatus({
              accessToken: session.access_token,
              organizationId: null,
              includeDevRole: false,
              devRole: null,
              skipUnauthorizedHandler: true,
            });
            if (seq !== resolveSequenceRef.current) return authStatusRef.current;
            if (ob && typeof ob === "object" && typeof ob.lifecycle_state === "string") {
              setOnboardingStatus(ob);
              if (ob.lifecycle_state === "onboarding_completed") {
                const refreshedMe = await getAuthMe({
                  accessToken: session.access_token,
                  organizationId: null,
                  includeDevRole: false,
                  devRole: null,
                  skipUnauthorizedHandler: true,
                });
                if (seq !== resolveSequenceRef.current) return authStatusRef.current;
                if (isValidAuthMeResponse(refreshedMe)) {
                  return applyResolvedAuthMe(refreshedMe, { mockMode: false });
                }
              }
              if (ob.lifecycle_state === "inactive_or_blocked") {
                if (ob.role === "reviewer") {
                  setAuthStatus("no_organization_access");
                  setAuthError(
                    ob.message ||
                      "No active reviewer organization memberships are assigned yet.",
                  );
                  return "no_organization_access";
                }
                setAuthStatus("inactive_account");
                setAuthError(ob.message || mapped.message);
                return "inactive_account";
              }
              if (ob.email_verified === false && ob.can_register === false) {
                setVerifiedSessionState(false);
                setAuthStatus("email_verification_required");
                setAuthError(
                  ob.message || "Verify your email address before continuing onboarding.",
                );
                return "email_verification_required";
              }
              if (
                ob.lifecycle_state === "authenticated_unregistered" ||
                ob.lifecycle_state === "onboarding_in_progress" ||
                ob.lifecycle_state === "onboarding_recovery_required"
              ) {
                setAuthStatus("onboarding_required");
                setAuthError(null);
                return "onboarding_required";
              }
            }
          } catch (obErr) {
            if (seq !== resolveSequenceRef.current) return authStatusRef.current;
            if (obErr instanceof ApiError && obErr.status === 401) {
              setVerifiedSessionState(false);
              setOnboardingStatus(null);
              accessTokenRef.current = null;
              if (!isOAuthCallbackExchangeInFlight() && !isOAuthCallbackUrl()) {
                await signOutSupabaseSession();
              }
              setAuthStatus("unauthenticated");
              setAuthError(
                obErr.message || "Your session has expired. Please sign in again.",
              );
              return "unauthenticated";
            }
          }
          setOnboardingStatus(null);
        } else if (mapped.status === "inactive_account") {
          setVerifiedSessionState(true);
          setOnboardingStatus(null);
        } else {
          setVerifiedSessionState(false);
          setOnboardingStatus(null);
        }
        setAuthStatus(mapped.status);
        setAuthError(mapped.message);
        return mapped.status;
      } finally {
        if (seq === resolveSequenceRef.current) {
          setIsLoadingUser(false);
        }
      }
    },
    [apiConfigured, applyResolvedAuthMe, clearSessionState, queryClient],
  );

  // Register centralized request-time Bearer + X-Organization-Id + 401 providers.
  useEffect(() => {
    registerAuthTokenProvider(() => accessTokenRef.current);
    registerOrganizationIdProvider(() => staffOrgHeaderRef.current);
    registerUnauthorizedHandler(() => {
      if (
        !supabaseConfigured ||
        handling401Ref.current ||
        isOAuthCallbackExchangeInFlight() ||
        isOAuthCallbackUrl()
      ) {
        return;
      }
      handling401Ref.current = true;
      void signOutSupabaseSession().finally(() => {
        clearSessionState({
          nextStatus: "unauthenticated",
          nextError: "Your session has expired or was revoked. Please sign in again.",
        });
        handling401Ref.current = false;
      });
    });
    return () => {
      registerAuthTokenProvider(() => null);
      registerOrganizationIdProvider(() => null);
      registerUnauthorizedHandler(null);
    };
  }, [clearSessionState, supabaseConfigured]);

  // Mode 1: Supabase Auth configured -> single session initialization + listener.
  useEffect(() => {
    if (isMock || !supabaseConfigured) {
      return;
    }

    let cancelled = false;
    const client = getSupabaseClient();
    if (!client) {
      clearSessionState({ nextStatus: "unauthenticated" });
      return;
    }

    setIsLoadingUser(true);
    setAuthStatus("initializing");

    const unsubscribe = subscribeToSupabaseAuthChanges((event, nextSession) => {
      if (cancelled) return;
      if (event === "SIGNED_OUT") {
        clearSessionState({ nextStatus: "unauthenticated" });
        return;
      }
      if (
        event === "TOKEN_REFRESHED" &&
        nextSession?.access_token &&
        nextSession.user?.id === activeSupabaseUserIdRef.current &&
        authStatusRef.current === "authenticated"
      ) {
        accessTokenRef.current = nextSession.access_token;
        return;
      }
      void resolveSupabaseSession(nextSession);
    });

    if (isOAuthCallbackUrl()) {
      // Wait for OAuthCallbackPage to finish single-flight PKCE exchange instead of
      // racing an initial getSession()/401 cleanup that could clear the verifier.
      return () => {
        cancelled = true;
        unsubscribe();
      };
    }

    void client.auth
      .getSession()
      .then(({ data, error }) => {
        if (cancelled) return;
        if (error) {
          clearSessionState({
            nextStatus: "unauthenticated",
            nextError: error.message || "Unable to restore authentication session.",
          });
          return;
        }
        void resolveSupabaseSession(data?.session ?? null);
      })
      .catch(() => {
        if (cancelled) return;
        clearSessionState({
          nextStatus: "unauthenticated",
          nextError: "Unable to restore authentication session.",
        });
      });

    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, [clearSessionState, isMock, resolveSupabaseSession, supabaseConfigured]);

  // Mode 2: Local Dev / Mock / Unconfigured fail-closed flow (when Supabase isn't configured).
  useEffect(() => {
    if (supabaseConfigured && !isMock) {
      return;
    }

    let cancelled = false;
    if (!isMock && !apiConfigured) {
      setUser(null);
      setVerifiedSessionState(false);
      setAuthStatus("unauthenticated");
      setAuthError(null);
      setIsLoadingUser(false);
      return;
    }

    setIsLoadingUser(true);
    setAuthError(null);
    void getAuthMe(
      isDevAuth ? { devRole: role, organizationId: null } : { organizationId: null },
    )
      .then((me) => {
        if (cancelled) return;
        if (!isValidAuthMeResponse(me)) {
          setUser(null);
          setAuthStatus("error");
          setAuthError("Malformed /api/v1/auth/me response.");
          return;
        }
        applyResolvedAuthMe(me, { mockMode: isMock });
      })
      .catch((err) => {
        if (cancelled) return;
        if (!isMock) {
          setUser(null);
          staffOrgHeaderRef.current = null;
          setSelectedOrganizationId(null);
          setAuthorizedOrganizations([]);
        }
        const mapped = classifyBackendAuthFailure(err);
        setAuthStatus(mapped.status);
        setAuthError(mapped.message);
      })
      .finally(() => {
        if (!cancelled) setIsLoadingUser(false);
      });

    return () => {
      cancelled = true;
    };
  }, [role, isMock, apiConfigured, isDevAuth, supabaseConfigured, applyResolvedAuthMe]);

  const switchDevRole = useCallback(
    (nextRole: UserRole) => {
      if (!isDevOrMockMode) return;
      setDevRole(nextRole);
      setRole(nextRole);
      queryClient?.clear();
      setSessionEpoch((prev) => prev + 1);
    },
    [isDevOrMockMode, queryClient],
  );

  const availableWorkspaces = useMemo<readonly WorkspaceType[]>(() => {
    if (user) {
      return deriveAvailableWorkspaces(user);
    }
    return role === "client"
      ? ["my_business"]
      : role === "reviewer"
        ? ["review_work"]
        : [];
  }, [role, user]);

  const reviewerOrganizations = useMemo<readonly ClientBusiness[]>(() => {
    if (!user) return [];
    if (user.role === "admin") return authorizedOrganizations;
    return deriveReviewerOrganizations(user, authorizedOrganizations);
  }, [authorizedOrganizations, user]);

  const selectOrganization = useCallback(
    (orgId: string) => {
      if (!user || role === "client") {
        return;
      }
      const candidates =
        user.role === "admin" ? authorizedOrganizations : reviewerOrganizations;
      const match = candidates.find((org) => org.id === orgId);
      if (!match) {
        return;
      }
      staffOrgHeaderRef.current = match.id;
      setSelectedOrganizationId(match.id);
      writePersistedOrgSelection(user.user_id, match.id);
      setSessionEpoch((prev) => prev + 1);
      void queryClient?.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "auth-me",
      });
      queryClient?.removeQueries({
        predicate: (query) => query.queryKey[0] !== "auth-me",
      });
      return true;
    },
    [authorizedOrganizations, queryClient, reviewerOrganizations, role, user],
  );

  const switchWorkspace = useCallback(
    (nextWorkspace: WorkspaceType): boolean => {
      if (!user || !availableWorkspaces.includes(nextWorkspace)) {
        return false;
      }
      if (nextWorkspace === activeWorkspace) {
        return false;
      }

      writePersistedWorkspace(user.user_id, nextWorkspace);

      if (nextWorkspace === "my_business") {
        const clientOrgId = deriveClientOrganizationId(user, authorizedOrganizations);
        staffOrgHeaderRef.current = clientOrgId;
        setActiveWorkspace("my_business");
        setRole("client");
        setSelectedOrganizationId(clientOrgId);
      } else {
        const revOrgs =
          user.role === "admin"
            ? authorizedOrganizations
            : deriveReviewerOrganizations(user, authorizedOrganizations);
        let nextOrgId: string | null = null;
        if (revOrgs.length === 1) {
          nextOrgId = revOrgs[0].id;
          writePersistedOrgSelection(user.user_id, nextOrgId);
        } else {
          const persisted = readPersistedOrgSelection(user.user_id);
          if (persisted && revOrgs.some((org) => org.id === persisted)) {
            nextOrgId = persisted;
          }
        }
        staffOrgHeaderRef.current = nextOrgId;
        setActiveWorkspace("review_work");
        setRole(user.role === "admin" ? "admin" : "reviewer");
        setSelectedOrganizationId(nextOrgId);
      }

      setSessionEpoch((prev) => prev + 1);
      void queryClient?.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "auth-me",
      });
      queryClient?.removeQueries({
        predicate: (query) => query.queryKey[0] !== "auth-me",
      });
      return true;
    },
    [activeWorkspace, authorizedOrganizations, availableWorkspaces, queryClient, user],
  );

  const refreshAuthMe = useCallback(
    async (sessionOverride?: Session | null): Promise<AuthStatus | void> => {
      if (isMock || !supabaseConfigured) {
        return;
      }
      if (sessionOverride !== undefined) {
        return resolveSupabaseSession(sessionOverride);
      }
      const client = getSupabaseClient();
      if (!client) return;
      const { data } = await client.auth.getSession();
      return resolveSupabaseSession(data?.session ?? null);
    },
    [isMock, resolveSupabaseSession, supabaseConfigured],
  );

  const refreshOnboardingStatus = useCallback(async () => {
    if (isMock || !apiConfigured || !accessTokenRef.current) {
      return null;
    }
    try {
      const ob = await getOnboardingStatus({
        accessToken: accessTokenRef.current,
        organizationId: null,
        includeDevRole: false,
        devRole: null,
        skipUnauthorizedHandler: true,
      });
      setOnboardingStatus(ob);
      return ob;
    } catch {
      return null;
    }
  }, [apiConfigured, isMock]);

  const completeOnboardingSession = useCallback(
    async (welcomeMessage?: string) => {
      queryClient?.clear();
      staffOrgHeaderRef.current = null;
      setSessionEpoch((prev) => prev + 1);
      if (welcomeMessage) {
        setOnboardingWelcomeMessage(welcomeMessage);
      }
      await refreshAuthMe();
    },
    [queryClient, refreshAuthMe],
  );

  const dismissOnboardingWelcome = useCallback(() => {
    setOnboardingWelcomeMessage(null);
  }, []);

  const applyUpdatedClientProfile = useCallback((updatedClient: ClientBusiness) => {
    setAuthorizedOrganizations((prev) =>
      prev.map((org) => (org.id === updatedClient.id ? updatedClient : org)),
    );
    setUser((prev) => {
      if (!prev) return prev;
      const updatedList = Array.isArray(prev.authorized_organizations)
        ? prev.authorized_organizations.map((org) =>
            org.id === updatedClient.id ? updatedClient : org,
          )
        : prev.authorized_organizations;
      return {
        ...prev,
        client: prev.client?.id === updatedClient.id ? updatedClient : prev.client,
        authorized_organizations: updatedList,
      };
    });
    setOnboardingStatus((prev) =>
      prev && prev.client?.id === updatedClient.id
        ? { ...prev, client: updatedClient }
        : prev,
    );
  }, []);

  const logout = useCallback(async () => {
    if (logoutInFlightRef.current) return;
    logoutInFlightRef.current = true;
    setIsLoggingOut(true);
    try {
      if (supabaseConfigured) {
        await signOutSupabaseSession();
      }
      clearSessionState({ nextStatus: "unauthenticated", nextError: null });
    } finally {
      logoutInFlightRef.current = false;
      setIsLoggingOut(false);
    }
  }, [clearSessionState, supabaseConfigured]);

  const requestLogout = useCallback(() => {
    if (logoutInFlightRef.current) return;
    setIsSignOutDialogOpen(true);
  }, []);

  const handleCancelSignOut = useCallback(() => {
    if (logoutInFlightRef.current) return;
    setIsSignOutDialogOpen(false);
  }, []);

  const handleConfirmSignOut = useCallback(() => {
    void logout();
  }, [logout]);

  const selectedOrganization = useMemo(
    () =>
      authorizedOrganizations.find((org) => org.id === selectedOrganizationId) ?? null,
    [authorizedOrganizations, selectedOrganizationId],
  );

  const activeMembership = useMemo<OrganizationMembership | null>(() => {
    if (!user) return null;
    if (user.memberships && user.memberships.length > 0 && selectedOrganizationId) {
      const targetRole = activeWorkspace === "my_business" ? "client" : "reviewer";
      const matched = user.memberships.find(
        (m) =>
          m.organization_id === selectedOrganizationId &&
          m.role === targetRole &&
          m.status === "active",
      );
      if (matched) return matched;
    }
    return user.active_membership ?? null;
  }, [activeWorkspace, selectedOrganizationId, user]);

  const isOwner = useMemo(() => {
    if (activeMembership) {
      return activeMembership.role === "client" && activeMembership.is_owner;
    }
    return Boolean(user?.is_owner && role === "client");
  }, [activeMembership, role, user?.is_owner]);

  const reviewerPermissions = useMemo<readonly ReviewerPermission[]>(() => {
    if (role !== "reviewer" && role !== "admin") {
      return [];
    }
    if (role === "admin" || isDevOrMockMode) {
      return ["review.correct", "review.revalidate", "review.approve", "accounting.post"];
    }
    // Fail closed in production when no active reviewer membership is loaded.
    if (!activeMembership) {
      return [];
    }
    if (activeMembership.role !== "reviewer" || activeMembership.status !== "active") {
      return [];
    }
    if (Array.isArray(activeMembership.permissions)) {
      const valid = new Set<ReviewerPermission>([
        "review.correct",
        "review.revalidate",
        "review.approve",
        "accounting.post",
      ]);
      return activeMembership.permissions.filter((p): p is ReviewerPermission =>
        valid.has(p),
      );
    }
    return ["review.correct", "review.revalidate", "review.approve"];
  }, [activeMembership, isDevOrMockMode, role]);

  const hasReviewerPermission = useCallback(
    (permission: ReviewerPermission) => reviewerPermissions.includes(permission),
    [reviewerPermissions],
  );

  const staffOrgCandidates =
    user?.role === "admin" ? authorizedOrganizations : reviewerOrganizations;

  const requiresOrganizationSelection = useMemo(
    () =>
      authStatus === "authenticated" &&
      (role === "reviewer" || role === "admin") &&
      staffOrgCandidates.length > 1 &&
      selectedOrganizationId === null,
    [authStatus, role, selectedOrganizationId, staffOrgCandidates.length],
  );

  const value = useMemo<AuthRoleContextValue>(
    () => ({
      hasAuthProvider: true,
      role,
      user,
      authStatus,
      authError,
      onboardingStatus,
      onboardingWelcomeMessage,
      isLoadingUser,
      isDevOrMockMode,
      isSupabaseConfigured: supabaseConfigured,
      sessionEmail,
      sessionMetadata,
      sessionEpoch,
      selectedOrganizationId,
      selectedOrganization,
      authorizedOrganizations,
      reviewerOrganizations,
      requiresOrganizationSelection,
      activeWorkspace,
      availableWorkspaces,
      activeMembership,
      reviewerPermissions,
      hasReviewerPermission,
      isOwner,
      switchDevRole,
      selectOrganization,
      switchWorkspace,
      refreshAuthMe,
      refreshOnboardingStatus,
      completeOnboardingSession,
      applyUpdatedClientProfile,
      dismissOnboardingWelcome,
      requestLogout,
      logout,
    }),
    [
      role,
      user,
      authStatus,
      authError,
      onboardingStatus,
      onboardingWelcomeMessage,
      isLoadingUser,
      isDevOrMockMode,
      supabaseConfigured,
      sessionEmail,
      sessionMetadata,
      sessionEpoch,
      selectedOrganizationId,
      selectedOrganization,
      authorizedOrganizations,
      reviewerOrganizations,
      requiresOrganizationSelection,
      activeWorkspace,
      availableWorkspaces,
      activeMembership,
      reviewerPermissions,
      hasReviewerPermission,
      isOwner,
      switchDevRole,
      selectOrganization,
      switchWorkspace,
      refreshAuthMe,
      refreshOnboardingStatus,
      completeOnboardingSession,
      applyUpdatedClientProfile,
      dismissOnboardingWelcome,
      requestLogout,
      logout,
    ],
  );

  return (
    <AuthRoleContext.Provider value={value}>
      {children}
      <ConfirmDialog
        open={isSignOutDialogOpen}
        title="Sign out of RELAY?"
        description="Are you sure you want to sign out of your account? You can sign in again anytime."
        confirmLabel="Sign out"
        pendingLabel="Signing out..."
        confirmVariant="danger"
        isPending={isLoggingOut}
        onCancel={handleCancelSignOut}
        onConfirm={handleConfirmSignOut}
      />
    </AuthRoleContext.Provider>
  );
}

export function useAuthRole(): AuthRoleContextValue {
  return useContext(AuthRoleContext) ?? DEFAULT_ROLE_CONTEXT;
}

export const useAuth = useAuthRole;
