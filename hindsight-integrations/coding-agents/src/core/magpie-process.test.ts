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
it("toggles global host injection in coding-agent.json while preserving existing fields", async () => {
  const prevConfigEnv = process.env.HINDSIGHT_CONFIG;
  delete process.env.HINDSIGHT_CONFIG;
  try {
    const cfgDir = join(state.home, ".hindsight");
    const cfgFile = join(cfgDir, "coding-agent.json");
    mkdirSync(cfgDir, { recursive: true });
    writeFileSync(cfgFile, JSON.stringify({ serverMode: "daemon", apiPort: 9077 }));

    expect((await publishProcessState(cfg, 19100, file)).injection).toMatchObject({
      enabled: true,
      configPath: cfgFile,
    });
    expect(
      (await publishProcessState(cfg, 19100, file)).injection.hosts.some(
        (h) => h.name === "antigravity-cli"
      )
    ).toBe(true);

    const disableReq = { id: "1795380000001-abcdefghij", action: "injection-disable" as const };
    await executeProcessRequest(cfg, 19100, disableReq, file);
    expect(JSON.parse(readFileSync(cfgFile, "utf8"))).toEqual({
      serverMode: "daemon",
      apiPort: 9077,
      disabled: true,
    });
    expect(await publishProcessState(cfg, 19100, file, disableReq)).toMatchObject({
      injection: { enabled: false, configPath: cfgFile },
      operation: { phase: "done", message: "已暂停宿主注入" },
    });

    const enableReq = { id: "1795380000002-abcdefghij", action: "injection-enable" as const };
    await executeProcessRequest(cfg, 19100, enableReq, file);
    expect(JSON.parse(readFileSync(cfgFile, "utf8"))).toEqual({
      serverMode: "daemon",
      apiPort: 9077,
      disabled: false,
    });
    expect(await publishProcessState(cfg, 19100, file, enableReq)).toMatchObject({
      injection: { enabled: true, configPath: cfgFile },
      operation: { phase: "done", message: "已开启宿主注入" },
    });

    const hostDisableReq = {
      id: "1795380000003-abcdefghij",
      action: "host-disable" as const,
      host: "antigravity-cli",
    };
    await executeProcessRequest(cfg, 19100, hostDisableReq, file);
    expect(JSON.parse(readFileSync(cfgFile, "utf8"))).toEqual({
      serverMode: "daemon",
      apiPort: 9077,
      disabled: false,
      harnesses: { "antigravity-cli": { disabled: true } },
    });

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
  } finally {
    if (prevConfigEnv === undefined) delete process.env.HINDSIGHT_CONFIG;
    else process.env.HINDSIGHT_CONFIG = prevConfigEnv;
  }
});

it("clears retain-blocked markers when re-enabling global or per-host injection", async () => {
  const sid = "retain-block-test-" + Date.now();
  sessionRetainBlocked("antigravity-cli", sid, true);
  sessionRetainBlocked("codex", sid, true);
  expect(sessionRetainBlocked("antigravity-cli", sid)).toBe(true);
  expect(sessionRetainBlocked("codex", sid)).toBe(true);

  await executeProcessRequest(
    cfg,
    19100,
    { id: "1795380000007-abcdefghij", action: "host-enable", host: "antigravity-cli" },
    file
  );
  expect(sessionRetainBlocked("antigravity-cli", sid)).toBe(false);
  expect(sessionRetainBlocked("codex", sid)).toBe(true);

  await executeProcessRequest(
    cfg,
    19100,
    { id: "1795380000008-abcdefghij", action: "injection-enable" },
    file
  );
  expect(sessionRetainBlocked("codex", sid)).toBe(false);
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
