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
const { SettingsPage } = loadTsxModule(path.join(SRC_DIR, "pages/SettingsPage.tsx"));
const { SettingsSwitchRow } = loadTsxModule(
  path.join(SRC_DIR, "components/SettingsSwitchRow.tsx"),
);
const { SettingsPoliciesPanel, SettingsToolsPanel } = loadTsxModule(
  path.join(SRC_DIR, "components/SettingsToolsAndPolicies.tsx"),
);
const { AUTHORIZED_RUNTIME_TOOLS } = loadTsxModule(
  path.join(SRC_DIR, "data/settingsMock.ts"),
);
const { QueryClient, QueryClientProvider } = cjsRequire("@tanstack/react-query");
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);

function renderInApp(element, route = "/profile") {
  const qc = new QueryClient();
  return renderToStaticMarkup(
    React.createElement(
      QueryClientProvider,
      { client: qc },
      React.createElement(
        MotionPreferenceProvider,
        null,
        React.createElement(MemoryRouter, { initialEntries: [route] }, element),
      ),
    ),
  );
}

test("ProfilePage source has no mock prototype claims and renders gracefully when signed out", () => {
  const html = renderInApp(React.createElement(ProfilePage), "/profile");
  assert.match(html, /<h1[^>]*font-display[^>]*>Profile<\/h1>/);
  assert.match(html, /Sign in to view and manage your authenticated RELAY profile/);

  const profileSource = fs.readFileSync(
    path.join(SRC_DIR, "pages/ProfilePage.tsx"),
    "utf8",
  );
  assert.doesNotMatch(profileSource, /Alex Kumar/);
  assert.doesNotMatch(profileSource, /Mock Profile/);
  assert.doesNotMatch(profileSource, /PATCH \/api\/v1\/profile pending/);

  const securitySource = fs.readFileSync(
    path.join(SRC_DIR, "components/ProfileSecuritySection.tsx"),
    "utf8",
  );
  assert.doesNotMatch(securitySource, /Auth Not Connected/);
  assert.doesNotMatch(securitySource, /Backend Enforced \(Planned\)/);
  assert.match(securitySource, /ES256 JWKS Verified/);
  assert.match(securitySource, /onSignOut/);
});

test("SettingsPage, SettingsSwitchRow, and Tools/Policies render real persistence and server governance", () => {
  const settingsHtml = renderInApp(React.createElement(SettingsPage), "/settings");

  assert.match(settingsHtml, /Workspace &amp; Personal Configuration/);
  assert.match(settingsHtml, /<h1[^>]*font-display[^>]*>Settings<\/h1>/);
  assert.match(settingsHtml, /role="tablist"/);
  assert.match(settingsHtml, /h-11[^"]*sm:h-10/);
  assert.match(settingsHtml, /<h2[^>]*>Execution &amp; Interface Preferences<\/h2>/);
  assert.match(settingsHtml, /<h2[^>]*>Bookkeeping &amp; GST Defaults<\/h2>/);
  assert.doesNotMatch(settingsHtml, /Mock Settings/);
  assert.doesNotMatch(settingsHtml, /LOCAL PROTOTYPE/);

  const settingsSource = fs.readFileSync(
    path.join(SRC_DIR, "pages/SettingsPage.tsx"),
    "utf8",
  );
  assert.match(
    settingsSource,
    /checked=\{osReducedMotion \|\| draftSettings\.reduceUiMotion\}/,
  );
  assert.match(settingsSource, /disabled=\{osReducedMotion\}/);
  assert.match(settingsSource, /Restore Defaults/);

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

  const policiesHtml = renderToStaticMarkup(
    React.createElement(SettingsPoliciesPanel, {}),
  );
  assert.match(
    policiesHtml,
    /<h2[^>]*>Server-Enforced Approval &amp; Isolation Policies<\/h2>/,
  );
  assert.match(policiesHtml, /Always Enforced/);
  assert.match(policiesHtml, /2 Active Domains/);

  const toolsHtml = renderToStaticMarkup(
    React.createElement(SettingsToolsPanel, {
      tools: AUTHORIZED_RUNTIME_TOOLS,
    }),
  );
  assert.match(
    toolsHtml,
    /<h2[^>]*>Authorized Bookkeeping &amp; Tax Tools \(Runtime Inventory\)<\/h2>/,
  );
  assert.match(toolsHtml, /No API keys or secrets are stored in the frontend/);
});
