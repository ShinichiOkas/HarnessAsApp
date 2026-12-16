"""comp-pad を起動する: `python -m comp_pad_app` または `comp-pad`。"""

from __future__ import annotations

from .app import build_app


def main() -> None:
    build_app().run()


if __name__ == "__main__":
    main()
