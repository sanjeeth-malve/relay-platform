import type { UserRole } from "../../types/api";

export interface PublicRelayViteEnv {
  VITE_API_BASE_URL?: string;
  VITE_USE_MOCKS?: string;
  VITE_SUPABASE_URL?: string;
  VITE_SUPABASE_ANON_KEY?: string;
  VITE_SUPABASE_PUBLISHABLE_KEY?: string;
  DEV?: boolean;
}

type TokenProvider = () => string | null | Promise<string | null>;
type OrganizationIdProvider = () => string | null | Promise<string | null>;
type UnauthorizedHandler = () => void;

const VALID_DEV_ROLES = new Set<UserRole>(["client", "reviewer", "admin"]);

let authTokenProvider: TokenProvider = () => null;
let organizationIdProvider: OrganizationIdProvider = () => null;
let unauthorizedHandler: UnauthorizedHandler | null = null;
let devRole: UserRole = "client";

export function readPublicViteEnv(): PublicRelayViteEnv {
  const globalEnv = (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: PublicRelayViteEnv;
    }
  ).__RELAY_VITE_ENV__;

  const processEnv =
    typeof process !== "undefined" && process.env ? process.env : undefined;

  if (globalEnv) {
    return {
      VITE_API_BASE_URL: globalEnv.VITE_API_BASE_URL,
      VITE_USE_MOCKS: globalEnv.VITE_USE_MOCKS,
      VITE_SUPABASE_URL: globalEnv.VITE_SUPABASE_URL,
      VITE_SUPABASE_ANON_KEY: globalEnv.VITE_SUPABASE_ANON_KEY,
      VITE_SUPABASE_PUBLISHABLE_KEY: globalEnv.VITE_SUPABASE_PUBLISHABLE_KEY,
      DEV: globalEnv.DEV,
    };
  }

  return {
    VITE_API_BASE_URL: processEnv?.VITE_API_BASE_URL,
    VITE_USE_MOCKS: processEnv?.VITE_USE_MOCKS,
    VITE_SUPABASE_URL: processEnv?.VITE_SUPABASE_URL,
    VITE_SUPABASE_ANON_KEY: processEnv?.VITE_SUPABASE_ANON_KEY,
    VITE_SUPABASE_PUBLISHABLE_KEY: processEnv?.VITE_SUPABASE_PUBLISHABLE_KEY,
    DEV: undefined,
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

export function isBackendApiConfigured(baseUrlOverride?: string): boolean {
  return getApiBaseUrl(baseUrlOverride) !== null;
}

export function isMockModeEnabled(useMocksOverride?: boolean): boolean {
  if (typeof useMocksOverride === "boolean") {
    return useMocksOverride;
  }
  const raw = readPublicViteEnv().VITE_USE_MOCKS;
  return typeof raw === "string" && raw.trim().toLowerCase() === "true";
}

/**
 * Indicates whether local dev-auth mode (`X-Dev-Role`) should be attached to requests.
 * Only active when running Vite in development (`DEV === true`) or mock mode.
 * Never acts as a security boundary: backend `AUTH_MODE=prod` enforces fail-closed 501.
 */
export function isDevAuthModeEnabled(override?: boolean): boolean {
  if (typeof override === "boolean") {
    return override;
  }
  const env = readPublicViteEnv();
  return Boolean(env.DEV) || isMockModeEnabled();
}

/**
 * Placeholder hook point for future Supabase Auth Bearer token injection.
 * Never store tokens in URLs or expose private keys here.
 */
export function registerAuthTokenProvider(provider: TokenProvider): void {
  authTokenProvider = provider;
}

export function registerOrganizationIdProvider(provider: OrganizationIdProvider): void {
  organizationIdProvider = provider;
}

export function registerUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

export function notifyUnauthorizedResponse(options?: {
  skip?: boolean;
  hadBearerToken?: boolean;
}): void {
  if (options?.skip) return;
  if (!options?.hadBearerToken && isDevAuthModeEnabled()) return;
  unauthorizedHandler?.();
}

export async function resolveBearerToken(
  explicitToken?: string | null,
): Promise<string | null> {
  if (explicitToken === null) {
    return null;
  }
  if (explicitToken && explicitToken.trim().length > 0) {
    return explicitToken.trim();
  }
  const provided = await authTokenProvider();
  return provided && provided.trim().length > 0 ? provided.trim() : null;
}

export async function resolveOrganizationId(
  explicitOrganizationId?: string | null,
): Promise<string | null> {
  if (explicitOrganizationId === null) {
    return null;
  }
  if (explicitOrganizationId && explicitOrganizationId.trim().length > 0) {
    return explicitOrganizationId.trim();
  }
  const provided = await organizationIdProvider();
  return provided && provided.trim().length > 0 ? provided.trim() : null;
}

export function getDevRole(): UserRole {
  return devRole;
}

export function setDevRole(nextRole: UserRole): void {
  if (!VALID_DEV_ROLES.has(nextRole)) {
    throw new Error(
      `Invalid development role "${String(nextRole)}". Expected "client", "reviewer", or "admin".`,
    );
  }
  devRole = nextRole;
}

/** Backwards-compatible aliases kept for existing callers and tests */
export const getDevMockRole = getDevRole;
export const setDevMockRole = setDevRole;

export interface ResolveAuthHeadersOptions {
  accessToken?: string | null;
  organizationId?: string | null;
  devRole?: UserRole | null;
  includeDevRole?: boolean;
}

/**
 * Single centralized authentication header builder used across JSON fetch,
 * multipart XHR upload, file exports, and authenticated fetch SSE requests.
 */
export async function buildAuthHeaders(
  {
    accessToken,
    organizationId,
    devRole: explicitDevRole,
    includeDevRole,
  }: ResolveAuthHeadersOptions = {},
  initialHeaders?: HeadersInit,
): Promise<Headers> {
  const headers = new Headers(initialHeaders);
  const token = await resolveBearerToken(accessToken);

  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const orgId = await resolveOrganizationId(organizationId);
  if (orgId) {
    headers.set("X-Organization-Id", orgId);
  }

  // Send X-Dev-Role only in explicit dev-auth context (and never when caller passes `null`
  // or when testing unauthenticated production mode without dev auth enabled).
  if (explicitDevRole === null) {
    return headers;
  }

  if (explicitDevRole !== undefined) {
    headers.set("X-Dev-Role", explicitDevRole);
    return headers;
  }

  const shouldAttachDevRole = includeDevRole ?? (isDevAuthModeEnabled() && !token);
  if (shouldAttachDevRole) {
    headers.set("X-Dev-Role", getDevRole());
  }

  return headers;
}
