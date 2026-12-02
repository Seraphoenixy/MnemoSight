"""Build the Vite UI into hindsight_api/ui and create a cross-platform Python sdist (.tar.gz)."""

from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CP_DIR = ROOT / "hindsight-control-plane"
API_DIR = ROOT / "hindsight-api-slim"
PKG_UI_DIR = API_DIR / "hindsight_api" / "ui"
DIST_UI_DIR = ROOT / "dist" / "ui"
RELEASE_DIR = ROOT / "dist" / "release"

PACKAGE_NAME = "mnemosight_api"
PACKAGE_DIST_NAME = "mnemosight-api"
PACKAGE_VERSION = "1.2.3"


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
    parser = argparse.ArgumentParser(description="Build UI and package mnemosight-api Python sdist")
    parser.add_argument("--skip-ui", action="store_true", help="Skip Vite UI build")
    parser.add_argument("--outdir", default=str(RELEASE_DIR), help="Output directory for Python package")
    args = parser.parse_args()

    if not args.skip_ui:
        vite_bin = ROOT / "node_modules" / ".bin" / ("vite.cmd" if os.name == "nt" else "vite")
        cmd = [str(vite_bin), "build", "--outDir", str(PKG_UI_DIR), "--emptyOutDir"]
        print(f"Building UI -> {PKG_UI_DIR}")
        subprocess.run(cmd, cwd=str(CP_DIR), check=True)
        if DIST_UI_DIR.exists():
            shutil.rmtree(DIST_UI_DIR)
        shutil.copytree(PKG_UI_DIR, DIST_UI_DIR)

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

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
