"""comp-write エントリポイント: `python -m comp_write_app` または `comp-write` コマンド。"""

from __future__ import annotations

from .app import build_app


def main() -> None:
    build_app().run()


if __name__ == "__main__":
    main()
