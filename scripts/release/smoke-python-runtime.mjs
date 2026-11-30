import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const platform = process.argv[2];
if (!["win32-x64", "linux-x64"].includes(platform)) {
  throw new Error(
    "Usage: node scripts/release/smoke-python-runtime.mjs <win32-x64|linux-x64> [release-dir]"
  );
}

const windows = platform === "win32-x64";
const name = `mnemosight-${platform}`;
const releaseDir = resolve(process.argv[3] || "dist/release");
const archive = resolve(releaseDir, `${name}.${windows ? "zip" : "tar.gz"}`);
const scratch = mkdtempSync(join(tmpdir(), "mnemosight python smoke "));

try {
  const tar = windows ? join(process.env.SystemRoot, "System32", "tar.exe") : "tar";
  execFileSync(tar, ["-xf", archive, "-C", scratch]);

  const bundle = join(scratch, name);
  const coreDir = join(bundle, "bin", "mnemosight-python");
  const suffix = windows ? ".exe" : "";
  const python = join(coreDir, `mnemosight-python${suffix}`);
  if (!existsSync(python)) throw new Error(`Shared Python executable is missing: ${python}`);

  const internalDirs = readdirSync(coreDir, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && entry.name === "_internal")
    .map((entry) => entry.name);
  if (internalDirs.length !== 1) {
    throw new Error(`Expected one shared _internal directory, found ${internalDirs.length}`);
  }
  for (const legacy of ["mnemosight-api", "mnemosight-embed"]) {
    if (existsSync(join(bundle, "bin", legacy))) {
      throw new Error(`Legacy split Python runtime remains in bin/${legacy}`);
    }
  }

  const env = { ...process.env };
  delete env.PYTHONHOME;
  delete env.PYTHONPATH;
  env.HINDSIGHT_API_LLM_PROVIDER = "ollama";
  const apiHelp = execFileSync(python, ["api", "--help"], {
    env,
    encoding: "utf8",
    stdio: "pipe",
    timeout: 30_000,
  });
  if (!apiHelp.toLowerCase().includes("usage")) {
    throw new Error("The bundled API executable did not return CLI help");
  }
  const help = execFileSync(python, ["embed", "--help"], {
    env,
    encoding: "utf8",
    stdio: "pipe",
    timeout: 30_000,
  });
  if (!help.toLowerCase().includes("usage")) {
    throw new Error("The bundled Embed executable did not return CLI help");
  }

  console.log(`API and Embed loaded from one shared Python runtime in ${name}`);
} finally {
  rmSync(scratch, { recursive: true, force: true, maxRetries: 5 });
}
