import { afterEach, beforeEach, expect, it, vi } from "vitest";
import plugin from "./magpie";
import { executeProcessRequest, publishProcessState } from "./core/magpie-process";
vi.mock("./core/magpie-process", () => ({
  executeProcessRequest: vi.fn(),
  publishProcessState: vi.fn(),
}));
vi.mock("./core/config", () => ({ loadConfig: () => ({ apiPort: 8888 }) }));
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(publishProcessState).mockResolvedValue({ running: false } as never);
  vi.useFakeTimers();
});
afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
});

it("observes on host load without undoing a previous stop", async () => {
  expect(await plugin.server({}, { port: 19100 })).toEqual({});
  expect(publishProcessState).toHaveBeenCalledWith(
    expect.objectContaining({ apiPort: 8888 }),
    19100,
    expect.stringContaining("state.js"),
    undefined
  );
  expect(executeProcessRequest).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(3000);
  expect(publishProcessState).toHaveBeenCalledTimes(2);
});
it("forwards explicit lifecycle requests to the controller without pre-refresh blocking", async () => {
  const request = { id: "1795380000000-abcdefghij", action: "start" as const };
  vi.mocked(executeProcessRequest).mockResolvedValue(true);
  await plugin.server({}, { port: 19077, processRequest: request });
  expect(executeProcessRequest).toHaveBeenCalledWith(
    expect.anything(),
    19077,
    request,
    expect.stringContaining("state.js")
  );
  expect(publishProcessState).not.toHaveBeenCalled();
});
it("rejects invalid ports before probing or managing processes", async () => {
  await expect(plugin.server({}, { port: 0 })).rejects.toThrow("Invalid");
  expect(publishProcessState).not.toHaveBeenCalled();
});
it("renders and toggles automatic session write-back per host", async () => {
  const { readFileSync } = await import("node:fs");
  const { runInNewContext } = await import("node:vm");
  type ClickEvent = {
    target: {
      closest: (selector: string) => Pick<HTMLButtonElement, "disabled" | "dataset"> | null;
    };
  };
  type EventHandler = (event?: ClickEvent) => void | Promise<void>;
  const handlers = new Map<string, EventHandler>();
  const elements = new Map<
    string,
    {
      textContent: string;
      disabled: boolean;
      dataset: Record<string, string>;
      value: string;
      innerHTML: string;
      addEventListener: (event: string, fn: EventHandler) => void;
    }
  >();
  for (const id of [
    "status",
    "refresh",
    "checked",
    "injectionConfigPath",
    "hostList",
    "retainStatus",
    "retainToggle",
    "injectionInstalledVersion",
    "injectionInstalledBuildId",
    "injectionTargetVersion",
    "injectionTargetBuildId",
    "injectionVersionStatus",
    "injectionUpdate",
    "showAllHosts",
  ]) {
    elements.set(id, {
      textContent: "",
      disabled: true,
      dataset: {},
      value: "",
      innerHTML: "",
      addEventListener: (_event, fn) => {
        handlers.set(id, fn);
      },
    });
  }
  const setOptions = vi.fn();
  const window = {
    hindsightProcessState: {
      port: 19100,
      running: false,
      daemonHealthy: true,
      profile: "coding-agent",
      url: "http://127.0.0.1:19100",
      checkedAt: Date.now(),
      operation: null,
      injection: {
        sessionRetainPaused: false,
        configPath: "C:\\Users\\test\\.hindsight\\coding-agent.json",
        versions: {
          installed: "0.9.1",
          installedBuildId: "a".repeat(64),
          target: "0.9.1",
          targetBuildId: "b".repeat(64),
          matches: false,
        },
        hosts: [
          {
            name: "antigravity-cli",
            label: "Antigravity (agy)",
            detected: true,
            installed: true,
            integrationDisabled: false,
            sessionRetainPaused: false,
            retainSessions: true,
          },
          {
            name: "claude-code",
            label: "Claude Code",
            detected: true,
            installed: false,
            integrationDisabled: false,
            sessionRetainPaused: false,
            retainSessions: true,
          },
        ],
      },
    },
    magpie: {
      ready: Promise.resolve({}),
      options: { get: async () => ({ port: 19100 }), set: setOptions },
    },
  };
  const script = readFileSync(new URL("../../magpie/page/boot.js", import.meta.url), "utf8");
  await runInNewContext(script, {
    window,
    location: { hostname: "localhost" },
    setInterval: vi.fn(),
    setTimeout: vi.fn(() => 1),
    clearTimeout: vi.fn(),
    document: {
      getElementById: (id: string) => elements.get(id),
      createElement: () => ({ src: "", remove: vi.fn() }),
      head: { append: (asset: { onload: () => void }) => asset.onload() },
    },
  });
  expect(elements.get("injectionConfigPath")?.textContent).toBe(
    "C:\\Users\\test\\.hindsight\\coding-agent.json"
  );
  expect(elements.get("injectionInstalledVersion")?.textContent).toBe("0.9.1");
  expect(elements.get("injectionInstalledBuildId")?.textContent).toBe("aaaaaaaaaaaa");
  expect(elements.get("injectionTargetVersion")?.textContent).toBe("0.9.1");
  expect(elements.get("injectionTargetBuildId")?.textContent).toBe("bbbbbbbbbbbb");
  expect(elements.get("injectionVersionStatus")?.textContent).toBe("版本或校验码不一致");
  expect(elements.get("injectionUpdate")?.disabled).toBe(false);
  expect(elements.get("hostList")?.innerHTML).toContain("Antigravity (agy)");
  expect(elements.get("hostList")?.innerHTML).toContain('data-host-action="host-uninstall"');
  expect(elements.get("hostList")?.innerHTML).toContain('data-host-action="host-install"');
  expect(elements.get("hostList")?.innerHTML).not.toContain(">更新</button>");
  expect(elements.get("retainStatus")?.textContent).toBe("全局已开启");
  expect(elements.get("retainToggle")?.disabled).toBe(false);
  await handlers.get("retainToggle")!();
  expect(setOptions).toHaveBeenLastCalledWith({
    port: 19100,
    processRequest: {
      action: "retain-disable",
      id: expect.stringMatching(/^\d{13}-[a-z0-9]{10}$/),
    },
  });
  await handlers.get("injectionUpdate")!();
  expect(setOptions).toHaveBeenCalledWith({
    port: 19100,
    processRequest: {
      action: "injection-update",
      id: expect.stringMatching(/^\d{13}-[a-z0-9]{10}$/),
    },
  });
  expect(elements.get("hostList")?.innerHTML).toContain("自动回写已开启");
  expect(elements.get("hostList")?.innerHTML).toContain('data-host-action="host-retain-disable"');
  await handlers.get("hostList")!({
    target: {
      closest: () => ({
        disabled: false,
        dataset: { hostAction: "host-retain-disable", host: "antigravity-cli" },
      }),
    },
  });
  expect(setOptions).toHaveBeenLastCalledWith({
    port: 19100,
    processRequest: {
      action: "host-retain-disable",
      host: "antigravity-cli",
      id: expect.stringMatching(/^\d{13}-[a-z0-9]{10}$/),
    },
  });
});
