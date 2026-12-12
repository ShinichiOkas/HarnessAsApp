"""comp-graph エントリポイント: `python -m comp_graph_app` または `comp-graph` コマンド。"""

from __future__ import annotations

from .app import build_app


def main() -> None:
    build_app().run()


if __name__ == "__main__":
    main()
