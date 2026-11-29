/**
 * Authentication boundary and client credential validation helpers.
 *
 * Supabase Auth is not yet connected in `frontend/src/services/` (see
 * `docs/API_INTEGRATION_CONTRACTS.md` and `frontend/DESIGN.md`). Until a real
 * Supabase Auth client and backend JWT verification exist, visitors resolve as
 * unauthenticated and sign-in submissions return an honest unavailable state
 * without fabricating a session or storing fake tokens.
 */

export interface LoginCredentialInput {
  email: string;
  password: string;
}

export interface LoginValidationErrors {
  email?: string;
  password?: string;
}

export type WorkspaceSignInResult =
  | {
      status: "authenticated";
    }
  | {
      status: "auth_unavailable";
      message: string;
    }
  | {
      status: "error";
      message: string;
    };

const WORK_EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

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
 * Returns `false` until `frontend/src/services/` provides a configured client.
 */
export function isAuthServiceConfigured(): boolean {
  return false;
}

/**
 * Honest pre-auth session check for public entry routing.
 * Returns `false` until real Supabase Auth session verification is wired.
 */
export function hasVerifiedSession(): boolean {
  return false;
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
 * Explicit integration boundary for workspace sign-in.
 *
 * Future Supabase Auth integration should:
 * 1. Configure `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` in `.env` (never committed).
 * 2. Create a Supabase Auth client in `frontend/src/services/`.
 * 3. Authenticate with `supabase.auth.signInWithPassword({ email, password })`.
 * 4. Verify active session + allow backend `/api/v1` JWT validation before routing to `/app`.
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

  if (!isAuthServiceConfigured()) {
    return {
      status: "auth_unavailable",
      message:
        "Authentication service is not connected yet. Connect Supabase Auth and backend JWT verification before signing in.",
    };
  }

  return {
    status: "auth_unavailable",
    message:
      "Authentication service is not connected yet. Connect Supabase Auth and backend JWT verification before signing in.",
  };
}
