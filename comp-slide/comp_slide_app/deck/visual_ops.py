"""コネクタ・アイコン・LLM が描く SVG の操作（仕様 §20.4.4・§20.4.8・§20.5 V-2・V-4・V-5・V-11・V-12）。

`ops.py` の末尾から import され、`register_action` で `add_connector`・`update_connector`・`add_icon`・`add_svg` を登録する。
あわせて `ops.GEOMETRY_HOOKS` に**端点の付け直し**（`reattach_connectors`）を足す（`move_shape`・`align_shapes`・`distribute_shapes`・
`format_shape` の `rotation` などで図形の位置・大きさ・回転が変わったら、その図形に繋がるコネクタの端点を記録済みの接続点で付け直す）。

- コネクタの幾何・XML は `connectors.py`（純関数）、SVG の検証は `svgcheck.py`、SVG 付き画像の埋め込みは `svgpic.py`
- PNG 代替の作成は **COM ワーカー経由**（`ctx.svg_renderer`。サービスが渡す）。作れなかったとき（例外・タイムアウト・PowerPoint 無し・
  レンダラが無い）は 8×8 の透明 PNG にして続け、結果に警告 `svg_fallback_dummy` を返す（ログも残す）。`dry_run` では COM を呼ばない
"""
from __future__ import annotations

import colorsys
import io
import logging
from typing import Any

from lxml import etree
from pptx.enum.shapes import MSO_CONNECTOR
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn

from . import icons
from . import connectors as cx
from . import fmt, model, svgcheck, svgpic
from .ops import (
    OperationError,
    _check_box,
    _check_shape_ref,
    _ensure_unprotected,
    _geom,
    _is_num,
    _register_ref,
    GEOMETRY_HOOKS,
    register_action,
)
from .model import shape_kind

logger = logging.getLogger("comp_slide_app.deck.visual_ops")

CONNECTABLE_KINDS = ("autoshape", "textbox", "placeholder", "picture")
DEFAULT_CONNECTOR_LINE = {"color": "text1", "width": 1.5, "end_arrow": "triangle"}
DEFAULT_ICON_WIDTH = 8.0   # スライド幅に対する百分率（§20.4.8）
WARNING_SVG_DUMMY = "svg_fallback_dummy"
SITE_FORMS = "site は auto・top・left・bottom・right か 0〜3 の整数です（0 = 上・1 = 左・2 = 下・3 = 右）"


# ---------------------------------------------------------------------------
# ① 形の検証
# ---------------------------------------------------------------------------

def _check_site(v: Any, name: str) -> str | None:
    if v == "auto" or (isinstance(v, str) and v in cx.SITE_NAMES):
        return None
    if fmt.is_int(v):
        return None if 0 <= v <= 3 else f"{name}.site {v} は使えません。{SITE_FORMS}"
    return f"{name}.site {v!r} は使えません。{SITE_FORMS}"


def _check_endpoint(v: Any, name: str) -> str | None:
    if not isinstance(v, dict):
        return f"{name} は {{\"shape\": ShapeRef, \"site\"?}}（図形に接続）か {{\"x\": 0〜100, \"y\": 0〜100}}（自由な点）です"
    has_shape = "shape" in v
    has_point = "x" in v or "y" in v
    if has_shape and has_point:
        return f"{name} に図形への接続（shape）と自由な点（x・y）が混ざっています。どちらか一方にしてください"
    if has_shape:
        extra = set(v) - {"shape", "site"}
        if extra:
            return f"{name} に未対応のキー {sorted(extra)} があります（使えるキー: shape・site）"
        msg = _check_shape_ref(v["shape"], f"{name}.shape")
        if msg:
            return msg
        return _check_site(v["site"], name) if "site" in v else None
    if set(v) != {"x", "y"}:
        return f"{name} は {{\"shape\": ShapeRef, \"site\"?}} か {{\"x\", \"y\"}}（百分率 0〜100）です（{sorted(v)} は不正）"
    for k in ("x", "y"):
        if not (_is_num(v[k]) and 0 <= v[k] <= 100):
            return f"{name}.{k} は 0〜100 の数（スライドに対する百分率）です"
    return None


def _check_type(v: Any) -> str | None:
    return None if v in ("straight", "elbow", "curved") else "type は straight・elbow（カギ線）・curved（曲線）のどれかです"


def _check_endpoints(op: dict) -> str | None:
    for k in ("begin", "end"):
        if k in op:
            msg = _check_endpoint(op[k], k)
            if msg:
                return msg
    b, e = op.get("begin"), op.get("end")
    if isinstance(b, dict) and isinstance(e, dict) and "shape" in b and "shape" in e and b["shape"] == e["shape"]:
        return "begin と end が同じ図形です（図形の中で完結するコネクタは作れません。別の図形に結んでください）"
    return None


def _check_line(op: dict) -> str | None:
    return fmt.check_line(op["line"], allow_arrow=True) if "line" in op else None


def _check_add_connector(op: dict) -> str | None:
    return _check_endpoints(op) or (_check_type(op["type"]) if "type" in op else None) or _check_line(op)


def _check_update_connector(op: dict) -> str | None:
    if not ({"begin", "end", "type", "line"} & set(op)):
        return "update_connector は begin・end・type・line のどれか 1 つ以上が要ります"
    return _check_endpoints(op) or (_check_type(op["type"]) if "type" in op else None) or _check_line(op)


def _check_icon_box(v: Any) -> str | None:
    if not isinstance(v, dict):
        return "box は {x, y, w?, h?}（スライドの幅・高さに対する百分率 0〜100。w の既定は 8・h を省くと正方形）の辞書です"
    extra, missing = set(v) - {"x", "y", "w", "h"}, {"x", "y"} - set(v)
    if extra or missing:
        return f"box のキーが不正です（必須 ['x', 'y']・任意 ['w', 'h']・余分 {sorted(extra)}・不足 {sorted(missing)}）"
    for k in v:
        if not _is_num(v[k]):
            return f"box.{k} は数値（百分率）です"
    if not (0 <= v["x"] <= 100 and 0 <= v["y"] <= 100):
        return "box.x と box.y は 0〜100（百分率）です"
    if ("w" in v and v["w"] <= 0) or ("h" in v and v["h"] <= 0):
        return "box.w と box.h は正の数（百分率）です"
    if v["x"] + v.get("w", DEFAULT_ICON_WIDTH) > 100.01 or ("h" in v and v["y"] + v["h"] > 100.01):
        return "box がスライドの外へはみ出します（x+w と y+h は 100 以下の百分率）"
    return None


def _check_add_icon(op: dict) -> str | None:
    if not (isinstance(op["icon"], str) and op["icon"].strip()):
        return "icon はアイコン名の文字列です（例 ai_agent-task。一覧にある名前の全体）"
    if "color" in op:
        msg = fmt.check_color(op["color"], "color")
        if msg:
            return msg
    return _check_icon_box(op["box"])


def _check_add_svg(op: dict) -> str | None:
    if not isinstance(op["svg"], str):
        return "svg は SVG の文字列です"
    try:
        svgcheck.validate_svg(op["svg"])
    except svgcheck.SvgError as exc:
        return "svg が使えません: " + str(exc)
    return _check_box(op["box"], need_h=False)


# ---------------------------------------------------------------------------
# 幾何の補助
# ---------------------------------------------------------------------------

def prst_of(shape) -> str | None:
    """図形の `a:prstGeom@prst`（画像・カスタム図形は None＝矩形の 4 点で近似）。"""
    try:
        geom = shape._element.find(qn("p:spPr") + "/" + qn("a:prstGeom"))
    except Exception:
        return None
    return geom.get("prst") if geom is not None else None


def _descendant_ids(shape) -> set[int]:
    ids = {shape.shape_id}
    if shape_kind(shape) == "group":
        for ch in shape.shapes:
            ids |= _descendant_ids(ch)
    return ids


def abs_geoms(slide) -> dict[int, tuple[tuple[float, float, float, float], str | None]]:
    """スライド上の（グループの中も含む）図形の shape_id → (スライド座標の位置と大きさ EMU, prst)。"""
    out: dict[int, tuple] = {}

    def walk(shapes, tf):
        for s in shapes:
            if shape_kind(s) == "group":
                walk(s.shapes, model._group_transform(s, tf))
                continue
            try:
                left, top, width, height = s.left, s.top, s.width, s.height
            except Exception:
                continue
            if None in (left, top, width, height):
                continue
            ox, oy, cx0, cy0, sx, sy = tf
            out[s.shape_id] = ((ox + (left - cx0) * sx, oy + (top - cy0) * sy, width * sx, height * sy), prst_of(s))

    walk(slide.shapes, model._IDENTITY)
    return out


# ---------------------------------------------------------------------------
# コネクタ
# ---------------------------------------------------------------------------

def _resolve_site(spec: Any, auto: int) -> int:
    if spec == "auto":
        return auto
    if isinstance(spec, str):
        return cx.SITE_NAMES[spec]
    return int(spec)


def _resolve_endpoint(ctx, slide, spec: dict) -> dict:
    """端点の指定 → {"shape", "geom", "prst", "site"(指定), "center"} か {"xy"}。"""
    if "shape" in spec:
        shape = ctx.find_shape(slide, {"shape": spec["shape"]})
        kind = shape_kind(shape)
        if kind not in CONNECTABLE_KINDS:
            raise OperationError(
                f"図形 {shape.shape_id}（{kind}）には接続できません（接続できるのは {'・'.join(CONNECTABLE_KINDS)}。"
                "表・グラフ・グループ・コネクタ・保護要素は不可）"
            )
        left, top, width, height = _geom(shape)
        return {"shape": shape, "geom": (left, top, width, height), "prst": prst_of(shape), "site": spec.get("site", "auto"),
                "center": (left + width / 2, top + height / 2)}
    return {"xy": (spec["x"] / 100 * ctx.slide_w, spec["y"] / 100 * ctx.slide_h)}


def _existing_end(el, which: int, geoms: dict) -> dict:
    """今のコネクタの端（which 0=始点・1=終点）を `_resolve_endpoint` と同じ形で（変えない端）。"""
    ep = cx.endpoints(el)
    pt = (ep[2 * which], ep[2 * which + 1])
    conn = cx.connections(el)[which]
    axis = None
    logical = None
    center = pt
    if conn is not None and conn[0] in geoms:
        geom, prst = geoms[conn[0]]
        logical = cx.logical_of(prst, conn[1])
        axis = cx.axis_of_logical(logical)
        center = (geom[0] + geom[2] / 2, geom[1] + geom[3] / 2)
    return {"existing_conn": conn, "pt": pt, "axis": axis, "center": center, "logical": logical}


def _end_point(end: dict) -> tuple[float, float]:
    return end.get("pt") or end.get("xy")


def _plan_ends(b: dict, e: dict, fallback_axis: str = "h") -> dict:
    """両端の座標・接続の記録・向き（h/v）を決める。"""
    plans = []
    for me, other in ((b, e), (e, b)):
        if "shape" in me:
            other_center = other.get("center") or _end_point(other)
            logical = _resolve_site(me["site"], cx.auto_logical(me["center"], other_center))
            idx = cx.actual_idx(me["prst"], logical)
            pt = cx.site_point(me["prst"], me["geom"], idx)
            plans.append({"pt": pt, "conn": (me["shape"].shape_id, idx), "axis": cx.axis_of_logical(logical), "logical": logical})
        elif me.get("existing_conn") is not None:
            plans.append({"pt": me["pt"], "conn": me["existing_conn"], "axis": me["axis"], "logical": me.get("logical")})
        else:
            plans.append({"pt": _end_point(me), "conn": None, "axis": None, "logical": None})
    b_axis = plans[0]["axis"] or plans[1]["axis"] or fallback_axis
    e_axis = plans[1]["axis"] or b_axis
    return {"b": plans[0], "e": plans[1], "b_axis": b_axis, "e_axis": e_axis}


def _write_connector(el, plan: dict, family: str) -> str:
    (bx, by), (ex, ey) = plan["b"]["pt"], plan["e"]["pt"]
    prst = cx.write_xfrm(el, bx, by, ex, ey, family, plan["b_axis"], plan["e_axis"],
                         sides=(plan["b"]["logical"], plan["e"]["logical"]))
    for which, key in (("begin", "b"), ("end", "e")):
        conn = plan[key]["conn"]
        cx.set_connection(el, which, conn[0] if conn else None, conn[1] if conn else None)
    return prst


def _line_for_add(line: Any) -> Any:
    if line is None:
        return dict(DEFAULT_CONNECTOR_LINE)
    if line == "none":
        return "none"
    out = dict(line)
    out.setdefault("color", "text1")
    out.setdefault("width", 1.5)
    return out


def _op_add_connector(ctx, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    b = _resolve_endpoint(ctx, slide, op["begin"])
    e = _resolve_endpoint(ctx, slide, op["end"])
    if "shape" in b and "shape" in e and b["shape"].shape_id == e["shape"].shape_id:
        raise OperationError(f"begin と end が同じ図形（shape_id={b['shape'].shape_id}）です。別の図形に結んでください")
    plan = _plan_ends(b, e)
    (bx, by), (ex, ey) = plan["b"]["pt"], plan["e"]["pt"]
    connector = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, round(bx), round(by), round(ex), round(ey))
    el = connector._element
    family = op.get("type", "straight")
    _write_connector(el, plan, family)
    sp_pr = el.find(qn("p:spPr"))
    fmt.apply_line(sp_pr, _line_for_add(op.get("line")), fmt.SPPR_ORDER)
    # V-5: テーマの効果（影）を継がせない
    fmt.set_child(sp_pr, etree.Element(qn("a:effectLst")), fmt.SPPR_ORDER)
    _register_ref(ctx, op, slide, connector)


def _op_update_connector(ctx, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_shape(slide, {"shape": op["shape"]}, children=True)
    if shape_kind(shape) != "connector":
        raise OperationError(f"図形 {shape.shape_id}（{shape_kind(shape)}）はコネクタではありません（update_connector はコネクタだけ）")
    el = shape._element
    in_group = el.getparent() is not slide.shapes._spTree
    if in_group and ("begin" in op or "end" in op):
        raise OperationError(
            f"図形 {shape.shape_id} はグループの中のコネクタです。端点（begin・end）は ungroup してから変えてください（type・line は変えられます）"
        )
    if cx.endpoints(el) is None:
        raise OperationError(f"コネクタ {shape.shape_id} の位置が読めません")
    if {"begin", "end", "type"} & set(op):
        geom = el.find(qn("p:spPr") + "/" + qn("a:prstGeom"))
        current_family = cx.family_of(geom.get("prst") if geom is not None else None)
        geoms = abs_geoms(slide)
        ends = []
        for i, key in enumerate(("begin", "end")):
            ends.append(_resolve_endpoint(ctx, slide, op[key]) if key in op else _existing_end(el, i, geoms))
        ids = [x["shape"].shape_id if "shape" in x else (x.get("existing_conn") or (None,))[0] for x in ends]
        if ids[0] is not None and ids[0] == ids[1]:   # 変えない側が繋がっている図形も数える
            raise OperationError(f"begin と end が同じ図形（shape_id={ids[0]}）です。別の図形に結んでください")
        plan = _plan_ends(ends[0], ends[1], fallback_axis=cx.first_axis_of(el))
        _write_connector(el, plan, op.get("type", current_family))
    if "line" in op:
        sp_pr = el.find(qn("p:spPr"))
        line = op["line"]
        fmt.apply_line(sp_pr, line, fmt.SPPR_ORDER, default_width=1.5)


def _reattach_one(el, geoms: dict, moved: set[int]) -> bool:
    ep = cx.endpoints(el)
    if ep is None:
        return False
    conns = cx.connections(el)
    pts = [(ep[0], ep[1]), (ep[2], ep[3])]
    axes: list[str | None] = [None, None]
    sides: list[int | None] = [None, None]
    for i, c in enumerate(conns):
        if c is None or c[0] not in geoms:
            continue
        geom, prst = geoms[c[0]]
        if not 0 <= c[1] < len(cx.sites_of(prst)):
            logger.warning("コネクタの付け直し: 図形 %s に接続点 %s はありません（prst=%s）。この端は動かしません", c[0], c[1], prst)
            continue
        sides[i] = cx.logical_of(prst, c[1])
        axes[i] = cx.axis_of_logical(sides[i])
        if c[0] in moved:
            pts[i] = cx.site_point(prst, geom, c[1])
    sp_geom = el.find(qn("p:spPr") + "/" + qn("a:prstGeom"))
    family = cx.family_of(sp_geom.get("prst") if sp_geom is not None else None)
    b_axis = axes[0] or axes[1] or cx.first_axis_of(el)
    e_axis = axes[1] or b_axis
    cx.write_xfrm(el, pts[0][0], pts[0][1], pts[1][0], pts[1][1], family, b_axis, e_axis, sides=(sides[0], sides[1]))
    return True


def reattach_connectors(ctx, slide, shapes: list) -> None:
    """動いた図形（とそのグループの子）に繋がるコネクタの端点を、記録済みの接続点で付け直す（§20.4.4）。

    スライド直下のコネクタだけを直す（グループの中のコネクタはグループごと動く）。接続先の図形が見つからない・接続点が無い端は
    動かさず、ログに残す。
    """
    moved: set[int] = set()
    for s in shapes:
        moved |= _descendant_ids(s)
    tree = slide.shapes._spTree
    targets = [el for el in tree.iterchildren(qn("p:cxnSp"))
               if any(c is not None and c[0] in moved for c in cx.connections(el))]
    if not targets:
        return
    geoms = abs_geoms(slide)
    for el in targets:
        try:
            _reattach_one(el, geoms, moved)
        except Exception as exc:   # 付け直せなくても操作全体は止めない（線が古い位置に残る。ログで観測できる）
            logger.warning("コネクタの付け直しに失敗しました（shape_id=%s）: %s", el.find(qn("p:nvCxnSpPr") + "/" + qn("p:cNvPr")).get("id"), exc)


# ---------------------------------------------------------------------------
# 色（テーマ色 → RGB）
# ---------------------------------------------------------------------------

def resolve_rgb(slide, color: Any) -> str:
    """Color → `#RRGGBB`。テーマ色は**そのスライドのマスターのテーマ**から解決する（SVG はテーマ色を参照できない＝V-11）。"""
    if isinstance(color, str) and color.startswith("#"):
        return color.upper()
    brightness = 0.0
    name = color
    if isinstance(color, dict):
        name = color["theme"]
        brightness = float(color.get("brightness", 0) or 0)
    colors = model.master_theme_colors(slide.slide_layout.slide_master)
    base = colors.get(name)
    if base is None:
        logger.warning("テーマ色 %s を解決できません（マスターのテーマ色: %s）", name, sorted(colors))
        raise OperationError(f"テーマ色 {name!r} を解決できませんでした。#RRGGBB で色を指定してください")
    if brightness:
        r, g, b = (int(base[i:i + 2], 16) / 255 for i in (1, 3, 5))
        h, l, s = colorsys.rgb_to_hls(r, g, b)
        l = l * (1 + brightness / 100) if brightness < 0 else l * (1 - brightness / 100) + brightness / 100
        r, g, b = colorsys.hls_to_rgb(h, min(max(l, 0.0), 1.0), s)
        base = "#%02X%02X%02X" % (round(r * 255), round(g * 255), round(b * 255))
    return base


# ---------------------------------------------------------------------------
# アイコン・SVG
# ---------------------------------------------------------------------------

def _warn(ctx, code: str, message: str, **extra) -> None:
    ctx.warnings.append({"code": code, "message": message, **extra})


def _png_alternative(ctx, svg: bytes, what: str) -> bytes:
    """PNG 代替。COM（`ctx.svg_renderer`）で作る。作れなければ 8×8 の透明 PNG ＋ 警告 `svg_fallback_dummy`。`dry_run` は COM を呼ばない。"""
    if ctx.dry_run:
        return svgpic.dummy_png()
    reason = ""
    if ctx.svg_renderer is None or ctx.tmp_dir is None:
        reason = "PNG 代替を作る手段（COM）が指定されていません"
    else:
        try:
            png = ctx.svg_renderer(svg, ctx.tmp_dir)
            if not (isinstance(png, (bytes, bytearray)) and bytes(png[:8]) == b"\x89PNG\r\n\x1a\n"):
                raise ValueError("PNG ではないデータが返りました")
            return bytes(png)
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
    logger.warning("SVG の PNG 代替を作れなかったので透明ダミーにします（%s）: %s", what, reason)
    _warn(ctx, WARNING_SVG_DUMMY, f"{what} の PNG 代替を作れず、透明な 8×8 のダミーにしました（PowerPoint の表示は SVG から行われるので見た目は変わりません。"
          f"PowerPoint 以外のビューアでは空白に見えます）: {reason}", reason=reason)
    return svgpic.dummy_png()


def _viewbox_aspect(svg_text: str) -> float:
    """viewBox の 幅/高さ。読めなければ 1（正方形）。"""
    try:
        root = etree.fromstring(svg_text.encode("utf-8"), etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
        vb = svgcheck.parse_viewbox(root.get("viewBox"))
        if vb is not None:
            return vb[2] / vb[3]
    except Exception as exc:
        logger.debug("viewBox を読めませんでした（正方形として扱う）: %s", exc)
    return 1.0


def _frame_and_fit(ctx, box: dict, aspect: float, *, default_w: float | None, square_when_no_h: bool) -> tuple[int, int, int, int]:
    """枠（x, y, w, h の百分率。h 省略時は icon なら正方形・svg なら viewBox の縦横比）の中に、縦横比を保って中央に置く寸法（EMU）。"""
    W, H = ctx.slide_w, ctx.slide_h
    frame_w = (box.get("w", default_w) / 100) * W
    frame_h = (box["h"] / 100) * H if "h" in box else (frame_w if square_when_no_h else frame_w / aspect)
    left, top = box["x"] / 100 * W, box["y"] / 100 * H
    if left + frame_w > W * 1.0001 or top + frame_h > H * 1.0001:
        raise OperationError(
            f"枠がスライドの外へはみ出します（枠は幅 {frame_w / W * 100:.1f}%・高さ {frame_h / H * 100:.1f}%。"
            f"x={box['x']}・y={box['y']} から置くとスライドの外へ出ます。小さくするか位置をずらしてください）"
        )
    if frame_w / frame_h > aspect:
        h, w = frame_h, frame_h * aspect
    else:
        w, h = frame_w, frame_w / aspect
    return round(left + (frame_w - w) / 2), round(top + (frame_h - h) / 2), round(w), round(h)


def _op_add_icon(ctx, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    try:
        entry = icons.resolve_icon_name(op["icon"])
    except icons.IconError as exc:
        raise OperationError(str(exc)) from exc
    rgb = resolve_rgb(slide, op.get("color", "accent1"))
    try:
        original = icons.read_svg(entry)
    except icons.IconError as exc:
        raise OperationError(str(exc)) from exc
    # 開発者の置き場の SVG も add_svg と同じ検証に通す（通らなければ PowerPoint で赤×になる。IC-4）。行・桁が原本と合うよう色を塗る前に検べる
    problem = icons.svg_problem(original)
    if problem:
        logger.warning("アイコン %s の SVG が検証に通りません。挿入を拒否します: %s", entry.name, problem)
        raise OperationError(f"アイコン「{entry.name}」の SVG が使えません（add_svg と同じ検証）: {problem}")
    try:
        svg_text = icons.recolor_svg(original, rgb)
    except icons.IconError as exc:
        raise OperationError(str(exc)) from exc
    svg = svg_text.encode("utf-8")
    left, top, width, height = _frame_and_fit(ctx, op["box"], _viewbox_aspect(svg_text), default_w=DEFAULT_ICON_WIDTH, square_when_no_h=True)
    png = None
    if entry.png_path is not None:
        try:
            png = icons.read_png(entry, rgb)
        except icons.IconError as exc:   # ライブラリの PNG が読めない → SVG から作る（縮退。ログを残す）
            logger.warning("アイコン %s の PNG を読めなかったので SVG から作ります: %s", entry.name, exc)
    if png is None:
        png = _png_alternative(ctx, svg, f"アイコン {entry.name}")
    pic = svgpic.embed_svg_picture(slide, svg, png, left, top, width, height, f"comp-icon {entry.name}")
    _register_ref(ctx, op, slide, pic)


def is_comp_icon(shape) -> bool:
    """comp-slide が `add_icon` で入れたアイコンか（SVG 画像で、図形名が `comp-icon <名前>`。状態 JSON の `icon` が載るものと同じ）。"""
    return (shape_kind(shape) == "picture" and bool(shape._element.xpath('.//*[local-name()="svgBlip"]'))
            and (shape.name or "").startswith("comp-icon "))


def _rid_in_use(slide, rid: str) -> bool:
    return any(v == rid for v in slide._element.xpath("//@r:embed | //@r:id | //@r:link"))


def recolor_icon(ctx, slide, shape, fill: Any) -> None:
    """`format_shape` の `fill: {color}` をアイコンの色替えとして扱う（IC-3）。SVG の塗りと PNG 代替を指定色へ書き換える。

    - 対象は `add_icon` で入れたアイコンだけ（呼び出し側の `format_shape` が `is_comp_icon` で絞る。人間の画像・`add_svg` の SVG は
      `format_shape` の通常の拒否＝理由に「色を変えられるのはアイコンだけ」と添える）
    - 受けるのは `{"color": #RRGGBB かテーマ色}` だけ（透明度・グラデーション・none は SVG の塗りに当たらないので拒否）。
      テーマ色は `add_icon` と同じく**この時点の RGB**に固定する
    - SVG part は他の図形と共有されうる（同じ中身は 1 つの part）。**part を書き換えず**、新しい中身の part へ付け替える
      （前の part・PNG は他から参照されなくなったら関係ごと外す＝パッケージに残骸を残さない）
    """
    if not (isinstance(fill, dict) and set(fill) == {"color"}):
        raise OperationError(
            "アイコンの色替えは fill に {\"color\": #RRGGBB かテーマ色} だけを書けます（none・グラデーション・transparency は SVG の塗りに当たらないため使えません）"
        )
    rgb = resolve_rgb(slide, fill["color"])
    name = shape.name[len("comp-icon "):]
    blip = shape._element.find(".//" + qn("a:blip"))
    svg_blip = blip.find(".//{%s}svgBlip" % svgpic.ASVG_NS)
    png_rid, svg_rid = blip.get(qn("r:embed")), svg_blip.get(qn("r:embed"))
    try:
        svg_text = slide.part.related_part(svg_rid).blob.decode("utf-8")
        new_svg_text = icons.recolor_svg(svg_text, rgb)
        old_png = slide.part.related_part(png_rid).blob
    except (KeyError, UnicodeDecodeError, icons.IconError) as exc:
        logger.warning("アイコン %s の色を変えられません: %s: %s", name, type(exc).__name__, exc)
        raise OperationError(f"アイコン「{name}」の SVG を読めないため色を変えられません（{exc}）。delete_shape して add_icon し直してください") from exc
    new_svg = new_svg_text.encode("utf-8")
    try:
        new_png = icons.recolor_png(old_png, rgb)
    except icons.IconError as exc:   # PNG 代替を塗り直せない → 新しい SVG から作り直す（縮退。ログを残す）
        logger.warning("アイコン %s の PNG 代替を塗り直せなかったので SVG から作ります: %s", name, exc)
        new_png = _png_alternative(ctx, new_svg, f"アイコン {name}")

    new_svg_rid = slide.part.relate_to(svgpic._svg_part(slide, new_svg), RT.IMAGE)
    _, new_png_rid = slide.part.get_or_add_image_part(io.BytesIO(new_png))
    svg_blip.set(qn("r:embed"), new_svg_rid)
    blip.set(qn("r:embed"), new_png_rid)
    for old in {svg_rid, png_rid} - {new_svg_rid, new_png_rid}:
        if not _rid_in_use(slide, old):
            slide.part.drop_rel(old)


def _op_add_svg(ctx, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    try:
        info = svgcheck.validate_svg(op["svg"])
    except svgcheck.SvgError as exc:
        raise OperationError("svg が使えません: " + str(exc)) from exc
    svg = op["svg"].encode("utf-8")
    left, top, width, height = _frame_and_fit(ctx, op["box"], info.aspect, default_w=None, square_when_no_h=False)
    png = _png_alternative(ctx, svg, "SVG")
    pic = svgpic.embed_svg_picture(slide, svg, png, left, top, width, height, "comp-svg")
    pic.name = f"comp-svg {pic.shape_id}"
    _register_ref(ctx, op, slide, pic)


# ---------------------------------------------------------------------------
# 登録
# ---------------------------------------------------------------------------

_MAKES = {"ref"}

register_action("add_connector", {"slide", "begin", "end"}, {"type", "line"} | _MAKES, check=_check_add_connector, apply=_op_add_connector)
register_action("update_connector", {"slide", "shape"}, {"begin", "end", "type", "line"}, check=_check_update_connector, apply=_op_update_connector)
register_action("add_icon", {"slide", "icon", "box"}, {"color"} | _MAKES, check=_check_add_icon, apply=_op_add_icon)
register_action("add_svg", {"slide", "svg", "box"}, _MAKES, check=_check_add_svg, apply=_op_add_svg)
GEOMETRY_HOOKS.append(reattach_connectors)
