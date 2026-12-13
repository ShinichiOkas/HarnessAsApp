"""デッキ単位の機械点検（スタイルの食い違い。受入 回 2 の P6 不合格・sprint slide-figures-gestalt-20261019）。**LLM を呼ばない**。

`figurecheck` は 1 枚ずつ点検する純関数（結果を 1 枚の XML で覚える）。これは**枚をまたぐ**点検なので別にする。

## 点検（1 つ）

| code | 何を見るか |
|---|---|
| `style_inconsistent` | 同じラベルの文字を持つ図形（autoshape）が、枚をまたいで**違う塗り**（テーマ色・明るさ・rgb）か**違う形**（kind）になっている |

ガイド G「同じ対象を指す要素は全枚で同じ色・同じ形」。基準は次の順:

1. **スタイル定義**（ストーリーボードの `style`）にそのラベルがあるとき: `colors[ラベル]` が Color（`accent1`・`{"theme", "brightness"}`・`#RRGGBB`）なら塗りの基準、
   `shapes[ラベル]` が kind なら形の基準。基準と違う枚を指摘する（1 枚しか無くても指摘する）
2. 無ければ、そのラベルを持つ**枚の数で多数派**の値（同数なら一番前の枚）。基準と違う枚を指摘する

## 範囲と除外（誤検出を避ける）

- 対象は autoshape（箱）。テキストボックス・プレースホルダ・画像・コネクタ・表・グラフは見ない（形や塗りの意味が違う）
- ラベルは文字を空白で畳んだ全文。`MAX_LABEL_CHARS` を超える文（本文）は見ない。スタイル定義との突き合わせもラベル全文の一致だけ（部分一致にしない）
- 塗りが明示されていない図形（テーマの既定を継ぐ）・形を読めない図形は、その側面は比べない（読めないものを食い違いと言わない）
- 同じ枚の中で同じラベルが違う塗りなのは見ない（強調など意図がある。枚をまたぐ食い違いだけ）
- 透明度は比べない（塗りの色の指定そのものを比べる）
- スタイル定義の色が Color として読めない（「グレー」など日本語の色名）ときは、その色の側面はデッキ内の多数派で見る

結果は `figurecheck` の指摘と同じ形 `{code, slide, slide_no, shape, shapes, message, …}`（呼び出し側が `stage: figure_check` を足す）。
`slide_ids` を渡すと、その枚への指摘だけ返す（今回操作していない枚は直させない）。
"""
from __future__ import annotations

import json
import logging
from collections import Counter

from pptx.oxml.ns import qn

from . import fmt, model

logger = logging.getLogger("comp_slide_app.deck.stylecheck")

CODE = "style_inconsistent"
MAX_LABEL_CHARS = 24          # これを超える文字は「対象の名前」ではなく本文とみなして見ない
MAX_PER_SLIDE = 8             # 1 枚あたりに返す件数の上限（LLM に見せる量を絞る。figurecheck.MAX_PER_CODE と同じ）


def color_key(color) -> str | None:
    """Color（`"accent1"`・`"#RRGGBB"`・`{"theme", "brightness"?}`）を比べられる文字列にする。`accent1` と明るさ 0 は同じ。読めなければ None。"""
    if fmt.check_color(color) is not None:
        return None
    if isinstance(color, dict):
        b = color.get("brightness", 0) or 0
        return color["theme"] if not b else f"{color['theme']}@{round(float(b), 1):g}"
    return color.upper() if color.startswith("#") else color


def describe_color(key: str) -> str:
    if "@" in key:
        name, b = key.split("@", 1)
        return f"{name}（明るさ {b}）"
    return key


def fill_key(sp_pr) -> str | None:
    """`p:spPr` の明示された塗りを比べられる文字列に。塗りなし＝`none`・グラデーション＝`gradient:…`・明示なし／読めない＝None（比べない）。"""
    if sp_pr is None:
        return None
    f = fmt.read_fill(sp_pr)
    if f is None:
        return None
    if f == "none":
        return "none"
    if isinstance(f, dict) and "color" in f:
        return color_key(f["color"])
    if isinstance(f, dict) and "gradient" in f:
        return "gradient:" + json.dumps(f["gradient"], sort_keys=True, ensure_ascii=False)
    return None


def describe_fill(key: str) -> str:
    if key == "none":
        return "塗りなし"
    if key.startswith("gradient:"):
        return "グラデーション"
    return describe_color(key)


_KIND_NAMES: dict | None = None


def kind_name(shape) -> tuple[object, str] | None:
    """autoshape の形を (比べる値, 人に見せる名前) に。読めなければ None。"""
    global _KIND_NAMES
    try:
        enum = shape.auto_shape_type
    except Exception:
        return None
    if _KIND_NAMES is None:
        from .ops import SHAPE_KINDS   # 遅延 import（python-pptx を引く）

        names: dict = {}
        for name, member in SHAPE_KINDS.items():
            names.setdefault(member, name)
        _KIND_NAMES = names
    return enum, _KIND_NAMES.get(enum, str(enum))


def style_kind(name: str):
    """スタイル定義の `shapes` の値（add_shape の kind）→ 比べる値。使えない名前は None。"""
    from .ops import SHAPE_KINDS

    return SHAPE_KINDS.get(str(name).strip().lower())


class _Occ:
    __slots__ = ("sid", "no", "shape", "label", "fill", "kind", "kind_name")

    def __init__(self, sid, no, shape, label, fill, kind, kind_name):
        self.sid, self.no, self.shape, self.label, self.fill, self.kind, self.kind_name = sid, no, shape, label, fill, kind, kind_name


def _scan(shapes, sid: int, no: int, out: list) -> None:
    for shape in shapes:
        try:
            k = model.shape_kind(shape)
            if k == "group":
                _scan(shape.shapes, sid, no, out)
                continue
            if k != "autoshape" or not shape.has_text_frame:
                continue
            label = " ".join(shape.text_frame.text.split())
            if not label or len(label) > MAX_LABEL_CHARS:
                continue
            kn = kind_name(shape)
            out.append(_Occ(sid, no, shape.shape_id, label, fill_key(shape._element.find(qn("p:spPr"))),
                            kn[0] if kn else None, kn[1] if kn else None))
        except Exception as exc:     # 1 つの図形が読めなくても点検全体を止めない（その図形は点検しない）
            logger.warning("スタイルの点検: 図形 %s を読めません（その図形は点検しません）: %s: %s", getattr(shape, "shape_id", "?"), type(exc).__name__, exc)


def _finding(slide_no: int, sid: int, shapes: list[int], label: str, aspect: str, actual: str, expected: str, basis: str, ref_where: str) -> dict:
    noun = "塗り" if aspect == "fill" else "形"
    src = "スタイル定義" if basis == "style" else ref_where
    msg = (f"{slide_no} 枚目の図形 {', '.join(str(i) for i in shapes)}「{label}」の{noun}が{src}と違います"
           f"（今は {actual}。基準は {expected}）。同じ対象を指す要素は全枚で同じ{'色' if aspect == 'fill' else '形'}にしてください")
    return {"code": CODE, "slide": sid, "slide_no": slide_no, "shape": shapes[0], "shapes": list(shapes), "message": msg,
            "label": label, "aspect": aspect, "expected": expected, "actual": actual, "basis": basis}


def _compare(label: str, occs: list, aspect: str, ref, ref_text: str, basis: str, ref_where: str, text_of) -> list[dict]:
    """ラベルの全出現を `ref` と比べ、基準と違う枚ごとに指摘 1 件。`ref` の値を持つ出現が 1 つでもある枚は合格。"""
    by_slide: dict[int, list] = {}
    for o in occs:
        v = getattr(o, aspect)
        if v is not None:
            by_slide.setdefault(o.sid, []).append(o)
    out = []
    for sid, os_ in by_slide.items():
        if any(getattr(o, aspect) == ref for o in os_):
            continue
        bad = os_
        out.append(_finding(bad[0].no, sid, [o.shape for o in bad], label, aspect, text_of(bad[0]), ref_text, basis, ref_where))
    return out


def check_deck(prs, style: dict | None = None, slide_ids=None) -> list[dict]:
    """デッキ全体を点検し、`slide_ids`（省略で全スライド）への指摘を返す。点検できないときは空（ログ。呼び出し側を止めない）。"""
    want = None if slide_ids is None else {int(s) for s in slide_ids}
    occs: list[_Occ] = []
    for no, slide in enumerate(prs.slides, start=1):
        try:
            _scan(slide.shapes, slide.slide_id, no, occs)
        except Exception as exc:
            logger.warning("スタイルの点検: スライド %s（%d 枚目）を読めません（点検しません）: %s: %s", slide.slide_id, no, type(exc).__name__, exc)
    by_label: dict[str, list] = {}
    for o in occs:
        by_label.setdefault(o.label, []).append(o)
    colors = (style or {}).get("colors") or {}
    shapes_tbl = (style or {}).get("shapes") or {}
    found: list[dict] = []
    for label, group in by_label.items():
        if want is not None and not any(o.sid in want for o in group):
            continue
        # --- 塗り ---
        want_color = color_key(colors.get(label)) if label in colors else None
        if want_color is not None:
            found += _compare(label, group, "fill", want_color, describe_color(want_color), "style", "", lambda o: describe_fill(o.fill))
        else:
            ref = _majority(group, "fill")
            if ref is not None:
                found += _compare(label, group, "fill", ref[0], describe_fill(ref[0]), "deck", ref[1], lambda o: describe_fill(o.fill))
        # --- 形 ---
        want_kind = style_kind(shapes_tbl[label]) if label in shapes_tbl else None
        if want_kind is not None:
            found += _compare(label, group, "kind", want_kind, str(shapes_tbl[label]).strip().lower(), "style", "", lambda o: o.kind_name)
        else:
            ref = _majority(group, "kind")
            if ref is not None:
                name = next(o.kind_name for o in group if o.kind == ref[0])
                found += _compare(label, group, "kind", ref[0], name, "deck", ref[1], lambda o: o.kind_name)
    found = [f for f in found if want is None or f["slide"] in want]
    found.sort(key=lambda f: (f["slide_no"], f["label"], f["aspect"]))
    kept, per = [], Counter()
    for f in found:
        per[f["slide"]] += 1
        if per[f["slide"]] <= MAX_PER_SLIDE:
            kept.append(f)
    if len(kept) != len(found):
        logger.info("スタイルの点検: 件数が多いので 1 枚あたり %d 件までに絞りました（%d → %d）", MAX_PER_SLIDE, len(found), len(kept))
    if kept:
        logger.info("スタイルの点検: %d 件（%s）", len(kept), sorted({f["label"] for f in kept}))
    return kept


def _majority(group: list, aspect: str):
    """2 枚以上に出るラベルの側面の基準 = 枚数で多数派の値（同数なら一番前の枚の値）。(値, 「N 枚目」の説明) か、比べる必要が無ければ None。"""
    first_slide: dict = {}
    slides_of: dict = {}
    for o in group:
        v = getattr(o, aspect)
        if v is None:
            continue
        slides_of.setdefault(v, set()).add(o.sid)
        first_slide.setdefault(v, o.no)
    if len(slides_of) < 2:
        return None
    best = max(slides_of, key=lambda v: (len(slides_of[v]), -first_slide[v]))
    return best, f"{first_slide[best]} 枚目" + ("など" if len(slides_of[best]) > 1 else "")
