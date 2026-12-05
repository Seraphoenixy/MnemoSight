import { mkdtempSync, readFileSync, rmSync, writeFileSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { resolveConfig } from "./config";
import { executeProcessRequest, publishProcessState, type ProcessRequest } from "./magpie-process";
import { sessionRetainBlocked } from "./session-cache";
import { ensureControlPlaneStarted } from "./control-plane";
import { isServerHealthy } from "./daemon";
import { openManagementPage } from "./management-browser";
import { runHostInstaller, updateInjectionRuntime } from "./magpie-hosts";

const state = vi.hoisted(() => ({ home: "" }));
vi.mock("node:os", async (original) => ({
  ...(await original<typeof import("node:os")>()),
  homedir: () => state.home,
}));
vi.mock("./control-plane", () => ({ ensureControlPlaneStarted: vi.fn() }));
vi.mock("./daemon", () => ({ isServerHealthy: vi.fn() }));
vi.mock("./management-browser", () => ({ openManagementPage: vi.fn() }));
vi.mock("./magpie-hosts", async (original) => ({
  ...(await original<typeof import("./magpie-hosts")>()),
  runHostInstaller: vi.fn(),
  updateInjectionRuntime: vi.fn(),
}));
const cfg = resolveConfig({ serverMode: "daemon" });
const initialConfigPath = process.env.HINDSIGHT_CONFIG;
let file: string;
beforeEach(() => {
  delete process.env.HINDSIGHT_CONFIG;
  vi.resetAllMocks();
  state.home = mkdtempSync(join(tmpdir(), "hs-magpie-process-"));
  file = join(state.home, "runtime-state.js");
  vi.mocked(isServerHealthy).mockResolvedValue(true);
  vi.mocked(ensureControlPlaneStarted).mockResolvedValue({
    running: true,
    port: 19100,
    url: "http://127.0.0.1:8888/ui/",
    localUrl: "http://127.0.0.1:8888/ui/settings",
  });
});
afterEach(() => {
  if (initialConfigPath === undefined) delete process.env.HINDSIGHT_CONFIG;
  else process.env.HINDSIGHT_CONFIG = initialConfigPath;
  vi.unstubAllGlobals();
  rmSync(state.home, { recursive: true, force: true });
});
const request = (action: ProcessRequest["action"]): ProcessRequest => ({
  id: "1795380000000-abcdefghij",
  action,
});
it("reports API health and its UI URL", async () => {
  const snapshot = await publishProcessState(cfg, 8888, file);
  expect(snapshot).toMatchObject({
    running: true,
    daemonHealthy: true,
    url: "http://127.0.0.1:8888/ui/",
  });
  expect(readFileSync(file, "utf8")).toContain("window.hindsightProcessState = ");
});

it("updates the shared runtime once without running a host installer", async () => {
  const updateRequest = request("injection-update");
  vi.mocked(updateInjectionRuntime).mockResolvedValue("0.9.1");
  expect(await executeProcessRequest(cfg, 8888, updateRequest, file)).toBe(true);
  expect(await executeProcessRequest(cfg, 8888, updateRequest, file)).toBe(false);
  expect(updateInjectionRuntime).toHaveBeenCalledTimes(1);
  expect(runHostInstaller).not.toHaveBeenCalled();
  expect((await publishProcessState(cfg, 8888, file, updateRequest)).operation).toMatchObject({
    phase: "done",
    message: "共享注入运行时已更新至 0.9.1，校验码一致",
  });
});
it.each(["start", "open"] as const)("runs %s once across request replays", async (action) => {
  await executeProcessRequest(cfg, 8888, request(action), file);
  await executeProcessRequest(cfg, 8888, request(action), file);
  expect(ensureControlPlaneStarted).toHaveBeenCalledTimes(1);
  expect(openManagementPage).toHaveBeenCalledTimes(action === "open" ? 1 : 0);
  expect((await publishProcessState(cfg, 8888, file, request(action))).operation?.phase).toBe(
    "done"
  );
});
it("rejects retired lifecycle actions", async () => {
  await expect(
    executeProcessRequest(cfg, 8888, { id: request("start").id, action: "stop" as never }, file)
  ).rejects.toThrow("Invalid process action");
});
it("reports API startup failures", async () => {
  vi.mocked(ensureControlPlaneStarted).mockResolvedValueOnce({
    running: false,
    port: 8888,
    url: cfg.apiUrl + "/ui/",
    localUrl: cfg.apiUrl + "/ui/settings",
  });
  await executeProcessRequest(cfg, 8888, request("start"), file);
  expect((await publishProcessState(cfg, 8888, file, request("start"))).operation?.phase).toBe(
    "failed"
  );
});
it("uses PAKE proof messages to configure a bearer without publishing secrets", async () => {
  const config = {
    protocol: "srp6a-sha256-3072-v1",
    pbkdf2_iterations: 600000,
    initialized: true,
    access_salt: "salt-a",
    srp_salt: "salt-b",
  };
  const session = "a".repeat(64);
  const token = "hca_" + "b".repeat(64);
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(Response.json(config))
    .mockResolvedValueOnce(
      Response.json({ challenge_id: "c".repeat(64), server_public: "server-public" })
    )
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ authenticated: true, server_proof: "server-proof" }), {
        headers: { "set-cookie": `hindsight_ui_session=${session}; HttpOnly; SameSite=Lax` },
      })
    )
    .mockResolvedValueOnce(Response.json({ token, expires_at: 123 }));
  vi.stubGlobal("fetch", fetchMock);
  const start: ProcessRequest = {
    id: "1795380000000-abcdefghij",
    action: "pake-start",
    clientPublic: "YWJj",
  };
  const verify: ProcessRequest = {
    id: "1795380000001-abcdefghij",
    action: "pake-verify",
    challengeId: "c".repeat(64),
    clientProof: "YWJj",
  };
  const finalize: ProcessRequest = {
    id: "1795380000002-abcdefghij",
    action: "pake-finalize",
    verifyRequestId: verify.id,
  };

  await executeProcessRequest(cfg, 19100, start, file);
  expect((await publishProcessState(cfg, 19100, file, start)).operation?.pake).toMatchObject({
    challenge_id: "c".repeat(64),
    server_public: "server-public",
  });
  await executeProcessRequest(cfg, 19100, verify, file);
  expect((await publishProcessState(cfg, 19100, file, verify)).operation?.pake).toEqual({
    server_proof: "server-proof",
  });
  await executeProcessRequest(cfg, 19100, finalize, file);
  expect((await publishProcessState(cfg, 19100, file, finalize)).operation?.phase).toBe("done");
  const saved = JSON.parse(
    readFileSync(join(state.home, ".hindsight", "coding-agent.json"), "utf8")
  );
  expect(saved).toMatchObject({ apiToken: token, apiUrl: cfg.apiUrl });
  expect(readFileSync(file, "utf8")).not.toContain(token);
  expect(readFileSync(file, "utf8")).not.toContain(session);
  expect(fetchMock.mock.calls[3][1].headers.Cookie).toBe(`hindsight_ui_session=${session}`);
});
it("sets automatic write-back for only the selected host", async () => {
  const cfgDir = join(state.home, ".hindsight");
  const cfgFile = join(cfgDir, "coding-agent.json");
  mkdirSync(cfgDir, { recursive: true });
  const raw = {
    serverMode: "daemon",
    apiPort: 9077,
    disabled: false,
    harnesses: { "antigravity-cli": { autoReflect: false }, codex: { retainSessions: false } },
  };
  writeFileSync(cfgFile, JSON.stringify(raw));
  const host = "antigravity-cli";
  const hostState = async () =>
    (await publishProcessState(cfg, 19100, file)).injection.hosts.find(
      (entry) => entry.name === host
    );
  expect(await hostState()).toMatchObject({
    sessionRetainPaused: false,
    integrationDisabled: false,
  });

  const disableReq = { ...request("host-retain-disable"), host };
  await executeProcessRequest(cfg, 19100, disableReq, file);
  expect(await hostState()).toMatchObject({
    sessionRetainPaused: true,
    integrationDisabled: false,
  });
  expect(JSON.parse(readFileSync(cfgFile, "utf8"))).toEqual({
    ...raw,
    harnesses: { ...raw.harnesses, [host]: { autoReflect: false, sessionRetainPaused: true } },
  });

  const sid = "retain-block-test-" + Date.now();
  sessionRetainBlocked(host, sid, true);
  try {
    const enableReq = {
      id: "1795380000007-abcdefghij",
      action: "host-retain-enable" as const,
      host,
    };
    await executeProcessRequest(cfg, 19100, enableReq, file);
    expect(await hostState()).toMatchObject({
      sessionRetainPaused: false,
      integrationDisabled: false,
    });
    expect(JSON.parse(readFileSync(cfgFile, "utf8"))).toEqual({
      ...raw,
      harnesses: { ...raw.harnesses, [host]: { autoReflect: false, sessionRetainPaused: false } },
    });
    expect(sessionRetainBlocked(host, sid)).toBe(true);
  } finally {
    rmSync(join(tmpdir(), `hindsight-${host}`, `${sid}.retain-blocked`), { force: true });
  }
});

it("pauses globally without changing individual host settings", async () => {
  const cfgFile = join(state.home, "global-retain.json");
  process.env.HINDSIGHT_CONFIG = cfgFile;
  const raw = { harnesses: { codex: { sessionRetainPaused: true } } };
  writeFileSync(cfgFile, JSON.stringify(raw));
  await executeProcessRequest(cfg, 19100, request("retain-disable"), file);
  expect((await publishProcessState(cfg, 19100, file)).injection.sessionRetainPaused).toBe(true);
  expect(JSON.parse(readFileSync(cfgFile, "utf8"))).toEqual({ ...raw, sessionRetainPaused: true });

  const enableReq = { id: "1795380000001-abcdefghij", action: "retain-enable" as const };
  await executeProcessRequest(cfg, 19100, enableReq, file);
  const { injection } = await publishProcessState(cfg, 19100, file);
  expect(injection.sessionRetainPaused).toBe(false);
  expect(injection.hosts.find(({ name }) => name === "codex")?.sessionRetainPaused).toBe(true);
  expect(JSON.parse(readFileSync(cfgFile, "utf8"))).toEqual({ ...raw, sessionRetainPaused: false });
});

it("migrates a verified legacy pause and leaves independently disabled hosts off", async () => {
  const base = join(state.home, ".hindsight");
  const receipts = join(base, "magpie", "requests");
  mkdirSync(receipts, { recursive: true });
  const cfgFile = join(base, "coding-agent.json");
  writeFileSync(
    cfgFile,
    JSON.stringify({
      disabled: true,
      sessionRetainPaused: false,
      harnesses: { codex: { disabled: true } },
    })
  );
  writeFileSync(
    join(receipts, "1795380000001-abcdefghij.json"),
    JSON.stringify({ action: "injection-disable", phase: "done" })
  );
  const { injection } = await publishProcessState(cfg, 19100, file);
  expect(injection.sessionRetainPaused).toBe(false);
  expect(injection.hosts.find(({ name }) => name === "codex")?.integrationDisabled).toBe(true);
  expect(JSON.parse(readFileSync(cfgFile, "utf8"))).toEqual({
    sessionRetainPaused: false,
    magpieRetainMigrated: true,
    harnesses: { codex: { disabled: true } },
  });
});

it("installs and uninstalls supported hosts", async () => {
  const hostUninstallReq = {
    id: "1795380000004-abcdefghij",
    action: "host-uninstall" as const,
    host: "antigravity-cli",
  };
  await executeProcessRequest(cfg, 19100, hostUninstallReq, file);
  expect(runHostInstaller).toHaveBeenCalledWith("uninstall", "antigravity-cli");

  const hostInstallReq = {
    id: "1795380000005-abcdefghij",
    action: "host-install" as const,
    host: "claude-code",
  };
  vi.mocked(runHostInstaller).mockResolvedValueOnce({
    version: "0.9.1",
    warnings: [
      "codex: add `hooks = true` under your existing [features] section in ~/.codex/config.toml",
    ],
  });
  await executeProcessRequest(cfg, 19100, hostInstallReq, file);
  expect(runHostInstaller).toHaveBeenCalledWith("install", "claude-code");
  expect(
    (await publishProcessState(cfg, 19100, file, hostInstallReq)).operation?.message
  ).toContain("add `hooks = true`");

  await expect(
    executeProcessRequest(
      cfg,
      19100,
      { id: "1795380000006-abcdefghij", action: "host-uninstall", host: "unknown-host" },
      file
    )
  ).rejects.toThrow("Invalid host");
});

it("leaves unconfigured apiUrl empty and persists set-api-url as self-hosted", async () => {
  const prevCfg = process.env.HINDSIGHT_CONFIG;
  const cfgPath = join(file, "..", "coding-agent-url.json");
  writeFileSync(cfgPath, JSON.stringify({ serverMode: "daemon" }), "utf8");
  process.env.HINDSIGHT_CONFIG = cfgPath;
  try {
    const emptyCfg = { ...cfg, apiUrl: "" };
    const emptyState = await publishProcessState(emptyCfg, 19100, file);
    expect(emptyState.apiUrl).toBe("");
    expect(emptyState.url).toBe("");
    expect(emptyState.daemonHealthy).toBe(false);

    await executeProcessRequest(
      emptyCfg,
      19100,
      { id: "1795380000009-abcdefghij", action: "set-api-url", apiUrl: "https://example.com/" },
      file
    );
    const saved = JSON.parse(readFileSync(cfgPath, "utf8")) as Record<string, unknown>;
    expect(saved.apiUrl).toBe("https://example.com");
    expect(saved.serverMode).toBe("self-hosted");
  } finally {
    if (prevCfg === undefined) delete process.env.HINDSIGHT_CONFIG;
    else process.env.HINDSIGHT_CONFIG = prevCfg;
  }
});
