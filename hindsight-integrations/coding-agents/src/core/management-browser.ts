import { spawn } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync, unlinkSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

function launchDetachedBrowser(command: string, args: string[]): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      detached: true,
      stdio: "ignore",
      windowsHide: true,
    });
    const onError = (err: Error) => {
      child.off("spawn", onSpawn);
      reject(err);
    };
    const onSpawn = () => {
      child.off("error", onError);
      child.unref();
      resolve();
    };
    child.once("error", onError);
    child.once("spawn", onSpawn);
  });
}

/** Options persist across host restarts, so consume each explicit click once. */
export async function openManagementPage(
  port: number,
  request?: string,
  apiUrl?: string
): Promise<void> {
  if (!request) return;
  if (!/^\d{13}-[a-z0-9]{6,16}$/.test(request)) throw new Error("Invalid browser request");
  const dir = join(homedir(), ".hindsight", "magpie");
  const marker = join(dir, "opened-request");
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  try {
    if (readFileSync(marker, "utf8") === request) return;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
  const url = `${(apiUrl ?? `http://127.0.0.1:${port}`).replace(/\/+$/, "")}/ui/`;
  writeFileSync(marker, request, { mode: 0o600 });
  try {
    // Delegate URL opening to the OS shell/browser launcher in a detached process
    // so the browser runs as a standard independent process rather than a child of Magpie.
    if (process.platform === "win32") {
      await launchDetachedBrowser("explorer.exe", [url]);
    } else {
      await launchDetachedBrowser(process.platform === "darwin" ? "open" : "xdg-open", [url]);
    }
  } catch (error) {
    unlinkSync(marker);
    throw error;
  }
}
