import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import prettier from "prettier";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(__dirname, "..");
const openapiPath = path.resolve(frontendDir, "../docs/contracts/openapi.json");
const generatedOutPath = path.resolve(frontendDir, "src/types/api.generated.ts");
const openapiCliPath = path.resolve(
  frontendDir,
  "node_modules/openapi-typescript/bin/cli.js",
);
const prettierConfigPath = path.resolve(frontendDir, ".prettierrc");

const isCheckMode = process.argv.includes("--check");

function normalizeLf(value) {
  return value.replace(/\r\n/g, "\n");
}

if (!existsSync(openapiPath)) {
  const relOpenapi = path.relative(frontendDir, openapiPath);
  if (isCheckMode) {
    console.error(`[gen:api:check] Required OpenAPI spec not found at ${relOpenapi}.`);
    process.exit(1);
  }
  console.log(
    `[gen:api] ${relOpenapi} not found yet; keeping hand-written src/types/api.ts.`,
  );
  process.exit(0);
}

if (!existsSync(openapiCliPath)) {
  console.error(
    "[gen:api] openapi-typescript CLI was not found in node_modules. Run `npm ci` inside frontend/ first.",
  );
  process.exit(1);
}

const result = spawnSync(
  process.execPath,
  [openapiCliPath, openapiPath, "--alphabetize"],
  {
    cwd: frontendDir,
    encoding: "utf8",
    maxBuffer: 25 * 1024 * 1024,
  },
);

if (result.error) {
  console.error("[gen:api] Failed to invoke openapi-typescript:", result.error);
  process.exit(1);
}

if (result.status !== 0) {
  if (result.stderr) {
    process.stderr.write(result.stderr);
  }
  process.exit(result.status ?? 1);
}

const rawGenerated = result.stdout ?? "";
const headerBanner = [
  "/**",
  " * Auto-generated from ../docs/contracts/openapi.json via `npm run gen:api`.",
  " * Do not hand-edit this file; update backend contracts and regenerate.",
  " */",
  "",
].join("\n");

const prettierConfig = (await prettier.resolveConfig(prettierConfigPath)) ?? {
  semi: true,
  singleQuote: false,
  trailingComma: "all",
  printWidth: 90,
  endOfLine: "auto",
};

const formatted = normalizeLf(
  await prettier.format(`${headerBanner}${normalizeLf(rawGenerated)}`, {
    ...prettierConfig,
    filepath: generatedOutPath,
  }),
);

if (isCheckMode) {
  if (!existsSync(generatedOutPath)) {
    console.error(
      "[gen:api:check] src/types/api.generated.ts does not exist. Run `npm run gen:api` inside frontend/.",
    );
    process.exit(1);
  }
  const existing = normalizeLf(readFileSync(generatedOutPath, "utf8"));
  if (existing !== formatted) {
    console.error(
      "[gen:api:check] src/types/api.generated.ts is out of date relative to ../docs/contracts/openapi.json. Run `npm run gen:api` inside frontend/.",
    );
    process.exit(1);
  }
  console.log("[gen:api:check] src/types/api.generated.ts is up to date.");
  process.exit(0);
}

writeFileSync(generatedOutPath, formatted, "utf8");
console.log(
  `[gen:api] Wrote ${path.relative(frontendDir, generatedOutPath)} from ${path.relative(frontendDir, openapiPath)}.`,
);
