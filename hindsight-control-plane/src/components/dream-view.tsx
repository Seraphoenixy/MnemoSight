"use client";

import { useState, useEffect, useCallback, useRef } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { useBank } from "@/lib/bank-context";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Spinner } from "@/components/ui/spinner";
import { UnderlineTabs } from "@/components/ui/underline-tabs";
import { Check, Moon, Play, RefreshCw, Wrench, X } from "lucide-react";
import { resolveDataplanePath } from "@/lib/dataplane-route";

interface DreamProposal {
  id: string;
  action_type: string;
  status: string;
  confidence: number;
  source_memory_ids: string[];
  source_snapshot: Array<{
    id: string;
    fact_type: string;
    text: string;
    proof_count?: number;
    scope?: string;
  }>;
  payload: {
    merged_text?: string;
    rule_content?: string;
    content_markdown?: string;
    target_scope?: "global" | "project";
    project_id?: string | null;
    source_quote?: string;
    evidence?: Array<{ claim: string; quotes: Array<{ source_id: string; quote: string }> }>;
    supersession_evidence?: Array<{ old_id: string; old_quote: string; replacement_quote: string }>;
  };
  rationale: string;
  created_at: string | null;
}

interface ManagedSkill {
  id: string;
  slug: string;
  title: string;
  trigger_description: string;
  target_scope: string;
  project_id?: string | null;
  version: number;
  source_memory_ids: string[];
  updated_at: string | null;
}

type DreamTab = "proposals" | "skills";
const PAGE_SIZE = 50;

const ACTION_COLORS: Record<string, string> = {
  MERGE_OBSERVATIONS: "bg-blue-500/15 text-blue-600 dark:text-blue-400",
  SUPERSEDE_AND_PURGE: "bg-amber-500/15 text-amber-600 dark:text-amber-400",
  DECAY_PURGE: "bg-rose-500/15 text-rose-600 dark:text-rose-400",
  PROMOTE_RULE: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400",
  CREATE_SKILL: "bg-violet-500/15 text-violet-600 dark:text-violet-400",
  REFINE_SKILL: "bg-purple-500/15 text-purple-600 dark:text-purple-400",
  DEPRECATE_SKILL: "bg-zinc-500/15 text-zinc-600 dark:text-zinc-400",
};

const ACTION_KEYS = [
  "MERGE_OBSERVATIONS",
  "SUPERSEDE_AND_PURGE",
  "DECAY_PURGE",
  "PROMOTE_RULE",
  "CREATE_SKILL",
  "REFINE_SKILL",
  "DEPRECATE_SKILL",
] as const;

const FACT_TYPE_KEYS = ["world", "experience", "observation"] as const;

export function DreamView() {
  const t = useTranslations("bank.dream");
  const common = useTranslations("common");
  const { currentBank: bankId } = useBank();
  const [activeTab, setActiveTab] = useState<DreamTab>("proposals");
  const [proposals, setProposals] = useState<DreamProposal[]>([]);
  const [skills, setSkills] = useState<ManagedSkill[]>([]);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [operation, setOperation] = useState<{ bankId: string; id: string } | null>(null);
  const running = submitting || operation?.bankId === bankId;
  const [busyId, setBusyId] = useState<string | null>(null);
  const [rejectingAll, setRejectingAll] = useState(false);
  const [selectedActionType, setSelectedActionType] = useState<string>("ALL");
  const [offset, setOffset] = useState(0);
  const [total, setTotal] = useState(0);
  const [actionCounts, setActionCounts] = useState<Record<string, number>>({});
  const loadController = useRef<AbortController | null>(null);

  const loadAll = useCallback(async () => {
    if (!bankId) return;
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    setLoading(true);
    try {
      const encoded = encodeURIComponent(bankId);
      const query = new URLSearchParams({
        status: "pending",
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (selectedActionType !== "ALL") query.set("action_type", selectedActionType);
      const [propRes, skillsRes] = await Promise.all([
        fetch(resolveDataplanePath(`/api/banks/${encoded}/dream/proposals?${query}`), {
          signal: controller.signal,
        }),
        fetch(resolveDataplanePath(`/api/banks/${encoded}/skills?include_all=true`), {
          signal: controller.signal,
        }),
      ]);
      if (!propRes.ok || !skillsRes.ok) throw new Error("Dream data request failed");
      const [page, skillPage] = await Promise.all([propRes.json(), skillsRes.json()]);
      if (controller.signal.aborted) return;
      const count = Number(page.total ?? page.proposals?.length ?? 0);
      setTotal(count);
      setActionCounts(page.action_counts ?? {});
      setProposals(page.proposals ?? []);
      setSkills(skillPage.skills ?? []);
      if (offset > 0 && offset >= count) {
        setOffset(Math.max(0, Math.floor((count - 1) / PAGE_SIZE) * PAGE_SIZE));
      }
    } catch {
      if (!controller.signal.aborted) {
        setProposals([]);
        setSkills([]);
        setActionCounts({});
        setTotal(0);
        toast.error(t("loadError"));
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [bankId, offset, selectedActionType, t]);

  useEffect(() => {
    void loadAll();
    return () => loadController.current?.abort();
  }, [loadAll]);

  useEffect(() => {
    if (!operation || operation.bankId !== bankId) return;
    const controller = new AbortController();
    const url = resolveDataplanePath(
      `/api/banks/${encodeURIComponent(operation.bankId)}/operations/${encodeURIComponent(operation.id)}`
    );
    let timer: ReturnType<typeof setTimeout>;
    async function checkStatus() {
      try {
        const res = await fetch(url, { signal: controller.signal });
        const status = res.ok
          ? (await res.json()).status
          : res.status === 404
            ? "failed"
            : undefined;
        if (controller.signal.aborted) return;
        if (status === "completed" || status === "failed" || status === "cancelled") {
          setOperation(null);
          if (status === "failed") toast.error(t("runError"));
          void loadAll();
          return;
        }
      } catch {
        // A temporary connection error does not resolve the background operation.
      }
      if (!controller.signal.aborted) timer = setTimeout(checkStatus, 3000);
    }
    void checkStatus();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [bankId, operation, loadAll, t]);

  const handleRunDream = async () => {
    if (!bankId) return;
    setSubmitting(true);
    try {
      const res = await fetch(
        resolveDataplanePath(`/api/banks/${encodeURIComponent(bankId)}/dream`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            modes: ["compact", "prune", "promote_rules", "promote_skills"],
            dry_run: false,
            auto_apply_high_confidence: false,
            max_llm_calls: 30,
          }),
        }
      );
      if (!res.ok) throw new Error(t("triggerError"));
      const data = await res.json();
      setOperation({ bankId, id: data.operation_id });
      toast.success(t("triggerSuccess", { opId: data.operation_id?.slice(0, 8) || "" }));
    } catch (e) {
      toast.error((e instanceof Error && e.message) || t("triggerError"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleDecision = async (proposalId: string, action: "apply" | "reject") => {
    if (!bankId) return;
    setBusyId(proposalId);
    try {
      const res = await fetch(
        resolveDataplanePath(`/api/banks/${encodeURIComponent(bankId)}/dream/proposals/${action}`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ proposal_ids: [proposalId] }),
        }
      );
      if (!res.ok) throw new Error(action === "apply" ? t("applyError") : t("rejectError"));
      if (action === "apply" && !(await res.json()).applied?.includes(proposalId)) {
        toast.error(t("applySkipped"));
        void loadAll();
        return;
      }
      toast.success(action === "apply" ? t("applySuccess") : t("rejectSuccess"));
      setProposals((prev) => prev.filter((p) => p.id !== proposalId));
      void loadAll();
    } catch (e) {
      toast.error(
        (e instanceof Error && e.message) ||
          (action === "apply" ? t("applyError") : t("rejectError"))
      );
    } finally {
      setBusyId(null);
    }
  };

  const handleRejectAll = async () => {
    if (!bankId || filteredProposals.length === 0) return;
    const ids = filteredProposals.map((p) => p.id);
    setRejectingAll(true);
    try {
      const res = await fetch(
        resolveDataplanePath(`/api/banks/${encodeURIComponent(bankId)}/dream/proposals/reject`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ proposal_ids: ids }),
        }
      );
      if (!res.ok) throw new Error(t("rejectError"));
      const result = await res.json();
      const idSet = new Set<string>(result.rejected ?? []);
      toast.success(t("rejectAllSuccess", { count: idSet.size }));
      setProposals((prev) => prev.filter((p) => !idSet.has(p.id)));
      void loadAll();
    } catch (e) {
      toast.error((e instanceof Error && e.message) || t("rejectError"));
    } finally {
      setRejectingAll(false);
    }
  };

  const formatActionType = (actionType: string) =>
    (ACTION_KEYS as readonly string[]).includes(actionType)
      ? t(`actions.${actionType}`)
      : actionType;

  const formatFactType = (factType: string) =>
    (FACT_TYPE_KEYS as readonly string[]).includes(factType)
      ? t(`factTypes.${factType}`)
      : factType;

  const filteredProposals = proposals;
  const allCount = Object.values(actionCounts).reduce((sum, count) => sum + count, 0);
  const selectAction = (action: string) => {
    setOffset(0);
    setSelectedActionType(action);
  };

  if (!bankId) return null;

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <h2 className="text-2xl font-bold tracking-tight flex items-center gap-2.5">
            <Moon className="h-6 w-6 text-primary" />
            {t("title")}
          </h2>
          <p className="text-sm text-muted-foreground max-w-2xl">{t("description")}</p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={loadAll} disabled={loading}>
            <RefreshCw className={`h-4 w-4 mr-1.5 ${loading ? "animate-spin" : ""}`} />
            {t("refresh")}
          </Button>
          <Button size="sm" onClick={handleRunDream} disabled={running}>
            {running ? <Spinner className="h-4 w-4 mr-1.5" /> : <Play className="h-4 w-4 mr-1.5" />}
            {t("runNow")}
          </Button>
        </div>
      </div>

      {/* Sub-navigation Tabs */}
      <UnderlineTabs
        value={activeTab}
        onChange={(v) => setActiveTab(v as DreamTab)}
        tabs={[
          { id: "proposals", label: t("tabProposals", { count: allCount }) },
          { id: "skills", label: t("tabSkills", { count: skills.length }) },
        ]}
      />

      {/* Tab 1: Pending Proposals */}
      {activeTab === "proposals" && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-card px-4 py-3">
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                size="sm"
                variant={selectedActionType === "ALL" ? "default" : "outline"}
                className="h-7 px-2.5 text-xs"
                onClick={() => selectAction("ALL")}
              >
                {t("filterAll", { count: allCount })}
              </Button>
              {ACTION_KEYS.map((key) => {
                const count = actionCounts[key] || 0;
                if (count === 0 && selectedActionType !== key) return null;
                return (
                  <Button
                    key={key}
                    size="sm"
                    variant={selectedActionType === key ? "default" : "outline"}
                    className="h-7 px-2.5 text-xs"
                    onClick={() => selectAction(key)}
                  >
                    {formatActionType(key)} ({count})
                  </Button>
                );
              })}
            </div>
            {filteredProposals.length > 0 && (
              <Button
                size="sm"
                variant="outline"
                className="h-7 text-xs"
                disabled={loading || rejectingAll || busyId !== null}
                onClick={handleRejectAll}
              >
                {rejectingAll ? (
                  <Spinner className="h-3.5 w-3.5 mr-1.5" />
                ) : (
                  <X className="h-3.5 w-3.5 mr-1" />
                )}
                {t("rejectAll", { count: filteredProposals.length })}
              </Button>
            )}
          </div>

          {total > PAGE_SIZE && (
            <nav className="flex flex-wrap items-center justify-end gap-2">
              <Button
                size="sm"
                variant="outline"
                disabled={loading || offset === 0}
                onClick={() => setOffset((value) => Math.max(0, value - PAGE_SIZE))}
              >
                {common("back")}
              </Button>
              <span className="text-sm tabular-nums text-muted-foreground">
                {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} / {total}
              </span>
              <Button
                size="sm"
                variant="outline"
                disabled={loading || offset + PAGE_SIZE >= total}
                onClick={() => setOffset((value) => value + PAGE_SIZE)}
              >
                {common("next")}
              </Button>
            </nav>
          )}

          {loading ? (
            <div className="py-12 flex justify-center">
              <Spinner />
            </div>
          ) : filteredProposals.length === 0 ? (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                {t("pendingEmpty")}
              </CardContent>
            </Card>
          ) : (
            <div className="space-y-4">
              {filteredProposals.map((p) => {
                const proposedText =
                  p.payload.merged_text || p.payload.rule_content || p.payload.content_markdown;
                const hasBothCols = p.source_snapshot.length > 0 && Boolean(proposedText);
                return (
                  <Card key={p.id} className="overflow-hidden">
                    <CardHeader className="pb-3 border-b bg-muted/20">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div className="flex flex-wrap items-center gap-2.5">
                          <span
                            className={`inline-flex items-center rounded-md px-2.5 py-0.5 text-xs font-semibold ${ACTION_COLORS[p.action_type] || "bg-muted text-foreground"}`}
                          >
                            {formatActionType(p.action_type)}
                          </span>
                          {p.payload.target_scope && (
                            <span className="break-all text-xs text-muted-foreground">
                              {p.payload.target_scope === "global"
                                ? t("scopeGlobal")
                                : p.payload.project_id || t("scopeProject")}
                            </span>
                          )}
                          <span className="text-xs text-muted-foreground">
                            {t("proposalMeta", {
                              confidence: (p.confidence * 100).toFixed(0),
                              count: p.source_memory_ids.length,
                            })}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          <Button
                            size="sm"
                            variant="outline"
                            disabled={busyId === p.id || rejectingAll}
                            onClick={() => handleDecision(p.id, "reject")}
                          >
                            <X className="h-4 w-4 mr-1" />
                            {t("reject")}
                          </Button>
                          <Button
                            size="sm"
                            disabled={busyId === p.id || rejectingAll}
                            onClick={() => handleDecision(p.id, "apply")}
                          >
                            <Check className="h-4 w-4 mr-1" />
                            {t("approveAndApply")}
                          </Button>
                        </div>
                      </div>
                    </CardHeader>

                    <CardContent className="pt-4 space-y-4">
                      <div className="rounded-md bg-muted/40 border-l-2 border-primary/50 px-3 py-2 text-sm leading-relaxed text-foreground/90">
                        {p.rationale}
                      </div>

                      <div className={hasBothCols ? "grid gap-4 lg:grid-cols-2" : "space-y-4"}>
                        {p.source_snapshot.length > 0 && (
                          <div className="space-y-2">
                            <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                              {t("sourceMemories")}
                            </div>
                            <div className="space-y-2 max-h-72 overflow-y-auto pr-1">
                              {p.source_snapshot.map((s) => (
                                <div
                                  key={s.id}
                                  className="rounded-md border bg-muted/30 p-2.5 text-xs leading-relaxed"
                                >
                                  <span className="inline-block rounded bg-background border px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground mr-1.5">
                                    {formatFactType(s.fact_type)}
                                  </span>
                                  {s.scope?.startsWith("project:") && (
                                    <span className="mr-1.5 break-all text-muted-foreground">
                                      {s.scope.slice("project:".length)}
                                    </span>
                                  )}
                                  <span>{s.text}</span>
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                        {proposedText && (
                          <div className="space-y-2">
                            <div className="text-xs font-semibold uppercase tracking-wide text-primary">
                              {t("proposedOutput")}
                            </div>
                            <div className="rounded-md border border-primary/25 bg-primary/5 p-3 max-h-72 overflow-y-auto">
                              <pre className="text-xs leading-relaxed whitespace-pre-wrap font-sans text-foreground">
                                {proposedText}
                              </pre>
                            </div>
                          </div>
                        )}
                      </div>
                      {(p.payload.evidence?.length ||
                        p.payload.supersession_evidence?.length ||
                        p.payload.source_quote) && (
                        <details className="rounded-md border p-3 text-xs">
                          <summary className="cursor-pointer font-semibold">
                            {t("evidence")}
                          </summary>
                          <div className="mt-2 space-y-3 break-words">
                            {p.payload.source_quote && (
                              <blockquote>{p.payload.source_quote}</blockquote>
                            )}
                            {p.payload.evidence?.map((entry, index) => (
                              <div key={index}>
                                <div className="font-medium">{entry.claim}</div>
                                {entry.quotes?.map(({ source_id, quote }) => (
                                  <blockquote key={source_id} className="text-muted-foreground">
                                    {source_id.slice(0, 8)} · {quote}
                                  </blockquote>
                                ))}
                              </div>
                            ))}
                            {p.payload.supersession_evidence?.map((entry) => (
                              <blockquote key={entry.old_id} className="text-muted-foreground">
                                {entry.old_id.slice(0, 8)} · {entry.old_quote} →{" "}
                                {entry.replacement_quote}
                              </blockquote>
                            ))}
                          </div>
                        </details>
                      )}
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Tab 2: Managed Skills */}
      {activeTab === "skills" && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base flex items-center gap-2">
              <Wrench className="h-4 w-4" />
              {t("skillsTitle", { count: skills.length })}
            </CardTitle>
            <CardDescription>{t("skillsDescription")}</CardDescription>
          </CardHeader>
          <CardContent>
            {skills.length === 0 ? (
              <p className="text-sm text-muted-foreground py-8 text-center">{t("skillsEmpty")}</p>
            ) : (
              <div className="grid gap-4 md:grid-cols-2">
                {skills.map((s) => (
                  <div key={s.id} className="rounded-lg border p-4 space-y-2 bg-card">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="font-semibold text-sm">{s.title}</div>
                        <div className="text-xs font-mono text-muted-foreground mt-0.5">
                          {s.slug}
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <span className="inline-flex items-center rounded-md bg-muted px-2 py-0.5 text-xs font-medium">
                          {s.target_scope === "global"
                            ? t("scopeGlobal")
                            : s.project_id || t("scopeProject")}
                        </span>
                        <span className="inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium">
                          v{s.version}
                        </span>
                      </div>
                    </div>
                    <p className="text-xs leading-relaxed text-muted-foreground">
                      {s.trigger_description}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
