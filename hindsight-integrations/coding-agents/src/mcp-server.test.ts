import { describe, expect, it, vi } from "vitest";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import {
  ListRootsRequestSchema,
  RootsListChangedNotificationSchema,
  ToolListChangedNotificationSchema,
} from "@modelcontextprotocol/sdk/types.js";
import {
  buildMcpServer,
  buildWorkspaceMcpServer,
  extractRootPath,
  isDirectEntry,
  resolveHarness,
  resolveProjectCwd,
  selectTools,
} from "./mcp-server";
import { resolveConfig } from "./core/config";
import type { HindsightClient } from "./core/hindsight";
import { readActiveWorkspace, recordActiveWorkspace } from "./core/session-cache";

// Plain stub — no SDK, no network. selectTools only needs a client reference to hand to
// buildPageTools when enabled; it never calls any client method itself.
const stubClient = {} as HindsightClient;

describe("selectTools", () => {
  it("returns [] when cfg.disabled is true — a disabled Hindsight exposes NO tools", () => {
    const cfg = resolveConfig({ disabled: true });
    expect(selectTools(cfg, stubClient, "b")).toEqual([]);
  });

  it("returns the eleven hindsight_* tool specs when enabled", () => {
    const cfg = resolveConfig({});
    const tools = selectTools(cfg, stubClient, "b");
    expect(tools.map((t) => t.name).sort()).toEqual(
      [
        "hindsight_sync_status",
        "hindsight_diagnose",
        "hindsight_recall",
        "hindsight_edit_memory",
        "hindsight_search_pages",
        "hindsight_read_page",
        "hindsight_reflect",
        "hindsight_capture_initiative",
        "hindsight_ingest_document",
        "hindsight_working_rules",
        "hindsight_manage_working_rules",
      ].sort()
    );
  });

  it("exposes recall and editing in shared project-scoped mode without restoring removed tools", () => {
    const client = {
      projectScope: { name: "repo", id: "project-id" },
    } as unknown as HindsightClient;
    const tools = selectTools(resolveConfig({ bankMode: "shared" }), client, "b");
    expect(tools.map((tool) => tool.name)).not.toEqual(
      expect.arrayContaining([
        "hindsight_survey",
        "hindsight_save_survey",
        "hindsight_revise_memory",
        "hindsight_organize_memory",
        "hindsight_apply_memory_organization",
      ])
    );
    expect(tools).toHaveLength(11);
    expect(tools.map((tool) => tool.name)).toEqual(
      expect.arrayContaining(["hindsight_recall", "hindsight_edit_memory"])
    );
  });

  it("propagates the configured harness to diagnostics", async () => {
    const cfg = resolveConfig({ harness: "codex" });
    const tools = selectTools(cfg, stubClient, "b");
    const diagnose = tools.find((tool) => tool.name === "hindsight_diagnose");

    expect(diagnose).toBeDefined();
    const result = await diagnose!.handler({});
    expect(JSON.parse(result.content[0].text)).toMatchObject({ harness: "codex" });
  });

  // #3590: selectTools built the tools WITHOUT the reflect settings, so hindsight_reflect fell
  // back to the client's hardcoded 120s deadline and reflectTimeoutMs was dead config.
  it("forwards the resolved reflect timeout and budget into hindsight_reflect", async () => {
    const reflect = vi.fn().mockResolvedValue("answer");
    const client = { reflect } as unknown as HindsightClient;
    const cfg = resolveConfig({ reflectToolTimeoutMs: 660_000, reflectBudget: "mid" });
    const tools = selectTools(cfg, client, "b");

    await tools.find((tool) => tool.name === "hindsight_reflect")!.handler({ query: "why?" });
    expect(reflect).toHaveBeenCalledWith("why?", { budget: "mid", timeoutMs: 660_000 });
  });

  it("also attributes documents ingested through the MCP tool to that harness", async () => {
    // The same option feeds hindsight_ingest_document, which until now stamped nothing: the
    // documents list resolves a document's agent logo from `metadata.harness` / `harness:<id>`,
    // so MCP-ingested documents used to show up unattributed.
    const retain = vi.fn().mockResolvedValue(undefined);
    const client = { retain } as unknown as HindsightClient;
    const tools = selectTools(resolveConfig({ harness: "codex" }), client, "b");
    const ingest = tools.find((tool) => tool.name === "hindsight_ingest_document");

    await ingest!.handler({ title: "Runbook", content: "steps" });
    const [, , , tags, , opts] = retain.mock.calls[0];
    expect(tags).toContain("harness:codex");
    expect(opts.metadata).toMatchObject({ harness: "codex" });
  });
});

/**
 * #3603: this used to fall back to "claude-code" when the registration named no harness. Every
 * host launches the same binary, so that fallback silently served Codex (and cursor-cli,
 * copilot-cli, grok-build — none of whose installers set the variable) as Claude Code: their
 * ingests came back tagged `harness:claude-code` and they resolved Claude Code's bank. Refusing to
 * start is recoverable by re-running the installer; mis-stamped documents are not.
 */
describe("resolveHarness", () => {
  it("returns the harness its registration declares", () => {
    expect(resolveHarness({ HINDSIGHT_MCP_HARNESS: "codex" })).toBe("codex");
  });

  it.each([{}, { HINDSIGHT_MCP_HARNESS: "" }])(
    "refuses to start on %j rather than guessing",
    (env) => {
      expect(() => resolveHarness(env)).toThrow(/HINDSIGHT_MCP_HARNESS is not set/);
      // The message has to name the way out — the fix is a re-install, not editing a config by hand.
      expect(() => resolveHarness(env)).toThrow(/install <harness>/);
    }
  );
});

describe("resolveProjectCwd", () => {
  it("uses HINDSIGHT_MCP_PROJECT_CWD when the survey set it", () => {
    expect(
      resolveProjectCwd({ HINDSIGHT_MCP_PROJECT_CWD: "/repo" }, ["node", "mcp.js"], "/home")
    ).toBe("/repo");
  });

  it("on cursor-cli, uses argv[2] — Cursor interpolates ${workspaceFolder} into args, not cwd", () => {
    expect(
      resolveProjectCwd(
        { HINDSIGHT_MCP_HARNESS: "cursor-cli" },
        ["node", "mcp.js", "/repo"],
        "/home"
      )
    ).toBe("/repo");
  });

  it("ignores argv[2] on every other harness — only Cursor's installer passes it", () => {
    expect(
      resolveProjectCwd({ HINDSIGHT_MCP_HARNESS: "codex" }, ["node", "mcp.js", "/repo"], "/home")
    ).toBe("/home");
  });

  it("ignores an uninterpolated ${workspaceFolder} argument", () => {
    expect(
      resolveProjectCwd(
        { HINDSIGHT_MCP_HARNESS: "cursor-cli" },
        ["node", "mcp.js", "${workspaceFolder}"],
        "/home"
      )
    ).toBe("/home");
  });
});

/**
 * Registration parity across the places that launch this binary (#3603).
 *
 * The harness used to default to "claude-code", so a registration that named none was silently
 * served as Claude Code: four installers and both inline survey recipes wrote one, and Codex
 * ingests came back tagged `harness:claude-code` in Claude Code's bank. The default is gone — a
 * nameless registration now refuses to start — but that only converts a silent wrong answer into a
 * loud one at the site that forgot.
 *
 * A per-site test can't catch the next one: the site that forgets is by definition the one whose
 * test nobody wrote (survey.ts was found by hand, not by the installer sweep). So this asserts the
 * shape — a module that points something at mcp-server.js is registering it, and every one of them
 * must also name the harness.
 */
describe("every mcp-server.js registration names a harness", () => {
  const SRC = fileURLToPath(new URL(".", import.meta.url));

  /** Modules that reference the binary WITHOUT registering it, and why. */
  const EXEMPT: Record<string, string> = {
    "mcp-server.ts": "the server itself — it READS the variable, it does not register anything",
    "core/util.ts": "isOurMcpEntry only RECOGNISES an existing registration, it writes none",
  };

  /**
   * An ASSIGNMENT of the variable, in any of the three dialects a registration is written in:
   * a JS env object (`HINDSIGHT_MCP_HARNESS: "codex"`), a TOML/`-c` override
   * (`HINDSIGHT_MCP_HARNESS = "codex"`), or a CLI pair (`HINDSIGHT_MCP_HARNESS=codex`).
   * Deliberately not a bare-name search: prose about the variable — including the comments this
   * very fix added next to each registration — would satisfy that and let a site slip through.
   */
  const SETS_HARNESS = /HINDSIGHT_MCP_HARNESS\s*[:=]/;

  function sourceFiles(dir: string, prefix = ""): string[] {
    return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isDirectory())
        return entry.name === "e2e" ? [] : sourceFiles(join(dir, entry.name), rel);
      return entry.name.endsWith(".ts") && !entry.name.includes(".test.") ? [rel] : [];
    });
  }

  it("has no module that points at mcp-server.js without setting HINDSIGHT_MCP_HARNESS", () => {
    const nameless = sourceFiles(SRC).filter((rel) => {
      if (rel in EXEMPT) return false;
      const src = readFileSync(join(SRC, rel), "utf8");
      return src.includes("mcp-server.js") && !SETS_HARNESS.test(src);
    });
    expect(nameless).toEqual([]);
  });
});

describe("buildMcpServer", () => {
  it("answers tools/list with an empty list when Hindsight is disabled", async () => {
    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    const server = buildMcpServer([]);
    const client = new Client({ name: "test-client", version: "0.1.0" });

    await server.connect(serverTransport);
    await client.connect(clientTransport);
    try {
      expect(client.getServerCapabilities()).toMatchObject({ tools: { listChanged: false } });
      await expect(client.listTools()).resolves.toEqual({ tools: [] });
    } finally {
      await client.close();
      await server.close();
    }
  });

  /**
   * Dcode computes an "is this tool coherently read-only" verdict from the MCP annotations and,
   * in headless mode, REJECTS every call that fails it; Codex Auto-review reads the same metadata
   * to tell a safe page read from a write. So the annotations are a functional requirement,
   * not documentation. Assert them over the wire (what a client actually sees), not on the specs.
   */
  it("publishes explicit safety annotations for every enabled tool", async () => {
    const readOnly = {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false,
    };
    // The writes are additive, never idempotent: clients should still gate them.
    const nonDestructiveWrite = {
      readOnlyHint: false,
      destructiveHint: false,
      idempotentHint: false,
      openWorldHint: false,
    };
    // Direct memory edits can archive a fact, so they advertise destructiveHint: the host shows
    // its normal destructive-action approval before the write.
    const destructiveWrite = {
      ...nonDestructiveWrite,
      destructiveHint: true,
    };
    const expected = {
      hindsight_sync_status: readOnly,
      hindsight_diagnose: readOnly,
      hindsight_recall: readOnly,
      hindsight_edit_memory: destructiveWrite,
      hindsight_search_pages: readOnly,
      hindsight_read_page: readOnly,
      hindsight_reflect: readOnly,
      hindsight_capture_initiative: nonDestructiveWrite,
      hindsight_ingest_document: nonDestructiveWrite,
      hindsight_working_rules: readOnly,
      hindsight_manage_working_rules: nonDestructiveWrite,
    };
    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    const server = buildMcpServer(selectTools(resolveConfig({}), stubClient, "b"));
    const client = new Client({ name: "test-client", version: "0.1.0" });

    await server.connect(serverTransport);
    await client.connect(clientTransport);
    try {
      const listed = await client.listTools();
      expect(Object.fromEntries(listed.tools.map((tool) => [tool.name, tool.annotations]))).toEqual(
        expected
      );
    } finally {
      await client.close();
      await server.close();
    }
  });
});

describe("first search in a workspace", () => {
  it("waits for the MCP root before sending the first query", async () => {
    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    const workspace = join(tmpdir(), "actual-workspace");
    const fallback = join(tmpdir(), "previous-workspace");
    const oldSearch = vi.fn().mockResolvedValue([]);
    const scopedSearch = vi
      .fn()
      .mockResolvedValue([{ id: "p1", name: "Current", snippet: "Evidence" }]);
    const config = resolveConfig({});
    const server = buildWorkspaceMcpServer({
      initialCwd: fallback,
      explicitOverride: false,
      recordedWorkspace: () => fallback,
      toolsForWorkspace: (cwd) =>
        selectTools(
          config,
          {
            searchPages: cwd === workspace ? scopedSearch : oldSearch,
          } as unknown as HindsightClient,
          "bank"
        ),
    });
    const client = new Client({ name: "test", version: "0.1.0" }, { capabilities: { roots: {} } });
    let releaseRoots!: () => void;
    const rootsGate = new Promise<void>((resolve) => {
      releaseRoots = resolve;
    });
    const roots = vi.fn(async () => {
      await rootsGate;
      return { roots: [{ uri: pathToFileURL(workspace).href }] };
    });
    client.setRequestHandler(ListRootsRequestSchema, roots);
    await server.connect(serverTransport);
    await client.connect(clientTransport);
    try {
      expect(roots).toHaveBeenCalledTimes(1);
      const call = client.callTool({
        name: "hindsight_search_pages",
        arguments: { query: "topic", limit: 3 },
      });
      await new Promise<void>((resolve) => setImmediate(resolve));
      expect(oldSearch).not.toHaveBeenCalled();
      expect(scopedSearch).not.toHaveBeenCalled();
      releaseRoots();
      const result = await call;
      expect(scopedSearch).toHaveBeenCalledExactlyOnceWith("topic", { limit: 3 });
      expect(oldSearch).not.toHaveBeenCalled();
      expect(result).toMatchObject({
        content: [{ text: expect.stringContaining('"page_id":"p1"') }],
      });
    } finally {
      releaseRoots();
      await client.close();
      await server.close();
    }
  });

  it("registers tools dynamically when initialCwd has [] and roots/list resolves to an enabled workspace", async () => {
    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    const workspace = join(tmpdir(), "enabled-workspace");
    const homeFallback = join(tmpdir(), "opted-out-home");
    const scopedSearch = vi
      .fn()
      .mockResolvedValue([{ id: "p2", name: "Enabled", snippet: "Evidence" }]);
    const config = resolveConfig({});
    const server = buildWorkspaceMcpServer({
      initialCwd: homeFallback,
      explicitOverride: false,
      recordedWorkspace: () => undefined,
      toolsForWorkspace: (cwd) =>
        cwd === workspace
          ? selectTools(
              config,
              { searchPages: scopedSearch } as unknown as HindsightClient,
              "bank"
            )
          : [],
    });
    const client = new Client(
      { name: "test", version: "0.1.0" },
      { capabilities: { roots: { listChanged: true } } }
    );
    let currentRoot = homeFallback;
    client.setRequestHandler(ListRootsRequestSchema, async () => ({
      roots: [{ uri: pathToFileURL(currentRoot).href }],
    }));

    const listChangedPromise = new Promise<void>((resolve) => {
      client.setNotificationHandler(ToolListChangedNotificationSchema, () => {
        resolve();
      });
    });

    await server.connect(serverTransport);
    await client.connect(clientTransport);
    try {
      await expect(client.listTools()).resolves.toEqual({ tools: [] });

      currentRoot = workspace;
      await client.notification({ method: RootsListChangedNotificationSchema.shape.method.value });
      await listChangedPromise;

      const listed = await client.listTools();
      expect(listed.tools).toHaveLength(11);
      const res = await client.callTool({
        name: "hindsight_search_pages",
        arguments: { query: "topic", limit: 3 },
      });
      expect(scopedSearch).toHaveBeenCalledExactlyOnceWith("topic", { limit: 3 });
      expect(res).toMatchObject({
        content: [{ text: expect.stringContaining('"page_id":"p2"') }],
      });

      currentRoot = homeFallback;
      await client.notification({ method: RootsListChangedNotificationSchema.shape.method.value });
      await new Promise<void>((resolve) => setImmediate(resolve));
      await expect(client.listTools()).resolves.toEqual({ tools: [] });
    } finally {
      await client.close();
      await server.close();
    }
  });
});

describe("isDirectEntry", () => {
  it("matches identical and Windows-case/slash-variant entry paths", () => {
    const selfPath = fileURLToPath(import.meta.url);
    expect(isDirectEntry(selfPath, import.meta.url)).toBe(true);
    if (process.platform === "win32") {
      expect(isDirectEntry(selfPath.toLowerCase().replaceAll("\\", "/"), import.meta.url, "win32")).toBe(
        true
      );
    }
    expect(isDirectEntry(undefined, import.meta.url)).toBe(false);
    expect(isDirectEntry(join(tmpdir(), "other.js"), import.meta.url)).toBe(false);
  });
});

describe("extractRootPath", () => {
  it("extracts the first local file:// root URI and ignores non-file URIs", () => {
    const dir = process.platform === "win32" ? "D:\\project\\hindsight" : "/workspace/hindsight";
    const uri =
      process.platform === "win32" ? "file:///D:/project/hindsight" : "file:///workspace/hindsight";
    expect(extractRootPath([{ uri: "https://example.com/repo" }, { uri }])).toBe(dir);
  });

  it("returns undefined when no valid file:// root URI is present", () => {
    expect(extractRootPath([])).toBeUndefined();
    expect(extractRootPath([{ uri: "http://localhost:3000" }])).toBeUndefined();
  });
});

describe("active-workspace fallback", () => {
  it("records and reads an existing workspace directory per harness", () => {
    const baseTmp = mkdtempSync(join(tmpdir(), "hs-mcp-ws-"));
    const workspace = mkdtempSync(join(tmpdir(), "hs-repo-"));
    try {
      recordActiveWorkspace("antigravity-cli", workspace, baseTmp);
      expect(readActiveWorkspace("antigravity-cli", baseTmp)).toBe(workspace);
      expect(readActiveWorkspace("codex", baseTmp)).toBeUndefined();

      rmSync(workspace, { recursive: true, force: true });
      expect(readActiveWorkspace("antigravity-cli", baseTmp)).toBeUndefined();
    } finally {
      rmSync(baseTmp, { recursive: true, force: true });
      rmSync(workspace, { recursive: true, force: true });
    }
  });
});
