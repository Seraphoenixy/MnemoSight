import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { homedir, tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const platform = process.argv[2];
if (!["win32-x64", "linux-x64"].includes(platform)) {
  throw new Error("Usage: node scripts/release/smoke-magpie.mjs <win32-x64|linux-x64> [release-dir]");
}
const windows = platform === "win32-x64";
const name = `mnemosight-${platform}`;
const releaseDir = resolve(process.argv[3] || "dist/release");
const archive = resolve(releaseDir, `${name}.${windows ? "zip" : "tar.gz"}`);
const scratch = mkdtempSync(join(tmpdir(), "mnemosight smoke "));
const profile = `portable-smoke-${process.pid}`;
const config = join(scratch, "coding-agent.json");
const portListener = createServer();
const receipts = [];
const profilesDir = join(homedir(), ".hindsight", "profiles");
const profileLog = join(profilesDir, `${profile}.ui.log`);

try {
  // Git Bash puts GNU tar ahead of Windows' ZIP-capable bsdtar on PATH.
  const tar = windows ? join(process.env.SystemRoot, "System32", "tar.exe") : "tar";
  execFileSync(tar, ["-xf", archive, "-C", scratch]);
  // A path outside the checkout, including spaces, must work without using
  // its venv, a user config override, or a download from uvx/npx.
  delete process.env.MNEMOSIGHT_PORTABLE_ROOT;
  delete process.env.HINDSIGHT_CP_EMBED_COMMAND;
  process.env.HINDSIGHT_CONFIG = config;
  process.env.HINDSIGHT_LOG_FILE = join(scratch, "plugin.log");
  process.env.HINDSIGHT_DIAG_FILE = join(scratch, "diag.jsonl");
  process.env.UV_OFFLINE = "1";
  process.env.npm_config_offline = "true";
  writeFileSync(config, JSON.stringify({ serverMode: "daemon", daemonProfile: profile }));
  process.chdir(scratch);

  const port = await new Promise((resolvePort, reject) => {
    portListener.once("error", reject);
    portListener.listen(0, "127.0.0.1", () => {
      const { port } = portListener.address();
      portListener.close((error) => (error ? reject(error) : resolvePort(port)));
    });
  });
  const entry = pathToFileURL(join(scratch, name, "magpie", "dist", "index.js"));
  const { default: plugin } = await import(entry.href);
  const launch = async (action) => {
    const requestId = `${Date.now()}-${randomBytes(4).toString("hex")}`;
    const receipt = join(homedir(), ".hindsight", "magpie", "requests", `${requestId}.json`);
    receipts.push(receipt);
    await plugin.server(null, { port, processRequest: { id: requestId, action } });
    const result = JSON.parse(readFileSync(receipt, "utf8"));
    if (result.phase !== "done") throw new Error(`Magpie ${action}: ${result.message}`);
  };

  try {
    await launch("start");
    const response = await fetch(`http://127.0.0.1:${port}/api/liveness`, {
      signal: AbortSignal.timeout(5000),
    });
    const state = await response.json();
    if (!response.ok || state.service !== "hindsight-control-plane" || state.status !== "ok") {
      throw new Error("The bundled control plane did not answer /api/liveness");
    }
  } finally {
    // A failed start may still have left a listener behind.
    const running = await fetch(`http://127.0.0.1:${port}/api/liveness`, {
      signal: AbortSignal.timeout(5000),
    }).then((response) => response.ok, () => false);
    if (running) await launch("stop");
  }
  console.log(`Magpie started and stopped the control plane from ${name}`);
} catch (error) {
  for (const log of [join(scratch, "plugin.log"), profileLog]) {
    try {
      console.error(readFileSync(log, "utf8"));
    } catch {
      // The failure may have occurred before the log was opened.
    }
  }
  throw error;
} finally {
  process.chdir(tmpdir());
  for (const file of [...receipts, profileLog, join(profilesDir, `${profile}.ui.port`)]) {
    try {
      rmSync(file, { force: true });
    } catch (error) {
      console.warn(`Could not remove smoke test file ${file}: ${error.message}`);
    }
  }
  try {
    rmSync(scratch, { recursive: true, force: true, maxRetries: 5 });
  } catch (error) {
    console.warn(`Could not remove smoke test directory ${scratch}: ${error.message}`);
  }
}
