import { createHash } from "node:crypto";
import {
  copyFileSync,
  cpSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const defaultOutdir = fileURLToPath(new URL("../../../dist/client/", import.meta.url));
const args = process.argv.slice(2);
if (args.length && (args.length !== 2 || args[0] !== "--outdir" || !args[1])) {
  throw new Error("Usage: stage-build.mjs [--outdir DIRECTORY]");
}
const outdir = resolve(args[1] ?? defaultOutdir);
const { version } = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
if (typeof version !== "string" || !/^\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.+-]+)?$/.test(version)) {
  throw new Error("Invalid Coding Agents package version");
}
const destination = join(outdir, `mnemosight-coding-agents-${version}`);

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

const clientEntries = [
  "dist",
  "hooks",
  "skill",
  "index.js",
  "package.json",
  "plugin.json",
  "cordis.patch.yml",
  "README.md",
];
for (const path of clientEntries) {
  const nested = relative(join(root, path), outdir);
  if (!isAbsolute(nested) && nested !== ".." && !nested.startsWith(`..${sep}`)) {
    throw new Error(`Build output must be outside the source entry: ${join(root, path)}`);
  }
}
const magpieFiles = [
  "dist/index.js",
  "page/boot.js",
  "page/index.html",
  "page/pake.global.js",
  "page/styles.css",
  "package.json",
  "README.md",
];

// Mirror hindsight-integrations so source installs and both build entry points
// resolve the same sibling Coding Agents package. A file
// allowlist also keeps the plugin's generated page/.runtime state out of releases.
mkdirSync(outdir, { recursive: true });
const staging = mkdtempSync(join(outdir, ".mnemosight-client-"));
try {
  const codingAgents = join(staging, "coding-agents");
  mkdirSync(codingAgents);
  for (const path of clientEntries) {
    cpSync(join(root, path), join(codingAgents, path), { recursive: true });
  }
  for (const path of magpieFiles) {
    const output = join(staging, "magpie", path);
    mkdirSync(dirname(output), { recursive: true });
    copyFileSync(join(root, "..", "magpie", path), output);
  }
  // Stage and validate before replacing a previous version of this artifact.
  const installer = join(codingAgents, "dist", "installer.js");
  if (!statSync(installer).isFile())
    throw new Error(`Missing Coding Agents installer: ${installer}`);
  rmSync(destination, { recursive: true, force: true });
  renameSync(staging, destination);
} finally {
  rmSync(staging, { recursive: true, force: true });
}
console.log(`Built unpacked client -> ${destination}`);
