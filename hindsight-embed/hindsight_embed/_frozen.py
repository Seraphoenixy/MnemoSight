"""Subprocess commands for helpers bundled into the frozen Embed executable."""

from __future__ import annotations

import sys
from collections.abc import Sequence

INTERNAL_LLAMA_INSTALL = "--internal-llama-install"
INTERNAL_REEMBED_WORKER = "--internal-reembed-worker"
INTERNAL_UI_BROKER = "--internal-ui-broker"
FROZEN_EMBED_MODE = "embed"


def background_module_command(
    module: str,
    internal_flag: str,
    args: Sequence[str] = (),
) -> list[str]:
    """Run a helper module through Python, or through this executable when frozen.

    A PyInstaller executable is not a Python interpreter, so ``-m`` cannot launch
    embedded helpers after freezing. The frozen entry point exposes those helpers
    as private flags instead and dispatches them to the same modules.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, FROZEN_EMBED_MODE, internal_flag, *args]
    return [sys.executable, "-m", module, *args]
