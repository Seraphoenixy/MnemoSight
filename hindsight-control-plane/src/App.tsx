"use client";

import React, { lazy, Suspense, useEffect, useState } from "react";
import { NextIntlClientProvider } from "@/shims/next-intl";
import { usePathname, useRouter } from "@/shims/next-nav";
import { BankProvider } from "@/lib/bank-context";
import { FeaturesProvider } from "@/lib/features-context";
import { ThemeProvider } from "@/lib/theme-context";
import { Toaster } from "@/components/ui/sonner";
import { Spinner } from "@/components/ui/spinner";
import { getPakeSession, type PakeSessionStatus } from "@/lib/pake-client";
import { PakeLoginPage } from "@/pages/login-page";

const DashboardPage = lazy(() =>
  import("@/pages/dashboard-page").then((module) => ({ default: module.DashboardPage }))
);
const BankPage = lazy(() => import("@/pages/memory-bank-page"));
const WorkingRulesView = lazy(() =>
  import("@/components/working-rules-view").then((module) => ({ default: module.WorkingRulesView }))
);
const KnowledgeBanksPage = lazy(() => import("@/pages/knowledge-banks-page"));
const KnowledgeBankDetailPage = lazy(() => import("@/pages/knowledge-bank-page"));
const SettingsPage = lazy(() =>
  import("@/pages/settings-page").then((module) => ({ default: module.SettingsPage }))
);

function PageLoading() {
  return (
    <div className="min-h-dvh bg-background flex items-center justify-center">
      <Spinner className="h-6 w-6 text-muted-foreground" />
    </div>
  );
}

function SessionGate() {
  const pathname = usePathname();
  const router = useRouter();
  const [session, setSession] = useState<PakeSessionStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const isLogin = pathname === "/login";

  useEffect(() => {
    let cancelled = false;
    void getPakeSession()
      .then((status) => {
        if (cancelled) return;
        setSession(status);
        setError(null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setSession(null);
        setError(err instanceof Error ? err.message : "Unable to verify the UI session.");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (session?.pake_enabled && !session.authenticated && !isLogin) {
      router.replace(`/login?returnTo=${encodeURIComponent(pathname || "/dashboard")}`);
    }
  }, [session, isLogin, pathname, router]);

  if (error) {
    return (
      <div className="min-h-dvh flex flex-col items-center justify-center gap-4 p-6">
        <p role="alert">{error}</p>
        <button type="button" className="underline" onClick={() => window.location.reload()}>
          Retry
        </button>
      </div>
    );
  }
  if (!session) {
    return <PageLoading />;
  }
  if (isLogin && session.pake_enabled) {
    return (
      <PakeLoginPage
        onAuthenticated={() => setSession({ pake_enabled: true, authenticated: true })}
      />
    );
  }
  if (!session.authenticated) return null;

  return (
    <BankProvider>
      <FeaturesProvider pakeEnabled={session.pake_enabled}>
        <Suspense fallback={<PageLoading />}>
          <RouteContent />
        </Suspense>
      </FeaturesProvider>
    </BankProvider>
  );
}

function RouteContent() {
  const pathname = usePathname();
  if (pathname === "/" || pathname === "/dashboard" || pathname === "/banks") {
    return <DashboardPage />;
  }
  if (pathname.startsWith("/banks/")) {
    return <BankPage />;
  }
  if (pathname === "/working-rules" || pathname.startsWith("/working-rules/")) {
    return <WorkingRulesView />;
  }
  if (pathname === "/knowledge-banks") {
    return <KnowledgeBanksPage />;
  }
  if (pathname.startsWith("/knowledge-banks/")) {
    return <KnowledgeBankDetailPage />;
  }
  if (pathname === "/settings" || pathname === "/local") {
    return <SettingsPage />;
  }

  return <DashboardPage />;
}

export function App() {
  return (
    <ThemeProvider>
      <NextIntlClientProvider>
        <SessionGate />
        <Toaster />
      </NextIntlClientProvider>
    </ThemeProvider>
  );
}
