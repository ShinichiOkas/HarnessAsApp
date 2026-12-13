"""comp-note エントリポイント: `python -m comp_note_app` または `comp-note` コマンド。"""

from __future__ import annotations

from .app import build_app


def main() -> None:
    build_app().run()


if __name__ == "__main__":
    main()
