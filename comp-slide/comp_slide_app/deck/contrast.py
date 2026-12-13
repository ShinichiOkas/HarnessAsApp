"""文字と背景のコントラスト（B20）。LLM に明るさを計算させず、状態 JSON に**計算済みの推奨**を載せ、下回る色の組を警告する。

- `text_on(theme_colors)` — 状態 JSON の `masters[].text_on`。各テーマ色の塗りの上に載せる文字色の推奨（`background1` か `text1`）
- `check_op(ctx, op, index)` — 操作を 1 つ当てた直後に呼ぶ。**今回の操作が書いた**文字色と、その図形の塗り（無ければスライドの背景）の
  コントラスト比が `MIN_RATIO`（4.5）未満なら `ctx.warnings` に `{code: "low_contrast", ...}` を足す（**拒否はしない**）

対象は `add_shape`・`add_textbox`・`set_text`・`add_paragraph`・`format_text`。文字色を書いていない操作・既存の図形の色を触らない操作は
何も言わない（テンプレや人間の図形の既定色は対象外）。ただし `add_shape` は実装が色を書かなかった文字に既定色
（塗りなし＝text1・塗りあり＝塗りの色との比が高いほう＝`default_text_color`。V-5・B21）を明示するので、それも「書いた色」として数える。
背景が決められないとき（グラデーション・画像の背景・塗りが図形スタイルの既定のままの既存図形）は判定せず、ログに残す。
"""
from __future__ import annotations

import logging

from pptx.oxml.ns import qn

from . import fmt


logger = logging.getLogger("comp_slide_app.deck.contrast")

MIN_RATIO = 4.5                # WCAG の通常サイズの文字の基準
ACTIONS = ("add_shape", "add_textbox", "set_text", "add_paragraph", "format_text")
_SKIP_NAMES = ("hyperlink", "followed_hyperlink")


# ---------------------------------------------------------------------------
# 明るさ・比（WCAG 2.x の相対輝度）
# ---------------------------------------------------------------------------

def _channel(c8: int) -> float:
    c = c8 / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(rgb: str) -> float:
    """`#RRGGBB` の相対輝度（0〜1）。"""
    r, g, b = (int(rgb[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_ratio(a: str, b: str) -> float:
    """2 色（`#RRGGBB`）のコントラスト比（1〜21）。"""
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def better_text_color(fill_rgb: str, theme_colors: dict) -> str | None:
    """塗り `fill_rgb` の上でコントラストが高いほうの文字色（`background1` か `text1`）。どちらも読めなければ None。"""
    bg, tx = theme_colors.get("background1"), theme_colors.get("text1")
    if not (bg and tx):
        return None
    return "background1" if contrast_ratio(fill_rgb, bg) >= contrast_ratio(fill_rgb, tx) else "text1"


def _fill_rgb(slide, fill) -> str | None:
    """Fill（単色・グラデーション）の見た目の色 `#RRGGBB`。単色は透明度をスライドの背景に重ねた色（背景が不明なら重ねない）、
    グラデーションは各端の色の平均（⚠ AI 判断: 位置の重みは見ない）。決められなければ None。"""
    if not isinstance(fill, dict):
        return None
    if "color" in fill:
        rgb = _bg_color(slide, fill["color"])
        if fill.get("transparency"):
            under = slide_background(slide)
            if under is not None:
                rgb = _blend(rgb, under, fill["transparency"])
        return rgb
    stops = (fill.get("gradient") or {}).get("stops") or []
    rgbs = [_bg_color(slide, s["color"]) for s in stops if isinstance(s, dict) and "color" in s]
    if not rgbs:
        return None
    return "#%02X%02X%02X" % tuple(round(sum(int(c[i:i + 2], 16) for c in rgbs) / len(rgbs)) for i in (1, 3, 5))


def default_text_color(slide, fill) -> str:
    """B21: 塗り `fill` の上に既定として明示する文字色（`background1`／`text1`）。塗りなしは `text1`、塗りありは塗りの色との比が高いほう
    （テーマ色なら状態 JSON の `masters[].text_on` と同じ値）。色を決められなければ従来の `background1`（WARNING ログ）。"""
    if fill == "none":
        return "text1"
    try:
        from .model import master_theme_colors

        rgb = _fill_rgb(slide, fill)
        pick = better_text_color(rgb, master_theme_colors(slide.slide_layout.slide_master)) if rgb else None
    except Exception as exc:   # 既定色の計算で操作を落とさない
        logger.warning("既定の文字色: 塗り %r の推奨色を計算できません（%s: %s）。background1 にします", fill, type(exc).__name__, exc)
        return "background1"
    if pick is None:
        logger.warning("既定の文字色: 塗り %r の推奨色を決められません。background1 にします", fill)
        return "background1"
    return pick


def text_on(theme_colors: dict) -> dict[str, str]:
    """各テーマ色の塗りの上に載せる文字色の推奨 `{テーマ色名: "background1"|"text1"}`（状態 JSON の `masters[].text_on`）。

    `background1`・`text1` が読めなければ空（ログ）。ハイパーリンク色は塗りに使わないので入れない。
    """
    out: dict[str, str] = {}
    for name, rgb in theme_colors.items():
        if name in _SKIP_NAMES:
            continue
        try:
            pick = better_text_color(rgb, theme_colors)
        except (ValueError, TypeError) as exc:
            logger.warning("文字色の推奨: テーマ色 %s=%r を読めません: %s", name, rgb, exc)
            continue
        if pick is None:
            logger.warning("文字色の推奨: background1／text1 が読めないので載せません（テーマ色: %s）", sorted(theme_colors))
            return {}
        out[name] = pick
    return out


# ---------------------------------------------------------------------------
# 操作が書いた文字色
# ---------------------------------------------------------------------------

def _text_of(d) -> str:
    if isinstance(d, dict):
        if isinstance(d.get("text"), str):
            return d["text"]
        return "".join(r.get("text", "") for r in d.get("runs") or [] if isinstance(r, dict) and isinstance(r.get("text"), str))
    return ""


def _is_color(v) -> bool:
    return isinstance(v, (str, dict))


def written_colors(op: dict, default_color=None) -> list:
    """操作が書いた文字色（Color の列）。空の文字・色を書かない文字は含めない（`add_shape` だけ既定色を含める）。
    `default_color` は `add_shape` が足す既定色（`default_text_color` の値。省略時は塗りなし=text1・塗りあり=background1）。"""
    action = op.get("action")
    default = None
    if action == "add_shape":
        default = default_color or ("text1" if op.get("fill", {"color": "accent1"}) == "none" else "background1")
    out: list = []

    def pick(*levels):
        for d in levels:
            if isinstance(d, dict) and _is_color(d.get("color")):
                return d["color"]
        return default

    def para(p, *outer) -> None:
        if not isinstance(p, dict):
            return
        runs = p.get("runs")
        if isinstance(runs, list) and runs:
            for r in runs:
                if isinstance(r, dict) and _text_of(r).strip():
                    c = pick(r, p, *outer)
                    if c is not None:
                        out.append(c)
        elif _text_of(p).strip():
            c = pick(p, *outer)
            if c is not None:
                out.append(c)

    if isinstance(op.get("paragraphs"), list) and action != "format_text":
        for p in op["paragraphs"]:
            para(p)
    elif action == "add_paragraph":
        para(op)
    elif action == "format_text":
        if _is_color(op.get("color")):
            out.append(op["color"])
    return out


# ---------------------------------------------------------------------------
# 背景（図形の塗り → 無ければスライドの背景）
# ---------------------------------------------------------------------------

def _bg_color(slide, color) -> str | None:
    from .visual_ops import resolve_rgb

    return resolve_rgb(slide, color)


def slide_background(slide) -> str | None:
    """スライドの背景色（`#RRGGBB`）。スライド → レイアウト → マスターの順で最初に決まっている単色。決められなければ None。"""
    for owner in (slide, slide.slide_layout, slide.slide_layout.slide_master):
        bg = owner._element.find(qn("p:cSld") + "/" + qn("p:bg"))
        if bg is None:
            continue
        pr = bg.find(qn("p:bgPr"))
        if pr is not None:
            f = fmt.read_fill(pr)
            if isinstance(f, dict) and "color" in f:
                return _bg_color(slide, f["color"])
            return None          # 塗りなし・グラデーション・画像
        ref = bg.find(qn("p:bgRef"))
        if ref is not None and ref.get("idx") == "1001":
            rc = fmt.read_color(ref)
            return _bg_color(slide, rc[0]) if rc is not None else None
        return None
    return None


def _blend(fg: str, bg: str, transparency) -> str:
    """透明度 `transparency`（0〜100）の `fg` を `bg` の上に重ねた色。"""
    a = 1 - float(transparency) / 100
    out = []
    for i in (1, 3, 5):
        f, b = int(fg[i:i + 2], 16), int(bg[i:i + 2], 16)
        out.append(round(f * a + b * (1 - a)))
    return "#%02X%02X%02X" % tuple(out)


def background_of(slide, shape) -> tuple[str | None, str]:
    """(背景の色, 呼び名)。図形に明示の単色の塗りがあればそれ（透明度はスライドの背景に重ねる）、なければスライドの背景。決められなければ (None, 理由)。"""
    from .model import shape_kind

    sp_pr = shape._element.find(qn("p:spPr"))
    fill = fmt.read_fill(sp_pr) if sp_pr is not None else None
    if isinstance(fill, dict) and "color" in fill:
        rgb = _bg_color(slide, fill["color"])
        if fill.get("transparency"):
            under = slide_background(slide)
            if under is None:
                return None, "透明度のある塗りでスライドの背景を決められない"
            rgb = _blend(rgb, under, fill["transparency"])
        return rgb, "塗り"
    if isinstance(fill, dict):
        return None, "グラデーションの塗り"
    if fill is None and shape_kind(shape) == "autoshape" and shape._element.find(qn("p:style")) is not None:
        return None, "図形スタイルの既定の塗り"
    rgb = slide_background(slide)
    return (rgb, "スライドの背景") if rgb is not None else (None, "スライドの背景が単色でない")


# ---------------------------------------------------------------------------
# 警告
# ---------------------------------------------------------------------------

def _target(ctx, op: dict):
    """(slide, shape)。作る操作は最後に足された図形、既存の図形への操作は宛先。文字を持たない種類は None。"""
    from .model import shape_kind

    slide = ctx.find_slide(op["slide"])
    if op["action"] in ("add_shape", "add_textbox"):
        shape = list(slide.shapes)[-1]
    else:
        shape = ctx.find_shape(slide, op, children=True)
    if shape_kind(shape) not in ("placeholder", "textbox", "autoshape"):
        return slide, None
    return slide, shape


def _show(color) -> str:
    if isinstance(color, dict):
        b = color.get("brightness")
        return f"{color.get('theme')}（明るさ {b:+g}）" if b else str(color.get("theme"))
    return str(color)


def check_op(ctx, op: dict, index: int) -> None:
    """操作を当てた**直後**に呼ぶ。書いた文字色が塗り（無ければスライドの背景）と読めない組なら `ctx.warnings` に `low_contrast`（拒否しない）。

    1 つの操作につき警告は 1 件（最も比の低い組）。
    """
    if op.get("action") not in ACTIONS:
        return
    default = None
    if op.get("action") == "add_shape":
        try:
            default = default_text_color(ctx.find_slide(op["slide"]), op.get("fill", {"color": "accent1"}))
        except Exception:   # 警告のための判定で操作を落とさない
            logger.exception("文字色のコントラストの判定に失敗しました（警告を出さず続けます）action=%s", op.get("action"))
            return
    colors = written_colors(op, default)
    if not colors:
        return
    try:
        slide, shape = _target(ctx, op)
        if shape is None:
            return
        bg_rgb, bg_name = background_of(slide, shape)
        if bg_rgb is None:
            logger.info("文字色の判定: 背景を決められないので見ません（%s）action=%s", bg_name, op.get("action"))
            return
        worst = None
        for c in colors:
            ratio = contrast_ratio(_bg_color(slide, c), bg_rgb)
            if worst is None or ratio < worst[0]:
                worst = (ratio, c)
        ratio, color = worst
        if ratio >= MIN_RATIO:
            return
        from .model import master_theme_colors

        suggest = better_text_color(bg_rgb, master_theme_colors(slide.slide_layout.slide_master))
    except Exception:   # 警告のための判定で操作を落とさない
        logger.exception("文字色のコントラストの判定に失敗しました（警告を出さず続けます）action=%s", op.get("action"))
        return
    hint = f"。{suggest} を使ってください（状態 JSON の masters[].text_on）" if suggest else ""
    msg = (
        f"{index + 1} 番目の操作（{op.get('action')}）が書いた文字色 {_show(color)} は、{bg_name}の色 {bg_rgb} との比が {ratio:.2f} で、"
        f"読める下限 {MIN_RATIO:g} を下回っています{hint}"
    )
    logger.info("low_contrast: %s", msg)
    ctx.warnings.append({
        "code": "low_contrast", "message": msg, "action": op.get("action"), "op_index": index, "slide": op.get("slide"),
        "ratio": round(ratio, 2), "min_ratio": MIN_RATIO, "text_color": color, "background": bg_rgb, "background_of": bg_name,
        "suggest": suggest,
    })
