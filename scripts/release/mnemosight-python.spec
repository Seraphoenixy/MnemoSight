# -*- mode: python ; coding: utf-8 -*-
"""Build the API and Embed dispatcher into one shared onedir runtime."""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files

ROOT = Path(SPECPATH).parents[1]
API_ROOT = ROOT / "hindsight-api-slim"
EMBED_ROOT = ROOT / "hindsight-embed"
API_PACKAGE = API_ROOT / "hindsight_api"

datas = [(str(API_PACKAGE / "alembic"), "hindsight_api/alembic")]
datas += collect_data_files(
    "hindsight_api",
    excludes=["**/_pairwise_c.c", "**/_pairwise_c.pyx"],
)
datas += collect_data_files("text2date")
pg0_datas, pg0_binaries, pg0_hiddenimports = collect_all("pg0")
datas += pg0_datas
datas += collect_data_files("hindsight_embed")

hiddenimports = [
    "hindsight_api.engine.dream._pairwise_c",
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
    # Uvicorn imports the factory by name; the native Winloop module imports
    # _noop internally, so PyInstaller cannot infer either import.
    hiddenimports += ["winloop", "winloop._noop"]

analysis = Analysis(
    [str(ROOT / "scripts" / "release" / "pyinstaller_entry.py")],
    pathex=[str(API_ROOT), str(EMBED_ROOT)],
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
    name="mnemosight-python",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="mnemosight-python",
)
