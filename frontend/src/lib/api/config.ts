import type { UserRole } from "../../types/api";

export interface PublicRelayViteEnv {
  VITE_API_BASE_URL?: string;
  VITE_USE_MOCKS?: string;
  DEV?: boolean;
}

type TokenProvider = () => string | null | Promise<string | null>;

let authTokenProvider: TokenProvider = () => null;
let devMockRole: UserRole = "client";

export function readPublicViteEnv(): PublicRelayViteEnv {
  const globalEnv = (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: PublicRelayViteEnv;
    }
  ).__RELAY_VITE_ENV__;

  return {
    VITE_API_BASE_URL: globalEnv?.VITE_API_BASE_URL,
    VITE_USE_MOCKS: globalEnv?.VITE_USE_MOCKS,
    DEV: globalEnv?.DEV,
  };
}

export function getApiBaseUrl(baseUrlOverride?: string): string | null {
  const raw =
    typeof baseUrlOverride === "string"
      ? baseUrlOverride
      : readPublicViteEnv().VITE_API_BASE_URL;
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim().replace(/\/+$/, "");
  return trimmed.length > 0 ? trimmed : null;
}

export function isMockModeEnabled(useMocksOverride?: boolean): boolean {
  if (typeof useMocksOverride === "boolean") {
    return useMocksOverride;
  }
  const raw = readPublicViteEnv().VITE_USE_MOCKS;
  return typeof raw === "string" && raw.trim().toLowerCase() === "true";
}

/**
 * Placeholder hook point for Supabase Auth / AUTH_MODE=dev Bearer token injection.
 * Never store tokens in URLs or expose private keys here.
 */
export function registerAuthTokenProvider(provider: TokenProvider): void {
  authTokenProvider = provider;
}

export async function resolveBearerToken(
  explicitToken?: string | null,
): Promise<string | null> {
  if (explicitToken && explicitToken.trim().length > 0) {
    return explicitToken.trim();
  }
  const provided = await authTokenProvider();
  return provided && provided.trim().length > 0 ? provided.trim() : null;
}

export function getDevMockRole(): UserRole {
  return devMockRole;
}

export function setDevMockRole(role: UserRole): void {
  devMockRole = role;
}
