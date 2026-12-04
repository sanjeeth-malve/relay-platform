import { Suspense, lazy } from "react";
import { BrowserRouter, Route, Routes } from "react-router";
import { SkeletonRows } from "../components/LoadingSkeleton";
import { AppShell } from "../layouts/AppShell";
import { LandingPage } from "../pages/LandingPage";
import { LoginPage } from "../pages/LoginPage";
import { OAuthCallbackPage } from "../pages/OAuthCallbackPage";
import { OnboardingPage } from "../pages/OnboardingPage";
import { PlaceholderPage } from "../pages/PlaceholderPage";
import { loadAutoDiscoveredFeatures } from "./featureLoader";

const ReportsPage = lazy(() =>
  import("../pages/ReportsPage").then((m) => ({ default: m.ReportsPage })),
);
const ReportDetailPage = lazy(() =>
  import("../pages/ReportDetailPage").then((m) => ({
    default: m.ReportDetailPage,
  })),
);
const ApprovalsPage = lazy(() =>
  import("../pages/ApprovalsPage").then((m) => ({ default: m.ApprovalsPage })),
);
const ProfilePage = lazy(() =>
  import("../pages/ProfilePage").then((m) => ({ default: m.ProfilePage })),
);
const SettingsPage = lazy(() =>
  import("../pages/SettingsPage").then((m) => ({ default: m.SettingsPage })),
);
const WorkspacePage = lazy(() =>
  import("../pages/WorkspacePage").then((m) => ({ default: m.WorkspacePage })),
);
const TeamPage = lazy(() =>
  import("../pages/TeamPage").then((m) => ({ default: m.TeamPage })),
);
const SilkPreviewPage = lazy(() =>
  import("../pages/SilkPreviewPage").then((m) => ({
    default: m.SilkPreviewPage,
  })),
);

function RouteLoader({ label }: { label: string }) {
  return (
    <div className="mx-auto w-full max-w-[1280px]">
      <SkeletonRows rows={4} label={label} />
    </div>
  );
}

export function AppRoutesTree() {
  const discovered = loadAutoDiscoveredFeatures();

  return (
    <Routes>
      {/* Public Surfaces */}
      <Route path="/" element={<LandingPage />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/auth/callback" element={<OAuthCallbackPage />} />
      <Route path="/onboarding" element={<OnboardingPage />} />
      <Route
        path="/silk-preview"
        element={
          <Suspense
            fallback={
              <div
                data-relay-surface="landing"
                className="relay-landing flex min-h-screen w-full items-center justify-center p-6"
              >
                <span className="rl-type-mono">Loading RELAY Silk Preview...</span>
              </div>
            }
          >
            <SilkPreviewPage />
          </Suspense>
        }
      />

      {/* Authenticated Business Operations Application Shell */}
      <Route element={<AppShell />}>
        {discovered.routes.map((route) => (
          <Route key={route.path} path={route.path} element={route.element} />
        ))}

        {/* Preserved Utility & Account Routes */}
        <Route
          path="/activity"
          element={
            <PlaceholderPage
              title="Activity & Audit Trail"
              description="Open individual task timelines under Tasks to stream live agent execution and review events."
              routePath="/activity"
              ownerNote="Live SSE timelines live under /tasks/:taskId"
            />
          }
        />
        <Route
          path="/reports"
          element={
            <Suspense fallback={<RouteLoader label="Loading reports" />}>
              <ReportsPage />
            </Suspense>
          }
        />
        <Route
          path="/reports/:reportId"
          element={
            <Suspense fallback={<RouteLoader label="Loading report detail" />}>
              <ReportDetailPage />
            </Suspense>
          }
        />
        <Route
          path="/approvals"
          element={
            <Suspense fallback={<RouteLoader label="Loading approvals" />}>
              <ApprovalsPage />
            </Suspense>
          }
        />
        <Route
          path="/workspace"
          element={
            <Suspense fallback={<RouteLoader label="Loading workspace" />}>
              <WorkspacePage />
            </Suspense>
          }
        />
        <Route
          path="/team"
          element={
            <Suspense fallback={<RouteLoader label="Loading team" />}>
              <TeamPage />
            </Suspense>
          }
        />
        <Route
          path="/profile"
          element={
            <Suspense fallback={<RouteLoader label="Loading profile" />}>
              <ProfilePage />
            </Suspense>
          }
        />
        <Route
          path="/settings"
          element={
            <Suspense fallback={<RouteLoader label="Loading settings" />}>
              <SettingsPage />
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
  );
}

export function AppRouter() {
  return (
    <BrowserRouter>
      <AppRoutesTree />
    </BrowserRouter>
  );
}
