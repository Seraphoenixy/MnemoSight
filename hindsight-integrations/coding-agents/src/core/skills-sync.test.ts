import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { syncBankSkillsForHarness } from "./skills-sync";

const tempDirs: string[] = [];

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()!;
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

describe("syncBankSkillsForHarness", () => {
  it("writes global skills to host native directory and project skills to workspace", async () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "hindsight-skill-sync-"));
    tempDirs.push(tmp);
    const home = path.join(tmp, "home");
    const cwd = path.join(tmp, "repo");
    fs.mkdirSync(home, { recursive: true });
    fs.mkdirSync(cwd, { recursive: true });
    let globalContent = "---\nname: global-diag\n---\n# Global\n";
    let repoContent = "---\nname: repo-flow\n---\n# Repo\n";

    const fakeFetch = (async (url: string) => {
      if (url.endsWith("/skills?project_id=repo")) {
        return new Response(
          JSON.stringify({
            skills: [
              {
                slug: "global-diag",
                title: "Global Diag",
                trigger_description: "diag",
                target_scope: "global",
                version: 1,
              },
              {
                slug: "repo-flow",
                title: "Repo Flow",
                trigger_description: "flow",
                target_scope: "project",
                project_id: "repo",
                version: 1,
              },
              {
                slug: "another-workspace",
                target_scope: "project",
                project_id: "other-repo",
                version: 1,
              },
            ],
          }),
          { status: 200 }
        );
      }
      if (url.endsWith("/global-diag/bundle")) {
        return new Response(
          JSON.stringify({
            slug: "global-diag",
            content_markdown: globalContent,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith("/repo-flow/bundle?project_id=repo")) {
        return new Response(
          JSON.stringify({
            slug: "repo-flow",
            project_id: "repo",
            content_markdown: repoContent,
          }),
          { status: 200 }
        );
      }
      return new Response("not found", { status: 404 });
    }) as unknown as typeof fetch;

    const options = {
      apiUrl: "http://127.0.0.1:8888",
      bankId: "my-bank",
      harness: "antigravity-cli",
      projectId: "repo",
      cwd,
      home,
      fetchImpl: fakeFetch,
    };
    const first = await syncBankSkillsForHarness(options);
    expect(first.synced).toEqual(["global-diag", "repo-flow"]);
    expect(first.skipped).toEqual(["another-workspace"]);
    expect(
      fs.readFileSync(
        path.join(home, ".gemini", "config", "skills", "global-diag", "SKILL.md"),
        "utf-8"
      )
    ).toContain("# Global");
    expect(
      fs.readFileSync(path.join(cwd, ".agents", "skills", "repo-flow", "SKILL.md"), "utf-8")
    ).toContain("# Repo");

    // Second run with identical content should skip both
    const second = await syncBankSkillsForHarness(options);
    expect(second.synced).toEqual([]);
    expect(second.skipped).toEqual(["global-diag", "repo-flow", "another-workspace"]);

    const repoFile = path.join(cwd, ".agents", "skills", "repo-flow", "SKILL.md");
    const globalFile = path.join(home, ".gemini", "config", "skills", "global-diag", "SKILL.md");
    fs.writeFileSync(repoFile, "# Locally edited\n");
    globalContent += "## Version two\n";
    repoContent += "## Version two\n";
    const third = await syncBankSkillsForHarness(options);
    expect(third.synced).toEqual(["global-diag"]);
    expect(third.conflicts).toEqual(["repo-flow"]);
    expect(fs.readFileSync(globalFile, "utf-8")).toBe(globalContent);
    expect(fs.readFileSync(repoFile, "utf-8")).toBe("# Locally edited\n");

    fs.rmSync(path.join(path.dirname(globalFile), ".mnemosight-skill.json"));
    globalContent += "## Version three\n";
    const fourth = await syncBankSkillsForHarness(options);
    expect(fourth.conflicts).toEqual(["global-diag", "repo-flow"]);
    expect(fs.readFileSync(globalFile, "utf-8")).toContain("## Version two");
  });

  it("never throws when API is unreachable", async () => {
    const failingFetch = (async () => {
      throw new Error("ECONNREFUSED");
    }) as unknown as typeof fetch;

    const res = await syncBankSkillsForHarness({
      apiUrl: "http://127.0.0.1:8888",
      bankId: "my-bank",
      harness: "claude-code",
      cwd: os.tmpdir(),
      fetchImpl: failingFetch,
    });
    expect(res).toEqual({ synced: [], skipped: [] });
  });
});
