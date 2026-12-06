import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import type {
  AuthMeOut,
  DocumentOut,
  TaskOut,
  components,
  paths,
} from "../../../types/api";

describe("OpenAPI generated TypeScript types and freshness check", () => {
  it("contains core Phase 1-6 backend paths and schemas", () => {
    const generatedPath = path.resolve(process.cwd(), "src/types/api.generated.ts");
    expect(existsSync(generatedPath)).toBe(true);

    const content = readFileSync(generatedPath, "utf8");
    expect(content).toContain('"/api/v1/auth/me"');
    expect(content).toContain('"/api/v1/documents"');
    expect(content).toContain('"/api/v1/tasks"');
    expect(content).toContain('"/api/v1/tasks/{task_id}/events"');
    expect(content).toContain('"/api/v1/reviews"');
    expect(content).toContain('"/api/v1/reviews/{review_id}/decide"');

    // Type-level assertions ensuring generated wire types resolve cleanly
    const authSample: AuthMeOut = {
      user_id: "11111111-1111-4111-8111-111111111111",
      organization_id: "22222222-2222-4222-8222-222222222222",
      role: "admin",
      is_active: true,
      email_verified: true,
      is_owner: false,
      profile_completed: true,
      client: {
        id: "22222222-2222-4222-8222-222222222222",
        name: "Demo Client",
        state_code: "29",
        business_type: "pvt_ltd",
        filing_frequency: "monthly",
      },
      authorized_organizations: [
        {
          id: "22222222-2222-4222-8222-222222222222",
          name: "Demo Client",
          state_code: "29",
          business_type: "pvt_ltd",
          filing_frequency: "monthly",
        },
      ],
    };
    const sampleOrgId =
      authSample.organization_id ?? "22222222-2222-4222-8222-222222222222";
    const docSample: DocumentOut = {
      id: "doc-1",
      client_id: sampleOrgId,
      kind: "invoice",
      storage_path: "relay_sanjeet/org/doc-1/inv.pdf",
      status: "uploaded",
    };
    const taskSample: TaskOut = {
      id: "tsk-1",
      organization_id: sampleOrgId,
      type: "monthly_close",
      status: "queued",
      idempotency_key: "key-1",
      created_at: "2026-12-03T10:00:00Z",
    };
    type EventsPath = paths["/api/v1/tasks/{task_id}/events"]["get"];
    type RoleSchema = components["schemas"]["Role"];
    const eventQueryFollow: NonNullable<EventsPath["parameters"]["query"]> = {
      follow: true,
    };
    const adminRole: RoleSchema = "admin";

    expect(docSample.status).toBe("uploaded");
    expect(taskSample.status).toBe("queued");
    expect(eventQueryFollow.follow).toBe(true);
    expect(adminRole).toBe("admin");
  });

  it("passes scripts/gen-api.mjs --check freshness verification against docs/contracts/openapi.json", () => {
    const scriptPath = path.resolve(process.cwd(), "scripts/gen-api.mjs");
    const check = spawnSync(process.execPath, [scriptPath, "--check"], {
      cwd: process.cwd(),
      encoding: "utf8",
    });

    expect(check.error).toBeUndefined();
    expect(check.status).toBe(0);
    expect(check.stdout).toContain("is up to date");
  }, 15_000);
});
