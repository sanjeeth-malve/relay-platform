import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { LANDING_COLORS, LANDING_MOTION } from "../src/styles/landingTokens.ts";
import {
  hasVerifiedSession,
  isAuthServiceConfigured,
  requestWorkspaceSignIn,
  validateLoginCredentials,
} from "../src/utils/authSession.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_DIR = path.resolve(__dirname, "../src");

test("validateLoginCredentials catches empty email, malformed email, and empty password", () => {
  assert.deepEqual(validateLoginCredentials({ email: "", password: "" }), {
    email: "Work email is required.",
    password: "Password is required.",
  });

  assert.deepEqual(validateLoginCredentials({ email: "   ", password: "secret" }), {
    email: "Work email is required.",
  });

  assert.deepEqual(
    validateLoginCredentials({ email: "not-an-email", password: "secret" }),
    {
      email: "Enter a valid work email address.",
    },
  );

  assert.deepEqual(
    validateLoginCredentials({
      email: "  alex.morgan@company.com  ",
      password: "valid-password-123",
    }),
    {},
  );
});

test("requestWorkspaceSignIn stays honest when Supabase Auth is not connected", async () => {
  assert.equal(isAuthServiceConfigured(), false);
  assert.equal(hasVerifiedSession(), false);

  const invalidResult = await requestWorkspaceSignIn({
    email: "bad-email",
    password: "",
  });
  assert.equal(invalidResult.status, "error");
  assert.equal(hasVerifiedSession(), false);

  const validUnwiredResult = await requestWorkspaceSignIn({
    email: "alex@company.com",
    password: "valid-password-123",
  });
  assert.equal(validUnwiredResult.status, "auth_unavailable");
  assert.match(validUnwiredResult.message, /Supabase Auth/i);
  assert.equal(hasVerifiedSession(), false);
});

test("loginEntranceSec stays calm within ~2-3s and follows sequential reveal order", () => {
  const t = LANDING_MOTION.loginEntranceSec;
  assert.equal(LANDING_COLORS.interactive.forest, "#243B35");
  assert.equal(t.backgroundStart, 0);
  assert.ok(t.silkDelay < t.brandDelay);
  assert.ok(t.brandDelay < t.headlineDelay);
  assert.ok(t.headlineDelay < t.supportingDelay);
  assert.ok(t.supportingDelay < t.panelDelay);
  assert.ok(t.panelDelay < t.emailDelay);
  assert.ok(t.emailDelay < t.passwordDelay);
  assert.ok(t.passwordDelay < t.submitDelay);

  const endTime = t.submitDelay + t.submitDuration;
  assert.ok(
    endTime >= 1.8 && endTime <= 3.0,
    `Expected login entrance duration in 2-3s range, got ${endTime}s`,
  );
});

test("LoginPage.tsx uses Warm Ivory + Silk backdrop, editorial copy, real validation/loading, and zero fake auth links", async () => {
  const loginSource = (
    await readFile(path.join(SRC_DIR, "pages/LoginPage.tsx"), "utf8")
  ).replace(/\r\n/g, "\n");
  const landingCss = (
    await readFile(path.join(SRC_DIR, "styles/landing.css"), "utf8")
  ).replace(/\r\n/g, "\n");

  assert.ok(
    loginSource.includes('data-relay-surface="landing"') &&
      loginSource.includes("relay-landing") &&
      loginSource.includes("isolate"),
    "LoginPage must use scoped Warm Ivory landing design surface",
  );
  assert.ok(
    loginSource.includes("<SilkHeroCanvas") &&
      loginSource.includes('variant="backdrop"') &&
      loginSource.includes("absolute inset-0 z-0"),
    "LoginPage must reuse SilkHeroCanvas with backdrop variant behind foreground",
  );
  assert.ok(
    loginSource.includes("RELAY Business Portal") &&
      loginSource.includes("Your Business Workspace") &&
      loginSource.includes("Your bookkeeping and GST tax filing, in one place.") &&
      loginSource.includes("Secure access to your RELAY workspace."),
    "LoginPage must include approved Bookkeeping & GST heading, supporting copy, and footer",
  );
  assert.ok(
    loginSource.includes("requestGoogleSignIn") &&
      loginSource.includes("Continue with Google"),
    "LoginPage must preserve Google OAuth sign-in flow alongside email/password",
  );
  assert.equal(
    /Enterprise Workspace|intelligent workforce|Authorized enterprise access only/i.test(
      loginSource,
    ),
    false,
    "LoginPage must not retain removed legacy workforce or enterprise copy",
  );
  assert.ok(
    loginSource.includes('to="/"') &&
      loginSource.includes("Back to overview") &&
      loginSource.includes("Return to RELAY"),
    "LoginPage must let users return cleanly to public landing /",
  );
  assert.ok(
    loginSource.includes('type="email"') &&
      loginSource.includes('type={showPassword ? "text" : "password"}') &&
      loginSource.includes("aria-pressed={showPassword}") &&
      loginSource.includes("Hide password") &&
      loginSource.includes("Show password"),
    "LoginPage must provide accessible email/password inputs and visibility toggle",
  );
  assert.ok(
    loginSource.includes("if (isSubmitting) return;") &&
      loginSource.includes("disabled={isSubmitting}") &&
      loginSource.includes("aria-busy={isSubmitting}"),
    "LoginPage must prevent duplicate submissions and expose loading state",
  );
  assert.ok(
    loginSource.includes("rl-btn--forest") &&
      landingCss.includes(".rl-btn--forest") &&
      landingCss.includes("#243b35"),
    "LoginPage primary action must use Deep Forest #243B35 button style",
  );
  assert.equal(
    /Remember me|Enterprise SSO/i.test(loginSource),
    false,
    "LoginPage must not include fake unsupported Remember me or SSO links",
  );
  assert.ok(
    loginSource.includes("requestPasswordReset") &&
      loginSource.includes("Forgot password?"),
    "LoginPage password recovery must be wired to requestPasswordReset",
  );
  assert.equal(
    /localStorage/i.test(loginSource),
    false,
    "LoginPage must never persist fake session state in localStorage",
  );
  assert.ok(
    loginSource.includes('result.status === "authenticated" && hasVerifiedSession()'),
    "LoginPage must only navigate to /app after a verified authenticated result",
  );
  assert.ok(
    loginSource.includes("reducedMotion ? false") &&
      loginSource.includes("reducedMotion\n"),
    "LoginPage must honor reducedMotion immediately across all animations",
  );
  assert.equal(
    /backdrop-blur/.test(loginSource),
    false,
    "LoginPage form surface must avoid glassmorphism and remain calm Warm Parchment paper",
  );
});
