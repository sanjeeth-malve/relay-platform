/**
 * Authentication boundary and client credential validation helpers.
 *
 * Kept free of relative `.ts` imports so Node.js strip-types tests and Vite/Vitest
 * bundles share identical validation, configuration honesty, and session-bridge
 * behavior without duplicating token state.
 */

export interface LoginCredentialInput {
  email: string;
  password: string;
  fullName?: string;
  inviteFlowId?: string | null;
}

export interface LoginValidationErrors {
  email?: string;
  password?: string;
  fullName?: string;
  confirmPassword?: string;
  acceptedTerms?: string;
}

export type WorkspaceSignInResult =
  | {
      status: "authenticated";
    }
  | {
      status: "verification_required";
      message: string;
    }
  | {
      status: "auth_unavailable";
      message: string;
    }
  | {
      status: "error";
      message: string;
    };

export type GoogleOAuthResult =
  | {
      ok: true;
      url?: string;
    }
  | {
      ok: false;
      kind: "auth_unavailable" | "oauth_error" | "in_progress";
      message: string;
    };

export interface AuthSessionBridge {
  isConfigured: () => boolean;
  signInWithPassword: (email: string, password: string) => Promise<WorkspaceSignInResult>;
  signUpWithPassword?: (
    email: string,
    password: string,
    fullName?: string,
    options?: { inviteFlowId?: string | null },
  ) => Promise<WorkspaceSignInResult>;
  resendVerificationEmail?: (
    email: string,
    options?: { inviteFlowId?: string | null },
  ) => Promise<{ ok: boolean; message: string }>;
  requestPasswordReset?: (email: string) => Promise<{ ok: boolean; message: string }>;
  signInWithGoogle: (options?: {
    redirectTo?: string;
    inviteFlowId?: string | null;
  }) => Promise<GoogleOAuthResult>;
}

const WORK_EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

let verifiedSessionActive = false;
let registeredBridge: AuthSessionBridge | null = null;

export function registerAuthSessionBridge(bridge: AuthSessionBridge | null): void {
  registeredBridge = bridge;
}

function readPublicSupabaseFlags(): { configured: boolean } {
  const globalEnv = (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: {
        VITE_SUPABASE_URL?: string;
        VITE_SUPABASE_ANON_KEY?: string;
        VITE_SUPABASE_PUBLISHABLE_KEY?: string;
      };
    }
  ).__RELAY_VITE_ENV__;

  const processEnv =
    typeof process !== "undefined" && process.env ? process.env : undefined;
  const sourceEnv = globalEnv ?? processEnv;

  const url = String(sourceEnv?.VITE_SUPABASE_URL ?? "").trim();
  const key = String(
    sourceEnv?.VITE_SUPABASE_ANON_KEY ?? sourceEnv?.VITE_SUPABASE_PUBLISHABLE_KEY ?? "",
  ).trim();

  if (!url || !key) {
    return { configured: false };
  }
  const lowerKey = key.toLowerCase();
  if (lowerKey.startsWith("sb_secret_") || lowerKey.includes("service_role")) {
    return { configured: false };
  }
  try {
    const parsed = new URL(url);
    return { configured: parsed.protocol === "https:" || parsed.protocol === "http:" };
  } catch {
    return { configured: false };
  }
}

/**
 * Validates login form inputs cleanly on the client before any auth request.
 */
export function validateLoginCredentials({
  email,
  password,
}: LoginCredentialInput): LoginValidationErrors {
  const errors: LoginValidationErrors = {};
  const trimmedEmail = email.trim();

  if (!trimmedEmail) {
    errors.email = "Work email is required.";
  } else if (!WORK_EMAIL_PATTERN.test(trimmedEmail)) {
    errors.email = "Enter a valid work email address.";
  }

  if (!password) {
    errors.password = "Password is required.";
  }

  return errors;
}

/**
 * Indicates whether a real client auth service (Supabase Auth) is connected.
 */
export function isAuthServiceConfigured(): boolean {
  if (registeredBridge) {
    return registeredBridge.isConfigured();
  }
  return readPublicSupabaseFlags().configured;
}

/**
 * Syncs whether the current browser context holds a verified active session
 * (managed in memory by `AuthRoleProvider` via Supabase + `/api/v1/auth/me`).
 */
export function setVerifiedSessionState(isVerified: boolean): void {
  verifiedSessionActive = Boolean(isVerified);
}

/**
 * Returns whether an active verified session is currently present in memory.
 */
export function hasVerifiedSession(): boolean {
  return verifiedSessionActive;
}

/**
 * Resolves the primary "Discover RELAY" destination:
 * - Authenticated visitor -> `/app`
 * - Unauthenticated visitor -> `/login`
 */
export function getLandingEntryDestination(): "/app" | "/login" {
  return hasVerifiedSession() ? "/app" : "/login";
}

/**
 * Explicit integration boundary for workspace email/password sign-in.
 */
export async function requestWorkspaceSignIn(
  input: LoginCredentialInput,
): Promise<WorkspaceSignInResult> {
  const validationErrors = validateLoginCredentials(input);
  if (validationErrors.email || validationErrors.password) {
    return {
      status: "error",
      message:
        validationErrors.email ??
        validationErrors.password ??
        "Enter valid sign-in credentials.",
    };
  }

  if (!registeredBridge || !isAuthServiceConfigured()) {
    setVerifiedSessionState(false);
    return {
      status: "auth_unavailable",
      message:
        "Authentication service is not connected yet. Connect Supabase Auth and backend JWT verification before signing in.",
    };
  }

  const result = await registeredBridge.signInWithPassword(input.email, input.password);
  if (result.status === "authenticated") {
    setVerifiedSessionState(true);
  } else {
    setVerifiedSessionState(false);
  }
  return result;
}

/**
 * Explicit integration boundary for workspace email/password account creation.
 */
export async function requestWorkspaceSignUp(
  input: LoginCredentialInput,
): Promise<WorkspaceSignInResult> {
  const validationErrors = validateLoginCredentials(input);
  if (validationErrors.email || validationErrors.password) {
    return {
      status: "error",
      message:
        validationErrors.email ??
        validationErrors.password ??
        "Enter valid email and password credentials.",
    };
  }

  if (
    !registeredBridge ||
    !registeredBridge.signUpWithPassword ||
    !isAuthServiceConfigured()
  ) {
    setVerifiedSessionState(false);
    return {
      status: "auth_unavailable",
      message:
        "Account registration requires Supabase Auth configuration (VITE_SUPABASE_URL and public key).",
    };
  }

  const result = await registeredBridge.signUpWithPassword(
    input.email.trim(),
    input.password,
    input.fullName?.trim() || undefined,
    input.inviteFlowId ? { inviteFlowId: input.inviteFlowId } : undefined,
  );
  if (result.status === "authenticated") {
    setVerifiedSessionState(true);
  } else {
    setVerifiedSessionState(false);
  }
  return result;
}

export async function requestResendVerificationEmail(
  email: string,
  options?: { inviteFlowId?: string | null },
): Promise<{ ok: boolean; message: string }> {
  const trimmed = email.trim();
  if (!trimmed || !WORK_EMAIL_PATTERN.test(trimmed)) {
    return { ok: false, message: "Enter a valid work email address first." };
  }
  if (
    !registeredBridge ||
    !registeredBridge.resendVerificationEmail ||
    !isAuthServiceConfigured()
  ) {
    return {
      ok: false,
      message: "Email verification service is not connected in this environment.",
    };
  }
  try {
    return await registeredBridge.resendVerificationEmail(trimmed, options);
  } catch {
    return {
      ok: false,
      message: "Unable to resend verification email right now. Please try again.",
    };
  }
}

export async function requestPasswordReset(
  email: string,
): Promise<{ ok: boolean; message: string }> {
  const trimmed = email.trim();
  if (!trimmed || !WORK_EMAIL_PATTERN.test(trimmed)) {
    return { ok: false, message: "Enter a valid work email address first." };
  }
  if (
    !registeredBridge ||
    !registeredBridge.requestPasswordReset ||
    !isAuthServiceConfigured()
  ) {
    return {
      ok: false,
      message: "Password recovery service is not connected in this environment.",
    };
  }
  try {
    return await registeredBridge.requestPasswordReset(trimmed);
  } catch {
    return {
      ok: true,
      message:
        "If an account exists for that email address, a password reset link has been sent.",
    };
  }
}

/**
 * Explicit integration boundary for Google OAuth sign-in via Supabase.
 */
export async function requestGoogleSignIn(options?: {
  redirectTo?: string;
  inviteFlowId?: string | null;
}): Promise<GoogleOAuthResult> {
  if (!registeredBridge || !isAuthServiceConfigured()) {
    return {
      ok: false,
      kind: "auth_unavailable",
      message:
        "Google sign-in requires Supabase Auth configuration (VITE_SUPABASE_URL and public key).",
    };
  }
  return registeredBridge.signInWithGoogle(options);
}
