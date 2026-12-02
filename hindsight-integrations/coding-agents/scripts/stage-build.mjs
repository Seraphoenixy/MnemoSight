import { createHash } from "node:crypto";
import { copyFileSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const hash = createHash("sha256");
const identityFile = "dist/build-id";

function include(path) {
  if (path === identityFile) return;
  const content = readFileSync(join(root, path));
  hash.update(JSON.stringify([path, content.length])).update(content);
}

function includeTree(path) {
  for (const entry of readdirSync(join(root, path), { withFileTypes: true }).sort((left, right) =>
    left.name < right.name ? -1 : left.name > right.name ? 1 : 0
  )) {
    const child = `${path}/${entry.name}`;
    if (entry.isDirectory()) includeTree(child);
    else if (entry.isFile()) include(child);
  }
}

for (const path of ["dist", "hooks", "skill"]) includeTree(path);
for (const path of ["index.js", "package.json", "plugin.json"]) include(path);
writeFileSync(join(root, identityFile), `${hash.digest("hex")}\n`);

for (const path of [
  "dist/index.js",
  "page/boot.js",
  "page/index.html",
  "page/pake.global.js",
  "page/styles.css",
  "package.json",
  "README.md",
]) {
  const output = join(root, "magpie", path);
  mkdirSync(dirname(output), { recursive: true });
  copyFileSync(join(root, "..", "magpie", path), output);
}
