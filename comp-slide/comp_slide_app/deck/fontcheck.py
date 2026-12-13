"""文字サイズの下限（B14b）。LLM に掛け算をさせず、状態 JSON に**計算済みの値**を載せる。

- `min_font_pt(width_pt)` — 状態 JSON の `min_font_pt`（`{title, body, label, note}`・pt）。基準は幅 960pt（16:9 標準）の
  題 28・本文 18・ラベル 14・注記 10 を `幅 ÷ 960` 倍して 0.5pt 単位に切り上げたもの
- `check_op(ctx, op, index)` — 操作を 1 つ当てた直後に呼ぶ。**今回の操作が書いた** `size` が下限を下回れば
  `ctx.warnings` に `{code: "font_too_small", ...}` を足す（**拒否はしない**。操作は成功している）

どの下限に当たるかは宛先の図形で決める（⚠ AI 判断）: 題の座席＝title／フッター・日付・番号の座席＝note／その他の座席＝body／
図形・表＝label／テキストボックス＝下端（y ≥ 88%）なら note・長い文（40 字以上か 3 段落以上）なら body・それ以外は label。
"""
from __future__ import annotations

import logging
import math

from pptx.enum.shapes import PP_PLACEHOLDER


logger = logging.getLogger("comp_slide_app.deck.fontcheck")

BASE_WIDTH_PT = 960.0
# 幅 960pt のときの下限（pt）。slide_craft.md の本文 18／ラベル 14／注記 10・題は oka-style-deck の 1440pt 幅で 42pt の 2/3
BASE_MIN_PT = {"title": 28, "body": 18, "label": 14, "note": 10}
# 図解の結論文（slide_craft.md §2: size 20〜24 × scale）
BASE_CONCLUSION_PT = (20, 24)

CATEGORY_LABELS = {"title": "題", "body": "本文", "label": "ラベル", "note": "注記"}
NOTE_REGION_Y_PCT = 88.0       # テキストボックスの上端がここ以下なら注記の領域
LONG_TEXT_CHARS = 40           # テキストボックスの文がこれ以上、または段落が 3 つ以上なら本文
LONG_TEXT_PARAGRAPHS = 3

_TITLE_TYPES = (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE)


def _scaled(base: float, width_pt: float) -> int | float:
    """`base × 幅 ÷ 960` を 0.5pt 単位に切り上げる。整数なら int（JSON を `18` と読ませる）。"""
    v = math.ceil(round(base * width_pt / BASE_WIDTH_PT, 6) * 2) / 2
    return int(v) if v == int(v) else v


def min_font_pt(width_pt: float) -> dict[str, int | float]:
    """幅 `width_pt`（pt）のデッキでの文字サイズの下限 `{title, body, label, note}`。"""
    return {k: _scaled(v, width_pt) for k, v in BASE_MIN_PT.items()}


def conclusion_font_pt(width_pt: float) -> list[int | float]:
    """図解の結論文の推奨サイズ `[最小, 最大]`。"""
    return [_scaled(v, width_pt) for v in BASE_CONCLUSION_PT]


def attach_to_state(state: dict, width_pt: float) -> None:
    """状態 JSON に `min_font_pt`・`recommended_font_pt`（`slide_size` の直後）を載せる。"""
    out = {}
    for k, v in state.items():
        out[k] = v
        if k == "slide_size":
            out["min_font_pt"] = min_font_pt(width_pt)
            out["recommended_font_pt"] = {"conclusion": conclusion_font_pt(width_pt)}
    if "min_font_pt" not in out:   # slide_size が無い状態（テストの代用など）でも載せる
        out["min_font_pt"] = min_font_pt(width_pt)
        out["recommended_font_pt"] = {"conclusion": conclusion_font_pt(width_pt)}
    state.clear()
    state.update(out)


# ---------------------------------------------------------------------------
# 操作が書いた size を集める
# ---------------------------------------------------------------------------

def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def written_sizes(op: dict) -> list[float]:
    """操作が書いた文字サイズ（pt）。トップの `size`・`paragraphs[]`・`runs[]`（その中の `runs[]` も）。"""
    out: list[float] = []

    def take(d) -> None:
        if isinstance(d, dict):
            if _is_num(d.get("size")):
                out.append(float(d["size"]))
            for r in d.get("runs") or []:
                take(r)

    take(op)
    for p in op.get("paragraphs") or []:
        take(p)
    return out


def _text_of(op: dict) -> tuple[str, int]:
    """操作が書いた文（連結）と段落数。"""
    texts: list[str] = []

    def one(p) -> str:
        if not isinstance(p, dict):
            return ""
        if isinstance(p.get("text"), str):
            return p["text"]
        return "".join(r.get("text", "") for r in p.get("runs") or [] if isinstance(r, dict) and isinstance(r.get("text"), str))

    paras = op.get("paragraphs")
    if isinstance(paras, list):
        texts = [one(p) for p in paras]
    elif "text" in op or "runs" in op:
        texts = [one(op)]
    return "".join(texts), len(texts)


def _textbox_category(text: str, n_paragraphs: int, top_pct: float | None) -> str:
    if top_pct is not None and top_pct >= NOTE_REGION_Y_PCT:
        return "note"
    if len(text) >= LONG_TEXT_CHARS or n_paragraphs >= LONG_TEXT_PARAGRAPHS:
        return "body"
    return "label"


def _placeholder_category(shape) -> str:
    from .model import FOOTER_PLACEHOLDER_TYPES   # model が本モジュールを読むので遅延 import

    try:
        ptype = shape.placeholder_format.type
    except Exception:
        return "body"
    if ptype in _TITLE_TYPES:
        return "title"
    if ptype in FOOTER_PLACEHOLDER_TYPES:
        return "note"
    return "body"


def _classify(ctx, op: dict) -> tuple[str, str]:
    """(下限の種類, 図形の呼び名)。宛先を解決できなければ label（ログ）。"""
    from .model import shape_kind

    action = op.get("action")
    text, n_par = _text_of(op)
    slide_h = ctx.slide_h or 1
    if action == "add_textbox":
        top = op.get("box", {}).get("y") if isinstance(op.get("box"), dict) else None
        return _textbox_category(text, n_par, top if _is_num(top) else None), "テキストボックス"
    if action == "add_shape":
        return "label", "図形"
    try:
        slide = ctx.find_slide(op["slide"])
        shape = ctx.find_shape(slide, op, children=True)
    except Exception as exc:
        logger.info("文字サイズの下限の判定: 宛先を解決できませんでした（ラベル扱いにします）action=%s: %s", action, exc)
        return "label", "図形"
    kind = shape_kind(shape)
    if kind == "placeholder":
        return _placeholder_category(shape), "座席"
    if kind == "textbox":
        if not text:
            try:
                text = shape.text_frame.text
                n_par = len(shape.text_frame.paragraphs)
            except Exception:
                pass
        top = (shape.top / slide_h * 100) if shape.top is not None else None
        return _textbox_category(text, n_par, top), "テキストボックス"
    if kind == "table":
        return "label", "表"
    return "label", "図形"


def check_op(ctx, op: dict, index: int) -> None:
    """操作を当てた**直後**に呼ぶ。書いた size が下限未満なら `ctx.warnings` に `font_too_small` を足す（拒否しない）。

    1 つの操作につき警告は 1 件（最も小さい size）。size を書いていない操作は何もしない。
    """
    sizes = written_sizes(op)
    if not sizes:
        return
    from .model import EMU_PER_PT

    width_pt = ctx.slide_w / EMU_PER_PT
    try:
        category, what = _classify(ctx, op)
    except Exception:  # 警告のための判定で操作を落とさない
        logger.exception("文字サイズの下限の判定に失敗しました（警告を出さず続けます）action=%s", op.get("action"))
        return
    floor = min_font_pt(width_pt)[category]
    smallest = min(sizes)
    if smallest + 1e-9 >= floor:
        return
    slide_id = op.get("slide")
    msg = (
        f"{index + 1} 番目の操作（{op.get('action')}）が書いた文字サイズ {smallest:g}pt は、"
        f"この幅（{width_pt:g}pt）の{CATEGORY_LABELS[category]}の最小 {floor:g}pt（状態 JSON の min_font_pt.{category}）を下回っています"
        f"（{what}）"
    )
    logger.info("font_too_small: %s", msg)
    ctx.warnings.append({
        "code": "font_too_small", "message": msg, "action": op.get("action"), "op_index": index,
        "slide": slide_id, "size": smallest, "min_pt": floor, "category": category,
    })
