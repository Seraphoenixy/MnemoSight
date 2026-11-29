#!/usr/bin/env node
/**
 * Assemble a minimal-dependency portable MnemoSight bundle for win32-x64 or linux-x64.
 *
 * Includes:
 * - Embedded Node.js binary (`runtime/node/node[.exe]`)
 * - Control Plane standalone (`control-plane/`)
 * - Coding Agents runtime (`coding-agents/`)
 * - Python executables if present (`bin/mnemosight-api/`, `bin/mnemosight-embed/`)
 * - Sync Server binary if present (`bin/mnemosight-sync-server[.exe]`)
 * - Top-level platform launchers (`.cmd` on Windows, POSIX sh on Linux)
 */

import { execFileSync } from "node:child_process";
import {
  chmodSync,
  copyFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { basename, join, resolve } from "node:path";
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

function main() {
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
    cpSync(src, join(cpDest, sub), { recursive: true });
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
    cpSync(src, join(caDest, sub), { recursive: true });
  }

  const included = {
    nodeRuntime: `runtime/node/${nodeExeName}`,
    controlPlane: true,
    codingAgents: true,
    magpiePlugin: false,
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
        cpSync(src, join(magpieDest, sub), {
          recursive: true,
          filter: (p) => !p.includes(`${join("page", ".runtime")}`),
        });
      }
    }
    included.magpiePlugin = true;
  }

  // 4. Optional Python executables (--onedir bundles)
  const binDir = join(bundleDir, "bin");
  mkdirSync(binDir, { recursive: true });
  for (const [key, dirName] of [
    ["pythonApi", "mnemosight-api"],
    ["pythonEmbed", "mnemosight-embed"],
  ]) {
    const src = join(opts.pythonExeDir, dirName);
    if (existsSync(src)) {
      cpSync(src, join(binDir, dirName), { recursive: true });
      included[key] = true;
    }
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
      `"%ROOT%bin\\mnemosight-api\\mnemosight-api.exe" %*`,
      `exec "$ROOT/bin/mnemosight-api/mnemosight-api" "$@"`
    );
  }
  if (included.pythonEmbed) {
    writeLauncher(
      bundleDir,
      isWin,
      "mnemosight-embed",
      `"%ROOT%bin\\mnemosight-embed\\mnemosight-embed.exe" %*`,
      `exec "$ROOT/bin/mnemosight-embed/mnemosight-embed" "$@"`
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

  console.log(`[package-bundle] assembled ${bundleDir}`);

  if (opts.archive) {
    if (isWin) {
      const zipPath = join(opts.outDir, `${bundleName}.zip`);
      rmSync(zipPath, { force: true });
      execFileSync(
        "powershell",
        [
          "-NoProfile",
          "-Command",
          `Compress-Archive -Path '${bundleDir}' -DestinationPath '${zipPath}' -Force`,
        ],
        { stdio: "inherit" }
      );
      console.log(`[package-bundle] archived ${basename(zipPath)}`);
    } else {
      const tgzPath = join(opts.outDir, `${bundleName}.tar.gz`);
      rmSync(tgzPath, { force: true });
      execFileSync("tar", ["-C", opts.outDir, "-czf", tgzPath, bundleName], { stdio: "inherit" });
      console.log(`[package-bundle] archived ${basename(tgzPath)}`);
    }
  }
}

main();
