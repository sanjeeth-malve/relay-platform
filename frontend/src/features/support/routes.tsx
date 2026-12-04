import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { DomainPlaceholder } from "../../components/ui/DomainPlaceholder";

export const featureNav: FeatureNavEntry = {
  id: "support",
  label: "Support",
  path: "/support",
  group: "services",
  order: 10,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  {
    path: "/support",
    element: (
      <DomainPlaceholder
        eyebrow="Service · Client Support & Escalations"
        title="Customer Support"
        description="Client-record-grounded inquiry handling with deterministic escalation to human review for refunds, disputes, complaints, or ungrounded answers."
        emptyBadge="Phase 6 · Support"
        emptyTitle="Support inquiries and escalated threads will appear here"
        emptyDescription="Grounded support responses drafted from verified business records, automatic escalation dossiers, and simulated email/WhatsApp replies will appear here."
      />
    ),
  },
];
