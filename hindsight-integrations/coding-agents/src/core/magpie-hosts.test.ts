import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import { inspectInjectionVersions, runHostInstaller, updateInjectionRuntime } from "./magpie-hosts";

let root: string;
let home: string;
let installed: string;
let bundle: string;
let siblingPackage: string;
const oldBuildId = "a".repeat(64);
const newBuildId = "b".repeat(64);

function writeRuntime(path: string, version: string, buildId: string, installer = "") {
  mkdirSync(join(path, "dist"), { recursive: true });
  writeFileSync(
    join(path, "package.json"),
    JSON.stringify({ name: "@mnemosight/coding-agents", version })
  );
  writeFileSync(join(path, "dist", "installer.js"), installer);
  writeFileSync(join(path, "dist", "build-id"), `${buildId}\n`);
}

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "magpie-hosts-"));
  home = join(root, "home");
  installed = join(home, ".hindsight", "coding-agents");
  bundle = join(root, "package", "magpie", "dist");
  siblingPackage = join(root, "package", "coding-agents");
  writeRuntime(installed, "0.9.1", oldBuildId, "process.exit(42);");
});

afterEach(() => rmSync(root, { recursive: true, force: true }));

it.each(["install codex", "update"])(
  "deploys and verifies the sibling Coding Agents package with %s",
  async (command) => {
    writeRuntime(
      siblingPackage,
      "0.9.1",
      newBuildId,
      `const { copyFileSync } = require("node:fs");
     if (process.argv.slice(2).join(" ") !== ${JSON.stringify(command)}) process.exit(1);
     copyFileSync(${JSON.stringify(join(siblingPackage, "dist", "build-id"))}, ${JSON.stringify(join(installed, "dist", "build-id"))});`
    );
    expect(inspectInjectionVersions(home, bundle)).toEqual({
      installed: "0.9.1",
      installedBuildId: oldBuildId,
      target: "0.9.1",
      targetBuildId: newBuildId,
      matches: false,
    });
    if (command === "update") {
      await expect(updateInjectionRuntime(home, bundle)).resolves.toBe("0.9.1");
    } else {
      await expect(runHostInstaller("install", "codex", home, bundle)).resolves.toMatchObject({
        version: "0.9.1",
      });
    }
    expect(inspectInjectionVersions(home, bundle).matches).toBe(true);
  }
);

it("rejects an installer that exits successfully without deploying the build", async () => {
  writeRuntime(siblingPackage, "0.9.1", newBuildId);
  await expect(runHostInstaller("install", "codex", home, bundle)).rejects.toThrow("注入校验失败");
});

it("prefers the sibling runtime and supports the legacy parent layout", () => {
  writeRuntime(join(root, "package"), "0.9.0", oldBuildId);
  expect(inspectInjectionVersions(home, bundle).target).toBe("0.9.0");

  writeRuntime(siblingPackage, "0.9.1", newBuildId);
  expect(inspectInjectionVersions(home, bundle)).toMatchObject({
    target: "0.9.1",
    targetBuildId: newBuildId,
  });
});

it("requires a target package for updates even when a runtime is installed", async () => {
  expect(inspectInjectionVersions(home, bundle)).toEqual({
    installed: "0.9.1",
    installedBuildId: oldBuildId,
    target: null,
    targetBuildId: null,
    matches: null,
  });
  await expect(runHostInstaller("install", "codex", home, bundle)).rejects.toThrow("未找到");
});

it("cannot confirm matching versions when an installed runtime has no valid build identity", () => {
  writeRuntime(installed, "0.9.1", "");
  writeRuntime(join(root, "package"), "0.9.1", newBuildId);
  expect(inspectInjectionVersions(home, bundle)).toMatchObject({
    installedBuildId: null,
    targetBuildId: newBuildId,
    matches: null,
  });
});
