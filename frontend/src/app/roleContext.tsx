import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  getAuthMe,
  getDevMockRole,
  isMockModeEnabled,
  readPublicViteEnv,
  setDevMockRole,
} from "../lib/api";
import type { AuthMeResponse, UserRole } from "../types/api";
import {
  MOCK_CLIENT_BUSINESS,
  MOCK_CLIENT_ID,
  MOCK_CLIENT_USER_ID,
} from "../mocks/fixtures";

export interface AuthRoleContextValue {
  role: UserRole;
  user: AuthMeResponse | null;
  isLoadingUser: boolean;
  isDevOrMockMode: boolean;
  switchDevRole: (nextRole: "client" | "reviewer") => void;
}

const DEFAULT_MOCK_USER: AuthMeResponse = {
  user_id: MOCK_CLIENT_USER_ID,
  organization_id: MOCK_CLIENT_ID,
  role: "client",
  client: MOCK_CLIENT_BUSINESS,
  display_name: "Rohan Mehta (Business Owner)",
  email: "owner@aaravindustrial.in",
};

const DEFAULT_ROLE_CONTEXT: AuthRoleContextValue = {
  role: "client",
  user: DEFAULT_MOCK_USER,
  isLoadingUser: false,
  isDevOrMockMode: false,
  switchDevRole: () => {},
};

const AuthRoleContext = createContext<AuthRoleContextValue | null>(null);

function detectDevOrMockMode(): boolean {
  const isMock = isMockModeEnabled();
  const isDev = Boolean(readPublicViteEnv().DEV);
  return isMock || isDev;
}

export function AuthRoleProvider({ children }: { children: ReactNode }) {
  const isDevOrMockMode = detectDevOrMockMode();
  const [role, setRole] = useState<UserRole>(() =>
    isDevOrMockMode ? getDevMockRole() : "client",
  );
  const [user, setUser] = useState<AuthMeResponse | null>(() =>
    isMockModeEnabled() ? DEFAULT_MOCK_USER : null,
  );
  const [isLoadingUser, setIsLoadingUser] = useState(false);

  useEffect(() => {
    let cancelled = false;
    if (!isMockModeEnabled()) {
      return;
    }

    setIsLoadingUser(true);
    void getAuthMe()
      .then((me) => {
        if (cancelled) return;
        setUser(me);
        setRole(me.role);
      })
      .catch(() => {
        // Keep safe default if auth/me unavailable before Supabase login
      })
      .finally(() => {
        if (!cancelled) setIsLoadingUser(false);
      });

    return () => {
      cancelled = true;
    };
  }, [role]);

  const switchDevRole = useCallback(
    (nextRole: "client" | "reviewer") => {
      if (!isDevOrMockMode) return;
      setDevMockRole(nextRole);
      setRole(nextRole);
    },
    [isDevOrMockMode],
  );

  const value = useMemo<AuthRoleContextValue>(
    () => ({
      role,
      user,
      isLoadingUser,
      isDevOrMockMode,
      switchDevRole,
    }),
    [role, user, isLoadingUser, isDevOrMockMode, switchDevRole],
  );

  return <AuthRoleContext.Provider value={value}>{children}</AuthRoleContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuthRole(): AuthRoleContextValue {
  return useContext(AuthRoleContext) ?? DEFAULT_ROLE_CONTEXT;
}
