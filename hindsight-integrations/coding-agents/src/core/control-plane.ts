import { homedir } from "node:os";
import { join } from "node:path";
import { z } from "zod";
import type { Config } from "./config";
import { ensureDaemon, isServerHealthy } from "./daemon";
import type { ToolSpec } from "./page-tools";

/** The API serves the management UI on the same origin. */
export function resolveControlPlanePort(cfg: Config): number {
  return new URL(cfg.apiUrl).port
    ? Number(new URL(cfg.apiUrl).port)
    : new URL(cfg.apiUrl).protocol === "https:"
      ? 443
      : 80;
}

export function buildControlPlaneUrl(port: number): string {
  return `http://127.0.0.1:${port}/ui/`;
}

export function buildLocalSettingsUrl(port: number): string {
  return `${buildControlPlaneUrl(port)}settings`;
}

export async function isControlPlaneHealthy(port: number): Promise<boolean> {
  return isServerHealthy(`http://127.0.0.1:${port}`, 1200);
}

export interface ControlPlaneStatus {
  running: boolean;
  port: number;
  url: string;
  localUrl: string;
}

export async function ensureControlPlaneStarted(
  cfg: Config,
  harness: string,
  opts: { openBrowser?: boolean; port?: number } = {}
): Promise<ControlPlaneStatus> {
  const port = opts.port ?? resolveControlPlanePort(cfg);
  const running =
    cfg.serverMode === "daemon"
      ? await ensureDaemon(cfg, harness, { waitMs: opts.openBrowser ? 120_000 : 0 })
      : await isServerHealthy(cfg.apiUrl, 1200);
  const url = `${cfg.apiUrl.replace(/\/+$/, "")}/ui/`;
  return { running, port, url, localUrl: `${url}settings` };
}

/** UI and API share a process; its authenticated settings page owns restarts. */
export async function stopControlPlane(): Promise<boolean> {
  throw new Error("请在 Hindsight 管理界面中重启服务");
}

export function controlPlaneToolSpec(cfg: Config, harness: string): ToolSpec {
  return {
    name: "hindsight_control_plane",
    description: "Inspect the Hindsight API and return its management UI URL.",
    inputSchema: {
      open: z.boolean().optional().describe("If true, start the local service when needed."),
    },
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false,
    },
    handler: async (args: Record<string, unknown>) => {
      const status = await ensureControlPlaneStarted(cfg, harness, {
        openBrowser: Boolean(args.open),
      });
      const payload = {
        server_mode: cfg.serverMode,
        daemon_healthy: status.running,
        api_url: cfg.apiUrl,
        control_plane_running: status.running,
        control_plane_url: status.url,
        local_settings_url: status.localUrl,
        plugin_log: join(homedir(), ".hindsight", "coding-agents-logs", "plugin.log"),
      };
      return { content: [{ type: "text", text: JSON.stringify(payload, null, 2) }] };
    },
  };
}
