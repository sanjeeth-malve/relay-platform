import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  ACCOUNT_MENU_ITEMS,
  PRIMARY_NAV_ITEMS,
  isMobilePrimaryNavCurrent,
  isPrimaryNavActive,
} from "../src/utils/navigation.ts";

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

const { RelayMark } = loadTsxModule(path.join(SRC_DIR, "components/RelayMark.tsx"));
const { ExpandableSidebar, MobileSidebarDrawer } = loadTsxModule(
  path.join(SRC_DIR, "components/shell/ExpandableSidebar.tsx"),
);
const { WorkspaceHeader } = loadTsxModule(
  path.join(SRC_DIR, "components/shell/WorkspaceHeader.tsx"),
);
const { ContextualBar } = loadTsxModule(
  path.join(SRC_DIR, "components/ContextualBar.tsx"),
);
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);
const { WorkspaceShellProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/WorkspaceShellContext.tsx"),
);
const { collectDiscoveredFeatures } = loadTsxModule(
  path.join(SRC_DIR, "app/featureRegistry.ts"),
);

const DISCOVERED_NAV = collectDiscoveredFeatures({
  "../features/dashboard/routes.tsx": loadTsxModule(
    path.join(SRC_DIR, "features/dashboard/routes.tsx"),
  ),
  "../features/documents/routes.tsx": loadTsxModule(
    path.join(SRC_DIR, "features/documents/routes.tsx"),
  ),
  "../features/tasks/routes.tsx": loadTsxModule(
    path.join(SRC_DIR, "features/tasks/routes.tsx"),
  ),
  "../features/requests/routes.tsx": loadTsxModule(
    path.join(SRC_DIR, "features/requests/routes.tsx"),
  ),
  "../features/reviews/routes.tsx": loadTsxModule(
    path.join(SRC_DIR, "features/reviews/routes.tsx"),
  ),
  "../features/bookkeeping/routes.tsx": loadTsxModule(
    path.join(SRC_DIR, "features/bookkeeping/routes.tsx"),
  ),
  "../features/tax/routes.tsx": loadTsxModule(
    path.join(SRC_DIR, "features/tax/routes.tsx"),
  ),
  "../features/admin/routes.tsx": loadTsxModule(
    path.join(SRC_DIR, "features/admin/routes.tsx"),
  ),
});

function renderWithAppProviders(route, element) {
  return renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(
        WorkspaceShellProvider,
        null,
        React.createElement(MemoryRouter, { initialEntries: [route] }, element),
      ),
    ),
  );
}

test("Shared RelayMark renders geometric 2x2 SVG mark and editorial wordmark matching public brand", () => {
  const html = renderToStaticMarkup(React.createElement(RelayMark));
  assert.match(html, /viewBox="0 0 20 20"/);
  assert.equal((html.match(/<rect\b/g) ?? []).length, 4);
  assert.match(html, /#364739/);
  assert.match(html, /#788B78/);
  assert.match(html, /#252720/);
  assert.match(html, /font-serif[^>]*font-medium[^>]*tracking-\[-0\.015em\][^>]*>RELAY</);

  const iconOnlyHtml = renderToStaticMarkup(
    React.createElement(RelayMark, { showWordmark: false }),
  );
  assert.doesNotMatch(iconOnlyHtml, />RELAY</);
});

function findAnchor(html, href) {
  const anchors = html.match(/<a\b[^>]*>.*?<\/a>/gs) ?? [];
  return anchors.find((tag) => tag.includes(`href="${href}"`)) ?? null;
}

function findAllAnchors(html, href) {
  const anchors = html.match(/<a\b[^>]*>.*?<\/a>/gs) ?? [];
  return anchors.filter((tag) => tag.includes(`href="${href}"`));
}

test("ExpandableSidebar and WorkspaceHeader render RelayMark linking to /app, two-domain nav items, and accessible aria-current state", () => {
  const sidebarHtml = renderWithAppProviders(
    "/app",
    React.createElement(ExpandableSidebar, {
      navItems: DISCOVERED_NAV.navItems,
      pathname: "/app",
    }),
  );

  const appAnchors = findAllAnchors(sidebarHtml, "/app");
  const brandAnchor = appAnchors.find((tag) =>
    tag.includes('aria-label="RELAY Overview"'),
  );
  assert.ok(brandAnchor, "Expected brand anchor linking to /app");
  assert.match(brandAnchor, /viewBox="0 0 20 20"/);
  assert.match(brandAnchor, />RELAY<\/span>/);
  assert.equal(
    findAnchor(sidebarHtml, "/"),
    null,
    "ExpandableSidebar must never route back to public /",
  );

  const dashboardAnchor = appAnchors.find((tag) =>
    tag.includes('aria-label="Dashboard"'),
  );
  assert.ok(dashboardAnchor, "Expected Dashboard primary nav anchor");
  assert.match(dashboardAnchor, /aria-current="page"/);

  for (const activeForClient of [
    "/documents",
    "/tasks",
    "/requests",
    "/bookkeeping",
    "/tax",
  ]) {
    const anchor = findAnchor(sidebarHtml, activeForClient);
    assert.ok(anchor, `Expected nav anchor for ${activeForClient}`);
    assert.doesNotMatch(
      anchor,
      /aria-current="page"/,
      `Inactive nav link ${activeForClient} must not have aria-current='page'`,
    );
  }

  for (const removedHref of ["/compliance", "/claims", "/hiring", "/support"]) {
    assert.equal(
      findAnchor(sidebarHtml, removedHref),
      null,
      `Removed domain link ${removedHref} must not render in ExpandableSidebar`,
    );
  }

  assert.match(sidebarHtml, /aria-controls="workspace-sidebar-nav"/);
  assert.match(sidebarHtml, /aria-label="Profile"/);
  assert.match(sidebarHtml, /aria-label="Settings"/);

  const headerHtml = renderWithAppProviders(
    "/app",
    React.createElement(WorkspaceHeader, {
      isMobileDrawerOpen: false,
      onOpenMobileDrawer: () => {},
      onOpenCommandPalette: () => {},
      commandButtonRef: { current: null },
    }),
  );
  assert.match(headerHtml, /aria-label="Toggle workspace navigation menu"/);
  assert.match(headerHtml, /aria-controls="mobile-sidebar-drawer"/);
  assert.match(headerHtml, /aria-label="Open command search \(Ctrl\+K\)"/);
  assert.match(headerHtml, /aria-label="Upload Bills"/);
});

test("MobileSidebarDrawer and navigation helpers preserve RelayMark, two-domain active route matching, and dialog accessibility", () => {
  const drawerHtml = renderWithAppProviders(
    "/tax",
    React.createElement(MobileSidebarDrawer, {
      isOpen: true,
      navItems: DISCOVERED_NAV.navItems,
      pathname: "/tax",
      drawerRef: { current: null },
      closeButtonRef: { current: null },
      onClose: () => {},
    }),
  );

  assert.match(drawerHtml, /id="mobile-sidebar-drawer"/);
  assert.match(drawerHtml, /role="dialog"/);
  assert.match(drawerHtml, /aria-modal="true"/);
  assert.match(drawerHtml, /aria-label="Close workspace navigation menu"/);

  const taxAnchor = findAnchor(drawerHtml, "/tax");
  assert.ok(taxAnchor, "Expected /tax anchor inside mobile drawer");
  assert.match(taxAnchor, /aria-current="page"/);

  const brandAnchor = findAnchor(drawerHtml, "/app");
  assert.ok(brandAnchor, "Expected /app RelayMark link in mobile drawer");
  assert.match(brandAnchor, /viewBox="0 0 20 20"/);

  // Predicate truth table across active two-domain workspace routes
  for (const pathname of [
    "/app",
    "/documents",
    "/bookkeeping",
    "/bookkeeping/reports",
    "/reviews",
    "/tasks",
  ]) {
    const activeDesktop = PRIMARY_NAV_ITEMS.filter((item) =>
      isPrimaryNavActive(item, pathname),
    ).map((i) => i.id);
    const activeMobileCurrent = PRIMARY_NAV_ITEMS.filter((item) =>
      isMobilePrimaryNavCurrent(item, pathname),
    ).map((i) => i.id);

    if (pathname === "/app") {
      assert.deepEqual(activeDesktop, ["overview"]);
      assert.deepEqual(activeMobileCurrent, ["overview"]);
    } else if (pathname === "/documents") {
      assert.deepEqual(activeDesktop, ["documents"]);
      assert.deepEqual(activeMobileCurrent, ["documents"]);
    } else if (pathname === "/bookkeeping") {
      assert.deepEqual(activeDesktop, ["bookkeeping"]);
      assert.deepEqual(activeMobileCurrent, ["bookkeeping"]);
    } else if (pathname === "/bookkeeping/reports") {
      assert.deepEqual(activeDesktop, ["bookkeeping", "reports"]);
      assert.deepEqual(activeMobileCurrent, ["bookkeeping", "reports"]);
    } else if (pathname === "/reviews") {
      assert.deepEqual(activeDesktop, ["reviews"]);
      assert.deepEqual(activeMobileCurrent, ["reviews"]);
    } else if (pathname === "/tasks") {
      assert.deepEqual(activeDesktop, []);
      assert.deepEqual(activeMobileCurrent, []);
    }
  }

  // Verify account menu targets keep Overview absent and /login intact
  assert.equal(
    ACCOUNT_MENU_ITEMS.some((item) => item.path === "/"),
    false,
  );
});

test("ContextualBar renders business identity, accounting period selector, and Audit Log link on authenticated routes only", () => {
  const appBarHtml = renderWithAppProviders("/app", React.createElement(ContextualBar));
  assert.match(appBarHtml, /Aarav Industrial Supplies Pvt\. Ltd\./);
  assert.match(appBarHtml, /GSTIN 29AABCA4812D1Z9/);
  assert.match(appBarHtml, /id="shell-accounting-period-trigger"/);
  assert.match(appBarHtml, /Nov 2026 \(2026-11\)/);
  assert.ok(findAnchor(appBarHtml, "/activity"));

  const publicLandingBar = renderWithAppProviders(
    "/",
    React.createElement(ContextualBar),
  );
  assert.equal(publicLandingBar, "");

  const loginBar = renderWithAppProviders("/login", React.createElement(ContextualBar));
  assert.equal(loginBar, "");
});
