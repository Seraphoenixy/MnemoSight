import * as fs from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { homedir } from "node:os";
import * as path from "node:path";
import { resolveSkillDirs } from "./skill-dirs";

export interface ManagedSkillSummary {
  slug: string;
  title: string;
  trigger_description: string;
  target_scope: string;
  project_id?: string | null;
  version: number;
}

export interface ManagedSkillBundle extends ManagedSkillSummary {
  content_markdown: string;
  relative_path: string;
}

export interface SyncSkillsResult {
  synced: string[];
  skipped: string[];
  conflicts?: string[];
}

function skillDigest(content: string): string {
  return createHash("sha256").update(content).digest("hex");
}

function replaceFile(file: string, content: string): void {
  const temp = `${file}.${randomUUID()}.tmp`;
  try {
    fs.writeFileSync(temp, content, { flag: "wx" });
    fs.renameSync(temp, file);
  } finally {
    fs.rmSync(temp, { force: true });
  }
}

function resolveTargetSkillDir(options: {
  harness: string;
  scope: string;
  cwd: string;
  home: string;
}): string | undefined {
  const parts = resolveSkillDirs(options.harness, options.home);
  if (!parts) return undefined;
  if (options.scope === "global") {
    return path.join(options.home, ...parts);
  }
  // Project-scoped skills: use .claude/skills for Claude Code, .agents/skills elsewhere.
  if (parts[0] === ".claude") {
    return path.join(options.cwd, ".claude", "skills");
  }
  return path.join(options.cwd, ".agents", "skills");
}

/**
 * Sync approved Dream-promoted skills from a Hindsight bank into the host's
 * native skills directory (global or project-scoped). Best-effort: never throws.
 */
export async function syncBankSkillsForHarness(options: {
  apiUrl: string;
  bankId: string;
  harness: string;
  cwd: string;
  projectId?: string;
  home?: string;
  apiToken?: string;
  apiHeaders?: Record<string, string>;
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
}): Promise<SyncSkillsResult> {
  const synced: string[] = [];
  const skipped: string[] = [];
  const conflicts: string[] = [];
  const home = options.home ?? homedir();
  const fetchFn = options.fetchImpl ?? fetch;
  const timeoutMs = options.timeoutMs ?? 2000;

  if (!resolveSkillDirs(options.harness, home)) {
    return { synced, skipped };
  }

  try {
    const baseUrl = options.apiUrl.replace(/\/+$/, "");
    const headers: Record<string, string> = { ...(options.apiHeaders ?? {}) };
    if (options.apiToken) {
      headers["Authorization"] = `Bearer ${options.apiToken}`;
    }

    const listUrl = `${baseUrl}/v1/default/banks/${encodeURIComponent(options.bankId)}/skills`;
    const scopedQuery = options.projectId
      ? `?project_id=${encodeURIComponent(options.projectId)}`
      : "";
    const skills: ManagedSkillSummary[] = [];
    for (let offset = 0; ; ) {
      const pageUrl = new URL(listUrl + scopedQuery);
      if (offset > 0) pageUrl.searchParams.set("offset", String(offset));
      const listRes = await fetchFn(pageUrl.toString(), {
        headers,
        signal: AbortSignal.timeout(timeoutMs),
      });
      if (!listRes.ok) break;
      const page = (await listRes.json()) as { skills?: ManagedSkillSummary[]; total?: number };
      const items = page.skills ?? [];
      skills.push(...items);
      offset += items.length;
      if (!items.length || offset >= (page.total ?? offset)) break;
    }

    for (const skill of skills) {
      if (
        !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(skill.slug) ||
        (skill.target_scope !== "global" &&
          (skill.target_scope !== "project" ||
            !skill.project_id ||
            skill.project_id !== options.projectId))
      ) {
        skipped.push(skill.slug || "invalid");
        continue;
      }
      const targetRoot = resolveTargetSkillDir({
        harness: options.harness,
        scope: skill.target_scope,
        cwd: options.cwd,
        home,
      });
      if (!targetRoot) {
        skipped.push(skill.slug);
        continue;
      }

      const bundleUrl = `${listUrl}/${encodeURIComponent(skill.slug)}/bundle${skill.target_scope === "project" ? scopedQuery : ""}`;
      const bundleRes = await fetchFn(bundleUrl, {
        headers,
        signal: AbortSignal.timeout(timeoutMs),
      });
      if (!bundleRes.ok) {
        skipped.push(skill.slug);
        continue;
      }
      const bundle = (await bundleRes.json()) as ManagedSkillBundle;
      if (
        !bundle.content_markdown ||
        (skill.target_scope === "project" && bundle.project_id !== skill.project_id)
      ) {
        skipped.push(skill.slug);
        continue;
      }

      const skillDir = path.join(targetRoot, skill.slug);
      const skillFile = path.join(skillDir, "SKILL.md");
      const receipt = path.join(skillDir, ".mnemosight-skill.json");
      const owner = skillDigest(bundleUrl);

      const existing = fs.existsSync(skillFile) ? fs.readFileSync(skillFile, "utf-8") : null;
      if (existing === bundle.content_markdown) {
        skipped.push(skill.slug);
        continue;
      }

      if (existing !== null) {
        let lastSync: { owner?: string; digest?: string } | undefined;
        try {
          lastSync = JSON.parse(fs.readFileSync(receipt, "utf-8"));
        } catch {
          // An existing file without a readable receipt has no verified owner.
        }
        if (
          lastSync?.owner !== owner ||
          lastSync.digest !== skillDigest(existing) ||
          fs.readFileSync(skillFile, "utf-8") !== existing
        ) {
          conflicts.push(skill.slug);
          continue;
        }
        replaceFile(skillFile, bundle.content_markdown);
      } else {
        fs.mkdirSync(skillDir, { recursive: true });
        try {
          fs.writeFileSync(skillFile, bundle.content_markdown, { flag: "wx" });
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
          conflicts.push(skill.slug);
          continue;
        }
      }
      replaceFile(receipt, JSON.stringify({ owner, digest: skillDigest(bundle.content_markdown) }));
      synced.push(skill.slug);
    }
  } catch {
    /* Best-effort — Dream skill sync must never block or fail SessionStart */
  }

  return conflicts.length ? { synced, skipped, conflicts } : { synced, skipped };
}
