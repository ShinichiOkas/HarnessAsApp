"""comp-graph の盤の型 —— `app.whiteboard(...)` に渡すフックを純関数で提供する。

決まり:
- どのフックも入力を書き換えない・同じ入力から同じ出力（時刻・乱数を使わない）。
- 盤の中身（doc）は v2 の JSON オブジェクト（dict）。状態のノードは常に座標 `(x, y)` を持つ。
  座標の無いものは `load`・`apply` が決定的規則（`_Placer`）で配置する。
- 操作の誤りは例外にせず `OpFailure` で返す。`load` が例外を上げるのは JSON や dict でないときだけ。
- 盤の状態 ＝ ノード・エッジ・`metadata.title`・`metadata.description`。未知キーは落とさずそのまま運ぶ。

op の語彙（9 種）:
  `add_node`・`update_node`・`delete_node`・`add_edge`・`update_edge`・`delete_edge`・
  `move_nodes`・`set_meta`・`arrange`（`spine` / `grid` / `rows` / `fit_frame`）
"""

from __future__ import annotations

import copy
import json
import math
import re
from typing import Any

from comp_sdk._types import REPLACE_ACTION, WILDCARD_KEY, OpFailure

from .layout import estimate_size

Doc = dict[str, Any]
Op = dict[str, Any]

# ----------------------------------------------------------------------------
# 定数
# ----------------------------------------------------------------------------
FORMAT_NAME = "comp-graph/2"
SUFFIX = ".json"
SCRATCHPAD = "data"

FORMAT_VERSION = "2.0.0"

DEFAULT_TITLE = "新規プロジェクト"
DEFAULT_DESCRIPTION = "対話によって作成された連関図"

GRAPH_DOC: dict[str, str] = {
    "about": "comp-graph 連関図・構造図データ。nodes と edges からなる有向グラフ。色はすべて HEX 文字列。",
    "node.type": "UMLステレオタイプ: concept/actor/event/interface/boundary/control/entity/usecase/component/artifact/node/signal/class",
    "node.shape": "形状: box/ellipse/circle/diamond/database/document/frame",
    "node.shape.document": "角が折れた紙の形（文書・チャット・記録）",
    "node.shape.frame": "入れ物の枠（題つきの四角・中のノードを囲む。中身は parent で指す）",
    "node.width / node.height": "ノードの大きさ（正の数。省略時はラベルから決まる。frame は既定 320×200）",
    "node.parent": "このノードが入っている枠（shape が frame のノード）の id。枠は入れ子にできない。枠を動かすと中のノードも動く",
    "node.borderColor": "枠線の色 (HEX)",
    "node.backgroundColor": "背景の塗り色 (HEX)",
    "node.textColor": "文字色 (HEX)",
    "node.borderWidth": "枠線の太さ (数値)",
    "node.rounded": "角を丸くするか (真偽)",
    "node.dashed": "枠線を破線にするか (真偽)",
    "node.x / node.y": "キャンバス上の座標",
    "node.fixed": "位置を固定(ピン留め)するか",
    "node.description": "Markdown 形式の詳細説明",
    "edge.source / edge.target": "接続元 / 接続先の node id",
    "edge.type": "関係の種類 (association, dependency 等)",
    "edge.lineShape": "線の形: curve（曲線・省略時の既定）/ straight（直線）",
    "metadata.doc_id": "この図の ID（会話・履歴・資料の鍵。図の名前やファイルの場所が変わっても同じ図と分かる）",
}

PLACE_GAP_X = 280.0
PLACE_GAP_Y = 140.0
PLACE_COLUMN_HEIGHT = 6
DEFAULT_GRID_COLUMNS = 4
SUMMARY_NODE_LIMIT = 200
SUMMARY_NODE_LINES = 100
SUMMARY_EDGE_LINES = 150
LABEL_WIDTH = 80

SHAPE_FRAME = "frame"
FRAME_TITLE_HEIGHT = 30
FRAME_PAD = 24
ROWS_GAP_X = 80
ROWS_GAP_Y = 50

NODE_PREFIX = "node:"
EDGE_PREFIX = "edge:"
META_KEY = "meta"

_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_LINE_SHAPES = ("curve", "straight")

_MISSING = object()


class _Reject(Exception):
    """1 つの op を当てない理由（`OpFailure.reason` になる）。"""


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _has_xy(node: Any) -> bool:
    return isinstance(node, dict) and _num(node.get("x")) and _num(node.get("y"))


# ----------------------------------------------------------------------------
# v1 -> v2 マイグレーション（未知キーはそのまま保持）
# ----------------------------------------------------------------------------
def migrate_node(n: dict[str, Any]) -> dict[str, Any]:
    n = dict(n)
    if "borderColor" not in n and "color" in n:
        n["borderColor"] = n.pop("color")
    if "backgroundColor" not in n and "fillcolor" in n:
        n["backgroundColor"] = n.pop("fillcolor")
    if "textColor" not in n and "fontcolor" in n:
        n["textColor"] = n.pop("fontcolor")
    if "borderWidth" not in n and "penwidth" in n:
        n["borderWidth"] = n.pop("penwidth")
    if "style" in n:
        style = n.pop("style") or ""
        n.setdefault("rounded", "rounded" in style)
        n.setdefault("dashed", "dashed" in style)
    n.setdefault("rounded", n.get("shape") in (None, "box"))
    n.setdefault("dashed", False)
    n.setdefault("properties", {})
    return n


def migrate_edge(e: dict[str, Any]) -> dict[str, Any]:
    e = dict(e)
    if "source" not in e and "from" in e:
        e["source"] = e.pop("from")
    if "target" not in e and "to" in e:
        e["target"] = e.pop("to")
    e.setdefault("properties", {})
    return e


# ----------------------------------------------------------------------------
# 自動配置
# ----------------------------------------------------------------------------
class _Placer:
    """座標の無いノードの置き場を決定的に決める。"""

    def __init__(self, nodes: dict[str, dict[str, Any]], links: list[tuple[Any, Any]]):
        self.nodes = nodes
        self.links = links
        self._base: tuple[float, float] | None = None
        self._slot = 0

    def _occupied(self, x: float, y: float) -> bool:
        return any(_has_xy(n) and abs(n["x"] - x) < PLACE_GAP_X / 2 and abs(n["y"] - y) < PLACE_GAP_Y / 2
                   for n in self.nodes.values())

    def place(self, node_id: str) -> tuple[float, float]:
        for a, b in self.links:
            if a == node_id and b != node_id:
                other = b
            elif b == node_id and a != node_id:
                other = a
            else:
                continue
            anchor = self.nodes.get(other) if isinstance(other, str) else None
            if _has_xy(anchor):
                k = 0
                while True:
                    x, y = anchor["x"] + PLACE_GAP_X, anchor["y"] + k * PLACE_GAP_Y  # type: ignore[index]
                    if not self._occupied(x, y):
                        return x, y
                    k += 1
        if self._base is None:
            pts = [(n["x"], n["y"]) for n in self.nodes.values() if _has_xy(n)]
            self._base = (max(p[0] for p in pts) + PLACE_GAP_X, min(p[1] for p in pts)) if pts else (0.0, 0.0)
        bx, by = self._base
        while True:
            col, row = divmod(self._slot, PLACE_COLUMN_HEIGHT)
            self._slot += 1
            x, y = bx + col * PLACE_GAP_X, by + row * PLACE_GAP_Y
            if not self._occupied(x, y):
                return x, y


def _index(items: Any) -> tuple[dict[str, dict[str, Any]], list[Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    orphans: list[Any] = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and isinstance(it.get("id"), str) and it["id"]:
            by_id[it["id"]] = it
        else:
            orphans.append(it)
    return by_id, orphans


# ----------------------------------------------------------------------------
# empty / sniff / load / dump
# ----------------------------------------------------------------------------
def empty() -> Doc:
    """新しい空文書。純関数のため時刻は持たない。"""
    return {
        "version": FORMAT_VERSION,
        "_doc": dict(GRAPH_DOC),
        "metadata": {"title": DEFAULT_TITLE, "description": DEFAULT_DESCRIPTION},
        "nodes": [],
        "edges": [],
    }


def sniff(doc: Any) -> bool:
    """この型の図か判定する。`nodes`・`edges` が配列で、全要素が `id`（非空文字列）を持つ dict。"""
    if not isinstance(doc, dict):
        return False
    nodes, edges = doc.get("nodes"), doc.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return False
    return all(isinstance(it, dict) and isinstance(it.get("id"), str) and it["id"] for it in nodes + edges)


def load(data: bytes) -> Doc:
    """バイト列 → doc。v1 → v2 マイグレーションと欠落座標の補完（冪等）。未知キーは保持する。"""
    raw = json.loads(data.decode("utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("graph document must be a JSON object")
    if not (isinstance(raw.get("nodes"), list) and isinstance(raw.get("edges"), list)):
        return raw
    doc = dict(raw)
    meta = dict(doc["metadata"]) if isinstance(doc.get("metadata"), dict) else {}
    meta.setdefault("title", DEFAULT_TITLE)
    meta.setdefault("description", DEFAULT_DESCRIPTION)
    doc["metadata"] = meta
    doc["version"] = FORMAT_VERSION
    doc["_doc"] = dict(GRAPH_DOC)
    nodes_by_id, node_orphans = _index([migrate_node(n) if isinstance(n, dict) else n for n in doc["nodes"]])
    edges_by_id, edge_orphans = _index([migrate_edge(e) if isinstance(e, dict) else e for e in doc["edges"]])
    links = [(e.get("source"), e.get("target")) for e in edges_by_id.values()]
    placer = _Placer(nodes_by_id, links)
    for nid, node in nodes_by_id.items():
        if not _has_xy(node):
            node["x"], node["y"] = placer.place(nid)
    doc["nodes"] = list(nodes_by_id.values()) + node_orphans
    doc["edges"] = list(edges_by_id.values()) + edge_orphans
    return doc


def dump(doc: Doc) -> bytes:
    """doc → UTF-8 JSON バイト列（字下げ 2）。旧 `history` 欄は書き出さない。"""
    out = {k: v for k, v in doc.items() if k != "history"} if isinstance(doc, dict) else doc
    return json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")


# ----------------------------------------------------------------------------
# op の検証
# ----------------------------------------------------------------------------
_NODE_STR_FIELDS = (
    ("label", ("label",)),
    ("type", ("type",)),
    ("shape", ("shape",)),
    ("borderColor", ("borderColor", "color")),
    ("backgroundColor", ("backgroundColor", "fillcolor")),
    ("textColor", ("textColor", "fontcolor")),
    ("description", ("description",)),
    ("parent", ("parent",)),
)
_NODE_BOOL_FIELDS = (("rounded", ("rounded",)), ("dashed", ("dashed",)))
_NODE_NUM_FIELDS = (("borderWidth", ("borderWidth", "penwidth")), ("width", ("width",)), ("height", ("height",)))
_NODE_OPTIONAL_ORDER = ("shape", "borderColor", "backgroundColor", "textColor", "borderWidth", "width", "height",
                        "description")


def _pick(op: Op, names: tuple[str, ...]) -> Any:
    for n in names:
        if op.get(n) is not None:
            return op[n]
    return _MISSING


def _node_fields(op: Op) -> tuple[dict[str, Any], list[str]]:
    fields: dict[str, Any] = {}
    problems: list[str] = []
    for key, names in _NODE_STR_FIELDS:
        v = _pick(op, names)
        if v is _MISSING:
            continue
        if isinstance(v, str):
            fields[key] = v
        else:
            problems.append(f"{key} は文字列で指定してください（{v!r}）")
    for key, names in _NODE_BOOL_FIELDS:
        v = _pick(op, names)
        if v is _MISSING:
            continue
        if isinstance(v, bool):
            fields[key] = v
        else:
            problems.append(f"{key} は真偽で指定してください（{v!r}）")
    for key, names in _NODE_NUM_FIELDS:
        v = _pick(op, names)
        if v is _MISSING:
            continue
        if not _num(v):
            problems.append(f"{key} は数で指定してください（{v!r}）")
        elif key in ("width", "height") and v <= 0:
            problems.append(f"{key} は正の数で指定してください（{v!r}）")
        else:
            fields[key] = v
    props = op.get("properties")
    if props is not None:
        if isinstance(props, dict):
            fields["properties"] = props
        else:
            problems.append(f"properties はオブジェクトで指定してください（{props!r}）")
    return fields, problems


def _xy_from_op(op: Op, *, both: bool) -> tuple[dict[str, Any], list[str]]:
    got: dict[str, Any] = {}
    problems: list[str] = []
    for k in ("x", "y"):
        v = op.get(k)
        if v is None:
            continue
        if _num(v):
            got[k] = v
        else:
            problems.append(f"{k} は数で指定してください（{v!r}）")
    if both and not problems and len(got) == 1:
        problems.append("x と y は両方指定してください（片方だけでは置けません）")
    return got, problems


def _extra_unset(op: Op) -> tuple[dict[str, Any], list[str]]:
    extra = op.get("extra")
    unset = op.get("unset")
    if extra is None:
        extra = {}
    if not isinstance(extra, dict):
        raise _Reject(f"extra はオブジェクトで指定してください（{extra!r}）")
    if "id" in extra:
        raise _Reject("extra に id は書けません")
    if unset is None:
        unset = []
    if not isinstance(unset, list) or not all(isinstance(k, str) and k for k in unset):
        raise _Reject(f"unset は文字列の配列で指定してください（{unset!r}）")
    if "id" in unset:
        raise _Reject("unset に id は書けません")
    return extra, unset


def _apply_extra_unset(item: dict[str, Any], extra: dict[str, Any], unset: list[str]) -> None:
    for k, v in extra.items():
        item[k] = copy.deepcopy(v)
    for k in unset:
        head, dot, rest = k.partition(".")
        if dot and head == "properties":
            if isinstance(item.get("properties"), dict):
                item["properties"].pop(rest, None)
        else:
            item.pop(k, None)


def _edge_style_from_op(op: Op) -> tuple[dict[str, Any], str | None]:
    style: dict[str, Any] = {}
    problems: list[str] = []
    if op.get("width") is not None:
        w = op["width"]
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not (w > 0):
            problems.append(f"width は正の数で指定してください（{w!r}）")
        else:
            style["width"] = w
    if op.get("dashes") is not None:
        d = op["dashes"]
        if isinstance(d, bool):
            style["dashes"] = d
        elif d in ("true", "false"):
            style["dashes"] = d == "true"
        else:
            problems.append(f"dashes は真偽で指定してください（{d!r}）")
    if op.get("arrows") is not None:
        a = op["arrows"]
        if isinstance(a, str):
            style["arrows"] = a
        else:
            problems.append(f"arrows は文字列で指定してください（{a!r}）")
    if op.get("color") is not None:
        c = op["color"]
        if isinstance(c, dict):
            c = c.get("color")
        if isinstance(c, str) and _HEX_COLOR.match(c):
            style["color"] = {"color": c}
        else:
            problems.append(f"color は HEX 文字列で指定してください（{op['color']!r}）")
    if op.get("lineShape") is not None:
        s = op["lineShape"]
        if isinstance(s, str) and s in _LINE_SHAPES:
            style["lineShape"] = s
        else:
            problems.append(f"lineShape は curve / straight のどちらかです（{s!r}）")
    return style, ("; ".join(problems) if problems else None)


# ----------------------------------------------------------------------------
# apply
# ----------------------------------------------------------------------------
class _Work:
    def __init__(self, doc: Any):
        self.doc: dict[str, Any] = copy.deepcopy(doc) if isinstance(doc, dict) else {}
        self.nodes, self.node_orphans = _index(self.doc.get("nodes"))
        self.edges, self.edge_orphans = _index(self.doc.get("edges"))

    def meta_for_write(self) -> dict[str, Any]:
        if not isinstance(self.doc.get("metadata"), dict):
            self.doc["metadata"] = {}
        return self.doc["metadata"]

    def build(self) -> Doc:
        self.doc["nodes"] = list(self.nodes.values()) + self.node_orphans
        self.doc["edges"] = list(self.edges.values()) + self.edge_orphans
        return self.doc


def _need_target(op: Op) -> str:
    tid = op.get("target_id")
    if not isinstance(tid, str) or not tid:
        raise _Reject("action または target_id が欠落しています")
    return tid


def _is_frame(n: Any) -> bool:
    return isinstance(n, dict) and n.get("shape") == SHAPE_FRAME


def _check_container(w: _Work, tid: str, fields: dict[str, Any]) -> None:
    existing = w.nodes.get(tid)
    final_shape = fields.get("shape", existing.get("shape") if existing else None)
    parent = fields.get("parent", _MISSING)
    if parent is _MISSING:
        if final_shape == SHAPE_FRAME and existing is not None and existing.get("parent"):
            raise _Reject(f"ノード '{tid}' は枠 '{existing['parent']}' に入っているので、枠にはできません（枠は入れ子にできません）")
        return
    if parent == "":
        return
    if parent == tid:
        raise _Reject(f"ノード '{tid}' を自分自身には入れられません")
    host = w.nodes.get(parent)
    if host is None:
        raise _Reject(f"入れ先のノード '{parent}' が存在しません（枠は先に add_node で足してください）")
    if not _is_frame(host):
        raise _Reject(f"'{parent}' は枠（shape: frame）ではないので、中にノードを入れられません")
    if final_shape == SHAPE_FRAME:
        raise _Reject(f"枠 '{tid}' を別の枠に入れることはできません（枠は入れ子にできません）")


def _members_of(w: _Work, frame_id: str) -> list[str]:
    return [i for i, n in w.nodes.items() if n.get("parent") == frame_id]


def _apply_container(w: _Work, tid: str, node: dict[str, Any], parent: Any, was_frame: bool) -> None:
    if parent == "":
        node.pop("parent", None)
    elif parent is not _MISSING:
        node["parent"] = parent
    if was_frame and not _is_frame(node):
        for mid in _members_of(w, tid):
            w.nodes[mid].pop("parent", None)


def _op_add_node(w: _Work, placer: _Placer, op: Op) -> Op:
    tid = _need_target(op)
    fields, problems = _node_fields(op)
    exists = tid in w.nodes
    xy, xy_problems = _xy_from_op(op, both=not exists)
    if problems or xy_problems:
        raise _Reject(f"ノード '{tid}' の属性の形が合いません: " + "; ".join(problems + xy_problems))
    _check_container(w, tid, fields)
    parent = fields.pop("parent", _MISSING)
    was_frame = _is_frame(w.nodes.get(tid))
    extra, unset = _extra_unset(op)
    out = dict(op)
    if exists:
        node = w.nodes[tid]
        _merge_node(node, fields, xy)
    else:
        node = {"id": tid, "label": fields.get("label", "新規ノード"), "type": fields.get("type", "concept")}
        if xy:
            node["x"], node["y"] = xy["x"], xy["y"]
        else:
            node["x"], node["y"] = placer.place(tid)
            out["x"], out["y"] = node["x"], node["y"]
        for k in _NODE_OPTIONAL_ORDER:
            if k in fields:
                node[k] = fields[k]
        node["rounded"] = fields.get("rounded", node.get("shape") in (None, "box"))
        node["dashed"] = fields.get("dashed", False)
        node["properties"] = copy.deepcopy(fields.get("properties") or {})
        w.nodes[tid] = node
    _apply_container(w, tid, node, parent, was_frame)
    _apply_extra_unset(node, extra, unset)
    return out


def _merge_node(node: dict[str, Any], fields: dict[str, Any], xy: dict[str, Any]) -> None:
    for k, v in fields.items():
        if k == "properties":
            if not isinstance(node.get("properties"), dict):
                node["properties"] = {}
            node["properties"].update(copy.deepcopy(v))
        else:
            node[k] = v
    node.update(xy)


def _op_update_node(w: _Work, placer: _Placer, op: Op) -> Op:
    tid = _need_target(op)
    if tid not in w.nodes:
        raise _Reject(f"更新対象のノード '{tid}' が存在しません")
    fields, problems = _node_fields(op)
    xy, xy_problems = _xy_from_op(op, both=False)
    if problems or xy_problems:
        raise _Reject(f"ノード '{tid}' の属性の形が合いません: " + "; ".join(problems + xy_problems))
    _check_container(w, tid, fields)
    parent = fields.pop("parent", _MISSING)
    was_frame = _is_frame(w.nodes[tid])
    extra, unset = _extra_unset(op)
    node = w.nodes[tid]
    _merge_node(node, fields, xy)
    _apply_container(w, tid, node, parent, was_frame)
    _apply_extra_unset(node, extra, unset)
    return op


def _op_delete_node(w: _Work, placer: _Placer, op: Op) -> Op:
    tid = _need_target(op)
    if tid not in w.nodes:
        raise _Reject(f"削除対象のノード '{tid}' が存在しません")
    for mid in _members_of(w, tid):
        w.nodes[mid].pop("parent", None)
    del w.nodes[tid]
    for eid in [eid for eid, e in w.edges.items() if e.get("source") == tid or e.get("target") == tid]:
        del w.edges[eid]
    return op


def _edge_ends(op: Op) -> tuple[Any, Any]:
    return op.get("source", op.get("from")), op.get("target", op.get("to"))


def _edge_fields(op: Op, tid: str) -> dict[str, Any]:
    style, bad = _edge_style_from_op(op)
    problems = [bad] if bad else []
    fields: dict[str, Any] = dict(style)
    for k in ("label", "type"):
        v = op.get(k)
        if v is None:
            continue
        if isinstance(v, str):
            fields[k] = v
        else:
            problems.append(f"{k} は文字列で指定してください（{v!r}）")
    props = op.get("properties")
    if props is not None:
        if isinstance(props, dict):
            fields["properties"] = props
        else:
            problems.append(f"properties はオブジェクトで指定してください（{props!r}）")
    if problems:
        raise _Reject(f"エッジ '{tid}' の属性の形が合いません: " + "; ".join(problems))
    return fields


def _merge_edge(edge: dict[str, Any], fields: dict[str, Any]) -> None:
    for k, v in fields.items():
        if k == "properties":
            if not isinstance(edge.get("properties"), dict):
                edge["properties"] = {}
            edge["properties"].update(copy.deepcopy(v))
        else:
            edge[k] = v


def _op_add_edge(w: _Work, placer: _Placer, op: Op) -> Op:
    tid = _need_target(op)
    fields = _edge_fields(op, tid)
    extra, unset = _extra_unset(op)
    source, target = _edge_ends(op)
    exists = tid in w.edges
    if exists:
        ends_ok = all(end is None or end in w.nodes for end in (source, target))
    else:
        ends_ok = source in w.nodes and target in w.nodes
    if not ends_ok:
        raise _Reject(f"エッジの接続先ノードが存在しません (source='{source}', target='{target}')")
    if exists:
        edge = w.edges[tid]
        if source is not None:
            edge["source"] = source
        if target is not None:
            edge["target"] = target
        _merge_edge(edge, fields)
    else:
        edge = {"id": tid, "source": source, "target": target, "label": fields.pop("label", ""),
                "type": fields.pop("type", "association"),
                "properties": copy.deepcopy(fields.pop("properties", None) or {})}
        edge.update(fields)
        w.edges[tid] = edge
    _apply_extra_unset(edge, extra, unset)
    return op


def _op_update_edge(w: _Work, placer: _Placer, op: Op) -> Op:
    tid = _need_target(op)
    fields = _edge_fields(op, tid)
    extra, unset = _extra_unset(op)
    if tid not in w.edges:
        raise _Reject(f"更新対象のエッジ '{tid}' が存在しません")
    source, target = _edge_ends(op)
    for end in (source, target):
        if end is not None and end not in w.nodes:
            raise _Reject(f"エッジの接続先ノードが存在しません (source='{source}', target='{target}')")
    edge = w.edges[tid]
    if source is not None:
        edge["source"] = source
    if target is not None:
        edge["target"] = target
    _merge_edge(edge, fields)
    _apply_extra_unset(edge, extra, unset)
    return op


def _op_delete_edge(w: _Work, placer: _Placer, op: Op) -> Op:
    tid = _need_target(op)
    if tid not in w.edges:
        raise _Reject(f"削除対象のエッジ '{tid}' が存在しません")
    del w.edges[tid]
    return op


def _positions(op: Op) -> dict[str, dict[str, Any]]:
    pos = op.get("positions")
    if not isinstance(pos, dict) or not pos:
        raise _Reject("positions は {id: {x, y}} の空でないオブジェクトで指定してください")
    for nid, p in pos.items():
        if not (isinstance(p, dict) and _num(p.get("x")) and _num(p.get("y"))):
            raise _Reject(f"positions['{nid}'] は {{x, y}}（数）で指定してください（{p!r}）")
    return pos


def _op_move_nodes(w: _Work, placer: _Placer, op: Op) -> Op:
    pos = _positions(op)
    missing = [nid for nid in pos if nid not in w.nodes]
    if missing:
        raise _Reject(f"移動対象のノードが存在しません: {', '.join(map(str, missing))}")
    _place(w, {nid: (p["x"], p["y"]) for nid, p in pos.items()})
    return op


def _place(w: _Work, plan: dict[str, tuple[float, float]]) -> None:
    shifts: dict[str, tuple[float, float]] = {}
    for nid, (x, y) in plan.items():
        node = w.nodes[nid]
        if _is_frame(node) and _has_xy(node):
            shifts[nid] = (x - node["x"], y - node["y"])
    for nid, (x, y) in plan.items():
        w.nodes[nid]["x"], w.nodes[nid]["y"] = x, y
    for fid, (dx, dy) in shifts.items():
        if dx == 0 and dy == 0:
            continue
        for mid in _members_of(w, fid):
            m = w.nodes[mid]
            if mid not in plan and _has_xy(m):
                m["x"], m["y"] = m["x"] + dx, m["y"] + dy


def _op_set_meta(w: _Work, placer: _Placer, op: Op) -> Op:
    given = {k: op[k] for k in ("title", "description") if op.get(k) is not None}
    if not given:
        raise _Reject("set_meta には title か description が要ります")
    for k, v in given.items():
        if not isinstance(v, str):
            raise _Reject(f"{k} は文字列で指定してください（{v!r}）")
    w.meta_for_write().update(given)
    return op


# ---- arrange --------------------------------------------------------------
def _origin_and_gaps(op: Op, first: dict[str, Any]) -> tuple[float, float, float, float]:
    origin = op.get("origin")
    if origin is None:
        ox, oy = first.get("x"), first.get("y")
        if not (_num(ox) and _num(oy)):
            ox = oy = 0
    elif isinstance(origin, dict) and _num(origin.get("x")) and _num(origin.get("y")):
        ox, oy = origin["x"], origin["y"]
    else:
        raise _Reject(f"origin は {{x, y}}（数）で指定してください（{origin!r}）")
    gaps = []
    for k, default in (("gap_x", PLACE_GAP_X), ("gap_y", PLACE_GAP_Y)):
        v = op.get(k, default)
        if v is None:
            v = default
        if not (_num(v) and v > 0):
            raise _Reject(f"{k} は正の数で指定してください（{v!r}）")
        gaps.append(v)
    return float(ox), float(oy), float(gaps[0]), float(gaps[1])


def _id_list(value: Any, what: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(i, str) and i for i in value):
        raise _Reject(f"{what} は id の空でない配列で指定してください（{value!r}）")
    return value


def _stacks(op: Op, key: str, spine: list[str]) -> dict[str, list[str]]:
    raw = op.get(key)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _Reject(f"{key} は {{背骨の id: [id, …]}} で指定してください（{raw!r}）")
    out: dict[str, list[str]] = {}
    for sid, ids in raw.items():
        if sid not in spine:
            raise _Reject(f"{key} の鍵 '{sid}' が spine にありません")
        out[sid] = _id_list(ids, f"{key}['{sid}']")
    return out


def _arrange_plan(w: _Work, op: Op) -> dict[str, tuple[float, float]]:
    layout = op.get("layout")
    if layout == "spine":
        spine = _id_list(op.get("spine"), "spine")
        above, below = _stacks(op, "above", spine), _stacks(op, "below", spine)
        ids = list(spine) + [i for d in (above, below) for v in d.values() for i in v]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise _Reject(f"同じノードを 2 か所に置けません: {', '.join(dup)}")
        missing = [i for i in ids if i not in w.nodes]
        if missing:
            raise _Reject(f"並べる対象のノードが存在しません: {', '.join(missing)}")
        ox, oy, gx, gy = _origin_and_gaps(op, w.nodes[spine[0]])
        plan: dict[str, tuple[float, float]] = {}
        for i, sid in enumerate(spine):
            x = ox + i * gx
            plan[sid] = (x, oy)
            for k, nid in enumerate(above.get(sid, ())):
                plan[nid] = (x, oy - (k + 1) * gy)
            for k, nid in enumerate(below.get(sid, ())):
                plan[nid] = (x, oy + (k + 1) * gy)
        return plan
    if layout == "grid":
        ids = _id_list(op.get("nodes"), "nodes")
        if len(set(ids)) != len(ids):
            raise _Reject("同じノードを 2 か所に置けません")
        missing = [i for i in ids if i not in w.nodes]
        if missing:
            raise _Reject(f"並べる対象のノードが存在しません: {', '.join(missing)}")
        cols = op.get("columns", DEFAULT_GRID_COLUMNS)
        if cols is None:
            cols = DEFAULT_GRID_COLUMNS
        if isinstance(cols, bool) or not isinstance(cols, int) or cols < 1:
            raise _Reject(f"columns は 1 以上の整数で指定してください（{cols!r}）")
        ox, oy, gx, gy = _origin_and_gaps(op, w.nodes[ids[0]])
        return {nid: (ox + (i % cols) * gx, oy + (i // cols) * gy) for i, nid in enumerate(ids)}
    if layout == "rows":
        return _rows_plan(w, op)
    raise _Reject(f"layout は spine / grid / rows / fit_frame のどれかです（{layout!r}）")


def _rows_plan(w: _Work, op: Op) -> dict[str, tuple[float, float]]:
    rows = op.get("rows")
    if (not isinstance(rows, list) or not rows
            or not all(isinstance(r, list) and r and all(isinstance(i, str) and i for i in r) for r in rows)):
        raise _Reject(f"rows は id の空でない配列の配列で指定してください（上の行から順に）（{rows!r}）")
    ids = [i for r in rows for i in r]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise _Reject(f"同じノードを 2 か所に置けません: {', '.join(dup)}")
    missing = [i for i in ids if i not in w.nodes]
    if missing:
        raise _Reject(f"並べる対象のノードが存在しません: {', '.join(missing)}")
    gaps = []
    for k, default in (("gap_x", ROWS_GAP_X), ("gap_y", ROWS_GAP_Y)):
        v = op.get(k, default)
        if v is None:
            v = default
        if not (_num(v) and v >= 0):
            raise _Reject(f"{k} は 0 以上の数で指定してください（{v!r}）")
        gaps.append(v)
    origin = op.get("origin")
    if origin is None:
        placed = [w.nodes[i] for i in ids if _has_xy(w.nodes[i])]
        if len(placed) == len(ids):
            ox = (min(n["x"] for n in placed) + max(n["x"] for n in placed)) / 2
            oy = min(n["y"] for n in placed)
        else:
            ox = oy = 0
    elif isinstance(origin, dict) and _num(origin.get("x")) and _num(origin.get("y")):
        ox, oy = origin["x"], origin["y"]
    else:
        raise _Reject(f"origin は {{x, y}}（数）で指定してください（{origin!r}）")
    sizes = [estimate_size(w.nodes[i]) for i in ids]
    pitch_x = max(sz[0] for sz in sizes) + gaps[0]
    pitch_y = max(sz[1] for sz in sizes) + gaps[1]
    plan: dict[str, tuple[float, float]] = {}
    for r, row in enumerate(rows):
        for c, nid in enumerate(row):
            plan[nid] = (round(ox + (c - (len(row) - 1) / 2) * pitch_x, 1), round(oy + r * pitch_y, 1))
    return plan


def _fit_frame(w: _Work, op: Op) -> None:
    fid = op.get("frame")
    if not isinstance(fid, str) or fid not in w.nodes:
        raise _Reject(f"frame は盤にある枠のノードの id で指定してください（{fid!r}）")
    if not _is_frame(w.nodes[fid]):
        raise _Reject(f"'{fid}' は枠（shape: frame）ではありません（先に shape を frame にしてください）")
    listed = op.get("nodes")
    if listed is None:
        listed = []
    if not isinstance(listed, list) or not all(isinstance(i, str) and i for i in listed):
        raise _Reject(f"nodes は id の配列で指定してください（{listed!r}）")
    bad = [i for i in listed if i not in w.nodes]
    if bad:
        raise _Reject(f"枠に入れるノードが存在しません: {', '.join(bad)}")
    if fid in listed or any(_is_frame(w.nodes[i]) for i in listed):
        raise _Reject("枠を枠に入れることはできません（枠は入れ子にできません）")
    pad = op.get("pad", FRAME_PAD)
    if pad is None:
        pad = FRAME_PAD
    if not (_num(pad) and pad >= 0):
        raise _Reject(f"pad は 0 以上の数で指定してください（{pad!r}）")
    members = list(dict.fromkeys(_members_of(w, fid) + listed))
    if not members:
        raise _Reject(f"枠 '{fid}' の中身がありません（nodes に入れるノードの id を渡してください）")
    if not all(_has_xy(w.nodes[i]) for i in members):
        raise _Reject("座標の無いノードは枠に合わせられません（先に位置を決めてください）")
    boxes = []
    for i in members:
        n = w.nodes[i]
        sw, sh = estimate_size(n)
        boxes.append((n["x"] - sw / 2, n["x"] + sw / 2, n["y"] - sh / 2, n["y"] + sh / 2))
    left, right = min(b[0] for b in boxes) - pad, max(b[1] for b in boxes) + pad
    top, bottom = min(b[2] for b in boxes) - pad - FRAME_TITLE_HEIGHT, max(b[3] for b in boxes) + pad
    frame = w.nodes[fid]
    frame["width"], frame["height"] = round(right - left, 1), round(bottom - top, 1)
    frame["x"], frame["y"] = round((left + right) / 2, 1), round((top + bottom) / 2, 1)
    for i in listed:
        w.nodes[i]["parent"] = fid


def _op_arrange(w: _Work, placer: _Placer, op: Op) -> Op:
    if op.get("layout") == "fit_frame":
        _fit_frame(w, op)
        return op
    plan = _arrange_plan(w, op)
    _place(w, plan)
    return op


_HANDLERS = {
    "add_node": _op_add_node,
    "update_node": _op_update_node,
    "delete_node": _op_delete_node,
    "add_edge": _op_add_edge,
    "update_edge": _op_update_edge,
    "delete_edge": _op_delete_edge,
    "move_nodes": _op_move_nodes,
    "set_meta": _op_set_meta,
    "arrange": _op_arrange,
}
_NEEDS_TARGET = frozenset({"add_node", "update_node", "delete_node", "add_edge", "update_edge", "delete_edge"})


def apply(doc: Doc, ops: list[Op]) -> tuple[Doc, list[Op], list[OpFailure]]:
    """op を順に当てる。当たらないものは `failures` に理由つきで返し、残りは適用する。入力は書き換えない。"""
    w = _Work(doc)
    ops = list(ops)
    links = [_edge_ends(o) for o in ops if isinstance(o, dict) and o.get("action") == "add_edge"]
    placer = _Placer(w.nodes, links)
    applied: list[Op] = []
    failures: list[OpFailure] = []
    for op in ops:
        try:
            if not isinstance(op, dict):
                raise _Reject("操作はオブジェクトで指定してください")
            action = op.get("action")
            handler = _HANDLERS.get(action) if isinstance(action, str) else None
            if not action or not isinstance(action, str):
                raise _Reject("action または target_id が欠落しています")
            if action in _NEEDS_TARGET:
                _need_target(op)
            if handler is None:
                raise _Reject(f"未知の action '{action}'")
            applied.append(handler(w, placer, op))
        except _Reject as e:
            failures.append(OpFailure(op, str(e)))
    return w.build(), applied, failures


# ----------------------------------------------------------------------------
# touches
# ----------------------------------------------------------------------------
def _arrange_ids(op: Op) -> set[str] | None:
    ids: list[Any] = []
    if op.get("layout") == "spine":
        if not isinstance(op.get("spine"), list):
            return None
        ids += op["spine"]
        for key in ("above", "below"):
            stacks = op.get(key) or {}
            if not isinstance(stacks, dict) or not all(isinstance(v, list) for v in stacks.values()):
                return None
            for v in stacks.values():
                ids += v
    elif op.get("layout") == "grid":
        if not isinstance(op.get("nodes"), list):
            return None
        ids += op["nodes"]
    elif op.get("layout") == "rows":
        rows = op.get("rows")
        if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
            return None
        ids += [i for r in rows for i in r]
    elif op.get("layout") == "fit_frame":
        nodes_ = op.get("nodes") or []
        if not isinstance(nodes_, list) or not isinstance(op.get("frame"), str):
            return None
        ids += [op["frame"], *nodes_]
    else:
        return None
    return set(ids) if ids and all(isinstance(i, str) for i in ids) else None


def touches(doc: Doc, op: Op) -> frozenset[str]:
    """op が触る鍵集合を返す。読めない op や未知 action は `{"*"}`。"""
    whole = frozenset({WILDCARD_KEY})
    if not isinstance(op, dict):
        return whole
    action = op.get("action")
    tid = op.get("target_id")
    if action in ("add_node", "update_node") and isinstance(tid, str) and tid:
        return frozenset({NODE_PREFIX + tid})
    if action == "delete_node" and isinstance(tid, str) and tid:
        keys = {NODE_PREFIX + tid}
        nodes_ = doc.get("nodes") if isinstance(doc, dict) else None
        for n in nodes_ if isinstance(nodes_, list) else []:
            if isinstance(n, dict) and isinstance(n.get("id"), str) and n.get("parent") == tid:
                keys.add(NODE_PREFIX + n["id"])
        edges = doc.get("edges") if isinstance(doc, dict) else None
        for e in edges if isinstance(edges, list) else []:
            if isinstance(e, dict) and isinstance(e.get("id"), str) and (e.get("source") == tid or e.get("target") == tid):
                keys.add(EDGE_PREFIX + e["id"])
        return frozenset(keys)
    if action in ("add_edge", "update_edge", "delete_edge") and isinstance(tid, str) and tid:
        return frozenset({EDGE_PREFIX + tid})
    if action == "move_nodes":
        pos = op.get("positions")
        if isinstance(pos, dict) and pos and all(isinstance(k, str) for k in pos):
            keys = {NODE_PREFIX + k for k in pos}
            nodes_ = doc.get("nodes") if isinstance(doc, dict) else None
            for n in nodes_ if isinstance(nodes_, list) else []:
                if isinstance(n, dict) and isinstance(n.get("id"), str) and n.get("parent") in pos:
                    keys.add(NODE_PREFIX + n["id"])
            return frozenset(keys)
        return whole
    if action == "set_meta":
        return frozenset({META_KEY})
    if action == "arrange":
        ids = _arrange_ids(op)
        if not ids:
            return whole
        keys = {NODE_PREFIX + i for i in ids}
        nodes_ = doc.get("nodes") if isinstance(doc, dict) else None
        for n in nodes_ if isinstance(nodes_, list) else []:
            if isinstance(n, dict) and isinstance(n.get("id"), str) and n.get("parent") in ids:
                keys.add(NODE_PREFIX + n["id"])
        return frozenset(keys)
    return whole


# ----------------------------------------------------------------------------
# diff / restore
# ----------------------------------------------------------------------------
_NODE_NAMED = {
    "label": lambda v: isinstance(v, str), "type": lambda v: isinstance(v, str),
    "shape": lambda v: isinstance(v, str), "borderColor": lambda v: isinstance(v, str),
    "backgroundColor": lambda v: isinstance(v, str), "textColor": lambda v: isinstance(v, str),
    "description": lambda v: isinstance(v, str), "borderWidth": _num,
    "width": lambda v: _num(v) and v > 0, "height": lambda v: _num(v) and v > 0,
    "rounded": lambda v: isinstance(v, bool), "dashed": lambda v: isinstance(v, bool),
    "x": _num, "y": _num,
}
_EDGE_NAMED = {
    "label": lambda v: isinstance(v, str), "type": lambda v: isinstance(v, str),
    "arrows": lambda v: isinstance(v, str), "dashes": lambda v: isinstance(v, bool),
    "width": lambda v: _num(v) and v > 0,
    "lineShape": lambda v: isinstance(v, str) and v in _LINE_SHAPES,
}
_NODE_DEFAULT_KEYS = ("label", "type", "x", "y", "rounded", "dashed", "properties")
_EDGE_DEFAULT_KEYS = ("source", "target", "label", "type", "properties")


def _color_named(v: Any) -> str | None:
    if isinstance(v, dict) and set(v) == {"color"} and isinstance(v["color"], str) and _HEX_COLOR.match(v["color"]):
        return v["color"]
    return None


def _to_op_fields(kind: str, key: str, value: Any, out: dict[str, Any], extra: dict[str, Any]) -> None:
    if kind == "edge" and key in ("source", "target"):
        (out if isinstance(value, str) else extra)[key] = value
    elif key == "properties":
        (out if isinstance(value, dict) else extra)[key] = value
    elif kind == "edge" and key == "color":
        hexv = _color_named(value)
        if hexv is not None:
            out["color"] = hexv
        else:
            extra[key] = value
    else:
        table = _NODE_NAMED if kind == "node" else _EDGE_NAMED
        check = table.get(key)
        if check is not None and check(value):
            out[key] = value
        else:
            extra[key] = value


def _build_add_op(kind: str, item: dict[str, Any]) -> Op:
    op: Op = {"action": f"add_{kind}", "target_id": item["id"]}
    fields: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for k, v in item.items():
        if k == "id":
            continue
        if k == "properties" and v == {}:
            continue
        _to_op_fields(kind, k, copy.deepcopy(v), fields, extra)
    op.update(fields)
    if extra:
        op["extra"] = extra
    defaults = _NODE_DEFAULT_KEYS if kind == "node" else _EDGE_DEFAULT_KEYS
    unset = [k for k in defaults if k not in item]
    if unset:
        op["unset"] = unset
    return op


def _build_update_op(kind: str, old: dict[str, Any], new: dict[str, Any]) -> tuple[Op | None, bool]:
    fields: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    unset: list[str] = []
    changed_keys: set[str] = set()
    for k, v in new.items():
        if k == "id":
            continue
        ov = old.get(k, _MISSING)
        if k == "properties" and isinstance(v, dict) and isinstance(ov, dict):
            part = {pk: copy.deepcopy(pv) for pk, pv in v.items() if ov.get(pk, _MISSING) != pv}
            gone = [f"properties.{pk}" for pk in ov if pk not in v]
            if part:
                fields["properties"] = part
            unset += gone
            if part or gone:
                changed_keys.add(k)
            continue
        if ov is not _MISSING and ov == v:
            continue
        changed_keys.add(k)
        _to_op_fields(kind, k, copy.deepcopy(v), fields, extra)
    for k in old:
        if k != "id" and k not in new:
            unset.append(k)
            changed_keys.add(k)
    if not changed_keys:
        return None, False
    op: Op = {"action": f"update_{kind}", "target_id": new["id"]}
    op.update(fields)
    if extra:
        op["extra"] = extra
    if unset:
        op["unset"] = unset
    position_only = (kind == "node" and changed_keys <= {"x", "y"} and not unset
                     and _num(new.get("x")) and _num(new.get("y")) and not _is_frame(new) and not _is_frame(old))
    return op, position_only


def _doc_parts(doc: Any) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    if not isinstance(doc, dict):
        return {}, {}, {}
    meta = doc.get("metadata")
    return _index(doc.get("nodes"))[0], _index(doc.get("edges"))[0], meta if isinstance(meta, dict) else {}


def _diff(old: Doc, new: Doc, keys: set[str] | None) -> list[Op]:
    everything = keys is None or WILDCARD_KEY in keys

    def want(k: str) -> bool:
        return everything or k in (keys or ())

    on, oe, om = _doc_parts(old)
    nn, ne, nm = _doc_parts(new)
    ops: list[Op] = []
    for eid in oe:
        if eid not in ne and want(EDGE_PREFIX + eid):
            ops.append({"action": "delete_edge", "target_id": eid})
    for nid in on:
        if nid not in nn and want(NODE_PREFIX + nid):
            ops.append({"action": "delete_node", "target_id": nid})
    for nid, node in nn.items():
        if nid not in on and want(NODE_PREFIX + nid):
            ops.append(_build_add_op("node", node))
    moves: dict[str, dict[str, Any]] = {}
    for nid, node in nn.items():
        if nid in on and want(NODE_PREFIX + nid):
            op, pos_only = _build_update_op("node", on[nid], node)
            if op is None:
                continue
            if pos_only:
                moves[nid] = {"x": node["x"], "y": node["y"]}
            else:
                ops.append(op)
    if moves:
        ops.append({"action": "move_nodes", "positions": moves})
    for eid, edge in ne.items():
        if eid not in oe and want(EDGE_PREFIX + eid):
            ops.append(_build_add_op("edge", edge))
    for eid, edge in ne.items():
        if eid in oe and want(EDGE_PREFIX + eid):
            op, _ = _build_update_op("edge", oe[eid], edge)
            if op is not None:
                ops.append(op)
    if want(META_KEY):
        changed = {k: nm[k] for k in ("title", "description") if isinstance(nm.get(k), str) and nm.get(k) != om.get(k)}
        if changed:
            ops.append({"action": "set_meta", **changed})
    return ops


def diff(old: Doc, new: Doc) -> list[Op]:
    """2 つの盤状態の差分を op 列に変換する。"""
    return _diff(old, new, None)


def restore(doc: Doc, prev: Doc, keys: set[str]) -> list[Op]:
    """指定キーのみ前の版の値へ戻す op 列を生成する。"""
    return _diff(doc, prev, set(keys))


# ----------------------------------------------------------------------------
# describe
# ----------------------------------------------------------------------------
def _count_nodes_moved(op: Op) -> int:
    pos = op.get("positions")
    return len(pos) if isinstance(pos, dict) else 0


def _count_arranged(op: Op) -> int:
    ids = _arrange_ids(op)
    return len(ids) if ids else 0


def describe(ops: list[Op]) -> str:
    """版の要約（「ノード追加 2・移動 5・線 1・題」の形）。"""
    n_add = n_upd = n_del = n_move = n_arr = n_edge = n_edge_upd = n_edge_del = n_other = 0
    title = desc = replaced = False
    for op in ops or []:
        action = op.get("action") if isinstance(op, dict) else None
        if action == "add_node":
            n_add += 1
        elif action == "update_node":
            n_upd += 1
        elif action == "delete_node":
            n_del += 1
        elif action == "move_nodes":
            n_move += _count_nodes_moved(op)
        elif action == "arrange":
            n_arr += _count_arranged(op)
        elif action == "add_edge":
            n_edge += 1
        elif action == "update_edge":
            n_edge_upd += 1
        elif action == "delete_edge":
            n_edge_del += 1
        elif action == "set_meta":
            title = title or op.get("title") is not None
            desc = desc or op.get("description") is not None
        elif action == REPLACE_ACTION:
            replaced = True
        else:
            n_other += 1
    parts: list[str] = []
    for label, n in (("ノード追加", n_add), ("ノード更新", n_upd), ("ノード削除", n_del), ("移動", n_move),
                     ("整列", n_arr), ("線", n_edge), ("線更新", n_edge_upd), ("線削除", n_edge_del)):
        if n:
            parts.append(f"{label} {n}")
    if title:
        parts.append("題")
    if desc:
        parts.append("説明")
    if replaced:
        parts.append("置き換え")
    if n_other:
        parts.append(f"その他 {n_other}")
    return "・".join(parts) if parts else "変更なし"


# ----------------------------------------------------------------------------
# render_for_llm
# ----------------------------------------------------------------------------
def _fmt_num(v: Any) -> str:
    if not _num(v):
        return "?"
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def _one_line(s: Any, width: int = LABEL_WIDTH) -> str:
    text = " ".join(str(s if s is not None else "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _node_line(n: dict[str, Any]) -> str:
    line = f"{n.get('id')}｜{_one_line(n.get('label'))}｜{n.get('type') or ''}｜({_fmt_num(n.get('x'))}, {_fmt_num(n.get('y'))})"
    if n.get("shape") == SHAPE_FRAME:
        w_, h_ = estimate_size(n)
        line += f"｜枠 {_fmt_num(w_)}×{_fmt_num(h_)}"
    elif n.get("shape") == "document":
        line += "｜文書の形"
    if isinstance(n.get("parent"), str) and n["parent"]:
        line += f"｜枠 {n['parent']} の中"
    return line


def _edge_line(e: dict[str, Any]) -> str:
    label = _one_line(e.get("label"))
    return f"{e.get('id')}: {e.get('source')} → {e.get('target')}" + (f"「{label}」" if label else "")


_SPLIT = re.compile(r"[\s、。，．,.!?！？「」『』（）()\[\]{}<>:：;；/\\・|｜\"'“”‘’]+")


def _matches_focus(node: dict[str, Any], focus: str, tokens: list[str]) -> bool:
    texts = [str(node.get("label") or "").lower(), str(node.get("id") or "").lower()]
    low = focus.lower()
    for t in texts:
        if len(t) >= 2 and t in low:
            return True
    return any(tok in t for tok in tokens for t in texts)


def render_for_llm(doc: Doc, focus: str) -> str:
    """AI エージェント向けに盤のテキスト要約を生成する。"""
    nodes_by_id, _ = _index(doc.get("nodes") if isinstance(doc, dict) else None)
    edges_by_id, _ = _index(doc.get("edges") if isinstance(doc, dict) else None)
    meta = doc.get("metadata") if isinstance(doc, dict) and isinstance(doc.get("metadata"), dict) else {}
    nodes, edges = list(nodes_by_id.values()), list(edges_by_id.values())
    head = f"題: {_one_line(meta.get('title'), 120)}"
    if meta.get("description"):
        head += f"／説明: {_one_line(meta.get('description'), 200)}"
    lines = [head, f"ノード {len(nodes)} 件・エッジ {len(edges)} 件"]
    if len(nodes) <= SUMMARY_NODE_LIMIT:
        lines.append("ノード（id｜label｜type｜(x, y)）:")
        lines += [_node_line(n) for n in nodes] or ["（なし）"]
        lines.append("エッジ（id: 元 → 先「label」）:")
        lines += [_edge_line(e) for e in edges] or ["（なし）"]
        return "\n".join(lines)
    types: dict[str, int] = {}
    for n in nodes:
        types[str(n.get("type") or "-")] = types.get(str(n.get("type") or "-"), 0) + 1
    lines.append("種別ごとの数: " + "・".join(f"{t} {c}" for t, c in sorted(types.items(), key=lambda kv: (-kv[1], kv[0]))))
    tokens = [t.lower() for t in _SPLIT.split(focus or "") if len(t) >= 2]
    hit = [n for n in nodes if _matches_focus(n, focus or "", tokens)]
    shown = hit[:SUMMARY_NODE_LINES]
    lines.append(f"ノードが多いので、関連する語を含む {len(hit)} 件だけを出します"
                 f"（全 {len(nodes)} 件。座標は ( ) の中・ノードの説明は省略）:")
    lines += [_node_line(n) for n in shown] or ["（該当なし）"]
    if len(hit) > len(shown):
        lines.append(f"（ほか {len(hit) - len(shown)} 件は省略）")
    ids = {n["id"] for n in shown}
    near = [e for e in edges if e.get("source") in ids or e.get("target") in ids]
    lines.append(f"これらに繋がるエッジ {len(near)} 件（全 {len(edges)} 件）:")
    lines += [_edge_line(e) for e in near[:SUMMARY_EDGE_LINES]] or ["（なし）"]
    if len(near) > SUMMARY_EDGE_LINES:
        lines.append(f"（ほか {len(near) - SUMMARY_EDGE_LINES} 件は省略）")
    return "\n".join(lines)
