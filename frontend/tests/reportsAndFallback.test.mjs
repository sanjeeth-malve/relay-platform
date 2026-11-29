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
const { MemoryRouter, Route, Routes } = cjsRequire("react-router");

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

const { PlaceholderPage } = loadTsxModule(
  path.join(SRC_DIR, "pages/PlaceholderPage.tsx"),
);
const { ReportsPage } = loadTsxModule(
  path.join(SRC_DIR, "pages/ReportsPage.tsx"),
);
const { ReportDetailPage } = loadTsxModule(
  path.join(SRC_DIR, "pages/ReportDetailPage.tsx"),
);
const { ReportsOverviewBand } = loadTsxModule(
  path.join(SRC_DIR, "components/ReportsOverviewBand.tsx"),
);
const { ReportTableOfContents } = loadTsxModule(
  path.join(SRC_DIR, "components/ReportTableOfContents.tsx"),
);
const { ReportEvidencePanel } = loadTsxModule(
  path.join(SRC_DIR, "components/ReportEvidencePanel.tsx"),
);
const { ReportEditorialBody } = loadTsxModule(
  path.join(SRC_DIR, "components/ReportEditorialBody.tsx"),
);
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);
const { REPORT_DETAILS_MOCK, STANDARD_REPORT_TOC } = loadTsxModule(
  path.join(SRC_DIR, "data/reportsMock.ts"),
);

function renderRoute(initialEntry, routePath, element) {
  return renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(
        MemoryRouter,
        { initialEntries: [initialEntry] },
        React.createElement(
          Routes,
          null,
          React.createElement(Route, { path: routePath, element }),
        ),
      ),
    ),
  );
}

test("PlaceholderPage catch-all fallback shows attempted path, alias recovery CTA, and Warm Chalk workspace recovery links", () => {
  const aliasHtml = renderRoute(
    "/app/profile",
    "*",
    React.createElement(PlaceholderPage, {
      title: "Page Not Found",
      description: "The requested route does not exist in RELAY.",
      routePath: "*",
    }),
  );
  assert.match(aliasHtml, /Route Not Found/);
  assert.match(aliasHtml, /font-display/);
  assert.match(aliasHtml, /\/app\/profile/);
  assert.match(aliasHtml, /href="\/profile"/);
  assert.match(aliasHtml, /Open Profile \(\/profile\)/);
  assert.match(aliasHtml, /href="\/app"/);
  assert.match(aliasHtml, /href="\/reports"/);
  assert.doesNotMatch(aliasHtml, /shell_placeholder|Screen Placeholder/);

  const unknownHtml = renderRoute(
    "/nonexistent-route",
    "*",
    React.createElement(PlaceholderPage, {
      title: "Page Not Found",
      description: "The requested route does not exist in RELAY.",
      routePath: "*",
    }),
  );
  assert.match(unknownHtml, /\/nonexistent-route/);
  assert.doesNotMatch(unknownHtml, /Open Profile/);

  const moduleShellHtml = renderRoute(
    "/custom-module",
    "/custom-module",
    React.createElement(PlaceholderPage, {
      title: "Custom Module",
      description: "Future workspace view.",
      routePath: "/custom-module",
    }),
  );
  assert.match(moduleShellHtml, /Shell Placeholder/);
  assert.match(moduleShellHtml, /\/custom-module/);
});

test("ReportsPage and ReportsOverviewBand render accurate filter summaries, search focus tokens, empty state, and pluralization", () => {
  const zeroRunningHtml = renderToStaticMarkup(
    React.createElement(ReportsOverviewBand, {
      stats: {
        totalDeliverables: 4,
        completedVerifiedCount: 2,
        completedWithGapsCount: 2,
        inProgressPreviewCount: 0,
        totalSourcesChecked: 59,
        totalEntitiesProfiled: 16,
      },
    }),
  );
  assert.match(zeroRunningHtml, /0 running tasks/);

  const filteredEmptyHtml = renderRoute(
    "/reports?status=verified&q=no-matching-vendor",
    "/reports",
    React.createElement(ReportsPage),
  );
  assert.match(filteredEmptyHtml, /focus:ring-focus-ring\/15/);
  assert.match(filteredEmptyHtml, /Active filter: Verified/);
  assert.match(filteredEmptyHtml, /no-matching-vendor/);
  assert.doesNotMatch(filteredEmptyHtml, /Active filter:.*All Workflows/);
  assert.match(filteredEmptyHtml, /No research deliverables match the active filters/);
  assert.match(filteredEmptyHtml, /Reset library filters/);

  const defaultReportsHtml = renderRoute(
    "/reports",
    "/reports",
    React.createElement(ReportsPage),
  );
  assert.match(defaultReportsHtml, /RLY-104/);
  assert.match(defaultReportsHtml, /focus-visible:outline-offset-2 focus-visible:outline-focus-ring/);
});

test("ReportDetailPage opens with All Audited Sources (including unverified gaps), clean Not Found recovery, and semantic Evidence/TOC/Body controls", () => {
  const detailHtml = renderRoute(
    "/reports/RLY-104",
    "/reports/:reportId",
    React.createElement(ReportDetailPage),
  );
  assert.match(detailHtml, /All Audited Sources/);
  assert.match(detailHtml, /7 verified · 2 unverified/);
  assert.match(detailHtml, /Filter Evidence/);
  assert.match(detailHtml, /font-display/);

  const notFoundHtml = renderRoute(
    "/reports/RLY-999",
    "/reports/:reportId",
    React.createElement(ReportDetailPage),
  );
  assert.match(notFoundHtml, /Research report unavailable locally/);
  assert.match(notFoundHtml, /href="\/reports\/RLY-104"/);
  assert.match(notFoundHtml, /href="\/reports\/RLY-095"/);

  const report = REPORT_DETAILS_MOCK["RLY-104"];
  const tocHtml = renderToStaticMarkup(
    React.createElement(ReportTableOfContents, {
      items: STANDARD_REPORT_TOC,
      activeSectionId: "summary",
      onSelectSection: () => {},
      report,
    }),
  );
  assert.match(tocHtml, /Coverage: 99\.1%/);
  assert.match(tocHtml, /Coverage Score/);
  assert.match(tocHtml, /min-h-\[34px\]/);

  const emptyScopedEvidenceHtml = renderToStaticMarkup(
    React.createElement(ReportEvidencePanel, {
      report: {
        ...report,
        citations: report.citations.filter((c) => c.companyId !== "atlan"),
      },
      selectedCompanyId: "atlan",
      selectedCitationId: null,
      onSelectCitation: () => {},
      onClearFilter: () => {},
    }),
  );
  assert.match(
    emptyScopedEvidenceHtml,
    /No direct citations recorded for Atlan/,
  );
  assert.match(emptyScopedEvidenceHtml, /Show all/);

  const emptyGapBodyHtml = renderToStaticMarkup(
    React.createElement(ReportEditorialBody, {
      report: {
        ...report,
        informationGaps: [],
      },
      citationMap: new Map(report.citations.map((c) => [c.id, c])),
      selectedCompanyId: null,
      selectedCitationId: null,
      onSelectCompany: () => {},
      onSelectCitation: () => {},
    }),
  );
  assert.match(
    emptyGapBodyHtml,
    /No open information gaps flagged by the Verification Engine/,
  );
});
