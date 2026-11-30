"""PyInstaller entry point for the bundled Embed executable."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from ._frozen import INTERNAL_LLAMA_INSTALL, INTERNAL_REEMBED_WORKER, INTERNAL_UI_BROKER


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if args and args[0] == INTERNAL_UI_BROKER:
        if len(args) != 2:
            print(f"usage: {Path(sys.argv[0]).name} {INTERNAL_UI_BROKER} PAYLOAD", file=sys.stderr)
            return 2
        from ._ui_broker import _run

        _run(Path(args[1]))
        return 0

    if args and args[0] == INTERNAL_LLAMA_INSTALL:
        from hindsight_api.engine.llama_install import main as llama_install_main

        return llama_install_main(args[1:])

    if args and args[0] == INTERNAL_REEMBED_WORKER:
        from .ops.reembed_worker import main as reembed_worker_main

        return reembed_worker_main(args[1:])

    from .cli import main as embed_main

    original_argv = sys.argv
    sys.argv = [original_argv[0], *args]
    try:
        embed_main()
    finally:
        sys.argv = original_argv
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
