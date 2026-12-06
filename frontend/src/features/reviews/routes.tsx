import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { ReviewDetailPage } from "./ReviewDetailPage";
import { ReviewQueuePage } from "./ReviewQueuePage";
import { ReviewerInvoicePage } from "./ReviewerInvoicePage";

export const featureNav: FeatureNavEntry = {
  id: "reviews",
  label: "Review Queue",
  path: "/reviews",
  group: "governance",
  order: 4,
  allowedRoles: ["reviewer", "admin"],
  badge: "pending_reviews",
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  { path: "/reviews", element: <ReviewQueuePage /> },
  { path: "/reviews/invoices/:invoiceId", element: <ReviewerInvoicePage /> },
  { path: "/reviews/:reviewId", element: <ReviewDetailPage /> },
];
