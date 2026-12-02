"""Single PyInstaller entrypoint for the bundled Hindsight API + Admin + UI server."""

from __future__ import annotations

import sys


def main() -> int:
    args = list(sys.argv[1:])
    if args and args[0] == "admin":
        from hindsight_api.admin.cli import app as admin_app

        sys.argv = [f"{sys.argv[0]} admin", *args[1:]]
        admin_app()
        return 0

    if args and args[0] == "api":
        args = args[1:]

    from hindsight_api.main import main as api_main

    sys.argv = [sys.argv[0], *args]
    api_main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
