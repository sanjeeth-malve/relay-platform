export type PrimaryNavId = "overview" | "workforce" | "activity" | "reports";

export interface PrimaryNavItem {
  id: PrimaryNavId;
  label: string;
  path: string;
  exact?: boolean;
  matchPrefixes?: readonly string[];
}

export interface CommandDestinationItem {
  id: string;
  label: string;
  description: string;
  path: string;
  group: "Workspace" | "Governance & Account";
  keywords: readonly string[];
  shortcutHint?: string;
}

export interface AccountMenuItem {
  id: string;
  label: string;
  description?: string;
  path: string;
}

export const PRIMARY_NAV_ITEMS: readonly PrimaryNavItem[] = [
  { id: "overview", label: "Overview", path: "/app", exact: true },
  {
    id: "workforce",
    label: "Workforce",
    path: "/team",
    matchPrefixes: ["/team"],
  },
  {
    id: "activity",
    label: "Activity",
    path: "/tasks",
    matchPrefixes: ["/tasks", "/approvals"],
  },
  {
    id: "reports",
    label: "Reports",
    path: "/reports",
    matchPrefixes: ["/reports"],
  },
];

export const ACCOUNT_MENU_ITEMS: readonly AccountMenuItem[] = [
  { id: "profile", label: "Profile", path: "/profile" },
  { id: "settings", label: "Settings", path: "/settings" },
  {
    id: "team-admin",
    label: "Team administration",
    path: "/team",
  },
  {
    id: "login",
    label: "Login",
    description: "Sign-in screen (auth not connected)",
    path: "/login",
  },
];

export const COMMAND_PALETTE_ITEMS: readonly CommandDestinationItem[] = [
  {
    id: "cmd-overview",
    label: "Overview",
    description: "Workspace KPI summary, live activity, and quick reviews",
    path: "/app",
    group: "Workspace",
    keywords: ["dashboard", "home", "overview", "metrics", "kpi"],
  },
  {
    id: "cmd-delegate",
    label: "+ Delegate task",
    description: "Open AI Workspace to submit a new research delegation brief",
    path: "/workspace",
    group: "Workspace",
    keywords: ["delegate", "new task", "ai workspace", "brief", "prompt", "create"],
    shortcutHint: "Primary CTA",
  },
  {
    id: "cmd-workforce",
    label: "Workforce",
    description: "Organization members, RBAC authority, and AI workforce units",
    path: "/team",
    group: "Workspace",
    keywords: ["workforce", "team", "members", "agents", "workers", "roles"],
  },
  {
    id: "cmd-activity",
    label: "Activity",
    description: "Monitor active runs, execution history, and task status",
    path: "/tasks",
    group: "Workspace",
    keywords: ["activity", "tasks", "my tasks", "runs", "queue", "history"],
  },
  {
    id: "cmd-reports",
    label: "Reports",
    description: "Verified deliverables, facts vs assessments, and citations",
    path: "/reports",
    group: "Workspace",
    keywords: ["reports", "deliverables", "evidence", "research"],
  },
  {
    id: "cmd-approvals",
    label: "Approvals",
    description: "Human-in-the-loop checkpoints and policy authorization queue",
    path: "/approvals",
    group: "Governance & Account",
    keywords: ["approvals", "pending", "review", "governance", "checkpoint"],
  },
  {
    id: "cmd-profile",
    label: "Profile",
    description: "Personal display details, organization scope, and defaults",
    path: "/profile",
    group: "Governance & Account",
    keywords: ["profile", "account", "organization", "identity"],
  },
  {
    id: "cmd-settings",
    label: "Settings",
    description: "Interface preferences, authorized tools, and policies",
    path: "/settings",
    group: "Governance & Account",
    keywords: ["settings", "preferences", "motion", "tools", "policies"],
  },
  {
    id: "cmd-login",
    label: "Login",
    description: "Navigate to RELAY sign-in screen",
    path: "/login",
    group: "Governance & Account",
    keywords: ["login", "sign in", "auth", "sso"],
  },
];

export function isPrimaryNavActive(
  item: PrimaryNavItem,
  pathname: string,
): boolean {
  if (item.exact) {
    return pathname === item.path;
  }
  if (pathname === item.path) {
    return true;
  }
  return Boolean(
    item.matchPrefixes?.some(
      (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
    ),
  );
}

/**
 * Resolves `aria-current="page"` for mobile drawer workspace links, avoiding
 * duplicate `aria-current` between `Activity` and the sibling `Approvals` link
 * when on `/approvals`.
 */
export function isMobilePrimaryNavCurrent(
  item: PrimaryNavItem,
  pathname: string,
): boolean {
  if (item.id === "activity" && pathname === "/approvals") {
    return false;
  }
  return isPrimaryNavActive(item, pathname);
}

export function getBreadcrumbs(pathname: string): string[] {
  if (pathname === "/app") return ["Overview"];
  if (pathname === "/workspace") return ["AI Delegation"];
  if (pathname === "/tasks") return ["Activity", "My Tasks"];
  if (pathname.startsWith("/tasks/")) {
    const id = pathname.slice("/tasks/".length);
    return ["Activity", id || "Task Execution"];
  }
  if (pathname === "/approvals") return ["Activity", "Approvals"];
  if (pathname === "/reports") return ["Reports", "Deliverables"];
  if (pathname.startsWith("/reports/")) {
    const id = pathname.slice("/reports/".length);
    return ["Reports", id || "Report Detail"];
  }
  if (pathname === "/team") return ["Workforce", "Team & AI Units"];
  if (pathname === "/profile") return ["Account", "Profile"];
  if (pathname === "/settings") return ["Account", "Settings"];
  return ["RELAY", "Not Found"];
}
