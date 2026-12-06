import type { UserRole, WorkspaceType } from "../types/api";
import { getRegisteredFeatures } from "./featureRegistry";

/**
 * Resolve required backend roles for a route pathname.
 * Returns `null` when the route is accessible across all authenticated roles.
 */
export function resolveRequiredRolesForPath(
  pathname: string,
): readonly UserRole[] | null {
  if (pathname === "/reviews" || pathname.startsWith("/reviews/")) {
    return ["reviewer", "admin"];
  }
  if (pathname === "/admin" || pathname.startsWith("/admin/")) {
    return ["admin"];
  }

  const navItems = getRegisteredFeatures().navItems;
  const matched = navItems.find(
    (item) => pathname === item.path || pathname.startsWith(`${item.path}/`),
  );
  if (matched?.allowedRoles && matched.allowedRoles.length > 0) {
    return matched.allowedRoles;
  }
  return null;
}

export function resolveWorkspaceHome(workspace: WorkspaceType): string {
  return workspace === "my_business" ? "/app" : "/reviews";
}

export function isPathAllowedInWorkspace(
  pathname: string,
  targetWorkspace: WorkspaceType,
): boolean {
  const requiredRoles = resolveRequiredRolesForPath(pathname);
  if (!requiredRoles) {
    return true;
  }
  const targetRole: UserRole =
    targetWorkspace === "my_business" ? "client" : "reviewer";
  return requiredRoles.includes(targetRole);
}

/**
 * Determine whether a workspace switch requires navigating away from the
 * current route. Returns `null` when the current route remains valid.
 */
export function resolvePostWorkspaceSwitchPath(
  currentPathname: string,
  targetWorkspace: WorkspaceType,
): string | null {
  if (isPathAllowedInWorkspace(currentPathname, targetWorkspace)) {
    return null;
  }
  return resolveWorkspaceHome(targetWorkspace);
}

/**
 * Map a route's required roles to the single business workspace that satisfies
 * them, or `null` when both or neither business workspace applies.
 */
export function resolveWorkspaceForRequiredRoles(
  requiredRoles: readonly UserRole[] | null,
): WorkspaceType | null {
  if (!requiredRoles || requiredRoles.length === 0) {
    return null;
  }
  const allowsClient = requiredRoles.includes("client");
  const allowsReviewer = requiredRoles.includes("reviewer");
  if (allowsReviewer && !allowsClient) {
    return "review_work";
  }
  if (allowsClient && !allowsReviewer) {
    return "my_business";
  }
  return null;
}
