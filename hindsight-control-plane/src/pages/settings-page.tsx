"use client";

import { redirectOnExpiredSession } from "@/lib/pake-client";
import React, { useEffect, useState } from "react";
import { toast } from "sonner";
import { BankSelector } from "@/components/bank-selector";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Spinner } from "@/components/ui/spinner";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import {
  Bot,
  CheckCircle2,
  Cpu,
  Download,
  HardDriveDownload,
  Info,
  RotateCcw,
  Save,
  Sliders,
  Trash2,
} from "lucide-react";

interface DownloadProgress {
  model: string;
  status: "idle" | "downloading" | "done" | "error";
  downloaded_bytes: number;
  total_bytes: number | null;
  percent: number | null;
  error: string | null;
  local_models?: LocalModelInfo[];
}

interface LocalModelInfo {
  name: string;
  mode: "llm" | "embedding" | "reranking";
  filename: string;
  repo_id: string;
  ctx: number;
  dimensions: number | null;
  downloaded: boolean;
  size_mb: number | null;
}

interface ServerSettingsPayload {
  env_file: string;
  gguf_dir: string;
  database_url_summary: string;
  values: Record<string, string>;
  secrets_set: Record<string, boolean>;
  llm_status?: {
    provider: string;
    model: string;
    requires_api_key: boolean;
    api_key_set: boolean;
    configured: boolean;
  };
  llm_providers: string[];
  provider_default_models: Record<string, string>;
  embeddings_providers: string[];
  reranker_providers: string[];
  local_models: LocalModelInfo[];
  restart_required?: boolean;
}

export function SettingsPage() {
  const [data, setData] = useState<ServerSettingsPayload | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [downloadProgress, setDownloadProgress] = useState<DownloadProgress | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [testingLlm, setTestingLlm] = useState(false);
  const [llmTestResult, setLlmTestResult] = useState<{
    ok: boolean;
    provider?: string;
    model?: string;
    latency_ms?: number;
    error?: string;
  } | null>(null);
  const [restartBanner, setRestartBanner] = useState(false);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const res = await fetch("/v1/default/server-settings", {
          credentials: "same-origin",
          cache: "no-store",
        });
        redirectOnExpiredSession(res);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const payload = (await res.json()) as ServerSettingsPayload;
        if (!cancelled) {
          setData(payload);
          setForm(payload.values);
        }
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "Failed to load server settings");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const setField = (key: string, val: string) => {
    setForm((prev) => ({ ...prev, [key]: val }));
  };

  const handleLlmProviderChange = (provider: string) => {
    const defaultModel = data?.provider_default_models?.[provider] || "";
    setForm((prev) => {
      const clearManagedBaseUrl =
        provider !== "openai" && prev.HINDSIGHT_API_LLM_BASE_URL === "llamacpp://managed";
      return {
        ...prev,
        HINDSIGHT_API_LLM_PROVIDER: provider,
        HINDSIGHT_API_LLM_MODEL: defaultModel || prev.HINDSIGHT_API_LLM_MODEL || "",
        ...(clearManagedBaseUrl ? { HINDSIGHT_API_LLM_BASE_URL: "" } : {}),
      };
    });
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    try {
      const res = await fetch("/v1/default/server-settings", {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values: form }),
      });
      redirectOnExpiredSession(res);
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error((err as { detail?: string }).detail || `HTTP ${res.status}`);
      }
      const updated = (await res.json()) as ServerSettingsPayload;
      setData(updated);
      setForm(updated.values);
      setLlmTestResult(null);
      setRestartBanner(Boolean(updated.restart_required));
      toast.success("已保存到服务端 .env 配置");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const handleDownloadModel = async (modelName: string) => {
    setDownloading(modelName);
    setDownloadProgress({
      model: modelName,
      status: "downloading",
      downloaded_bytes: 0,
      total_bytes: null,
      percent: null,
      error: null,
    });
    try {
      const res = await fetch("/v1/default/server-settings/download-model", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: modelName }),
      });
      redirectOnExpiredSession(res);
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error((err as { detail?: string }).detail || `HTTP ${res.status}`);
      }
      const body = (await res.json()) as {
        model: string;
        status: string;
        size_mb?: number;
        progress?: DownloadProgress;
        local_models: LocalModelInfo[];
      };
      if (body.status === "done") {
        setData((prev) => (prev ? { ...prev, local_models: body.local_models } : prev));
        toast.success(`模型 ${body.model} 已就绪（${body.size_mb ?? 0} MB）`);
        setDownloading(null);
        setDownloadProgress(null);
        return;
      }
      if (body.progress) setDownloadProgress(body.progress);

      while (true) {
        await new Promise((r) => setTimeout(r, 700));
        const progRes = await fetch(
          `/v1/default/server-settings/download-progress?model=${encodeURIComponent(modelName)}`,
          { credentials: "same-origin", cache: "no-store" }
        );
        redirectOnExpiredSession(progRes);
        if (!progRes.ok) {
          throw new Error(`HTTP ${progRes.status}`);
        }
        const prog = (await progRes.json()) as DownloadProgress;
        setDownloadProgress(prog);
        if (prog.status === "done") {
          if (prog.local_models) {
            setData((prev) => (prev ? { ...prev, local_models: prog.local_models! } : prev));
          }
          const mb = (prog.downloaded_bytes / (1024 * 1024)).toFixed(1);
          toast.success(`模型 ${prog.model} 下载完成（${mb} MB）`);
          break;
        }
        if (prog.status === "error") {
          throw new Error(prog.error || "模型下载失败");
        }
        if (prog.status === "idle") {
          break;
        }
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "模型下载失败");
    } finally {
      setDownloading(null);
      setDownloadProgress(null);
    }
  };

  const handleDeleteModel = async (modelName: string) => {
    setDeleting(modelName);
    try {
      const res = await fetch(
        `/v1/default/server-settings/models/${encodeURIComponent(modelName)}`,
        {
          method: "DELETE",
          credentials: "same-origin",
        }
      );
      redirectOnExpiredSession(res);
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error((err as { detail?: string }).detail || `HTTP ${res.status}`);
      }
      const body = (await res.json()) as { deleted: string; local_models: LocalModelInfo[] };
      setData((prev) => (prev ? { ...prev, local_models: body.local_models } : prev));
      if (downloading === modelName) {
        setDownloading(null);
        setDownloadProgress(null);
      }
      toast.success(`已删除模型 ${body.deleted}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "删除模型失败");
    } finally {
      setDeleting(null);
    }
  };

  const handleTestLlm = async () => {
    setTestingLlm(true);
    setLlmTestResult(null);
    try {
      const res = await fetch("/v1/default/server-settings/test-llm", {
        method: "POST",
        credentials: "same-origin",
      });
      redirectOnExpiredSession(res);
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error((err as { detail?: string }).detail || `HTTP ${res.status}`);
      }
      const body = (await res.json()) as {
        ok: boolean;
        provider?: string;
        model?: string;
        latency_ms?: number;
        error?: string;
      };
      setLlmTestResult(body);
      if (body.ok) {
        toast.success(`LLM 连通正常（${body.provider} / ${body.model}，${body.latency_ms} ms）`);
      } else {
        toast.error(`LLM 连接失败：${body.error || "未知错误"}`);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "测试失败";
      setLlmTestResult({ ok: false, error: msg });
      toast.error(msg);
    } finally {
      setTestingLlm(false);
    }
  };

  const handleRestartApi = async () => {
    setRestarting(true);
    try {
      const res = await fetch("/v1/default/server-settings/restart", {
        method: "POST",
        credentials: "same-origin",
      });
      redirectOnExpiredSession(res);
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error((err as { detail?: string }).detail || `HTTP ${res.status}`);
      }
      toast.info("正在重启 API 服务，请稍候...");

      const deadline = Date.now() + 45_000;
      await new Promise((r) => setTimeout(r, 1200));
      let recovered = false;
      while (Date.now() < deadline) {
        try {
          const healthRes = await fetch("/health", { cache: "no-store" });
          if (healthRes.ok) {
            recovered = true;
            break;
          }
        } catch {
          // Server is restarting; keep polling.
        }
        await new Promise((r) => setTimeout(r, 1000));
      }

      if (!recovered) {
        toast.error("等待 API 恢复超时，请检查后台日志或手动启动");
        return;
      }

      const refreshRes = await fetch("/v1/default/server-settings", {
        credentials: "same-origin",
        cache: "no-store",
      });
      redirectOnExpiredSession(refreshRes);
      if (refreshRes.ok) {
        const payload = (await refreshRes.json()) as ServerSettingsPayload;
        setData(payload);
        setForm(payload.values);
      }
      setRestartBanner(false);
      toast.success("API 服务已重启并应用最新配置");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "重启失败");
    } finally {
      setRestarting(false);
    }
  };

  const handleUsePreset = (m: LocalModelInfo) => {
    if (m.mode === "llm") {
      setForm((prev) => ({
        ...prev,
        HINDSIGHT_API_LLM_PROVIDER: "openai",
        HINDSIGHT_API_LLM_BASE_URL: "llamacpp://managed",
        HINDSIGHT_API_LLM_MODEL: m.name,
      }));
      toast.info(`已选中 LLM 预设：托管 llama.cpp / ${m.name}（请点击保存配置）`);
    } else if (m.mode === "embedding") {
      setForm((prev) => ({
        ...prev,
        HINDSIGHT_API_EMBEDDINGS_PROVIDER: "local",
        HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL: m.name,
      }));
      toast.info(`已选中 Embedding 预设：local / ${m.name}（请点击保存配置）`);
    } else {
      setForm((prev) => ({
        ...prev,
        HINDSIGHT_API_RERANKER_PROVIDER: "local",
        HINDSIGHT_API_RERANKER_LOCAL_MODEL: m.name,
      }));
      toast.info(`已选中 Reranker 预设：local / ${m.name}（请点击保存配置）`);
    }
  };

  const llmModels = data?.local_models.filter((m) => m.mode === "llm") ?? [];
  const embeddingModels = data?.local_models.filter((m) => m.mode === "embedding") ?? [];
  const rerankerModels = data?.local_models.filter((m) => m.mode === "reranking") ?? [];

  return (
    <div className="min-h-dvh bg-background flex flex-col">
      <BankSelector />
      <main className="max-w-4xl w-full mx-auto px-4 sm:px-6 py-8 space-y-6">
        <div className="flex items-center justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-foreground">系统设置</h1>
            <p className="text-sm text-muted-foreground mt-1">
              管理服务端全局 LLM、llama.cpp、向量化（Embeddings）、重排（Reranker）与本地模型下载。
            </p>
          </div>
          <Button type="submit" form="server-settings-form" disabled={saving || loading}>
            <Save className="h-4 w-4 mr-2" />
            {saving ? "保存中..." : "保存配置"}
          </Button>
        </div>

        {restartBanner && (
          <Alert>
            <Info className="h-4 w-4" />
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 w-full">
              <div>
                <AlertTitle>配置已写入 .env</AlertTitle>
                <AlertDescription>
                  核心模型、llama.cpp 或连接池变更需重启 API 服务后生效。
                </AlertDescription>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="shrink-0"
                disabled={restarting}
                onClick={handleRestartApi}
              >
                <RotateCcw className={`h-3.5 w-3.5 mr-1.5 ${restarting ? "animate-spin" : ""}`} />
                {restarting ? "正在重启..." : "立即重启 API"}
              </Button>
            </div>
          </Alert>
        )}

        {loading || !data ? (
          <div className="flex items-center justify-center py-16">
            <Spinner className="h-6 w-6 text-muted-foreground" />
          </div>
        ) : (
          <form id="server-settings-form" onSubmit={handleSave} className="space-y-6">
            <Card>
              <CardHeader className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div>
                  <CardTitle className="flex items-center gap-2 text-base">
                    <Bot className="h-4 w-4" />
                    默认 LLM 模型
                  </CardTitle>
                  <CardDescription>
                    用于事实提取、心智模型整理、Dream 与 Reflect 推理。
                  </CardDescription>
                </div>
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  {llmTestResult ? (
                    llmTestResult.ok ? (
                      <span className="inline-flex items-center rounded-md border border-emerald-600/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-600">
                        <CheckCircle2 className="h-3.5 w-3.5 mr-1.5" />
                        连通正常 ({llmTestResult.latency_ms} ms)
                      </span>
                    ) : (
                      <span className="inline-flex items-center rounded-md border border-destructive/40 bg-destructive/10 px-2.5 py-1 text-xs font-medium text-destructive">
                        连接失败
                      </span>
                    )
                  ) : data.llm_status ? (
                    !data.llm_status.configured ? (
                      <span className="inline-flex items-center rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-xs font-medium text-amber-600">
                        未配置 API Key
                      </span>
                    ) : data.llm_status.requires_api_key ? (
                      <span className="inline-flex items-center rounded-md border border-emerald-600/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-600">
                        <CheckCircle2 className="h-3.5 w-3.5 mr-1.5" />
                        已配置 ({data.llm_status.provider} / {data.llm_status.model})
                      </span>
                    ) : (
                      <span className="inline-flex items-center rounded-md border border-border bg-secondary/50 px-2.5 py-1 text-xs font-medium text-muted-foreground">
                        免密模式 ({data.llm_status.provider} / {data.llm_status.model})
                      </span>
                    )
                  ) : null}
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={testingLlm}
                    onClick={handleTestLlm}
                  >
                    {testingLlm ? "测试中..." : "测试连接"}
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                {llmTestResult && !llmTestResult.ok && llmTestResult.error && (
                  <Alert variant="destructive">
                    <AlertTitle>LLM 连接测试失败</AlertTitle>
                    <AlertDescription className="text-xs break-all">
                      {llmTestResult.error}
                    </AlertDescription>
                  </Alert>
                )}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div className="space-y-1.5">
                    <Label htmlFor="llm-provider">生成协议</Label>
                    <select
                      id="llm-provider"
                      className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                      value={form.HINDSIGHT_API_LLM_PROVIDER || ""}
                      onChange={(e) => handleLlmProviderChange(e.target.value)}
                    >
                      {form.HINDSIGHT_API_LLM_PROVIDER &&
                        !data.llm_providers.includes(form.HINDSIGHT_API_LLM_PROVIDER) && (
                          <option value={form.HINDSIGHT_API_LLM_PROVIDER} disabled>
                            当前配置：{form.HINDSIGHT_API_LLM_PROVIDER}
                          </option>
                        )}
                      {data.llm_providers.map((p) => (
                        <option key={p} value={p}>
                          {p === "openai"
                            ? "OpenAI Chat Completions"
                            : p === "openai-responses"
                              ? "OpenAI Responses"
                              : "Anthropic Messages"}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="llm-model">Model</Label>
                    <Input
                      id="llm-model"
                      value={form.HINDSIGHT_API_LLM_MODEL || ""}
                      onChange={(e) => setField("HINDSIGHT_API_LLM_MODEL", e.target.value)}
                      placeholder="gpt-5-nano"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="llm-base-url">Base URL（可选）</Label>
                    <Input
                      id="llm-base-url"
                      value={form.HINDSIGHT_API_LLM_BASE_URL || ""}
                      onChange={(e) => setField("HINDSIGHT_API_LLM_BASE_URL", e.target.value)}
                      placeholder="https://api.openai.com/v1"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="llm-api-key">API Key（留原掩码则保持不变）</Label>
                    <Input
                      id="llm-api-key"
                      type="password"
                      value={form.HINDSIGHT_API_LLM_API_KEY || ""}
                      onChange={(e) => setField("HINDSIGHT_API_LLM_API_KEY", e.target.value)}
                      placeholder={data.secrets_set.HINDSIGHT_API_LLM_API_KEY ? "已配置" : "sk-..."}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="llm-conc">全局 LLM 并发</Label>
                    <Input
                      id="llm-conc"
                      type="number"
                      min={1}
                      value={form.HINDSIGHT_API_LLM_MAX_CONCURRENT || "2"}
                      onChange={(e) => setField("HINDSIGHT_API_LLM_MAX_CONCURRENT", e.target.value)}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="retain-conc">Retain LLM 并发</Label>
                    <Input
                      id="retain-conc"
                      type="number"
                      min={1}
                      value={form.HINDSIGHT_API_RETAIN_LLM_MAX_CONCURRENT || "1"}
                      onChange={(e) =>
                        setField("HINDSIGHT_API_RETAIN_LLM_MAX_CONCURRENT", e.target.value)
                      }
                    />
                  </div>
                </div>

                {form.HINDSIGHT_API_LLM_BASE_URL === "llamacpp://managed" && (
                  <div className="border-t border-border pt-4 grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="space-y-1.5 md:col-span-2">
                      <Label htmlFor="llamacpp-path">
                        llama.cpp 本地 GGUF 路径（可选，留空按 Model 预设自动下载）
                      </Label>
                      <Input
                        id="llamacpp-path"
                        value={form.HINDSIGHT_API_LLAMACPP_MODEL_PATH || ""}
                        onChange={(e) =>
                          setField("HINDSIGHT_API_LLAMACPP_MODEL_PATH", e.target.value)
                        }
                        placeholder="留空则自动下载并加载上方 Model 预设（如 gemma-4-e2b-it）"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="llamacpp-ngl">
                        GPU Layers（-1 为全部卸载到 GPU，0 为纯 CPU）
                      </Label>
                      <Input
                        id="llamacpp-ngl"
                        type="number"
                        value={form.HINDSIGHT_API_LLAMACPP_GPU_LAYERS || "-1"}
                        onChange={(e) =>
                          setField("HINDSIGHT_API_LLAMACPP_GPU_LAYERS", e.target.value)
                        }
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="llamacpp-ctx">Context Size</Label>
                      <Input
                        id="llamacpp-ctx"
                        type="number"
                        min={512}
                        value={form.HINDSIGHT_API_LLAMACPP_CONTEXT_SIZE || "8192"}
                        onChange={(e) =>
                          setField("HINDSIGHT_API_LLAMACPP_CONTEXT_SIZE", e.target.value)
                        }
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="llamacpp-chat-fmt">Chat Format（可选）</Label>
                      <Input
                        id="llamacpp-chat-fmt"
                        value={form.HINDSIGHT_API_LLAMACPP_CHAT_FORMAT || ""}
                        onChange={(e) =>
                          setField("HINDSIGHT_API_LLAMACPP_CHAT_FORMAT", e.target.value)
                        }
                        placeholder="留空自动识别"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="llamacpp-extra">Extra Args（可选）</Label>
                      <Input
                        id="llamacpp-extra"
                        value={form.HINDSIGHT_API_LLAMACPP_EXTRA_ARGS || ""}
                        onChange={(e) =>
                          setField("HINDSIGHT_API_LLAMACPP_EXTRA_ARGS", e.target.value)
                        }
                        placeholder="--jinja"
                      />
                    </div>
                    <div className="flex items-center justify-between rounded-md border border-border px-3 py-2 md:col-span-2">
                      <div>
                        <p className="text-sm font-medium">
                          禁用 Grammar 约束（HINDSIGHT_API_LLAMACPP_NO_GRAMMAR）
                        </p>
                        <p className="text-xs text-muted-foreground">
                          部分 GGUF 模型不支持 JSON grammar 时可开启
                        </p>
                      </div>
                      <Switch
                        checked={form.HINDSIGHT_API_LLAMACPP_NO_GRAMMAR === "true"}
                        onCheckedChange={(checked) =>
                          setField("HINDSIGHT_API_LLAMACPP_NO_GRAMMAR", checked ? "true" : "false")
                        }
                      />
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Cpu className="h-4 w-4" />
                  向量化模型（Embeddings）
                </CardTitle>
                <CardDescription>
                  默认 `local` 使用内置 llama.cpp 自动下载 GGUF；无 GPU 的云服务器可切换 `openai` /
                  `tei` / `google`。
                </CardDescription>
              </CardHeader>
              <CardContent className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="space-y-1.5">
                  <Label htmlFor="emb-provider">Embeddings Provider</Label>
                  <select
                    id="emb-provider"
                    className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                    value={form.HINDSIGHT_API_EMBEDDINGS_PROVIDER || "local"}
                    onChange={(e) => setField("HINDSIGHT_API_EMBEDDINGS_PROVIDER", e.target.value)}
                  >
                    {data.embeddings_providers.map((p) => (
                      <option key={p} value={p}>
                        {p}
                      </option>
                    ))}
                  </select>
                </div>

                {form.HINDSIGHT_API_EMBEDDINGS_PROVIDER === "local" ? (
                  <>
                    <div className="space-y-1.5">
                      <Label htmlFor="emb-local-model">本地 Embedding 预设（llama.cpp）</Label>
                      <select
                        id="emb-local-model"
                        className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                        value={form.HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL || "qwen3-0.6b"}
                        onChange={(e) =>
                          setField("HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL", e.target.value)
                        }
                      >
                        {embeddingModels.map((m) => (
                          <option key={m.name} value={m.name}>
                            {m.name} ({m.dimensions}d)
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="flex items-center justify-between rounded-md border border-border px-3 py-2 md:col-span-2">
                      <div>
                        <p className="text-sm font-medium">强制纯 CPU 运行本地 Embedding</p>
                        <p className="text-xs text-muted-foreground">
                          HINDSIGHT_API_EMBEDDINGS_LOCAL_FORCE_CPU
                        </p>
                      </div>
                      <Switch
                        checked={form.HINDSIGHT_API_EMBEDDINGS_LOCAL_FORCE_CPU === "true"}
                        onCheckedChange={(checked) =>
                          setField(
                            "HINDSIGHT_API_EMBEDDINGS_LOCAL_FORCE_CPU",
                            checked ? "true" : "false"
                          )
                        }
                      />
                    </div>
                  </>
                ) : (
                  <>
                    <div className="space-y-1.5">
                      <Label htmlFor="emb-model">OpenAI-Compatible Model</Label>
                      <Input
                        id="emb-model"
                        value={form.HINDSIGHT_API_EMBEDDINGS_OPENAI_MODEL || ""}
                        onChange={(e) =>
                          setField("HINDSIGHT_API_EMBEDDINGS_OPENAI_MODEL", e.target.value)
                        }
                        placeholder="text-embedding-3-small"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="emb-url">Embeddings Base URL / TEI URL</Label>
                      <Input
                        id="emb-url"
                        value={
                          form.HINDSIGHT_API_EMBEDDINGS_PROVIDER === "tei"
                            ? form.HINDSIGHT_API_EMBEDDINGS_TEI_URL || ""
                            : form.HINDSIGHT_API_EMBEDDINGS_OPENAI_BASE_URL || ""
                        }
                        onChange={(e) =>
                          setField(
                            form.HINDSIGHT_API_EMBEDDINGS_PROVIDER === "tei"
                              ? "HINDSIGHT_API_EMBEDDINGS_TEI_URL"
                              : "HINDSIGHT_API_EMBEDDINGS_OPENAI_BASE_URL",
                            e.target.value
                          )
                        }
                        placeholder="http://127.0.0.1:8080"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="emb-key">Embeddings API Key</Label>
                      <Input
                        id="emb-key"
                        type="password"
                        value={form.HINDSIGHT_API_EMBEDDINGS_OPENAI_API_KEY || ""}
                        onChange={(e) =>
                          setField("HINDSIGHT_API_EMBEDDINGS_OPENAI_API_KEY", e.target.value)
                        }
                        placeholder={
                          data.secrets_set.HINDSIGHT_API_EMBEDDINGS_OPENAI_API_KEY
                            ? "已配置"
                            : "sk-..."
                        }
                      />
                    </div>
                  </>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Sliders className="h-4 w-4" />
                  重排模型（Reranker）与数据库池
                </CardTitle>
                <CardDescription>
                  当前数据库：{data.database_url_summary} · 配置文件：<code>{data.env_file}</code>
                </CardDescription>
              </CardHeader>
              <CardContent className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="space-y-1.5">
                  <Label htmlFor="rerank-provider">Reranker Provider</Label>
                  <select
                    id="rerank-provider"
                    className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                    value={form.HINDSIGHT_API_RERANKER_PROVIDER || "rrf"}
                    onChange={(e) => setField("HINDSIGHT_API_RERANKER_PROVIDER", e.target.value)}
                  >
                    {data.reranker_providers.map((p) => (
                      <option key={p} value={p}>
                        {p}
                      </option>
                    ))}
                  </select>
                </div>

                {form.HINDSIGHT_API_RERANKER_PROVIDER === "local" ? (
                  <>
                    <div className="space-y-1.5">
                      <Label htmlFor="rerank-local-model">本地 Reranker 预设（llama.cpp）</Label>
                      <select
                        id="rerank-local-model"
                        className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                        value={
                          form.HINDSIGHT_API_RERANKER_LOCAL_MODEL || "hindsight-ai/hs-rerank-1"
                        }
                        onChange={(e) =>
                          setField("HINDSIGHT_API_RERANKER_LOCAL_MODEL", e.target.value)
                        }
                      >
                        {rerankerModels.map((m) => (
                          <option key={m.name} value={m.name}>
                            {m.name}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="flex items-center justify-between rounded-md border border-border px-3 py-2 md:col-span-2">
                      <div>
                        <p className="text-sm font-medium">强制纯 CPU 运行本地 Reranker</p>
                        <p className="text-xs text-muted-foreground">
                          HINDSIGHT_API_RERANKER_LOCAL_FORCE_CPU
                        </p>
                      </div>
                      <Switch
                        checked={form.HINDSIGHT_API_RERANKER_LOCAL_FORCE_CPU === "true"}
                        onCheckedChange={(checked) =>
                          setField(
                            "HINDSIGHT_API_RERANKER_LOCAL_FORCE_CPU",
                            checked ? "true" : "false"
                          )
                        }
                      />
                    </div>
                  </>
                ) : (
                  <div className="space-y-1.5">
                    <Label htmlFor="rerank-tei">Reranker TEI URL（可选）</Label>
                    <Input
                      id="rerank-tei"
                      value={form.HINDSIGHT_API_RERANKER_TEI_URL || ""}
                      onChange={(e) => setField("HINDSIGHT_API_RERANKER_TEI_URL", e.target.value)}
                      placeholder="http://127.0.0.1:8081"
                    />
                  </div>
                )}

                <div className="space-y-1.5">
                  <Label htmlFor="db-min">DB 连接池最小连接数</Label>
                  <Input
                    id="db-min"
                    type="number"
                    min={1}
                    value={form.HINDSIGHT_API_DB_POOL_MIN_SIZE || "2"}
                    onChange={(e) => setField("HINDSIGHT_API_DB_POOL_MIN_SIZE", e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="db-max">DB 连接池最大连接数</Label>
                  <Input
                    id="db-max"
                    type="number"
                    min={1}
                    value={form.HINDSIGHT_API_DB_POOL_MAX_SIZE || "15"}
                    onChange={(e) => setField("HINDSIGHT_API_DB_POOL_MAX_SIZE", e.target.value)}
                  />
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <HardDriveDownload className="h-4 w-4" />
                  本地 GGUF 模型与自动下载（llama.cpp）
                </CardTitle>
                <CardDescription>
                  模型目录：<code>{data.gguf_dir}</code>
                  （首次启用对应本地模型时也会自动下载，或在此提前下载）
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="flex flex-col sm:flex-row gap-2 sm:items-end">
                  <div className="flex-1 space-y-1.5">
                    <Label htmlFor="hf-endpoint">
                      HuggingFace 下载源（HF_ENDPOINT，国内建议填镜像）
                    </Label>
                    <Input
                      id="hf-endpoint"
                      value={form.HF_ENDPOINT || ""}
                      onChange={(e) => setField("HF_ENDPOINT", e.target.value)}
                      placeholder="https://huggingface.co（国内可填 https://hf-mirror.com）"
                    />
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => setField("HF_ENDPOINT", "https://hf-mirror.com")}
                  >
                    填入 hf-mirror
                  </Button>
                </div>

                {[
                  { title: "LLM 预设", items: llmModels },
                  { title: "Embedding 预设", items: embeddingModels },
                  { title: "Reranker 预设", items: rerankerModels },
                ].map((group) => (
                  <div key={group.title} className="space-y-2">
                    <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                      {group.title}
                    </p>
                    <div className="divide-y divide-border rounded-md border border-border">
                      {group.items.map((m) => {
                        const isThisDownloading = downloading === m.name;
                        const prog = isThisDownloading ? downloadProgress : null;
                        const downloadedMb = prog
                          ? (prog.downloaded_bytes / (1024 * 1024)).toFixed(1)
                          : "0.0";
                        const totalMb =
                          prog?.total_bytes && prog.total_bytes > 0
                            ? (prog.total_bytes / (1024 * 1024)).toFixed(1)
                            : null;
                        return (
                          <div key={m.name} className="px-3 py-2 text-sm space-y-2">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="min-w-0">
                                <div className="flex items-center gap-2">
                                  <span className="font-medium">{m.name}</span>
                                  {m.dimensions && (
                                    <span className="inline-flex items-center rounded-md bg-secondary px-2 py-0.5 text-xs font-medium text-secondary-foreground">
                                      {m.dimensions}d
                                    </span>
                                  )}
                                  {m.downloaded ? (
                                    <span className="inline-flex items-center rounded-md border border-emerald-600/30 px-2 py-0.5 text-xs font-medium text-emerald-600">
                                      <CheckCircle2 className="h-3 w-3 mr-1" />
                                      已下载 {m.size_mb ? `(${m.size_mb} MB)` : ""}
                                    </span>
                                  ) : isThisDownloading ? (
                                    <span className="inline-flex items-center rounded-md border border-primary/30 px-2 py-0.5 text-xs font-medium text-primary">
                                      下载中 {prog?.percent != null ? `${prog.percent}%` : ""}
                                    </span>
                                  ) : (
                                    <span className="inline-flex items-center rounded-md border border-border px-2 py-0.5 text-xs font-medium text-muted-foreground">
                                      未下载
                                    </span>
                                  )}
                                </div>
                                <p className="text-xs text-muted-foreground truncate">
                                  {m.repo_id} · {m.filename}
                                </p>
                              </div>
                              <div className="flex items-center gap-2 shrink-0">
                                <Button
                                  type="button"
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => handleUsePreset(m)}
                                >
                                  选用
                                </Button>
                                {!m.downloaded && (
                                  <Button
                                    type="button"
                                    variant="outline"
                                    size="sm"
                                    disabled={downloading !== null || deleting === m.name}
                                    onClick={() => handleDownloadModel(m.name)}
                                  >
                                    <Download className="h-3.5 w-3.5 mr-1.5" />
                                    {isThisDownloading ? "下载中..." : "下载"}
                                  </Button>
                                )}
                                {(m.downloaded || isThisDownloading) && (
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    size="sm"
                                    className="text-destructive hover:text-destructive"
                                    disabled={deleting === m.name}
                                    onClick={() => handleDeleteModel(m.name)}
                                  >
                                    <Trash2 className="h-3.5 w-3.5 mr-1" />
                                    {deleting === m.name
                                      ? "删除中..."
                                      : isThisDownloading
                                        ? "取消并删除"
                                        : "删除"}
                                  </Button>
                                )}
                              </div>
                            </div>
                            {isThisDownloading && (
                              <div className="space-y-1">
                                <div className="h-1.5 w-full rounded-full bg-secondary overflow-hidden">
                                  <div
                                    className="h-full bg-primary transition-all duration-300"
                                    style={{
                                      width: `${Math.min(100, Math.max(4, prog?.percent ?? 8))}%`,
                                    }}
                                  />
                                </div>
                                <div className="flex justify-between text-xs text-muted-foreground">
                                  <span>
                                    {totalMb
                                      ? `${downloadedMb} MB / ${totalMb} MB`
                                      : `${downloadedMb} MB`}
                                  </span>
                                  <span>
                                    {prog?.percent != null
                                      ? `${prog.percent}%`
                                      : "正在连接下载源..."}
                                  </span>
                                </div>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </CardContent>
            </Card>
          </form>
        )}
      </main>
    </div>
  );
}
