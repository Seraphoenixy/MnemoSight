import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { loadConfig } from "./core/config";
import {
  executeProcessRequest,
  publishProcessState,
  type ProcessRequest,
} from "./core/magpie-process";

let monitor: ReturnType<typeof setInterval> | undefined;

function hasConfiguredApiUrl(): boolean {
  const configPath =
    process.env.HINDSIGHT_CONFIG || join(homedir(), ".hindsight", "coding-agent.json");
  if (!existsSync(configPath)) return false;
  try {
    const raw = JSON.parse(readFileSync(configPath, "utf8")) as Record<string, unknown>;
    return Boolean(
      (typeof raw.apiUrl === "string" && raw.apiUrl.trim()) || raw.serverMode === "cloud"
    );
  } catch {
    return false;
  }
}

/** Magpie owns UI startup; harnesses continue to own memory ingestion. */
export default {
  id: "hindsight",
  server: async (
    _input: unknown,
    options: { port?: number; processRequest?: ProcessRequest } = {}
  ) => {
    const loaded = loadConfig({ harness: "magpie" });
    const cfg = hasConfiguredApiUrl() ? loaded : { ...loaded, apiUrl: "" };
    const port = Number(options.port ?? cfg.apiPort);
    if (!Number.isInteger(port) || port < 1024 || port > 65535)
      throw new Error("Invalid Hindsight port");
    if (monitor) clearInterval(monitor);
    const stateFile = fileURLToPath(new URL("../page/.runtime/state.js", import.meta.url));
    const publish = () => publishProcessState(cfg, port, stateFile, options.processRequest);
    const refresh = async () => {
      await publish();
    };
    // Loading/reloading the plugin only observes. Starting the API is an explicit action.
    // When a button action is present, claim and execute it immediately instead
    // of blocking behind a full refresh + LLM sync first; executeProcessRequest
    // publishes state itself, and only a replayed (already-claimed) request
    // falls back to observing via refresh().
    if (options.processRequest) {
      const claimed = await executeProcessRequest(cfg, port, options.processRequest, stateFile);
      if (claimed === false) await refresh();
    } else {
      await refresh();
    }
    monitor = setInterval(() => {
      void refresh().catch((error) => console.error("Hindsight status:", error));
    }, 3000);
    monitor.unref();
    return {};
  },
};
