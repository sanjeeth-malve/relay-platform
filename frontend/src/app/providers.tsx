import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { MotionPreferenceProvider } from "../context/MotionPreferenceContext";
import { WorkspaceShellProvider } from "../context/WorkspaceShellContext";
import { UserPreferencesSync } from "../hooks/useUserProfile";
import { loadAutoDiscoveredFeatures } from "./featureLoader";
import { AuthRoleProvider } from "./roleContext";

loadAutoDiscoveredFeatures();

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

export function AppProviders({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={queryClient}>
      <MotionPreferenceProvider>
        <WorkspaceShellProvider>
          <AuthRoleProvider>
            <UserPreferencesSync />
            {children}
          </AuthRoleProvider>
        </WorkspaceShellProvider>
      </MotionPreferenceProvider>
    </QueryClientProvider>
  );
}
