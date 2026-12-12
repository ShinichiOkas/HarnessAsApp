"""comp-graph のアプリ固有ツールの登録。

| ツール | 登録 | MCP (AI) | GUI (人) |
|---|---|---|---|
| `comp_graph_layout(direction, scope, undo)` | `@app.tool` | 呼べる（自動整列 / 直前の整列を戻す） | 呼べる |
| `comp_graph_export_home(kind)` | `@app.tool` | 呼べる（住み家の `exports/` へ書き出し） | 呼べる |
| `comp_graph_export(caller, path, kind, content)` | `@app.human_tool` | **出ない** | 窓の保存ダイアログで選んだパスへ SVG・PNG |

MCP 公開ツール合計: 共通 6 本（`docs`, `read`, `write`, `reply`, `listen`, `materials`）＋ 固有 2 本 ＝ 8 本（上限 8）。
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
from pathlib import Path
from typing import Any, Callable

from comp_sdk._types import ToolRefused

from . import export as X
from . import layout as L

log = logging.getLogger("comp_graph.tools")

LAYOUT_NOTE = "自動整列"
LAYOUT_UNDO_NOTE = "整列を戻す"
#: 「AI が直前にした位置の変更」と数える op（`arrange` は盤が座標へ展開するので版には `move_nodes` で残るが両方を許す）
POSITION_ACTIONS = ("move_nodes", "arrange")
AGENT_AUTHOR = "agent"
#: 人だけの書き出しの種類 → 拡張子
EXPORT_KINDS = {"svg": ".svg", "png": ".png"}
#: 書き出しの中身の上限（PNG の base64 を含む）
EXPORT_MAX_BYTES = 40 * 1024 * 1024
PNG_SIGNATURE = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])


def _with_suffix(path: str, suffix: str) -> Path:
    p = Path(path)
    return p if p.suffix.lower() == suffix else p.with_suffix(suffix)


def export_to_path(caller: str, path: str, kind: str, content: str) -> dict[str, Any]:
    """人が選んだパスへ SVG・PNG を書く（`comp_graph_export` の中身）。断るときは `ToolRefused`。"""
    if caller != "human":
        log.warning("refused comp_graph_export from %s: only a person choosing the path in the window may export", caller)
        raise ToolRefused(
            "書き出しは人が窓のダイアログで選んだパスにだけ行います（AI からは使えません。"
            "住み家へ書き出すなら comp_graph_export_home を使ってください）。"
        )
    suffix = EXPORT_KINDS.get(kind)
    if suffix is None:
        raise ToolRefused(f"kind は {'・'.join(EXPORT_KINDS)} のどれかです（JSON は文書のメニューの「書き出し…」）。")
    if not isinstance(path, str) or not path.strip() or not os.path.isabs(path):
        raise ToolRefused("書き出し先のパス（絶対パス）が要ります。")
    if not isinstance(content, str) or not content:
        raise ToolRefused("書き出す中身がありません。")
    if len(content) > EXPORT_MAX_BYTES:
        raise ToolRefused(f"書き出す中身が大きすぎます（{EXPORT_MAX_BYTES // (1024 * 1024)}MB まで）。")
    target = _with_suffix(path.strip(), suffix)
    if kind == "png":
        raw = content.split(",", 1)[1] if content.startswith("data:") else content
        try:
            blob = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as e:
            raise ToolRefused(f"PNG のデータが不正です（{e}）。") from e
        if not blob.startswith(PNG_SIGNATURE):
            raise ToolRefused("PNG のデータではありません。")
        data = blob
    else:
        if "<svg" not in content[:2048]:
            raise ToolRefused("SVG の中身ではありません。")
        data = content.encode("utf-8")
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    except OSError as e:
        log.error("degraded: export to %s failed: %s", target, e)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise ToolRefused(f"書き出せませんでした（{e}）。") from e
    log.info("exported %s (%s, %d bytes)", target, kind, len(data))
    return {"ok": True, "path": str(target), "name": target.name, "kind": kind, "bytes": len(data)}


def _default_board(app: Any) -> Any:
    try:
        return app.board
    except NotImplementedError as e:
        log.warning("degraded: app.board is not available yet (%s)", e)
        raise ToolRefused("盤がまだ使えません（アプリの準備中です）。") from e


def register_tools(app: Any, *, board: Callable[[], Any] | None = None) -> list[str]:
    """アプリ固有ツールを登録する。返りは登録したツール名のリスト。"""
    get_board = board or (lambda: _default_board(app))
    names: list[str] = []

    async def comp_graph_layout(
        direction: str = "LR",
        scope: str | list[str] = "all",
        undo: bool = False,
    ) -> dict[str, Any]:
        """図を自動整列する（または直前の AI による位置変更を戻す）。

        - `undo=False`（既定）: Sugiyama 階層レイアウトで自動整列する。`direction` は `LR`（左→右）か `TB`（上→下）、
          `scope` は `'all'`（全部）か整えるノード id の配列。座標は `move_nodes` の版として盤に当たる。
        - `undo=True`: 履歴から直前の AI による位置変更（`move_nodes` / `arrange`）を探し、
          その後に人が動かしたノードは保護しつつ元の座標へ戻す。
        """
        b = get_board()
        snap = b.snapshot()
        if snap is None:
            raise ToolRefused("文書が開いていません。comp_graph_docs の open か new で開くか作ってください。")

        if undo:
            last = next((c for c in b.history() if c.by == AGENT_AUTHOR), None)
            if last is None:
                raise ToolRefused("AI が行った変更がありません（戻せるものがありません）。")
            if not last.ops or any(isinstance(o, dict) and o.get("action") not in POSITION_ACTIONS for o in last.ops):
                raise ToolRefused(
                    f"AI の直前の変更（rev {last.revision}：{last.summary}）は位置の変更ではないので、ここでは戻しません。"
                )
            before, after = b.doc_at(last.revision - 1), b.doc_at(last.revision)
            if before is None or after is None:
                log.warning("degraded: layout undo cannot read the versions around rev %s", last.revision)
                raise ToolRefused(f"rev {last.revision} の前後の写しが保持の外なので戻せません。")
            old = {n["id"]: (n.get("x"), n.get("y")) for n in before.get("nodes", []) if isinstance(n, dict) and "id" in n}
            new = {n["id"]: (n.get("x"), n.get("y")) for n in after.get("nodes", []) if isinstance(n, dict) and "id" in n}
            now = {n["id"]: (n.get("x"), n.get("y")) for n in snap.doc.get("nodes", []) if isinstance(n, dict) and "id" in n}
            positions: dict[str, dict[str, Any]] = {}
            kept: list[str] = []  # そのあとに動かされた（戻すと人の位置を潰す）ノード
            for nid, pos in new.items():
                was = old.get(nid)
                if was is None or was == pos or None in was:
                    continue
                if now.get(nid) != pos:
                    kept.append(nid)
                    continue
                positions[nid] = {"x": was[0], "y": was[1]}
            info = {"undone_revision": last.revision, "restored": len(positions), "kept_moved_since": kept}
            if not positions:
                msg = (
                    "戻すノードがありません（動かしたノードは、そのあとに別の位置へ動かされています）。"
                    if kept
                    else "戻すノードがありません。"
                )
                return {"ok": True, "changed": False, "revision": snap.revision, "message": msg, **info}
            res = await b.apply(
                [{"action": "move_nodes", "positions": positions}],
                snap.revision,
                by=AGENT_AUTHOR,
                note=LAYOUT_UNDO_NOTE,
                on_conflict="drop",
            )
            out = res.to_json()
            out.update(info)
            if not out.get("ok"):
                log.warning("layout undo: the board refused the move (%s)", out.get("code"))
            return out

        try:
            ops, info = L.layout_ops(snap.doc, direction, scope)
        except L.LayoutError as e:
            raise ToolRefused(str(e)) from e
        if not ops:
            return {
                "ok": True,
                "changed": False,
                "revision": snap.revision,
                "message": "すでに整列済みです（動かすノードはありません）。",
                **info,
            }
        res = await b.apply(ops, snap.revision, by=AGENT_AUTHOR, note=LAYOUT_NOTE, on_conflict="drop")
        out = res.to_json()
        out.update(info)
        if not out.get("ok"):
            log.warning("layout: the board refused the move (%s)", out.get("code"))
        return out

    async def comp_graph_export_home(kind: str = "svg") -> dict[str, Any]:
        """開いている図を住み家（ワークスペース／スクラッチパッド）の exports/ へ書き出す。kind は svg か json（PNG は人が窓から）。パスは受けない。"""
        snap = get_board().snapshot()
        try:
            return await X.export_home(app, snap, kind)
        except X.ExportError as e:
            raise ToolRefused(str(e)) from e

    def comp_graph_export(caller: str, path: str, kind: str, content: str) -> dict[str, Any]:
        """人が窓の保存ダイアログで選んだパスへ図を書き出す（kind は svg か png。png の content は base64 か data URI）。GUI の人専用。"""
        return export_to_path(caller, path, kind, content)

    app.tool(comp_graph_layout)
    names.append("comp_graph_layout")
    app.tool(comp_graph_export_home)
    names.append("comp_graph_export_home")
    app.human_tool(comp_graph_export)
    names.append("comp_graph_export")
    return names
