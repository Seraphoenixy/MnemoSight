import {
  mkdirSync,
  readFileSync,
  writeFileSync,
  renameSync,
  unlinkSync,
  readdirSync,
  statSync,
} from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import type { Config } from "./config";
import { ensureControlPlaneStarted } from "./control-plane";
import { isServerHealthy } from "./daemon";
import { openManagementPage } from "./management-browser";
import {
  inspectHosts,
  inspectInjectionVersions,
  runHostInstaller,
  updateInjectionRuntime,
  VALID_HOST_NAMES,
  type HostInjectionState,
} from "./magpie-hosts";
import { clearRetainBlocked } from "./session-cache";

export type ProcessAction =
  | "start"
  | "open"
  | "set-api-url"
  | "injection-enable"
  | "injection-disable"
  | "injection-update"
  | "host-enable"
  | "host-disable"
  | "host-install"
  | "host-uninstall"
  | "pake-start"
  | "pake-verify"
  | "pake-finalize";

export interface ProcessRequest {
  id: string;
  action: ProcessAction;
  /** Target API base URL for `set-api-url`. */
  apiUrl?: string;
  /** Target harness name for `host-*` actions. */
  host?: string;
  clientPublic?: string;
  challengeId?: string;
  clientProof?: string;
  verifyRequestId?: string;
}

interface Operation extends ProcessRequest {
  ownerPid: number;
  phase: "running" | "done" | "failed";
  message: string;
  pake?: Record<string, unknown>;
}

export interface InjectionState {
  enabled: boolean;
  configPath: string;
  versions: ReturnType<typeof inspectInjectionVersions>;
  hosts: HostInjectionState[];
}

export interface ProcessState {
  port: number;
  url: string;
  apiUrl: string;
  serverMode: Config["serverMode"];
  agentAuthConfigured: boolean;
  running: boolean;
  daemonHealthy: boolean;
  injection: InjectionState;
  checkedAt: number;
  operation: Operation | null;
}

const VALID_ACTIONS = new Set<ProcessAction>([
  "start",
  "open",
  "set-api-url",
  "injection-enable",
  "injection-disable",
  "injection-update",
  "host-enable",
  "host-disable",
  "host-install",
  "host-uninstall",
  "pake-start",
  "pake-verify",
  "pake-finalize",
]);

const PAKE_REQUEST_ID = /^\d{13}-[a-z0-9]{6,16}$/;
const PAKE_BASE64 = /^[A-Za-z0-9+/]+={0,2}$/;

function authStatePath(id: string): string {
  if (!PAKE_REQUEST_ID.test(id)) throw new Error("Invalid authentication request");
  return join(homedir(), ".hindsight", "magpie", "auth", id + ".json");
}

function removeExpiredAuthState(): void {
  const directory = dirname(authStatePath("0000000000000-aaaaaa"));
  let files: string[];
  try {
    files = readdirSync(directory);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
    throw error;
  }
  for (const name of files) {
    if (!/^\d{13}-[a-z0-9]{6,16}\.json$/.test(name)) continue;
    const path = join(directory, name);
    try {
      if (Date.now() - statSync(path).mtimeMs > 120000) unlinkSync(path);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }
}

function agentApiUrl(cfg: Config): string {
  const url = new URL(cfg.apiUrl);
  const loopback = ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname);
  if (
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    (url.protocol !== "https:" && !(loopback && url.protocol === "http:"))
  ) {
    throw new Error("PAKE requires HTTPS or a loopback API address");
  }
  return url.origin + url.pathname.replace(/\/+$/, "");
}

async function authJson(
  url: string,
  path: string,
  body?: object,
  cookie?: string
): Promise<{
  data: Record<string, unknown>;
  cookie: string | null;
}> {
  const response = await fetch(url + path, {
    method: body ? "POST" : "GET",
    redirect: "error",
    headers: {
      ...(body ? { "Content-Type": "application/json" } : {}),
      ...(cookie ? { Cookie: cookie } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok)
    throw new Error(
      response.status === 401 ? "PAKE 登录失败" : `认证服务返回 HTTP ${response.status}`
    );
  return {
    data: (await response.json()) as Record<string, unknown>,
    cookie: response.headers.get("set-cookie"),
  };
}

function codingAgentConfigPath(): string {
  return process.env.HINDSIGHT_CONFIG || join(homedir(), ".hindsight", "coding-agent.json");
}

function readRawConfig(): Record<string, unknown> {
  const configPath = codingAgentConfigPath();
  try {
    const parsed = JSON.parse(readFileSync(configPath, "utf8")) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
    return {};
  } catch {
    return {};
  }
}

function writeRawConfig(mutator: (raw: Record<string, unknown>) => void): void {
  const configPath = codingAgentConfigPath();
  let raw: Record<string, unknown> = {};
  try {
    const parsed = JSON.parse(readFileSync(configPath, "utf8")) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      raw = parsed as Record<string, unknown>;
    }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") {
      throw new Error("无法解析配置文件 " + configPath);
    }
  }
  mutator(raw);
  mkdirSync(dirname(configPath), { recursive: true, mode: 0o700 });
  const temporary = configPath + "." + process.pid + ".tmp";
  writeFileSync(temporary, JSON.stringify(raw, null, 2) + "\n", { mode: 0o600 });
  renameSync(temporary, configPath);
}

function readInjectionState(): InjectionState {
  const configPath = codingAgentConfigPath();
  const raw = readRawConfig();
  const enabled = raw.disabled !== true;
  return {
    enabled,
    configPath,
    versions: inspectInjectionVersions(),
    hosts: inspectHosts(raw, enabled),
  };
}

function writeInjectionEnabled(enabled: boolean): void {
  writeRawConfig((raw) => {
    raw.disabled = !enabled;
  });
}

function writeHostEnabled(host: string, enabled: boolean): void {
  writeRawConfig((raw) => {
    const harnesses =
      raw.harnesses && typeof raw.harnesses === "object" && !Array.isArray(raw.harnesses)
        ? (raw.harnesses as Record<string, Record<string, unknown>>)
        : {};
    const current =
      harnesses[host] && typeof harnesses[host] === "object" && !Array.isArray(harnesses[host])
        ? harnesses[host]
        : {};
    harnesses[host] = { ...current, disabled: !enabled };
    raw.harnesses = harnesses;
  });
}

function receiptPath(request: ProcessRequest): string {
  if (!PAKE_REQUEST_ID.test(request.id)) throw new Error("Invalid process request");
  if (!VALID_ACTIONS.has(request.action)) throw new Error("Invalid process action");
  if (
    request.action.startsWith("host-") &&
    (!request.host || !VALID_HOST_NAMES.has(request.host))
  ) {
    throw new Error("Invalid host");
  }
  if (request.action === "set-api-url") {
    if (typeof request.apiUrl !== "string" || request.apiUrl.length > 512) {
      throw new Error("Invalid API URL");
    }
  }
  if (
    request.action === "pake-start" &&
    (!request.clientPublic ||
      request.clientPublic.length > 512 ||
      !PAKE_BASE64.test(request.clientPublic))
  ) {
    throw new Error("Invalid PAKE public value");
  }
  if (
    request.action === "pake-verify" &&
    (!request.challengeId ||
      !/^[a-f0-9]{64}$/.test(request.challengeId) ||
      !request.clientProof ||
      request.clientProof.length > 64 ||
      !PAKE_BASE64.test(request.clientProof))
  ) {
    throw new Error("Invalid PAKE proof");
  }
  if (
    request.action === "pake-finalize" &&
    (!request.verifyRequestId || !PAKE_REQUEST_ID.test(request.verifyRequestId))
  ) {
    throw new Error("Invalid authentication request");
  }
  return join(homedir(), ".hindsight", "magpie", "requests", request.id + ".json");
}

/** Probe the live processes, never infer their current state from a past command. */
export async function publishProcessState(
  cfg: Config,
  port: number,
  file: string,
  request?: ProcessRequest
): Promise<ProcessState> {
  removeExpiredAuthState();
  const rawCfg = readRawConfig();
  const configuredApiUrl = typeof rawCfg.apiUrl === "string" ? rawCfg.apiUrl.trim() : "";
  const effectiveServerMode: Config["serverMode"] =
    rawCfg.serverMode === "cloud" || rawCfg.serverMode === "self-hosted"
      ? rawCfg.serverMode
      : "self-hosted";
  const effectiveApiUrl = configuredApiUrl || cfg.apiUrl;
  const agentAuthConfigured = Boolean(
    (typeof rawCfg.apiToken === "string" && rawCfg.apiToken.trim()) || cfg.apiToken
  );
  const daemonHealthy = effectiveApiUrl ? await isServerHealthy(effectiveApiUrl) : false;
  const running = daemonHealthy;
  let operation: Operation | null = null;
  if (request) {
    try {
      operation = JSON.parse(readFileSync(receiptPath(request), "utf8")) as Operation;
      if (operation.phase === "running") {
        try {
          process.kill(operation.ownerPid, 0);
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code === "ESRCH") {
            operation.phase = "failed";
            operation.message = "上次后台操作已中断，请重新操作";
          }
        }
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }
  const state: ProcessState = {
    port,
    url: effectiveApiUrl ? `${effectiveApiUrl.replace(/\/+$/, "")}/ui/` : "",
    apiUrl: effectiveApiUrl,
    serverMode: effectiveServerMode,
    agentAuthConfigured,
    running,
    daemonHealthy,
    injection: readInjectionState(),
    checkedAt: Date.now(),
    operation,
  };
  // Magpie allows a page to load its own scripts, but not to fetch a local API.
  // Publish only process metadata through that existing asset channel. Atomic
  // replacement prevents a page refresh reading half a JavaScript document.
  // The hidden runtime directory is excluded from Magpie's local-plugin source
  // watcher; a visible status file would restart the host on every poll.
  mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
  const temporary = file + "." + process.pid + ".tmp";
  writeFileSync(temporary, "window.hindsightProcessState = " + JSON.stringify(state) + ";\n", {
    mode: 0o600,
  });
  renameSync(temporary, file);
  return state;
}

const INSTANT_ACTIONS = new Set<ProcessAction>([
  "injection-enable",
  "injection-disable",
  "host-enable",
  "host-disable",
]);

/** Claim persistently: options are replayed when Magpie reloads its plugin host. */
export async function executeProcessRequest(
  cfg: Config,
  port: number,
  request: ProcessRequest,
  stateFile: string
): Promise<boolean> {
  const receipt = receiptPath(request);
  mkdirSync(dirname(receipt), { recursive: true, mode: 0o700 });
  const operation: Operation = {
    ...request,
    ownerPid: process.pid,
    phase: "running",
    message: "正在执行",
  };
  try {
    writeFileSync(receipt, JSON.stringify(operation), { flag: "wx", mode: 0o600 });
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "EEXIST") return false;
    throw error;
  }
  if (!INSTANT_ACTIONS.has(request.action)) {
    await publishProcessState(cfg, port, stateFile, request);
  }
  const rawCfgForExec = readRawConfig();
  const liveApiUrl = typeof rawCfgForExec.apiUrl === "string" ? rawCfgForExec.apiUrl.trim() : "";
  const liveCfg: Config = liveApiUrl
    ? { ...cfg, apiUrl: liveApiUrl }
    : cfg.serverMode === "daemon"
      ? cfg
      : { ...cfg, apiUrl: "" };
  try {
    if (request.action === "pake-start") {
      if (!liveCfg.apiUrl) throw new Error("请先填写并保存记忆服务地址");
      const url = agentApiUrl(liveCfg);
      const { data: config } = await authJson(url, "/v1/auth/pake/config");
      if (
        config.protocol !== "srp6a-sha256-3072-v1" ||
        config.pbkdf2_iterations !== 600000 ||
        !config.initialized ||
        !config.access_salt ||
        !config.srp_salt
      ) {
        throw new Error("PAKE 配置不可用");
      }
      const { data: challenge } = await authJson(url, "/v1/auth/pake/login/challenge", {
        client_public: request.clientPublic,
      });
      operation.pake = {
        access_salt: config.access_salt,
        srp_salt: config.srp_salt,
        challenge_id: challenge.challenge_id,
        server_public: challenge.server_public,
      };
      operation.message = "等待验证密码";
    } else if (request.action === "pake-verify") {
      if (!liveCfg.apiUrl) throw new Error("请先填写并保存记忆服务地址");
      const url = agentApiUrl(liveCfg);
      const { data, cookie } = await authJson(url, "/v1/auth/pake/login/verify", {
        challenge_id: request.challengeId,
        client_proof: request.clientProof,
      });
      const session = cookie?.match(/(?:^|[, ]+)hindsight_ui_session=([a-f0-9]{64})(?:;|$)/)?.[1];
      if (!data.authenticated || !data.server_proof || !session) throw new Error("PAKE 会话无效");
      const path = authStatePath(request.id);
      mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
      writeFileSync(
        path,
        JSON.stringify({ cookie: `hindsight_ui_session=${session}`, url, createdAt: Date.now() }),
        {
          flag: "wx",
          mode: 0o600,
        }
      );
      operation.pake = { server_proof: data.server_proof };
      operation.message = "等待确认服务端证明";
    } else if (request.action === "pake-finalize") {
      const path = authStatePath(request.verifyRequestId!);
      const pending = JSON.parse(readFileSync(path, "utf8")) as {
        cookie: string;
        url: string;
        createdAt: number;
      };
      unlinkSync(path);
      if (!liveCfg.apiUrl) throw new Error("请先填写并保存记忆服务地址");
      const url = agentApiUrl(liveCfg);
      if (
        pending.url !== url ||
        Date.now() - pending.createdAt > 120000 ||
        !/^hindsight_ui_session=[a-f0-9]{64}$/.test(pending.cookie)
      ) {
        throw new Error("PAKE 会话已过期");
      }
      const { data } = await authJson(url, "/v1/auth/pake/agent-token", {}, pending.cookie);
      if (typeof data.token !== "string" || !/^hca_[a-f0-9]{64}$/.test(data.token)) {
        throw new Error("认证服务返回了无效凭证");
      }
      writeRawConfig((raw) => {
        raw.apiToken = data.token;
        raw.apiUrl = liveCfg.apiUrl;
        raw.serverMode = "self-hosted";
      });
      operation.message = "Coding Agent 凭证已保存";
    } else if (request.action === "set-api-url") {
      const trimmed = request.apiUrl!.trim();
      if (!trimmed) {
        writeRawConfig((raw) => {
          delete raw.apiUrl;
        });
        operation.message = "已清空服务地址";
      } else {
        const normalized = agentApiUrl({ ...cfg, apiUrl: trimmed });
        writeRawConfig((raw) => {
          raw.apiUrl = normalized;
          raw.serverMode = "self-hosted";
        });
        cfg.apiUrl = normalized;
        cfg.serverMode = "self-hosted";
        operation.message = `服务地址已保存：${normalized}`;
      }
    } else if (request.action === "injection-enable" || request.action === "injection-disable") {
      const enabled = request.action === "injection-enable";
      writeInjectionEnabled(enabled);
      if (enabled) clearRetainBlocked();
      operation.message = enabled ? "已开启宿主注入" : "已暂停宿主注入";
    } else if (request.action === "injection-update") {
      const version = await updateInjectionRuntime();
      operation.message = `共享注入运行时已更新至 ${version}，校验码一致`;
    } else if (request.action === "host-enable" || request.action === "host-disable") {
      const enabled = request.action === "host-enable";
      writeHostEnabled(request.host!, enabled);
      if (enabled) clearRetainBlocked(request.host!);
      operation.message = `${request.host}: ${enabled ? "已开启注入" : "已暂停注入"}`;
    } else if (request.action === "host-install" || request.action === "host-uninstall") {
      const mode = request.action === "host-install" ? "install" : "uninstall";
      const result = await runHostInstaller(mode, request.host!);
      const base =
        mode === "install"
          ? `${request.host} 已部署注入版本 ${result.version}`
          : `${request.host} 已卸载`;
      operation.message = result?.warnings?.length
        ? `${base}（注意：${result.warnings.join("；")}）`
        : base;
    } else {
      if (!liveCfg.apiUrl) {
        throw new Error("请先填写并保存记忆服务地址");
      }
      const started = await ensureControlPlaneStarted(liveCfg, "magpie", {
        openBrowser: true,
        port,
      });
      if (!started.running) {
        throw new Error(
          liveCfg.serverMode === "daemon"
            ? "Hindsight API 未能启动，请检查服务日志"
            : `无法连接记忆服务 (${liveCfg.apiUrl})，请确认服务端已运行或检查服务地址`
        );
      }
      if (request.action === "open") await openManagementPage(port, request.id, liveCfg.apiUrl);
      operation.message = {
        start: liveCfg.serverMode === "daemon" ? "Hindsight 服务已启动" : "记忆服务连接正常",
        open: "已在系统浏览器打开",
      }[request.action];
    }
    operation.phase = "done";
  } catch (error) {
    operation.phase = "failed";
    operation.message = error instanceof Error ? error.message : String(error);
  }
  writeFileSync(receipt, JSON.stringify(operation), { mode: 0o600 });
  await publishProcessState(cfg, port, stateFile, request);
  return true;
}
