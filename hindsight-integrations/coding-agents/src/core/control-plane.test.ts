import { afterEach, expect, it, vi } from "vitest";
import { resolveConfig } from "./config";
import {
  ensureControlPlaneStarted,
  resolveControlPlanePort,
  isControlPlaneHealthy,
} from "./control-plane";
import { ensureDaemon, isServerHealthy } from "./daemon";

vi.mock("./daemon", () => ({ ensureDaemon: vi.fn(), isServerHealthy: vi.fn() }));
afterEach(() => vi.resetAllMocks());

it("uses the API port and its bundled UI", async () => {
  const cfg = resolveConfig({ serverMode: "daemon", apiPort: 9077 });
  vi.mocked(ensureDaemon).mockResolvedValue(true);
  expect(resolveControlPlanePort(cfg)).toBe(9077);
  expect(await ensureControlPlaneStarted(cfg, "magpie", { openBrowser: true })).toEqual({
    running: true,
    port: 9077,
    url: "http://127.0.0.1:9077/ui/",
    localUrl: "http://127.0.0.1:9077/ui/settings",
  });
  expect(ensureDaemon).toHaveBeenCalledWith(cfg, "magpie", { waitMs: 120_000 });
});

it("reads self-hosted API health without spawning a daemon", async () => {
  const cfg = resolveConfig({ serverMode: "self-hosted", apiUrl: "https://memory.example" });
  vi.mocked(isServerHealthy).mockResolvedValue(true);
  expect(await ensureControlPlaneStarted(cfg, "codex")).toMatchObject({
    running: true,
    url: "https://memory.example/ui/",
  });
  expect(ensureDaemon).not.toHaveBeenCalled();
});

it("probes the API health route", async () => {
  vi.mocked(isServerHealthy).mockResolvedValue(true);
  await expect(isControlPlaneHealthy(8888)).resolves.toBe(true);
  expect(isServerHealthy).toHaveBeenCalledWith("http://127.0.0.1:8888", 1200);
});
