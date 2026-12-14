"""操作配列の検証と適用（SLD-13・SLD-16・SLD-17・仕様 §9.2・§9.3・§3.2.3・§20.4）。

- **全部か無しか**: 配列全体をメモリ上の Presentation に順に当てる。1 つでも不正なら `OperationError`
  （呼び出し側が保存しない）。ここは**メモリ上だけ**を触り、ファイルへは書かない。
- 検証は 2 段: ①形（未知の action・未知のキー・型・百分率）を**全操作について**まとめて検べる
  ②宛先・保護要素・run またぎなどの意味を**順に当てながら**検べる（前の操作の結果に依るため）。
- 保護要素（chart／smartart／media／group／ole）は編集・移動・削除を拒否する。それを含むスライドの
  `delete_slide` も拒否する。アニメーションが参照する図形の削除は U-11 の測定結果が出るまで拒否する。
  ただし **comp-slide が作ったグラフ・グループ（図形名の接頭辞 `comp-chart`／`comp-group`）は保護しない**（§20.5 V-1）。
- 書式（フォント・色・塗り・線・配置・表・背景）の操作は §20.4 で足した（N-4 は §20 で解除。§20.5 V-7）。
  未対応のキーは**黙って無視せず**拒否する。
- **操作の登録は表引き**: `register_action(名前, 必須キー, 任意キー, check=形の検証, apply=適用)` が `ACTIONS`・`_CHECKS`・
  `_HANDLERS` を埋める。後続の操作（コネクタ・アイコン・グラフ…）はファイル末尾の表へ 1 行足すだけでよい。
"""
from __future__ import annotations

import difflib
import logging
import re
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from lxml import etree
from pptx.enum.shapes import MSO_SHAPE, PP_PLACEHOLDER
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.text.text import _Paragraph

from . import connectors, contrast, fmt, fontcheck, partnames
from .citations import strip_cite_ids
from .model import (
    FOOTER_PLACEHOLDER_TYPES,
    IMAGE_SUFFIXES,
    animated_shape_ids,
    is_comp_made,
    is_protected,
    shape_kind,
    slide_protected_reasons,
)

logger = logging.getLogger(__name__)

P14_NS = "http://schemas.microsoft.com/office/powerpoint/2010/main"
_IMAGE_SUFFIXES = IMAGE_SUFFIXES   # model.py と共通（画像の取り込み API と同じ許可リスト）

# `add_shape` の kind。**① 既存の別名 14 個**（従来の対応のまま）＋**② python-pptx `MSO_SHAPE` のメンバー名を小文字にしたもの**
# （§20.4.3。`pentagon` は別名が先＝五角形の矢印 homePlate。正五角形は `regular_pentagon`）
_SHAPE_ALIASES: dict[str, MSO_SHAPE] = {
    "rectangle": MSO_SHAPE.RECTANGLE,
    "rounded_rectangle": MSO_SHAPE.ROUNDED_RECTANGLE,
    "oval": MSO_SHAPE.OVAL,
    "triangle": MSO_SHAPE.ISOSCELES_TRIANGLE,
    "diamond": MSO_SHAPE.DIAMOND,
    "hexagon": MSO_SHAPE.HEXAGON,
    "right_arrow": MSO_SHAPE.RIGHT_ARROW,
    "left_arrow": MSO_SHAPE.LEFT_ARROW,
    "up_arrow": MSO_SHAPE.UP_ARROW,
    "down_arrow": MSO_SHAPE.DOWN_ARROW,
    "chevron": MSO_SHAPE.CHEVRON,
    "pentagon": MSO_SHAPE.PENTAGON,  # 五角形の矢印（homePlate）
    "star": MSO_SHAPE.STAR_5_POINT,
    "plus": MSO_SHAPE.CROSS,
}


def _build_shape_kinds() -> dict[str, MSO_SHAPE]:
    kinds = dict(_SHAPE_ALIASES)
    for member in MSO_SHAPE:
        if member.name in ("MIXED", "NOT_PRIMITIVE"):  # プリセットの形を持たないメンバー
            continue
        kinds.setdefault(member.name.lower(), member)
    return kinds


SHAPE_KINDS: dict[str, MSO_SHAPE] = _build_shape_kinds()

_TARGET_KEYS = {"shape", "ph"}
# action → (必須キー, 任意キー, 図形の宛先(shape|ph)を取るか)。`register_action` が埋める
ACTIONS: dict[str, tuple[frozenset, frozenset, bool]] = {}
_CHECKS: dict[str, Callable[[dict], "str | None"]] = {}   # action → 形の検証（共通の検証のあとに呼ぶ）
_HANDLERS: dict[str, Callable] = {}                       # action → 適用 (ctx, op)


def register_action(name: str, required, optional, *, takes_target: bool = False,
                    check: Callable[[dict], "str | None"] | None = None, apply: Callable) -> None:
    """操作を 1 行で登録する（表引き）。`check` は共通の検証（キー・宛先・slide）のあとの個別の形の検証。"""
    if name in ACTIONS:
        raise ValueError(f"action {name!r} は登録済みです")
    ACTIONS[name] = (frozenset(required), frozenset(optional), takes_target)
    if check is not None:
        _CHECKS[name] = check
    _HANDLERS[name] = apply


# 書式のキー（Para・format_text・add_paragraph・format_cells が共有）
_FMT_KEYS = fmt.RUN_KEYS | fmt.PARA_FMT_KEYS
# 図形に付ける見た目（add_shape・format_shape）
_STYLE_KEYS = frozenset({"fill", "line", "rotation", "adjustments", "shadow", "link"})


class OperationError(Exception):
    """操作配列の拒否。`index` は配列内の位置（None は配列全体）。"""

    def __init__(self, reason: str, index: int | None = None):
        prefix = f"操作 {index} 番: " if index is not None else ""
        super().__init__(prefix + reason)
        self.reason = reason
        self.index = index

    def with_index(self, index: int) -> "OperationError":
        return OperationError(self.reason, index)


# ---------------------------------------------------------------------------
# ① 形の検証（全操作をまとめて）
# ---------------------------------------------------------------------------

_is_int = fmt.is_int
_is_num = fmt.is_num


def _check_slide_ref(v: Any, name: str = "slide") -> str | None:
    if _is_int(v) or (isinstance(v, str) and v.strip()):
        return None
    return f"{name} は slide_id の整数か、同じ配列内の add_slide の ref（文字列）で指定してください"


def _check_slide_no(v: Any) -> str | None:
    if _is_int(v) and v >= 1:
        return None
    return "slide_no は何枚目か（1 始まりの整数。「デッキの状態」の slides[].no）です"


def _is_shape_ref(v: Any) -> bool:
    return _is_int(v) or (isinstance(v, str) and bool(v.strip()) and not v.strip().isdigit())


def _check_shape_ref(v: Any, name: str = "shape") -> str | None:
    if _is_shape_ref(v):
        return None
    return f"{name} は shape_id の整数か、同じ配列内で先に作った図形の ref（数字だけではない文字列）です"


def _check_ref(v: Any) -> str | None:
    if isinstance(v, str) and v and not v.strip().isdigit():
        return None
    return "ref は数字だけではない文字列です"


def _check_paragraphs(v: Any) -> str | None:
    if not isinstance(v, list) or not v:
        return "paragraphs は 1 件以上の {text か runs, level?, 書式…} の配列です（文字を空にするなら text を空文字に）"
    for i, p in enumerate(v):
        msg = fmt.check_para(p, f"paragraphs[{i}]")
        if msg:
            return msg
    return None


def _check_box(v: Any, *, need_h: bool = True) -> str | None:
    if not isinstance(v, dict):
        return "box は {x, y, w, h}（スライドの幅・高さに対する百分率 0〜100）の辞書です"
    allowed = {"x", "y", "w", "h"}
    required = {"x", "y", "w", "h"} if need_h else {"x", "y", "w"}
    extra = set(v) - allowed
    missing = required - set(v)
    if extra or missing:
        return f"box のキーが不正です（必須 {sorted(required)}・余分 {sorted(extra)}・不足 {sorted(missing)}）"
    for k in v:
        if not _is_num(v[k]):
            return f"box.{k} は数値（百分率）です"
    if not (0 <= v["x"] <= 100 and 0 <= v["y"] <= 100):
        return "box.x と box.y は 0〜100（百分率）です"
    if v["w"] <= 0 or ("h" in v and v["h"] <= 0):
        return "box.w と box.h は正の数（百分率）です"
    if v["x"] + v["w"] > 100.01 or ("h" in v and v["y"] + v["h"] > 100.01):
        return "box がスライドの外へはみ出します（x+w と y+h は 100 以下の百分率）"
    return None


def _check_range(v: Any) -> str | None:
    if not isinstance(v, dict) or set(v) - {"row", "col", "rows", "cols"} or not {"row", "col"} <= set(v):
        return "range は {row, col, rows?, cols?}（0 起点・矩形）の辞書です"
    for k in ("row", "col"):
        if not (_is_int(v[k]) and v[k] >= 0):
            return f"range.{k} は 0 以上の整数です"
    for k in ("rows", "cols"):
        if k in v and not (_is_int(v[k]) and v[k] >= 1):
            return f"range.{k} は 1 以上の整数です"
    return None


def _check_weights(v: Any, name: str, *, count: int | None = None, allow_null: bool = False) -> str | None:
    if not isinstance(v, list) or not v:
        return f"{name} は正の数（相対の重み）の配列です"
    if count is not None and len(v) != count:
        return f"{name} の個数 {len(v)} が列・行の数 {count} と違います"
    for i, w in enumerate(v):
        if w is None and allow_null:
            continue
        if not (_is_num(w) and w > 0):
            return f"{name}[{i}] は 0 より大きい数です" + ("（null は変えない）" if allow_null else "")
    if allow_null and all(w is None for w in v):
        return f"{name} がすべて null です（変えるものがありません）"
    return None


def _check_add_slide(op: dict) -> str | None:
    layout = op["layout"]
    if not (isinstance(layout, dict) and set(layout) <= {"master", "name"} and isinstance(layout.get("name"), str)
            and (("master" not in layout) or (_is_int(layout["master"]) and layout["master"] >= 0))):
        return "layout は {master（0 起点の整数・省略で 0）, name（文字列）} です"
    if "after" in op and op["after"] != 0:
        msg = _check_slide_ref(op["after"], "after")
        if msg:
            return msg
    return None


def _check_move_slide(op: dict) -> str | None:
    return None if op["after"] == 0 else _check_slide_ref(op["after"], "after")


def _check_set_text(op: dict) -> str | None:
    return _check_paragraphs(op["paragraphs"])


def _check_replace_text(op: dict) -> str | None:
    if not (isinstance(op["find"], str) and op["find"]):
        return "find は空でない文字列です"
    if not isinstance(op["replace"], str):
        return "replace は文字列です"
    if any(c in op["find"] + op["replace"] for c in ("\n", "\r", "\x0b")):
        return "replace_text は改行を含められません（段落ごとの差し替えは set_text を使ってください）"
    return None


def _check_add_paragraph(op: dict) -> str | None:
    if "at" in op and not (_is_int(op["at"]) and op["at"] >= 0):
        return "at は 0 以上の段落番号です"
    para = {k: v for k, v in op.items() if k in ({"text", "runs", "level", "link"} | _FMT_KEYS)}
    return fmt.check_para_body(para, "add_paragraph")


def _check_delete_paragraph(op: dict) -> str | None:
    return None if (_is_int(op["index"]) and op["index"] >= 0) else "index は 0 以上の段落番号です"


def _check_add_textbox(op: dict) -> str | None:
    msg = _check_paragraphs(op["paragraphs"])
    if msg:
        return msg
    if "text_frame" in op:
        msg = fmt.check_text_frame(op["text_frame"])
        if msg:
            return msg
    return _check_box(op["box"])


def suggest_kinds(kind: str, n: int = 5) -> list[str]:
    return difflib.get_close_matches(str(kind).lower(), list(SHAPE_KINDS), n=n, cutoff=0.4)


def _check_add_shape(op: dict) -> str | None:
    kind = op["kind"]
    if not isinstance(kind, str) or kind.lower() not in SHAPE_KINDS:
        near = suggest_kinds(kind)
        hint = f"近い候補: {', '.join(near)}" if near else "使える綴りは python-pptx の MSO_SHAPE のメンバー名を小文字にしたものです"
        return f"kind が未対応です: {kind!r}（{hint}）"
    if "paragraphs" in op:
        msg = _check_paragraphs(op["paragraphs"])
        if msg:
            return msg
    if "fill" in op:
        msg = fmt.check_fill(op["fill"])
        if msg:
            return msg
    if "line" in op:
        msg = fmt.check_line(op["line"])
        if msg:
            return msg
    msg = _check_style_scalars(op)
    if msg:
        return msg
    if "text_frame" in op:
        msg = fmt.check_text_frame(op["text_frame"])
        if msg:
            return msg
    return _check_box(op["box"])


def _check_style_scalars(op: dict) -> str | None:
    if "rotation" in op and not (_is_num(op["rotation"]) and -360 <= op["rotation"] <= 360):
        return "rotation は -360〜360（度・時計回り）の数です"
    if "adjustments" in op:
        adj = op["adjustments"]
        if not (isinstance(adj, list) and adj and len(adj) <= 16 and all(a is None or _is_num(a) for a in adj)):
            return "adjustments は数（調整ハンドルの値。null は既定のまま）の配列です"
    if "shadow" in op and op["shadow"] not in ("inherit", "none"):
        return "shadow は \"inherit\"（テーマの効果を継ぐ）か \"none\"（影を消す）です"
    if "link" in op:
        return fmt.check_link(op["link"], allow_slide=True)
    return None


def _check_add_image(op: dict) -> str | None:
    if not (isinstance(op["image"], str) and op["image"].strip()):
        return "image は images/ 内の名前（Cowork 起動時は cowork_dir 内の相対パス）の文字列です"
    return _check_box(op["box"], need_h=False)


def _check_add_table(op: dict) -> str | None:
    rows = op["rows"]
    if not (isinstance(rows, list) and rows and all(isinstance(r, list) and r for r in rows)):
        return "rows は 1 行 1 列以上の文字列の二次元配列です"
    if len({len(r) for r in rows}) != 1:
        return "rows の各行は同じ列数にしてください"
    if not all(isinstance(c, str) for r in rows for c in r):
        return "rows の要素はすべて文字列です"
    if "col_widths" in op:
        msg = _check_weights(op["col_widths"], "col_widths", count=len(rows[0]))
        if msg:
            return msg
    for k in ("first_row", "banded_rows"):
        if k in op and not isinstance(op[k], bool):
            return f"{k} は true か false です"
    return _check_box(op["box"])


def _check_set_cell(op: dict) -> str | None:
    if not (_is_int(op["row"]) and _is_int(op["col"]) and op["row"] >= 0 and op["col"] >= 0):
        return "row と col は 0 以上の整数です"
    return None if isinstance(op["text"], str) else "text は文字列です"


def _check_move_shape(op: dict) -> str | None:
    return _check_box(op["box"])


def _check_set_notes(op: dict) -> str | None:
    return None if isinstance(op["text"], str) else "text は文字列です"


def _check_format_text(op: dict) -> str | None:
    run_fmt, para_fmt = fmt.split_fmt(op)
    msg = fmt.check_run_fmt(op, "format_text") or fmt.check_para_fmt(op, "format_text")
    if msg:
        return msg
    if "link" in op:
        msg = fmt.check_link(op["link"], allow_slide=False)
        if msg:
            return msg
    if not (run_fmt or para_fmt or "link" in op):
        return f"format_text に書式のキーがありません（使えるもの: {sorted(_FMT_KEYS | {'link'})}）"
    if "find" in op:
        f = op["find"]
        if not (isinstance(f, str) and f):
            return "find は空でない文字列です"
        if any(c in f for c in ("\n", "\r", "\x0b", "\x01")):
            return "find は改行を含められません（段落ごとに指定してください）"
        if para_fmt:
            return "段落の書式は find と一緒に使えません（find は文字の一部だけに当てる。段落の書式は find を外してください）"
    if "paragraphs" in op:
        ps = op["paragraphs"]
        if not (isinstance(ps, list) and ps and all(_is_int(i) and i >= 0 for i in ps)):
            return "paragraphs は 0 以上の段落番号（0 起点）の配列です"
    if "cell" in op:
        c = op["cell"]
        if not (isinstance(c, dict) and set(c) == {"row", "col"} and all(_is_int(c[k]) and c[k] >= 0 for k in c)):
            return "cell は {row, col}（0 以上の整数）です"
        if "ph" in op:
            return "cell は shape と一緒に指定してください（ph とは併用できません）"
    return None


def _check_format_text_frame(op: dict) -> str | None:
    d = {k: v for k, v in op.items() if k in fmt.TEXT_FRAME_KEYS}
    if not d:
        return f"format_text_frame に書式のキーがありません（使えるもの: {sorted(fmt.TEXT_FRAME_KEYS)}）"
    return fmt.check_text_frame(d, "format_text_frame")


def _check_format_shape(op: dict) -> str | None:
    if not (_STYLE_KEYS & set(op)):
        return f"format_shape に書式のキーがありません（使えるもの: {sorted(_STYLE_KEYS)}）"
    if "fill" in op:
        msg = fmt.check_fill(op["fill"])
        if msg:
            return msg
    if "line" in op:
        msg = fmt.check_line(op["line"], allow_arrow=True)  # 矢印はコネクタだけ。種類は適用時に判定
        if msg:
            return msg
    return _check_style_scalars(op)


def _check_set_background(op: dict) -> str | None:
    f = op["fill"]
    if f == "inherit":
        return None
    if f == "none":
        return "背景は無しにできません。inherit で戻せます"
    return fmt.check_fill(f)


BORDER_KEYS = ("all", "outer", "inner", "top", "bottom", "left", "right", "inner_h", "inner_v")


def _check_format_cells(op: dict) -> str | None:
    msg = _check_range(op["range"])
    if msg:
        return msg
    keys = {"fill", "borders", "anchor", "margins"} | _FMT_KEYS
    if not (keys & set(op)):
        return f"format_cells に書式のキーがありません（使えるもの: {sorted(keys)}）"
    if "fill" in op:
        msg = fmt.check_fill(op["fill"], allow_gradient=False)
        if msg:
            return msg
    if "borders" in op:
        b = op["borders"]
        if not isinstance(b, dict) or not b or set(b) - set(BORDER_KEYS):
            return f"borders は {{{', '.join(BORDER_KEYS)}}} のいくつかを持つ辞書です"
        for k, line in b.items():
            msg = fmt.check_line(line, name=f"borders.{k}")
            if msg:
                return msg
    if "anchor" in op and op["anchor"] not in fmt.ANCHORS:
        return f"anchor {op['anchor']!r} は未知です（使えるもの: {', '.join(fmt.ANCHORS)}）"
    if "margins" in op:
        msg = fmt.check_margins(op["margins"])
        if msg:
            return msg
    return fmt.check_run_fmt(op, "format_cells") or fmt.check_para_fmt(op, "format_cells")


def _check_merge_cells(op: dict) -> str | None:
    msg = _check_range(op["range"])
    if msg:
        return msg
    r = op["range"]
    if r.get("rows", 1) * r.get("cols", 1) < 2:
        return "range は 2 セル以上の矩形です（rows × cols ≧ 2。解除のときも結合範囲全体を指してください）"
    if "unmerge" in op and not isinstance(op["unmerge"], bool):
        return "unmerge は true か false です"
    return None


_TABLE_FLAGS = ("first_row", "first_col", "last_row", "last_col", "banded_rows", "banded_cols")


def _check_format_table(op: dict) -> str | None:
    keys = {"col_widths", "row_heights"} | set(_TABLE_FLAGS)
    if not (keys & set(op)):
        return f"format_table に書式のキーがありません（使えるもの: {sorted(keys)}）"
    for k in ("col_widths", "row_heights"):
        if k in op:
            msg = _check_weights(op[k], k, allow_null=True)
            if msg:
                return msg
    for k in _TABLE_FLAGS:
        if k in op and not isinstance(op[k], bool):
            return f"{k} は true か false です"
    return None


ALIGN_TO = ("left", "center", "right", "top", "middle", "bottom")


def _check_shapes_list(op: dict, minimum: int, what: str) -> str | None:
    shapes = op["shapes"]
    if not isinstance(shapes, list):
        return "shapes は図形（shape_id か ref）の配列です"
    for i, s in enumerate(shapes):
        msg = _check_shape_ref(s, f"shapes[{i}]")
        if msg:
            return msg
    if len(shapes) < minimum:
        return f"{what}は {minimum} 個以上の図形が要ります（今 {len(shapes)} 個）"
    if len(set(map(str, shapes))) != len(shapes):
        return "shapes に同じ図形が重複しています"
    return None


def _check_align_shapes(op: dict) -> str | None:
    if op["align"] not in ALIGN_TO:
        return f"align {op['align']!r} は未知です（使えるもの: {', '.join(ALIGN_TO)}）"
    rel = op.get("relative_to", "shapes")
    if rel not in ("shapes", "slide"):
        return "relative_to は shapes か slide です"
    return _check_shapes_list(op, 2 if rel == "shapes" else 1,
                              "図形どうしへの揃え（relative_to: shapes）" if rel == "shapes" else "スライドへの揃え")


def _check_distribute_shapes(op: dict) -> str | None:
    if op["direction"] not in ("horizontal", "vertical"):
        return "direction は horizontal か vertical です"
    return _check_shapes_list(op, 3, "均等割り")


def _check_reorder_shape(op: dict) -> str | None:
    return None if op["to"] in ("front", "back", "forward", "backward") else "to は front・back・forward・backward のどれかです"


def _check_group_shapes(op: dict) -> str | None:
    return _check_shapes_list(op, 2, "グループ化")


def _check_crop_image(op: dict) -> str | None:
    keys = [k for k in ("left", "top", "right", "bottom") if k in op]
    if not keys:
        return "crop_image は left・top・right・bottom のどれか 1 つ以上が要ります（元画像に対する百分率 0〜100 未満）"
    for k in keys:
        if not (_is_num(op[k]) and 0 <= op[k] < 100):
            return f"{k} は 0 以上 100 未満の数（元画像に対する百分率）です"
    if op.get("left", 0) + op.get("right", 0) >= 100 or op.get("top", 0) + op.get("bottom", 0) >= 100:
        return "left + right と top + bottom はそれぞれ 100 未満にしてください"
    return None


def validate_shape(op: dict) -> str | None:
    """1 つの操作の形を検べる。問題があれば理由（日本語）、無ければ None。"""
    if not isinstance(op, dict):
        return "操作は {action, ...} の辞書です"
    action = op.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        return f"未知の action です: {action!r}（使えるもの: {', '.join(ACTIONS)}）"
    required, optional, takes_target = ACTIONS[action]
    by_no = "slide" in required   # B18: スライドを指す操作は slide（id）の代わりに slide_no（何枚目か）でも指せる
    allowed = required | optional | {"action"} | (_TARGET_KEYS if takes_target else frozenset()) | ({"slide_no"} if by_no else frozenset())
    extra = set(op) - allowed
    if extra:
        return f"{action} に未対応のキーがあります: {sorted(extra)}（使えるキー: {sorted(allowed - {'action'})}）"
    missing = required - set(op) - ({"slide"} if by_no and "slide_no" in op else set())
    if missing:
        return f"{action} の必須キーが足りません: {sorted(missing)}"
    if takes_target:
        has_shape, has_ph = "shape" in op, "ph" in op
        if has_shape == has_ph:
            return f"{action} は宛先を shape（shape_id か ref）か ph（プレースホルダ idx）のどちらか 1 つで指定してください"
        if has_shape:
            msg = _check_shape_ref(op["shape"])
            if msg:
                return msg
        if has_ph and not _is_int(op["ph"]):
            return "ph はプレースホルダ idx の整数です"
    elif "shape" in op:
        msg = _check_shape_ref(op["shape"])
        if msg:
            return msg
    if by_no and "slide_no" in op:
        msg = _check_slide_no(op["slide_no"])
        if msg:
            return msg
    if "slide" in required and "slide" in op:
        msg = _check_slide_ref(op["slide"])
        if msg:
            return msg
    if "ref" in op:
        msg = _check_ref(op["ref"])
        if msg:
            return msg
    check = _CHECKS.get(action)
    return check(op) if check is not None else None


def iter_shape_refs(op: dict):
    """操作が指している**図形の ref（文字列）**を全部返す（`shape`・`shapes`・コネクタの端点 `begin`／`end` の `shape`）。"""
    v = op.get("shape")
    if isinstance(v, str):
        yield v
    shapes = op.get("shapes")
    for s in shapes if isinstance(shapes, list) else []:
        if isinstance(s, str):
            yield s
    for k in ("begin", "end"):
        e = op.get(k)
        if isinstance(e, dict) and isinstance(e.get("shape"), str):
            yield e["shape"]


def validate_shapes(operations: Any) -> list[OperationError]:
    """全操作の形を検べ、問題のあるものを**全部**返す。"""
    if not isinstance(operations, list):
        return [OperationError("operations は配列です")]
    errors = []
    seen_refs: dict[str, int] = {}
    ok_ops: list[tuple[int, dict]] = []
    for i, op in enumerate(operations):
        msg = validate_shape(op)
        if msg:
            errors.append(OperationError(msg, i))
            continue
        ok_ops.append((i, op))
        if "ref" in op:  # スライドと図形の ref は同じ名前空間（配列内一意）
            if op["ref"] in seen_refs:
                errors.append(OperationError(f"ref {op['ref']!r} が操作 {seen_refs[op['ref']]} 番と重複しています", i))
            else:
                seen_refs[op["ref"]] = i
    # 図形の ref は前方参照できない（順に当てるので）。未定義・後ろで定義・スライドの ref の取り違えを理由つきで拒否する
    for i, op in ok_ops:
        for ref in iter_shape_refs(op):
            j = seen_refs.get(ref)
            if j is None:
                errors.append(OperationError(f"shape の ref {ref!r} がどの操作でも定義されていません（図形を作る操作の ref で指定してください）", i))
            elif j > i:
                errors.append(OperationError(f"shape の ref {ref!r} は後ろの操作 {j} 番で定義されています（前方参照はできません。作る操作を先に置いてください）", i))
            elif j == i:
                errors.append(OperationError(f"shape の ref {ref!r} は自分自身の操作で定義されています", i))
            elif operations[j]["action"] == "add_slide":
                errors.append(OperationError(f"ref {ref!r} は add_slide の ref（スライド）です。図形ではありません", i))
    errors.sort(key=lambda e: -1 if e.index is None else e.index)
    return errors


def resolve_slide_numbers(prs, operations: list[dict]) -> list[dict]:
    """`slide_no`（何枚目か・1 始まり）を `slide`（slide_id）に置き換えた操作の列を返す（B18）。

    番号は**この配列を当てる前**の並び（LLM に見せた「デッキの状態」の `slides[].no`）で数える。
    `slide` と `slide_no` の両方があって別のスライドを指していたら拒否する（どちらを信じるか決められない。
    LLM が枚数を数え違えた印なので、理由を返して自己修復させる）。形の検証（`validate_shapes`）の後に呼ぶ。
    """
    ids = [s.slide_id for s in prs.slides]
    out = []
    for i, op in enumerate(operations):
        if "slide_no" not in op:
            out.append(op)
            continue
        n = op["slide_no"]
        if n > len(ids):
            raise OperationError(f"slide_no {n} のスライドはありません（このデッキは {len(ids)} 枚。slide_no は「デッキの状態」の slides[].no）", i)
        sid = ids[n - 1]
        if "slide" in op:
            given = op["slide"]
            given_id = given if _is_int(given) else (int(given.strip()) if isinstance(given, str) and given.strip().isdigit() else None)
            if given_id != sid:
                if given_id in ids:
                    where = f"{ids.index(given_id) + 1} 枚目"
                elif given_id is None:
                    where = "この配列の add_slide で作るスライド"
                else:
                    where = "存在しないスライド"
                raise OperationError(
                    f"slide_no {n}（{n} 枚目＝slide_id {sid}）と slide {given!r}（{where}）が食い違っています。"
                    f"ユーザーが「{n} 枚目」と言ったスライドなら slide_no だけを書いてください（枚数を数えないこと）", i)
        new = {k: v for k, v in op.items() if k != "slide_no"}
        new["slide"] = sid
        out.append(new)
    return out


# ---------------------------------------------------------------------------
# 文字・段落
# ---------------------------------------------------------------------------

def _first_run_rpr(p_el):
    """段落の最初の run の書式（無ければ endParaRPr を rPr に読み替えたもの）。"""
    r = p_el.find(qn("a:r"))
    rpr = None
    if r is not None:
        found = r.find(qn("a:rPr"))
        if found is not None:
            rpr = deepcopy(found)
    if rpr is None:
        end = p_el.find(qn("a:endParaRPr"))
        if end is not None:
            rpr = OxmlElement("a:rPr")
            for k, v in end.attrib.items():
                rpr.set(k, v)
            for child in end:
                rpr.append(deepcopy(child))
    if rpr is not None:  # リンクは引き継がない（別の文字に同じ宛先が付く事故を避ける）
        fmt.remove_children(rpr, ("a:hlinkClick", "a:hlinkMouseOver"))
    return rpr


def _split_breaks(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\x0b", "\n").split("\n")


def _style_run(rpr_parent, src_rpr, run_fmt: dict, link: Any, part, default_color: Any, *, link_given: bool) -> None:
    """`a:r`（または `a:fld`・`a:br`）の `a:rPr` を、引き継いだ書式 → RunFmt → リンクの順で組み立てる。"""
    old = rpr_parent.find(qn("a:rPr"))
    if old is not None:
        rpr_parent.remove(old)
    rpr = deepcopy(src_rpr) if src_rpr is not None else OxmlElement("a:rPr")
    fmt.apply_run_fmt(rpr, run_fmt)
    if default_color is not None and rpr.find(qn("a:solidFill")) is None:
        fmt.apply_run_fmt(rpr, {"color": default_color})
    if link_given:
        fmt.apply_run_link(rpr, link, part)
    if len(rpr) or rpr.attrib:
        rpr_parent.insert(0, rpr)


def _build_paragraph(para: dict, src_p, part, default_color: Any = None) -> Any:
    """`src_p`（既存の段落）の段落書式と最初の run の書式を引き継いだ新しい `a:p`（§20.4.2）。

    `para` は `Para`（`text` か `runs`・`level`・ParaFmt・RunFmt・`link`）。書式キーが無ければ従来どおり引き継ぐだけ。
    書式キーがあれば、引き継いだ上でそのキーだけ上書きする（run 側の RunFmt が段落側より優先）。
    `default_color` は V-5: 文字色を指定していない run へ明示する色（塗りに合わせて背景色か文字色）。
    """
    p = OxmlElement("a:p")
    src_rpr = None
    if src_p is not None:
        ppr = src_p.find(qn("a:pPr"))
        if ppr is not None:
            p.append(deepcopy(ppr))
        src_rpr = _first_run_rpr(src_p)
    level = para.get("level", 0)
    if level:
        p.get_or_add_pPr().set("lvl", str(level))
    elif p.find(qn("a:pPr")) is not None and "lvl" in p.find(qn("a:pPr")).attrib:
        del p.find(qn("a:pPr")).attrib["lvl"]
    run_fmt, para_fmt = fmt.split_fmt(para)
    if para_fmt:
        fmt.apply_para_fmt(p.get_or_add_pPr(), para_fmt, level=level)
    link_given = "link" in para
    if "runs" in para:
        for run in para["runs"]:
            r_fmt = {**run_fmt, **{k: v for k, v in run.items() if k in fmt.RUN_KEYS}}
            r_link, r_given = (run["link"], True) if "link" in run else (para.get("link"), link_given)
            segments = _split_breaks(run["text"])
            for k, seg in enumerate(segments):
                if k > 0:
                    p.append(OxmlElement("a:br"))
                if seg == "" and len(segments) > 1:
                    continue
                r = OxmlElement("a:r")
                t = OxmlElement("a:t")
                t.text = seg
                r.append(t)
                _style_run(r, src_rpr, r_fmt, r_link, part, default_color, link_given=r_given)
                p.append(r)
    else:
        _Paragraph(p, None).text = para["text"]  # 改行（\n）は a:br になる
        for r in p.findall(qn("a:r")):
            _style_run(r, src_rpr, run_fmt, para.get("link"), part, default_color, link_given=link_given)
    return p


def _make_paragraph(text: str, level: int, src_p) -> Any:
    """従来の呼び方（書式なしの段落）。"""
    return _build_paragraph({"text": text, "level": level}, src_p, None)


def _paragraph_elements(text_frame) -> list:
    return text_frame._txBody.findall(qn("a:p"))


def _set_paragraphs(text_frame, paragraphs: list[dict], *, default_color: Any = None) -> None:
    """段落ごと置換。各段落は元の同じ位置の段落（無ければ最後の段落）の最初の run の書式を引き継ぐ。"""
    old = _paragraph_elements(text_frame)
    txbody = text_frame._txBody
    part = text_frame.part
    new = []
    for i, para in enumerate(paragraphs):
        src = old[i] if i < len(old) else (old[-1] if old else None)
        new.append(_build_paragraph(para, src, part, default_color))
    for p in old:
        txbody.remove(p)
    for p in new:
        txbody.append(p)


def _apply_fmt_to_paragraph(p_el, run_fmt: dict, para_fmt: dict, part, *, link: Any = None, link_given: bool = False) -> None:
    """既存の段落 1 つへ ParaFmt・RunFmt・リンクを当てる（`format_text`・`format_cells`）。run が無い段落は `a:endParaRPr` へ。"""
    if para_fmt:
        ppr = p_el.find(qn("a:pPr"))
        if ppr is None:
            ppr = OxmlElement("a:pPr")
            p_el.insert(0, ppr)
        fmt.apply_para_fmt(ppr, para_fmt)
    if not (run_fmt or link_given):
        return
    runs = [c for c in p_el if c.tag in (qn("a:r"), qn("a:fld"))]
    if not runs:
        end = p_el.find(qn("a:endParaRPr"))
        if end is None:
            end = OxmlElement("a:endParaRPr")
            p_el.append(end)
        if run_fmt:
            fmt.apply_run_fmt(end, run_fmt)
        return
    for r in runs:
        rpr = fmt._rpr_of(r)
        fmt.apply_run_fmt(rpr, run_fmt)
        if link_given:
            fmt.apply_run_link(rpr, link, part)


def _split_runs_for_find(p_el, find: str) -> list[tuple[Any, bool]]:
    """段落の run を `find` の一致の境目で割り、(`a:r`, 一致の内側か) の列を返す。文字は変えない。一致が無ければ空。

    `a:br` は `\\x0b`・フィールドは `\\x01` として 1 文字ぶんの境界に数える（`_para_segments` と同じ。run をまたぐ一致も扱う）。
    """
    pieces: list[tuple[Any, str]] = []   # (run か None, 文字)
    for child in p_el:
        if child.tag == qn("a:r"):
            t = child.find(qn("a:t"))
            pieces.append((child, (t.text or "") if t is not None else ""))
        elif child.tag == qn("a:br"):
            pieces.append((None, "\x0b"))
        elif child.tag == qn("a:fld"):
            pieces.append((None, "\x01"))
    joined = "".join(s for _, s in pieces)
    spans: list[tuple[int, int]] = []
    pos = joined.find(find)
    while pos != -1:
        spans.append((pos, pos + len(find)))
        pos = joined.find(find, pos + len(find))
    if not spans:
        return []
    out: list[tuple[Any, bool]] = []
    offset = 0
    for run, text in pieces:
        start, end = offset, offset + len(text)
        offset = end
        if run is None:
            continue
        cuts = sorted({start, end} | {x for a, b in spans for x in (a, b) if start < x < end})
        if len(cuts) == 2:
            inside = any(a <= start and end <= b for a, b in spans) and end > start
            out.append((run, inside))
            continue
        new_runs = []
        for a, b in zip(cuts, cuts[1:]):
            clone = deepcopy(run)
            clone.find(qn("a:t")).text = text[a - start:b - start]
            inside = any(sa <= a and b <= sb for sa, sb in spans)
            new_runs.append((clone, inside))
        for clone, _ in new_runs:
            run.addprevious(clone)
        p_el.remove(run)
        out.extend(new_runs)
    return out


def _paragraph_is_empty(p_el) -> bool:
    return not any((t.text or "") for t in p_el.iter(qn("a:t"))) and p_el.find(qn("a:br")) is None


def _para_segments(p_el) -> tuple[list[str], str]:
    """(各 run の文字, 段落全体の連結文字)。`a:br` は `\\x0b`、フィールドは `\\x01` で連結に入れて、またぎ判定の境界にする。"""
    runs: list[str] = []
    joined: list[str] = []
    for child in p_el:
        if child.tag == qn("a:r"):
            t = child.find(qn("a:t"))
            s = (t.text or "") if t is not None else ""
            runs.append(s)
            joined.append(s)
        elif child.tag == qn("a:br"):
            joined.append("\x0b")
        elif child.tag == qn("a:fld"):
            joined.append("\x01")
    return runs, "".join(joined)


def _replace_text(text_frame, find: str, replace: str, shape_label: str) -> int:
    total = 0
    for p_el in _paragraph_elements(text_frame):
        runs, joined = _para_segments(p_el)
        in_runs = sum(s.count(find) for s in runs)
        if joined.count(find) > in_runs:
            raise OperationError(
                f"{shape_label}: 「{find}」は複数の run（書式の切れ目）にまたがっているため置換できません。"
                "set_text で段落ごと差し替えてください"
            )
        total += in_runs
    if total == 0:
        raise OperationError(f"{shape_label}: 「{find}」が見つかりません")
    for p_el in _paragraph_elements(text_frame):
        for r in p_el.findall(qn("a:r")):
            t = r.find(qn("a:t"))
            if t is not None and t.text and find in t.text:
                t.text = t.text.replace(find, replace)
    return total


# ---------------------------------------------------------------------------
# セクション・カスタムショーの整合（スライドの削除・追加・並べ替えで dangling を作らない）
# ---------------------------------------------------------------------------

def _section_elements(prs) -> list:
    root = prs.part._element
    return [el for el in root.iter(f"{{{P14_NS}}}section")]


def _read_sections(prs) -> list[tuple[Any, list[int]]]:
    out = []
    for sec in _section_elements(prs):
        lst = sec.find(f"{{{P14_NS}}}sldIdLst")
        ids = [int(e.get("id")) for e in lst] if lst is not None else []
        out.append((sec, ids))
    return out


def _normalize_sections(prs, original: list[tuple[Any, list[int]]]) -> None:
    """セクションの所属を現在のスライド順に合わせ直す。

    削除されたスライドは外し、新しいスライド・動かしたスライドは**スライド順で直前までに現れた区切り
    （各セクションの先頭スライド）の属するセクション**へ入る。セクションは順序を保つ（後戻りしない）。
    これを怠ると、削除した id を指す `p14:sldId` が残って PowerPoint が修復を求める。
    """
    if not original:
        return
    order = [int(s.get("id")) for s in prs.slides._sldIdLst]
    exist = set(order)
    starts: dict[int, int] = {}
    for i, (_, ids) in enumerate(original):
        remaining = [x for x in ids if x in exist]
        if remaining:
            starts[remaining[0]] = i
    members: list[list[int]] = [[] for _ in original]
    cur = 0
    for sid in order:
        if sid in starts and starts[sid] > cur:
            cur = starts[sid]
        members[cur].append(sid)
    current = _read_sections(prs)
    if [m for m in members] == [ids for _, ids in current]:
        return
    for (sec, _), ids in zip(current, members):
        lst = sec.find(f"{{{P14_NS}}}sldIdLst")
        if lst is None:
            lst = sec.makeelement(f"{{{P14_NS}}}sldIdLst", {})
            sec.append(lst)
        for child in list(lst):
            lst.remove(child)
        for sid in ids:
            lst.append(lst.makeelement(f"{{{P14_NS}}}sldId", {"id": str(sid)}))


def _drop_custom_show_refs(prs, rid: str) -> None:
    root = prs.part._element
    for sld in list(root.iter(qn("p:sld"))):
        if sld.get(qn("r:id")) == rid and sld.getparent() is not None:
            sld.getparent().remove(sld)


def drop_slide(prs, slide) -> None:
    """スライドを外す（`drop_rel`＋`sldId` 削除。内部 API 依存＝仕様 §3.1・§15）。"""
    lst = prs.slides._sldIdLst
    for sld_id in list(lst):
        if int(sld_id.get("id")) == slide.slide_id:
            rid = sld_id.rId
            _drop_custom_show_refs(prs, rid)
            prs.part.drop_rel(rid)
            lst.remove(sld_id)
            return
    raise OperationError(f"slide_id {slide.slide_id} が見つかりません")


def drop_all_slides(prs) -> int:
    """テンプレ由来のスライドを全部外す（S-8 A・C-4）。セクション一覧も外す（空のセクションを残さない）。"""
    n = 0
    for slide in list(prs.slides):
        drop_slide(prs, slide)
        n += 1
    for sec_list in [el for el in prs.part._element.iter(f"{{{P14_NS}}}sectionLst")]:
        ext = sec_list.getparent()
        ext_list = ext.getparent() if ext is not None else None
        if ext is not None and ext_list is not None:
            ext_list.remove(ext)
    return n


# ---------------------------------------------------------------------------
# フッター・スライド番号・日付の複製（S-9 B・X-10）
# ---------------------------------------------------------------------------

def clone_footer_placeholders(slide, layout) -> int:
    """レイアウトのフッター類（日付・フッター・スライド番号）を追加したスライドへ複製する。

    python-pptx の `add_slide` は複製しない（X-10）。文字（フィールド含む）はレイアウトのまま、
    位置・書式はレイアウトから継承させる（`spPr` は空）。戻り値は複製した個数。

    日付だけは例外（B18）: レイアウトの日付が**明示の自動更新の日付フィールド**（`datetime1`〜）でなければ
    （固定の文字・`datetimeFigureOut`＝ほぼすべてのテンプレのレイアウトにある既定の座席で、保存されている文字は
    テンプレを作った日「1/27/13」。状態 JSON・GUI・LLM にはこの文字が見える）、ほかの既存スライドの扱いに合わせる。
    既存スライドが日付を出していれば**その文字**で複製し、無ければ複製しない（PowerPoint の新しいスライドと同じ）。
    """
    present = {sh.placeholder_format.idx for sh in slide.placeholders}
    count = 0
    for ph in layout.placeholders:
        if ph.placeholder_format.type not in FOOTER_PLACEHOLDER_TYPES:
            continue
        if ph.placeholder_format.idx in present:
            continue
        el = deepcopy(ph._element)
        if ph.placeholder_format.type == PP_PLACEHOLDER.DATE and not _is_auto_date(el):
            existing = _existing_date_body(slide)
            if existing is None:
                logger.info("日付の座席は複製しません（レイアウト %r の日付は自動更新でない %r で、既存のスライドも日付を出していない）",
                            layout.name, el.xpath("string(.)"))
                continue
            body = el.find(qn("p:txBody"))
            if existing is not False:   # 既存スライドの文字に差し替える（要素の順序は保つ）
                new_body = deepcopy(existing)
                if body is not None:
                    body.addprevious(new_body)
                else:
                    anchor = el.find(qn("p:style"))
                    (anchor if anchor is not None else el.find(qn("p:spPr"))).addnext(new_body)
            if body is not None:
                el.remove(body)
        c_nv_pr = el.find(qn("p:nvSpPr") + "/" + qn("p:cNvPr"))
        c_nv_pr.set("id", str(slide.shapes._next_shape_id))
        for ext in c_nv_pr.findall(qn("a:extLst")):
            c_nv_pr.remove(ext)
        sp_pr = el.find(qn("p:spPr"))
        if sp_pr is not None:
            for child in list(sp_pr):
                sp_pr.remove(child)
            for attr in list(sp_pr.attrib):
                del sp_pr.attrib[attr]
        slide.shapes._spTree.insert_element_before(el, "p:extLst")
        count += 1
    return count


def _is_auto_date(el) -> bool:
    """日付の座席が明示の自動更新の日付フィールド（`a:fld type="datetime1"`〜`"datetime13"`）を持つか（B18）。

    `datetimeFigureOut` はテンプレのレイアウトに既定で置かれる「書式未定」の型。PowerPoint は描画時に今日の日付へ
    更新する（2026-10-03 実機）が、テンプレ作者が日付を出すと決めた印ではないので、明示の型と分けて扱う。
    """
    return any(re.fullmatch(r"datetime\d+", f.get("type") or "") for f in el.iter(qn("a:fld")))


def _existing_date_body(slide):
    """ほかの既存スライド（並びの後ろから探す）の日付の座席の `p:txBody`。

    日付を出しているスライドが無ければ None、日付の座席はあるが文字の要素が無ければ False。
    """
    prs = slide.part.package.presentation_part.presentation
    for other in reversed(list(prs.slides)):
        if other.slide_id == slide.slide_id:
            continue
        for sh in other.placeholders:
            if sh.placeholder_format.type == PP_PLACEHOLDER.DATE:
                body = sh._element.find(qn("p:txBody"))
                return body if body is not None else False
    return None


# ---------------------------------------------------------------------------
# ② 適用
# ---------------------------------------------------------------------------

@dataclass
class OpContext:
    """操作を当てる先（メモリ上の Presentation）と、add_image の参照元。"""

    prs: Any
    images_dir: Path | None = None
    icons_dir: Path | None = None                       # 利用者が足したアイコン（SVG）の置き場
    cowork_dir: Path | None = None
    refs: dict[str, int] = field(default_factory=dict)  # add_slide の ref → slide_id
    shape_refs: dict[str, tuple[int, int]] = field(default_factory=dict)  # 図形を作る操作の ref → (slide_id, shape_id)
    cascaded: list[int] = field(default_factory=list)   # delete_shape で一緒に消したコネクタの shape_id（V-2）
    warnings: list[dict] = field(default_factory=list)  # {code, message, …}（例 svg_fallback_dummy）。操作は成功している
    dry_run: bool = False                               # True なら COM を呼ばない（検証だけ）
    svg_renderer: Callable[[bytes, Path], bytes] | None = None   # SVG → PNG 代替（COM）。None なら透明ダミー＋警告
    tmp_dir: Path | None = None                         # `{base_dir}/slide/decks/<deck_id>/render/tmp/`
    operations: list[dict] = field(default_factory=list)   # 当てた操作（slide_no を slide_id に置き換えた後。B18）
    numbers_before: dict[int, int] = field(default_factory=dict)  # {slide_id: 何枚目}（配列を当てる前。B18）
    targets: list[int] = field(default_factory=list)    # 操作が指した・作ったスライドの slide_id（順・重複なし。B18）

    # ---- 解決 ----
    @property
    def slide_w(self) -> int:
        return self.prs.slide_width

    @property
    def slide_h(self) -> int:
        return self.prs.slide_height

    def resolve_slide_id(self, ref: Any, name: str = "slide") -> int:
        if _is_int(ref):
            return ref
        if isinstance(ref, str):
            if ref in self.refs:
                return self.refs[ref]
            if ref.strip().isdigit():
                return int(ref.strip())
        raise OperationError(
            f"{name} {ref!r} を解決できません（slide_id の整数か、先に add_slide で作った ref を指定してください）"
        )

    def find_slide(self, ref: Any, name: str = "slide"):
        sid = self.resolve_slide_id(ref, name)
        for s in self.prs.slides:
            if s.slide_id == sid:
                return s
        ids = [s.slide_id for s in self.prs.slides]
        raise OperationError(f"{name} に指定した slide_id {sid} のスライドがありません（現在: {ids}）")

    def resolve_shape_id(self, slide, ref: Any) -> int:
        """`shape` の指し方（shape_id の整数・同じ配列内で先に作った図形の ref）を shape_id にする。"""
        if _is_int(ref):
            return ref
        if isinstance(ref, str):
            if ref in self.shape_refs:
                sid, shid = self.shape_refs[ref]
                if sid != slide.slide_id:
                    raise OperationError(f"図形の ref {ref!r} はスライド {sid} の図形です（この操作の slide はスライド {slide.slide_id}）")
                return shid
            if ref.strip().isdigit():
                return int(ref.strip())
        raise OperationError(f"図形の ref {ref!r} を解決できません（先に図形を作る操作で付けた ref を指定してください）")

    def find_shape(self, slide, op: dict, *, children: bool = False):
        """宛先の図形。`children=True` なら **comp-slide が作ったグループの中**の図形も返す（文字と見た目の操作用。§20.4.4）。
        位置・大きさ・重なり順・削除・グループ化の操作は既定の `children=False` で、グループの中の図形を拒否する。"""
        if "ph" in op:
            matches = [s for s in slide.shapes if _ph_idx(s) == op["ph"]]
            desc = f"ph={op['ph']}"
            available = [f"ph={_ph_idx(s)}" for s in slide.shapes if _ph_idx(s) is not None]
        else:
            sid = self.resolve_shape_id(slide, op["shape"])
            matches = [s for s in slide.shapes if s.shape_id == sid]
            desc = f"shape_id={sid}"
            available = [str(s.shape_id) for s in slide.shapes]
            if not matches:
                hit = _find_in_groups(slide.shapes, sid)
                if hit is not None:
                    shape, chain = hit
                    if all(is_comp_made(g) for g in chain):
                        if children:
                            return shape
                        raise OperationError(
                            f"shape_id={sid} はグループの中の図形は動かせません。ungroup してからにしてください"
                        )
                    raise OperationError(
                        f"shape_id={sid} はグループの中の図形です。グループは保護要素のため編集できません（PowerPoint で直接直してください）"
                    )
        if not matches:
            raise OperationError(f"スライド {slide.slide_id} に {desc} の図形がありません（現在の宛先: {available}）")
        if len(matches) > 1:
            raise OperationError(f"スライド {slide.slide_id} に {desc} の図形が複数あり宛先を決められません")
        return matches[0]

    def find_editable_text_shape(self, slide, op: dict):
        shape = self.find_shape(slide, op, children=True)
        _ensure_unprotected(shape, "編集")
        kind = shape_kind(shape)
        if kind not in ("placeholder", "textbox", "autoshape") or not shape.has_text_frame:
            hint = "（表のセルは set_cell で）" if kind == "table" else ""
            raise OperationError(f"図形 {shape.shape_id}（{kind}）は文字を持たないため編集できません{hint}")
        return shape

    # ---- 百分率 → EMU ----
    def emu(self, box: dict) -> tuple[int, int, int | None, int | None]:
        left = round(box["x"] / 100 * self.slide_w)
        top = round(box["y"] / 100 * self.slide_h)
        width = round(box["w"] / 100 * self.slide_w)
        height = round(box["h"] / 100 * self.slide_h) if "h" in box else None
        return left, top, width, height


def _find_in_groups(shapes, sid: int, chain: tuple = ()):
    """グループの中（入れ子も）から shape_id を探す。(図形, それを囲むグループの列) か None。"""
    for s in shapes:
        if shape_kind(s) != "group":
            continue
        inner = chain + (s,)
        for ch in s.shapes:
            if ch.shape_id == sid:
                return ch, inner
        hit = _find_in_groups(s.shapes, sid, inner)
        if hit is not None:
            return hit
    return None


def _ph_idx(shape) -> int | None:
    from .model import placeholder_idx

    return placeholder_idx(shape)


def _ensure_unprotected(shape, verb: str) -> None:
    if is_protected(shape):
        raise OperationError(
            f"図形 {shape.shape_id}（{shape_kind(shape)}）は保護要素のため{verb}できません。PowerPoint で直接直してください"
        )


def _resolve_image(ctx: OpContext, name: str) -> Path:
    """`add_image` の参照元を `images/` と（Cowork 起動時の）`cowork_dir` 内に限る。任意の絶対パスは拒否（§9.2）。"""
    raw = name.strip()
    p = Path(raw)
    if p.is_absolute() or p.drive or raw.startswith(("\\", "/")):
        raise OperationError(f"image は絶対パスを指定できません: {name!r}（images/ 内の名前、または cowork_dir 内の相対パス）")
    if ".." in p.parts:
        raise OperationError(f"image に .. を含められません: {name!r}")
    roots = [r for r in (ctx.images_dir, ctx.cowork_dir) if r is not None]
    for root in roots:
        try:
            base = root.resolve()
            cand = (root / p).resolve()
        except OSError:
            continue
        if not cand.is_relative_to(base):  # シンボリックリンク・ジャンクションでの脱出
            raise OperationError(f"image が許可された場所の外を指しています: {name!r}")
        if cand.is_file():
            if cand.suffix.lower() not in _IMAGE_SUFFIXES:
                raise OperationError(f"image の形式が未対応です: {cand.suffix}（{', '.join(sorted(_IMAGE_SUFFIXES))}）")
            return cand
    raise OperationError(f"image {name!r} が images/ にも cowork_dir にもありません")


# ---- 各 action ----

def _op_add_slide(ctx: OpContext, op: dict) -> None:
    layout_spec = op["layout"]
    master_idx = layout_spec.get("master", 0)
    masters = list(ctx.prs.slide_masters)
    if master_idx >= len(masters):
        raise OperationError(f"layout.master {master_idx} がありません（マスターは {len(masters)} 個。0 起点）")
    master = masters[master_idx]
    layout = next((l for l in master.slide_layouts if l.name == layout_spec["name"]), None)
    if layout is None:
        names = [l.name for l in master.slide_layouts]
        raise OperationError(f"マスター {master_idx} にレイアウト {layout_spec['name']!r} がありません（使えるもの: {names}）")
    after_id = None
    if "after" in op and op["after"] != 0:
        after_id = ctx.find_slide(op["after"], "after").slide_id
    slide = ctx.prs.slides.add_slide(layout)
    # python-pptx は新しいスライドの部品名を「枚数 + 1」で決める。スライドを消した後だと残っているスライドと重なる（B19）
    partnames.ensure_unique_partname(slide.part)
    clone_footer_placeholders(slide, layout)
    if "after" in op:
        _move_slide_to(ctx.prs, slide.slide_id, after_id)
    if "ref" in op:
        ctx.refs[op["ref"]] = slide.slide_id


def _move_slide_to(prs, slide_id: int, after_id: int | None) -> None:
    """`after_id` の直後へ（None は先頭へ）。"""
    lst = prs.slides._sldIdLst
    el = next(e for e in lst if int(e.get("id")) == slide_id)
    lst.remove(el)
    if after_id is None:
        lst.insert(0, el)
        return
    ids = [int(e.get("id")) for e in lst]
    lst.insert(ids.index(after_id) + 1, el)


def _op_delete_slide(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    reasons = slide_protected_reasons(slide)
    if reasons:
        raise OperationError(
            f"スライド {slide.slide_id} は保護要素（{', '.join(reasons)}）を含むため削除できません。PowerPoint で直接消してください"
        )
    drop_slide(ctx.prs, slide)


def _op_move_slide(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    after_id = None if op["after"] == 0 else ctx.find_slide(op["after"], "after").slide_id
    if after_id == slide.slide_id:
        raise OperationError("スライドを自分自身の後ろへは動かせません")
    _move_slide_to(ctx.prs, slide.slide_id, after_id)


def _op_set_text(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_editable_text_shape(slide, op)
    _set_paragraphs(shape.text_frame, op["paragraphs"])


def _op_replace_text(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_editable_text_shape(slide, op)
    _replace_text(shape.text_frame, op["find"], op["replace"], f"図形 {shape.shape_id}")


def _op_add_paragraph(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_editable_text_shape(slide, op)
    tf = shape.text_frame
    paras = _paragraph_elements(tf)
    para = {k: v for k, v in op.items() if k in ({"text", "runs", "level", "link"} | _FMT_KEYS)}
    part = tf.part
    at = op.get("at")
    if at is not None and at > len(paras):
        raise OperationError(f"at={at} は段落数 {len(paras)} を超えています（0〜{len(paras)}）")
    # 唯一の段落が空なら、空行を残さずそこへ書く
    if len(paras) == 1 and _paragraph_is_empty(paras[0]) and at in (None, 0):
        _set_paragraphs(tf, [para])
        return
    if at is None or at == len(paras):
        src = paras[-1] if paras else None
        new = _build_paragraph(para, src, part)
        if paras:
            paras[-1].addnext(new)
        else:
            tf._txBody.append(new)
    else:
        new = _build_paragraph(para, paras[at], part)
        paras[at].addprevious(new)


def _op_delete_paragraph(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_editable_text_shape(slide, op)
    tf = shape.text_frame
    paras = _paragraph_elements(tf)
    idx = op["index"]
    if idx >= len(paras):
        raise OperationError(f"index={idx} の段落がありません（段落は {len(paras)} 個。0 起点）")
    if len(paras) == 1:
        _set_paragraphs(tf, [{"text": ""}])  # 最後の 1 段落は空にして残す（txBody は段落 1 つ以上が要る）
    else:
        tf._txBody.remove(paras[idx])


# ---- 共通の部品（図形の作成・見た目・位置） ----

# 図形の位置・大きさ・回転が変わったあとに呼ばれる hook（ctx, slide, 動いた図形の列）。
# 例: コネクタの端点の付け直し（§20.4.4。B12 が登録する）。ここは登録の口だけ
GEOMETRY_HOOKS: list[Callable] = []


def _geometry_changed(ctx: "OpContext", slide, shapes: list) -> None:
    for hook in GEOMETRY_HOOKS:
        hook(ctx, slide, shapes)


def _register_ref(ctx: "OpContext", op: dict, slide, shape) -> None:
    """図形を作る操作の `ref` を記録する（同じ配列の後続の操作が `shape` に使える）。"""
    if "ref" in op:
        ctx.shape_refs[op["ref"]] = (slide.slide_id, shape.shape_id)


def _geom(shape) -> tuple[int, int, int, int]:
    vals = (shape.left, shape.top, shape.width, shape.height)
    if None in vals:
        raise OperationError(f"図形 {shape.shape_id} は位置・大きさが決まっていません（レイアウトにも指定が無い）")
    return vals  # type: ignore[return-value]


def _set_geom(shape, left: float, top: float, width: float, height: float) -> None:
    """4 つとも書く（プレースホルダが継承していた値も明示に落とす）。"""
    shape.left, shape.top, shape.width, shape.height = round(left), round(top), round(width), round(height)


def _apply_shape_link(ctx: "OpContext", shape, link: Any) -> None:
    """図形のクリックで開く先（`a:hlinkClick` を `p:cNvPr` へ）。`None` は外す。URL か、スライドへの移動。"""
    c_nv_pr = shape._element._nvXxPr.cNvPr
    for e in c_nv_pr.findall(qn("a:hlinkClick")):
        c_nv_pr.remove(e)
    if link is None:
        return
    el = etree.Element(qn("a:hlinkClick"))
    if isinstance(link, str):
        el.set(qn("r:id"), shape.part.relate_to(link, RT.HYPERLINK, is_external=True))
    else:
        target = ctx.find_slide(link["slide"], "link.slide")
        el.set(qn("r:id"), shape.part.relate_to(target.part, RT.SLIDE))
        el.set("action", "ppaction://hlinksldjump")
    fmt.set_child(c_nv_pr, el, fmt.CNVPR_ORDER)


def _is_filled(shape) -> bool:
    """塗りが見えるか。明示が無ければ、図形スタイルが塗りを持つか（python-pptx の autoshape は持つ）。"""
    sp_pr = shape._element.spPr
    explicit = fmt.read_fill(sp_pr) if sp_pr is not None else None
    if explicit is not None:
        return explicit != "none"
    return shape._element.find(qn("p:style")) is not None


def _sync_text_color(shape, was_filled: bool, fill: Any) -> None:
    """V-5・B21: 塗りが変わったとき（有無・**色**）、**実装が既定として明示した文字色**だけを新しい塗りの推奨色
    （`contrast.default_text_color`＝塗りなし text1・塗りありは塗りとの比が高いほう）へ追従させる。
    塗りなしで白文字が消える事故（探針 P5）・塗りの色を替えて読めなくなる事故を、あとから塗りを変えた場合にも起こさない。
    ⚠ AI 判断: 明示の色との区別は付かないので、`background1`／`text1` そのもの（明るさ調整なし）だけを対象にする。"""
    if (not was_filled and fill == "none") or not shape.has_text_frame:
        return
    dst = {"background1": "bg1", "text1": "tx1"}[contrast.default_text_color(shape.part.slide, fill)]
    for rpr in shape.text_frame._txBody.iter(qn("a:rPr"), qn("a:endParaRPr")):
        sf = rpr.find(qn("a:solidFill"))
        clr = sf.find(qn("a:schemeClr")) if sf is not None else None
        if clr is not None and clr.get("val") in ("bg1", "tx1") and len(clr) == 0 and clr.get("val") != dst:
            clr.set("val", dst)


def _apply_style(ctx: "OpContext", shape, op: dict) -> None:
    """`fill`・`line`・`rotation`・`adjustments`・`shadow`・`link` を図形へ（`add_shape`・`format_shape` 共通）。子要素の順序は fmt が保証する。"""
    sp_pr = shape._element.spPr
    if "fill" in op:
        was = _is_filled(shape)
        fmt.set_child(sp_pr, fmt.build_fill(op["fill"]), fmt.SPPR_ORDER)
        if shape_kind(shape) == "autoshape":
            _sync_text_color(shape, was, op["fill"])
    if "line" in op:
        no_style = shape._element.find(qn("p:style")) is None
        fmt.apply_line(sp_pr, op["line"], fmt.SPPR_ORDER, default_width=1.0 if no_style else None)
    if "rotation" in op:
        shape.rotation = op["rotation"] % 360
    if "adjustments" in op:
        adj = shape.adjustments
        if len(op["adjustments"]) > len(adj):
            raise OperationError(
                f"adjustments の個数 {len(op['adjustments'])} が、この形の調整ハンドルの数 {len(adj)} を超えています"
            )
        for i, v in enumerate(op["adjustments"]):
            if v is not None:
                adj[i] = float(v)
    if "shadow" in op:
        if op["shadow"] == "none":
            fmt.set_child(sp_pr, etree.Element(qn("a:effectLst")), fmt.SPPR_ORDER)
        else:
            fmt.remove_children(sp_pr, ("a:effectLst",))
    if "link" in op:
        _apply_shape_link(ctx, shape, op["link"])


def _op_add_textbox(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    left, top, width, height = ctx.emu(op["box"])
    tb = slide.shapes.add_textbox(left, top, width, height)
    tb.text_frame.word_wrap = True
    _set_paragraphs(tb.text_frame, op["paragraphs"])
    if "text_frame" in op:
        fmt.apply_text_frame(tb.text_frame._txBody.bodyPr, op["text_frame"])
    _register_ref(ctx, op, slide, tb)


def _op_add_shape(ctx: OpContext, op: dict) -> None:
    """V-5: 塗り `accent1`・線なし・影なしを**明示**して作る（テーマの既定スタイルを継がせない）。文字色は塗りに合わせて明示する
    （B21: 塗りの色に対する推奨色。既定テンプレの accent1 には白でなく text1）。"""
    slide = ctx.find_slide(op["slide"])
    left, top, width, height = ctx.emu(op["box"])
    shp = slide.shapes.add_shape(SHAPE_KINDS[op["kind"].lower()], left, top, width, height)
    fill = op.get("fill", {"color": "accent1"})
    style = {"fill": fill, "line": op.get("line", "none"), "shadow": op.get("shadow", "none")}
    style.update({k: op[k] for k in ("rotation", "adjustments", "link") if k in op})
    _apply_style(ctx, shp, style)
    default_color = contrast.default_text_color(slide, fill)   # B21: 塗りなし=text1・塗りあり=塗りとの比が高いほう
    if "paragraphs" in op:
        _set_paragraphs(shp.text_frame, op["paragraphs"], default_color=default_color)
    else:  # 後から add_paragraph しても色が引き継がれるよう、空の段落の endParaRPr に明示する
        for p_el in _paragraph_elements(shp.text_frame):
            end = p_el.find(qn("a:endParaRPr"))
            if end is None:
                end = OxmlElement("a:endParaRPr")
                p_el.append(end)
            fmt.apply_run_fmt(end, {"color": default_color})
    if "text_frame" in op:
        fmt.apply_text_frame(shp.text_frame._txBody.bodyPr, op["text_frame"])
    _register_ref(ctx, op, slide, shp)


def _op_add_image(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    path = _resolve_image(ctx, op["image"])
    box = op["box"]
    left, top, width, height = ctx.emu(box)
    try:
        pic = slide.shapes.add_picture(str(path), left, top, width=width, height=height)
    except Exception as exc:
        raise OperationError(f"画像を読み込めません: {op['image']!r}（{type(exc).__name__}: {exc}）") from exc
    if pic.top + pic.height > ctx.slide_h * 1.0001:
        el = pic._element
        el.getparent().remove(el)
        raise OperationError(
            f"画像 {op['image']!r} が縦横比のためスライドの下へはみ出します（w を小さくするか h も指定してください）"
        )
    _register_ref(ctx, op, slide, pic)


def _split_by_weights(total: int, weights: list[float]) -> list[int]:
    """合計 `total`（EMU）を重みで割り振る。端数は最後に寄せて合計を必ず合わせる。"""
    s = sum(weights)
    out: list[int] = []
    used = 0
    for i, w in enumerate(weights):
        if i == len(weights) - 1:
            out.append(total - used)
        else:
            v = round(total * w / s)
            out.append(v)
            used += v
    return out


def _op_add_table(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    rows = op["rows"]
    left, top, width, height = ctx.emu(op["box"])
    gf = slide.shapes.add_table(len(rows), len(rows[0]), left, top, width, height)
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            _set_paragraphs(gf.table.cell(r, c).text_frame, [{"text": text}])
    table = gf.table
    if "col_widths" in op:
        for col, w in zip(table.columns, _split_by_weights(width, op["col_widths"])):
            col.width = w
    if "first_row" in op:
        table.first_row = op["first_row"]
    if "banded_rows" in op:
        table.horz_banding = op["banded_rows"]
    _register_ref(ctx, op, slide, gf)


def _get_table(ctx: OpContext, slide, op: dict, verb: str):
    shape = ctx.find_shape(slide, {"shape": op["shape"]}, children=True)
    _ensure_unprotected(shape, verb)
    if shape_kind(shape) != "table":
        raise OperationError(f"図形 {shape.shape_id}（{shape_kind(shape)}）は表ではありません")
    return shape, shape.table


def _op_set_cell(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape, table = _get_table(ctx, slide, op, "編集")
    n_rows, n_cols = len(table.rows), len(table.columns)
    if op["row"] >= n_rows or op["col"] >= n_cols:
        raise OperationError(f"セル（row={op['row']}, col={op['col']}）がありません（表は {n_rows} 行 {n_cols} 列。0 起点）")
    cell = table.cell(op["row"], op["col"])
    if cell.is_spanned:
        raise OperationError(f"セル（row={op['row']}, col={op['col']}）は結合セルの内側です。結合の左上のセルを指定してください")
    _set_paragraphs(cell.text_frame, [{"text": op["text"]}])


def _op_move_shape(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_shape(slide, {"shape": op["shape"]})
    _ensure_unprotected(shape, "移動")
    if shape_kind(shape) == "connector":
        raise OperationError(f"図形 {shape.shape_id}（connector）は端点で位置が決まるので移動できません（コネクタは update_connector で）")
    left, top, width, height = ctx.emu(op["box"])
    shape.left, shape.top, shape.width, shape.height = left, top, width, height
    _geometry_changed(ctx, slide, [shape])


def _op_delete_shape(ctx: OpContext, op: dict) -> None:
    """図形を消す。**その図形（グループなら中の図形も）に繋がるコネクタも一緒に消す**（§20.5 V-2）。消したコネクタの shape_id は
    `ctx.cascaded` に積む（結果の `cascaded`・チャットの応答に出る）。一緒に消すコネクタがアニメーションの参照先、または人間のグループの
    中にあれば**操作ごと拒否**する（何も消さない）。"""
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_shape(slide, {"shape": op["shape"]})
    _ensure_unprotected(shape, "削除")
    animated = animated_shape_ids(slide)
    if shape.shape_id in animated:
        raise OperationError(
            f"図形 {shape.shape_id} はアニメーションが参照しているため削除できません"
            "（アニメーションの整合は未検証＝U-11。PowerPoint で直接消してください）"
        )
    doomed_ids = {shape.shape_id}
    if shape_kind(shape) == "group":
        from .visual_ops import _descendant_ids

        doomed_ids = _descendant_ids(shape)
    cascade = [el for el in connectors.attached_connector_elements(slide._element, doomed_ids)
               if el is not shape._element and el.getparent() is not None]
    cascade_ids = []
    for el in cascade:
        cid = int(el.find(qn("p:nvCxnSpPr") + "/" + qn("p:cNvPr")).get("id"))
        if cid in doomed_ids:   # 消す図形（グループ）の中のコネクタは図形と一緒に消える
            continue
        if cid in animated:
            raise OperationError(
                f"図形 {shape.shape_id} に繋がるコネクタ {cid} がアニメーションに参照されているため削除できません"
                "（PowerPoint で直接消してください。何も削除していません）"
            )
        hit = _find_in_groups(slide.shapes, cid)
        if hit is not None and not all(is_comp_made(g) for g in hit[1]):
            raise OperationError(
                f"図形 {shape.shape_id} に繋がるコネクタ {cid} が人間のグループの中にあるため一緒に削除できません"
                "（PowerPoint で直接消してください。何も削除していません）"
            )
        cascade_ids.append((cid, el))
    el = shape._element
    el.getparent().remove(el)
    for cid, cel in cascade_ids:
        if cel.getparent() is not None:
            cel.getparent().remove(cel)
        ctx.cascaded.append(cid)
    if cascade_ids:
        logger.info("delete_shape: 図形 %s に繋がるコネクタ %s も一緒に削除しました", shape.shape_id, [c for c, _ in cascade_ids])


def _op_set_notes(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    tf = slide.notes_slide.notes_text_frame
    if tf is None:
        raise OperationError(f"スライド {slide.slide_id} のノートに本文欄がありません")
    text, removed = strip_cite_ids(op["text"])
    if removed:
        # 台本は TTS で読み上げられるので、出典 id は書かない（O-17 A）。拒否して作り直させず、取り除いて当てる（B8。⚠ AI 判断）
        logger.info("set_notes: cite ids removed from the notes of slide %s: %s", slide.slide_id, removed)
        ctx.warnings.append({"code": "notes_cite_removed", "slide": slide.slide_id, "removed": removed,
                             "message": f"台本（ノート）に書かれた出典 id を取り除きました（音声で読み上げられるため。出典は画面の「出典」に記録します）: {', '.join(removed)}"})
    tf.text = text


# ---- 書式・図形・表・配置の操作（§20.4.2〜§20.4.7） ----

def _op_format_text(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    if "cell" in op:
        shape, table = _get_table(ctx, slide, op, "編集")
        r, c = op["cell"]["row"], op["cell"]["col"]
        if r >= len(table.rows) or c >= len(table.columns):
            raise OperationError(f"セル（row={r}, col={c}）がありません（表は {len(table.rows)} 行 {len(table.columns)} 列。0 起点）")
        cell = table.cell(r, c)
        if cell.is_spanned:
            raise OperationError(f"セル（row={r}, col={c}）は結合セルの内側です。結合の左上のセルを指定してください")
        tf = cell.text_frame
    else:
        shape = ctx.find_editable_text_shape(slide, op)
        tf = shape.text_frame
    p_els = _paragraph_elements(tf)
    if "paragraphs" in op:
        bad = [i for i in op["paragraphs"] if i >= len(p_els)]
        if bad:
            raise OperationError(f"paragraphs の段落番号 {bad} がありません（段落は {len(p_els)} 個。0 起点）")
        targets = [p_els[i] for i in sorted(set(op["paragraphs"]))]
    else:
        targets = p_els
    run_fmt, para_fmt = fmt.split_fmt(op)
    link_given = "link" in op
    part = tf.part
    if "find" in op:
        matched = 0
        for p_el in targets:
            for run, inside in _split_runs_for_find(p_el, op["find"]):
                if not inside:
                    continue
                matched += 1
                rpr = fmt._rpr_of(run)
                fmt.apply_run_fmt(rpr, run_fmt)
                if link_given:
                    fmt.apply_run_link(rpr, op["link"], part)
        if matched == 0:
            raise OperationError(f"図形 {shape.shape_id}: 「{op['find']}」が見つかりません（書式を当てる文字が 1 つも一致しません）")
        return
    for p_el in targets:
        _apply_fmt_to_paragraph(p_el, run_fmt, para_fmt, part, link=op.get("link"), link_given=link_given)


def _op_format_text_frame(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_shape(slide, op, children=True)
    kind = shape_kind(shape)
    if kind == "table":
        raise OperationError(f"図形 {shape.shape_id}（table）に文字枠はありません（セルの余白は format_cells の margins で）")
    _ensure_unprotected(shape, "書式変更")
    if kind not in ("placeholder", "textbox", "autoshape") or not shape.has_text_frame:
        raise OperationError(f"図形 {shape.shape_id}（{kind}）は文字を持たないため文字枠を変えられません")
    fmt.apply_text_frame(shape.text_frame._txBody.bodyPr, {k: v for k, v in op.items() if k in fmt.TEXT_FRAME_KEYS})


_STYLE_BY_KIND = {
    "autoshape": {"fill", "line", "rotation", "adjustments", "shadow", "link"},
    "textbox": {"fill", "line", "rotation", "shadow", "link"},
    "placeholder": {"fill", "line", "rotation", "shadow", "link"},
    "picture": {"line", "rotation", "shadow", "link"},
    "connector": {"line", "shadow"},
}


def _op_format_shape(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_shape(slide, {"shape": op["shape"]}, children=True)
    kind = shape_kind(shape)
    if kind == "table":
        raise OperationError(f"図形 {shape.shape_id}（table）の見た目は format_cells・format_table で（表の塗りは format_cells で）")
    if is_comp_made(shape):
        hint = "グラフは update_chart で" if kind == "chart" else "グループは ungroup してから"
        raise OperationError(f"図形 {shape.shape_id}（{kind}）には format_shape を当てられません（{hint}）")
    _ensure_unprotected(shape, "書式変更")
    allowed = _STYLE_BY_KIND.get(kind)
    if allowed is None:
        raise OperationError(f"図形 {shape.shape_id}（{kind}）には format_shape を当てられません")
    if kind == "picture" and "fill" in op and visual_ops.is_comp_icon(shape):
        # 画像に fill（背景の塗り）は無い。comp-slide が add_icon で入れたアイコンだけは fill.color を「絵の色」と読んで SVG・PNG 代替を塗り直す（IC-3）。
        # fill は spPr へ書かせない（書くと画像の背面に塗りが出る）
        visual_ops.recolor_icon(ctx, slide, shape, op["fill"])
        op = {k: v for k, v in op.items() if k != "fill"}
    bad = sorted((_STYLE_KEYS & set(op)) - allowed)
    if bad:
        hint = ("。画像の fill（色）を変えられるのは comp-slide が add_icon で入れたアイコンだけです"
                "（人間が入れた画像・add_svg の SVG は、色を変えるなら SVG を書き直して add_svg し直してください）") if kind == "picture" and "fill" in bad else ""
        raise OperationError(
            f"{kind} には {bad} を当てられません（当てられるもの: {sorted(allowed)}）{hint}"
        )
    line = op.get("line")
    if isinstance(line, dict) and kind != "connector" and {"begin_arrow", "end_arrow", "arrow_size"} & set(line):
        raise OperationError("矢印はコネクタだけに付けられます")
    _apply_style(ctx, shape, op)
    if "rotation" in op:
        _geometry_changed(ctx, slide, [shape])


def _op_set_background(ctx: OpContext, op: dict) -> None:
    """スライドの背景。`inherit` は指定を外してマスターに従う（マスター上の図形は背景を変えても残る＝探針 P5）。"""
    slide = ctx.find_slide(op["slide"])
    c_sld = slide._element.cSld
    for bg in c_sld.findall(qn("p:bg")):
        c_sld.remove(bg)
    if op["fill"] == "inherit":
        return
    bg = etree.Element(qn("p:bg"))
    bg_pr = etree.SubElement(bg, qn("p:bgPr"))
    bg_pr.append(fmt.build_fill(op["fill"]))
    etree.SubElement(bg_pr, qn("a:effectLst"))
    c_sld.insert(0, bg)  # p:bg は cSld の先頭（spTree より前）


def _cell_rect(table, rng: dict) -> tuple[int, int, int, int]:
    r0, c0 = rng["row"], rng["col"]
    r1, c1 = r0 + rng.get("rows", 1) - 1, c0 + rng.get("cols", 1) - 1
    n_rows, n_cols = len(table.rows), len(table.columns)
    if r1 >= n_rows or c1 >= n_cols:
        raise OperationError(f"range が表の外です（表は {n_rows} 行 {n_cols} 列。0 起点。range は行 {r0}〜{r1}・列 {c0}〜{c1}）")
    return r0, c0, r1, c1


def _border_choice(borders: dict, side: str, outer: bool) -> Any:
    """**個別（top 等）＞ outer/inner ＞ all** の順で、その辺に当てる Line（無ければ None）。"""
    if side in ("top", "bottom", "left", "right"):
        order = (side, "outer", "all") if outer else (("inner_h" if side in ("top", "bottom") else "inner_v"), "inner", "all")
    else:
        raise ValueError(side)
    for key in order:
        if key in borders:
            return borders[key]
    return None


def _op_format_cells(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape, table = _get_table(ctx, slide, op, "書式変更")
    r0, c0, r1, c1 = _cell_rect(table, op["range"])
    n_rows, n_cols = len(table.rows), len(table.columns)
    run_fmt, para_fmt = fmt.split_fmt(op)
    borders = op.get("borders")

    def tc_pr(r: int, c: int):
        return table.cell(r, c)._tc.get_or_add_tcPr()

    def put_border(r: int, c: int, tag: str, line: Any) -> None:
        fmt.apply_line(tc_pr(r, c), line, fmt.TCPR_ORDER, tag=tag, default_width=1.0)

    for r in range(r0, r1 + 1):
        for c in range(c0, c1 + 1):
            cell = table.cell(r, c)
            pr = tc_pr(r, c)
            if "fill" in op:
                fmt.set_child(pr, fmt.build_fill(op["fill"]), fmt.TCPR_ORDER)
            if "anchor" in op:
                pr.set("anchor", fmt.ANCHORS[op["anchor"]])
            for k, attr in (("left", "marL"), ("right", "marR"), ("top", "marT"), ("bottom", "marB")):
                if k in (op.get("margins") or {}):
                    pr.set(attr, str(round(op["margins"][k] * fmt.EMU_PER_PT)))
            if run_fmt or para_fmt:
                for p_el in cell.text_frame._txBody.findall(qn("a:p")):
                    _apply_fmt_to_paragraph(p_el, run_fmt, para_fmt, shape.part)
            if borders:
                # 隣のセルの向かい合う辺にも同じ線を書く（探針 P5: 競合すると片方の辺が描画に出ない疑い）
                sides = (
                    ("top", "a:lnT", r == r0, (r - 1, c, "a:lnB") if r == r0 and r > 0 else None),
                    ("bottom", "a:lnB", r == r1, (r + 1, c, "a:lnT") if r == r1 and r < n_rows - 1 else None),
                    ("left", "a:lnL", c == c0, (r, c - 1, "a:lnR") if c == c0 and c > 0 else None),
                    ("right", "a:lnR", c == c1, (r, c + 1, "a:lnL") if c == c1 and c < n_cols - 1 else None),
                )
                for side, tag, outer, neighbor in sides:
                    line = _border_choice(borders, side, outer)
                    if line is None:
                        continue
                    put_border(r, c, tag, line)
                    if neighbor is not None:
                        put_border(neighbor[0], neighbor[1], neighbor[2], line)


def _merge_owners(table) -> dict[tuple[int, int], tuple[int, int, int, int]]:
    """結合に含まれる全セル → (起点の row, col, 高さ, 幅)。"""
    owners: dict[tuple[int, int], tuple[int, int, int, int]] = {}
    for r in range(len(table.rows)):
        for c in range(len(table.columns)):
            cell = table.cell(r, c)
            if cell.is_merge_origin:
                h, w = cell.span_height, cell.span_width
                for rr in range(r, r + h):
                    for cc in range(c, c + w):
                        owners[(rr, cc)] = (r, c, h, w)
    return owners


def _op_merge_cells(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape, table = _get_table(ctx, slide, op, "編集")
    r0, c0, r1, c1 = _cell_rect(table, op["range"])
    owners = _merge_owners(table)
    inside = {(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)}
    origins = sorted({owners[rc][:2] for rc in inside if rc in owners})
    if op.get("unmerge"):
        if not table.cell(r0, c0).is_merge_origin:
            raise OperationError(f"セル（row={r0}, col={c0}）は結合の起点ではありません。解除するには結合の左上のセルを range の左上にしてください")
        for orow, ocol in origins:
            table.cell(orow, ocol).split()
        return
    for orow, ocol in origins:  # 範囲に一部だけ重なる結合は拒否
        _, _, h, w = owners[(orow, ocol)]
        if not all((rr, cc) in inside for rr in range(orow, orow + h) for cc in range(ocol, ocol + w)):
            raise OperationError(
                f"range は既存の結合（row={orow}, col={ocol}, {h} 行 {w} 列）に一部だけ重なります。結合全体を含めるか、先に解除してください"
            )
    for r, c in sorted(inside):
        if (r, c) == (r0, c0):
            continue
        if table.cell(r, c).text_frame.text.strip():
            raise OperationError(
                f"結合で隠れるセル（row={r}, col={c}）に文字があります。先に set_cell で空にしてください"
            )
    for orow, ocol in origins:  # 範囲に完全に含まれる既存の結合は一度ほどいてから 1 つに結び直す
        table.cell(orow, ocol).split()
    table.cell(r0, c0).merge(table.cell(r1, c1))


def _reweight(current: list[int], weights: list, name: str) -> list[int]:
    """`null` の要素は今の値のまま、残りへ（合計を保って）重みで割り振る。"""
    if len(weights) != len(current):
        raise OperationError(f"{name} の個数 {len(weights)} が表の{'列' if name == 'col_widths' else '行'}の数 {len(current)} と違います")
    total = sum(current)
    kept = sum(v for v, w in zip(current, weights) if w is None)
    budget = total - kept
    if budget <= 0:
        raise OperationError(f"{name}: 割り振れる余地がありません（null の要素だけで今の合計を使い切っています）")
    alloc = iter(_split_by_weights(budget, [w for w in weights if w is not None]))
    return [v if w is None else next(alloc) for v, w in zip(current, weights)]


def _op_format_table(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape, table = _get_table(ctx, slide, op, "書式変更")
    if "col_widths" in op:
        new = _reweight([c.width for c in table.columns], op["col_widths"], "col_widths")
        for col, w in zip(table.columns, new):
            col.width = w
        shape.width = sum(new)
    if "row_heights" in op:
        new = _reweight([r.height for r in table.rows], op["row_heights"], "row_heights")
        for row, h in zip(table.rows, new):
            row.height = h
        shape.height = sum(new)
    flags = {"first_row": "first_row", "first_col": "first_col", "last_row": "last_row", "last_col": "last_col",
             "banded_rows": "horz_banding", "banded_cols": "vert_banding"}
    for key, attr in flags.items():
        if key in op:
            setattr(table, attr, op[key])
    if "col_widths" in op or "row_heights" in op:
        _geometry_changed(ctx, slide, [shape])


def _movable_shapes(ctx: OpContext, slide, refs: list, verb: str, *, allow_connector: bool = False) -> list:
    """位置を変える・まとめる対象。保護要素・（既定では）コネクタ・グループの中の図形・重複を拒否する。"""
    shapes = []
    for ref in refs:
        shape = ctx.find_shape(slide, {"shape": ref})  # グループの中の図形はここで拒否される
        _ensure_unprotected(shape, verb)
        if shape_kind(shape) == "connector" and not allow_connector:
            raise OperationError(f"図形 {shape.shape_id}（connector）は端点で位置が決まるので{verb}できません（コネクタは update_connector で）")
        if any(s.shape_id == shape.shape_id for s in shapes):
            raise OperationError(f"図形 {shape.shape_id} が重複しています")
        shapes.append(shape)
    return shapes


def _op_align_shapes(ctx: OpContext, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shapes = _movable_shapes(ctx, slide, op["shapes"], "揃え")
    rel = op.get("relative_to", "shapes")
    geoms = [_geom(s) for s in shapes]
    if rel == "slide":
        box_l, box_t, box_r, box_b = 0, 0, ctx.slide_w, ctx.slide_h
    else:
        box_l = min(g[0] for g in geoms)
        box_t = min(g[1] for g in geoms)
        box_r = max(g[0] + g[2] for g in geoms)
        box_b = max(g[1] + g[3] for g in geoms)
    how = op["align"]
    for shape, (left, top, width, height) in zip(shapes, geoms):
        if how == "left":
            left = box_l
        elif how == "center":
            left = (box_l + box_r) / 2 - width / 2
        elif how == "right":
            left = box_r - width
        elif how == "top":
            top = box_t
        elif how == "middle":
            top = (box_t + box_b) / 2 - height / 2
        elif how == "bottom":
            top = box_b - height
        _set_geom(shape, left, top, width, height)
    _geometry_changed(ctx, slide, shapes)


def _op_distribute_shapes(ctx: OpContext, op: dict) -> None:
    """両端の図形は動かさず、間隔を等しくする（PowerPoint の「左右に整列」「上下に整列」と同じ）。"""
    slide = ctx.find_slide(op["slide"])
    shapes = _movable_shapes(ctx, slide, op["shapes"], "均等割り")
    horizontal = op["direction"] == "horizontal"
    key = 0 if horizontal else 1
    size = 2 if horizontal else 3
    ordered = sorted(((s, _geom(s)) for s in shapes), key=lambda t: t[1][key])
    first, last = ordered[0][1], ordered[-1][1]
    span = last[key] + last[size] - first[key]
    gap = (span - sum(g[size] for _, g in ordered)) / (len(ordered) - 1)
    pos = first[key] + first[size] + gap
    for shape, g in ordered[1:-1]:
        left, top, width, height = g
        if horizontal:
            left = pos
        else:
            top = pos
        _set_geom(shape, left, top, width, height)
        pos += g[size] + gap
    _geometry_changed(ctx, slide, [s for s, _ in ordered[1:-1]])


def _op_reorder_shape(ctx: OpContext, op: dict) -> None:
    """`front`=最前面（spTree の末尾）・`back`=最背面・`forward`/`backward`=隣と入れ替え。既に端なら何もしない。"""
    slide = ctx.find_slide(op["slide"])
    (shape,) = _movable_shapes(ctx, slide, [op["shape"]], "重なり順の変更")
    tree = slide.shapes._spTree
    el = shape._element
    skip = (qn("p:nvGrpSpPr"), qn("p:grpSpPr"), qn("p:extLst"))
    items = [c for c in tree if c.tag not in skip]
    idx = items.index(el)
    to = op["to"]
    if to == "front":
        if idx != len(items) - 1:
            tree.remove(el)
            tree.insert_element_before(el, "p:extLst")
    elif to == "back":
        if idx != 0:
            tree.remove(el)
            tree.find(qn("p:grpSpPr")).addnext(el)
    elif to == "forward":
        if idx < len(items) - 1:
            items[idx + 1].addnext(el)
    elif idx > 0:  # backward
        items[idx - 1].addprevious(el)


_GROUPABLE = ("autoshape", "textbox", "picture", "connector", "table", "chart", "group")


def _op_group_shapes(ctx: OpContext, op: dict) -> None:
    """図形を comp-slide のグループ（`comp-group <id>`）にまとめる。グループは最前面の構成要素の位置に入る（chOff/chExt は off/ext と同じ）。"""
    slide = ctx.find_slide(op["slide"])
    shapes = _movable_shapes(ctx, slide, op["shapes"], "グループ化", allow_connector=True)
    animated = animated_shape_ids(slide)
    for s in shapes:
        kind = shape_kind(s)
        if kind not in _GROUPABLE:
            raise OperationError(f"図形 {s.shape_id}（{kind}）はグループ化できません（プレースホルダはグループにできません）")
        if s.shape_id in animated:
            raise OperationError(f"図形 {s.shape_id} はアニメーションが参照しているためグループ化できません（PowerPoint で直接まとめてください）")
    tree = slide.shapes._spTree
    children = list(tree)
    shapes.sort(key=lambda s: children.index(s._element))
    after = shapes[-1]._element.getnext()  # 最前面の構成要素の次の要素。グループはその手前（＝元の最前面の位置）に入る
    grp = slide.shapes.add_group_shape(shapes)
    grp.name = f"comp-group {grp.shape_id}"
    g_el = grp._element
    tree.remove(g_el)
    if after is not None and after.getparent() is tree:
        after.addprevious(g_el)
    else:
        tree.insert_element_before(g_el, "p:extLst")
    _register_ref(ctx, op, slide, grp)


def _xfrm_of(el):
    tag = etree.QName(el).localname
    if tag == "graphicFrame":
        return el.find(qn("p:xfrm"))
    if tag == "grpSp":
        pr = el.find(qn("p:grpSpPr"))
    else:
        pr = el.find(qn("p:spPr"))
    return pr.find(qn("a:xfrm")) if pr is not None else None


def _op_ungroup(ctx: OpContext, op: dict) -> None:
    """comp-slide が作ったグループだけをほどく。子は元の位置（重なり順）に並び、座標は chOff/chExt → off/ext の変換でスライド座標へ直す。"""
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_shape(slide, {"shape": op["shape"]})
    kind = shape_kind(shape)
    if kind != "group":
        raise OperationError(f"図形 {shape.shape_id}（{kind}）はグループではありません")
    _ensure_unprotected(shape, "解除")
    if shape.shape_id in animated_shape_ids(slide):
        raise OperationError(f"グループ {shape.shape_id} はアニメーションが参照しているため解除できません（PowerPoint で直接ほどいてください）")
    grp = shape._element
    xfrm = grp.find(qn("p:grpSpPr")).find(qn("a:xfrm"))
    if xfrm is not None and (xfrm.get("rot") not in (None, "0") or xfrm.get("flipH") in ("1", "true") or xfrm.get("flipV") in ("1", "true")):
        raise OperationError(f"グループ {shape.shape_id} は回転または反転しています。PowerPoint でほどいてください")
    sx = sy = 1.0
    ox = oy = cx0 = cy0 = 0
    if xfrm is not None:
        off, ext, ch_off, ch_ext = (xfrm.find(qn(t)) for t in ("a:off", "a:ext", "a:chOff", "a:chExt"))
        if None not in (off, ext, ch_off, ch_ext):
            ox, oy, cx0, cy0 = int(off.get("x")), int(off.get("y")), int(ch_off.get("x")), int(ch_off.get("y"))
            if int(ch_ext.get("cx")):
                sx = int(ext.get("cx")) / int(ch_ext.get("cx"))
            if int(ch_ext.get("cy")):
                sy = int(ext.get("cy")) / int(ch_ext.get("cy"))
    skip = (qn("p:nvGrpSpPr"), qn("p:grpSpPr"), qn("p:extLst"))
    for child in [c for c in grp if c.tag not in skip]:
        cx = _xfrm_of(child)
        if cx is not None:
            c_off, c_ext = cx.find(qn("a:off")), cx.find(qn("a:ext"))
            if c_off is not None:
                c_off.set("x", str(round(ox + (int(c_off.get("x")) - cx0) * sx)))
                c_off.set("y", str(round(oy + (int(c_off.get("y")) - cy0) * sy)))
            if c_ext is not None:
                c_ext.set("cx", str(round(int(c_ext.get("cx")) * sx)))
                c_ext.set("cy", str(round(int(c_ext.get("cy")) * sy)))
        grp.addprevious(child)
    grp.getparent().remove(grp)


def _op_crop_image(ctx: OpContext, op: dict) -> None:
    """トリミングを**置き換える**（累積しない。書かなかった辺は今のまま）。画面上で残る部分は動かさず、図形の枠を切った分だけ縮める。

    SVG の画像（アイコン・`add_svg`）も切れる（B12 の実機で `srcRect` が SVG の描画そのものを切ることを確認済み＝§20.5 暫定表の解除条件）。"""
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_shape(slide, {"shape": op["shape"]})
    _ensure_unprotected(shape, "トリミング")
    if shape_kind(shape) != "picture":
        raise OperationError(f"図形 {shape.shape_id}（{shape_kind(shape)}）は画像ではありません")
    cur = {"left": shape.crop_left, "top": shape.crop_top, "right": shape.crop_right, "bottom": shape.crop_bottom}
    new = {k: (op[k] / 100 if k in op else cur[k]) for k in cur}
    if new["left"] + new["right"] >= 1 or new["top"] + new["bottom"] >= 1:
        raise OperationError("トリミング後に何も残りません（left + right と top + bottom はそれぞれ 100 未満）")
    left, top, width, height = _geom(shape)
    vis_w, vis_h = 1 - cur["left"] - cur["right"], 1 - cur["top"] - cur["bottom"]
    if vis_w <= 0 or vis_h <= 0:
        raise OperationError(f"図形 {shape.shape_id} の今のトリミングが不正です（残る部分がありません）")
    full_w, full_h = width / vis_w, height / vis_h
    full_l, full_t = left - cur["left"] * full_w, top - cur["top"] * full_h
    shape.crop_left, shape.crop_top, shape.crop_right, shape.crop_bottom = new["left"], new["top"], new["right"], new["bottom"]
    _set_geom(shape, full_l + new["left"] * full_w, full_t + new["top"] * full_h,
              full_w * (1 - new["left"] - new["right"]), full_h * (1 - new["top"] - new["bottom"]))
    _geometry_changed(ctx, slide, [shape])


# ---------------------------------------------------------------------------
# 操作の登録（表引き。後続の操作はここへ 1 行足す）
# ---------------------------------------------------------------------------

_TEXT_FMT_KEYS = frozenset({"link"}) | _FMT_KEYS
_MAKES = frozenset({"ref"})

# (名前, 必須キー, 任意キー, 図形の宛先 shape|ph を取るか, 形の検証, 適用)
_REGISTRY = [
    ("add_slide", {"layout"}, {"after", "ref"}, False, _check_add_slide, _op_add_slide),
    ("delete_slide", {"slide"}, set(), False, None, _op_delete_slide),
    ("move_slide", {"slide", "after"}, set(), False, _check_move_slide, _op_move_slide),
    ("set_text", {"slide", "paragraphs"}, set(), True, _check_set_text, _op_set_text),
    ("replace_text", {"slide", "find", "replace"}, set(), True, _check_replace_text, _op_replace_text),
    ("add_paragraph", {"slide"}, {"text", "runs", "level", "at"} | _TEXT_FMT_KEYS, True, _check_add_paragraph, _op_add_paragraph),
    ("delete_paragraph", {"slide", "index"}, set(), True, _check_delete_paragraph, _op_delete_paragraph),
    ("add_textbox", {"slide", "box", "paragraphs"}, {"text_frame"} | _MAKES, False, _check_add_textbox, _op_add_textbox),
    ("add_shape", {"slide", "kind", "box"}, {"paragraphs", "text_frame"} | _STYLE_KEYS | _MAKES, False, _check_add_shape, _op_add_shape),
    ("add_image", {"slide", "image", "box"}, _MAKES, False, _check_add_image, _op_add_image),
    ("add_table", {"slide", "box", "rows"}, {"col_widths", "first_row", "banded_rows"} | _MAKES, False, _check_add_table, _op_add_table),
    ("set_cell", {"slide", "shape", "row", "col", "text"}, set(), False, _check_set_cell, _op_set_cell),
    ("move_shape", {"slide", "shape", "box"}, set(), False, _check_move_shape, _op_move_shape),
    ("delete_shape", {"slide", "shape"}, set(), False, None, _op_delete_shape),
    ("set_notes", {"slide", "text"}, set(), False, _check_set_notes, _op_set_notes),
    # --- §20.4 の追加分 ---
    ("format_text", {"slide"}, {"paragraphs", "find", "cell"} | _TEXT_FMT_KEYS, True, _check_format_text, _op_format_text),
    ("format_text_frame", {"slide"}, set(fmt.TEXT_FRAME_KEYS), True, _check_format_text_frame, _op_format_text_frame),
    ("format_shape", {"slide", "shape"}, set(_STYLE_KEYS), False, _check_format_shape, _op_format_shape),
    ("set_background", {"slide", "fill"}, set(), False, _check_set_background, _op_set_background),
    ("format_cells", {"slide", "shape", "range"}, {"fill", "borders", "anchor", "margins"} | _FMT_KEYS, False, _check_format_cells, _op_format_cells),
    ("merge_cells", {"slide", "shape", "range"}, {"unmerge"}, False, _check_merge_cells, _op_merge_cells),
    ("format_table", {"slide", "shape"}, {"col_widths", "row_heights"} | set(_TABLE_FLAGS), False, _check_format_table, _op_format_table),
    ("align_shapes", {"slide", "shapes", "align"}, {"relative_to"}, False, _check_align_shapes, _op_align_shapes),
    ("distribute_shapes", {"slide", "shapes", "direction"}, set(), False, _check_distribute_shapes, _op_distribute_shapes),
    ("reorder_shape", {"slide", "shape", "to"}, set(), False, _check_reorder_shape, _op_reorder_shape),
    ("group_shapes", {"slide", "shapes"}, _MAKES, False, _check_group_shapes, _op_group_shapes),
    ("ungroup", {"slide", "shape"}, set(), False, None, _op_ungroup),
    ("crop_image", {"slide", "shape"}, {"left", "top", "right", "bottom"}, False, _check_crop_image, _op_crop_image),
]
for _name, _req, _opt, _target, _check, _apply in _REGISTRY:
    register_action(_name, _req, _opt, takes_target=_target, check=_check, apply=_apply)
assert set(_HANDLERS) == set(ACTIONS)


def apply_to_presentation(prs, operations: list[dict], *, images_dir: Path | None = None,
                          cowork_dir: Path | None = None, dry_run: bool = False,
                          svg_renderer: Callable[[bytes, Path], bytes] | None = None,
                          tmp_dir: Path | None = None, icons_dir: Path | None = None) -> OpContext:
    """全操作を**メモリ上の** `prs` に順に当てる。不正があれば `OperationError`（`prs` は捨てること）。

    `svg_renderer(svg_bytes, tmp_dir) -> png_bytes` は `add_svg`／PNG の無い `add_icon` の PNG 代替を作る（COM。サービスが渡す）。
    無ければ（または失敗したら）透明ダミーにして警告 `svg_fallback_dummy`（`ctx.warnings`）。`dry_run` では呼ばない。

    形の検証は全操作をまとめて行い、最初の 1 件を例外にする（残りは `validate_shapes` で取れる）。
    """
    shape_errors = validate_shapes(operations)
    if shape_errors:
        first = shape_errors[0]
        if len(shape_errors) > 1:
            extra = "／".join(str(e) for e in shape_errors[1:])
            raise OperationError(f"{first.reason}（ほかの不正: {extra}）", first.index)
        raise first
    operations = resolve_slide_numbers(prs, operations)   # B18: slide_no → slide_id（当てる前の並びで）
    ctx = OpContext(prs=prs, images_dir=images_dir, icons_dir=icons_dir, cowork_dir=cowork_dir, dry_run=dry_run,
                    svg_renderer=svg_renderer, tmp_dir=tmp_dir, operations=operations,
                    numbers_before={s.slide_id: n for n, s in enumerate(prs.slides, start=1)})
    sections_before = _read_sections(prs)
    for i, op in enumerate(operations):
        ids_before = [s.slide_id for s in prs.slides] if op["action"] == "add_slide" else None
        try:
            _HANDLERS[op["action"]](ctx, op)
        except OperationError as exc:
            raise exc.with_index(i) from None
        _note_target(ctx, op, ids_before)
        fontcheck.check_op(ctx, op, i)   # B14b: 書いた size が下限未満なら警告（拒否しない）
        contrast.check_op(ctx, op, i)    # B20: 書いた文字色が塗り（無ければ背景）と読めない組なら警告（拒否しない）
    _normalize_sections(prs, sections_before)
    return ctx


def _note_target(ctx: OpContext, op: dict, ids_before: list[int] | None) -> None:
    """操作が指した（add_slide なら作った）スライドを `ctx.targets` に足す（B18: 応答に実際の番号を注記するため）。"""
    if ids_before is not None:
        found = [s.slide_id for s in ctx.prs.slides if s.slide_id not in set(ids_before)]
    elif "slide" in op:
        found = [ctx.resolve_slide_id(op["slide"])]
    else:
        found = []
    for sid in found:
        if sid not in ctx.targets:
            ctx.targets.append(sid)


# コネクタ・アイコン・SVG・グラフの操作の登録（`register_action`・`GEOMETRY_HOOKS` を使うので、この表の後に読み込む）
from . import visual_ops  # noqa: E402,F401
from . import chart_ops  # noqa: E402,F401
