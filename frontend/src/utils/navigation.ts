export type PrimaryNavId =
  | "overview"
  | "documents"
  | "bookkeeping"
  | "reviews"
  | "reports";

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
  group: "Operations" | "Account & Audit";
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
    id: "documents",
    label: "Documents",
    path: "/documents",
    matchPrefixes: ["/documents"],
  },
  {
    id: "bookkeeping",
    label: "Bookkeeping",
    path: "/bookkeeping",
    matchPrefixes: ["/bookkeeping"],
  },
  {
    id: "reviews",
    label: "Review Queue",
    path: "/reviews",
    matchPrefixes: ["/reviews", "/approvals"],
  },
  {
    id: "reports",
    label: "Reports",
    path: "/reports",
    matchPrefixes: ["/reports"],
  },
];

export const ACCOUNT_MENU_ITEMS: readonly AccountMenuItem[] = [
  {
    id: "profile",
    label: "Profile",
    description: "User role and session details",
    path: "/profile",
  },
  {
    id: "settings",
    label: "Settings",
    description: "Business profile & interface preferences",
    path: "/settings",
  },
  {
    id: "activity",
    label: "Activity & Audit",
    description: "Monthly close log & simulated actions",
    path: "/activity",
  },
  {
    id: "login",
    label: "Sign in screen",
    description: "Auth not connected yet · Preview shell",
    path: "/login",
  },
];

export const COMMAND_PALETTE_ITEMS: readonly CommandDestinationItem[] = [
  {
    id: "cmd-overview",
    label: "Overview",
    description: "Financial summary, Monthly Close progress, and items needing review",
    path: "/app",
    group: "Operations",
    keywords: ["dashboard", "overview", "home", "profit", "revenue", "monthly close"],
  },
  {
    id: "cmd-upload",
    label: "+ Upload Bills",
    description: "Add purchase bills, sales invoices, or bank statements (Stage 2)",
    path: "/documents",
    group: "Operations",
    keywords: ["upload", "bills", "invoices", "bank statement", "documents", "pdf"],
    shortcutHint: "Primary CTA",
  },
  {
    id: "cmd-bookkeeping",
    label: "Bookkeeping",
    description: "Validated invoices, double-entry ledger, and bank matching (Stage 2)",
    path: "/bookkeeping",
    group: "Operations",
    keywords: ["bookkeeping", "ledger", "transactions", "reconciliation", "gst"],
  },
  {
    id: "cmd-reviews",
    label: "Review Queue",
    description: "Confirm flagged bills, unmatched debits, and categorization calls",
    path: "/reviews",
    group: "Operations",
    keywords: ["review", "approvals", "pending", "flagged", "decisions"],
  },
  {
    id: "cmd-reports",
    label: "Reports",
    description: "Monthly Profit & Loss statement and close summaries (Stage 2)",
    path: "/reports",
    group: "Operations",
    keywords: ["reports", "profit and loss", "p&l", "financial", "statement"],
  },
  {
    id: "cmd-activity",
    label: "Activity & Audit",
    description: "Chronological Monthly Close history and audit log",
    path: "/activity",
    group: "Account & Audit",
    keywords: ["activity", "audit", "history", "tasks", "timeline", "simulated"],
  },
  {
    id: "cmd-profile",
    label: "Profile",
    description: "Account identity, role status, and active organization scope",
    path: "/profile",
    group: "Account & Audit",
    keywords: ["profile", "account", "user", "role"],
  },
  {
    id: "cmd-settings",
    label: "Settings",
    description: "Business details, review thresholds, and accessibility",
    path: "/settings",
    group: "Account & Audit",
    keywords: ["settings", "preferences", "gstin", "motion", "thresholds"],
  },
  {
    id: "cmd-login",
    label: "Sign in",
    description: "Open RELAY authentication screen",
    path: "/login",
    group: "Account & Audit",
    keywords: ["login", "sign in", "auth"],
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
 * Ensures `aria-current="page"` applies to at most one link inside the mobile
 * navigation drawer (where Activity sits alongside PRIMARY_NAV_ITEMS).
 */
export function isMobilePrimaryNavCurrent(
  item: PrimaryNavItem,
  pathname: string,
): boolean {
  return isPrimaryNavActive(item, pathname);
}

export function getBreadcrumbs(pathname: string): string[] {
  if (pathname === "/app") return ["Overview"];
  if (pathname === "/documents") return ["Documents", "Bills & Statements"];
  if (pathname === "/bookkeeping") return ["Bookkeeping", "Ledger & Matching"];
  if (pathname.startsWith("/bookkeeping/")) return ["Bookkeeping", "Detail"];
  if (pathname === "/reviews" || pathname === "/approvals") {
    return ["Review Queue"];
  }
  if (pathname === "/reports") return ["Reports", "Monthly P&L"];
  if (pathname.startsWith("/reports/")) {
    const id = pathname.slice("/reports/".length);
    return ["Reports", id || "Statement"];
  }
  if (pathname === "/activity" || pathname === "/tasks") {
    return ["Activity & Audit"];
  }
  if (pathname.startsWith("/activity/") || pathname.startsWith("/tasks/")) {
    const id = pathname.split("/")[2] ?? "Close Run";
    return ["Activity & Audit", id];
  }
  if (pathname === "/profile") return ["Account", "Profile"];
  if (pathname === "/settings") return ["Account", "Settings"];
  return ["RELAY", "Workspace"];
}
