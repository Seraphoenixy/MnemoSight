import { afterEach, describe, expect, it, vi } from "vitest";
import { retainEngineeringConversation } from "./engineering-memory";
import { HindsightClient } from "./hindsight";
import { buildPageTools } from "./page-tools";
import { memoryCursorStore } from "./retain-cursor";
import {
  detectWorkspacesInTexts,
  extractLocalPaths,
  type DetectedWorkspace,
} from "./workspace-detect";

const bank = "工程知识与经验";
const hostScope = { id: "hindsight", name: "hindsight" };
const ygdriaWorkspace: DetectedWorkspace = {
  id: "ygdria",
  name: "Ygdria",
  root: "D:/projects/Ygdria",
};
const hindsightWorkspace: DetectedWorkspace = {
  id: "hindsight",
  name: "hindsight",
  root: "D:/projects/hindsight",
};

const resolveMockPath = (p: string): DetectedWorkspace | undefined => {
  const norm = p.replace(/\\/g, "/").toLowerCase();
  if (norm.startsWith("d:/projects/ygdria")) return ygdriaWorkspace;
  if (norm.startsWith("d:/projects/hindsight")) return hindsightWorkspace;
  return undefined;
};

afterEach(() => vi.unstubAllGlobals());

describe("workspace-detect", () => {
  it("extracts Windows, POSIX, and file URI paths while stripping line numbers", () => {
    const text = [
      "Check D:/projects/Ygdria/apps/web/src/hooks/useMaintenance.ts:40",
      "and C:\\Users\\dev\\repo\\file.ts:12:3",
      "and file:///D:/projects/hindsight/README.md",
      "and /home/dev/app/src/index.ts",
      "ignore //cdn.example.com/assets/app.js",
    ].join(" ");
    const paths = extractLocalPaths(text);
    expect(paths).toContain("D:/projects/Ygdria/apps/web/src/hooks/useMaintenance.ts");
    expect(paths).toContain("C:\\Users\\dev\\repo\\file.ts");
    expect(paths).toContain("D:/projects/hindsight/README.md");
    expect(paths).toContain("/home/dev/app/src/index.ts");
    expect(paths.some((p) => p.includes("cdn.example.com"))).toBe(false);
  });

  it("stops path extraction before Chinese punctuation", () => {
    const paths = extractLocalPaths("请通过D:\\projects\\server-security，由你完成服务端的更新。");
    expect(paths).toEqual(["D:\\projects\\server-security"]);
  });

  it("distinguishes pure external workspace from mixed multi-workspace", () => {
    const pure = detectWorkspacesInTexts(
      ["Inspect D:/projects/Ygdria/apps/server/src/maintenance.ts:175"],
      hostScope,
      { resolvePath: resolveMockPath }
    );
    expect(pure.singleExternal).toEqual(ygdriaWorkspace);
    expect(pure.includesHost).toBe(false);

    const mixed = detectWorkspacesInTexts(
      ["Compare D:/projects/hindsight/src/a.ts with D:/projects/Ygdria/apps/web/src/b.ts"],
      hostScope,
      { resolvePath: resolveMockPath }
    );
    expect(mixed.singleExternal).toBeUndefined();
    expect(mixed.includesHost).toBe(true);
    expect(mixed.external).toEqual([ygdriaWorkspace]);
  });
});

describe("cross-workspace retainEngineeringConversation", () => {
  it("routes a pure external-workspace exchange to the target project scope", async () => {
    const writes: Array<{ items: Array<Record<string, any>> }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init: RequestInit) => {
        const body = JSON.parse((init.body as string) || "{}");
        if (body.items) writes.push(body);
        return Response.json({ operation_id: "op-1" });
      })
    );
    const client = new HindsightClient({
      apiUrl: "http://memory",
      bank,
      projectScope: hostScope,
    });
    await retainEngineeringConversation(
      client,
      "sess-1",
      [
        { role: "user", content: "Check D:/projects/Ygdria/apps/web/src/hooks/useMaintenance.ts" },
        {
          role: "assistant",
          content:
            "Ygdria maintenance runs in D:/projects/Ygdria/apps/server/src/maintenance.ts:175",
        },
      ],
      { cursors: memoryCursorStore(), harness: "codex", resolveWorkspacePath: resolveMockPath }
    );
    expect(writes).toHaveLength(1);
    const item = writes[0].items[0];
    expect(item.document_id).toMatch(/^project:ygdria:engineering-exchange:/);
    expect(item.tags).toContain("project:ygdria");
    expect(item.tags).not.toContain("project:hindsight");
    expect(item.observation_scopes).toEqual([["project:ygdria"]]);
    expect(item.content).toMatch(/^PROJECT: Ygdria\n/);
    expect(item.metadata).toMatchObject({ project: "Ygdria", project_id: "ygdria" });
  });

  it("includes PROJECTS header and project_candidates for mixed multi-workspace exchanges", async () => {
    const writes: Array<{ items: Array<Record<string, any>> }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init: RequestInit) => {
        const body = JSON.parse((init.body as string) || "{}");
        if (body.items) writes.push(body);
        return Response.json({ operation_id: "op-2" });
      })
    );
    const client = new HindsightClient({
      apiUrl: "http://memory",
      bank,
      projectScope: hostScope,
    });
    await retainEngineeringConversation(
      client,
      "sess-2",
      [
        {
          role: "user",
          content: "Compare D:/projects/hindsight/a.ts and D:/projects/Ygdria/b.ts",
        },
        { role: "assistant", content: "Both repos differ in retention scheduling." },
      ],
      { cursors: memoryCursorStore(), harness: "codex", resolveWorkspacePath: resolveMockPath }
    );
    expect(writes).toHaveLength(1);
    const item = writes[0].items[0];
    expect(item.document_id).toMatch(/^project:hindsight:engineering-exchange:/);
    expect(item.content).toContain(
      "PROJECTS: hindsight [id=hindsight] (D:/projects/hindsight), Ygdria [id=ygdria] (D:/projects/Ygdria)"
    );
    expect(JSON.parse(item.metadata.project_candidates)).toEqual([
      hindsightWorkspace,
      ygdriaWorkspace,
    ]);
  });
});

describe("MCP tools workspace override", () => {
  it("targets the specified workspace project scope on recall and search_pages", async () => {
    const calls: Array<{ url: string; body: Record<string, any> }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit) => {
        calls.push({ url, body: JSON.parse((init.body as string) || "{}") });
        return Response.json({ results: [] });
      })
    );
    const client = new HindsightClient({
      apiUrl: "http://memory",
      bank,
      projectScope: hostScope,
    });
    const tools = buildPageTools(client, bank, { harness: "codex" });
    const recallTool = tools.find((t) => t.name === "hindsight_recall")!;
    const searchTool = tools.find((t) => t.name === "hindsight_search_pages")!;

    await recallTool.handler({ query: "maintenance", workspace: "Ygdria" });
    await searchTool.handler({ query: "maintenance", workspace: "Ygdria" });

    expect(calls[0].body.tags).toEqual(["project:ygdria", "scope:shared"]);
    expect(calls[1].url).toContain("tags=project%3Aygdria");
  });
});
