"""コネクタの幾何・XML・状態の読み戻し（仕様 §20.4.4・§20.5 V-5・V-12）。Presentation を知らない（要素と数だけ）。

## 接続点

`site` は**論理の番号**で、**0 = 上・1 = 左・2 = 下・3 = 右**（探針 P4: 矩形・角丸四角で実測）。図形ごとに PowerPoint が持つ
実際の接続点の番号（`a:stCxn@idx`）は形で違う（楕円は 8 点で 1 番が左上、六角形は 6 点で上下の中点が無い等。
実測は `cxn_sites.py`＝`tools/gen_cxn_sites.py` が PowerPoint から作った表）。論理の番号は表の中で**目標の位置（辺の中点）に最も近い点**に
当てる（同距離は右側の点・それも同じなら小さい番号）。**中点の接続点が無い形**（六角形の上下など）は最も近い頂点に付く。表に無い形・接続点が 0 個の形は
矩形の 4 点で近似する。右側の点を選ぶのは、六角形の上下の頂点で、上下に並べた図形が同じ側の頂点同士で結ばれるようにするため。

## 配置

コネクタの `a:xfrm`（off・ext・rot・flipH・flipV）と `a:prstGeom` は、始点・終点の座標から**ここで組み立てる**
（python-pptx の `begin_connect` は回転を扱えない）。カギ線・曲線は、始点の接続点が上下なら**縦から出る**ように 90°／270° 回して書く
（PowerPoint は保存された形のまま描く。回さないと下の辺から横へ出てしまう）。始点と終点の向きが同じ軸なら 3 区間（`bentConnector3`・
`curvedConnector3`）、違えば 2 区間（`…Connector2`）。
"""
from __future__ import annotations

import math
from typing import Any

from lxml import etree
from pptx.oxml.ns import qn

from . import fmt
from .cxn_sites import SITES

SITE_NAMES = {"top": 0, "left": 1, "bottom": 2, "right": 3}
_LOGICAL_POINTS = ((0.5, 0.0), (0.0, 0.5), (0.5, 1.0), (1.0, 0.5))
_RECT_SITES = _LOGICAL_POINTS
_VERTICAL = (0, 2)   # 論理番号の上・下

STRAIGHT_PRST = ("line", "straightConnector1")
CXN_SP_ORDER = fmt._ranks(("a:cxnSpLocks",), ("a:stCxn",), ("a:endCxn",), ("a:extLst",))


# ---------------------------------------------------------------------------
# 接続点の表
# ---------------------------------------------------------------------------

def sites_of(prst: str | None) -> tuple[tuple[float, float], ...]:
    """形の接続点の位置（枠に対する比率）。表に無い形・接続点が 0 個の形は矩形の 4 点。"""
    pts = SITES.get(prst or "")
    return pts if pts else _RECT_SITES


def has_exact_sites(prst: str | None) -> bool:
    return bool(SITES.get(prst or ""))


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def actual_idx(prst: str | None, logical: int) -> int:
    """論理の番号（0 上・1 左・2 下・3 右）→ その形の実際の接続点の番号（辺の中点に最も近い点。同距離は右側の点・それも同じなら小さい番号）。"""
    pts = sites_of(prst)
    target = _LOGICAL_POINTS[logical]
    # 同距離なら右側の点（六角形の上の左右の頂点など。上下に並べた 2 つの図形で同じ側の頂点同士が結ばれ、斜めの線にならない）、さらに同じなら小さい番号
    best = min(range(len(pts)), key=lambda i: (round(_dist(pts[i], target), 6), -pts[i][0], i))
    return best


def logical_of(prst: str | None, idx: int) -> int:
    """実際の接続点の番号 → 論理の番号（その番号を選ぶ論理があればそれ、無ければ最も近い辺）。"""
    for logical in range(4):
        if actual_idx(prst, logical) == idx:
            return logical
    pts = sites_of(prst)
    if not (0 <= idx < len(pts)):
        return 0
    best, best_d = 0, math.inf
    for logical, target in enumerate(_LOGICAL_POINTS):
        d = _dist(pts[idx], target)
        if d < best_d - 1e-9:
            best, best_d = logical, d
    return best


def site_point(prst: str | None, geom: tuple[float, float, float, float], idx: int) -> tuple[float, float]:
    """接続点（実際の番号）のスライド座標（EMU）。回転した図形は回転前の枠で近似する（⚠ AI 判断・§20.4.4）。"""
    pts = sites_of(prst)
    fx, fy = pts[idx] if 0 <= idx < len(pts) else _RECT_SITES[0]
    left, top, width, height = geom
    return left + fx * width, top + fy * height


def axis_of_logical(logical: int) -> str:
    return "v" if logical in _VERTICAL else "h"


# ---------------------------------------------------------------------------
# 向き（auto の決め方）
# ---------------------------------------------------------------------------

def auto_logical(from_xy: tuple[float, float], to_xy: tuple[float, float]) -> int:
    """`from_xy`（その図形の中心）から `to_xy`（相手の中心・自由な点）を見たときの辺（論理）。
    横の差 ≧ 縦の差なら向かい合う左右、そうでなければ上下（§20.4.4）。"""
    dx, dy = to_xy[0] - from_xy[0], to_xy[1] - from_xy[1]
    if abs(dx) >= abs(dy):
        return 3 if dx >= 0 else 1
    return 2 if dy > 0 else 0


# ---------------------------------------------------------------------------
# 座標 ↔ xfrm
# ---------------------------------------------------------------------------

def family_of(prst: str | None) -> str:
    p = prst or ""
    if p.startswith("bentConnector"):
        return "elbow"
    if p.startswith("curvedConnector"):
        return "curved"
    return "straight"


def prst_for(family: str, begin_axis: str, end_axis: str, current: str | None = None) -> str:
    if family == "elbow":
        return "bentConnector3" if begin_axis == end_axis else "bentConnector2"
    if family == "curved":
        return "curvedConnector3" if begin_axis == end_axis else "curvedConnector2"
    return current if current in STRAIGHT_PRST else "line"


def _rotate(u: float, v: float, rot_deg: int) -> tuple[float, float]:
    """時計回り（y 下向き）に回す。"""
    t = math.radians(rot_deg)
    c, s = math.cos(t), math.sin(t)
    return u * c - v * s, u * s + v * c


def solve_xfrm(bx: float, by: float, ex: float, ey: float, family: str, first_axis: str) -> dict:
    """始点 (bx, by)・終点 (ex, ey)（EMU）を結ぶ `a:xfrm` の値 {off, ext, rot（度）, flipH, flipV}。

    ローカルの図形は (0,0)→(cx,cy) を結び、最初の区間は横。flip（ローカル）のあと rot（時計回り・中心のまわり）をかける。
    `first_axis` が縦なら 90°（または 270°）回して、始点から縦に出る形にする。直線は回さない。
    """
    dx, dy = ex - bx, ey - by
    cxm, cym = (bx + ex) / 2, (by + ey) / 2
    if family == "straight":
        rots = (0,)
    else:
        rots = (0, 180) if first_axis == "h" else (90, 270)
    for rot in rots:
        swap = rot in (90, 270)
        cx, cy = (abs(dy), abs(dx)) if swap else (abs(dx), abs(dy))
        for flip_h in (False, True):
            for flip_v in (False, True):
                u = (cx / 2) * (1 if flip_h else -1)
                v = (cy / 2) * (1 if flip_v else -1)
                ux, vy = _rotate(u, v, rot)    # ローカルの始点（中心からの差）→ スライドでの差
                if abs(ux + dx / 2) < 1e-3 and abs(vy + dy / 2) < 1e-3:
                    return {"off": (cxm - cx / 2, cym - cy / 2), "ext": (cx, cy), "rot": rot, "flipH": flip_h, "flipV": flip_v}
    raise ValueError("コネクタの向きを決められません")   # 到達しない（全組合せのどれかが必ず合う）


def _flag(v: str | None) -> bool:
    return v in ("1", "true")


def read_xfrm(el) -> dict | None:
    sp_pr = el.find(qn("p:spPr"))
    xfrm = sp_pr.find(qn("a:xfrm")) if sp_pr is not None else None
    if xfrm is None:
        return None
    off, ext = xfrm.find(qn("a:off")), xfrm.find(qn("a:ext"))
    if off is None or ext is None:
        return None
    return {
        "off": (int(off.get("x", "0")), int(off.get("y", "0"))),
        "ext": (int(ext.get("cx", "0")), int(ext.get("cy", "0"))),
        "rot": round((int(xfrm.get("rot", "0")) / 60000) % 360),
        "flipH": _flag(xfrm.get("flipH")), "flipV": _flag(xfrm.get("flipV")),
    }


def endpoints(el) -> tuple[float, float, float, float] | None:
    """コネクタの始点・終点（スライド座標の EMU）。`solve_xfrm` の逆。"""
    t = read_xfrm(el)
    if t is None:
        return None
    (ox, oy), (cx, cy) = t["off"], t["ext"]
    cxm, cym = ox + cx / 2, oy + cy / 2
    u = (cx / 2) * (1 if t["flipH"] else -1)
    v = (cy / 2) * (1 if t["flipV"] else -1)
    dx, dy = _rotate(u, v, t["rot"])
    return cxm + dx, cym + dy, cxm - dx, cym - dy


def first_axis_of(el) -> str:
    t = read_xfrm(el)
    return "v" if t is not None and t["rot"] in (90, 270) else "h"


_SIDE_DIR = ((0, -1), (-1, 0), (0, 1), (1, 0))   # 論理の番号 → 外向きの単位ベクトル（上・左・下・右）
BULGE_GAP = 228600       # 同じ側の接続点同士を結ぶとき、外側へ膨らませる量（18pt。PowerPoint 自身が C 字の線に使う値）
BULGE_MIN_SPAN = 12700   # 軸方向の幅の下限（1pt）。0 だと adj1（幅に対する割合）が効かず直線に潰れる


def bulge_plan(bx: float, by: float, ex: float, ey: float, side: int) -> tuple[float, float, int]:
    """同じ側（`side`＝論理の番号）の接続点同士を結ぶコの字の形: (終点 x, 終点 y, adj1)。

    中間の線を両端より外側へ `BULGE_GAP` 出す。軸方向の幅が `BULGE_MIN_SPAN` 未満なら終点を軸方向に動かして幅を確保する
    （幅 0 の形では adj1 が効かず直線になる。PowerPoint 自身も cx=12700 に大きな adj1 を書く）。
    adj1 は始点→終点の向きに沿った、始点からの割合（1/100000）。
    """
    dvx, dvy = _SIDE_DIR[side]
    pb = bx * dvx + by * dvy
    pe = ex * dvx + ey * dvy
    delta = pe - pb
    sign = 1 if delta >= 0 else -1
    span = abs(delta)
    if span < BULGE_MIN_SPAN:
        shift = sign * BULGE_MIN_SPAN - delta
        ex, ey = ex + dvx * shift, ey + dvy * shift
        pe = pb + sign * BULGE_MIN_SPAN
        span = BULGE_MIN_SPAN
    mid = max(pb, pe) + BULGE_GAP
    return ex, ey, round((mid - pb) * sign / span * 100000)


def write_xfrm(el, bx: float, by: float, ex: float, ey: float, family: str, begin_axis: str, end_axis: str,
               sides: tuple[int | None, int | None] | None = None) -> str:
    """`a:xfrm` と `a:prstGeom` を書く（調整値は既定に戻す）。書いた prst を返す。

    `sides`＝(始点・終点の論理の番号)。カギ線・曲線で両端が**同じ側**なら外側へ膨らむコの字にする（`bulge_plan`）。
    """
    adj1 = None
    if (sides and family != "straight" and begin_axis == end_axis
            and sides[0] is not None and sides[0] == sides[1]):
        ex, ey, adj1 = bulge_plan(bx, by, ex, ey, sides[0])
    t = solve_xfrm(bx, by, ex, ey, family, begin_axis)
    sp_pr = el.find(qn("p:spPr"))
    xfrm = sp_pr.find(qn("a:xfrm"))
    if xfrm is None:
        xfrm = etree.Element(qn("a:xfrm"))
        fmt.set_child(sp_pr, xfrm, fmt.SPPR_ORDER)
    for k in ("rot", "flipH", "flipV"):
        xfrm.attrib.pop(k, None)
    if t["rot"]:
        xfrm.set("rot", str(t["rot"] * 60000))
    if t["flipH"]:
        xfrm.set("flipH", "1")
    if t["flipV"]:
        xfrm.set("flipV", "1")
    off, ext = xfrm.find(qn("a:off")), xfrm.find(qn("a:ext"))
    if off is None:
        off = etree.SubElement(xfrm, qn("a:off"))
    if ext is None:
        ext = etree.SubElement(xfrm, qn("a:ext"))
    off.set("x", str(round(t["off"][0])))
    off.set("y", str(round(t["off"][1])))
    ext.set("cx", str(round(t["ext"][0])))
    ext.set("cy", str(round(t["ext"][1])))
    geom = sp_pr.find(qn("a:prstGeom"))
    prst = prst_for(family, begin_axis, end_axis, geom.get("prst") if geom is not None else None)
    if geom is None:
        geom = etree.Element(qn("a:prstGeom"))
        fmt.set_child(sp_pr, geom, fmt.SPPR_ORDER)
    geom.set("prst", prst)
    for av in geom.findall(qn("a:avLst")):
        geom.remove(av)
    av = etree.SubElement(geom, qn("a:avLst"))
    if adj1 is not None and prst in ("bentConnector3", "curvedConnector3"):
        gd = etree.SubElement(av, qn("a:gd"))
        gd.set("name", "adj1")
        gd.set("fmla", f"val {adj1}")
    return prst


# ---------------------------------------------------------------------------
# 接続の記録（a:stCxn / a:endCxn）
# ---------------------------------------------------------------------------

def _c_nv(el):
    return el.find(qn("p:nvCxnSpPr") + "/" + qn("p:cNvCxnSpPr"))


def connections(el) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    """((始点の図形 id, 接続点の実番号) | None, (終点の…) | None)。"""
    c = _c_nv(el)
    out: list = []
    for tag in ("a:stCxn", "a:endCxn"):
        e = c.find(qn(tag)) if c is not None else None
        if e is not None and (e.get("id") or "").isdigit() and (e.get("idx") or "").isdigit():
            out.append((int(e.get("id")), int(e.get("idx"))))
        else:
            out.append(None)
    return out[0], out[1]


def set_connection(el, which: str, shape_id: int | None, idx: int | None = None) -> None:
    """`which` は "begin"／"end"。`shape_id` が None なら接続を外す。"""
    tag = "a:stCxn" if which == "begin" else "a:endCxn"
    c = _c_nv(el)
    for e in c.findall(qn(tag)):
        c.remove(e)
    if shape_id is None:
        return
    e = etree.Element(qn(tag))
    e.set("id", str(shape_id))
    e.set("idx", str(idx))
    fmt.set_child(c, e, CXN_SP_ORDER)


def attached_connector_elements(root, shape_ids: set[int]) -> list:
    """`shape_ids` のどれかに接続しているコネクタ（`p:cxnSp`）。入れ子のグループの中も含む。"""
    out = []
    for el in root.iter(qn("p:cxnSp")):
        st, en = connections(el)
        if (st and st[0] in shape_ids) or (en and en[0] in shape_ids):
            out.append(el)
    return out


# ---------------------------------------------------------------------------
# 状態 JSON
# ---------------------------------------------------------------------------

def _prst_of_shape_id(root, shape_id: int) -> str | None:
    for c in root.iter(qn("p:cNvPr")):
        if c.get("id") == str(shape_id):
            sp = c.getparent().getparent()
            geom = sp.find(qn("p:spPr") + "/" + qn("a:prstGeom"))
            return geom.get("prst") if geom is not None else None
    return None


def read_state(el, slide_w: int, slide_h: int, *, line: Any = None, tf: tuple | None = None) -> dict | None:
    """状態 JSON の `connector`: {type, begin: {shape, site}|{x, y}, end: …, line?}。読めなければ None。
    `tf`（グループの子のとき）= (off.x, off.y, chOff.x, chOff.y, sx, sy)。自由な点をスライド座標の百分率に直す。"""
    ep = endpoints(el)
    if ep is None:
        return None
    sp_pr = el.find(qn("p:spPr"))
    geom = sp_pr.find(qn("a:prstGeom")) if sp_pr is not None else None
    root = el.getroottree().getroot()
    ends = []
    conns = connections(el)
    for i in range(2):
        c = conns[i]
        if c is not None:
            ends.append({"shape": c[0], "site": logical_of(_prst_of_shape_id(root, c[0]), c[1])})
        else:
            x, y = ep[2 * i], ep[2 * i + 1]
            if tf is not None:
                ox, oy, cx0, cy0, sx, sy = tf
                x, y = ox + (x - cx0) * sx, oy + (y - cy0) * sy
            ends.append({"x": round(x * 100 / slide_w, 1) if slide_w else 0.0,
                         "y": round(y * 100 / slide_h, 1) if slide_h else 0.0})
    d: dict = {"type": family_of(geom.get("prst") if geom is not None else None), "begin": ends[0], "end": ends[1]}
    if line is not None:
        d["line"] = line
    return d
