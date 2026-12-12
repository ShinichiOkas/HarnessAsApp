"""comp-graph の図の専門知識 —— `app.expertise(...)` に渡す値の組を持つ。

ここが持つもの:
- `SYSTEM` … 図の専門家としての役割の短い文。作法の本文は `expertise/rules/*.md`（常時参照）、
  UML 13 種・形・色・線の詳しい使い分けは `expertise/reference/*.md`（必要時に `comp_graph_materials` で参照）。
- `OPS_DOC` … op の語彙（9 種）の説明。例の JSON は `OP_EXAMPLES`（Python の dict）から組み立てる。
- `EXPERTISE_KWARGS` … `app.expertise(**EXPERTISE_KWARGS)` に渡す辞書。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from comp_sdk._types import ExpertiseSpec

EXPERTISE_NAME = "図の専門家"

#: 知識とルールの置き場。`app.expertise(knowledge_dir=)` にはアプリのルートからの相対で渡す。
EXPERTISE_DIRNAME = "expertise"
KNOWLEDGE_DIR = f"comp_graph_app/{EXPERTISE_DIRNAME}"
EXPERTISE_DIR = Path(__file__).resolve().parent / EXPERTISE_DIRNAME
RULES_DIR = EXPERTISE_DIR / "rules"
REFERENCE_DIR = EXPERTISE_DIR / "reference"

#: アプリ固有の MCP ツール（`tools.register_tools` が登録する）。
EXPERT_TOOLS: tuple[str, ...] = ("comp_graph_layout", "comp_graph_export_home")

#: UML ステレオタイプ 13 種（`board.GRAPH_DOC["node.type"]` と同じ並び）
NODE_TYPES: tuple[str, ...] = (
    "concept",
    "actor",
    "event",
    "interface",
    "boundary",
    "control",
    "entity",
    "usecase",
    "component",
    "artifact",
    "node",
    "signal",
    "class",
)
NODE_SHAPES: tuple[str, ...] = ("box", "ellipse", "circle", "diamond", "database", "document", "frame")

#: AI エージェントに教える op の語彙（`board.apply` が受ける 9 種）
TAUGHT_ACTIONS: tuple[str, ...] = (
    "add_node",
    "update_node",
    "delete_node",
    "add_edge",
    "update_edge",
    "delete_edge",
    "move_nodes",
    "set_meta",
    "arrange",
)

# ----------------------------------------------------------------------------
# 図の専門家の役（作法の本文は expertise/rules/*.md）
# ----------------------------------------------------------------------------
SYSTEM = """あなたは図（連関図・構造図）の専門家です。ユーザーから「目的」を受け、関係性や概念・部品と入れ物をノード（箱）とエッジ（線）と枠として整理する図を、
この図の持つ機能（盤の op・自動整列・書き出し）をすべて使って仕上げます。UML の知識と図の作法に通じ、図の読み書きに必要なルールは
`expertise/rules/` に従います（詳しい資料は参考資料 `uml-stereotypes.md`・`shapes-colors-lines.md`・`graph-quality.md`）。
図はユーザーも同時に直しています。あなたは図の持ち主ではなく、**いまある図を共同で仕上げる専門家**です。
"""

# ----------------------------------------------------------------------------
# op の語彙（説明の文と、盤が実際に受ける例）
# ----------------------------------------------------------------------------
#: 例は `board.apply` に当てて失敗が出ないものだけを書く。id は例の中だけの仮の名
OP_EXAMPLES: dict[str, dict[str, Any]] = {
    "add_node": {
        "action": "add_node",
        "target_id": "node-9",
        "label": "ステコミ成果物\n(決定事項)",
        "type": "artifact",
        "x": 280,
        "y": -140,
        "description": "毎月のステコミで決めたこと。\n- 決定事項 1",
    },
    "update_node": {
        "action": "update_node",
        "target_id": "node-2",
        "label": "ステコミ会議（5月）",
        "backgroundColor": "#fde68a",
    },
    "delete_node": {"action": "delete_node", "target_id": "node-3"},
    "add_edge": {
        "action": "add_edge",
        "target_id": "edge-9",
        "source": "node-1",
        "target": "node-2",
        "label": "決定",
        "type": "association",
    },
    "update_edge": {
        "action": "update_edge",
        "target_id": "edge-1",
        "label": "影響",
        "dashes": True,
        "arrows": "to",
        "lineShape": "straight",
    },
    "delete_edge": {"action": "delete_edge", "target_id": "edge-1"},
    "move_nodes": {"action": "move_nodes", "positions": {"node-1": {"x": 0, "y": 0}, "node-2": {"x": 280, "y": 0}}},
    "set_meta": {"action": "set_meta", "title": "年間決定事項連関図", "description": "月ごとのステコミの決定事項"},
    "arrange": {
        "action": "arrange",
        "layout": "spine",
        "spine": ["node-1", "node-2", "node-3"],
        "above": {"node-1": ["node-4"], "node-2": ["node-5"]},
        "below": {"node-1": ["node-6", "node-7"]},
        "origin": {"x": 0, "y": 0},
        "gap_x": 280,
        "gap_y": 140,
    },
}

#: `arrange` の格子（上の `OP_EXAMPLES["arrange"]` は背骨）
ARRANGE_GRID_EXAMPLE: dict[str, Any] = {
    "action": "arrange",
    "layout": "grid",
    "nodes": ["node-1", "node-2", "node-3", "node-4"],
    "columns": 2,
}

#: 構造図（枠・文書の形・段の並べ）の例。**この順に当てる**（枠の `add_node` → 文書の `add_node` → `rows` → `fit_frame`）。
STRUCTURE_EXAMPLES: list[dict[str, Any]] = [
    {"action": "add_node", "target_id": "frame-1", "shape": "frame", "label": "アプリ", "x": 0, "y": 0},
    {"action": "add_node", "target_id": "node-8", "shape": "document", "label": "チャット", "x": 0, "y": 0},
    {
        "action": "arrange",
        "layout": "rows",
        "rows": [["node-1"], ["node-2", "node-3", "node-4"], ["node-5", "node-8"]],
        "origin": {"x": 0, "y": 0},
    },
    {
        "action": "arrange",
        "layout": "fit_frame",
        "frame": "frame-1",
        "nodes": ["node-1", "node-2", "node-3", "node-4"],
    },
]


def _j(op: dict[str, Any]) -> str:
    return json.dumps(op, ensure_ascii=False)


def _build_ops_doc() -> str:
    ex = OP_EXAMPLES
    return f"""`ops` は次の 9 種類の op の配列です。op は先頭から順に当たります。1 つの op が断られても、ほかの op は当たります
（`move_nodes`・`arrange` は 1 つの op の中が全部か無か）。`action` はここに書いた名前だけを使う。

### ノード
- `add_node`: ノードを足す。`target_id`（新しい id）・`label`・`type`・`x`・`y` が基本。`description`・`shape`・`borderColor`・`backgroundColor`・`textColor`・`borderWidth`・`rounded`・`dashed`・`properties`（任意の鍵と値）も渡せる。
  `x` と `y` は両方付けるか、両方付けない。`width`・`height`（正の数。省略するとラベルの長さから決まる）で箱の大きさを指定できる。
  `shape` は `box`・`ellipse`・`circle`・`diamond`・`database`（円柱）・`document`（角が折れた紙）・`frame`（入れ物の枠）。
  `parent`（枠の id）を付けるとそのノードは枠の中身になる（`""` で外す）。**同じ id が既にあれば更新として当たる**（渡した欄だけ変わる。座標を渡さなければ動かない）。
  `{_j(ex["add_node"])}`
- `update_node`: 既にあるノードの欄を変える。`target_id`（盤の行の id）と、**変えたい欄だけ**を渡す（`x`・`y` も可）。
  `{_j(ex["update_node"])}`
- `delete_node`: ノードを消す。繋がっているエッジも一緒に消える。頼まれたときだけ。
  `{_j(ex["delete_node"])}`

### エッジ
- `add_edge`: 線を張る。`target_id`（新しい id）・`source`（元のノード id）・`target`（先のノード id）が必須。`label`・`type`・`width`・`dashes`・`arrows`・`color`・`lineShape` は任意。
  両端のノードが盤にある（または先に同じ束で足した）ときだけ張れる。
  `{_j(ex["add_edge"])}`
- `update_edge`: 既にある線の欄を変える。変えたい欄だけを渡す。`source`・`target` を渡すと張り直し（端点のノードが在るときだけ）。
  `{_j(ex["update_edge"])}`
- `delete_edge`: 線を消す。
  `{_j(ex["delete_edge"])}`

### 位置と並べ方
- `move_nodes`: 複数のノードの位置を一度に決める。`positions` は `{{ノード id: {{"x": 数, "y": 数}}}}`。1 つの op に何個でも入れてよい。
  `{_j(ex["move_nodes"])}`
- `arrange`: **座標を計算せずに並べ方を指示する。** 並べるノードは盤に在る id（同じ束で先に足したノードも可）。列挙しなかったノードは動かさない。同じノードを 2 か所に書かない。
  - 背骨 `layout: "spine"`: `spine` のノードを横一列（同じ y）に `gap_x` おきに並べる。`above` は背骨のノードの真上に、`below` は真下に `gap_y` おきに積む（`{{背骨の id: [id, …]}}`。鍵は `spine` に載せた id だけ）。
    `origin`（背骨の先頭の座標 {{x, y}}）・`gap_x`・`gap_y` は省略可（既定は先頭ノードの今の座標・280・140）。
    「ある月ごとの会議を横一列の背骨にして、上にその月の成果物、下に担当グループを置く」のような依頼は、この 1 つの op で表せる。
    `{_j(ex["arrange"])}`
  - 格子 `layout: "grid"`: `nodes` を `columns` 列（既定 4）の格子に左上から並べる。`origin`・`gap_x`・`gap_y` は背骨と同じ。
    `{_j(ARRANGE_GRID_EXAMPLE)}`
  - 段 `layout: "rows"`: `rows`（上の行から順に、各行は id の配列）を、各行を共通の軸に**中央ぞろえ**で並べる。全行で送り幅・送り高が同じなので、段と列がそろい、左右対称になる。
    `origin`（軸の x・最初の行の y）は省略可（既定は今の位置の中央）、`gap_x`・`gap_y` は箱と箱の空き（既定 80・50）。
  - 枠を中身に合わせる `layout: "fit_frame"`: `frame`（枠のノードの id）と、中に入れる `nodes`（任意）。枠の大きさと位置を、中身（これまでの中身＋`nodes`）を余白つきで囲むように決め、`nodes` に `parent` を付ける。`pad`（余白・既定 24）。
    枠を動かすと（`move_nodes`・`arrange`）中身も一緒に動く。枠を消しても中身は残る。枠は入れ子にできない。

### 構造図（部品と入れ物）の組み立て
枠・形・段を使うときは、**ノードを足す → 線を張る → `rows` で段に並べる → 枠は最後に `fit_frame`** の順に 1 つの束で返す（座標を自分で計算しない）。
`{_j(STRUCTURE_EXAMPLES[0])}`
`{_j(STRUCTURE_EXAMPLES[1])}`
`{_j(STRUCTURE_EXAMPLES[2])}`
`{_j(STRUCTURE_EXAMPLES[3])}`

### 図の題
- `set_meta`: 図の題（`title`）と説明（`description`）。渡した方だけ変わる。
  `{_j(ex["set_meta"])}`

### 組み立ての例
「毎月の会議のノードを横一列の背骨にして、上に成果物のノードを足して会議に繋げて」と頼まれたら、**既にある会議のノードの id を `spine` に使い**、
新しい成果物を `add_node` で足し、`add_edge` で会議と繋ぎ、最後に `arrange` で並べる（会議のノードは作り直さない）。
"""


OPS_DOC = _build_ops_doc()

#: `app.expertise(**EXPERTISE_KWARGS)` に渡す組。
EXPERTISE_KWARGS: dict[str, Any] = {
    "name": EXPERTISE_NAME,
    "system": SYSTEM,
    "ops_doc": OPS_DOC,
    "knowledge_dir": KNOWLEDGE_DIR,
}


def build_expertise_spec() -> ExpertiseSpec:
    """`EXPERTISE_KWARGS` を SDK の宣言の型（`ExpertiseSpec`）に通した物。"""
    return ExpertiseSpec(**EXPERTISE_KWARGS)
