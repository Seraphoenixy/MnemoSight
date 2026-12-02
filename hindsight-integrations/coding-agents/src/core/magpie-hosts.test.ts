import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import { inspectInjectionVersions, runHostInstaller, updateInjectionRuntime } from "./magpie-hosts";

let root: string;
let home: string;
let installed: string;
let bundle: string;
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
  writeRuntime(installed, "0.9.1", oldBuildId, "process.exit(42);");
});

afterEach(() => rmSync(root, { recursive: true, force: true }));

it.each(["install codex", "update"])("deploys and verifies the combined package with %s", async (command) => {
  writeRuntime(
    join(root, "package"),
    "0.9.1",
    newBuildId,
    `const { copyFileSync } = require("node:fs");
     if (process.argv.slice(2).join(" ") !== ${JSON.stringify(command)}) process.exit(1);
     copyFileSync(${JSON.stringify(join(root, "package", "dist", "build-id"))}, ${JSON.stringify(join(installed, "dist", "build-id"))});`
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
});

it("finds the development installer and rejects a successful exit that leaves the old version", async () => {
  writeRuntime(join(root, "coding-agents"), "0.9.1", newBuildId);
  const devBundle = join(root, "coding-agents", "magpie", "dist");
  await expect(runHostInstaller("install", "codex", home, devBundle)).rejects.toThrow(
    "注入校验失败"
  );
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
