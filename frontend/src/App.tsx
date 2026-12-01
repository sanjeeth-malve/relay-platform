import { Suspense, lazy } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Route, Routes } from "react-router";
import { SkeletonRows } from "./components/LoadingSkeleton";
import { MotionPreferenceProvider } from "./context/MotionPreferenceContext";
import { AppShell } from "./layouts/AppShell";
import { DashboardPage } from "./pages/DashboardPage";
import { LandingPage } from "./pages/LandingPage";
import { LoginPage } from "./pages/LoginPage";
import { PlaceholderPage } from "./pages/PlaceholderPage";
import { getAutoDiscoveredFeatureRoutes } from "./utils/featureRoutes";

const TaskExecutionPage = lazy(() =>
  import("./pages/TaskExecutionPage").then((module) => ({
    default: module.TaskExecutionPage,
  })),
);

const DocumentsPage = lazy(() =>
  import("./pages/DocumentsPage").then((module) => ({
    default: module.DocumentsPage,
  })),
);

const MyTasksPage = lazy(() =>
  import("./pages/MyTasksPage").then((module) => ({
    default: module.MyTasksPage,
  })),
);

const ReportDetailPage = lazy(() =>
  import("./pages/ReportDetailPage").then((module) => ({
    default: module.ReportDetailPage,
  })),
);

const ApprovalsPage = lazy(() =>
  import("./pages/ApprovalsPage").then((module) => ({
    default: module.ApprovalsPage,
  })),
);

const ProfilePage = lazy(() =>
  import("./pages/ProfilePage").then((module) => ({
    default: module.ProfilePage,
  })),
);

const SettingsPage = lazy(() =>
  import("./pages/SettingsPage").then((module) => ({
    default: module.SettingsPage,
  })),
);

const SilkPreviewPage = lazy(() =>
  import("./pages/SilkPreviewPage").then((module) => ({
    default: module.SilkPreviewPage,
  })),
);

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

const autoDiscoveredFeatureRoutes = getAutoDiscoveredFeatureRoutes();

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <MotionPreferenceProvider>
        <BrowserRouter>
          <Routes>
            {/* Public Marketing & Authentication Surfaces */}
            <Route path="/" element={<LandingPage />} />
            <Route path="/login" element={<LoginPage />} />
            <Route
              path="/silk-preview"
              element={
                <Suspense
                  fallback={
                    <div
                      data-relay-surface="landing"
                      className="relay-landing flex min-h-screen w-full items-center justify-center p-6"
                    >
                      <span className="rl-type-mono">
                        Loading RELAY Silk Hero Preview...
                      </span>
                    </div>
                  }
                >
                  <SilkPreviewPage />
                </Suspense>
              }
            />

            {/* Authenticated Business Operations Application Shell */}
            <Route element={<AppShell />}>
              <Route path="/app" element={<DashboardPage />} />

              {/* Merge-safe feature routes (e.g., features/bookkeeping/) */}
              {autoDiscoveredFeatureRoutes.map((featureRoute) => (
                <Route
                  key={featureRoute.path}
                  path={featureRoute.path}
                  element={featureRoute.element}
                />
              ))}

              {/* Document Upload & Stage 2 Module Placeholders */}
              <Route
                path="/documents"
                element={
                  <Suspense
                    fallback={
                      <div className="mx-auto w-full max-w-[1280px]">
                        <SkeletonRows rows={4} label="Loading documents" />
                      </div>
                    }
                  >
                    <DocumentsPage />
                  </Suspense>
                }
              />
              <Route
                path="/bookkeeping"
                element={
                  <PlaceholderPage
                    title="Bookkeeping & Bank Reconciliation"
                    description="Validated supplier/sales invoices, double-entry journal ledger, and bank transaction matching for Monthly Close."
                    routePath="/bookkeeping"
                    ownerNote="Phase 2 · Lead Feature Module (features/bookkeeping/)"
                  />
                }
              />
              <Route
                path="/reviews"
                element={
                  <PlaceholderPage
                    title="Review Queue"
                    description="Human-in-the-loop confirmation queue for low-confidence bills, duplicate alerts, and unmatched debits >= ₹5,000."
                    routePath="/reviews"
                    ownerNote="Stage 2 · HITL Decision Flow"
                  />
                }
              />
              <Route
                path="/reports"
                element={
                  <PlaceholderPage
                    title="Monthly Financial Reports"
                    description="Monthly Profit & Loss statements and close summaries built from verified ledger entries."
                    routePath="/reports"
                    ownerNote="Stage 2 · P&L & Close Summary"
                  />
                }
              />
              <Route
                path="/activity"
                element={
                  <PlaceholderPage
                    title="Activity & Audit Trail"
                    description="Live Monthly Close progress timeline (authenticated fetch SSE), immutable audit events, and simulated action records."
                    routePath="/activity"
                    ownerNote="Stage 2 · SSE Timeline & Audit Log"
                  />
                }
              />

              {/* Account & Settings */}
              <Route
                path="/profile"
                element={
                  <Suspense
                    fallback={
                      <div className="mx-auto w-full max-w-[820px]">
                        <SkeletonRows rows={3} label="Loading profile" />
                      </div>
                    }
                  >
                    <ProfilePage />
                  </Suspense>
                }
              />
              <Route
                path="/settings"
                element={
                  <Suspense
                    fallback={
                      <div className="mx-auto w-full max-w-[820px]">
                        <SkeletonRows rows={3} label="Loading business settings" />
                      </div>
                    }
                  >
                    <SettingsPage />
                  </Suspense>
                }
              />

              {/* Preserved Existing Sub-Routes */}
              <Route
                path="/tasks"
                element={
                  <Suspense
                    fallback={
                      <div className="mx-auto w-full max-w-[1280px]">
                        <SkeletonRows rows={4} label="Loading activity list" />
                      </div>
                    }
                  >
                    <MyTasksPage />
                  </Suspense>
                }
              />
              <Route
                path="/tasks/:taskId"
                element={
                  <Suspense
                    fallback={
                      <div className="mx-auto w-full max-w-[1440px]">
                        <SkeletonRows rows={4} label="Loading task detail" />
                      </div>
                    }
                  >
                    <TaskExecutionPage />
                  </Suspense>
                }
              />
              <Route
                path="/reports/:reportId"
                element={
                  <Suspense
                    fallback={
                      <div className="mx-auto w-full max-w-[1440px]">
                        <SkeletonRows rows={4} label="Loading report detail" />
                      </div>
                    }
                  >
                    <ReportDetailPage />
                  </Suspense>
                }
              />
              <Route
                path="/approvals"
                element={
                  <Suspense
                    fallback={
                      <div className="mx-auto w-full max-w-[1440px]">
                        <SkeletonRows rows={4} label="Loading approvals queue" />
                      </div>
                    }
                  >
                    <ApprovalsPage />
                  </Suspense>
                }
              />

              <Route
                path="*"
                element={
                  <PlaceholderPage
                    title="Page Not Found"
                    description="The requested route does not exist in RELAY."
                    routePath="*"
                  />
                }
              />
            </Route>
          </Routes>
        </BrowserRouter>
      </MotionPreferenceProvider>
    </QueryClientProvider>
  );
}

export default App;
