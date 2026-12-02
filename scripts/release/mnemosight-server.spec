# -*- mode: python ; coding: utf-8 -*-
"""Build the simplified Hindsight server (API + Admin + static UI) into a PyInstaller onedir bundle."""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files

ROOT = Path(SPECPATH).parents[1]
API_ROOT = ROOT / "hindsight-api-slim"
API_PACKAGE = API_ROOT / "hindsight_api"
UI_DIST = ROOT / "dist" / "ui"

datas = [(str(API_PACKAGE / "alembic"), "hindsight_api/alembic")]
datas += collect_data_files(
    "hindsight_api",
    excludes=["**/_pairwise_c.c", "**/_pairwise_c.pyx"],
)
datas += collect_data_files("text2date")
if (UI_DIST / "index.html").is_file():
    datas.append((str(UI_DIST), "ui"))

pg0_datas, pg0_binaries, pg0_hiddenimports = collect_all("pg0")
datas += pg0_datas

hiddenimports = [
    "hindsight_api.engine.dream._pairwise_c",
    "hindsight_api.api.pake_auth",
    "hindsight_api.api.server_settings",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "asyncpg",
    "pgvector",
    "pgvector.asyncpg",
    "psycopg2",
    "sqlalchemy.dialects.postgresql",
    *pg0_hiddenimports,
]
if sys.platform == "win32":
    hiddenimports += ["winloop", "winloop._noop"]

analysis = Analysis(
    [str(ROOT / "scripts" / "release" / "pyinstaller_entry.py")],
    pathex=[str(API_ROOT)],
    binaries=pg0_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "__main__",
        "pytest",
        "_pytest",
        "pandas.tests",
        "pandas._testing",
        "fsspec.tests",
        "fsspec.conftest",
        "testcontainers",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="mnemosight-server",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
)
coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="mnemosight-server",
)
