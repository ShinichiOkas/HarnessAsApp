"""comp-sheet を起動する: `<env の python> -m comp_sheet_app`。"""

from __future__ import annotations

from .app import build_app


def main() -> None:
    build_app().run()


if __name__ == "__main__":
    main()
