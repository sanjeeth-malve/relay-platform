import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { AuthRoleProvider, useAuthRole } from "../../../app/roleContext";
import {
  buildAuthHeaders,
  getAuthMe,
  registerAuthTokenProvider,
  setDevRole,
} from "../index";

function AuthRoleProbe() {
  const { role, user, authStatus, authError, isDevOrMockMode, switchDevRole } =
    useAuthRole();
  return (
    <div>
      <div data-testid="role">{role}</div>
      <div data-testid="auth-status">{authStatus}</div>
      <div data-testid="auth-error">{authError ?? "none"}</div>
      <div data-testid="org-id">{user?.organization_id ?? "null"}</div>
      <div data-testid="user-id">{user?.user_id ?? "null"}</div>
      <div data-testid="dev-mode">{String(isDevOrMockMode)}</div>
      <button type="button" onClick={() => switchDevRole("reviewer")}>
        to-reviewer
      </button>
      <button type="button" onClick={() => switchDevRole("admin")}>
        to-admin
      </button>
    </div>
  );
}

function setEnv(env: {
  VITE_API_BASE_URL?: string;
  VITE_USE_MOCKS?: string;
  DEV?: boolean;
}) {
  (
    globalThis as unknown as {
      __RELAY_VITE_ENV__?: typeof env;
    }
  ).__RELAY_VITE_ENV__ = env;
}

describe("Development auth (X-Dev-Role), /auth/me contract, and fail-closed prod boundary", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    registerAuthTokenProvider(() => null);
    setDevRole("client");
    setEnv({
      VITE_API_BASE_URL: "http://localhost:8000",
      VITE_USE_MOCKS: "false",
      DEV: true,
    });
    globalThis.fetch = originalFetch;
  });

  it("buildAuthHeaders sends X-Dev-Role for client, reviewer, and admin only in dev auth mode", async () => {
    setDevRole("admin");
    const devHeaders = await buildAuthHeaders();
    expect(devHeaders.get("X-Dev-Role")).toBe("admin");
    expect(devHeaders.get("Authorization")).toBeNull();

    setEnv({
      VITE_API_BASE_URL: "https://api.relay.example",
      VITE_USE_MOCKS: "false",
      DEV: false,
    });
    const prodHeaders = await buildAuthHeaders();
    expect(prodHeaders.get("X-Dev-Role")).toBeNull();

    registerAuthTokenProvider(() => "supabase-jwt");
    const prodBearerHeaders = await buildAuthHeaders();
    expect(prodBearerHeaders.get("Authorization")).toBe("Bearer supabase-jwt");
    expect(prodBearerHeaders.get("X-Dev-Role")).toBeNull();

    expect(() => setDevRole("superadmin" as "admin")).toThrow();
  });

  it("getAuthMe accepts exact backend AuthMeOut shape without optional display fields", async () => {
    let seenRoleHeader: string | null = null;
    const mockFetch: typeof fetch = async (_input, init) => {
      seenRoleHeader = new Headers(init?.headers).get("X-Dev-Role");
      return new Response(
        JSON.stringify({
          user_id: "11111111-1111-4111-8111-111111111113",
          organization_id: "22222222-2222-4222-8222-222222222222",
          role: "admin",
          client: {
            id: "22222222-2222-4222-8222-222222222222",
            name: "Stub Trader Pvt Ltd",
            gstin: "29AABCS1429B1Z5",
            state_code: "29",
            business_type: "pvt_ltd",
            filing_frequency: "monthly",
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const me = await getAuthMe({
      devRole: "admin",
      useMocksOverride: false,
      baseUrlOverride: "http://localhost:8000",
      fetchFn: mockFetch,
    });

    expect(seenRoleHeader).toBe("admin");
    expect(me.role).toBe("admin");
    expect(me.client?.name).toBe("Stub Trader Pvt Ltd");
    expect(me.display_name).toBeUndefined();
  });

  it("AuthRoleProvider queries /api/v1/auth/me on real dev backend and switches client -> reviewer -> admin", async () => {
    const requestedRoles: Array<string | null> = [];
    const roleIds = {
      client: "11111111-1111-4111-8111-111111111111",
      reviewer: "11111111-1111-4111-8111-111111111112",
      admin: "11111111-1111-4111-8111-111111111113",
    } as const;

    globalThis.fetch = (async (_input, init) => {
      const hdr = (new Headers(init?.headers).get("X-Dev-Role") ??
        "client") as keyof typeof roleIds;
      requestedRoles.push(hdr);
      return new Response(
        JSON.stringify({
          user_id: roleIds[hdr],
          organization_id: "22222222-2222-4222-8222-222222222222",
          role: hdr,
          client: {
            id: "22222222-2222-4222-8222-222222222222",
            name: "Sharma Traders Pvt Ltd",
            gstin: "29AABCS1429B1Z5",
            state_code: "29",
            business_type: "pvt_ltd",
            filing_frequency: "monthly",
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }) as typeof fetch;

    render(
      <AuthRoleProvider>
        <AuthRoleProbe />
      </AuthRoleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent("authenticated");
      expect(screen.getByTestId("user-id")).toHaveTextContent(roleIds.client);
    });

    fireEvent.click(screen.getByText("to-reviewer"));
    await waitFor(() => {
      expect(screen.getByTestId("role")).toHaveTextContent("reviewer");
      expect(screen.getByTestId("user-id")).toHaveTextContent(roleIds.reviewer);
    });

    fireEvent.click(screen.getByText("to-admin"));
    await waitFor(() => {
      expect(screen.getByTestId("role")).toHaveTextContent("admin");
      expect(screen.getByTestId("user-id")).toHaveTextContent(roleIds.admin);
    });

    expect(requestedRoles).toEqual(["client", "reviewer", "admin"]);
  });

  it("fails closed without fabricating mock identities when backend returns 501 AUTH_MODE=prod", async () => {
    setEnv({
      VITE_API_BASE_URL: "http://localhost:8000",
      VITE_USE_MOCKS: "false",
      DEV: false,
    });

    globalThis.fetch = (async () =>
      new Response(
        JSON.stringify({
          error: {
            code: "NOT_IMPLEMENTED",
            message: "JWT verification is not implemented in Phase 0B.",
            details: {},
          },
        }),
        { status: 501, headers: { "Content-Type": "application/json" } },
      )) as typeof fetch;

    render(
      <AuthRoleProvider>
        <AuthRoleProbe />
      </AuthRoleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent(
        "prod_auth_unavailable",
      );
    });
    expect(screen.getByTestId("org-id")).toHaveTextContent("null");
    expect(screen.getByTestId("user-id")).toHaveTextContent("null");
    expect(screen.getByTestId("auth-error")).toHaveTextContent(
      "JWT verification is not implemented",
    );
  });
});
