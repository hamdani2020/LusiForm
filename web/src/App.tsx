import { useCallback, useEffect, useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";

import { ApiError } from "@/api/client";
import { fetchMe, type Me } from "@/api/me";
import { AuthProvider } from "@/auth/AuthProvider";
import type { AuthClient } from "@/auth/client";
import { useAuth } from "@/auth/context";
import { AppShell } from "@/components/AppShell";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import { ArchitecturePage } from "@/pages/ArchitecturePage";
import { DiagramPage } from "@/pages/DiagramPage";
import { EstimatePage } from "@/pages/EstimatePage";
import { HandoffPage } from "@/pages/HandoffPage";
import { IntakePage } from "@/pages/IntakePage";
import { ProjectsPage } from "@/pages/ProjectsPage";
import { SandboxAccountsPage } from "@/pages/SandboxAccountsPage";
import { SandboxPage } from "@/pages/SandboxPage";
import { TerraformPage } from "@/pages/TerraformPage";
import { VersionHistoryPage } from "@/pages/VersionHistoryPage";
import { VersionPage } from "@/pages/VersionPage";

type MeState =
  | { status: "loading" }
  | { status: "ready"; me: Me }
  | { status: "forbidden" }
  | { status: "error" };

function SignedIn() {
  const { api, signIn, signOut } = useAuth();
  const [state, setState] = useState<MeState>({ status: "loading" });

  const load = useCallback(async () => {
    setState({ status: "loading" });
    try {
      setState({ status: "ready", me: await fetchMe(api) });
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return signIn(); // session ended
      setState({ status: err instanceof ApiError && err.status === 403 ? "forbidden" : "error" });
    }
  }, [api, signIn]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- initial data load on mount
    void load();
  }, [load]);

  switch (state.status) {
    case "ready":
      return (
        <BrowserRouter>
          <Routes>
            <Route
              path="/"
              element={
                <AppShell me={state.me} onSignOut={signOut} page="Projects">
                  <ProjectsPage />
                </AppShell>
              }
            />
            <Route
              path="/projects/:projectId/intake"
              element={<IntakePage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/projects/:projectId/versions"
              element={<VersionHistoryPage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/projects/:projectId/versions/:versionId"
              element={<VersionPage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/projects/:projectId/versions/:versionId/architecture"
              element={<ArchitecturePage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/projects/:projectId/versions/:versionId/diagram"
              element={<DiagramPage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/projects/:projectId/versions/:versionId/estimate"
              element={<EstimatePage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/projects/:projectId/versions/:versionId/terraform"
              element={<TerraformPage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/projects/:projectId/versions/:versionId/sandbox"
              element={<SandboxPage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/admin/sandbox"
              element={<SandboxAccountsPage me={state.me} onSignOut={signOut} />}
            />
            <Route
              path="/projects/:projectId/versions/:versionId/handoff"
              element={<HandoffPage me={state.me} onSignOut={signOut} />}
            />
            {/* Unknown paths, including the sign-in callback URL, go to the project list. */}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </BrowserRouter>
      );
    case "loading":
      return <StatusCard busy title="Signing you in" body="Loading your account…" />;
    case "forbidden":
      return (
        <StatusCard
          title="Your account can't be used"
          body="Your account is not active, or your partner has been suspended. Ask your partner admin for help."
        >
          <Button variant="outline" onClick={signOut}>
            Sign out
          </Button>
        </StatusCard>
      );
    case "error":
      return (
        <StatusCard title="Something went wrong" body="We couldn't load your account. Please try again.">
          <Button onClick={() => void load()}>Try again</Button>
          <Button variant="outline" onClick={signOut}>
            Sign out
          </Button>
        </StatusCard>
      );
  }
}

interface AppProps {
  client: AuthClient | null;
  redirect?: (url: string) => void;
  fetchImpl?: typeof fetch;
  designPreview?: boolean;
}

export default function App({ client, redirect, fetchImpl, designPreview }: AppProps) {
  // Server data cache. A failed request shows a "Try again" button instead of retrying silently.
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
      }),
  );
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider
        client={client}
        redirect={redirect}
        fetchImpl={fetchImpl}
        designPreview={designPreview}
      >
        <SignedIn />
      </AuthProvider>
    </QueryClientProvider>
  );
}
