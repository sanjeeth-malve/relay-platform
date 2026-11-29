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

function collectSourceFiles(dirPath) {
  const results = [];
  for (const entry of fs.readdirSync(dirPath, { withFileTypes: true })) {
    const fullPath = path.join(dirPath, entry.name);
    if (entry.isDirectory()) {
      results.push(...collectSourceFiles(fullPath));
    } else if (entry.isFile() && /\.(ts|tsx)$/.test(entry.name)) {
      results.push(fullPath);
    }
  }
  return results;
}

const { Button } = loadTsxModule(path.join(SRC_DIR, "components/Button.tsx"));
const { StatusBadge } = loadTsxModule(
  path.join(SRC_DIR, "components/StatusBadge.tsx"),
);
const { SurfaceCard } = loadTsxModule(
  path.join(SRC_DIR, "components/SurfaceCard.tsx"),
);
const { SelectDropdown } = loadTsxModule(
  path.join(SRC_DIR, "components/SelectDropdown.tsx"),
);
const { SettingsSwitchRow } = loadTsxModule(
  path.join(SRC_DIR, "components/SettingsSwitchRow.tsx"),
);
const { CommandPalette } = loadTsxModule(
  path.join(SRC_DIR, "components/CommandPalette.tsx"),
);
const { ApprovalDecisionModal } = loadTsxModule(
  path.join(SRC_DIR, "components/ApprovalDecisionModal.tsx"),
);
const { Topbar } = loadTsxModule(path.join(SRC_DIR, "components/Topbar.tsx"));
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);

function renderWithProviders(element, route = "/app") {
  return renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(MemoryRouter, { initialEntries: [route] }, element),
    ),
  );
}

test("Warm Chalk workspace tokens and Warm Ivory public tokens stay strictly separated without duplicate #1b2e29 tokens", () => {
  const indexCss = fs.readFileSync(path.join(SRC_DIR, "index.css"), "utf8");
  const landingCss = fs.readFileSync(
    path.join(SRC_DIR, "styles/landing.css"),
    "utf8",
  );

  // Authenticated Warm Chalk canonical tokens
  assert.match(indexCss, /--color-canvas:\s*#f3efe5;/i);
  assert.match(indexCss, /--color-surface-1:\s*#faf7f0;/i);
  assert.match(indexCss, /--color-surface-elevated:\s*#fffdf8;/i);
  assert.match(indexCss, /--color-surface-2:\s*#eae4d6;/i);
  assert.match(indexCss, /--color-brand-forest:\s*#243b35;/i);
  assert.match(indexCss, /--color-accent-sage:\s*#243b35;/i);
  assert.match(indexCss, /--color-accent-sage-hover:\s*#1b2e29;/i);
  assert.match(indexCss, /--color-focus-ring:\s*#243b35;/i);
  assert.match(indexCss, /--color-success:\s*#235c48;/i);
  assert.match(indexCss, /--color-warning:\s*#854d00;/i);
  assert.match(indexCss, /--color-warning-border:\s*#a8650a;/i);
  assert.match(indexCss, /--color-danger:\s*#a32824;/i);
  assert.match(indexCss, /--color-info:\s*#24546b;/i);

  // Radii & reduced-motion support
  assert.match(indexCss, /--radius-panel:\s*8px;/);
  assert.match(indexCss, /--radius-relay:\s*6px;/);
  assert.match(indexCss, /--radius-control:\s*6px;/);
  assert.match(indexCss, /--radius-badge:\s*4px;/);
  assert.match(indexCss, /@media \(prefers-reduced-motion:\s*reduce\)/);

  // No extra #1b2e29 custom properties beyond existing @theme + :root hover tokens
  const deepHoverMatches = indexCss.match(/#1b2e29/gi) ?? [];
  assert.equal(
    deepHoverMatches.length,
    2,
    "Expected #1b2e29 to exist solely as --color-accent-sage-hover and --accent-sage-hover in index.css",
  );
  assert.match(indexCss, /--accent-sage-hover:\s*#1b2e29;/i);

  // Public Warm Ivory tokens remain isolated in landing.css
  assert.match(landingCss, /\.relay-landing,\s*\[data-relay-surface="landing"\]/);
  assert.match(landingCss, /--rl-color-bg-primary:\s*#f5f2ea;/i);
  assert.doesNotMatch(landingCss, /--color-canvas:\s*#f3efe5/i);
  assert.doesNotMatch(indexCss, /--rl-color-bg-primary/);
});

test("Active authenticated components, pages, and utils contain zero legacy accent-cyan/emerald/amber/danger or tone='cyan' aliases", () => {
  const activeDirs = ["components", "pages", "utils"];
  const offenders = [];
  const legacyPattern =
    /accent-cyan|accent-emerald|accent-amber|accent-danger|tone\s*[:=]\s*["']cyan["']/;

  for (const dirName of activeDirs) {
    const files = collectSourceFiles(path.join(SRC_DIR, dirName));
    for (const filePath of files) {
      if (filePath.endsWith(`${path.sep}LoginStory.tsx`)) continue;
      if (filePath.endsWith(`${path.sep}StatusBadge.tsx`)) continue;
      const content = fs.readFileSync(filePath, "utf8");
      if (legacyPattern.test(content)) {
        offenders.push(path.relative(SRC_DIR, filePath));
      }
    }
  }

  assert.deepEqual(
    offenders,
    [],
    `Found legacy color aliases in active files: ${offenders.join(", ")}`,
  );
});

test("Shared core controls (Button, StatusBadge, SurfaceCard, SelectDropdown, SettingsSwitchRow) render canonical semantic tokens", () => {
  const buttonPrimary = renderToStaticMarkup(
    React.createElement(Button, { variant: "primary" }, "Save"),
  );
  const buttonSecondary = renderToStaticMarkup(
    React.createElement(Button, { variant: "secondary" }, "Cancel"),
  );
  const buttonDanger = renderToStaticMarkup(
    React.createElement(Button, { variant: "danger" }, "Reject"),
  );
  assert.match(buttonPrimary, /rounded-\[var\(--radius-control\)\]/);
  assert.match(buttonPrimary, /focus-visible:outline-offset-2/);
  assert.match(buttonPrimary, /focus-visible:outline-focus-ring/);
  assert.match(buttonPrimary, /motion-reduce:transition-none/);
  assert.match(buttonPrimary, /bg-accent-sage/);
  assert.match(buttonSecondary, /bg-surface-elevated/);
  assert.match(buttonDanger, /text-danger/);

  const infoBadge = renderToStaticMarkup(
    React.createElement(StatusBadge, { tone: "info", label: "Info" }),
  );
  const compatCyanBadge = renderToStaticMarkup(
    React.createElement(StatusBadge, { tone: "cyan", label: "Compat" }),
  );
  const completedBadge = renderToStaticMarkup(
    React.createElement(StatusBadge, { status: "completed" }),
  );
  const waitingApprovalBadge = renderToStaticMarkup(
    React.createElement(StatusBadge, { status: "waiting_approval" }),
  );
  assert.match(infoBadge, /bg-info\/10 text-info border-info\/40/);
  assert.match(compatCyanBadge, /bg-info\/10 text-info border-info\/40/);
  assert.match(completedBadge, /bg-success\/10 text-success border-success\/40/);
  assert.match(waitingApprovalBadge, /text-warning/);

  const cardElevated = renderToStaticMarkup(
    React.createElement(
      SurfaceCard,
      { title: "Elevated Card", surface: "elevated" },
      "Body",
    ),
  );
  const cardSage = renderToStaticMarkup(
    React.createElement(
      SurfaceCard,
      { title: "Sage Card", surface: "sage" },
      "Body",
    ),
  );
  assert.match(cardElevated, /bg-surface-elevated/);
  assert.match(cardSage, /bg-section-sage/);

  const dropdownHtml = renderWithProviders(
    React.createElement(SelectDropdown, {
      id: "region-select",
      label: "Region",
      value: "India / Global",
      options: ["India / Global", "North America"],
      onChange: () => {},
      fullWidth: true,
    }),
  );
  assert.match(dropdownHtml, /role="combobox"/);
  assert.match(dropdownHtml, /rounded-\[var\(--radius-control\)\]/);
  assert.match(dropdownHtml, /bg-surface-elevated/);
  assert.match(dropdownHtml, /focus-visible:outline-focus-ring/);

  const switchHtml = renderToStaticMarkup(
    React.createElement(SettingsSwitchRow, {
      id: "auto-verify",
      label: "Auto verify",
      description: "Require verification step",
      checked: true,
      onToggle: () => {},
    }),
  );
  assert.match(switchHtml, /role="switch"/);
  assert.match(switchHtml, /border-brand-forest bg-brand-forest/);
  assert.match(switchHtml, /focus-visible:outline-offset-2/);
  assert.match(switchHtml, /focus-visible:outline-focus-ring/);
  assert.doesNotMatch(switchHtml, /accent-cyan/);
});

test("Shared overlays and navigation chrome (CommandPalette, ApprovalDecisionModal, Topbar) use canonical elevated surfaces and offset focus rings", () => {
  const paletteHtml = renderWithProviders(
    React.createElement(CommandPalette, {
      isOpen: true,
      onClose: () => {},
    }),
  );
  assert.match(paletteHtml, /role="dialog"/);
  assert.match(paletteHtml, /rounded-\[var\(--radius-badge\)\]/);
  assert.match(paletteHtml, /focus-visible:outline-offset-2/);
  assert.match(paletteHtml, /focus-visible:outline-focus-ring/);
  assert.doesNotMatch(paletteHtml, /accent-cyan/);

  const approvalRecord = {
    id: "APR-01",
    taskId: "RLY-104",
    taskTitle: "Sales Prospect Research",
    categoryLabel: "External Send",
    requestedAction: "Send Prospect Brief",
    requestingWorker: "Outreach Worker",
    workerBadge: "OUT",
    reason: "External recipient review",
    supportingContext: ["Verified company profile"],
    riskLevel: "medium",
    riskSummary: "Medium Risk",
    authorizedTool: "olostep_scrape",
    toolVersion: "1.0",
    proposedScope: "read_public_web",
    scopeDetail: "Public pages only",
    estimatedImpact: "Low",
    impactDetail: "Read-only external lookup",
    policyId: "POL-12",
    confidenceLabel: "0.91",
    submittedAtLabel: "Just now",
    submittedUtcLabel: "2026-11-29T16:00:00Z",
    payloadPreview: { target: "acme.example" },
    status: "pending",
  };

  const modalHtml = renderWithProviders(
    React.createElement(ApprovalDecisionModal, {
      mode: "approve",
      record: approvalRecord,
      taskContext: null,
      initialNote: "",
      onCancel: () => {},
      onConfirmApprove: () => {},
      onConfirmReject: () => {},
    }),
  );
  assert.match(modalHtml, /role="dialog"/);
  const textareaMatch = modalHtml.match(/<textarea\b[^>]*>/);
  assert.ok(textareaMatch, "Expected textarea inside ApprovalDecisionModal");
  assert.match(textareaMatch[0], /rounded-\[var\(--radius-control\)\]/);
  assert.match(textareaMatch[0], /bg-surface-elevated/);
  assert.match(textareaMatch[0], /focus:border-focus-ring/);
  assert.match(textareaMatch[0], /focus:ring-focus-ring\/15/);
  assert.doesNotMatch(textareaMatch[0], /bg-surface-2/);

  const topbarHtml = renderWithProviders(
    React.createElement(Topbar, { onOpenCommandPalette: () => {} }),
  );
  assert.match(topbarHtml, /focus-visible:outline-offset-2/);
  assert.match(topbarHtml, /focus-visible:outline-focus-ring/);
});

test("Protected public landing and login files retain isolated Warm Ivory tokens and remain uncoupled from authenticated surface classes", () => {
  const protectedPublicFiles = [
    "pages/LandingPage.tsx",
    "pages/LoginPage.tsx",
    "components/SilkHeroCanvas.tsx",
    "components/silk/silkEngine.ts",
    "components/DiscoverRelayCta.tsx",
  ];

  for (const relPath of protectedPublicFiles) {
    const fullPath = path.join(SRC_DIR, relPath);
    assert.equal(
      fs.existsSync(fullPath),
      true,
      `Expected protected public file to exist: ${relPath}`,
    );
    const content = fs.readFileSync(fullPath, "utf8");
    assert.doesNotMatch(
      content,
      /bg-surface-elevated|bg-surface-1|accent-cyan/,
      `Public file ${relPath} must not import authenticated workspace surface classes`,
    );
  }
});
