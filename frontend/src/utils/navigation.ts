export type PrimaryNavId =
  "overview" | "documents" | "bookkeeping" | "reviews" | "reports";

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
    matchPrefixes: ["/reviews"],
  },
  {
    id: "reports",
    label: "Reports",
    path: "/bookkeeping/reports",
    matchPrefixes: ["/bookkeeping/reports"],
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
    label: "Tasks & Workflows",
    description: "Monthly close & GST return execution log",
    path: "/tasks",
  },
  {
    id: "login",
    label: "Sign in screen",
    description: "Authentication & session entry",
    path: "/login",
  },
];

export const COMMAND_PALETTE_ITEMS: readonly CommandDestinationItem[] = [
  {
    id: "cmd-overview",
    label: "Overview",
    description:
      "Bookkeeping & GST Tax Filing progress, periods, and items needing review",
    path: "/app",
    group: "Operations",
    keywords: ["dashboard", "overview", "home", "monthly close", "tax", "gst"],
  },
  {
    id: "cmd-upload",
    label: "+ Upload Bills",
    description: "Upload purchase bills, sales invoices, or bank statements",
    path: "/documents",
    group: "Operations",
    keywords: ["upload", "bills", "invoices", "bank statement", "documents", "pdf"],
    shortcutHint: "Primary CTA",
  },
  {
    id: "cmd-bookkeeping",
    label: "Bookkeeping",
    description: "Validated invoices, double-entry ledger, and bank matching",
    path: "/bookkeeping",
    group: "Operations",
    keywords: [
      "bookkeeping",
      "ledger",
      "transactions",
      "reconciliation",
      "monthly close",
    ],
  },
  {
    id: "cmd-tax",
    label: "GST Tax Filing",
    description:
      "GSTR-1 & GSTR-3B return drafts, GSTR-2B matching, and approval-gated filing",
    path: "/tax",
    group: "Operations",
    keywords: ["tax", "gst", "gstr-1", "gstr-3b", "gstr-2b", "itc", "filing"],
  },
  {
    id: "cmd-reports",
    label: "Financial Statements",
    description: "Profit & Loss, Balance Sheet, Trial Balance, and GST Summary",
    path: "/bookkeeping/reports",
    group: "Operations",
    keywords: ["reports", "profit and loss", "p&l", "balance sheet", "trial balance"],
  },
  {
    id: "cmd-reviews",
    label: "Review Queue",
    description: "Confirm flagged bills, ledger postings, and GST return approvals",
    path: "/reviews",
    group: "Operations",
    keywords: ["review", "approvals", "pending", "flagged", "decisions"],
  },
  {
    id: "cmd-requests",
    label: "Info Requests",
    description: "Respond to missing-document or clarification prompts",
    path: "/requests",
    group: "Operations",
    keywords: ["requests", "clarification", "missing", "documents"],
  },
  {
    id: "cmd-tasks",
    label: "Tasks & Timelines",
    description: "Launch and monitor Monthly Close and GST Return Prep workflows",
    path: "/tasks",
    group: "Account & Audit",
    keywords: ["tasks", "workflows", "timeline", "history", "monthly close", "gst"],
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
    description: "Business details, review policies, and interface preferences",
    path: "/settings",
    group: "Account & Audit",
    keywords: ["settings", "preferences", "gstin", "motion", "thresholds"],
  },
];

export function isPrimaryNavActive(item: PrimaryNavItem, pathname: string): boolean {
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
  if (pathname === "/app" || pathname === "/dashboard") return ["Overview"];
  if (pathname === "/documents") return ["Documents", "Bills & Statements"];
  if (pathname.startsWith("/documents/")) return ["Documents", "Extraction Detail"];
  if (pathname === "/bookkeeping") return ["Bookkeeping", "Ledger & Matching"];
  if (pathname.startsWith("/bookkeeping/")) return ["Bookkeeping", "Workspace"];
  if (pathname === "/tax") return ["GST Tax Filing", "GSTR-1 & GSTR-3B"];
  if (pathname === "/reviews") {
    return ["Review Queue"];
  }
  if (pathname.startsWith("/reviews/")) return ["Review Queue", "Decision"];
  if (pathname === "/requests") return ["Info Requests"];
  if (pathname.startsWith("/requests/")) return ["Info Requests", "Response"];
  if (pathname === "/tasks") {
    return ["Tasks & Workflows"];
  }
  if (pathname.startsWith("/tasks/")) {
    const id = pathname.split("/")[2] ?? "Workflow Run";
    return ["Tasks & Workflows", id];
  }
  if (pathname === "/admin") return ["Admin", "Operations"];
  if (pathname === "/profile") return ["Account", "Profile"];
  if (pathname === "/settings") return ["Account", "Settings"];
  return ["RELAY", "Workspace"];
}
