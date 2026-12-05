import assert from "node:assert/strict";
import fs from "node:fs";
import { readFile } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { LANDING_COLORS, LANDING_MOTION } from "../src/styles/landingTokens.ts";
import {
  getLandingEntryDestination,
  hasVerifiedSession,
} from "../src/utils/authSession.ts";
import {
  COMMAND_PALETTE_ITEMS,
  PRIMARY_NAV_ITEMS,
  getBreadcrumbs,
} from "../src/utils/navigation.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_DIR = path.resolve(__dirname, "../src");

test("authSession honestly resolves unauthenticated visitors to /login until Supabase Auth is wired", () => {
  assert.equal(hasVerifiedSession(), false);
  assert.equal(getLandingEntryDestination(), "/login");
});

test("internal navigation routes Overview to /app without hijacking public /", () => {
  const overviewNav = PRIMARY_NAV_ITEMS.find((item) => item.id === "overview");
  assert.ok(overviewNav, "Expected Overview item in PRIMARY_NAV_ITEMS");
  assert.equal(overviewNav.path, "/app");
  assert.equal(
    PRIMARY_NAV_ITEMS.some((item) => item.path === "/"),
    false,
    "Authenticated topbar navigation must not route Overview back to public /",
  );

  const overviewCmd = COMMAND_PALETTE_ITEMS.find((item) => item.id === "cmd-overview");
  assert.ok(overviewCmd, "Expected cmd-overview item in COMMAND_PALETTE_ITEMS");
  assert.equal(overviewCmd.path, "/app");

  assert.deepEqual(getBreadcrumbs("/app"), ["Overview"]);
  assert.deepEqual(getBreadcrumbs("/documents"), ["Documents", "Bills & Statements"]);
  assert.deepEqual(getBreadcrumbs("/bookkeeping"), ["Bookkeeping", "Ledger & Matching"]);
  assert.deepEqual(getBreadcrumbs("/bookkeeping/reports"), ["Bookkeeping", "Workspace"]);
  assert.deepEqual(getBreadcrumbs("/tax"), ["GST Tax Filing", "GSTR-1 & GSTR-3B"]);
  assert.deepEqual(getBreadcrumbs("/tasks"), ["Tasks & Workflows"]);
  assert.deepEqual(getBreadcrumbs("/reviews"), ["Review Queue"]);
  assert.deepEqual(getBreadcrumbs("/requests"), ["Info Requests"]);
  assert.deepEqual(getBreadcrumbs("/profile"), ["Account", "Profile"]);
  assert.deepEqual(getBreadcrumbs("/settings"), ["Account", "Settings"]);

  assert.ok(
    COMMAND_PALETTE_ITEMS.some(
      (item) => item.id === "cmd-bookkeeping" && item.path === "/bookkeeping",
    ),
    "Command palette must include Bookkeeping destination",
  );
  assert.ok(
    COMMAND_PALETTE_ITEMS.some((item) => item.id === "cmd-tax" && item.path === "/tax"),
    "Command palette must include GST Tax Filing destination",
  );
});

test("AppRouter auto-discovers feature routes and preserves public /, /login, temporary /silk-preview, and shell routes", async () => {
  const appSource = await readFile(path.join(SRC_DIR, "App.tsx"), "utf8");
  const routerSource = await readFile(path.join(SRC_DIR, "app/router.tsx"), "utf8");
  const registrySource = await readFile(
    path.join(SRC_DIR, "app/featureLoader.ts"),
    "utf8",
  );

  assert.ok(appSource.includes("<AppProviders>") && appSource.includes("<AppRouter />"));
  assert.ok(
    registrySource.includes("import.meta.glob") &&
      registrySource.includes("../features/*/routes.tsx"),
    "Feature registry must auto-discover src/features/*/routes.tsx via import.meta.glob",
  );

  const publicLandingIdx = routerSource.indexOf(
    '<Route path="/" element={<LandingPage />} />',
  );
  const loginIdx = routerSource.indexOf(
    '<Route path="/login" element={<LoginPage />} />',
  );
  const silkPreviewIdx = routerSource.indexOf('path="/silk-preview"');
  const appShellIdx = routerSource.indexOf("<Route element={<AppShell />}>");
  const discoveredIdx = routerSource.indexOf("discovered.routes.map");

  assert.notEqual(publicLandingIdx, -1, "Missing public / route for LandingPage");
  assert.notEqual(loginIdx, -1, "Missing /login route");
  assert.notEqual(silkPreviewIdx, -1, "Temporary /silk-preview route must remain");
  assert.notEqual(appShellIdx, -1, "Missing AppShell layout route");
  assert.notEqual(discoveredIdx, -1, "Missing discovered.routes.map in router.tsx");
  assert.ok(
    publicLandingIdx < appShellIdx,
    "Public LandingPage route must stay outside AppShell",
  );
  assert.ok(loginIdx < appShellIdx, "LoginPage route must stay outside AppShell");
  assert.ok(
    discoveredIdx > appShellIdx,
    "Auto-discovered feature routes must stay inside AppShell",
  );

  for (const domain of [
    "dashboard",
    "documents",
    "tasks",
    "reviews",
    "requests",
    "bookkeeping",
    "tax",
    "admin",
  ]) {
    const routesFile = await readFile(
      path.join(SRC_DIR, `features/${domain}/routes.tsx`),
      "utf8",
    );
    assert.ok(
      routesFile.includes("featureRoutes") && routesFile.includes("featureNav"),
      `Feature ${domain}/routes.tsx must export featureRoutes and featureNav`,
    );
  }

  for (const removedDomain of ["compliance", "claims", "hiring", "support"]) {
    assert.equal(
      fs.existsSync(path.join(SRC_DIR, `features/${removedDomain}/routes.tsx`)),
      false,
      `Out-of-scope domain ${removedDomain}/routes.tsx must remain removed`,
    );
  }
});

test("LandingPage.tsx composes SilkHeroCanvas, approved copy, minimal header, and non-blocking overlay", async () => {
  const landingSource = await readFile(
    path.join(SRC_DIR, "pages/LandingPage.tsx"),
    "utf8",
  );

  assert.ok(
    landingSource.includes('data-relay-surface="landing"'),
    "LandingPage must apply data-relay-surface='landing' token boundary",
  );
  assert.ok(
    landingSource.includes("relay-landing"),
    "LandingPage must apply relay-landing CSS scope",
  );
  assert.ok(
    landingSource.includes("<SilkHeroCanvas"),
    "LandingPage must directly reuse SilkHeroCanvas",
  );
  assert.ok(
    landingSource.includes('variant="hero"'),
    "LandingPage must configure SilkHeroCanvas with variant='hero'",
  );
  assert.ok(
    landingSource.includes("interactive"),
    "LandingPage must keep SilkHeroCanvas interactive",
  );
  assert.ok(
    landingSource.includes("Your business. Better organized."),
    "LandingPage must include approved first headline line",
  );
  assert.ok(
    landingSource.includes('["Powered", "by", "intelligence."]'),
    "LandingPage must include approved second headline words for staggered reveal",
  );
  assert.ok(
    landingSource.includes("AI-Run Bookkeeping &amp; GST Tax Filing") ||
      landingSource.includes("AI-Run Bookkeeping & GST Tax Filing"),
    "LandingPage eyebrow must advertise Bookkeeping & GST Tax Filing",
  );
  assert.ok(
    landingSource.includes(
      "Automated bookkeeping, monthly close, and GSTR-1 / GSTR-3B preparation with",
    ),
    "LandingPage must describe RELAY's Bookkeeping and Indian GST Filing capabilities",
  );
  assert.equal(
    /Insurance Claims|Hiring & Onboarding|Corporate Compliance/i.test(landingSource),
    false,
    "LandingPage must not claim removed non-Bookkeeping/GST domains",
  );
  assert.equal(
    landingSource.includes("bookkeeping-service-heading") ||
      landingSource.includes("Deterministic Checks & Matching") ||
      landingSource.includes("Human Review & Monthly Close"),
    false,
    "LandingPage must not render the removed lower service explanation section",
  );
  assert.ok(
    landingSource.includes('label="Get started"') &&
      landingSource.includes("<DiscoverRelayCta"),
    "LandingPage must render DiscoverRelayCta with Get started CTA",
  );
  assert.equal(
    landingSource.includes("rl-btn--secondary"),
    false,
    "LandingPage hero must not duplicate Sign in with a secondary hero button",
  );
  assert.ok(
    landingSource.includes('to="/login"') &&
      landingSource.includes("Sign in") &&
      landingSource.includes("rl-nav-pill"),
    "LandingPage minimal header must preserve Sign in as a top-right pill linking to /login",
  );
  assert.ok(
    landingSource.includes("getLandingEntryDestination()"),
    "LandingPage CTA must resolve route through getLandingEntryDestination()",
  );
  assert.ok(
    landingSource.includes("pointer-events-none") &&
      landingSource.includes("pointer-events-auto"),
    "LandingPage overlay must stay pointer-events-none with pointer-events-auto only on interactive controls",
  );
  assert.ok(
    landingSource.includes('className="absolute inset-0 z-0"') &&
      landingSource.includes("relative z-10") &&
      landingSource.includes("isolate"),
    "LandingPage must keep the silk canvas absolutely positioned at z-0 behind the relative z-10 full-viewport foreground",
  );
  assert.ok(
    landingSource.includes("overflow-hidden") &&
      landingSource.includes("reducedMotion ? false") &&
      landingSource.includes("LANDING_MOTION.entranceSec"),
    "LandingPage must use clip-mask reveals driven by LANDING_MOTION with reduced-motion bypass",
  );
  assert.equal(
    /\buseState\s*\(/.test(landingSource),
    false,
    "LandingPage entrance must not re-render via React state on pointer movement",
  );
});

test("Landing entrance choreography completes cleanly within ~5 seconds with staggered order", () => {
  const t = LANDING_MOTION.entranceSec;
  assert.equal(LANDING_COLORS.bg.primary, "#F5F2EA");
  assert.equal(t.backgroundStart, 0);
  assert.ok(t.silkDelay > 0 && t.silkDelay < t.logoDelay);
  assert.ok(t.logoDelay < t.signInDelay);
  assert.ok(t.signInDelay < t.headlineLine1Delay);
  assert.ok(t.headlineLine1Delay < t.headlineLine2Delay);
  assert.ok(t.headlineLine2Delay < t.ctaDelay);

  const line2Finish =
    t.headlineLine2Delay + 2 * t.headlineLine2WordStagger + t.headlineLine2WordDuration;
  assert.ok(
    line2Finish <= t.ctaDelay,
    "Headline line 2 word stagger should finish cleanly before CTA enters",
  );

  const sequenceEnd = t.ctaDelay + t.ctaDuration;
  assert.ok(
    sequenceEnd >= 4.5 && sequenceEnd <= 5.2,
    `Expected total entrance sequence near 5s, got ${sequenceEnd}s`,
  );
});

test("DiscoverRelayCta and landing.css implement bounded pointer interaction, Sign in pill, and reduced motion", async () => {
  const ctaSource = await readFile(
    path.join(SRC_DIR, "components/DiscoverRelayCta.tsx"),
    "utf8",
  );
  const landingCss = await readFile(path.join(SRC_DIR, "styles/landing.css"), "utf8");

  assert.equal(
    /\buseState\s*\(/.test(ctaSource),
    false,
    "DiscoverRelayCta must use refs and CSS variables instead of React state for pointer motion",
  );
  assert.ok(
    ctaSource.includes("--cta-mag-x") &&
      ctaSource.includes("--cta-mag-y") &&
      ctaSource.includes("--cta-ripple-x") &&
      ctaSource.includes("--cta-ripple-y"),
    "DiscoverRelayCta must drive magnetic & ripple coords via CSS custom properties",
  );
  assert.ok(
    ctaSource.includes('event.pointerType === "touch"'),
    "DiscoverRelayCta must skip hover magnetic tracking for touch pointers",
  );
  assert.ok(
    ctaSource.includes("MAGNETIC_MAX_X_PX = 5") &&
      ctaSource.includes("MAGNETIC_MAX_Y_PX = 4"),
    "DiscoverRelayCta magnetic movement must stay strictly bounded to a few pixels",
  );
  assert.ok(
    ctaSource.includes("cancelAnimationFrame") &&
      ctaSource.includes("removeEventListener"),
    "DiscoverRelayCta must clean up animation frames and window listeners on unmount",
  );
  assert.ok(
    ctaSource.includes("!reducedMotion &&") &&
      ctaSource.includes("CTA_PERIMETER_PARTICLES"),
    "DiscoverRelayCta must suppress particles/ripples when reducedMotion is active",
  );

  for (const selector of [
    ".rl-nav-pill",
    ".rl-nav-pill__arrow",
    ".rl-cta-wrap",
    ".rl-cta-btn",
    ".rl-cta-wave",
    ".rl-cta-ripple",
    ".rl-cta-particle",
    "@keyframes rl-cta-ripple-wave",
    "@keyframes rl-cta-particle-bloom",
  ]) {
    assert.ok(landingCss.includes(selector), `Expected ${selector} in landing.css`);
  }
});

test("Topbar routes Overview to /app and ContextualBar renders business/period bar only inside authenticated routes", async () => {
  const topbarSource = await readFile(
    path.join(SRC_DIR, "components/Topbar.tsx"),
    "utf8",
  );
  const contextualBarSource = await readFile(
    path.join(SRC_DIR, "components/ContextualBar.tsx"),
    "utf8",
  );

  assert.ok(
    topbarSource.includes('<Link\n                to="/app"') ||
      topbarSource.includes('to="/app"'),
    "Topbar brand link must navigate to /app",
  );
  assert.ok(
    contextualBarSource.includes('pathname === "/"') &&
      contextualBarSource.includes('pathname === "/login"') &&
      contextualBarSource.includes('pathname === "/silk-preview"'),
    "ContextualBar must stay hidden on public /, /login, and /silk-preview while showing business & period context on /app",
  );
});
