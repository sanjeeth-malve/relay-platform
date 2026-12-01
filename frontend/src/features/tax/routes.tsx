import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { DomainPlaceholder } from "../../components/ui/DomainPlaceholder";

export const featureNav: FeatureNavEntry = {
  id: "tax",
  label: "Tax (GST)",
  path: "/tax",
  group: "services",
  order: 6,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  {
    path: "/tax",
    element: (
      <DomainPlaceholder
        eyebrow="Service · Goods & Services Tax"
        title="Tax Preparation & GST Returns"
        description="Deterministic CGST/SGST/IGST calculations, ITC eligibility verification, blocked credit flags, and approval-gated GstReturnDraft packages."
        emptyBadge="Phase 3 · Tax"
        emptyTitle="GST return drafts and tax summaries will appear here"
        emptyDescription="After Bookkeeping verifies monthly invoices via LedgerReader, deterministic GST output tax, input tax credit claims, net payable amounts, and simulated GSTR filings will appear here."
      />
    ),
  },
];
