"""Single PyInstaller dispatcher for the bundled API and Embed commands."""

from __future__ import annotations

import sys
from pathlib import Path

MODES = ("api", "embed")


def _mode_and_args() -> tuple[str, list[str]]:
    args = list(sys.argv[1:])
    if args and args[0] in MODES:
        return args[0], args[1:]

    # Keep renamed/copied executables working for debugging and compatibility
    # with the previous two-entrypoint layout.
    executable = Path(sys.argv[0]).stem.lower()
    if "embed" in executable:
        return "embed", args
    if "api" in executable:
        return "api", args
    raise SystemExit(f"usage: {Path(sys.argv[0]).name} <api|embed> [arguments...]")


def main() -> int:
    mode, args = _mode_and_args()
    if mode == "api":
        from hindsight_api.main import main as api_main

        sys.argv = [sys.argv[0], *args]
        api_main()
        return 0

    from hindsight_embed.frozen_entry import main as embed_main

    return embed_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
