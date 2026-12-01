import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { DomainPlaceholder } from "../../components/ui/DomainPlaceholder";

export const featureNav: FeatureNavEntry = {
  id: "bookkeeping",
  label: "Books & Reports",
  path: "/bookkeeping",
  group: "services",
  order: 5,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  {
    path: "/bookkeeping",
    element: (
      <DomainPlaceholder
        eyebrow="Service · Bookkeeping & Financial Reports"
        title="Books and Reports"
        description="Validated invoices, bank transaction reconciliation, balanced double-entry ledger journals, and monthly close reports."
        emptyBadge="Phase 2 · Bookkeeping"
        emptyTitle="Ledger entries and reports will appear here"
        emptyDescription="Once Bookkeeping runs on uploaded bills and bank statements, verified invoices, matched transactions, balanced INR ledger journals, and monthly financial statements will be surfaced here."
      />
    ),
  },
];
