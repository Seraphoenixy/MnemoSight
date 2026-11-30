#!/usr/bin/env python3
"""Build the shared PyInstaller dispatcher for the API and Embed commands."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def verify_accelerator() -> None:
    """Fail the release when the native Dream scanner was not compiled."""
    code = (
        "from hindsight_api.engine.dream._pairwise import ACCELERATOR_BACKEND; "
        "print(ACCELERATOR_BACKEND); "
        "raise SystemExit(0 if ACCELERATOR_BACKEND == 'cython' else 1)"
    )
    env = os.environ.copy()
    env["HINDSIGHT_API_LLM_PROVIDER"] = "openai"
    env["HINDSIGHT_API_LLM_API_KEY"] = "build-only"
    subprocess.run([sys.executable, "-c", code], check=True, cwd=str(ROOT), env=env)


def build_core(dist_dir: Path, work_dir: Path, *, clean: bool) -> None:
    spec = ROOT / "scripts" / "release" / "mnemosight-python.spec"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        *(["--clean"] if clean else []),
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir / "mnemosight-python"),
        str(spec),
    ]
    print(f"[build-python-exe] running: {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, check=True, cwd=str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "dist" / "python-exe",
        help="Output directory for the shared PyInstaller --onedir runtime",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Discard PyInstaller caches and analysis. Release builds should pass this flag.",
    )
    args = parser.parse_args()

    out_dir = args.output_dir.resolve()
    work_dir = ROOT / "build" / "pyinstaller"
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    core_dir = out_dir / "mnemosight-python"
    if core_dir.exists():
        shutil.rmtree(core_dir)
    # Remove outputs from the previous split-runtime layout so packaging cannot
    # accidentally copy an old API or Embed bundle alongside the shared one.
    for legacy_name in ("mnemosight-api", "mnemosight-embed"):
        legacy_dir = out_dir / legacy_name
        if legacy_dir.exists():
            shutil.rmtree(legacy_dir)

    verify_accelerator()
    build_core(out_dir, work_dir, clean=args.clean)
    print(f"[build-python-exe] built shared artifacts in {core_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
