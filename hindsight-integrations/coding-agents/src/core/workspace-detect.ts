import { homedir } from "node:os";
import { dirname, join, normalize } from "node:path";
import {
  nearestExistingDir,
  resolveProjectRoot,
  resolveProjectScope,
  type ProjectScope,
} from "./bank";

export interface DetectedWorkspace extends ProjectScope {
  root: string;
}

export interface WorkspaceDetectionResult {
  all: DetectedWorkspace[];
  external: DetectedWorkspace[];
  includesHost: boolean;
  singleExternal?: DetectedWorkspace;
}

const WINDOWS_PATH_RE = /\b([A-Za-z]:[\\/][^\s"'`<>|*?\r\n，。；：！？、）】》」』“”‘’]+)/gu;
const TILDE_PATH_RE = /(?:^|[\s"'`(=\[])(~[\\/][^\s"'`<>|*?\r\n，。；：！？、）】》」』“”‘’]+)/gmu;
const POSIX_PATH_RE = /(?:^|[\s"'`(=\[])(\/[^\s"'`<>|*?\r\n，。；：！？、）】》」』“”‘’]+)/gmu;
const FILE_URI_RE = /\bfile:\/\/\/([^\s"'`<>|*?\r\n，。；：！？、）】》」』“”‘’]+)/gu;

function cleanCandidatePath(raw: string): string {
  let cleaned = raw.trim().replace(/[.,;:!?)\]\}，。；：！？、）】》」』“”‘’]+$/u, "");
  // Strip trailing :line or :line:col (e.g. apps/web/src/hooks/useMaintenance.ts:40)
  cleaned = cleaned.replace(/:\d+(?::\d+)?$/u, "");
  if (cleaned === "~" || cleaned.startsWith("~/") || cleaned.startsWith("~\\")) {
    cleaned = join(homedir(), cleaned.slice(1));
  }
  return cleaned;
}

/**
 * Extract unique local filesystem path candidates from free-form text (prompts, turns, tool output).
 * Bounded to keep hook/retain latency predictable on large transcripts.
 */
export function extractLocalPaths(text: string, limit = 30): string[] {
  if (!text) return [];
  const seen = new Set<string>();
  const add = (raw: string) => {
    if (seen.size >= limit) return;
    const cleaned = cleanCandidatePath(raw);
    if (!cleaned || cleaned.length < 3) return;
    seen.add(cleaned);
  };

  for (const m of text.matchAll(FILE_URI_RE)) {
    const p = m[1];
    if (p) add(/^[A-Za-z]:/u.test(p) ? p : `/${p}`);
  }
  for (const m of text.matchAll(WINDOWS_PATH_RE)) {
    if (m[1]) add(m[1]);
  }
  for (const m of text.matchAll(TILDE_PATH_RE)) {
    if (m[1]) add(m[1]);
  }
  for (const m of text.matchAll(POSIX_PATH_RE)) {
    const p = m[1];
    // Skip protocol-relative URLs (//host/...) or single-segment paths like /api
    if (p && !p.startsWith("//") && p.indexOf("/", 1) > 1) add(p);
  }
  return [...seen];
}

function isGenericRoot(dir: string): boolean {
  const norm = normalize(dir).replace(/[\\/]+$/u, "");
  const home = normalize(homedir()).replace(/[\\/]+$/u, "");
  return !norm || norm === home || dirname(norm) === norm;
}

/**
 * Resolve a candidate filesystem path to its git repository workspace, if it exists on disk and
 * belongs to a non-generic git repository.
 */
export function resolveWorkspaceForPath(candidatePath: string): DetectedWorkspace | undefined {
  const existing = nearestExistingDir(candidatePath);
  if (!existing || isGenericRoot(existing)) return undefined;
  const project = resolveProjectRoot(existing);
  if (project.status !== "resolved" || isGenericRoot(project.root)) return undefined;
  const scope = resolveProjectScope(project.root);
  return { ...scope, root: project.root };
}

/**
 * Detect git workspaces referenced in `texts`, relative to an optional `hostScope`.
 */
export function detectWorkspacesInTexts(
  texts: readonly string[],
  hostScope?: ProjectScope,
  opts: {
    resolvePath?: (candidatePath: string) => DetectedWorkspace | undefined;
    maxPaths?: number;
  } = {}
): WorkspaceDetectionResult {
  const resolvePath = opts.resolvePath ?? resolveWorkspaceForPath;
  const maxPaths = opts.maxPaths ?? 30;
  const byId = new Map<string, DetectedWorkspace>();
  const seenPaths = new Set<string>();

  for (const text of texts) {
    if (seenPaths.size >= maxPaths) break;
    for (const candidate of extractLocalPaths(text, maxPaths - seenPaths.size)) {
      if (seenPaths.has(candidate)) continue;
      seenPaths.add(candidate);
      const ws = resolvePath(candidate);
      if (ws && !byId.has(ws.id)) {
        byId.set(ws.id, ws);
      }
    }
  }

  const all = [...byId.values()];
  const external = hostScope ? all.filter((w) => w.id !== hostScope.id) : all;
  const includesHost = hostScope ? all.some((w) => w.id === hostScope.id) : false;
  const singleExternal = external.length === 1 && !includesHost ? external[0] : undefined;
  return { all, external, includesHost, singleExternal };
}
