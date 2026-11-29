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

const { RelayMark } = loadTsxModule(
  path.join(SRC_DIR, "components/RelayMark.tsx"),
);
const { Topbar } = loadTsxModule(path.join(SRC_DIR, "components/Topbar.tsx"));
const { ContextualBar } = loadTsxModule(
  path.join(SRC_DIR, "components/ContextualBar.tsx"),
);
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);

function renderWithAppProviders(route, element) {
  return renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(
        MemoryRouter,
        { initialEntries: [route] },
        element,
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

test("Topbar renders unified RelayMark linking to /app (never /) and marks only active desktop route current", () => {
  const overviewHtml = renderWithAppProviders(
    "/app",
    React.createElement(Topbar, { onOpenCommandPalette: () => {} }),
  );
  const appAnchors = findAllAnchors(overviewHtml, "/app");
  const brandAnchor = appAnchors.find((tag) =>
    tag.includes('aria-label="RELAY Overview"'),
  );
  assert.ok(brandAnchor, "Expected brand anchor linking to /app");
  assert.match(brandAnchor, /viewBox="0 0 20 20"/);
  assert.match(brandAnchor, />RELAY<\/span>/);
  assert.equal(
    findAnchor(overviewHtml, "/"),
    null,
    "Topbar must never route back to public /",
  );

  const overviewNavAnchor = appAnchors.find((tag) =>
    tag.includes("<span>Overview</span>"),
  );
  assert.ok(overviewNavAnchor, "Expected Overview primary nav anchor");
  assert.match(overviewNavAnchor, /aria-current="page"/);

  for (const inactiveHref of ["/team", "/tasks", "/reports"]) {
    const anchor = findAnchor(overviewHtml, inactiveHref);
    assert.ok(anchor, `Expected nav anchor for ${inactiveHref}`);
    assert.doesNotMatch(
      anchor,
      /aria-current="page"/,
      `Inactive nav link ${inactiveHref} must not have aria-current='page'`,
    );
  }
});

test("Topbar mobile drawer includes unified RelayMark and exclusive aria-current semantics", () => {
  const topbarSource = fs.readFileSync(
    path.join(SRC_DIR, "components/Topbar.tsx"),
    "utf8",
  );

  const mobileNavIdx = topbarSource.indexOf('id="mobile-workspace-nav"');
  assert.notEqual(mobileNavIdx, -1, "Expected #mobile-workspace-nav drawer");
  const mobileDrawerSource = topbarSource.slice(mobileNavIdx);

  // Mobile drawer header uses shared RelayMark linked to /app (matching Landing/Login mark)
  assert.ok(
    mobileDrawerSource.includes('to="/app"') &&
      mobileDrawerSource.includes("<RelayMark />"),
    "Mobile drawer header must display shared RelayMark linked to /app",
  );
  assert.equal(
    (topbarSource.match(/<RelayMark\s*\/>/g) ?? []).length >= 2,
    true,
    "Topbar must reuse RelayMark in both desktop header and mobile drawer without duplicating SVG markup",
  );

  // Mobile links bind aria-current explicitly and conditionally
  assert.ok(
    mobileDrawerSource.includes(
      'isMobilePrimaryNavCurrent(\n                    item,\n                    pathname,',
    ) || mobileDrawerSource.includes("isMobilePrimaryNavCurrent("),
  );
  assert.ok(
    mobileDrawerSource.includes("aria-current={isCurrentPage ? \"page\" : undefined}"),
    "Mobile PRIMARY_NAV_ITEMS links must expose aria-current='page' when active",
  );
  assert.ok(
    mobileDrawerSource.includes(
      'to="/approvals"\n                  aria-current={pathname === "/approvals" ? "page" : undefined}',
    ),
    "Mobile Approvals link must expose aria-current='page' on /approvals",
  );
  assert.ok(
    mobileDrawerSource.includes(
      'to={item.path}\n                    aria-current={pathname === item.path ? "page" : undefined}',
    ),
    "Mobile ACCOUNT_MENU_ITEMS links must expose aria-current='page' on active route",
  );

  // Predicate truth table across all routes: exactly one matching active state, inactive = false
  for (const pathname of ["/app", "/team", "/tasks", "/tasks/RLY-104", "/reports", "/reports/RLY-104", "/approvals"]) {
    const activeDesktop = PRIMARY_NAV_ITEMS.filter((item) =>
      isPrimaryNavActive(item, pathname),
    ).map((i) => i.id);
    const activeMobileCurrent = PRIMARY_NAV_ITEMS.filter((item) =>
      isMobilePrimaryNavCurrent(item, pathname),
    ).map((i) => i.id);

    if (pathname === "/app") {
      assert.deepEqual(activeDesktop, ["overview"]);
      assert.deepEqual(activeMobileCurrent, ["overview"]);
    } else if (pathname === "/team") {
      assert.deepEqual(activeDesktop, ["workforce"]);
      assert.deepEqual(activeMobileCurrent, ["workforce"]);
    } else if (pathname.startsWith("/tasks")) {
      assert.deepEqual(activeDesktop, ["activity"]);
      assert.deepEqual(activeMobileCurrent, ["activity"]);
    } else if (pathname.startsWith("/reports")) {
      assert.deepEqual(activeDesktop, ["reports"]);
      assert.deepEqual(activeMobileCurrent, ["reports"]);
    } else if (pathname === "/approvals") {
      assert.deepEqual(activeDesktop, ["activity"]);
      assert.deepEqual(activeMobileCurrent, []);
    }
  }

  // Verify account menu targets keep Overview absent and /login intact
  assert.equal(
    ACCOUNT_MENU_ITEMS.some((item) => item.path === "/"),
    false,
  );
});

test("ContextualBar adds aria-current='page' strictly to active Profile/Settings links", () => {
  const profileHtml = renderWithAppProviders(
    "/profile",
    React.createElement(ContextualBar),
  );
  const profileOnProfile = findAnchor(profileHtml, "/profile");
  const settingsOnProfile = findAnchor(profileHtml, "/settings");
  const teamOnProfile = findAnchor(profileHtml, "/team");
  assert.ok(profileOnProfile && settingsOnProfile && teamOnProfile);
  assert.match(profileOnProfile, /aria-current="page"/);
  assert.doesNotMatch(settingsOnProfile, /aria-current="page"/);
  assert.doesNotMatch(teamOnProfile, /aria-current="page"/);

  const settingsHtml = renderWithAppProviders(
    "/settings",
    React.createElement(ContextualBar),
  );
  const profileOnSettings = findAnchor(settingsHtml, "/profile");
  const settingsOnSettings = findAnchor(settingsHtml, "/settings");
  const teamOnSettings = findAnchor(settingsHtml, "/team");
  assert.ok(profileOnSettings && settingsOnSettings && teamOnSettings);
  assert.match(settingsOnSettings, /aria-current="page"/);
  assert.doesNotMatch(profileOnSettings, /aria-current="page"/);
  assert.doesNotMatch(teamOnSettings, /aria-current="page"/);
});
