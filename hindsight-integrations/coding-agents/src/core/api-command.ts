import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

/** Resolve the current single-process API executable for a local installation. */
export function resolveApiCommand(): [string, ...string[]] {
  const configured = process.env.HINDSIGHT_API_COMMAND?.trim();
  if (configured) return [configured];
  const executable = process.platform === "win32" ? "hindsight-api.exe" : "hindsight-api";
  const bin = process.platform === "win32" ? "Scripts" : "bin";
  for (let dir = dirname(fileURLToPath(import.meta.url)); ; dir = dirname(dir)) {
    const candidate = join(dir, ".venv", bin, executable);
    if (existsSync(candidate)) return [candidate];
    if (dirname(dir) === dir) break;
  }
  const local = join(homedir(), ".local", "bin", executable);
  return [existsSync(local) ? local : "hindsight-api"];
}
