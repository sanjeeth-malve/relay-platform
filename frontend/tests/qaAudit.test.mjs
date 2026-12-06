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
const { QueryClient, QueryClientProvider } = cjsRequire("@tanstack/react-query");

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
    if (specifier.endsWith(".css")) {
      return {};
    }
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

const { LandingPage } = loadTsxModule(path.join(SRC_DIR, "pages/LandingPage.tsx"));
const { LoginPage } = loadTsxModule(path.join(SRC_DIR, "pages/LoginPage.tsx"));
const { SilkPreviewPage } = loadTsxModule(
  path.join(SRC_DIR, "pages/SilkPreviewPage.tsx"),
);
const { DashboardPage } = loadTsxModule(path.join(SRC_DIR, "pages/DashboardPage.tsx"));
const { WorkspacePage } = loadTsxModule(path.join(SRC_DIR, "pages/WorkspacePage.tsx"));
const { MyTasksPage } = loadTsxModule(path.join(SRC_DIR, "pages/MyTasksPage.tsx"));
const { TaskExecutionPage } = loadTsxModule(
  path.join(SRC_DIR, "pages/TaskExecutionPage.tsx"),
);
const { ApprovalsPage } = loadTsxModule(path.join(SRC_DIR, "pages/ApprovalsPage.tsx"));
const { TeamPage } = loadTsxModule(path.join(SRC_DIR, "pages/TeamPage.tsx"));
const { PlaceholderPage } = loadTsxModule(
  path.join(SRC_DIR, "pages/PlaceholderPage.tsx"),
);
const { Topbar } = loadTsxModule(path.join(SRC_DIR, "components/Topbar.tsx"));
const { AppShell } = loadTsxModule(path.join(SRC_DIR, "layouts/AppShell.tsx"));
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);

function renderRoute(initialEntry, routePath, element) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderToStaticMarkup(
    React.createElement(
      QueryClientProvider,
      { client: queryClient },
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
    ),
  );
}

test("All App.tsx routes render cleanly without runtime errors and preserve semantic heading & landmark structure", () => {
  const landingHtml = renderRoute("/", "/", React.createElement(LandingPage));
  assert.match(landingHtml, /data-relay-surface="landing"/);
  assert.match(landingHtml, /<h1[^>]*id="landing-hero-heading"/);
  assert.match(landingHtml, /href="\/login"/);

  const loginHtml = renderRoute("/login", "/login", React.createElement(LoginPage));
  assert.match(loginHtml, /data-relay-surface="landing"/);
  assert.match(loginHtml, /<h1[^>]*id="login-heading"/);
  assert.match(loginHtml, /for="login-email"/);
  assert.match(loginHtml, /for="login-password"/);
  assert.match(loginHtml, /aria-label="Show password"/);

  const silkPreviewHtml = renderRoute(
    "/silk-preview",
    "/silk-preview",
    React.createElement(SilkPreviewPage),
  );
  assert.match(silkPreviewHtml, /RELAY Silk Hero Preview/);
  assert.match(silkPreviewHtml, /aria-label="Preview reduced-motion mode"/);

  const dashboardHtml = renderRoute("/app", "/app", React.createElement(DashboardPage));
  assert.match(dashboardHtml, /<h1[^>]*>.*Financial Overview<\/h1>/);
  assert.match(dashboardHtml, /Monthly Close Status/);
  assert.match(dashboardHtml, /No financial records added for/);
  assert.match(dashboardHtml, /Upload Bills &amp; Statements/);

  const workspaceHtml = renderRoute(
    "/workspace",
    "/workspace",
    React.createElement(WorkspacePage),
  );
  assert.match(workspaceHtml, /<h1[^>]*>AI Workspace<\/h1>/);
  assert.match(workspaceHtml, /for="param-region-trigger"/);
  assert.match(workspaceHtml, /id="param-region-trigger"/);
  assert.match(workspaceHtml, /for="param-entities-trigger"/);
  assert.match(workspaceHtml, /for="param-depth-trigger"/);
  assert.match(workspaceHtml, /for="param-sources-trigger"/);

  const approvalsHtml = renderRoute(
    "/approvals",
    "/approvals",
    React.createElement(ApprovalsPage),
  );
  assert.match(approvalsHtml, /Approvals &amp; Governance/);
  assert.match(approvalsHtml, /focus:ring-focus-ring\/15/);
  assert.match(approvalsHtml, /min-h-\[28px\][^"]*sm:min-h-\[24px\]/);

  const teamHtml = renderRoute("/team", "/team", React.createElement(TeamPage));
  assert.match(
    teamHtml,
    /<h1[^>]*>(Organization Access|Team &amp; Reviewer Invitations)<\/h1>/,
  );
  assert.match(teamHtml, /Team &amp; Access/);

  const documentsFallbackHtml = renderRoute(
    "/app/documents",
    "*",
    React.createElement(PlaceholderPage, {
      title: "Page Not Found",
      description: "The requested route does not exist in RELAY.",
      routePath: "*",
    }),
  );
  assert.match(documentsFallbackHtml, /\/app\/documents/);
  assert.match(documentsFallbackHtml, /href="\/documents"/);
  assert.match(documentsFallbackHtml, /Open Documents \(\/documents\)/);
});

test("MyTasksPage formats active filter summaries honestly and avoids 'All Workflows' empty-state fallback", () => {
  const waitingHtml = renderRoute(
    "/tasks?status=waiting_approval",
    "/tasks",
    React.createElement(MyTasksPage),
  );
  assert.match(waitingHtml, /Active filter: Waiting/);
  assert.doesNotMatch(waitingHtml, /Active filter: waiting_approval/);
  assert.match(waitingHtml, /focus:ring-focus-ring\/15/);

  const source = fs.readFileSync(path.join(SRC_DIR, "pages/MyTasksPage.tsx"), "utf8");
  assert.match(source, /activeFilterSummary \|\| "active filters"/);
  assert.doesNotMatch(
    source,
    /searchQuery\.trim\(\) \|\| workflowFilter \|\| statusFilter/,
  );
});

test("TaskExecutionPage and ExecutionGraph expose accessible focus offsets and >=32px mobile zoom/fit controls", () => {
  const taskHtml = renderRoute(
    "/tasks/RLY-104",
    "/tasks/:taskId",
    React.createElement(TaskExecutionPage),
  );
  assert.match(taskHtml, /RLY-104/);
  assert.match(taskHtml, /aria-label="Mobile graph controls"/);
  assert.match(taskHtml, /h-8 w-8/);
  assert.match(taskHtml, /aria-label="Fit graph to view"[^>]*h-8/);
  assert.match(
    taskHtml,
    /focus-visible:outline-offset-2 focus-visible:outline-focus-ring/,
  );

  const missingTaskHtml = renderRoute(
    "/tasks/RLY-999",
    "/tasks/:taskId",
    React.createElement(TaskExecutionPage),
  );
  assert.match(missingTaskHtml, /Task execution record unavailable locally/);
  assert.match(missingTaskHtml, /Not Found in Mock Registry/);
});

test("Topbar mobile triggers, Team invite form a11y, and shared focus-trap dialog hook meet QA contracts", () => {
  const topbarHtml = renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(
        MemoryRouter,
        { initialEntries: ["/app"] },
        React.createElement(Topbar, { onOpenCommandPalette: () => {} }),
      ),
    ),
  );
  assert.match(topbarHtml, /aria-label="Toggle workspace navigation menu"[^>]*h-10 w-10/);

  const topbarSource = fs.readFileSync(
    path.join(SRC_DIR, "components/Topbar.tsx"),
    "utf8",
  );
  assert.match(topbarSource, /focus-visible:outline-offset-\[-2px\]/);

  const teamSource = fs.readFileSync(path.join(SRC_DIR, "pages/TeamPage.tsx"), "utf8");
  assert.match(teamSource, /htmlFor=\{emailInputId\}/);
  assert.match(teamSource, /id=\{emailInputId\}/);
  assert.match(teamSource, /Reviewer email/);
  assert.match(teamSource, /htmlFor=\{expirySelectId\}/);
  assert.match(teamSource, /id=\{expirySelectId\}/);
  assert.match(teamSource, /isValidEmailAddress/);
  assert.match(teamSource, /role="alert"/);

  // AppShell still enforces horizontal overflow protection across all desktop/mobile widths
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const appShellHtml = renderToStaticMarkup(
    React.createElement(
      QueryClientProvider,
      { client: queryClient },
      React.createElement(
        MotionPreferenceProvider,
        null,
        React.createElement(
          MemoryRouter,
          { initialEntries: ["/app"] },
          React.createElement(AppShell),
        ),
      ),
    ),
  );
  assert.match(appShellHtml, /overflow-x-clip/);

  const trapSource = fs.readFileSync(
    path.join(SRC_DIR, "hooks/useFocusTrapDialog.ts"),
    "utf8",
  );
  assert.match(trapSource, /event\.key === "Escape"/);
  assert.match(trapSource, /event\.key !== "Tab"/);
});
