/**
 * Shared singleton Supabase Auth client for RELAY frontend (WP-11C).
 *
 * Security invariants:
 * - Reads ONLY public VITE_SUPABASE_URL and public anon/publishable key.
 * - Never embeds or accepts service-role / sb_secret_ keys.
 * - Relies on Supabase's built-in session persistence (`persistSession: true`,
 *   `autoRefreshToken: true`, `flowType: "pkce"`) with explicit single-flight URL
 *   callback handling in `OAuthCallbackPage` (`detectSessionInUrl: false`) so
 *   client startup never races and consumes the single-use PKCE verifier twice.
 * - Never treats Google or Supabase metadata as authoritative RELAY roles/orgs;
 *   backend `/api/v1/auth/me` remains the sole authorization authority.
 */

import {
  createClient,
  type AuthChangeEvent,
  type Session,
  type SupabaseClient,
} from "@supabase/supabase-js";
import { readPublicViteEnv } from "../lib/api/config";
import {
  registerAuthSessionBridge,
  type WorkspaceSignInResult,
} from "../utils/authSession";
import { isValidInviteFlowId } from "../utils/invitationReturn";

export interface SupabaseAuthConfig {
  configured: boolean;
  url: string | null;
  anonKey: string | null;
}

export type SupabaseAuthClientLike = Pick<SupabaseClient, "auth">;

export type PasswordSignInOutcome =
  | {
      ok: true;
      session: Session;
    }
  | {
      ok: false;
      kind: "auth_unavailable" | "invalid_credentials" | "network_error" | "error";
      message: string;
    };

export type PasswordSignUpOutcome =
  | {
      ok: true;
      session: Session;
      requiresEmailVerification: false;
    }
  | {
      ok: true;
      session: null;
      requiresEmailVerification: true;
      message: string;
    }
  | {
      ok: false;
      kind:
        | "auth_unavailable"
        | "already_registered"
        | "weak_password"
        | "network_error"
        | "error";
      message: string;
    };

export type GoogleOAuthOutcome =
  | {
      ok: true;
      url?: string;
    }
  | {
      ok: false;
      kind: "auth_unavailable" | "oauth_error" | "in_progress";
      message: string;
    };

export type OAuthCodeExchangeOutcome =
  | {
      ok: true;
      session: Session;
      alreadyExchanged: boolean;
    }
  | {
      ok: false;
      kind: "auth_unavailable" | "missing_code" | "pkce_verifier_missing" | "oauth_error";
      message: string;
    };

export interface PkceStorageDiagnostics {
  storageAvailable: boolean;
  storageKey: string | null;
  hasFlowVerifier: boolean;
  hasLegacyVerifier: boolean;
  hasAnyVerifier: boolean;
}

const OAUTH_CALLBACK_PATH = "/auth/callback";

let cachedClient: SupabaseClient | null = null;
let cachedKeyFingerprint: string | null = null;
let testClientOverride: SupabaseAuthClientLike | null = null;
let oauthInFlight = false;
const inFlightCallbackExchanges = new Map<string, Promise<OAuthCodeExchangeOutcome>>();
const completedCallbackExchanges = new Map<string, OAuthCodeExchangeOutcome>();

function isSafeHttpUrl(rawUrl: string): boolean {
  try {
    const parsed = new URL(rawUrl);
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return false;
  }
}

function isDisallowedSecretKey(rawKey: string): boolean {
  const normalized = rawKey.trim().toLowerCase();
  if (!normalized) return true;
  if (normalized.startsWith("sb_secret_")) return true;
  if (normalized.includes("service_role")) return true;
  return false;
}

export function getSupabaseAuthConfig(): SupabaseAuthConfig {
  const env = readPublicViteEnv();
  const rawUrl =
    typeof env.VITE_SUPABASE_URL === "string" ? env.VITE_SUPABASE_URL.trim() : "";
  const rawKey =
    (typeof env.VITE_SUPABASE_ANON_KEY === "string" ? env.VITE_SUPABASE_ANON_KEY : "") ||
    (typeof env.VITE_SUPABASE_PUBLISHABLE_KEY === "string"
      ? env.VITE_SUPABASE_PUBLISHABLE_KEY
      : "");
  const trimmedKey = rawKey.trim();

  if (!rawUrl || !trimmedKey) {
    return { configured: false, url: null, anonKey: null };
  }
  if (!isSafeHttpUrl(rawUrl) || isDisallowedSecretKey(trimmedKey)) {
    return { configured: false, url: null, anonKey: null };
  }

  return {
    configured: true,
    url: rawUrl.replace(/\/+$/, ""),
    anonKey: trimmedKey,
  };
}

export function isSupabaseAuthConfigured(): boolean {
  if (testClientOverride !== null) {
    return true;
  }
  return getSupabaseAuthConfig().configured;
}

export function registerSupabaseClientForTests(
  client: SupabaseAuthClientLike | null,
): void {
  testClientOverride = client;
  oauthInFlight = false;
  inFlightCallbackExchanges.clear();
  completedCallbackExchanges.clear();
}

/**
 * Resets cached singleton state between isolated automated test cases so tests
 * can exercise real `@supabase/supabase-js` client re-creation across simulated
 * full-page redirects without clearing browser storage.
 */
export function resetSupabaseClientCacheForTests(): void {
  cachedClient = null;
  cachedKeyFingerprint = null;
  testClientOverride = null;
  oauthInFlight = false;
  inFlightCallbackExchanges.clear();
  completedCallbackExchanges.clear();
}

export function deriveSupabaseStorageKey(supabaseUrl: string): string {
  try {
    const parsed = new URL(supabaseUrl);
    const projectRef = parsed.hostname.split(".")[0]?.trim() || "relay";
    return `sb-${projectRef}-auth-token`;
  } catch {
    return "sb-relay-auth-token";
  }
}

export function isBrowserLocalStorageWritable(): boolean {
  if (typeof window === "undefined" || typeof window.document === "undefined") {
    return false;
  }
  try {
    const storage = window.localStorage;
    if (!storage || typeof storage.setItem !== "function") {
      return false;
    }
    const probeKey = "__relay_pkce_storage_probe__";
    storage.setItem(probeKey, "1");
    const readBack = storage.getItem(probeKey);
    storage.removeItem(probeKey);
    return readBack === "1";
  } catch {
    return false;
  }
}

function getBrowserLocalStorage(): Storage | undefined {
  if (typeof window === "undefined") {
    return undefined;
  }
  return isBrowserLocalStorageWritable() ? window.localStorage : undefined;
}

/**
 * Reports non-sensitive boolean diagnostics on whether Supabase's PKCE verifier
 * storage key currently exists in `localStorage` without ever reading/exposing values.
 */
export function inspectPkceVerifierPresence(
  flowId?: string | null,
): PkceStorageDiagnostics {
  const config = getSupabaseAuthConfig();
  const storageKey =
    config.configured && config.url ? deriveSupabaseStorageKey(config.url) : null;
  if (!storageKey || !isBrowserLocalStorageWritable()) {
    return {
      storageAvailable: isBrowserLocalStorageWritable(),
      storageKey,
      hasFlowVerifier: false,
      hasLegacyVerifier: false,
      hasAnyVerifier: false,
    };
  }
  try {
    const cleanFlowId = flowId?.trim() ?? "";
    const hasLegacyVerifier =
      window.localStorage.getItem(`${storageKey}-code-verifier`) !== null;
    const hasFlowVerifier = cleanFlowId
      ? window.localStorage.getItem(`${storageKey}-flow-${cleanFlowId}-code-verifier`) !==
        null
      : false;
    return {
      storageAvailable: true,
      storageKey,
      hasFlowVerifier,
      hasLegacyVerifier,
      hasAnyVerifier: hasFlowVerifier || hasLegacyVerifier,
    };
  } catch {
    return {
      storageAvailable: false,
      storageKey,
      hasFlowVerifier: false,
      hasLegacyVerifier: false,
      hasAnyVerifier: false,
    };
  }
}

export function getSupabaseClient(): SupabaseAuthClientLike | null {
  if (testClientOverride !== null) {
    return testClientOverride;
  }

  const config = getSupabaseAuthConfig();
  if (!config.configured || !config.url || !config.anonKey) {
    return null;
  }

  const fingerprint = `${config.url}::${config.anonKey}`;
  if (cachedClient && cachedKeyFingerprint === fingerprint) {
    return cachedClient;
  }

  const storageKey = deriveSupabaseStorageKey(config.url);
  const browserStorage = getBrowserLocalStorage();

  cachedClient = createClient(config.url, config.anonKey, {
    auth: {
      persistSession: true,
      autoRefreshToken: true,
      // Disable automatic URL detection on startup so GoTrueClient._initialize()
      // never races with OAuthCallbackPage or deletes the PKCE verifier before
      // our explicit single-flight callback exchange executes once.
      detectSessionInUrl: false,
      flowType: "pkce",
      storageKey,
      ...(browserStorage ? { storage: browserStorage } : {}),
    },
  });
  cachedKeyFingerprint = fingerprint;
  return cachedClient;
}

export function isOAuthCallbackUrl(loc?: {
  pathname?: string;
  search?: string;
}): boolean {
  const pathname =
    loc?.pathname ?? (typeof window !== "undefined" ? window.location.pathname : "");
  if (pathname !== OAUTH_CALLBACK_PATH) {
    return false;
  }
  const search =
    loc?.search ?? (typeof window !== "undefined" ? window.location.search : "");
  const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const code = params.get("code")?.trim() ?? "";
  return code.length > 0;
}

export function isOAuthCallbackExchangeInFlight(): boolean {
  return inFlightCallbackExchanges.size > 0;
}

export function buildSafeOAuthRedirectUrl(
  originOverride?: string,
  options?: { inviteFlowId?: string | null },
): string {
  const rawOrigin =
    originOverride ??
    (typeof window !== "undefined" && window.location?.origin
      ? window.location.origin
      : "");
  const cleanOrigin = rawOrigin.trim().replace(/\/+$/, "");
  const basePath =
    !cleanOrigin || !isSafeHttpUrl(cleanOrigin)
      ? OAUTH_CALLBACK_PATH
      : `${cleanOrigin}${OAUTH_CALLBACK_PATH}`;
  const inviteFlowId = options?.inviteFlowId?.trim() ?? "";
  if (inviteFlowId && isValidInviteFlowId(inviteFlowId)) {
    return `${basePath}?invite_flow=${encodeURIComponent(inviteFlowId)}`;
  }
  return basePath;
}

export function extractOAuthCallbackError(search: string, hash: string): string | null {
  const searchParams = new URLSearchParams(
    search.startsWith("?") ? search.slice(1) : search,
  );
  const hashParams = new URLSearchParams(hash.startsWith("#") ? hash.slice(1) : hash);

  const code = searchParams.get("error") ?? hashParams.get("error");
  const description =
    searchParams.get("error_description") ?? hashParams.get("error_description");
  if (!code && !description) {
    return null;
  }

  const normalized = (code ?? description ?? "").toLowerCase();
  if (
    normalized.includes("access_denied") ||
    normalized.includes("cancel") ||
    normalized.includes("denied")
  ) {
    return "Google sign-in was cancelled. Sign in again whenever you are ready.";
  }

  if (description && description.trim().length > 0) {
    return description.trim().slice(0, 240);
  }
  return "Google sign-in could not be completed. Please try again or use email and password.";
}

function classifyPasswordAuthError(error: { message?: string; status?: number }): {
  kind: "invalid_credentials" | "network_error" | "error";
  message: string;
} {
  const msg = (error.message ?? "").trim();
  const lower = msg.toLowerCase();

  if (
    lower.includes("invalid login credentials") ||
    lower.includes("invalid_credentials") ||
    lower.includes("email not confirmed") ||
    error.status === 400
  ) {
    if (lower.includes("email not confirmed")) {
      return {
        kind: "invalid_credentials",
        message: "Verify your email address before signing in to RELAY.",
      };
    }
    return {
      kind: "invalid_credentials",
      message: "Incorrect email or password. Check your credentials and try again.",
    };
  }

  if (
    lower.includes("failed to fetch") ||
    lower.includes("network") ||
    lower.includes("fetch") ||
    error.status === 0
  ) {
    return {
      kind: "network_error",
      message:
        "Unable to reach the authentication service. Check your connection and try again.",
    };
  }

  return {
    kind: "error",
    message: msg || "Unable to complete sign-in right now. Please try again.",
  };
}

export async function signInWithSupabasePassword(
  email: string,
  password: string,
): Promise<PasswordSignInOutcome> {
  const client = getSupabaseClient();
  if (!client) {
    return {
      ok: false,
      kind: "auth_unavailable",
      message:
        "Authentication service is not connected yet. Configure VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY before signing in.",
    };
  }

  try {
    const { data, error } = await client.auth.signInWithPassword({
      email: email.trim(),
      password,
    });
    if (error) {
      return { ok: false, ...classifyPasswordAuthError(error) };
    }
    if (!data?.session?.access_token) {
      return {
        ok: false,
        kind: "error",
        message: "Sign-in succeeded without an active session token. Please try again.",
      };
    }
    return { ok: true, session: data.session };
  } catch {
    return {
      ok: false,
      kind: "network_error",
      message:
        "Unable to reach the authentication service. Check your connection and try again.",
    };
  }
}

export async function signUpWithSupabasePassword(
  email: string,
  password: string,
  fullName?: string,
  options?: { inviteFlowId?: string | null },
): Promise<PasswordSignUpOutcome> {
  const client = getSupabaseClient();
  if (!client) {
    return {
      ok: false,
      kind: "auth_unavailable",
      message:
        "Authentication service is not connected yet. Configure VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY before creating an account.",
    };
  }

  try {
    const cleanName = fullName?.trim();
    const { data, error } = await client.auth.signUp({
      email: email.trim(),
      password,
      options: {
        emailRedirectTo: buildSafeOAuthRedirectUrl(undefined, {
          inviteFlowId: options?.inviteFlowId,
        }),
        ...(cleanName ? { data: { full_name: cleanName } } : {}),
      },
    });
    if (error) {
      const msg = (error.message ?? "").trim();
      const lower = msg.toLowerCase();
      if (lower.includes("already registered") || lower.includes("already exists")) {
        return {
          ok: false,
          kind: "already_registered",
          message:
            "An account with this email already exists. Switch to Sign in to continue.",
        };
      }
      if (
        lower.includes("password") &&
        (lower.includes("weak") || lower.includes("least"))
      ) {
        return {
          ok: false,
          kind: "weak_password",
          message:
            msg || "Choose a stronger password (at least 8 characters recommended).",
        };
      }
      if (lower.includes("failed to fetch") || lower.includes("network")) {
        return {
          ok: false,
          kind: "network_error",
          message:
            "Unable to reach the authentication service. Check your connection and try again.",
        };
      }
      return {
        ok: false,
        kind: "error",
        message: msg || "Unable to create your account right now. Please try again.",
      };
    }

    if (data?.session?.access_token) {
      return {
        ok: true,
        session: data.session,
        requiresEmailVerification: false,
      };
    }

    return {
      ok: true,
      session: null,
      requiresEmailVerification: true,
      message:
        "Account created. Check your inbox for a confirmation link before signing in.",
    };
  } catch {
    return {
      ok: false,
      kind: "network_error",
      message:
        "Unable to reach the authentication service. Check your connection and try again.",
    };
  }
}

export async function signInWithSupabaseGoogle(options?: {
  redirectTo?: string;
  inviteFlowId?: string | null;
}): Promise<GoogleOAuthOutcome> {
  if (oauthInFlight) {
    return {
      ok: false,
      kind: "in_progress",
      message: "Google sign-in is already in progress.",
    };
  }

  const client = getSupabaseClient();
  if (!client) {
    return {
      ok: false,
      kind: "auth_unavailable",
      message:
        "Google sign-in requires Supabase Auth configuration (VITE_SUPABASE_URL and public key).",
    };
  }

  if (
    testClientOverride === null &&
    typeof window !== "undefined" &&
    typeof window.document !== "undefined" &&
    !isBrowserLocalStorageWritable()
  ) {
    return {
      ok: false,
      kind: "oauth_error",
      message:
        "Browser local storage is disabled or blocked. Allow site data/storage for this origin and try Continue with Google again.",
    };
  }

  oauthInFlight = true;
  try {
    const redirectTo = buildSafeOAuthRedirectUrl(options?.redirectTo, {
      inviteFlowId: options?.inviteFlowId,
    });
    const { data, error } = await client.auth.signInWithOAuth({
      provider: "google",
      options: {
        redirectTo,
      },
    });
    if (error) {
      const lower = (error.message ?? "").toLowerCase();
      return {
        ok: false,
        kind: "oauth_error",
        message: lower.includes("provider is not enabled")
          ? "Google sign-in is not enabled on the identity provider yet. Use your work email and password or contact your administrator."
          : error.message || "Google sign-in failed to start. Please try again.",
      };
    }
    return { ok: true, url: data?.url };
  } catch {
    return {
      ok: false,
      kind: "oauth_error",
      message: "Unable to connect to Google sign-in right now. Please try again.",
    };
  } finally {
    oauthInFlight = false;
  }
}

function classifyCallbackExchangeError(error: {
  name?: string;
  code?: string;
  message?: string;
}): {
  kind: "pkce_verifier_missing" | "oauth_error";
  message: string;
} {
  const name = (error.name ?? "").toLowerCase();
  const code = (error.code ?? "").toLowerCase();
  const msg = (error.message ?? "").trim();
  const lower = msg.toLowerCase();

  if (
    code === "pkce_code_verifier_not_found" ||
    name === "authpkcecodeverifiermissingerror" ||
    lower.includes("code verifier not found") ||
    (lower.includes("pkce") && lower.includes("verifier"))
  ) {
    return {
      kind: "pkce_verifier_missing",
      message:
        "Google sign-in could not verify the browser PKCE security token in storage. Start and finish sign-in in the same browser window and origin (for example http://localhost:5173, not 127.0.0.1) without clearing storage, then try Continue with Google again.",
    };
  }

  return {
    kind: "oauth_error",
    message: msg || "Google sign-in could not be completed. Please try again.",
  };
}

/**
 * Exchanges an OAuth PKCE authorization code at most once per code in this browser
 * runtime. Concurrent React StrictMode mounts await the same single-flight promise,
 * preventing duplicate code-exchange attempts from consuming or racing the verifier.
 */
export async function exchangeOAuthCodeOnce(
  rawCode: string,
): Promise<OAuthCodeExchangeOutcome> {
  const code = rawCode.trim();
  if (!code) {
    return {
      ok: false,
      kind: "missing_code",
      message:
        "Google sign-in returned without an authorization code. Please sign in again.",
    };
  }

  const client = getSupabaseClient();
  if (!client) {
    return {
      ok: false,
      kind: "auth_unavailable",
      message: "Supabase authentication is not configured in this environment.",
    };
  }

  const completed = completedCallbackExchanges.get(code);
  if (completed) {
    return completed.ok ? { ...completed, alreadyExchanged: true } : completed;
  }

  const inFlight = inFlightCallbackExchanges.get(code);
  if (inFlight) {
    return inFlight;
  }

  const exchangePromise: Promise<OAuthCodeExchangeOutcome> = (async () => {
    try {
      if (typeof client.auth.exchangeCodeForSession === "function") {
        const { data, error } = await client.auth.exchangeCodeForSession(code);
        if (error) {
          const classified = classifyCallbackExchangeError(error);
          const failureOutcome: OAuthCodeExchangeOutcome = {
            ok: false,
            kind: classified.kind,
            message: classified.message,
          };
          completedCallbackExchanges.set(code, failureOutcome);
          return failureOutcome;
        }
        if (data?.session) {
          const successOutcome: OAuthCodeExchangeOutcome = {
            ok: true,
            session: data.session,
            alreadyExchanged: false,
          };
          completedCallbackExchanges.set(code, {
            ...successOutcome,
            alreadyExchanged: true,
          });
          return successOutcome;
        }
      }

      const { data: fallbackData, error: fallbackError } = await client.auth.getSession();
      if (fallbackError) {
        const failureOutcome: OAuthCodeExchangeOutcome = {
          ok: false,
          kind: "oauth_error",
          message:
            fallbackError.message || "Unable to restore session after Google sign-in.",
        };
        completedCallbackExchanges.set(code, failureOutcome);
        return failureOutcome;
      }
      if (fallbackData?.session) {
        const successOutcome: OAuthCodeExchangeOutcome = {
          ok: true,
          session: fallbackData.session,
          alreadyExchanged: false,
        };
        completedCallbackExchanges.set(code, {
          ...successOutcome,
          alreadyExchanged: true,
        });
        return successOutcome;
      }

      const missingSessionOutcome: OAuthCodeExchangeOutcome = {
        ok: false,
        kind: "oauth_error",
        message:
          "Google sign-in returned without an active session. Please try signing in again.",
      };
      completedCallbackExchanges.set(code, missingSessionOutcome);
      return missingSessionOutcome;
    } catch (err) {
      const classified =
        err && typeof err === "object"
          ? classifyCallbackExchangeError(
              err as { name?: string; code?: string; message?: string },
            )
          : {
              kind: "oauth_error" as const,
              message: "Unable to finalize Google sign-in. Please try again.",
            };
      const failureOutcome: OAuthCodeExchangeOutcome = {
        ok: false,
        kind: classified.kind,
        message: classified.message,
      };
      completedCallbackExchanges.set(code, failureOutcome);
      return failureOutcome;
    } finally {
      inFlightCallbackExchanges.delete(code);
    }
  })();

  inFlightCallbackExchanges.set(code, exchangePromise);
  return exchangePromise;
}

export async function signOutSupabaseSession(): Promise<void> {
  inFlightCallbackExchanges.clear();
  completedCallbackExchanges.clear();
  const client = getSupabaseClient();
  if (!client) return;
  try {
    await client.auth.signOut({ scope: "local" });
  } catch {
    // Best-effort local signOut so client state still clears cleanly.
  }
}

export function subscribeToSupabaseAuthChanges(
  handler: (event: AuthChangeEvent, session: Session | null) => void,
): () => void {
  const client = getSupabaseClient();
  if (!client) {
    return () => {};
  }
  const { data } = client.auth.onAuthStateChange((event, session) => {
    handler(event, session);
  });
  return () => {
    data?.subscription?.unsubscribe();
  };
}

registerAuthSessionBridge({
  isConfigured: isSupabaseAuthConfigured,
  signInWithPassword: async (email, password): Promise<WorkspaceSignInResult> => {
    const outcome = await signInWithSupabasePassword(email, password);
    if (outcome.ok) {
      return { status: "authenticated" };
    }
    if (outcome.kind === "auth_unavailable") {
      return { status: "auth_unavailable", message: outcome.message };
    }
    return { status: "error", message: outcome.message };
  },
  signUpWithPassword: async (
    email,
    password,
    fullName,
    options,
  ): Promise<WorkspaceSignInResult> => {
    const outcome = await signUpWithSupabasePassword(email, password, fullName, options);
    if (outcome.ok) {
      if (outcome.requiresEmailVerification) {
        return { status: "verification_required", message: outcome.message };
      }
      return { status: "authenticated" };
    }
    if (outcome.kind === "auth_unavailable") {
      return { status: "auth_unavailable", message: outcome.message };
    }
    return { status: "error", message: outcome.message };
  },
  resendVerificationEmail: async (
    email,
    options,
  ): Promise<{ ok: boolean; message: string }> => {
    const client = getSupabaseClient();
    if (!client) {
      return { ok: false, message: "Authentication service is unavailable." };
    }
    try {
      const { error } = await client.auth.resend({
        type: "signup",
        email: email.trim(),
        options: {
          emailRedirectTo: buildSafeOAuthRedirectUrl(undefined, {
            inviteFlowId: options?.inviteFlowId,
          }),
        },
      });
      if (error) {
        return {
          ok: false,
          message:
            error.message || "Unable to resend verification email. Please wait a moment.",
        };
      }
      return {
        ok: true,
        message: "Verification email sent. Check your inbox and spam folder.",
      };
    } catch {
      return {
        ok: false,
        message: "Unable to reach the authentication service right now.",
      };
    }
  },
  requestPasswordReset: async (email): Promise<{ ok: boolean; message: string }> => {
    const client = getSupabaseClient();
    if (!client) {
      return { ok: false, message: "Authentication service is unavailable." };
    }
    try {
      await client.auth.resetPasswordForEmail(email.trim(), {
        redirectTo: buildSafeOAuthRedirectUrl(),
      });
    } catch {
      // Anti-enumeration: return neutral confirmation regardless of account existence.
    }
    return {
      ok: true,
      message:
        "If an account exists for that email address, a password reset link has been sent.",
    };
  },
  signInWithGoogle: signInWithSupabaseGoogle,
});
