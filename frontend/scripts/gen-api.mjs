import { existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(__dirname, "..");
const openapiPath = path.resolve(frontendDir, "../docs/contracts/openapi.json");
const generatedOutPath = path.resolve(frontendDir, "src/types/api.generated.ts");

if (!existsSync(openapiPath)) {
  console.log(
    `[gen:api] ${path.relative(frontendDir, openapiPath)} not found yet; keeping hand-written src/types/api.ts.`,
  );
  process.exit(0);
}

const npxCmd = process.platform === "win32" ? "npx.cmd" : "npx";
const result = spawnSync(
  npxCmd,
  ["openapi-typescript", openapiPath, "-o", generatedOutPath],
  {
    cwd: frontendDir,
    stdio: "inherit",
  },
);

if (result.error) {
  console.error("[gen:api] Failed to invoke openapi-typescript:", result.error);
  process.exit(1);
}

process.exit(result.status ?? 0);
