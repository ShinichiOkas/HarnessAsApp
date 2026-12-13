"""デッキの読み取りモデル: 図形の種類・保護要素・LLM に渡す状態 JSON（SLD-15・SLD-17・仕様 §3.2.3・§9.1）。

Presentation はこのモジュールの外へ持ち越さない（毎回ディスクの最新版から開く＝§3.2.1）。
ここは**読むだけ**で、何も書き換えない。
"""
from __future__ import annotations

import io
import logging
from typing import Iterable

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn

from . import charts, connectors, contrast, fmt, fontcheck

logger = logging.getLogger("comp_slide_app.deck.model")

EMU_PER_PT = 12700

# §3.2.3 の保護要素（編集・移動・削除を検証で拒否する）。
# `other` は**未知の graphicFrame**（種類を判定できない図）・未知の要素。中身を知らないものを
# 動かしたり消したりしない安全側（B3 の残件・親の判断 2026-10-01）。コネクタ（`cxnSp`）は単純な線なので `connector`
# として別に数え、保護しない
PROTECTED_KINDS = frozenset({"chart", "smartart", "media", "group", "ole", "other"})

# `add_image` の参照先・画像の取り込み API（`POST /api/deck/{id}/images`）が共通で使う拡張子の許可リスト
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".wmf", ".emf"})

_URI_TABLE = "http://schemas.openxmlformats.org/drawingml/2006/table"
_URI_CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_URI_DIAGRAM = "http://schemas.openxmlformats.org/drawingml/2006/diagram"
_MC_ALTERNATE = "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"
_MEDIA_TAGS = (
    qn("a:videoFile"), qn("a:audioFile"), qn("a:wavAudioFile"), qn("a:quickTimeFile"),
    "{http://schemas.microsoft.com/office/powerpoint/2010/main}media",
)
# add_slide が自動で足すフッター類（X-10・S-9 B）
FOOTER_PLACEHOLDER_TYPES = (PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER)


def open_presentation(data: bytes):
    """バイト列から開く（ファイルハンドルを持ち続けない）。"""
    return Presentation(io.BytesIO(data))


def _localname(el) -> str:
    return etree.QName(el).localname


def has_placeholder(el) -> bool:
    return el.find(".//" + qn("p:nvPr") + "/" + qn("p:ph")) is not None


def shape_kind(shape) -> str:
    """`placeholder`／`textbox`／`autoshape`／`picture`／`table`／`chart`／`smartart`／`media`／`group`／`ole`／`connector`／`other`。"""
    el = shape._element
    tag = _localname(el)
    if tag == "sp":
        if has_placeholder(el):
            return "placeholder"
        c_nv_sp_pr = el.find(qn("p:nvSpPr") + "/" + qn("p:cNvSpPr"))
        if c_nv_sp_pr is not None and c_nv_sp_pr.get("txBox") in ("1", "true"):
            return "textbox"
        return "autoshape"
    if tag == "pic":
        nv_pr = el.find(qn("p:nvPicPr") + "/" + qn("p:nvPr"))
        if nv_pr is not None and any(nv_pr.find(".//" + t) is not None for t in _MEDIA_TAGS):
            return "media"
        return "picture"
    if tag == "graphicFrame":
        gd = el.find(".//" + qn("a:graphicData"))
        if gd is None:
            return "other"
        if gd.find(".//" + qn("p:oleObj")) is not None:  # 実物は mc:AlternateContent の中に入っていることがある
            return "ole"
        uri = gd.get("uri", "")
        if uri == _URI_TABLE:
            return "table"
        if uri == _URI_CHART:
            return "chart"
        if uri == _URI_DIAGRAM:
            return "smartart"
        if uri.endswith("/ole"):
            return "ole"
        return "other"
    if tag == "grpSp":
        return "group"
    if tag == "cxnSp":
        return "connector"
    return "other"  # 未知の要素（保護要素）。⚠ `p:contentPart`（インク等）は python-pptx が図形として列挙できず例外になる（B3 の既知の穴・報告済み）


# comp-slide が新規に作ったグラフ・グループは保護しない（§20.5 V-1）。見分け方は**図形名の接頭辞**（`comp-chart <id>`／`comp-group <id>`）＋種類。
# LLM が名前を書く経路は無い（名前を指定する操作を置かない）ので、LLM が人間の図形に印を付けて保護を外すことはできない
COMP_NAME_PREFIXES = {"chart": "comp-chart", "group": "comp-group"}


def is_comp_made(shape) -> bool:
    """comp-slide が作ったグラフ・グループか（図形名が `comp-chart`／`comp-group` で始まり、種類が合う）。"""
    prefix = COMP_NAME_PREFIXES.get(shape_kind(shape))
    if prefix is None:
        return False
    name = shape.name or ""
    return name == prefix or name.startswith(prefix + " ")


def is_protected(shape) -> bool:
    return shape_kind(shape) in PROTECTED_KINDS and not is_comp_made(shape)


def placeholder_idx(shape) -> int | None:
    if has_placeholder(shape._element) and shape.is_placeholder:
        return shape.placeholder_format.idx
    return None


def hidden_extension_content(slide) -> bool:
    """`mc:AlternateContent` が spTree 直下にある。python-pptx の図形列挙に出ない（＝LLM に見えず触れない）ので、
    スライドごと保護扱いにして `delete_slide` を拒否する（OLE・新しい図の持ち方が入っていることがある）。"""
    return any(child.tag == _MC_ALTERNATE for child in slide.shapes._spTree)


def slide_protected_reasons(slide) -> list[str]:
    reasons = sorted({shape_kind(s) for s in slide.shapes if is_protected(s)})
    if hidden_extension_content(slide):
        reasons.append("hidden_extension")
    return reasons


def animated_shape_ids(slide) -> set[int]:
    """`p:timing`（アニメーション）が参照する図形 ID。U-11 が未測定の間は、これらの削除を拒否する。"""
    timing = slide._element.find(qn("p:timing"))
    ids: set[int] = set()
    if timing is None:
        return ids
    for el in timing.iter():
        spid = el.get("spid")
        if spid and spid.isdigit():
            ids.add(int(spid))
    return ids


def pct_box(shape, slide_w: int, slide_h: int) -> dict | None:
    """図形の位置と大きさをスライドに対する百分率（小数 1 桁）で返す。取れなければ None。"""
    try:
        left, top, width, height = shape.left, shape.top, shape.width, shape.height
    except Exception:
        return None
    if None in (left, top, width, height) or not slide_w or not slide_h:
        return None
    return {
        "x": round(left * 100 / slide_w, 1),
        "y": round(top * 100 / slide_h, 1),
        "w": round(width * 100 / slide_w, 1),
        "h": round(height * 100 / slide_h, 1),
    }


def paragraph_text(p) -> str:
    """段落の文字。`a:br` は `\\n` にして返す（`set_text` へ戻すと改行として往復する）。"""
    return p.text.replace("\x0b", "\n")


def _link_of(owner_el, part, part_ids: dict) -> object:
    """`a:hlinkClick` を持つ要素（`a:rPr`／`p:cNvPr`）から、操作と同じ形の link（URL の文字列か {"slide": id}）。無ければ None。"""
    h = owner_el.find(qn("a:hlinkClick")) if owner_el is not None else None
    if h is None or not h.get(qn("r:id")):
        return None
    try:
        rel = part.rels[h.get(qn("r:id"))]
    except KeyError:
        return None
    if rel.is_external:
        return rel.target_ref
    if rel.reltype == RT.SLIDE and h.get("action") == "ppaction://hlinksldjump":
        sid = part_ids.get(rel.target_part)
        return {"slide": sid} if sid is not None else None
    return None


def _paragraph_state(p, part, part_ids: dict) -> dict:
    """段落の状態。書式は**明示されているものだけ**（無ければ従来どおり {text, level}）。run ごとに書式が違う・リンクがあるときだけ runs。"""
    d: dict = {"text": paragraph_text(p), "level": p.level}
    d.update(fmt.read_para_fmt(p._p.find(qn("a:pPr"))))
    runs: list[dict] = []
    for child in p._p:
        if child.tag in (qn("a:r"), qn("a:fld")):
            t = child.find(qn("a:t"))
            rpr = child.find(qn("a:rPr"))
            run = {"text": (t.text or "") if t is not None else "", **fmt.read_run_fmt(rpr)}
            link = _link_of(rpr, part, part_ids)
            if link is not None:
                run["link"] = link
            runs.append(run)
        elif child.tag == qn("a:br") and runs:
            runs[-1]["text"] += "\n"
    if runs:
        common = {k: v for k, v in runs[0].items() if k != "text"}
        if all({k: v for k, v in r.items() if k != "text"} == common for r in runs) and "link" not in common:
            d.update(common)
        else:
            d["runs"] = runs
    return d


def _style_state(shape, kind: str, part_ids: dict) -> dict:
    """`style`: {fill?, line?, rotation?, shadow?, link?}（操作と同じ形。明示されているものだけ）。"""
    el = shape._element
    sp_pr = el.find(qn("p:spPr"))
    style: dict = {}
    if sp_pr is not None:
        f = fmt.read_fill(sp_pr)
        if f is not None and kind not in ("picture", "connector"):
            style["fill"] = f
        line = fmt.read_line(sp_pr.find(qn("a:ln")), connector=(kind == "connector"))
        if line is not None:
            style["line"] = line
        xfrm = sp_pr.find(qn("a:xfrm"))
        if xfrm is not None and xfrm.get("rot") not in (None, "0"):
            style["rotation"] = fmt._pct(round((int(xfrm.get("rot")) / 60000) % 360, 1))
        eff = sp_pr.find(qn("a:effectLst"))
        if eff is not None and len(eff) == 0:
            style["shadow"] = "none"
    try:
        link = _link_of(el._nvXxPr.cNvPr, shape.part, part_ids)
    except Exception:
        link = None
    if link is not None:
        style["link"] = link
    return style


def _abs_box(shape, tf, slide_w: int, slide_h: int) -> dict | None:
    """グループの中の図形の位置を、スライド座標の百分率で（`tf` = (off.x, off.y, chOff.x, chOff.y, sx, sy)）。"""
    try:
        left, top, width, height = shape.left, shape.top, shape.width, shape.height
    except Exception:
        return None
    if None in (left, top, width, height) or not slide_w or not slide_h:
        return None
    ox, oy, cx0, cy0, sx, sy = tf
    left, top = ox + (left - cx0) * sx, oy + (top - cy0) * sy
    width, height = width * sx, height * sy
    return {"x": round(left * 100 / slide_w, 1), "y": round(top * 100 / slide_h, 1),
            "w": round(width * 100 / slide_w, 1), "h": round(height * 100 / slide_h, 1)}


def _group_transform(group, parent_tf) -> tuple:
    """グループの子の座標 → スライド座標の変換（親の変換を合成）。"""
    xfrm = group._element.find(qn("p:grpSpPr")).find(qn("a:xfrm"))
    off = xfrm.find(qn("a:off")) if xfrm is not None else None
    ext = xfrm.find(qn("a:ext")) if xfrm is not None else None
    ch_off = xfrm.find(qn("a:chOff")) if xfrm is not None else None
    ch_ext = xfrm.find(qn("a:chExt")) if xfrm is not None else None
    if None in (off, ext, ch_off, ch_ext):
        return parent_tf
    pox, poy, pcx, pcy, psx, psy = parent_tf
    gx = pox + (int(off.get("x")) - pcx) * psx
    gy = poy + (int(off.get("y")) - pcy) * psy
    gw, gh = int(ext.get("cx")) * psx, int(ext.get("cy")) * psy
    sx = gw / int(ch_ext.get("cx")) if int(ch_ext.get("cx")) else 1.0
    sy = gh / int(ch_ext.get("cy")) if int(ch_ext.get("cy")) else 1.0
    return gx, gy, int(ch_off.get("x")), int(ch_off.get("y")), sx, sy


_IDENTITY = (0, 0, 0, 0, 1.0, 1.0)


def _shape_state(shape, slide_w: int, slide_h: int, part_ids: dict | None = None, tf: tuple | None = None) -> dict:
    part_ids = part_ids or {}
    kind = shape_kind(shape)
    comp = is_comp_made(shape)
    d: dict = {
        "shape_id": shape.shape_id,
        "name": shape.name,
        "kind": kind,
        "protected": is_protected(shape),
    }
    if comp:
        d["comp"] = True
    ph = placeholder_idx(shape)
    if ph is not None:
        d["ph"] = ph
        try:
            d["ph_type"] = shape.placeholder_format.type.name.lower()
        except Exception:
            pass
    box = pct_box(shape, slide_w, slide_h) if tf is None else _abs_box(shape, tf, slide_w, slide_h)
    if box is not None:
        d["box"] = box
    if kind == "picture" and shape._element.xpath('.//*[local-name()="svgBlip"]'):
        d["svg"] = True
        if (shape.name or "").startswith("comp-icon "):
            d["icon"] = shape.name[len("comp-icon "):]
    if kind == "connector":
        try:
            cs = connectors.read_state(shape._element, slide_w, slide_h, tf=tf)
        except Exception as exc:   # 状態が読めなくても LLM の往復を止めない（connector を載せないだけ）
            logger.warning("状態 JSON: コネクタ %s の端点を読めませんでした: %s", shape.shape_id, exc)
            cs = None
        if cs is not None:
            line = fmt.read_line(shape._element.find(qn("p:spPr") + "/" + qn("a:ln")), connector=True)
            if line is not None:
                cs["line"] = line
            d["connector"] = cs
    if kind == "chart" and comp:   # 人間のグラフは従来どおり種類（kind）だけ。comp-slide が作ったものは update_chart に書き戻せる形で載せる（§20.4.9）
        chart_state = None
        try:
            chart_state = charts.read_state(shape)
        except Exception as exc:   # 状態が読めなくても LLM の往復を止めない（chart を載せないだけ）
            logger.warning("状態 JSON: グラフ %s の中身を読めませんでした: %s: %s", shape.shape_id, type(exc).__name__, exc)
        else:
            if chart_state is None:
                logger.warning("状態 JSON: グラフ %s は update_chart で扱えない種類です（chart を載せません）", shape.shape_id)
        if chart_state is not None:
            d["chart"] = chart_state
    if kind == "table":
        d["table"] = [[cell.text for cell in row.cells] for row in shape.table.rows]
        merged = _merged_state(shape.table)
        if merged:
            d["merged"] = merged
    elif kind in ("placeholder", "textbox", "autoshape") and shape.has_text_frame:
        d["paragraphs"] = [_paragraph_state(p, shape.part, part_ids) for p in shape.text_frame.paragraphs]
        try:
            tfr = fmt.read_text_frame(shape.text_frame._txBody.find(qn("a:bodyPr")))
        except Exception:
            tfr = {}
        if tfr:
            d["text_frame"] = tfr
    if kind in ("placeholder", "textbox", "autoshape", "picture", "connector"):
        try:
            style = _style_state(shape, kind, part_ids)
        except Exception as exc:  # 状態が読めなくても LLM の往復を止めない（書式を載せないだけ）
            logger.warning("状態 JSON: 図形 %s の書式を読めませんでした: %s", shape.shape_id, exc)
            style = {}
        if style:
            d["style"] = style
    if kind == "group" and comp:
        child_tf = _group_transform(shape, tf or _IDENTITY)
        d["children"] = [_shape_state(ch, slide_w, slide_h, part_ids, child_tf) for ch in shape.shapes]
    return d


def _merged_state(table) -> list[dict]:
    out = []
    for r in range(len(table.rows)):
        for c in range(len(table.columns)):
            cell = table.cell(r, c)
            if cell.is_merge_origin:
                out.append({"row": r, "col": c, "rows": cell.span_height, "cols": cell.span_width})
    return out


_THEME_ROLES = (("accent1", "accent1"), ("accent2", "accent2"), ("accent3", "accent3"), ("accent4", "accent4"),
                ("accent5", "accent5"), ("accent6", "accent6"), ("hyperlink", "hlink"), ("followed_hyperlink", "folHlink"))


def master_theme_colors(master) -> dict:
    """マスターのテーマ色（名前 → "#RRGGBB"）。text1/background1 等は `p:clrMap` を通して実際の色に。読めなければ空。"""
    try:
        theme = master.part.part_related_by(RT.THEME)
        root = etree.fromstring(theme.blob)
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        scheme: dict[str, str] = {}
        for el in root.find(".//a:clrScheme", ns):
            name = etree.QName(el).localname
            for c in el:
                if etree.QName(c).localname == "srgbClr":
                    scheme[name] = "#" + c.get("val", "").upper()
                elif etree.QName(c).localname == "sysClr" and c.get("lastClr"):
                    scheme[name] = "#" + c.get("lastClr").upper()
        cm = master._element.find(qn("p:clrMap"))
        mapping = {"text1": cm.get("tx1", "dk1"), "text2": cm.get("tx2", "dk2"),
                   "background1": cm.get("bg1", "lt1"), "background2": cm.get("bg2", "lt2")} if cm is not None else \
            {"text1": "dk1", "text2": "dk2", "background1": "lt1", "background2": "lt2"}
        out = {n: scheme[k] for n, k in _THEME_ROLES if k in scheme}
        out.update({n: scheme[k] for n, k in mapping.items() if k in scheme})
        return out
    except Exception as exc:
        logger.warning("状態 JSON: マスターのテーマ色を読めませんでした: %s", exc)
        return {}


def _master_state(i: int, master) -> dict:
    """状態 JSON の masters[]: テーマ色と、各テーマ色の塗りの上に載せる文字色の推奨 `text_on`（B20。LLM に明るさを計算させない）。"""
    colors = master_theme_colors(master)
    return {"master": i, "theme_colors": colors, "text_on": contrast.text_on(colors)}


def layout_catalog(prs) -> list[dict]:
    """全マスター × レイアウトの実物（座席＝プレースホルダ）。レイアウト名と座席は一致しないことがある（C-5）ので実物から取る。"""
    out = []
    for mi, master in enumerate(prs.slide_masters):
        for layout in master.slide_layouts:
            phs = []
            for ph in layout.placeholders:
                ptype = ph.placeholder_format.type
                phs.append({
                    "idx": ph.placeholder_format.idx,
                    "type": ptype.name.lower() if ptype is not None else "",
                    "name": ph.name,
                    # フッター・スライド番号・日付は add_slide が自動で複製する（文字はレイアウトのまま）
                    "auto": ptype in FOOTER_PLACEHOLDER_TYPES,
                })
            out.append({"master": mi, "name": layout.name, "placeholders": phs})
    return out


def build_state(prs, *, images: Iterable[str] = (), label: dict | None = None) -> dict:
    """LLM に渡すデッキの状態 JSON（§9.1）。ディスク上の最新版から毎ターン作る。"""
    slide_w, slide_h = prs.slide_width, prs.slide_height
    masters = list(prs.slide_masters)
    part_ids = {sl.part: sl.slide_id for sl in prs.slides}
    slides = []
    for i, slide in enumerate(prs.slides):
        layout = slide.slide_layout
        try:
            master_idx = masters.index(layout.slide_master)
        except ValueError:
            master_idx = 0
        reasons = slide_protected_reasons(slide)
        notes = slide.notes_slide.notes_text_frame.text if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None else ""
        slides.append({
            "no": i + 1,   # B18: 何枚目か（1 始まり）。LLM に数えさせない（index は 0 起点で「何枚目」と取り違えられた）
            "slide_id": slide.slide_id,
            "index": i,
            "layout": {"master": master_idx, "name": layout.name},
            "shapes": [_shape_state(s, slide_w, slide_h, part_ids) for s in slide.shapes],
            "notes": notes,
            "protected": bool(reasons),
            "protected_reasons": reasons,
            "animated_shape_ids": sorted(animated_shape_ids(slide)),
        })
    state = {
        "slide_size": {"width_pt": round(slide_w / EMU_PER_PT, 1), "height_pt": round(slide_h / EMU_PER_PT, 1)},
        "masters": [_master_state(i, m) for i, m in enumerate(masters)],
        "layouts": layout_catalog(prs),
        "slides": slides,
        "images": sorted(images),
    }
    fontcheck.attach_to_state(state, slide_w / EMU_PER_PT)   # B14b: 文字サイズの下限は計算済みの値を載せる（LLM に掛け算をさせない）
    if label is not None:
        state["label"] = label
    return state
