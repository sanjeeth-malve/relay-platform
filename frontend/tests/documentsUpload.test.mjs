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

const {
  ApiError,
  DOCUMENT_UPLOAD_FIELD,
  getDocumentsServiceAvailability,
  listDocuments,
  uploadDocuments,
} = loadTsxModule(path.join(SRC_DIR, "lib/api/index.ts"));
const { DOCUMENT_KIND_OPTIONS, validateDocumentUploadFile } = loadTsxModule(
  path.join(SRC_DIR, "types/documents.ts"),
);
const { SelectDropdown } = loadTsxModule(
  path.join(SRC_DIR, "components/SelectDropdown.tsx"),
);
const { DocumentsPage } = loadTsxModule(path.join(SRC_DIR, "pages/DocumentsPage.tsx"));
const { WorkspaceShellProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/WorkspaceShellContext.tsx"),
);
const { MotionPreferenceProvider } = loadTsxModule(
  path.join(SRC_DIR, "context/MotionPreferenceContext.tsx"),
);

test("Documents service stays strictly honest when VITE_API_BASE_URL or authentication is unconfigured", async () => {
  const defaultAvail = getDocumentsServiceAvailability();
  assert.equal(defaultAvail.available, false);
  assert.equal(defaultAvail.reasonCode, "api_not_configured");

  const authMissingAvail = getDocumentsServiceAvailability({
    baseUrlOverride: "http://localhost:8000",
    authConfiguredOverride: false,
  });
  assert.equal(authMissingAvail.available, false);
  assert.equal(authMissingAvail.reasonCode, "auth_not_configured");

  const readyAvail = getDocumentsServiceAvailability({
    baseUrlOverride: "http://localhost:8000",
    authConfiguredOverride: true,
  });
  assert.equal(readyAvail.available, true);

  const sampleFile = new File(["pdf-bytes"], "inv-101.pdf", {
    type: "application/pdf",
  });
  await assert.rejects(
    () =>
      uploadDocuments({
        files: [sampleFile],
        kind: "invoice",
      }),
    (err) => err instanceof ApiError && err.code === "API_NOT_CONFIGURED",
  );
});

test("uploadDocuments sends Bearer token, multipart FormData without manual Content-Type, reports progress, and returns server 201 status", async () => {
  const recordedRequests = [];
  const progressSteps = [];

  const mockXhrFactory = () => {
    const req = {
      method: "",
      url: "",
      headers: {},
      body: null,
      status: 201,
      responseText: JSON.stringify({
        id: "doc-uuid-1",
        client_id: "org-uuid-1",
        kind: "bank_statement",
        storage_path: "org-uuid-1/2026-11/hdfc.csv",
        status: "uploaded",
      }),
      upload: { onprogress: null },
      onload: null,
      onerror: null,
      onabort: null,
      open(method, url) {
        req.method = method;
        req.url = url;
      },
      setRequestHeader(name, value) {
        req.headers[name.toLowerCase()] = value;
      },
      send(body) {
        req.body = body;
        recordedRequests.push(req);
        if (typeof req.upload.onprogress === "function") {
          req.upload.onprogress({
            lengthComputable: true,
            loaded: 50,
            total: 100,
          });
        }
        if (typeof req.onload === "function") {
          req.onload();
        }
      },
    };
    return req;
  };

  const file = new File(["date,narration\n2026-11-01,NEFT"], "hdfc-nov.csv", {
    type: "text/csv",
  });

  const result = await uploadDocuments({
    files: [file],
    kind: "bank_statement",
    accessToken: "jwt-token-sample",
    baseUrlOverride: "http://127.0.0.1:8000/",
    useMocksOverride: false,
    onProgress: (pct) => progressSteps.push(pct),
    createXhr: mockXhrFactory,
  });

  assert.equal(recordedRequests.length, 1);
  const sent = recordedRequests[0];
  assert.equal(sent.method, "POST");
  assert.equal(sent.url, "http://127.0.0.1:8000/api/v1/documents");
  assert.equal(sent.headers.authorization, "Bearer jwt-token-sample");
  assert.equal(
    sent.headers["content-type"],
    undefined,
    "Browser must generate multipart boundary; never set Content-Type manually",
  );
  assert.ok(sent.body instanceof FormData);
  assert.equal(sent.body.get("kind"), "bank_statement");
  assert.equal(sent.body.getAll(DOCUMENT_UPLOAD_FIELD).length, 1);
  assert.equal(DOCUMENT_UPLOAD_FIELD, "file");
  assert.deepEqual(progressSteps, [50, 100]);

  assert.equal(result.length, 1);
  assert.equal(result[0].status, "uploaded");
  assert.equal(result[0].kind, "bank_statement");
});

test("uploadDocuments maps 401, 403, 413, 422, and 503 responses into ApiError cleanly", async () => {
  const sampleFile = new File(["x"], "bill.jpg", { type: "image/jpeg" });

  for (const [status, expectedCode] of [
    [401, "UNAUTHORIZED"],
    [403, "FORBIDDEN"],
    [413, "PAYLOAD_TOO_LARGE"],
    [422, "VALIDATION_ERROR"],
    [503, "SERVICE_UNAVAILABLE"],
  ]) {
    await assert.rejects(
      () =>
        uploadDocuments({
          files: [sampleFile],
          kind: "invoice",
          accessToken: "tok",
          baseUrlOverride: "http://127.0.0.1:8000",
          useMocksOverride: false,
          createXhr: () => ({
            upload: {},
            status,
            responseText: "",
            open() {},
            setRequestHeader() {},
            send() {
              this.onload?.();
            },
          }),
        }),
      (err) =>
        err instanceof ApiError && err.status === status && err.code === expectedCode,
    );
  }
});

test("listDocuments queries /api/v1/documents with Bearer auth and optional filters", async () => {
  let calledUrl = "";
  let calledAuth = "";

  const page = await listDocuments(
    {
      limit: 25,
      offset: 0,
      kind: "invoice",
    },
    {
      accessToken: "secret-bearer",
      baseUrlOverride: "http://localhost:8000",
      useMocksOverride: false,
      fetchFn: async (url, init) => {
        calledUrl = String(url);
        calledAuth = new Headers(init?.headers).get("Authorization") ?? "";
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "doc-1",
                client_id: "org-1",
                kind: "invoice",
                storage_path: "org-1/bill.pdf",
                status: "processing",
              },
            ],
            total: 1,
            limit: 25,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      },
    },
  );

  assert.equal(
    calledUrl,
    "http://localhost:8000/api/v1/documents?limit=25&offset=0&kind=invoice",
  );
  assert.equal(calledAuth, "Bearer secret-bearer");
  assert.equal(page.items.length, 1);
  assert.equal(page.items[0].status, "processing");
});

test("DocumentsPage renders documented kind options, dropzone, mobile camera picker, honest unavailable state, and status legend", () => {
  const html = renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(
        WorkspaceShellProvider,
        null,
        React.createElement(
          MemoryRouter,
          { initialEntries: ["/documents"] },
          React.createElement(DocumentsPage),
        ),
      ),
    ),
  );

  assert.match(html, /Documents — Bills, Invoices &amp; Bank Statements/);
  assert.match(html, /Backend upload service is not connected in this environment/);
  assert.match(html, /Invoice or Bill \(invoice\)/);
  assert.match(html, /Browse files/);
  assert.match(html, /Capture bill photo/);
  assert.match(html, /capture="environment"/);
  assert.match(html, /Selected Files \(Local Queue\)/);
  assert.match(html, /Uploaded Documents/);
  assert.match(html, /Uploaded document history unavailable/);
  assert.match(html, /Document Processing States/);
  assert.match(html, /Selected locally/);
  assert.match(html, /uploaded/);
  assert.match(html, /processing/);
  assert.match(html, /processed/);
  assert.match(html, /failed/);

  assert.deepEqual(
    DOCUMENT_KIND_OPTIONS.map((opt) => opt.kind),
    ["invoice", "bank_statement", "other"],
  );
  assert.equal(
    DOCUMENT_KIND_OPTIONS.some((opt) => opt.kind === "policy" || opt.kind === "resume"),
    false,
    "Legacy out-of-scope document kinds (policy, resume) must not be offered",
  );
  assert.doesNotMatch(html, /Policy \(policy\)|Resume \(resume\)/i);

  const documentsPageSource = fs.readFileSync(
    path.join(SRC_DIR, "pages/DocumentsPage.tsx"),
    "utf8",
  );
  assert.match(documentsPageSource, /Active · Bookkeeping/);
  assert.match(documentsPageSource, /Other & Upcoming Services/);

  // SelectDropdown must remain backwards-compatible with optionMeta without breaking SSR
  const closedGroupedSelect = renderToStaticMarkup(
    React.createElement(
      MotionPreferenceProvider,
      null,
      React.createElement(SelectDropdown, {
        id: "test-kind-select",
        label: "Document kind",
        value: "Invoice or Bill (invoice)",
        options: DOCUMENT_KIND_OPTIONS.map((opt) => opt.label),
        optionMeta: {
          "Invoice or Bill (invoice)": {
            groupLabelBefore: "Active · Bookkeeping",
          },
          "Other Supporting Record (other)": {
            dividerBefore: true,
            groupLabelBefore: "Other & Upcoming Services",
          },
        },
        onChange: () => {},
        fullWidth: true,
      }),
    ),
  );
  assert.match(closedGroupedSelect, /Invoice or Bill \(invoice\)/);
});

test("Unsupported document kinds and invalid upload files are rejected cleanly", async () => {
  const sampleFile = new File(["pdf-bytes"], "unsupported.pdf", {
    type: "application/pdf",
  });

  // Unsupported document kinds (e.g. legacy policy/resume) must be rejected with 422 VALIDATION_ERROR by POST /api/v1/documents
  for (const unsupportedKind of ["policy", "resume"]) {
    await assert.rejects(
      () =>
        uploadDocuments({
          files: [sampleFile],
          kind: unsupportedKind,
          accessToken: "tok",
          baseUrlOverride: "http://127.0.0.1:8000",
          useMocksOverride: false,
          createXhr: () => ({
            upload: {},
            status: 422,
            responseText: JSON.stringify({
              error: {
                code: "VALIDATION_ERROR",
                message: `Unsupported document kind '${unsupportedKind}'. Allowed: invoice, bank_statement, other.`,
              },
            }),
            open() {},
            setRequestHeader() {},
            send() {
              this.onload?.();
            },
          }),
        }),
      (err) =>
        err instanceof ApiError && err.status === 422 && err.code === "VALIDATION_ERROR",
    );
  }

  // Unsupported file extensions and empty files are rejected locally before network upload
  const badExtFile = new File(["notes"], "notes.txt", { type: "text/plain" });
  const badExtError = validateDocumentUploadFile(badExtFile);
  assert.ok(badExtError && /unsupported extension/i.test(badExtError));

  const emptyFile = new File([], "empty.pdf", { type: "application/pdf" });
  const emptyError = validateDocumentUploadFile(emptyFile);
  assert.ok(emptyError && /empty/i.test(emptyError));

  const validPdf = new File(["%PDF-1.4"], "gst-invoice.pdf", {
    type: "application/pdf",
  });
  assert.equal(validateDocumentUploadFile(validPdf), null);
});
