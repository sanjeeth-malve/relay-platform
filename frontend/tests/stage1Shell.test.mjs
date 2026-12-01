import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { formatInr } from "../src/utils/inr.ts";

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
    if (specifier.endsWith(".css")) return {};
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

const { MoneyAmount } = loadTsxModule(
  path.join(SRC_DIR, "components/MoneyAmount.tsx"),
);
const { PageHeader } = loadTsxModule(
  path.join(SRC_DIR, "components/PageHeader.tsx"),
);
const { SectionHeader } = loadTsxModule(
  path.join(SRC_DIR, "components/SectionHeader.tsx"),
);
const { PeriodSelector } = loadTsxModule(
  path.join(SRC_DIR, "components/PeriodSelector.tsx"),
);
const { BusinessIdentityBadge } = loadTsxModule(
  path.join(SRC_DIR, "components/BusinessIdentityBadge.tsx"),
);
const { FinancialSummaryCard } = loadTsxModule(
  path.join(SRC_DIR, "components/FinancialSummaryCard.tsx"),
);
const { EmptyState } = loadTsxModule(
  path.join(SRC_DIR, "components/EmptyState.tsx"),
);
const { SkeletonCard, SkeletonRows } = loadTsxModule(
  path.join(SRC_DIR, "components/LoadingSkeleton.tsx"),
);
const { ErrorBanner } = loadTsxModule(
  path.join(SRC_DIR, "components/ErrorBanner.tsx"),
);
const { DashboardPage } = loadTsxModule(
  path.join(SRC_DIR, "pages/DashboardPage.tsx"),
);
const { WorkspaceShellProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/WorkspaceShellContext.tsx"),
);
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);
const { DEMO_BUSINESS_PROFILE, OVERVIEW_DEMO_SNAPSHOTS } = loadTsxModule(
  path.join(SRC_DIR, "data/overviewDemoFixtures.ts"),
);

function renderWithProviders(element, initialPeriod = "2026-11") {
  return renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(
        WorkspaceShellProvider,
        { initialPeriod },
        React.createElement(MemoryRouter, { initialEntries: ["/app"] }, element),
      ),
    ),
  );
}

test("formatInr converts Decimal strings accurately using Indian numbering without float precision loss", () => {
  assert.equal(formatInr("0.00"), "₹0.00");
  assert.equal(formatInr("8450.00"), "₹8,450.00");
  assert.equal(formatInr("1482500.00"), "₹14,82,500.00");
  assert.equal(formatInr("-48250.5"), "-₹48,250.50");
  assert.equal(formatInr("125000000.00"), "₹12,50,00,000.00");
  assert.equal(formatInr("642890.50", { prefix: "code" }), "INR 6,42,890.50");
  assert.equal(formatInr("518800.00", { decimals: 0 }), "₹5,18,800");
});

test("Stage 1 reusable financial, empty, loading, error, header, and identity components render accessible markup", () => {
  const moneyHtml = renderToStaticMarkup(
    React.createElement(MoneyAmount, {
      amount: "464050.00",
      tone: "positive",
    }),
  );
  assert.match(moneyHtml, /rl-figure-tabular/);
  assert.match(moneyHtml, /text-success/);
  assert.match(moneyHtml, /₹4,64,050\.00/);

  const headerHtml = renderToStaticMarkup(
    React.createElement(PageHeader, {
      eyebrow: "Monthly Close · 2026-11",
      title: "November Overview",
      description: "Financial summary",
    }),
  );
  assert.match(headerHtml, /<h1[^>]*font-display/);
  assert.match(headerHtml, /November Overview/);

  const sectionHtml = renderToStaticMarkup(
    React.createElement(SectionHeader, {
      title: "Financial Summary",
      countLabel: "4 KPIs",
    }),
  );
  assert.match(sectionHtml, /<h2/);
  assert.match(sectionHtml, /4 KPIs/);

  const periodHtml = renderWithProviders(
    React.createElement(PeriodSelector, {
      value: "2026-11",
      onChange: () => {},
    }),
  );
  assert.match(periodHtml, /Period:/);
  assert.match(periodHtml, /Nov 2026 \(2026-11\)/);

  const identityHtml = renderToStaticMarkup(
    React.createElement(BusinessIdentityBadge, {
      profile: DEMO_BUSINESS_PROFILE,
      variant: "detailed",
    }),
  );
  assert.match(identityHtml, /Aarav Industrial Supplies Pvt\. Ltd\./);
  assert.match(identityHtml, /29AABCA4812D1Z9/);
  assert.match(identityHtml, /Demo Fixture/);

  const kpiHtml = renderWithProviders(
    React.createElement(FinancialSummaryCard, {
      metric: OVERVIEW_DEMO_SNAPSHOTS["2026-11"].metrics[0],
    }),
  );
  assert.match(kpiHtml, /Total Revenue/);
  assert.match(kpiHtml, /₹14,82,500\.00/);

  const emptyHtml = renderToStaticMarkup(
    React.createElement(EmptyState, {
      title: "No documents uploaded",
      description: "Upload purchase bills to start closing this period.",
    }),
  );
  assert.match(emptyHtml, /No documents uploaded/);

  const skeletonCardHtml = renderToStaticMarkup(
    React.createElement(SkeletonCard, { label: "Loading revenue" }),
  );
  const skeletonRowsHtml = renderToStaticMarkup(
    React.createElement(SkeletonRows, { rows: 2, label: "Loading ledger" }),
  );
  assert.match(skeletonCardHtml, /aria-busy="true"/);
  assert.match(skeletonCardHtml, /motion-reduce:animate-none/);
  assert.match(skeletonRowsHtml, /aria-busy="true"/);

  const errorHtml = renderToStaticMarkup(
    React.createElement(ErrorBanner, {
      title: "Unable to load period",
      message: "Backend service is unavailable.",
      code: "SERVICE_UNAVAILABLE",
      onRetry: () => {},
    }),
  );
  assert.match(errorHtml, /role="alert"/);
  assert.match(errorHtml, /SERVICE_UNAVAILABLE/);
  assert.match(errorHtml, /Retry/);
});

test("DashboardPage renders active SMB financial overview for 2026-11 and clean EmptyState for unstarted 2026-08", () => {
  const novHtml = renderWithProviders(
    React.createElement(DashboardPage),
    "2026-11",
  );
  assert.match(novHtml, /November 2026 Financial Overview/);
  assert.match(novHtml, /Monthly Close Status/);
  assert.match(novHtml, /Total Revenue/);
  assert.match(novHtml, /Total Expenses/);
  assert.match(novHtml, /Net Profit \(Provisional\)/);
  assert.match(novHtml, /Closing Bank Balance/);
  assert.match(novHtml, /Items Requiring Your Attention/);
  assert.match(novHtml, /Recent Activity &amp; Audit Log/);
  assert.match(novHtml, /Add Bills, Invoices &amp; Bank Statements/);
  assert.match(novHtml, /Demonstration Fixture · Not Live API Data/);

  const augHtml = renderWithProviders(
    React.createElement(DashboardPage),
    "2026-08",
  );
  assert.match(augHtml, /August 2026 Financial Overview/);
  assert.match(augHtml, /No financial records added for August 2026/);
  assert.match(augHtml, /href="\/documents"/);
});
