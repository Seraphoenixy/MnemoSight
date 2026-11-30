#!/usr/bin/env node
/**
 * Assemble a minimal-dependency portable MnemoSight bundle for win32-x64 or linux-x64.
 *
 * Includes:
 * - Embedded Node.js binary (`runtime/node/node[.exe]`)
 * - Control Plane standalone (`control-plane/`)
 * - Coding Agents runtime (`coding-agents/`)
 * - Shared Python runtime if present (`bin/mnemosight-python/`)
 * - Sync Server binary if present (`bin/mnemosight-sync-server[.exe]`)
 * - Top-level platform launchers (`.cmd` on Windows, POSIX sh on Linux)
 */

import { execFileSync, spawnSync } from "node:child_process";
import {
  chmodSync,
  copyFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { availableParallelism } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(fileURLToPath(new URL("../..", import.meta.url)));

function parseArgs(argv) {
  const opts = {
    platform: process.platform === "win32" ? "win32-x64" : "linux-x64",
    outDir: join(ROOT, "dist", "release"),
    pythonExeDir: join(ROOT, "dist", "python-exe"),
    syncBin: "",
    nodeBin: process.execPath,
    archive: false,
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--platform") opts.platform = argv[++i];
    else if (a === "--out-dir") opts.outDir = resolve(argv[++i]);
    else if (a === "--python-exe-dir") opts.pythonExeDir = resolve(argv[++i]);
    else if (a === "--sync-bin") opts.syncBin = resolve(argv[++i]);
    else if (a === "--node-bin") opts.nodeBin = resolve(argv[++i]);
    else if (a === "--archive") opts.archive = true;
    else if (a === "--help" || a === "-h") {
      console.log(
        "Usage: node scripts/release/package-bundle.mjs [--platform win32-x64|linux-x64] [--out-dir DIR] [--python-exe-dir DIR] [--sync-bin FILE] [--node-bin FILE] [--archive]"
      );
      process.exit(0);
    }
  }
  return opts;
}

function writeLauncher(bundleDir, isWin, name, winBody, posixBody) {
  if (isWin) {
    const p = join(bundleDir, `${name}.cmd`);
    writeFileSync(p, `@echo off\r\nsetlocal\r\nset "ROOT=%~dp0"\r\n${winBody}\r\n`, "utf8");
  } else {
    const p = join(bundleDir, name);
    writeFileSync(
      p,
      `#!/usr/bin/env sh\nset -eu\nROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\n${posixBody}\n`,
      "utf8"
    );
    chmodSync(p, 0o755);
  }
}

function copyTree(src, dest) {
  const stat = statSync(src);
  if (!stat.isDirectory() || process.platform !== "win32") {
    mkdirSync(dirname(dest), { recursive: true });
    cpSync(src, dest, { recursive: true });
    return;
  }

  mkdirSync(dest, { recursive: true });
  const threads = Math.max(2, Math.min(16, availableParallelism()));
  const result = spawnSync(
    "robocopy",
    [src, dest, "/E", `/MT:${threads}`, "/R:1", "/W:1", "/NFL", "/NDL", "/NJH", "/NJS", "/NP"],
    { stdio: "inherit", windowsHide: true }
  );
  if (result.error) throw result.error;
  // Robocopy treats 1-7 as successful outcomes (copied, extra files, etc.).
  if (result.status === null || result.status >= 8) {
    throw new Error(`robocopy failed for ${src} (exit ${result.status ?? "unknown"})`);
  }
}

function findSevenZip() {
  if (process.platform !== "win32") return "";
  const candidates = [
    process.env.SEVEN_ZIP_PATH,
    process.env.ProgramFiles && join(process.env.ProgramFiles, "7-Zip", "7z.exe"),
    process.env["ProgramFiles(x86)"] && join(process.env["ProgramFiles(x86)"], "7-Zip", "7z.exe"),
  ].filter(Boolean);
  const found = candidates.find((candidate) => existsSync(candidate));
  if (found) return found;
  const where = spawnSync("where.exe", ["7z.exe"], { encoding: "utf8", windowsHide: true });
  return where.status === 0 ? where.stdout.split(/\r?\n/).find(Boolean)?.trim() || "" : "";
}

function main() {
  const startedAt = Date.now();
  const opts = parseArgs(process.argv.slice(2));
  const isWin = opts.platform.startsWith("win32");
  const bundleName = `mnemosight-${opts.platform}`;
  const bundleDir = join(opts.outDir, bundleName);

  rmSync(bundleDir, { recursive: true, force: true });
  mkdirSync(bundleDir, { recursive: true });

  // 1. Embedded Node.js runtime
  const nodeDir = join(bundleDir, "runtime", "node");
  mkdirSync(nodeDir, { recursive: true });
  const nodeExeName = isWin ? "node.exe" : "node";
  if (!existsSync(opts.nodeBin)) {
    throw new Error(`Node binary not found: ${opts.nodeBin}`);
  }
  const destNode = join(nodeDir, nodeExeName);
  copyFileSync(opts.nodeBin, destNode);
  if (!isWin) chmodSync(destNode, 0o755);

  // 2. Control Plane standalone
  const cpSrc = join(ROOT, "hindsight-control-plane");
  const cpDest = join(bundleDir, "control-plane");
  mkdirSync(cpDest, { recursive: true });
  for (const sub of ["standalone", "public", "bin", "package.json"]) {
    const src = join(cpSrc, sub);
    if (!existsSync(src)) {
      throw new Error(`Control Plane artifact missing: ${src}. Run build first.`);
    }
    copyTree(src, join(cpDest, sub));
  }

  // 3. Coding Agents runtime
  const caSrc = join(ROOT, "hindsight-integrations", "coding-agents");
  const caDest = join(bundleDir, "coding-agents");
  mkdirSync(caDest, { recursive: true });
  for (const sub of ["dist", "skill", "package.json"]) {
    const src = join(caSrc, sub);
    if (!existsSync(src)) {
      throw new Error(`Coding Agents artifact missing: ${src}. Run build first.`);
    }
    copyTree(src, join(caDest, sub));
  }

  const included = {
    nodeRuntime: `runtime/node/${nodeExeName}`,
    controlPlane: true,
    codingAgents: true,
    magpiePlugin: false,
    pythonRuntime: false,
    pythonApi: false,
    pythonEmbed: false,
    syncServer: false,
  };

  // 3b. Magpie plugin (built alongside coding-agents)
  const magpieSrc = join(ROOT, "hindsight-integrations", "magpie");
  const magpieDist = join(magpieSrc, "dist", "index.js");
  if (existsSync(magpieDist)) {
    const magpieDest = join(bundleDir, "magpie");
    mkdirSync(magpieDest, { recursive: true });
    for (const sub of ["dist", "page", "package.json", "README.md"]) {
      const src = join(magpieSrc, sub);
      if (existsSync(src)) {
        if (process.platform === "win32" && sub !== "page") {
          copyTree(src, join(magpieDest, sub));
        } else {
          cpSync(src, join(magpieDest, sub), {
            recursive: true,
            filter: (p) => !p.includes(`${join("page", ".runtime")}`),
          });
        }
      }
    }
    included.magpiePlugin = true;
  }

  // 4. Optional Python executables (--onedir bundles)
  const binDir = join(bundleDir, "bin");
  mkdirSync(binDir, { recursive: true });
  const pythonSrc = join(opts.pythonExeDir, "mnemosight-python");
  if (existsSync(pythonSrc)) {
    const executableName = isWin ? "mnemosight-python.exe" : "mnemosight-python";
    const executable = join(pythonSrc, executableName);
    if (!existsSync(executable)) {
      throw new Error(`Shared Python runtime is missing ${executable}`);
    }
    const pythonDest = join(binDir, "mnemosight-python");
    copyTree(pythonSrc, pythonDest);
    included.pythonRuntime = "bin/mnemosight-python";
    included.pythonApi = true;
    included.pythonEmbed = true;
  }

  // 5. Optional Go sync server binary
  const syncExeName = isWin ? "hindsight-sync-server.exe" : "hindsight-sync-server";
  const defaultSyncCandidates = [
    opts.syncBin,
    join(ROOT, "dist", "sync", syncExeName),
    join(ROOT, "hindsight-sync-server", syncExeName),
  ].filter(Boolean);
  const foundSync = defaultSyncCandidates.find((p) => existsSync(p));
  if (foundSync) {
    const destSync = join(binDir, syncExeName);
    copyFileSync(foundSync, destSync);
    if (!isWin) chmodSync(destSync, 0o755);
    included.syncServer = true;
  }

  // 6. Launchers
  writeLauncher(
    bundleDir,
    isWin,
    "mnemosight-control-plane",
    `"%ROOT%runtime\\node\\node.exe" "%ROOT%control-plane\\bin\\cli.js" %*`,
    `exec "$ROOT/runtime/node/node" "$ROOT/control-plane/bin/cli.js" "$@"`
  );
  writeLauncher(
    bundleDir,
    isWin,
    "mnemosight-mcp",
    `"%ROOT%runtime\\node\\node.exe" "%ROOT%coding-agents\\dist\\mcp-server.js" %*`,
    `exec "$ROOT/runtime/node/node" "$ROOT/coding-agents/dist/mcp-server.js" "$@"`
  );
  writeLauncher(
    bundleDir,
    isWin,
    "mnemosight-coding-agents",
    `"%ROOT%runtime\\node\\node.exe" "%ROOT%coding-agents\\dist\\installer.js" %*`,
    `exec "$ROOT/runtime/node/node" "$ROOT/coding-agents/dist/installer.js" "$@"`
  );
  if (included.pythonApi) {
    writeLauncher(
      bundleDir,
      isWin,
      "mnemosight-api",
      `"%ROOT%bin\\mnemosight-python\\mnemosight-python.exe" api %*`,
      `exec "$ROOT/bin/mnemosight-python/mnemosight-python" api "$@"`
    );
  }
  if (included.pythonEmbed) {
    writeLauncher(
      bundleDir,
      isWin,
      "mnemosight-embed",
      `"%ROOT%bin\\mnemosight-python\\mnemosight-python.exe" embed %*`,
      `exec "$ROOT/bin/mnemosight-python/mnemosight-python" embed "$@"`
    );
  }
  if (included.syncServer) {
    writeLauncher(
      bundleDir,
      isWin,
      "mnemosight-sync-server",
      `"%ROOT%bin\\hindsight-sync-server.exe" %*`,
      `exec "$ROOT/bin/hindsight-sync-server" "$@"`
    );
  }

  // 7. Manifest
  writeFileSync(
    join(bundleDir, "RELEASE-MANIFEST.json"),
    JSON.stringify(
      {
        name: "MnemoSight",
        platform: opts.platform,
        builtAt: new Date().toISOString(),
        included,
      },
      null,
      2
    ) + "\n",
    "utf8"
  );

  console.log(
    `[package-bundle] assembled ${bundleDir} in ${((Date.now() - startedAt) / 1000).toFixed(1)}s`
  );

  if (opts.archive) {
    const archiveStartedAt = Date.now();
    if (isWin) {
      const zipPath = join(opts.outDir, `${bundleName}.zip`);
      rmSync(zipPath, { force: true });
      const sevenZip = findSevenZip();
      if (sevenZip) {
        execFileSync(sevenZip, ["a", "-tzip", "-mmt=on", "-mx=5", zipPath, bundleName], {
          cwd: opts.outDir,
          stdio: "inherit",
        });
      } else {
        const tar = join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe");
        execFileSync(tar, ["-a", "-cf", zipPath, bundleName], {
          cwd: opts.outDir,
          stdio: "inherit",
        });
      }
      console.log(
        `[package-bundle] archived ${basename(zipPath)} in ${((Date.now() - archiveStartedAt) / 1000).toFixed(1)}s`
      );
    } else {
      const tgzPath = join(opts.outDir, `${bundleName}.tar.gz`);
      rmSync(tgzPath, { force: true });
      execFileSync("tar", ["-C", opts.outDir, "-czf", tgzPath, bundleName], { stdio: "inherit" });
      console.log(
        `[package-bundle] archived ${basename(tgzPath)} in ${((Date.now() - archiveStartedAt) / 1000).toFixed(1)}s`
      );
    }
  }
}

main();
