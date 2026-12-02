"""Build the unpacked coding-agent/Magpie client and the embeddable server tree."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CP_DIR = ROOT / "hindsight-control-plane"
API_DIR = ROOT / "hindsight-api-slim"
CODING_AGENTS_DIR = ROOT / "hindsight-integrations" / "coding-agents"
MAGPIE_DIR = CODING_AGENTS_DIR / "magpie"
PKG_UI_DIR = API_DIR / "hindsight_api" / "ui"
RELEASE_DIR = ROOT / "dist"

PACKAGE_NAME = "mnemosight_api"
PACKAGE_DIST_NAME = "mnemosight-api"
PACKAGE_VERSION = "1.2.3"

CLIENT_FILES = (
    "dist",
    "hooks",
    "skill",
    "index.js",
    "package.json",
    "plugin.json",
    "cordis.patch.yml",
    "README.md",
)

SERVER_FILES = ("README.md", "pyproject.toml", "setup.py", "MANIFEST.in")

EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".pyd", ".so"}


def _copy_client(outdir: Path) -> Path:
    """Stage the client as a directory; callers upload it without packing."""
    manifest = json.loads((CODING_AGENTS_DIR / "package.json").read_text(encoding="utf-8"))
    destination = outdir / f"mnemosight-coding-agents-{manifest['version']}"
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)

    missing = [name for name in CLIENT_FILES if not (CODING_AGENTS_DIR / name).exists()]
    if missing:
        raise FileNotFoundError(f"Coding Agents build is missing: {', '.join(missing)}")
    for name in CLIENT_FILES:
        source = CODING_AGENTS_DIR / name
        if source.is_dir():
            shutil.copytree(source, destination / name)
        else:
            shutil.copy2(source, destination / name)

    if not MAGPIE_DIR.is_dir():
        raise FileNotFoundError(f"Magpie build is missing: {MAGPIE_DIR}")
    shutil.copytree(
        MAGPIE_DIR,
        destination / "magpie",
        ignore=shutil.ignore_patterns(".runtime"),
    )

    required = (
        destination / "dist" / "build-id",
        destination / "dist" / "installer.js",
        destination / "magpie" / "dist" / "index.js",
        destination / "magpie" / "page" / "index.html",
    )
    absent = [str(path) for path in required if not path.is_file()]
    if absent:
        raise FileNotFoundError(f"Client staging is incomplete: {', '.join(absent)}")
    print(f"Built unpacked client -> {destination}")
    return destination


def _copy_server(outdir: Path) -> Path:
    """Stage the installable server tree; callers upload it without packing."""
    destination = outdir / f"{PACKAGE_NAME}-{PACKAGE_VERSION}"
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)

    for name in SERVER_FILES:
        source = API_DIR / name
        if source.is_file():
            shutil.copy2(source, destination / name)

    (destination / "PKG-INFO").write_text(
        f"Metadata-Version: 2.1\nName: {PACKAGE_DIST_NAME}\nVersion: {PACKAGE_VERSION}\n",
        encoding="utf-8",
    )

    source_package = API_DIR / "hindsight_api"
    for item in sorted(source_package.rglob("*")):
        if "__pycache__" in item.parts or item.suffix in EXCLUDED_SUFFIXES:
            continue
        relative = item.relative_to(API_DIR)
        target = destination / relative
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)

    required = (
        destination / "hindsight_api" / "ui" / "index.html",
        destination / "hindsight_api" / "engine" / "dream" / "_pairwise_c.pyx",
    )
    absent = [str(path) for path in required if not path.is_file()]
    if absent:
        raise FileNotFoundError(f"Server staging is incomplete: {', '.join(absent)}")
    print(f"Built unpacked server -> {destination}")
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build the unpacked coding-agent/Magpie client and the embeddable server tree"
    )
    parser.add_argument("--skip-sdk", action="store_true", help="Skip the TypeScript SDK prerequisite build")
    parser.add_argument("--skip-client", action="store_true", help="Skip the coding-agent/Magpie client")
    parser.add_argument("--skip-server", action="store_true", help="Skip the embeddable server tree")
    parser.add_argument("--skip-ui", action="store_true", help="Skip Vite UI build")
    parser.add_argument("--outdir", default=str(RELEASE_DIR), help="Directory for the unpacked artifacts")
    args = parser.parse_args()
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    npm_bin = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if (not args.skip_sdk or not args.skip_client or not args.skip_ui) and npm_bin is None:
        raise FileNotFoundError("npm is required for JavaScript build artifacts")

    if not args.skip_sdk:
        assert npm_bin is not None
        print("Building TypeScript SDK prerequisite")
        subprocess.run(
            [npm_bin, "run", "build", "-w", "@mnemosight/client"],
            cwd=str(ROOT),
            check=True,
        )

    for stale in (ROOT / "dist" / "sdk", ROOT / "dist" / "ui"):
        if stale.exists():
            shutil.rmtree(stale)

    if not args.skip_client:
        assert npm_bin is not None
        print("Building coding-agent and Magpie integration")
        subprocess.run([npm_bin, "run", "build"], cwd=str(CODING_AGENTS_DIR), check=True)
        _copy_client(outdir)

    if not args.skip_ui:
        if npm_bin is None:
            raise FileNotFoundError("npm is required to build the UI")
        vite_bin = ROOT / "node_modules" / ".bin" / ("vite.cmd" if os.name == "nt" else "vite")
        cmd = [str(vite_bin), "build", "--outDir", str(PKG_UI_DIR), "--emptyOutDir"]
        print(f"Building API-embedded UI -> {PKG_UI_DIR}")
        subprocess.run(cmd, cwd=str(CP_DIR), check=True)

    if not args.skip_server:
        _copy_server(outdir)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
