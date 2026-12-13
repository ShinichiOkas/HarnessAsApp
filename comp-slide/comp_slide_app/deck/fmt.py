"""書式の値の検証と XML への書き込み・読み戻し（仕様 §20.4.1〜§20.4.3・§20.5 V-5・V-8・V-9）。

- **値の形（Color／Fill／Line／ParaFmt／RunFmt／Link／text_frame）を検べる関数**は、理由（日本語 1 文）か None を返す。
  ops.py の形の検証（全操作をまとめて検べる段）から呼ばれる。ここは Presentation を知らない。
- **XML へ書く関数**は、操作のキーの順に関係なく**スキーマの順**で子要素を組み立てる（V-5。探針 P4: 順序を誤ると
  ダイアログも出ずに指定が無視される）。`set_child` が唯一の挿入口で、`a:ln`・`a:pPr`・`a:rPr`・`a:tcPr`・`p:spPr`・
  `a:bodyPr` の順序表を持つ。
- **読み戻す関数**は、明示されている書式だけを操作と同じ形で返す（状態 JSON の `style`／`text_frame`／段落の書式。§20.4.9）。
"""
from __future__ import annotations

import math
import re
from typing import Any

from lxml import etree
from pptx.oxml.ns import qn

EMU_PER_PT = 12700

# ---------------------------------------------------------------------------
# 子要素の順序表（スキーマの順。同じ順位の要素は互いに置き換わる＝選択群）
# ---------------------------------------------------------------------------

def _ranks(*groups) -> dict[str, int]:
    out: dict[str, int] = {}
    for rank, group in enumerate(groups):
        for name in group:
            out[qn(name)] = rank
    return out


_FILLS = ("a:noFill", "a:solidFill", "a:gradFill", "a:blipFill", "a:pattFill", "a:grpFill")
SPPR_ORDER = _ranks(("a:xfrm",), ("a:custGeom", "a:prstGeom"), _FILLS, ("a:ln",), ("a:effectLst", "a:effectDag"),
                    ("a:scene3d",), ("a:sp3d",), ("a:extLst",))
LN_ORDER = _ranks(("a:noFill", "a:solidFill", "a:gradFill", "a:pattFill"), ("a:prstDash", "a:custDash"),
                  ("a:round", "a:bevel", "a:miter"), ("a:headEnd",), ("a:tailEnd",), ("a:extLst",))
RPR_ORDER = _ranks(("a:ln",), _FILLS, ("a:effectLst", "a:effectDag"), ("a:highlight",), ("a:uLnTx", "a:uLn"),
                   ("a:uFillTx", "a:uFill"), ("a:latin",), ("a:ea",), ("a:cs",), ("a:sym",), ("a:hlinkClick",),
                   ("a:hlinkMouseOver",), ("a:rtl",), ("a:extLst",))
PPR_ORDER = _ranks(("a:lnSpc",), ("a:spcBef",), ("a:spcAft",), ("a:buClrTx", "a:buClr"),
                   ("a:buSzTx", "a:buSzPct", "a:buSzPts"), ("a:buFontTx", "a:buFont"),
                   ("a:buNone", "a:buAutoNum", "a:buChar", "a:buBlip"), ("a:tabLst",), ("a:defRPr",), ("a:extLst",))
TCPR_ORDER = _ranks(("a:lnL",), ("a:lnR",), ("a:lnT",), ("a:lnB",), ("a:lnTlToBr",), ("a:lnBlToTr",), ("a:cell3D",),
                    _FILLS, ("a:headers",), ("a:extLst",))
BODYPR_ORDER = _ranks(("a:prstTxWarp",), ("a:noAutofit", "a:normAutofit", "a:spAutoFit"), ("a:scene3d",),
                      ("a:sp3d",), ("a:flatTx",), ("a:extLst",))
CNVPR_ORDER = _ranks(("a:hlinkClick",), ("a:hlinkHover",), ("a:extLst",))


def set_child(parent, child, order: dict[str, int]):
    """`child` を `parent` の**スキーマの順**の位置へ入れる。同じ順位（選択群）の既存要素は取り除く。"""
    rank = order[child.tag]
    for e in list(parent):
        if order.get(e.tag) == rank:
            parent.remove(e)
    for e in parent:
        r = order.get(e.tag)
        if r is not None and r > rank:
            e.addprevious(child)
            return child
    parent.append(child)
    return child


def remove_children(parent, tags: tuple[str, ...]) -> None:
    for t in tags:
        for e in parent.findall(qn(t)):
            parent.remove(e)


# ---------------------------------------------------------------------------
# 基本の値
# ---------------------------------------------------------------------------

def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


THEME_COLORS = {
    "accent1": "accent1", "accent2": "accent2", "accent3": "accent3", "accent4": "accent4",
    "accent5": "accent5", "accent6": "accent6", "text1": "tx1", "text2": "tx2",
    "background1": "bg1", "background2": "bg2", "hyperlink": "hlink", "followed_hyperlink": "folHlink",
}
_SCHEME_TO_NAME = {v: k for k, v in THEME_COLORS.items()}
_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
COLOR_FORMS = (
    "色は \"#RRGGBB\"（# 付き 6 桁）か、テーマ色名（" + "・".join(THEME_COLORS) + "）か、"
    "{\"theme\": テーマ色名, \"brightness\": -100〜100} です"
)


def check_color(v: Any, name: str = "color") -> str | None:
    if isinstance(v, str):
        if _HEX_RE.match(v) or v in THEME_COLORS:
            return None
        return f"{name} {v!r} は使えません。{COLOR_FORMS}"
    if isinstance(v, dict):
        extra = set(v) - {"theme", "brightness"}
        if extra or "theme" not in v:
            return f"{name} のオブジェクトは {{\"theme\": テーマ色名, \"brightness\"?: -100〜100}} です。{COLOR_FORMS}"
        if v["theme"] not in THEME_COLORS:
            return f"{name}.theme {v['theme']!r} は未知のテーマ色名です。{COLOR_FORMS}"
        if "brightness" in v and not (is_num(v["brightness"]) and -100 <= v["brightness"] <= 100):
            return f"{name}.brightness は -100〜100 の数です。{COLOR_FORMS}"
        return None
    return f"{name} の形が不正です。{COLOR_FORMS}"


def check_transparency(v: Any, name: str = "transparency") -> str | None:
    if is_num(v) and 0 <= v <= 100:
        return None
    return f"{name} は 0（不透明）〜100（完全に透明）の数です"


def build_color(color: Any, transparency: Any = None):
    """`a:srgbClr`／`a:schemeClr`（明るさ・透明度つき）。透明度は 0=不透明（XML の alpha は逆向き＝V-9）。"""
    brightness = 0
    if isinstance(color, dict):
        brightness = color.get("brightness", 0) or 0
        color = color["theme"]
    if color in THEME_COLORS:
        el = etree.Element(qn("a:schemeClr"))
        el.set("val", THEME_COLORS[color])
        if brightness > 0:
            _sub(el, "a:lumMod", round((1 - brightness / 100) * 100000))
            _sub(el, "a:lumOff", round(brightness / 100 * 100000))
        elif brightness < 0:
            _sub(el, "a:lumMod", round((1 + brightness / 100) * 100000))
    else:
        el = etree.Element(qn("a:srgbClr"))
        el.set("val", color[1:].upper())
    if transparency:
        _sub(el, "a:alpha", round((100 - transparency) * 1000))
    return el


def _sub(parent, tag: str, val: Any):
    e = etree.SubElement(parent, qn(tag))
    e.set("val", str(val))
    return e


def _pct(n: float) -> int | float:
    return int(n) if float(n).is_integer() else round(n, 2)


def read_color(el) -> tuple[Any, Any] | None:
    """色を持つ要素（`a:solidFill` 等）の子から (Color, transparency|None)。読めなければ None。"""
    for child in el:
        tag = etree.QName(child).localname
        color: Any = None
        if tag == "srgbClr":
            color = "#" + (child.get("val") or "").upper()
        elif tag == "schemeClr":
            name = _SCHEME_TO_NAME.get(child.get("val", ""))
            if name is None:
                return None
            lum_mod = child.find(qn("a:lumMod"))
            lum_off = child.find(qn("a:lumOff"))
            bright = 0.0
            if lum_off is not None:
                bright = int(lum_off.get("val", "0")) / 1000
            elif lum_mod is not None:
                bright = int(lum_mod.get("val", "100000")) / 1000 - 100
            color = {"theme": name, "brightness": _pct(round(bright, 1))} if bright else name
        elif tag == "sysClr":
            last = child.get("lastClr")
            if not last:
                return None
            color = "#" + last.upper()
        else:
            continue
        alpha = child.find(qn("a:alpha"))
        transparency = None
        if alpha is not None:
            t = 100 - int(alpha.get("val", "100000")) / 1000
            transparency = _pct(round(t, 1)) if t else None
        return color, transparency
    return None


# ---------------------------------------------------------------------------
# 塗り・線
# ---------------------------------------------------------------------------

FILL_FORMS = "fill は \"none\"・{\"color\": Color, \"transparency\"?}・{\"gradient\": {\"angle\"?, \"stops\": [{\"pos\", \"color\"}, …]}} のどれかです"


def check_fill(v: Any, *, allow_gradient: bool = True, name: str = "fill") -> str | None:
    if v == "none":
        return None
    if not isinstance(v, dict):
        return f"{name} の形が不正です。{FILL_FORMS}"
    has_color, has_grad = "color" in v, "gradient" in v
    if has_color and has_grad:
        return f"{name} は color と gradient を同時に指定できません。{FILL_FORMS}"
    if not (has_color or has_grad):
        return f"{name} に color か gradient がありません。{FILL_FORMS}"
    if has_color:
        extra = set(v) - {"color", "transparency"}
        if extra:
            return f"{name} に未対応のキー {sorted(extra)} があります。{FILL_FORMS}"
        msg = check_color(v["color"], f"{name}.color")
        if msg:
            return msg
        if "transparency" in v:
            return check_transparency(v["transparency"], f"{name}.transparency")
        return None
    if not allow_gradient:
        return "セルの塗りは単色か none です（グラデーションは使えません）"
    extra = set(v) - {"gradient"}
    if extra:
        return f"{name} に未対応のキー {sorted(extra)} があります。{FILL_FORMS}"
    g = v["gradient"]
    if not isinstance(g, dict) or set(g) - {"angle", "stops"} or "stops" not in g:
        return f"{name}.gradient は {{\"angle\"?: 0〜360 未満, \"stops\": [{{\"pos\": 0〜100, \"color\": Color}}, …]}} です"
    if "angle" in g and not (is_num(g["angle"]) and 0 <= g["angle"] < 360):
        return f"{name}.gradient.angle は 0 以上 360 未満の数（時計回り。0=左→右・90=上→下）です"
    stops = g["stops"]
    if not isinstance(stops, list) or not (2 <= len(stops) <= 10):
        return f"{name}.gradient.stops は 2〜10 個の配列です"
    last = -1.0
    for i, s in enumerate(stops):
        if not isinstance(s, dict) or set(s) - {"pos", "color", "transparency"} or "pos" not in s or "color" not in s:
            return f"{name}.gradient.stops[{i}] は {{\"pos\": 0〜100, \"color\": Color, \"transparency\"?}} です"
        if not (is_num(s["pos"]) and 0 <= s["pos"] <= 100):
            return f"{name}.gradient.stops[{i}].pos は 0〜100 の数です"
        if s["pos"] < last:
            return f"{name}.gradient.stops の pos は昇順（同じ値は可）にしてください"
        last = s["pos"]
        msg = check_color(s["color"], f"{name}.gradient.stops[{i}].color")
        if msg:
            return msg
        if "transparency" in s:
            msg = check_transparency(s["transparency"], f"{name}.gradient.stops[{i}].transparency")
            if msg:
                return msg
    return None


def build_fill(fill: Any):
    """Fill → `a:noFill`／`a:solidFill`／`a:gradFill`。グラデーションの角度は時計回り・0=左→右（V-8。`a:lin@ang` の向きと同じ）。"""
    if fill == "none":
        return etree.Element(qn("a:noFill"))
    if "color" in fill:
        sf = etree.Element(qn("a:solidFill"))
        sf.append(build_color(fill["color"], fill.get("transparency")))
        return sf
    g = fill["gradient"]
    gf = etree.Element(qn("a:gradFill"))
    gf.set("rotWithShape", "1")
    lst = etree.SubElement(gf, qn("a:gsLst"))
    for s in g["stops"]:
        gs = etree.SubElement(lst, qn("a:gs"))
        gs.set("pos", str(round(s["pos"] * 1000)))
        gs.append(build_color(s["color"], s.get("transparency")))
    lin = etree.SubElement(gf, qn("a:lin"))
    lin.set("ang", str(round((g.get("angle", 0) % 360) * 60000)))
    lin.set("scaled", "0")
    return gf


def read_fill(parent) -> Any:
    """`parent`（`p:spPr`／`a:tcPr`）の明示された塗りを Fill の形で。無ければ None。"""
    if parent.find(qn("a:noFill")) is not None:
        return "none"
    sf = parent.find(qn("a:solidFill"))
    if sf is not None:
        rc = read_color(sf)
        if rc is None:
            return None
        d: dict = {"color": rc[0]}
        if rc[1]:
            d["transparency"] = rc[1]
        return d
    gf = parent.find(qn("a:gradFill"))
    if gf is not None:
        stops = []
        for gs in gf.findall(qn("a:gsLst") + "/" + qn("a:gs")):
            rc = read_color(gs)
            if rc is None:
                return None
            s: dict = {"pos": _pct(int(gs.get("pos", "0")) / 1000), "color": rc[0]}
            if rc[1]:
                s["transparency"] = rc[1]
            stops.append(s)
        lin = gf.find(qn("a:lin"))
        angle = (int(lin.get("ang", "0")) / 60000) % 360 if lin is not None else 0
        return {"gradient": {"angle": _pct(round(angle, 1)), "stops": stops}}
    return None


DASHES = {
    "solid": "solid", "dash": "dash", "dash_dot": "dashDot", "dash_dot_dot": "lgDashDotDot",
    "long_dash": "lgDash", "long_dash_dot": "lgDashDot", "round_dot": "sysDot", "square_dot": "sysDash",
}
_DASH_TO_NAME = {v: k for k, v in DASHES.items()}
ARROWS = {"none": "none", "triangle": "triangle", "stealth": "stealth", "diamond": "diamond", "oval": "oval", "open": "arrow"}
_ARROW_TO_NAME = {v: k for k, v in ARROWS.items()}
ARROW_SIZES = {"small": "sm", "medium": "med", "large": "lg"}
_SIZE_TO_NAME = {v: k for k, v in ARROW_SIZES.items()}
LINE_FORMS = "line は \"none\"・{\"color\"?, \"width\"?: 0.25〜20, \"dash\"?, \"transparency\"?} のどれかです"


def check_line(v: Any, *, allow_arrow: bool = False, name: str = "line") -> str | None:
    if v == "none":
        return None
    if not isinstance(v, dict) or not v:
        return f"{name} の形が不正です（空のオブジェクトは使えません）。{LINE_FORMS}"
    arrow_keys = {"begin_arrow", "end_arrow", "arrow_size"}
    allowed = {"color", "width", "dash", "transparency"} | (arrow_keys if allow_arrow else set())
    extra = set(v) - allowed
    if extra:
        if not allow_arrow and extra <= arrow_keys:
            return "矢印はコネクタだけに付けられます"
        return f"{name} に未対応のキー {sorted(extra)} があります。{LINE_FORMS}"
    if "color" in v:
        msg = check_color(v["color"], f"{name}.color")
        if msg:
            return msg
    if "width" in v and not (is_num(v["width"]) and 0.25 <= v["width"] <= 20):
        return f"{name}.width は 0.25〜20（pt）の数です"
    if "dash" in v and v["dash"] not in DASHES:
        return f"{name}.dash {v['dash']!r} は未知です（使えるもの: {', '.join(DASHES)}）"
    if "transparency" in v:
        msg = check_transparency(v["transparency"], f"{name}.transparency")
        if msg:
            return msg
    for k in ("begin_arrow", "end_arrow"):
        if k in v and v[k] not in ARROWS:
            return f"{name}.{k} {v[k]!r} は未知です（使えるもの: {', '.join(ARROWS)}）"
    if "arrow_size" in v and v["arrow_size"] not in ARROW_SIZES:
        return f"{name}.arrow_size {v['arrow_size']!r} は未知です（使えるもの: {', '.join(ARROW_SIZES)}）"
    return None


def apply_line(parent, line: Any, order: dict[str, int], *, tag: str = "a:ln", default_width: float | None = None,
               default_color: Any = "text1"):
    """`parent` の `tag`（`a:ln`／`a:lnL` 等）へ Line を当てる。**既存の線に重ねる**（書いたキーだけ置き換える）。

    `a:ln` の子は 塗り → prstDash → 結合 → headEnd → tailEnd の順で組み立てる（探針 P4）。
    色の指定が無く、既存に単色の線も無いときは `default_color`（⚠ AI 判断: 線が見えないままになる事故を避ける）。
    """
    if line == "none":
        ln = etree.Element(qn(tag))
        ln.append(etree.Element(qn("a:noFill")))
        set_child(parent, ln, order)
        return ln
    ln = parent.find(qn(tag))
    if ln is None:
        ln = etree.Element(qn(tag))
        set_child(parent, ln, order)
        if "width" not in line and default_width is not None:
            ln.set("w", str(round(default_width * EMU_PER_PT)))
    if "width" in line:
        ln.set("w", str(round(line["width"] * EMU_PER_PT)))
    if "color" in line:
        sf = etree.Element(qn("a:solidFill"))
        sf.append(build_color(line["color"], line.get("transparency")))
        set_child(ln, sf, LN_ORDER)
    else:
        sf = ln.find(qn("a:solidFill"))
        if sf is None:
            sf = etree.Element(qn("a:solidFill"))
            sf.append(build_color(default_color, line.get("transparency")))
            set_child(ln, sf, LN_ORDER)
        elif "transparency" in line:
            rc = read_color(sf)
            if rc is not None:
                new = etree.Element(qn("a:solidFill"))
                new.append(build_color(rc[0], line["transparency"]))
                set_child(ln, new, LN_ORDER)
    if "dash" in line:
        set_child(ln, _val_el("a:prstDash", DASHES[line["dash"]]), LN_ORDER)
    for key, tag_end in (("begin_arrow", "a:headEnd"), ("end_arrow", "a:tailEnd")):
        if key in line:
            end = etree.Element(qn(tag_end))
            end.set("type", ARROWS[line[key]])
            size = ARROW_SIZES[line.get("arrow_size", "medium")]
            if line[key] != "none":
                end.set("w", size)
                end.set("len", size)
            set_child(ln, end, LN_ORDER)
    if "arrow_size" in line:
        size = ARROW_SIZES[line["arrow_size"]]
        for tag_end in ("a:headEnd", "a:tailEnd"):
            end = ln.find(qn(tag_end))
            if end is not None and end.get("type") not in (None, "none"):
                end.set("w", size)
                end.set("len", size)
    return ln


def _val_el(tag: str, val: Any):
    e = etree.Element(qn(tag))
    e.set("val", str(val))
    return e


def read_line(ln, *, connector: bool = False) -> Any:
    """`a:ln`／`a:lnL` 等の明示された線を Line の形で。"""
    if ln is None:
        return None
    if ln.find(qn("a:noFill")) is not None:
        return "none"
    d: dict = {}
    sf = ln.find(qn("a:solidFill"))
    if sf is not None:
        rc = read_color(sf)
        if rc is not None:
            d["color"] = rc[0]
            if rc[1]:
                d["transparency"] = rc[1]
    if ln.get("w") is not None:
        d["width"] = _pct(round(int(ln.get("w")) / EMU_PER_PT, 2))
    dash = ln.find(qn("a:prstDash"))
    if dash is not None and dash.get("val") in _DASH_TO_NAME:
        d["dash"] = _DASH_TO_NAME[dash.get("val")]
    if connector:
        for key, tag in (("begin_arrow", "a:headEnd"), ("end_arrow", "a:tailEnd")):
            end = ln.find(qn(tag))
            if end is not None and end.get("type") in _ARROW_TO_NAME and end.get("type") != "none":
                d[key] = _ARROW_TO_NAME[end.get("type")]
                if end.get("w") in _SIZE_TO_NAME and end.get("w") != "med":
                    d["arrow_size"] = _SIZE_TO_NAME[end.get("w")]
    return d or None


# ---------------------------------------------------------------------------
# リンク
# ---------------------------------------------------------------------------

def check_link(v: Any, *, allow_slide: bool, name: str = "link", allow_null: bool = True) -> str | None:
    if v is None:
        return None if allow_null else f"{name} は null にできません"
    if isinstance(v, str):
        low = v.lower()
        ok = (low.startswith(("http://", "https://")) and len(v) > 8 and "://" in v and v.split("://", 1)[1].strip()) or \
             (low.startswith("mailto:") and len(v) > 7)
        if ok and not re.search(r"[\s\x00-\x1f]", v):
            return None
        return f"{name} {v!r} は使えません（http:// か https:// か mailto: で始まる文字列だけ。file: やスクリプトは不可）"
    if allow_slide and isinstance(v, dict) and set(v) == {"slide"}:
        s = v["slide"]
        if is_int(s) or (isinstance(s, str) and s.strip()):
            return None
        return f"{name}.slide は slide_id の整数か add_slide の ref です"
    if allow_slide:
        return f"{name} は http(s)／mailto: の文字列か {{\"slide\": slide_id か ref}} か null です"
    return f"{name} は http(s)／mailto: の文字列か null です（文字のリンクはスライド移動を指せません）"


# ---------------------------------------------------------------------------
# 文字の書式 RunFmt・段落の書式 ParaFmt
# ---------------------------------------------------------------------------

RUN_KEYS = frozenset({"font", "font_ea", "size", "color", "bold", "italic", "underline"})
PARA_FMT_KEYS = frozenset({"align", "line_spacing", "space_before", "space_after", "bullet"})
ALIGNS = {"left": "l", "center": "ctr", "right": "r", "justify": "just", "distributed": "dist"}
_ALIGN_TO_NAME = {v: k for k, v in ALIGNS.items()}
BULLET_STEP = 342900  # EMU。⚠ AI 判断（§20.4.2）。開発者が深い・浅いと言ったら値を変える


def check_run_fmt(d: dict, where: str) -> str | None:
    for k in ("font", "font_ea"):
        if k in d:
            if not (isinstance(d[k], str) and d[k].strip()):
                return f"{where}.{k} はフォント名（空でない文字列）です"
            if len(d[k]) > 64:
                return f"{where}.{k} は 64 字以下のフォント名です"
            if re.search(r"[\x00-\x1f]", d[k]):
                return f"{where}.{k} に制御文字を含められません"
    if "size" in d and not (is_num(d["size"]) and 1 <= d["size"] <= 400):
        return f"{where}.size は 1〜400（pt）の数です"
    if "color" in d:
        msg = check_color(d["color"], f"{where}.color")
        if msg:
            return msg
    for k in ("bold", "italic", "underline"):
        if k in d and not isinstance(d[k], bool):
            return f"{where}.{k} は true か false です"
    return None


def check_para_fmt(d: dict, where: str) -> str | None:
    if "align" in d and d["align"] not in ALIGNS:
        return f"{where}.align {d['align']!r} は未知です（使えるもの: {', '.join(ALIGNS)}）"
    if "line_spacing" in d:
        ls = d["line_spacing"]
        if isinstance(ls, dict):
            if set(ls) != {"pt"} or not (is_num(ls["pt"]) and 1 <= ls["pt"] <= 400):
                return f"{where}.line_spacing の固定は {{\"pt\": 1〜400}} です"
        elif not (is_num(ls) and 0.5 <= ls <= 5):
            return f"{where}.line_spacing は 0.5〜5 の倍率か {{\"pt\": 1〜400}} です"
    for k in ("space_before", "space_after"):
        if k in d and not (is_num(d[k]) and 0 <= d[k] <= 400):
            return f"{where}.{k} は 0〜400（pt）の数です"
    if "bullet" in d:
        b = d["bullet"]
        if isinstance(b, dict):
            if set(b) != {"char"} or not (isinstance(b["char"], str) and len(b["char"]) == 1):
                return f"{where}.bullet のオブジェクトは {{\"char\": 1 文字}} です"
        elif b not in ("none", "bullet", "number"):
            return f"{where}.bullet は \"none\"・\"bullet\"・\"number\"・{{\"char\": 1 文字}} のどれかです"
    return None


def check_para(p: Any, where: str) -> str | None:
    """段落指定 `Para`（`set_text`／`add_textbox`／`add_shape` の `paragraphs[i]`）。"""
    if not isinstance(p, dict):
        return f"{where} は {{text か runs, level?, 書式…}} の辞書です"
    allowed = {"text", "runs", "level", "link"} | RUN_KEYS | PARA_FMT_KEYS
    extra = set(p) - allowed
    if extra:
        return f"{where} に未対応のキー {sorted(extra)} があります（使えるもの: {sorted(allowed)}）"
    return check_para_body(p, where)


def check_para_body(p: dict, where: str, *, text_required: bool = True) -> str | None:
    has_text, has_runs = "text" in p, "runs" in p
    if text_required and has_text == has_runs:
        return f"{where} は text か runs のどちらか 1 つだけを指定してください"
    if has_text and not isinstance(p["text"], str):
        return f"{where}.text は文字列です"
    if has_runs:
        runs = p["runs"]
        if not isinstance(runs, list) or not runs:
            return f"{where}.runs は 1 件以上の {{text, 書式…, link?}} の配列です"
        for j, r in enumerate(runs):
            w = f"{where}.runs[{j}]"
            if not isinstance(r, dict):
                return f"{w} は {{text, 書式…, link?}} の辞書です"
            extra = set(r) - ({"text", "link"} | RUN_KEYS)
            if extra:
                return f"{w} に未対応のキー {sorted(extra)} があります（run には ParaFmt の書式は付けられません）"
            if not isinstance(r.get("text"), str):
                return f"{w}.text は文字列です"
            msg = check_run_fmt(r, w) or (check_link(r["link"], allow_slide=False, name=f"{w}.link") if "link" in r else None)
            if msg:
                return msg
    if "level" in p and not (is_int(p["level"]) and 0 <= p["level"] <= 8):
        return f"{where}.level は 0〜8 の整数です"
    if "link" in p:
        msg = check_link(p["link"], allow_slide=False, name=f"{where}.link")
        if msg:
            return msg
    return check_run_fmt(p, where) or check_para_fmt(p, where)


def split_fmt(d: dict) -> tuple[dict, dict]:
    """(RunFmt のキー, ParaFmt のキー) に分ける。"""
    return ({k: v for k, v in d.items() if k in RUN_KEYS}, {k: v for k, v in d.items() if k in PARA_FMT_KEYS})


def _rpr_of(parent):
    """`a:r`／`a:fld`／`a:br` の `a:rPr`（無ければ先頭へ作る）。"""
    rpr = parent.find(qn("a:rPr"))
    if rpr is None:
        rpr = etree.Element(qn("a:rPr"))
        parent.insert(0, rpr)
    return rpr


def apply_run_fmt(rpr, fmt: dict) -> None:
    """RunFmt を `a:rPr` へ（子要素はスキーマの順。V-5）。"""
    if "size" in fmt:
        rpr.set("sz", str(round(fmt["size"] * 100)))
    if "bold" in fmt:
        rpr.set("b", "1" if fmt["bold"] else "0")
    if "italic" in fmt:
        rpr.set("i", "1" if fmt["italic"] else "0")
    if "underline" in fmt:
        rpr.set("u", "sng" if fmt["underline"] else "none")
    if "color" in fmt:
        sf = etree.Element(qn("a:solidFill"))
        sf.append(build_color(fmt["color"]))
        set_child(rpr, sf, RPR_ORDER)
    if "font" in fmt:
        for tag in ("a:latin", "a:ea", "a:cs"):
            e = etree.Element(qn(tag))
            e.set("typeface", fmt["font"])
            set_child(rpr, e, RPR_ORDER)
    if "font_ea" in fmt:
        e = etree.Element(qn("a:ea"))
        e.set("typeface", fmt["font_ea"])
        set_child(rpr, e, RPR_ORDER)


def apply_run_link(rpr, link: Any, part) -> None:
    """文字のリンク（`a:hlinkClick`）。`None` は外す。`part` は外部リンクの関係を足す先（スライドのパーツ）。"""
    if link is None:
        for e in rpr.findall(qn("a:hlinkClick")):
            rpr.remove(e)
        return
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT

    rid = part.relate_to(link, RT.HYPERLINK, is_external=True)
    el = etree.Element(qn("a:hlinkClick"))
    el.set(qn("r:id"), rid)
    set_child(rpr, el, RPR_ORDER)


def apply_para_fmt(ppr, fmt: dict, *, level: int | None = None) -> None:
    """ParaFmt を `a:pPr` へ。箇条書きは記号と `marL`/`indent` を足す（探針 P5: テキストボックスは自分で足さないと出ない）。"""
    if "align" in fmt:
        ppr.set("algn", ALIGNS[fmt["align"]])
    if "line_spacing" in fmt:
        ls = fmt["line_spacing"]
        el = etree.Element(qn("a:lnSpc"))
        if isinstance(ls, dict):
            _sub(el, "a:spcPts", round(ls["pt"] * 100))
        else:
            _sub(el, "a:spcPct", round(ls * 100000))
        set_child(ppr, el, PPR_ORDER)
    for key, tag in (("space_before", "a:spcBef"), ("space_after", "a:spcAft")):
        if key in fmt:
            el = etree.Element(qn(tag))
            _sub(el, "a:spcPts", round(fmt[key] * 100))
            set_child(ppr, el, PPR_ORDER)
    if "bullet" in fmt:
        b = fmt["bullet"]
        lvl = level if level is not None else int(ppr.get("lvl", "0"))
        if b == "none":
            set_child(ppr, etree.Element(qn("a:buNone")), PPR_ORDER)
            remove_children(ppr, ("a:buFont",))
            ppr.set("marL", "0")
            ppr.set("indent", "0")
            return
        if b == "number":
            font = etree.Element(qn("a:buFont"))
            font.set("typeface", "+mj-lt")
            auto = etree.Element(qn("a:buAutoNum"))
            auto.set("type", "arabicPeriod")
            set_child(ppr, font, PPR_ORDER)
            set_child(ppr, auto, PPR_ORDER)
        else:
            char = "•" if b == "bullet" else b["char"]
            font = etree.Element(qn("a:buFont"))
            font.set("typeface", "Arial")
            bu = etree.Element(qn("a:buChar"))
            bu.set("char", char)
            set_child(ppr, font, PPR_ORDER)
            set_child(ppr, bu, PPR_ORDER)
        mar, ind = ppr.get("marL"), ppr.get("indent")
        # 明示の marL があれば残す（人間の字下げ）。ただし自分が書いた形（indent=-STEP・marL=STEP の倍数）は段落の level に合わせて書き直す
        ours = ind == str(-BULLET_STEP) and mar is not None and mar.isdigit() and int(mar) % BULLET_STEP == 0
        if mar is None or ours:
            ppr.set("marL", str(BULLET_STEP * (lvl + 1)))
            ppr.set("indent", str(-BULLET_STEP))


def read_run_fmt(rpr) -> dict:
    """`a:rPr` の明示された RunFmt。"""
    d: dict = {}
    if rpr is None:
        return d
    latin, ea = rpr.find(qn("a:latin")), rpr.find(qn("a:ea"))
    if latin is not None and latin.get("typeface"):
        d["font"] = latin.get("typeface")
        if ea is not None and ea.get("typeface") and ea.get("typeface") != d["font"]:
            d["font_ea"] = ea.get("typeface")
    elif ea is not None and ea.get("typeface"):
        d["font_ea"] = ea.get("typeface")
    if rpr.get("sz"):
        d["size"] = _pct(int(rpr.get("sz")) / 100)
    sf = rpr.find(qn("a:solidFill"))
    if sf is not None:
        rc = read_color(sf)
        if rc is not None:
            d["color"] = rc[0]
    for key, attr in (("bold", "b"), ("italic", "i")):
        if rpr.get(attr) is not None:
            d[key] = rpr.get(attr) in ("1", "true")
    if rpr.get("u") is not None:
        d["underline"] = rpr.get("u") != "none"
    return d


def read_para_fmt(ppr) -> dict:
    d: dict = {}
    if ppr is None:
        return d
    if ppr.get("algn") in _ALIGN_TO_NAME:
        d["align"] = _ALIGN_TO_NAME[ppr.get("algn")]
    ln = ppr.find(qn("a:lnSpc"))
    if ln is not None:
        pct, pts = ln.find(qn("a:spcPct")), ln.find(qn("a:spcPts"))
        if pct is not None:
            d["line_spacing"] = _pct(round(int(pct.get("val")) / 100000, 3))
        elif pts is not None:
            d["line_spacing"] = {"pt": _pct(int(pts.get("val")) / 100)}
    for key, tag in (("space_before", "a:spcBef"), ("space_after", "a:spcAft")):
        el = ppr.find(qn(tag))
        if el is not None and el.find(qn("a:spcPts")) is not None:
            d[key] = _pct(int(el.find(qn("a:spcPts")).get("val")) / 100)
    if ppr.find(qn("a:buNone")) is not None:
        d["bullet"] = "none"
    elif ppr.find(qn("a:buAutoNum")) is not None:
        d["bullet"] = "number"
    elif ppr.find(qn("a:buChar")) is not None:
        ch = ppr.find(qn("a:buChar")).get("char", "•")
        d["bullet"] = "bullet" if ch == "•" else {"char": ch}
    return d


# ---------------------------------------------------------------------------
# 文字枠 text_frame（`a:bodyPr`）
# ---------------------------------------------------------------------------

AUTOFITS = {"none": "a:noAutofit", "shrink": "a:normAutofit", "resize": "a:spAutoFit"}
_AUTOFIT_TO_NAME = {qn(v): k for k, v in AUTOFITS.items()}
ANCHORS = {"top": "t", "middle": "ctr", "bottom": "b"}
_ANCHOR_TO_NAME = {v: k for k, v in ANCHORS.items()}
DIRECTIONS = {"horizontal": "horz", "vertical": "eaVert", "rotate90": "vert", "rotate270": "vert270"}
_DIRECTION_TO_NAME = {v: k for k, v in DIRECTIONS.items()}
_MARGIN_ATTRS = {"left": "lIns", "top": "tIns", "right": "rIns", "bottom": "bIns"}
TEXT_FRAME_KEYS = frozenset({"autofit", "margins", "anchor", "wrap", "direction"})


def check_margins(m: Any, name: str = "margins") -> str | None:
    if not isinstance(m, dict) or not m or set(m) - set(_MARGIN_ATTRS):
        return f"{name} は {{left?, top?, right?, bottom?}}（pt 0〜144。1 つ以上）です"
    for k, v in m.items():
        if not (is_num(v) and 0 <= v <= 144):
            return f"{name}.{k} は 0〜144（pt）の数です"
    return None


def check_text_frame(d: Any, name: str = "text_frame") -> str | None:
    if not isinstance(d, dict) or not d:
        return f"{name} は {{autofit?, margins?, anchor?, wrap?, direction?}}（1 つ以上）です"
    extra = set(d) - TEXT_FRAME_KEYS
    if extra:
        return f"{name} に未対応のキー {sorted(extra)} があります（使えるもの: {sorted(TEXT_FRAME_KEYS)}）"
    if "autofit" in d and d["autofit"] not in AUTOFITS:
        return f"{name}.autofit {d['autofit']!r} は未知です（使えるもの: {', '.join(AUTOFITS)}）"
    if "margins" in d:
        msg = check_margins(d["margins"], f"{name}.margins")
        if msg:
            return msg
    if "anchor" in d and d["anchor"] not in ANCHORS:
        return f"{name}.anchor {d['anchor']!r} は未知です（使えるもの: {', '.join(ANCHORS)}）"
    if "wrap" in d and not isinstance(d["wrap"], bool):
        return f"{name}.wrap は true か false です"
    if "direction" in d and d["direction"] not in DIRECTIONS:
        return f"{name}.direction {d['direction']!r} は未知です（使えるもの: {', '.join(DIRECTIONS)}）"
    return None


def apply_text_frame(body_pr, d: dict) -> None:
    """`a:bodyPr` へ。自動調整は**フラグだけ**（探針 P6: PowerPoint は開いただけでは縮小・拡大しない）。"""
    if "autofit" in d:
        set_child(body_pr, etree.Element(qn(AUTOFITS[d["autofit"]])), BODYPR_ORDER)
    for k, v in (d.get("margins") or {}).items():
        body_pr.set(_MARGIN_ATTRS[k], str(round(v * EMU_PER_PT)))
    if "anchor" in d:
        body_pr.set("anchor", ANCHORS[d["anchor"]])
    if "wrap" in d:
        body_pr.set("wrap", "square" if d["wrap"] else "none")
    if "direction" in d:
        body_pr.set("vert", DIRECTIONS[d["direction"]])


def read_text_frame(body_pr) -> dict:
    d: dict = {}
    if body_pr is None:
        return d
    for child in body_pr:
        if child.tag in _AUTOFIT_TO_NAME:
            d["autofit"] = _AUTOFIT_TO_NAME[child.tag]
    margins = {k: _pct(round(int(body_pr.get(a)) / EMU_PER_PT, 2)) for k, a in _MARGIN_ATTRS.items() if body_pr.get(a) is not None}
    if margins:
        d["margins"] = margins
    if body_pr.get("anchor") in _ANCHOR_TO_NAME:
        d["anchor"] = _ANCHOR_TO_NAME[body_pr.get("anchor")]
    if body_pr.get("wrap") in ("square", "none"):
        d["wrap"] = body_pr.get("wrap") == "square"
    if body_pr.get("vert") in _DIRECTION_TO_NAME and body_pr.get("vert") != "horz":
        d["direction"] = _DIRECTION_TO_NAME[body_pr.get("vert")]
    return d
