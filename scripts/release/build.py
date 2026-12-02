"""Build the coding-agent/Magpie client package, embedded UI, and Python sdist."""

from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CP_DIR = ROOT / "hindsight-control-plane"
API_DIR = ROOT / "hindsight-api-slim"
CODING_AGENTS_DIR = ROOT / "hindsight-integrations" / "coding-agents"
MAGPIE_DIR = ROOT / "hindsight-integrations" / "magpie"
PKG_UI_DIR = API_DIR / "hindsight_api" / "ui"
RELEASE_DIR = ROOT / "dist"

PACKAGE_NAME = "mnemosight_api"
PACKAGE_DIST_NAME = "mnemosight-api"
PACKAGE_VERSION = "1.2.3"


def _bundle_client_archive(source_archive: Path, magpie_dir: Path, target_archive: Path) -> None:
    """Add the Magpie plugin to the coding-agent npm archive."""
    if target_archive.exists():
        target_archive.unlink()

    with tarfile.open(source_archive, "r:gz") as source, tarfile.open(target_archive, "w:gz") as target:
        for member in source:
            contents = source.extractfile(member) if member.isfile() else None
            target.addfile(member, contents)

        for item in sorted(magpie_dir.rglob("*")):
            if item.is_file():
                archive_path = f"package/magpie/{item.relative_to(magpie_dir).as_posix()}"
                target.add(item, arcname=archive_path, recursive=False)


def _build_sdist_stdlib(outdir: Path) -> Path:
    """Create a PEP-compliant .tar.gz sdist using stdlib tarfile (no setuptools needed)."""
    archive_name = f"{PACKAGE_NAME}-{PACKAGE_VERSION}"
    archive_path = outdir / f"{archive_name}.tar.gz"
    excluded_suffixes = {".pyc", ".pyo", ".pyd", ".so"}

    with tarfile.open(archive_path, "w:gz") as tf:
        for fname in ("README.md", "pyproject.toml", "setup.py", "MANIFEST.in"):
            fpath = API_DIR / fname
            if fpath.is_file():
                tf.add(fpath, arcname=f"{archive_name}/{fname}")

        pkg_info = f"Metadata-Version: 2.1\nName: {PACKAGE_DIST_NAME}\nVersion: {PACKAGE_VERSION}\n".encode("utf-8")
        info = tarfile.TarInfo(f"{archive_name}/PKG-INFO")
        info.size = len(pkg_info)
        tf.addfile(info, io.BytesIO(pkg_info))

        pkg_root = API_DIR / "hindsight_api"
        for item in sorted(pkg_root.rglob("*")):
            if "__pycache__" in item.parts or item.suffix in excluded_suffixes:
                continue
            if item.is_file():
                rel = item.relative_to(API_DIR).as_posix()
                tf.add(item, arcname=f"{archive_name}/{rel}")

    return archive_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build the combined coding-agent/Magpie package, embedded UI, and Python sdist"
    )
    parser.add_argument("--skip-sdk", action="store_true", help="Skip the TypeScript SDK prerequisite build")
    parser.add_argument("--skip-client", action="store_true", help="Skip the combined coding-agent/Magpie package")
    parser.add_argument("--skip-ui", action="store_true", help="Skip Vite UI build")
    parser.add_argument("--outdir", default=str(RELEASE_DIR), help="Output directory for release artifacts")
    args = parser.parse_args()
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    npm_bin = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if (not args.skip_sdk or not args.skip_client) and npm_bin is None:
        raise FileNotFoundError("npm is required for JavaScript build artifacts")

    if not args.skip_sdk:
        assert npm_bin is not None
        print("Building TypeScript SDK prerequisite")
        subprocess.run(
            [npm_bin, "run", "build", "-w", "@mnemosight/client"],
            cwd=str(ROOT),
            check=True,
        )

    stale_dist_sdk = ROOT / "dist" / "sdk"
    if stale_dist_sdk.exists():
        shutil.rmtree(stale_dist_sdk)
    stale_dist_ui = ROOT / "dist" / "ui"
    if stale_dist_ui.exists():
        shutil.rmtree(stale_dist_ui)
    stale_dist_client = ROOT / "dist" / "client"
    if stale_dist_client.exists():
        shutil.rmtree(stale_dist_client)

    if not args.skip_client:
        assert npm_bin is not None
        print("Building coding-agent and Magpie integration")
        subprocess.run([npm_bin, "run", "build"], cwd=str(CODING_AGENTS_DIR), check=True)

        coding_agent_required = (
            CODING_AGENTS_DIR / "dist" / "mcp-server.js",
            CODING_AGENTS_DIR / "hooks" / "hooks.json",
            CODING_AGENTS_DIR / "plugin.json",
        )
        magpie_required = (
            MAGPIE_DIR / "dist" / "index.js",
            MAGPIE_DIR / "page" / "index.html",
            MAGPIE_DIR / "page" / "pake.global.js",
            MAGPIE_DIR / "package.json",
        )
        missing = [str(path) for path in (*coding_agent_required, *magpie_required) if not path.is_file()]
        if missing:
            raise FileNotFoundError(f"Combined client package is missing: {', '.join(missing)}")

        with tempfile.TemporaryDirectory(prefix="mnemosight-client-") as temp_dir:
            pack_dir = Path(temp_dir) / "pack"
            magpie_stage = Path(temp_dir) / "magpie"
            pack_dir.mkdir()
            magpie_stage.mkdir()

            subprocess.run(
                [npm_bin, "pack", "--pack-destination", str(pack_dir)],
                cwd=str(CODING_AGENTS_DIR),
                check=True,
            )
            archives = list(pack_dir.glob("*.tgz"))
            if len(archives) != 1:
                raise RuntimeError(f"Expected one coding-agent archive, found {len(archives)}")

            shutil.copytree(MAGPIE_DIR / "dist", magpie_stage / "dist")
            shutil.copytree(
                MAGPIE_DIR / "page",
                magpie_stage / "page",
                ignore=shutil.ignore_patterns(".runtime"),
            )
            for filename in ("package.json", "README.md"):
                shutil.copy2(MAGPIE_DIR / filename, magpie_stage / filename)

            _bundle_client_archive(archives[0], magpie_stage, outdir / archives[0].name)

    if not args.skip_ui:
        if npm_bin is None:
            raise FileNotFoundError("npm is required to build the UI")
        vite_bin = ROOT / "node_modules" / ".bin" / ("vite.cmd" if os.name == "nt" else "vite")
        cmd = [str(vite_bin), "build", "--outDir", str(PKG_UI_DIR), "--emptyOutDir"]
        print(f"Building API-embedded UI -> {PKG_UI_DIR}")
        subprocess.run(cmd, cwd=str(CP_DIR), check=True)

    try:
        import setuptools  # noqa: F401

        subprocess.run(
            [sys.executable, "setup.py", "sdist", "--dist-dir", str(outdir)],
            cwd=str(API_DIR),
            check=True,
        )
    except ImportError:
        archive_path = _build_sdist_stdlib(outdir)
        size_mb = archive_path.stat().st_size / (1024 * 1024)
        print(f"Built Python sdist -> {archive_path} ({size_mb:.2f} MB)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
