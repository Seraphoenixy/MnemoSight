"use client";

import React, { useState } from "react";
import { useTranslations } from "next-intl";
import { loginWithPake } from "@/lib/pake-client";
import { sanitizeReturnTo } from "@/lib/base-path";
import { useRouter, useSearchParams } from "@/shims/next-nav";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { LanguageSwitcher } from "@/components/language-switcher";
import { Lock } from "lucide-react";

export function PakeLoginPage({ onAuthenticated }: { onAuthenticated?: () => void }) {
  const t = useTranslations("login");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const router = useRouter();
  const searchParams = useSearchParams();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await loginWithPake(password);
      onAuthenticated?.();
      const target = sanitizeReturnTo(searchParams.get("returnTo"), "/dashboard");
      router.replace(target);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "";
      if (msg === "Invalid password") {
        setError(t("invalidKey"));
      } else {
        setError(msg || t("connectFailed"));
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-dvh bg-background flex items-center justify-center p-4 relative">
      <div className="absolute top-4 right-4">
        <LanguageSwitcher />
      </div>
      <div className="w-full max-w-sm rounded-lg border border-border bg-card p-6 shadow-sm space-y-5">
        <div className="flex items-center gap-2.5">
          <div className="h-9 w-9 rounded-md bg-primary/10 text-primary flex items-center justify-center">
            <Lock className="h-4 w-4" />
          </div>
          <div>
            <h1 className="text-base font-semibold text-foreground">{t("title")}</h1>
            <p className="text-xs text-muted-foreground">{t("description")}</p>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <label htmlFor="pake-password" className="text-xs font-medium text-foreground">
              {t("accessKey")}
            </label>
            <Input
              id="pake-password"
              type="password"
              autoFocus
              required
              minLength={8}
              maxLength={256}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={t("accessKeyPlaceholder")}
              disabled={submitting}
            />
          </div>

          {error && (
            <p
              className="text-xs text-destructive bg-destructive/10 rounded px-2.5 py-1.5"
              role="alert"
            >
              {error}
            </p>
          )}

          <Button type="submit" className="w-full" disabled={submitting || password.length < 8}>
            {submitting ? t("signingIn") : t("signIn")}
          </Button>
        </form>
      </div>
    </div>
  );
}
