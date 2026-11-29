#!/usr/bin/env python3
"""Build minimal-dependency PyInstaller executables for mnemosight-api and mnemosight-embed."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _run_pyinstaller(
    *,
    name: str,
    entry_script: Path,
    dist_dir: Path,
    work_dir: Path,
    extra_args: list[str],
) -> None:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        name,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir / name),
        "--specpath",
        str(work_dir / "spec"),
        *extra_args,
        str(entry_script),
    ]
    print(f"[build-python-exe] running: {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, check=True, cwd=str(ROOT))


def build_api(dist_dir: Path, work_dir: Path) -> None:
    entry = work_dir / "entry_api.py"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        "from hindsight_api.main import main\n\nif __name__ == '__main__':\n    main()\n",
        encoding="utf-8",
    )

    api_pkg = ROOT / "hindsight-api-slim" / "hindsight_api"
    extra = [
        "--paths",
        str(ROOT / "hindsight-api-slim"),
        "--add-data",
        f"{api_pkg / 'alembic'}{os.pathsep}hindsight_api/alembic",
        "--collect-data",
        "hindsight_api",
        "--collect-data",
        "text2date",
        "--collect-all",
        "pg0",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "asyncpg",
        "--hidden-import",
        "pgvector",
        "--hidden-import",
        "pgvector.asyncpg",
        "--hidden-import",
        "psycopg2",
        "--hidden-import",
        "sqlalchemy.dialects.postgresql",
    ]
    _run_pyinstaller(
        name="mnemosight-api",
        entry_script=entry,
        dist_dir=dist_dir,
        work_dir=work_dir,
        extra_args=extra,
    )


def build_embed(dist_dir: Path, work_dir: Path) -> None:
    entry = work_dir / "entry_embed.py"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        "from hindsight_embed.cli import main\n\nif __name__ == '__main__':\n    main()\n",
        encoding="utf-8",
    )

    extra = [
        "--paths",
        str(ROOT / "hindsight-embed"),
        "--collect-data",
        "hindsight_embed",
    ]
    _run_pyinstaller(
        name="mnemosight-embed",
        entry_script=entry,
        dist_dir=dist_dir,
        work_dir=work_dir,
        extra_args=extra,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "dist" / "python-exe",
        help="Output directory for PyInstaller --onedir bundles",
    )
    parser.add_argument(
        "--target",
        choices=("all", "api", "embed"),
        default="all",
        help="Which executable target to build",
    )
    args = parser.parse_args()

    out_dir = args.output_dir.resolve()
    work_dir = ROOT / "build" / "pyinstaller"
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    if args.target in ("all", "api"):
        if (out_dir / "mnemosight-api").exists():
            shutil.rmtree(out_dir / "mnemosight-api")
        build_api(out_dir, work_dir)
    if args.target in ("all", "embed"):
        if (out_dir / "mnemosight-embed").exists():
            shutil.rmtree(out_dir / "mnemosight-embed")
        build_embed(out_dir, work_dir)

    print(f"[build-python-exe] built artifacts in {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
