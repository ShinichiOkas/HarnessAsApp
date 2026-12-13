"""図解の機械点検（SLD-52・sprint slide-figures-gestalt-20261019）。**LLM を呼ばない**。座標と書式だけから測る。

はみ出し（`overflow`）と同じ経路で LLM に返す（`chat._overflow_followup`）。ここは**純関数**（`check_presentation`）で、
ディスクも LLM も触らない。警告は `{code, slide, slide_no, shape, shapes, message, …}`（`message` は人に見せる文面で「N 枚目の図形 …」。slide_id は `slide` に持つ）。

## 点検（6 つ。探針 round1 で実際に起きた順）

| code | 何を見るか |
|---|---|
| `title_intrusion` | 図形・コネクタが題の座席（title／center_title）の矩形に食い込む |
| `connector_crosses_shape` | コネクタ（線）が、端点でない文字つき図形・アイコンの上を通る |
| `text_overlap` | 文字を持つ図形どうし（アイコン＝`comp-icon` の画像とラベルを含む）の重なり |
| `conclusion_repeats_title` | 帯（`design.band`、無ければ下部の結論文）が題と同じことを言っている（文字 2-gram） |
| `small_text_in_large_box` | 大きな箱に小さな文字（箱の高さに対する size が小さすぎる） |
| `diagram_without_icons` | 図解（図形 3 個以上）なのにアイコンが 0 個 |
| `title_wraps` | 題（title／center_title の座席）の文字が 2 行以上に折り返す見積り（`text_region` と同じ行数の見積り。SLD-57） |

## 閾値の根拠

各定数の横に書いた。実測は `.pair-agent/assurance/slide-figures-gestalt-20261019.md`（探針 round1 の 10 枚）。
座標はすべて **pt**（スライド左上が原点）。

## 除外（誤検出を避ける）

- 重なり（点検 3）: **背面の面が前面の要素を完全に含む**重ね（面の上に載せる）は除く（アイコンは面とみなさない）。方向がある
  （後ろが前を含むときだけ除く。前の箱が後ろのアイコンを覆うのは警告）。線の貫通は、端点の図形（接続している図形）と、
  端点の図形を含む面（例: 筐体）も除く
- 画像との重なりを見るのは **add_icon のアイコン（図形名が `comp-icon`）だけ**。add_image の写真・add_svg の図に文字の図形が
  重なっても警告しない（写真の上のバッジなど、意図した装飾のため）
- プレースホルダ（題・フッター・スライド番号・日付）は点検 2・3・5・6 の対象外。点検 1 は題の座席そのものを基準にする
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import unicodedata
from dataclasses import dataclass, field

from lxml import etree
from pptx.oxml.ns import qn

from . import connectors, fontcheck, model

logger = logging.getLogger("comp_slide_app.deck.figurecheck")

EMU_PER_PT = 12700

# ---- 閾値（根拠は設計保証。変えるなら round1 の 10 枚で測り直す）-------------------------------------------------
TITLE_TOL_PT = 8.0            # 題の矩形をこの分だけ縮めて食い込みを見る（A-2・A-5 は題の下端から 0.7%≒3.8pt 内側に接するだけ＝食い込みではない）
CROSS_INSET_PT = 2.0          # 障害物の矩形をこの分だけ縮める（線が辺に触れるだけの接続を貫通と数えない）
CROSS_MIN_PT = 4.0            # 縮めた矩形の中を線が通る長さの下限（掠るだけは数えない）
OVERLAP_MIN_RATIO = 0.10      # 文字を持つ図形どうしの重なり: 小さいほうの面積に対する重なりの割合の下限
OVERLAP_MIN_DEPTH_PT = 5.0    # 同: 重なりの浅いほうの辺の長さの下限（B-2 のラベルと箱は 0.5%≒2.7pt 触れるだけ）
CONTAIN_TOL_PT = 2.0          # 「完全に含む」の許容
BAND_MIN_Y_RATIO = 0.75       # 帯の候補（design.band が無いとき）: 箱の上端がスライドの高さのここ以降
REPEAT_MIN = 0.35             # 題と帯の 2-gram の重なり（小さいほうに対する割合）の下限
REPEAT_MIN_GRAMS = 6          # 2-gram が少なすぎる文（題か帯が 7 字未満）は判定しない
FILL_MIN = 0.30               # 文字ブロックの高さ / 箱の高さ の下限（1 行のラベルで 30〜40% が目安）
BIG_BOX_MIN_PT = 50.0         # この高さ未満の箱は「大きな箱」とみなさない
DIAGRAM_MIN_SHAPES = 3        # 図解とみなす図形（autoshape）の数
MAX_PER_CODE = 8              # 1 枚あたり 1 code で返す件数の上限（LLM に見せる量を絞る）

CODES = ("title_intrusion", "connector_crosses_shape", "text_overlap", "conclusion_repeats_title",
         "small_text_in_large_box", "diagram_without_icons", "title_wraps")

LINE_FACTOR = 1.2             # 行送り（size に対する倍率）
DEFAULT_TEXT_PT = 18.0        # size が明示されていない文字の見積りに使う大きさ（文字の領域の見積り）
DEFAULT_TITLE_PT = 44.0       # 題の size が明示されず、レイアウト・マスターからも読めないときの見積り
TITLE_TEXT_TOL_PT = 2.0       # 題の文字の下端（見積り）からの許容。座席の矩形より文字が下にはみ出すときだけ効く（R2-4: 2 行に折り返した「防ぐ」）
TEXT_OVERLAP_MIN_RATIO = 0.05  # 文字・アイコンの領域どうしの重なり: 後ろの領域に対する割合の下限（面の上の文字・アイコンの重なり）
TEXT_OVERLAP_MIN_DEPTH_PT = 1.5  # 同: 重なりの浅いほうの辺の下限
_SAMPLES = 14    # 曲線コネクタの 1 区間あたりの標本数


@dataclass
class Item:
    id: int
    kind: str                      # autoshape / textbox / picture / connector / placeholder / other
    x0: float
    y0: float
    x1: float
    y1: float
    z: int
    text: str = ""
    paras: list = field(default_factory=list)   # [(text, size_pt | None)]
    icon: bool = False
    ph: str = ""                                # title / center_title / footer … （プレースホルダのときだけ）
    wrap: bool = True
    margins: tuple = (7.2, 7.2)
    aligns: list = field(default_factory=list)  # 段落ごとの水平揃え（l / ctr / r / j。無ければ ""）
    anchor: str = ""                            # 縦の位置（t / ctr / b。読めなければ ""）
    margins_v: tuple = (3.6, 3.6)
    filled: bool = False                        # 塗りがあり、後ろの図形を隠す（autoshape で noFill でない／塗りを明示した textbox）
    default_size: float | None = None           # size が明示されないときの見積り（題はレイアウト・マスターから）
    path: list = field(default_factory=list)    # コネクタの折れ線 [(x, y), …]（pt）
    ends: tuple = (None, None)                  # 接続している図形 id（始点・終点）
    prst: str = ""                              # 形（`a:prstGeom@prst`。autoshape だけ。無ければ ""＝矩形とみなす）
    adj: dict = field(default_factory=dict)     # 形の調整値（`a:avLst` の gd。{"adj": 50000, …}）
    frame: tuple = ()                           # 図形の枠そのもの (x0, y0, x1, y1)。テキストボックスは y1 を文字の下端までに縮めるので、枠の高さはここに残す（SLD-57 の機械の仕上げ）

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    def label(self) -> str:
        t = " ".join(self.text.split())
        if not t:
            return "（アイコン）" if self.icon else ""
        return f"「{t[:14]}{'…' if len(t) > 14 else ''}」"


# ---------------------------------------------------------------------------
# 取り出し
# ---------------------------------------------------------------------------

def _pt(v) -> float:
    return float(v) / EMU_PER_PT


def _tf_point(tf, x: float, y: float) -> tuple[float, float]:
    ox, oy, cx0, cy0, sx, sy = tf
    return ox + (x - cx0) * sx, oy + (y - cy0) * sy


def _adj(geom, name: str, default: float) -> float:
    if geom is not None:
        for gd in geom.iter(qn("a:gd")):
            if gd.get("name") == name:
                m = re.match(r"val\s+(-?\d+)", gd.get("fmla") or "")
                if m:
                    return int(m.group(1)) / 100000.0
    return default


def _local_polyline(prst: str, w: float, h: float, geom) -> list[tuple[float, float]]:
    """コネクタの形（局所座標。(0,0)=始点側・(w,h)=終点側）の折れ線。曲線は標本で近似する。"""
    if prst.startswith("bentConnector"):
        n = prst[len("bentConnector"):]
        a1, a2, a3 = _adj(geom, "adj1", 0.5), _adj(geom, "adj2", 0.5), _adj(geom, "adj3", 0.5)
        if n == "2":
            return [(0, 0), (w, 0), (w, h)]
        if n == "4":
            x1, y2 = w * a1, h * a2
            return [(0, 0), (x1, 0), (x1, y2), (w, y2), (w, h)]
        if n == "5":
            x1, y2, x3 = w * a1, h * a2, w * a3
            return [(0, 0), (x1, 0), (x1, y2), (x3, y2), (x3, h), (w, h)]
        x1 = w * a1
        return [(0, 0), (x1, 0), (x1, h), (w, h)]
    if prst.startswith("curvedConnector"):
        def bez(p0, c1, c2, p3):
            out = []
            for i in range(_SAMPLES + 1):
                t = i / _SAMPLES
                a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3
                out.append((a * p0[0] + b * c1[0] + c * c2[0] + d * p3[0], a * p0[1] + b * c1[1] + c * c2[1] + d * p3[1]))
            return out
        if prst.endswith("2"):
            return bez((0, 0), (w / 2, 0), (w, h / 2), (w, h))
        x2 = w * _adj(geom, "adj1", 0.5)
        x1, x3 = x2 / 2, (w + x2) / 2
        return bez((0, 0), (x1, 0), (x2, h / 4), (x2, h / 2)) + bez((x2, h / 2), (x2, h * 3 / 4), (x3, h), (w, h))[1:]
    return [(0, 0), (w, h)]       # line / straightConnector1


def _connector_path(el, tf) -> list[tuple[float, float]]:
    """コネクタの経路（スライド座標の pt）。xfrm（off・ext・rot・flip）と形（prst・adj）から組み立てる。"""
    t = connectors.read_xfrm(el)
    if t is None:
        return []
    sp_pr = el.find(qn("p:spPr"))
    geom = sp_pr.find(qn("a:prstGeom")) if sp_pr is not None else None
    prst = geom.get("prst", "line") if geom is not None else "line"
    (ox, oy), (cx, cy) = t["off"], t["ext"]
    pts = []
    for px, py in _local_polyline(prst, float(cx), float(cy), geom):
        u, v = px - cx / 2, py - cy / 2
        if t["flipH"]:
            u = -u
        if t["flipV"]:
            v = -v
        ru, rv = connectors._rotate(u, v, t["rot"])
        x, y = ox + cx / 2 + ru, oy + cy / 2 + rv
        if tf is not None:
            x, y = _tf_point(tf, x, y)
        pts.append((_pt(x), _pt(y)))
    return pts


def _run_size(run) -> float | None:
    """run の size（pt）。XML を直接読む（`run.font` は空の `a:rPr` を足してしまい、読むだけのつもりが XML を変える）。"""
    rpr = run._r.find(qn("a:rPr"))
    sz = rpr.get("sz") if rpr is not None else None
    return int(sz) / 100.0 if sz and sz.isdigit() else None


def _paragraphs(shape) -> list:
    out = []
    for p in shape.text_frame.paragraphs:
        text = p.text.replace("\x0b", "\n")
        sizes = [sz for sz in (_run_size(r) for r in p.runs) if sz]
        out.append((text, max(sizes) if sizes else None))
    return out


# ---------------------------------------------------------------------------
# 形ごとの文字の矩形（SLD-57 差し戻し 1）
# ---------------------------------------------------------------------------
# PowerPoint は文字を図形の枠ではなく、形の定義（ECMA-376 Part 1 presetShapeDefinitions.xml）の `<a:rect>`＝文字の矩形に
# 流し込む。くの字（chevron）なら左右の切り欠き（≒ 高さ × adj）の分だけ内側になる。枠から余白を引いただけの見積りでは、
# 本番で「くの字の中で 1〜2 字ごとに折り返す」を見落とした（受入 R5-1）。表に無い形は今までどおり枠そのもの。
_K45 = 0.70711           # cos 45°（楕円の文字の矩形は中心から半径 × cos45°）
_RR = 0.29289            # 1 − cos 45°（角丸の文字の矩形は丸みの半径 × これだけ内側）


def _pin(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def text_inset(it: Item) -> tuple[float, float, float, float]:
    """形の文字の矩形が枠からどれだけ内側か (左, 上, 右, 下)（pt）。表に無い形・矩形は 0。

    式は presetShapeDefinitions の gdLst と `<a:rect>`（adj は `a:avLst` に書いてあればその値、無ければ既定）。
    hexagon だけは近似（左右の頂点の内側＝x1。実際の il より少し内側＝安全側）。
    """
    p, w, h = it.prst, it.w, it.h
    if not p or p == "rect" or w <= 0 or h <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    ss = min(w, h)
    adj = it.adj or {}

    def a(name: str, default: float, lo: float = 0.0, hi: float = 100000.0) -> float:
        return _pin(float(adj.get(name, default)), lo, hi)

    if p in ("roundRect", "flowChartAlternateProcess"):
        r = ss * (a("adj", 16667, 0, 50000) if p == "roundRect" else 16667) / 100000 * _RR
        return (r, r, r, r)
    if p in ("ellipse", "flowChartConnector"):
        dx, dy = w / 2 * (1 - _K45), h / 2 * (1 - _K45)
        return (dx, dy, dx, dy)
    if p in ("diamond", "flowChartDecision"):
        return (w / 4, h / 4, w / 4, h / 4)
    if p == "triangle":
        x = a("adj", 50000)
        return (w * x / 200000, h / 2, w - w * (x + 100000) / 200000, 0.0)
    if p == "chevron":
        x1 = ss * a("adj", 50000, 0, 100000 * w / ss) / 100000
        return (x1, 0.0, x1, 0.0) if w - 2 * x1 > 0 else (0.0, 0.0, 0.0, 0.0)
    if p == "homePlate":
        dx1 = ss * a("adj", 50000, 0, 100000 * w / ss) / 100000
        return (0.0, 0.0, dx1 / 2, 0.0)          # ir = (x1 + r) / 2、x1 = r − dx1
    if p == "hexagon":
        x1 = ss * a("adj", 25000, 0, 50000 * w / ss) / 100000
        return (x1, 0.0, x1, 0.0)
    if p == "octagon":
        il = ss * a("adj", 29289, 0, 50000) / 100000 / 2
        return (il, il, il, il)
    if p == "can":
        y1 = ss * a("adj", 25000, 0, 50000 * h / ss) / 200000
        return (0.0, 2 * y1, 0.0, y1)
    if p == "cloud":
        return (w * 2977 / 21600, h * 3262 / 21600, w - w * 17087 / 21600, h - h * 17337 / 21600)
    if p == "flowChartTerminator":
        return (w * 1018 / 21600, h * 3163 / 21600, w - w * 20582 / 21600, h - h * 18437 / 21600)
    if p == "flowChartDocument":
        return (0.0, 0.0, 0.0, h - h * 17322 / 21600)
    if p == "flowChartPredefinedProcess":
        return (w / 8, 0.0, w / 8, 0.0)
    if p == "flowChartManualInput":
        return (0.0, h / 5, 0.0, 0.0)
    if p in ("flowChartPreparation", "flowChartInputOutput"):
        return (w / 5, 0.0, w / 5, 0.0)
    return (0.0, 0.0, 0.0, 0.0)


def text_margins(it: Item) -> tuple[float, float, float, float]:
    """文字が使える範囲の枠からの距離 (左, 上, 右, 下)＝形の文字の矩形の内側＋文字枠の余白（pt）。"""
    il, it_, ir, ib = text_inset(it)
    return (il + it.margins[0], it_ + it.margins_v[0], ir + it.margins[1], ib + it.margins_v[1])


def _block_height(it: Item) -> float | None:
    """文字ブロックの高さの見積り（行数 × size × 行送り 1.2）。size が 1 つも明示されていなければ None。"""
    known = [sz for _, sz in it.paras if sz]
    if not known:
        return None
    ml, _, mr, _ = text_margins(it)
    avail = max(1.0, it.w - ml - mr)
    total = 0.0
    for text, size in it.paras:
        size = size or max(known)
        lines = sum(1 if not it.wrap else _line_count(size, line, avail) for line in text.split("\n"))
        total += size * lines * LINE_FACTOR
    return total


def _line_count(size: float, line: str, avail: float) -> int:
    """1 行（改行を含まない）を幅 `avail` に流したときの行数。1 字ずつ詰め、次の字が入らなければ折り返す（和文の折り返し）。

    字の途中では折り返せないので、幅の比（`ceil(幅 / avail)`）より多くなることがある（SLD-57 差し戻し 1: 幅 69pt に 24pt は
    1 行 2 字＝7 字で 4 行。比なら 3 行と見積もってしまう）。1 字も入らない幅でも 1 行に 1 字。欧文の単語の折り返し・禁則は見ない。"""
    n, cur = 1, 0.0
    for ch in line:
        cw = size * (0.55 if ord(ch) < 256 else 1.0)
        if cur > 0 and cur + cw > avail + 1e-6:
            n += 1
            cur = cw
        else:
            cur += cw
    return n


def _char_width(size: float, text: str) -> float:
    return sum(size * (0.55 if ord(ch) < 256 else 1.0) for ch in text)


def _rows(it: Item) -> list[tuple[float, float, str, int]]:
    """改行で分けた 1 行ずつの見積り [(幅, 高さ, 揃え, 折り返した行数)]（`text_region` と `title_wraps` が同じ見積りを使う）。

    全角は size、半角は size×0.55 の幅。size が無ければ既定（題はレイアウト・マスターから）。折り返しなし（wrap=False）は 1 行。
    """
    known = [sz for _, sz in it.paras if sz]
    base = max(known) if known else (it.default_size or DEFAULT_TEXT_PT)
    ml, _, mr, _ = text_margins(it)           # 形の文字の矩形（くの字の切り欠きなど）も差し引く
    avail = max(1.0, it.w - ml - mr)
    rows = []
    for i, (text, size) in enumerate(it.paras):
        size = size or base
        algn = (it.aligns[i] if i < len(it.aligns) else "") or ("ctr" if it.kind == "autoshape" else "l")
        for line in (text.split("\n") if text else [""]):
            width = _char_width(size, line)
            n = 1 if not it.wrap else _line_count(size, line, avail)
            rows.append((min(width, avail) if n == 1 else avail, size * n * LINE_FACTOR, algn, n))
    return rows


def wrapped_lines(it: Item) -> tuple[int, int]:
    """(見積りの行数, 改行で分けた行数)。前者が後者より多ければ、どこかの行が折り返している。文字が無ければ (0, 0)。"""
    if not it.text:
        return 0, 0
    rows = _rows(it)
    return sum(r[3] for r in rows), len(rows)


def text_region(it: Item) -> tuple[float, float, float, float] | None:
    """文字が実際に占める領域（x0, y0, x1, y1。pt）の見積り。文字が無ければ None。

    行数（折り返し・改行）・size（無ければ既定）・水平揃え・縦の位置・余白から見積もる。全角は size、半角は size×0.55 の幅。
    箱より大きくなるとき（はみ出し）は箱の外へ延びる（中央揃えなら両側へ）。
    """
    if not it.text:
        return None
    ml, mt, mr, mb = text_margins(it)        # 形の文字の矩形＋余白
    rows = _rows(it)             # [(幅, 高さ, 揃え, 行数)]
    blk = sum(r[1] for r in rows)
    if not blk:
        return None
    anchor = it.anchor or ("ctr" if it.kind == "autoshape" else "t")
    if anchor == "ctr":
        y0 = (it.y0 + mt + it.y1 - mb) / 2 - blk / 2
    elif anchor == "b":
        y0 = it.y1 - mb - blk
    else:
        y0 = it.y0 + mt
    xs0, xs1 = [], []
    for width, _, algn, _n in rows:
        if algn == "ctr":
            cx = (it.x0 + ml + it.x1 - mr) / 2
            xs0.append(cx - width / 2)
            xs1.append(cx + width / 2)
        elif algn == "r":
            xs0.append(it.x1 - mr - width)
            xs1.append(it.x1 - mr)
        else:
            xs0.append(it.x0 + ml)
            xs1.append(it.x0 + ml + width)
    return (min(xs0), y0, max(xs1), y0 + blk)


def _rect_overlap(a: tuple, b: tuple) -> tuple[float, float]:
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    return (ix, iy) if ix > 0 and iy > 0 else (0.0, 0.0)


def content_rect(it: Item) -> tuple | None:
    """図形の「中身」の領域: アイコンはその矩形、文字つきの図形は文字の領域。"""
    if it.icon:
        return (it.x0, it.y0, it.x1, it.y1)
    return text_region(it)


def cover_rect(it: Item) -> tuple | None:
    """その図形が前面にあるとき、後ろのものを隠す領域: アイコン・塗りのある図形はその矩形、塗りの無い文字は文字の領域。"""
    if it.icon or it.filled:
        return (it.x0, it.y0, it.x1, it.y1)
    return text_region(it)


_FILL_TAGS = ("a:solidFill", "a:gradFill", "a:blipFill", "a:pattFill")


def _is_filled(shape, kind: str) -> bool:
    sp_pr = shape._element.find(qn("p:spPr"))
    if sp_pr is not None:
        if sp_pr.find(qn("a:noFill")) is not None:
            return False
        if any(sp_pr.find(qn(t)) is not None for t in _FILL_TAGS):
            return True
    return kind == "autoshape"        # 塗りを書いていない autoshape はスタイルの塗りが付く。テキストボックスは塗り無し


def _anchor_of(tfr) -> str:
    try:
        a = tfr.vertical_anchor
    except Exception:
        return ""
    return {"TOP": "t", "MIDDLE": "ctr", "BOTTOM": "b"}.get(getattr(a, "name", ""), "")


def _aligns_of(shape) -> list:
    out = []
    for p in shape.text_frame.paragraphs:
        ppr = p._p.find(qn("a:pPr"))
        out.append((ppr.get("algn") if ppr is not None else "") or "")
    return out


def _title_defaults(shape, master_style: str = "p:titleStyle") -> tuple[float | None, str]:
    """題の座席の size・縦の位置の既定（スライド → レイアウトの座席 → マスターの題の座席・titleStyle の順に辿る）。読めなければ (None, "")。

    題以外の座席（副題・本文。SLD-57 の機械の仕上げだけが読む）は `master_style="p:bodyStyle"` で最後にマスターの本文の既定を見る。"""
    size, anchor = None, ""
    try:
        chain = [shape]
        slide = shape.part.slide
        layout = slide.slide_layout
        idx = shape.placeholder_format.idx
        chain += [ph for ph in layout.placeholders if ph.placeholder_format.idx == idx]
        master = layout.slide_master
        chain += [ph for ph in master.placeholders if ph.placeholder_format.type == shape.placeholder_format.type]
        for sh in chain:
            el = sh._element
            if not anchor:
                bp = el.find(".//" + qn("a:bodyPr"))
                anchor = (bp.get("anchor") or "") if bp is not None else ""
            if size is None:
                d = el.find(".//" + qn("a:lstStyle") + "/" + qn("a:lvl1pPr") + "/" + qn("a:defRPr"))
                if d is not None and (d.get("sz") or "").isdigit():
                    size = int(d.get("sz")) / 100.0
        if size is None:
            d = master._element.find(".//" + qn(master_style) + "/" + qn("a:lvl1pPr") + "/" + qn("a:defRPr"))
            if d is not None and (d.get("sz") or "").isdigit():
                size = int(d.get("sz")) / 100.0
    except Exception as exc:
        logger.debug("図の点検: 題の既定の size・位置を読めません（既定値で見積もります）: %s: %s", type(exc).__name__, exc)
    return size, {"t": "t", "ctr": "ctr", "b": "b"}.get(anchor, "")


def _shrink_textbox(it: Item, tfr) -> None:
    """テキストボックスは枠が文字より大きいことが多い（高さを余分に取る）。上揃えなら、枠の下端を文字ブロックの下端までに縮めて重なりを見る。"""
    try:
        anchor = tfr.vertical_anchor
    except Exception:
        anchor = None
    if anchor is not None and getattr(anchor, "name", "") != "TOP":
        return
    blk = _block_height(it)
    if blk is None:
        return
    it.y1 = min(it.y1, it.y0 + _pt(tfr.margin_top) + blk + _pt(tfr.margin_bottom))


_FOOTER_PHS = ("footer", "date", "slide_number")


def _geometry(shape) -> tuple[str, dict]:
    """(形の名前, 調整値)。`a:prstGeom` が無い（custGeom など）なら ("", {})＝矩形とみなす。"""
    sp_pr = shape._element.find(qn("p:spPr"))
    g = sp_pr.find(qn("a:prstGeom")) if sp_pr is not None else None
    if g is None:
        return "", {}
    adj = {}
    for gd in g.iter(qn("a:gd")):
        f = (gd.get("fmla") or "").split()
        if len(f) == 2 and f[0] == "val":
            try:
                adj[gd.get("name")] = float(f[1])
            except ValueError:
                pass
    return g.get("prst") or "", adj


def _collect(shapes, items: list, counter: list, tf=None, *, text_placeholders: bool = False) -> None:
    """図形を `Item` にする（描画順）。点検は題の座席だけを座席として読む。`text_placeholders=True`（SLD-57 の機械の仕上げ）は
    副題・本文の座席も読む（フッター・日付・番号は読まない）。"""
    for shape in shapes:
        try:
            kind = model.shape_kind(shape)
            if kind == "group":
                _collect(shape.shapes, items, counter, model._group_transform(shape, tf or model._IDENTITY), text_placeholders=text_placeholders)
                continue
            counter[0] += 1
            z = counter[0]
            if kind == "connector":
                path = _connector_path(shape._element, tf)
                if not path:
                    continue
                xs, ys = [p[0] for p in path], [p[1] for p in path]
                (b, e) = connectors.connections(shape._element)
                items.append(Item(shape.shape_id, "connector", min(xs), min(ys), max(xs), max(ys), z, path=path,
                                  ends=(b[0] if b else None, e[0] if e else None)))
                continue
            ph = ""
            if kind == "placeholder":     # 点検の対象は題の座席だけ。座席の位置はレイアウトまで辿るので、題以外は読まない（毎ターン全スライドを点検する費用）
                try:
                    ph = shape.placeholder_format.type.name.lower()
                except Exception:
                    ph = ""
                if ph not in ("title", "center_title") and not (text_placeholders and ph and ph not in _FOOTER_PHS):
                    continue
            if shape.left is None or shape.top is None or shape.width is None or shape.height is None:
                continue
            x, y, w, h = shape.left, shape.top, shape.width, shape.height
            if tf is not None:
                ox, oy, cx0, cy0, sx, sy = tf
                x, y, w, h = ox + (x - cx0) * sx, oy + (y - cy0) * sy, w * sx, h * sy
            it = Item(shape.shape_id, kind, _pt(x), _pt(y), _pt(x + w), _pt(y + h), z)
            it.frame = (it.x0, it.y0, it.x1, it.y1)
            it.ph = ph
            if kind == "picture":
                it.icon = (shape.name or "").startswith("comp-icon ") and bool(shape._element.xpath('.//*[local-name()="svgBlip"]'))
            if kind in ("placeholder", "textbox", "autoshape") and shape.has_text_frame:
                it.paras = _paragraphs(shape)
                it.text = "\n".join(t for t, _ in it.paras).strip()
                tfr = shape.text_frame
                it.wrap = tfr.word_wrap is not False
                it.margins = (_pt(tfr.margin_left), _pt(tfr.margin_right))
                it.margins_v = (_pt(tfr.margin_top), _pt(tfr.margin_bottom))
                it.aligns = _aligns_of(shape)
                it.anchor = _anchor_of(tfr)
                if ph in ("title", "center_title"):
                    it.default_size, ph_anchor = _title_defaults(shape)
                    it.default_size = it.default_size or DEFAULT_TITLE_PT
                    it.anchor = it.anchor or ph_anchor or "ctr"
                    it.aligns = [a or "ctr" for a in it.aligns]
                elif ph:
                    it.default_size, ph_anchor = _title_defaults(shape, "p:bodyStyle")
                    it.anchor = it.anchor or ph_anchor
                it.filled = _is_filled(shape, kind) if kind != "placeholder" else False
                if kind == "textbox":
                    _shrink_textbox(it, tfr)
            elif kind in ("textbox", "autoshape"):
                it.filled = _is_filled(shape, kind)
            if kind == "autoshape":
                it.prst, it.adj = _geometry(shape)
            items.append(it)
        except Exception as exc:     # 1 つの図形が読めなくても点検全体を止めない（その図形は点検しない）
            logger.warning("図の点検: 図形 %s を読めません（その図形は点検しません）: %s: %s", getattr(shape, "shape_id", "?"), type(exc).__name__, exc)


# ---------------------------------------------------------------------------
# 幾何
# ---------------------------------------------------------------------------

def _overlap(a: Item, b: Item) -> tuple[float, float]:
    """矩形どうしの重なりの (幅, 高さ)。重ならなければ (0, 0)。"""
    ix = min(a.x1, b.x1) - max(a.x0, b.x0)
    iy = min(a.y1, b.y1) - max(a.y0, b.y0)
    return (ix, iy) if ix > 0 and iy > 0 else (0.0, 0.0)


def _contains(outer: Item, inner: Item, tol: float = CONTAIN_TOL_PT) -> bool:
    return (outer.x0 <= inner.x0 + tol and outer.y0 <= inner.y0 + tol
            and outer.x1 >= inner.x1 - tol and outer.y1 >= inner.y1 - tol)


def _clip_len(p: tuple, q: tuple, rect: tuple) -> float:
    """線分 pq が矩形 (x0, y0, x1, y1) の内側を通る長さ（Liang-Barsky）。"""
    x0, y0, x1, y1 = rect
    dx, dy = q[0] - p[0], q[1] - p[1]
    t0, t1 = 0.0, 1.0
    for pp, qq in ((-dx, p[0] - x0), (dx, x1 - p[0]), (-dy, p[1] - y0), (dy, y1 - p[1])):
        if pp == 0:
            if qq < 0:
                return 0.0
            continue
        r = qq / pp
        if pp < 0:
            if r > t1:
                return 0.0
            t0 = max(t0, r)
        else:
            if r < t0:
                return 0.0
            t1 = min(t1, r)
    return max(0.0, (t1 - t0)) * math.hypot(dx, dy)


def _path_in_rect(path: list, rect: tuple) -> float:
    return sum(_clip_len(path[i], path[i + 1], rect) for i in range(len(path) - 1))


def _shrunk(it: Item, d: float) -> tuple:
    return (it.x0 + d, it.y0 + d, it.x1 - d, it.y1 - d)


# ---------------------------------------------------------------------------
# 題と帯（点検 4）
# ---------------------------------------------------------------------------

def _grams(text: str) -> set[str]:
    s = re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").lower())
    return {s[i:i + 2] for i in range(len(s) - 1)}


def gram_overlap(title: str, band: str) -> tuple[float, int]:
    """(小さいほうの 2-gram 集合に対する共通部分の割合, 小さいほうの 2-gram の数)。"""
    a, b = _grams(title), _grams(band)
    n = min(len(a), len(b))
    return (len(a & b) / n if n else 0.0), n


def _as_text(v) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return " ".join(_as_text(x) for x in v)
    if isinstance(v, dict):
        return _as_text(v.get("text") or v.get("message") or list(v.values()))
    return "" if v is None else str(v)


def _band_item(items: list[Item], slide_h: float) -> Item | None:
    """下端の結論文: 箱の上端が高さの `BAND_MIN_Y_RATIO` 以降にある文字つきの図形のうち、size が最大（同じなら文字数が多い）もの。"""
    cands = [i for i in items if i.kind in ("textbox", "autoshape") and i.text and i.y0 >= slide_h * BAND_MIN_Y_RATIO]
    if not cands:
        return None
    return max(cands, key=lambda i: (max([s for _, s in i.paras if s] or [0]), len(i.text)))


# ---------------------------------------------------------------------------
# 点検の本体
# ---------------------------------------------------------------------------

def _content_overlap(back: Item, front: Item) -> float | None:
    """後ろの図形の中身（アイコン・文字の領域）が、前の図形に隠される・重なる割合。重ならなければ None。

    面の上に載せる重ね（背面が前面を完全に含む）でも、背面に**文字がある**なら、その文字の領域と前面（アイコン・塗りのある図形・文字の領域）が重なれば
    警告にする（R2-1: 箱の文字にアイコンが重なる／R2-3: アイコンが文字を隠す）。面に文字が無い・前面が文字の外なら重ならない。
    アイコンが後ろでも、前の塗りのある図形・文字がアイコンを隠せば警告（R2-4: 人物アイコンに箱が載る）。
    """
    inner, cover = content_rect(back), cover_rect(front)
    if inner is None or cover is None:
        return None
    ix, iy = _rect_overlap(inner, cover)
    if not ix or min(ix, iy) < TEXT_OVERLAP_MIN_DEPTH_PT:
        return None
    area = max(1.0, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    ratio = ix * iy / area
    return ratio if ratio >= TEXT_OVERLAP_MIN_RATIO else None


def _finding(code: str, slide_id: int, slide_no: int | None, shapes: list[int], message: str, **extra) -> dict:
    return {"code": code, "slide": slide_id, "slide_no": slide_no, "shape": shapes[0] if shapes else None,
            "shapes": list(shapes), "message": message, **extra}


def _where(slide_id: int, slide_no: int | None) -> str:
    """人に見せる文面の宛先。slide_id は出さない（本文の注記に slide_id を出さない規約。slide_id は構造の `slide` に残る。LLM への指示では `describe_figure_finding` が足す）。"""
    return f"{slide_no} 枚目" if slide_no else "このスライド"


def check_slide(items: list[Item], slide_id: int, slide_no: int | None, slide_w: float, slide_h: float, design: dict | None = None) -> list[dict]:
    """1 枚の点検。`items` は `_collect` の結果（描画順＝z 順）。"""
    where = _where(slide_id, slide_no)
    out: list[dict] = []
    flat = [i for i in items if i.kind != "placeholder"]
    titles = [i for i in items if i.kind == "placeholder" and i.ph in ("title", "center_title")]

    # 1. 題の座席への食い込み
    for t in titles:
        seat = (t.x0 + TITLE_TOL_PT, t.y0 + TITLE_TOL_PT, t.x1 - TITLE_TOL_PT, t.y1 - TITLE_TOL_PT)
        region = text_region(t)         # 題が折り返して座席より下へはみ出すときは、文字の下端まで（R2-4 の 2 行目「防ぐ」）
        text_bottom = region[3] if region else t.y1
        if region and text_bottom - TITLE_TEXT_TOL_PT > seat[3]:
            seat = (seat[0], seat[1], seat[2], text_bottom - TITLE_TEXT_TOL_PT)
        if seat[2] <= seat[0] or seat[3] <= seat[1]:
            continue
        for it in flat:
            if _contains(it, t):       # 題を含む面（背景の帯など）の上に題があるのは食い込みではない
                continue
            if it.kind == "connector":
                inside = _path_in_rect(it.path, seat) >= CROSS_MIN_PT
            else:
                inside = _overlap(it, Item(0, "", *seat, 0))[0] > 0
            if inside:
                out.append(_finding(
                    "title_intrusion", slide_id, slide_no, [it.id],
                    f"{where}の図形 {it.id}{it.label()}が題の領域（上から {t.y0 / slide_h * 100:.0f}〜{max(t.y1, text_bottom) / slide_h * 100:.0f}%）に食い込んでいます。"
                    f"題の下端（{max(t.y1, text_bottom) / slide_h * 100:.0f}%）より下へ動かす・縮める（題が折り返して座席を超えるなら題を短くする。コネクタなら結ぶ図形か経路の type を変える）",
                    title_shape=t.id, title_text_bottom=round(text_bottom / slide_h * 100, 1)))

    # 2. コネクタが端点でない図形の上を通る
    by_id = {i.id: i for i in items}
    obstacles = [i for i in flat if i.kind != "connector" and (i.text or i.icon)]
    for c in (i for i in flat if i.kind == "connector"):
        ends = [by_id[e] for e in c.ends if e in by_id]
        for ob in obstacles:
            if ob.id in c.ends or any(_contains(ob, e) and ob is not e for e in ends):
                continue
            if _path_in_rect(c.path, _shrunk(ob, CROSS_INSET_PT)) >= CROSS_MIN_PT:
                out.append(_finding(
                    "connector_crosses_shape", slide_id, slide_no, [c.id, ob.id],
                    f"{where}のコネクタ {c.id} が図形 {ob.id}{ob.label()}の上を通っています（端点の図形ではありません）。"
                    "結ぶ図形・site を変える／type を elbow か curved にして経路を変える／図形を動かして避ける",
                    crossed=ob.id))

    # 3. 文字を持つ図形どうし（とアイコン）の重なり
    texty = [i for i in flat if i.kind in ("textbox", "autoshape") and i.text]
    pool = texty + [i for i in flat if i.icon]
    for ai in range(len(pool)):
        for bi in range(ai + 1, len(pool)):
            a, b = pool[ai], pool[bi]
            if a.icon and b.icon:
                continue
            back, front = (a, b) if a.z < b.z else (b, a)
            on_surface = not back.icon and _contains(back, front)     # 面の上に載せる（背面が前面を完全に含む）。アイコンは面ではない（その上の文字は重なり）
            ix, iy = _overlap(a, b)
            ratio = ix * iy / max(1.0, min(a.w * a.h, b.w * b.h)) if ix else 0.0
            box_hit = bool(ix) and not on_surface and ratio >= OVERLAP_MIN_RATIO and min(ix, iy) >= OVERLAP_MIN_DEPTH_PT
            hidden = None if box_hit else _content_overlap(back, front)
            if not box_hit and hidden is None:
                continue
            if hidden is not None:
                ratio = hidden
            icon = a if a.icon else (b if b.icon else None)
            tip = ("アイコンはラベルの上か横に、重ならない位置へ（box をずらす）" if icon else "box をずらすか大きさを変えて重ならないようにする")
            out.append(_finding(
                "text_overlap", slide_id, slide_no, [a.id, b.id],
                f"{where}の図形 {a.id}{a.label()} と 図形 {b.id}{b.label()} が重なっています"
                f"（{'後ろの文字・アイコンの領域の' if hidden is not None else '小さいほうの'} {ratio * 100:.0f}%）。{tip}",
                overlap=round(ratio, 2), basis="content" if hidden is not None else "box"))

    # 4. 題と帯が同じことを言っている
    title_text = " ".join(t.text for t in titles if t.text)
    band_text, band_shape = "", None
    if design and _as_text(design.get("band")).strip():
        band_text = _as_text(design.get("band")).strip()
    else:
        bi_ = _band_item(flat, slide_h)
        if bi_ is not None:
            band_text, band_shape = bi_.text, bi_.id
    if title_text and band_text:
        ratio, n = gram_overlap(title_text, band_text)
        if n >= REPEAT_MIN_GRAMS and ratio >= REPEAT_MIN:
            out.append(_finding(
                "conclusion_repeats_title", slide_id, slide_no, [band_shape] if band_shape else [],
                f"{where}の帯{('（図形 ' + str(band_shape) + '）') if band_shape else '（design.band）'}が題とほぼ同じことを言っています"
                f"（文字 2-gram の重なり {ratio * 100:.0f}%）。帯は題の言い換えにせず、「題 → だから → 帯」とつないで 1 つの意味になる"
                "別の内容（題の結果・意味・次の一手）にする",
                overlap=round(ratio, 2)))

    # 5. 大きな箱に小さな文字
    for it in flat:
        if it.kind != "autoshape" or not it.text or it.h < BIG_BOX_MIN_PT:
            continue
        if any(o is not it and o.kind in ("autoshape", "textbox") and o.z > it.z and _contains(it, o) for o in flat):
            continue                          # 他の図形を含む面（囲み）の見出しは、箱ではなく見出し。点検しない
        known = [s for _, s in it.paras if s]
        if not known:                           # size が明示されていない（継承）。測れない
            logger.debug("図の点検: 図形 %s は size が明示されていないので文字の大きさを測りません", it.id)
            continue
        block = (_block_height(it) or 0.0) / LINE_FACTOR
        ratio = block / it.h
        if ratio < FILL_MIN:
            size = max(known)
            lo, hi = FILL_MIN * it.h, 0.4 * it.h
            out.append(_finding(
                "small_text_in_large_box", slide_id, slide_no, [it.id],
                f"{where}の図形 {it.id}{it.label()}は箱の高さ {it.h:.0f}pt に対して文字が小さすぎます（size {size:g}pt は箱の {size / it.h * 100:.0f}%・"
                f"文字ブロックで {ratio * 100:.0f}%）。1 行のラベルなら箱の高さの 30〜40%（この箱で {lo:.0f}〜{hi:.0f}pt）にし、要所は bold にする",
                size=size, ratio=round(ratio, 2)))

    # 6. 図解なのにアイコンが 0 個
    shapes_n = _diagram_shapes(flat)
    if shapes_n >= DIAGRAM_MIN_SHAPES and not any(i.icon for i in flat):
        out.append(_finding(
            "diagram_without_icons", slide_id, slide_no, [],
            f"{where}は図解（図形 {shapes_n} 個）なのにアイコンが 1 つもありません。主体・道具・成果物・場所などの名詞のノードに add_icon で"
            "アイコンを置く（ラベルと重ならない位置に）", shape_count=shapes_n))

    # 7. 題の折り返し（SLD-57）: 題の文字が 2 行以上に折り返す見積り。改行で分けた行は数えない（意図した改行）
    for t in titles:
        lines, explicit = wrapped_lines(t)
        if lines > explicit:
            known = [s for _, s in t.paras if s]
            size = max(known) if known else (t.default_size or DEFAULT_TITLE_PT)
            out.append(_finding(
                "title_wraps", slide_id, slide_no, [t.id],
                f"{where}の題が {lines} 行に折り返しています（見積り・size {size:g}pt）。題は 1 行に収める"
                "（短くする・言い切りを保って語を削る。size を下げるなら min_font_pt.title まで）",
                lines=lines, size=size))

    # 1 code あたりの件数を絞る（LLM に見せる量）
    kept: list[dict] = []
    per: dict[str, int] = {}
    for f in out:
        per[f["code"]] = per.get(f["code"], 0) + 1
        if per[f["code"]] <= MAX_PER_CODE:
            kept.append(f)
    if len(kept) != len(out):
        logger.info("図の点検: %s は件数が多いので code ごとに %d 件までに絞りました（%d → %d）", where, MAX_PER_CODE, len(out), len(kept))
    return kept


def _diagram_shapes(items: list[Item]) -> int:
    """図解の判定に数える図形の数（autoshape。プレースホルダ・コネクタ・テキストボックス・画像は数えない。グループは展開済み）。"""
    return sum(1 for i in items if i.kind == "autoshape")


def diagram_slide_ids(prs, slide_ids=None) -> list[int]:
    """`slide_ids`（省略で全スライド）のうち**図解のスライド**（点検 6 と同じ判定: autoshape が `DIAGRAM_MIN_SHAPES` 個以上）の slide_id。

    見て直す（SLD-53）の対象を決める。読めないスライドは図解とみなさない（ログ）。
    """
    want = None if slide_ids is None else {int(s) for s in slide_ids}
    out: list[int] = []
    for slide in prs.slides:
        if want is not None and slide.slide_id not in want:
            continue
        try:
            items: list[Item] = []
            _collect(slide.shapes, items, [0])
            if _diagram_shapes(items) >= DIAGRAM_MIN_SHAPES:
                out.append(slide.slide_id)
        except Exception as exc:
            logger.warning("図解かどうかを判定できません（図解とみなしません）slide=%s: %s: %s", slide.slide_id, type(exc).__name__, exc)
    return out


_CACHE: dict = {}
_CACHE_MAX = 512


def _slide_key(slide, no: int, design: dict | None, slide_w: float, slide_h: float) -> str:
    """点検結果の鍵: スライドの XML・何枚目か・design・スライドの大きさ。同じなら同じ結果（状態 JSON は 1 ターンに何度も作られる）。"""
    h = hashlib.sha1(etree.tostring(slide._element, method="c14n", exclusive=True))
    try:      # 題の座席の位置はレイアウト（とマスター）から継承される
        h.update(etree.tostring(slide.slide_layout._element, method="c14n", exclusive=True))
    except Exception:
        h.update(b"no-layout")
    h.update(json.dumps([no, design or {}, slide_w, slide_h], sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"))
    return h.hexdigest()


def check_presentation(prs, designs: dict | None = None, slide_ids=None) -> list[dict]:
    """`slide_ids`（省略で全スライド）を点検する。`designs` は {slide_id: design}。点検 1 枚の失敗は他へ波及させない（ログ）。

    スライドの中身が同じなら前の結果を使う（プロセス内の小さなキャッシュ。毎ターン全スライドを点検する費用を抑える）。
    """
    want = None if slide_ids is None else {int(s) for s in slide_ids}
    slide_w, slide_h = _pt(prs.slide_width), _pt(prs.slide_height)
    out: list[dict] = []
    for no, slide in enumerate(prs.slides, start=1):
        if want is not None and slide.slide_id not in want:
            continue
        try:
            design = (designs or {}).get(slide.slide_id)
            key = _slide_key(slide, no, design, slide_w, slide_h)
            found = _CACHE.get(key)
            if found is None:
                items: list[Item] = []
                _collect(slide.shapes, items, [0])
                found = check_slide(items, slide.slide_id, no, slide_w, slide_h, design)
                if len(_CACHE) >= _CACHE_MAX:
                    _CACHE.pop(next(iter(_CACHE)))
                _CACHE[key] = found
            out += [dict(f) for f in found]
        except Exception as exc:
            logger.warning("図の点検: スライド %s（%d 枚目）を点検できません（点検しません）: %s: %s", slide.slide_id, no, type(exc).__name__, exc)
    return out


# ---------------------------------------------------------------------------
# 型の札と中身（SLD-57 後半 差し戻し 1）: design.type の型に要る要素がスライドにあるか（事実だけ。判定は layouts）
# ---------------------------------------------------------------------------

RETURN_TOL_PT = 5.0            # 「戻り」とみなす逆向きの最小の距離（pt。線の太さ・接続点のずれを除く。⚠ AI 判断）
BIG_NUMBER_RATIO = 1.8         # 大きな数字: 本文の下限の何倍以上の size か（親の指示）
_DIGIT = re.compile(r"[0-9０-９]")
_PLUS = ("+", "＋")
_FACTS_CACHE: dict = {}


def _is_return_autoshape(prst: str) -> bool:
    """戻り・回転を表す矢印の形（circularArrow・uturnArrow・curved*Arrow など）。"""
    p = (prst or "").lower().replace("_", "")
    return "circulararrow" in p or p == "uturnarrow" or (p.startswith("curved") and p.endswith("arrow"))


def _connector_prsts(shapes, out: dict) -> None:
    for shape in shapes:
        try:
            kind = model.shape_kind(shape)
            if kind == "group":
                _connector_prsts(shape.shapes, out)
            elif kind == "connector":
                sp_pr = shape._element.find(qn("p:spPr"))
                geom = sp_pr.find(qn("a:prstGeom")) if sp_pr is not None else None
                out[shape.shape_id] = geom.get("prst", "line") if geom is not None else "line"
        except Exception:
            continue


def _same_line(a: Item, b: Item) -> bool:
    """2 つの図形が同じ並び（横の行＝縦の範囲が重なる・縦の列＝横の範囲が重なる）にあるか。"""
    return min(a.y1, b.y1) > max(a.y0, b.y0) or min(a.x1, b.x1) > max(a.x0, b.x0)


def slide_layout_facts(slide, slide_w: float) -> dict:
    """1 枚の事実: `chart`・`table`（あるか）・`return`（戻りがあるか）・`big_number`（大きな数字の文字）・`plus`（「＋」だけの図形）。"""
    items: list[Item] = []
    _collect(slide.shapes, items, [0])
    kinds = {model.shape_kind(s) for s in _walk(slide.shapes)}
    prsts: dict = {}
    _connector_prsts(slide.shapes, prsts)
    by_id = {it.id: it for it in items if it.kind != "connector"}
    cxns = [it for it in items if it.kind == "connector" and len(it.path) >= 2]
    dx = sum(abs(c.path[-1][0] - c.path[0][0]) for c in cxns)
    dy = sum(abs(c.path[-1][1] - c.path[0][1]) for c in cxns)
    axis = 0 if dx >= dy else 1          # 流れの向き（コネクタの向きの合計が大きい軸。横＝0・縦＝1）
    ret = any(_is_return_autoshape(it.prst) for it in items if it.kind == "autoshape")
    for c in cxns:
        if c.path[-1][axis] < c.path[0][axis] - RETURN_TOL_PT:
            ret = True
        a, b = (by_id.get(e) for e in c.ends)
        if prsts.get(c.id, "").lower().startswith("curved") and a and b and a is not b and _same_line(a, b):
            ret = True
    floor = float(fontcheck.min_font_pt(slide_w)["body"])
    big = False
    for it in items:
        if it.kind not in ("autoshape", "textbox", "placeholder") or it.ph in ("title", "center_title"):
            continue
        for text, size in it.paras:
            sz = size or it.default_size
            if sz and sz >= floor * BIG_NUMBER_RATIO and _DIGIT.search(text or ""):
                big = True
    plus = any(it.text.strip() in _PLUS for it in items if it.kind in ("autoshape", "textbox"))
    return {"chart": "chart" in kinds, "table": "table" in kinds, "return": ret, "big_number": big, "plus": plus}


def _walk(shapes):
    for shape in shapes:
        yield shape
        try:
            if model.shape_kind(shape) == "group":
                yield from _walk(shape.shapes)
        except Exception:
            continue


def layout_facts(prs, slide_ids) -> dict[int, dict]:
    """`slide_ids` の各スライドの事実（`slide_layout_facts`）。読めないスライドは載せない（ログ。点検しない）。中身が同じなら前の結果を使う。"""
    want = {int(s) for s in slide_ids or []}
    if not want:
        return {}
    slide_w = _pt(prs.slide_width)
    out: dict[int, dict] = {}
    for no, slide in enumerate(prs.slides, start=1):
        if slide.slide_id not in want:
            continue
        try:
            key = "facts:" + _slide_key(slide, no, None, slide_w, _pt(prs.slide_height))
            facts = _FACTS_CACHE.get(key)
            if facts is None:
                facts = slide_layout_facts(slide, slide_w)
                if len(_FACTS_CACHE) >= _CACHE_MAX:
                    _FACTS_CACHE.pop(next(iter(_FACTS_CACHE)))
                _FACTS_CACHE[key] = facts
            out[slide.slide_id] = dict(facts)
        except Exception as exc:
            logger.warning("型の中身の点検: スライド %s（%d 枚目）を読めません（点検しません）: %s: %s", slide.slide_id, no, type(exc).__name__, exc)
    return out
