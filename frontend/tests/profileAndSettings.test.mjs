import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_DIR = path.resolve(__dirname, "..");
const SRC_DIR = path.join(FRONTEND_DIR, "src");
const cjsRequire = createRequire(path.join(FRONTEND_DIR, "package.json"));

const ts = cjsRequire("typescript");
const React = cjsRequire("react");
const { renderToStaticMarkup } = cjsRequire("react-dom/server");
const { MemoryRouter } = cjsRequire("react-router");

const moduleCache = new Map();

function resolveLocalModule(fromDir, specifier) {
  const base = path.resolve(fromDir, specifier);
  const candidates = [
    base,
    `${base}.tsx`,
    `${base}.ts`,
    `${base}.jsx`,
    `${base}.js`,
    path.join(base, "index.tsx"),
    path.join(base, "index.ts"),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return candidate;
    }
  }
  throw new Error(`Unable to resolve module ${specifier} from ${fromDir}`);
}

function loadTsxModule(filePath) {
  const normalized = path.resolve(filePath);
  if (moduleCache.has(normalized)) {
    return moduleCache.get(normalized).exports;
  }

  const source = fs.readFileSync(normalized, "utf8");
  const { outputText } = ts.transpileModule(source, {
    fileName: normalized,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      moduleResolution: ts.ModuleResolutionKind.Node10,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
      allowSyntheticDefaultImports: true,
    },
  });

  const mod = { exports: {} };
  moduleCache.set(normalized, mod);

  const dir = path.dirname(normalized);
  const localRequire = (specifier) => {
    if (specifier.startsWith(".")) {
      return loadTsxModule(resolveLocalModule(dir, specifier));
    }
    return cjsRequire(specifier);
  };

  const fn = new Function(
    "exports",
    "require",
    "module",
    "__filename",
    "__dirname",
    outputText,
  );
  fn(mod.exports, localRequire, mod, normalized, dir);
  return mod.exports;
}

const { ProfilePage } = loadTsxModule(path.join(SRC_DIR, "pages/ProfilePage.tsx"));
const { SettingsPage } = loadTsxModule(
  path.join(SRC_DIR, "pages/SettingsPage.tsx"),
);
const { SettingsSwitchRow } = loadTsxModule(
  path.join(SRC_DIR, "components/SettingsSwitchRow.tsx"),
);
const { SettingsPoliciesPanel, SettingsToolsPanel } = loadTsxModule(
  path.join(SRC_DIR, "components/SettingsToolsAndPolicies.tsx"),
);
const { AUTHORIZED_TOOLS_MOCK, SETTINGS_INITIAL_STATE } = loadTsxModule(
  path.join(SRC_DIR, "data/settingsMock.ts"),
);
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);

function renderInApp(element, route = "/profile") {
  return renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(MemoryRouter, { initialEntries: [route] }, element),
    ),
  );
}

test("ProfilePage renders semantic section headings, accessible dropdown labels, honest security status, and elevated input tokens", () => {
  const html = renderInApp(React.createElement(ProfilePage), "/profile");

  // Display hierarchy & semantic section headings
  assert.match(html, /Personal Account · Identity &amp; Defaults/);
  assert.match(html, /<h1[^>]*font-display[^>]*>Profile<\/h1>/);
  assert.match(html, /<h2[^>]*>Identity &amp; Organization Role<\/h2>/);
  assert.match(html, /<h2[^>]*>Authentication &amp; Security<\/h2>/);
  assert.match(html, /<h2[^>]*>Session Overview<\/h2>/);
  assert.match(html, /<h2[^>]*>Delegation Defaults<\/h2>/);

  // Label-to-combobox trigger association
  assert.match(html, /for="profile-timezone-trigger"/);
  assert.match(html, /id="profile-timezone-trigger"/);
  assert.match(html, /for="profile-active-org-trigger"/);
  assert.match(html, /id="profile-active-org-trigger"/);
  assert.match(html, /for="profile-default-report-format-trigger"/);
  assert.match(html, /id="profile-default-report-format-trigger"/);
  assert.match(html, /for="profile-default-region-trigger"/);
  assert.match(html, /id="profile-default-region-trigger"/);

  // Self-explanatory avatar & read-only SSO email hints (no tooltip-only dependency)
  assert.match(html, /Initials Avatar · Upload pending Supabase Storage/);
  assert.match(html, /aria-describedby="profile-work-email-hint"/);
  assert.match(html, /id="profile-work-email-hint"/);
  assert.doesNotMatch(html, /title="Avatar upload awaits/);

  // Auth honesty & elevated inputs preserved
  assert.match(html, /Auth Not Connected/);
  assert.match(html, /Session Pending/);
  assert.match(html, /bg-surface-elevated/);
  assert.match(html, /focus:ring-focus-ring\/15/);
});

test("SettingsPage, SettingsSwitchRow, and Tools/Policies render semantic headings, generous switch hit targets, and permanent validation hints", () => {
  const settingsHtml = renderInApp(
    React.createElement(SettingsPage),
    "/settings",
  );

  // Header & accessible tablist sizing
  assert.match(settingsHtml, /Workspace &amp; Personal Configuration/);
  assert.match(settingsHtml, /<h1[^>]*font-display[^>]*>Settings<\/h1>/);
  assert.match(settingsHtml, /role="tablist"/);
  assert.match(settingsHtml, /h-11[^"]*sm:h-10/);
  assert.match(settingsHtml, /<h2[^>]*>Execution &amp; Interface Preferences<\/h2>/);
  assert.match(settingsHtml, /<h2[^>]*>Report &amp; Evidence Preferences<\/h2>/);

  // Permanent input hint & combobox labels
  assert.match(settingsHtml, /id="settings-log-buffer-limit-hint"/);
  assert.match(
    settingsHtml,
    /aria-describedby="settings-log-buffer-limit-hint"/,
  );
  assert.match(settingsHtml, /for="settings-export-format-trigger"/);
  assert.match(settingsHtml, /id="settings-export-format-trigger"/);
  assert.match(settingsHtml, /for="settings-evidence-order-trigger"/);
  assert.match(settingsHtml, /id="settings-evidence-order-trigger"/);

  // Notification label alignment source check (tab 4 renders on click)
  const settingsSource = fs.readFileSync(
    path.join(SRC_DIR, "pages/SettingsPage.tsx"),
    "utf8",
  );
  assert.match(settingsSource, /checked=\{osReducedMotion \|\| draftSettings\.reduceUiMotion\}/);
  assert.match(settingsSource, /disabled=\{osReducedMotion\}/);
  assert.match(settingsSource, /Restore Defaults/);
  assert.match(settingsSource, /htmlFor="settings-notification-digest-trigger"/);

  // Accessible switch target wraps visual pill cleanly
  const switchHtml = renderToStaticMarkup(
    React.createElement(SettingsSwitchRow, {
      id: "switch-test",
      label: "Compact Data Density",
      description: "Test description",
      checked: true,
      onToggle: () => {},
    }),
  );
  assert.match(switchHtml, /role="switch"/);
  assert.match(switchHtml, /min-h-\[36px\]/);
  assert.match(switchHtml, /min-w-\[44px\]/);
  assert.match(switchHtml, /h-5 w-9/);
  assert.match(switchHtml, /border-brand-forest bg-brand-forest/);

  // Tools & Policies panels
  const policiesHtml = renderToStaticMarkup(
    React.createElement(SettingsPoliciesPanel, {
      draft: SETTINGS_INITIAL_STATE,
      errors: { crawlUrlCap: "Must be between 1 and 50." },
      onChangeField: () => {},
    }),
  );
  assert.match(
    policiesHtml,
    /<h2[^>]*>Governance Thresholds &amp; Security Invariants<\/h2>/,
  );
  assert.match(
    policiesHtml,
    /aria-describedby="settings-crawl-url-cap-hint settings-crawl-url-cap-error"/,
  );
  assert.match(
    policiesHtml,
    /aria-describedby="settings-verification-threshold-hint"/,
  );
  assert.match(policiesHtml, /Always Enforced/);

  const toolsHtml = renderToStaticMarkup(
    React.createElement(SettingsToolsPanel, {
      tools: AUTHORIZED_TOOLS_MOCK,
    }),
  );
  assert.match(
    toolsHtml,
    /<h2[^>]*>Authorized Research Integrations \(Organization Scope\)<\/h2>/,
  );
  assert.match(toolsHtml, /No API keys or secrets are stored in the frontend/);
  assert.match(toolsHtml, /min-h-\[34px\][^"]*sm:min-h-\[30px\]/);
});
