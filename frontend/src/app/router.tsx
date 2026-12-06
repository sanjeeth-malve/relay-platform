import { Suspense, lazy } from "react";
import { BrowserRouter, Route, Routes } from "react-router";
import { SkeletonRows } from "../components/LoadingSkeleton";
import { AppShell } from "../layouts/AppShell";
import { LandingPage } from "../pages/LandingPage";
import { LoginPage } from "../pages/LoginPage";
import { OAuthCallbackPage } from "../pages/OAuthCallbackPage";
import { InvitationAcceptPage } from "../pages/InvitationAcceptPage";
import { OnboardingPage } from "../pages/OnboardingPage";
import { PlaceholderPage } from "../pages/PlaceholderPage";
import { loadAutoDiscoveredFeatures } from "./featureLoader";

const ProfilePage = lazy(() =>
  import("../pages/ProfilePage").then((m) => ({ default: m.ProfilePage })),
);
const SettingsPage = lazy(() =>
  import("../pages/SettingsPage").then((m) => ({ default: m.SettingsPage })),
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
      <Route path="/invitations/accept" element={<InvitationAcceptPage />} />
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

        {/* Preserved Account Routes */}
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
