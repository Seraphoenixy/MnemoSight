#!/usr/bin/env node
/**
 * Start the local `hindsight-api` daemon. Spawned DETACHED by core/daemon.ts — never run inline
 * by a hook, because a cold start (uvx download + model load) outlives every hook timeout.
 *
 * Blocking here is the point: this process exists purely to own that wait, and exits once the
 * daemon answers /health. It writes only to the plugin log, so its stdio can be discarded.
 */
import { type Config, loadConfig } from "./core/config";
import { execFile } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";
import { resolveApiCommand } from "./core/api-command";
import { DAEMON_CONFIG_ENV, daemonEnv, isServerHealthy } from "./core/daemon";
import { diag } from "./core/diag";
import { setLogLevel } from "./core/log";

function arg(name: string): string | undefined {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 ? process.argv[i + 1] : undefined;
}

async function main(): Promise<void> {
  const harness = arg("harness") ?? "coding-agent";
  const passed = process.env[DAEMON_CONFIG_ENV];
  // Started by a session: use its config, resolved for the session's directory and bank.
  const cfg: Config = passed ? (JSON.parse(passed) as Config) : loadConfig({ harness });
  setLogLevel(cfg.logLevel);

  if (cfg.serverMode !== "daemon") return;
  if (!cfg.daemonAutoStart) return;
  // Several sessions can race to start one daemon; whoever loses simply finds it healthy.
  if (await isServerHealthy(cfg.apiUrl)) {
    return;
  }

  const [command, ...baseArgs] = resolveApiCommand();
  const settingsFile =
    process.env.HINDSIGHT_API_ENV_FILE || join(homedir(), ".hindsight", "server.env");
  await new Promise<void>((resolve, reject) => {
    execFile(
      command,
      [...baseArgs, "--daemon", "--host", "127.0.0.1", "--port", String(cfg.apiPort)],
      {
        env: { ...process.env, ...daemonEnv(cfg), HINDSIGHT_API_ENV_FILE: settingsFile },
        windowsHide: true,
        timeout: 120_000,
      },
      (error) => (error ? reject(error) : resolve())
    );
  });
  diag(harness, "daemon_started", { apiUrl: cfg.apiUrl });
}

main().catch((error) => {
  diag(arg("harness") ?? "coding-agent", "daemon_start_failed", { error: String(error) });
});
