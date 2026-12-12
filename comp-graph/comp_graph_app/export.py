"""住み家への書き出し —— 開いている図を SVG・JSON にして、住み家の `exports/` へ置く。

ツール `comp_graph_export_home(kind)` の中身（MCP 公開 `@app.tool`）。

- **任意のパスを受けない。** 引数は `kind`（`svg`／`json`）だけ。置き場は現在の住み家（`BoardSnapshot.home`）の下の
  **`exports/`** で、ファイル名は開いている文書の名前から作る（区切り・`..`・ドライブ・制御文字は落とす）。
- 書き込みは `app.home.write_export(filename, data)` 経由で行う。
- SVG は頁の自前の書き出し（`graph-page.js` の `buildGraphSvg`）を Python へ移した物。
  枠は `layout.estimate_size` の推定（自動整列と同じ大きさ）を使う。
"""

from __future__ import annotations

import inspect
import logging
import math
import re
from html import escape
from pathlib import Path
from typing import Any

from . import board as B
from .layout import CARD_CHARS_PER_LINE, CARD_DESC_LINES_MAX, CARD_LINE_HEIGHT, estimate_size

log = logging.getLogger("comp_graph.export")

KINDS = ("svg", "json")
EXPORT_DIR = "exports"
DEFAULT_NAME = "graph"
NAME_MAX = 80
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)

# 頁の `EXPORT_COLORS`／データ色表（comp-canvas-kit.js の DATA_COLORS）／定数（C）と同じ値
BACKGROUND = "#ffffff"
ARROW = "#94a3b8"
LABEL_TEXT = "#64748b"
LABEL_BG = "rgba(255, 255, 255, 0.95)"
CARD_RULE = "rgba(0, 0, 0, 0.08)"
CARD_MUTED = "#526577"
NODE_BACKGROUND = "#ffffff"
NODE_TEXT = "#1e293b"
EDGE_COLOR = "#94a3b8"
DEFAULT_BORDER = "#cbd5e1"
TYPE_BORDER = {
    "concept": "#94a3b8",
    "actor": "#93c5fd",
    "event": "#fca5a5",
    "interface": "#22d3ee",
    "boundary": "#fbbf24",
    "control": "#a78bfa",
    "entity": "#34d399",
    "usecase": "#fb923c",
    "component": "#38bdf8",
    "artifact": "#a3e635",
    "node": "#e879f9",
    "signal": "#fb7185",
    "class": "#818cf8",
}
NODE_BORDER_WIDTH = 1.5
EDGE_WIDTH = 2
NODE_RADIUS = 8
NAME_FONT_PX = 12
EDGE_LABEL_FONT_PX = 11
FONT = "sans-serif"
PAD = 40  # 外接矩形の外の余白（頁と同じ）


class ExportError(ValueError):
    """ツールの引数・状態が誤り（`tools.py` で `ToolRefused` に変換する）。"""


# ---- 小道具 ---------------------------------------------------------------------


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _f(v: float) -> str:
    """SVG の数。整数は整数で（差分が読める）。"""
    r = round(float(v), 2)
    return str(int(r)) if r == int(r) else str(r)


def _flag(v: Any) -> bool:
    return v is True or v == "true"


def _attr(v: Any) -> str:
    return escape(str(v), quote=True)


def _color(v: Any, default: str) -> str:
    return v if isinstance(v, str) and v.strip() else default


def _edge_color(e: dict[str, Any]) -> str:
    c = e.get("color")
    if isinstance(c, dict):
        c = c.get("color")
    return _color(c, EDGE_COLOR)


def _node_colors(n: dict[str, Any]) -> tuple[str, str, str]:
    """(背景, 枠, 文字)。頁の `normalizeNode` と同じ順序: 明示 > 種別の枠色 > 既定。"""
    bg = _color(n.get("backgroundColor") or n.get("fillcolor"), NODE_BACKGROUND)
    explicit = bool(
        n.get("backgroundColor") or n.get("fillcolor") or n.get("borderColor") or isinstance(n.get("color"), str)
    )
    border = n.get("borderColor") or (n.get("color") if isinstance(n.get("color"), str) else None)
    if not border and not explicit:
        border = TYPE_BORDER.get(n.get("type"))
    text = _color(n.get("textColor") or n.get("fontcolor"), NODE_TEXT)
    return bg, _color(border, DEFAULT_BORDER), text


# ---- 枠と線 ---------------------------------------------------------------------


def _frames(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for n in doc.get("nodes", []):
        if not isinstance(n, dict) or not isinstance(n.get("id"), str):
            continue
        w, h = estimate_size(n)
        cx = n["x"] if _num(n.get("x")) else 0.0
        cy = n["y"] if _num(n.get("y")) else 0.0
        card = bool(str(n.get("description") or "").strip())
        shape = "card" if card else (n.get("shape") or "box")
        out[n["id"]] = {"node": n, "cx": float(cx), "cy": float(cy), "w": w, "h": h, "shape": shape}
    return out


def _border_point(fr: dict[str, Any], tx: float, ty: float) -> tuple[float, float]:
    """枠の中心から (tx, ty) へ向かう線が枠に届く点。"""
    dx, dy = tx - fr["cx"], ty - fr["cy"]
    if dx == 0 and dy == 0:
        return fr["cx"], fr["cy"]
    hw, hh = fr["w"] / 2, fr["h"] / 2
    shape = fr["shape"]
    if shape in ("ellipse", "circle", "database"):
        k = 1 / math.sqrt((dx / hw) ** 2 + (dy / hh) ** 2)
    elif shape == "diamond":
        k = 1 / (abs(dx) / hw + abs(dy) / hh)
    else:
        k = min(hw / abs(dx) if dx else math.inf, hh / abs(dy) if dy else math.inf)
    k = min(k, 1.0)
    return fr["cx"] + dx * k, fr["cy"] + dy * k


def _frame_svg(fr: dict[str, Any]) -> list[str]:
    """枠（`shape: frame`）。塗りは `backgroundColor` を明示したときだけ（薄く）。題は左上。"""
    n = fr["node"]
    bg, border, text = _node_colors(n)
    bw = n.get("borderWidth") if _num(n.get("borderWidth")) and n.get("borderWidth") > 0 else NODE_BORDER_WIDTH
    x, y, w, h = fr["cx"] - fr["w"] / 2, fr["cy"] - fr["h"] / 2, fr["w"], fr["h"]
    fill = f'fill="{_attr(bg)}" fill-opacity="0.12"' if n.get("backgroundColor") else 'fill="none"'
    dash = ' stroke-dasharray="6,4"' if _flag(n.get("dashed")) else ""
    rx = NODE_RADIUS if _flag(n.get("rounded")) else 0
    out = [
        f'<rect x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" rx="{rx}" ry="{rx}" {fill} '
        f'stroke="{_attr(border)}" stroke-width="{_f(bw)}"{dash}/>'
    ]
    label = str(n.get("label") or "")
    if label:
        out.append(
            f'<text x="{_f(x + 14)}" y="{_f(y + 18)}" font-family="{FONT}" font-size="{NAME_FONT_PX + 2}" '
            f'fill="{_attr(text)}" dominant-baseline="middle">{escape(label.split(chr(10))[0])}</text>'
        )
    return out


def _wrap(text: str, width: int) -> list[str]:
    lines: list[str] = []
    for raw in str(text).split("\n"):
        raw = raw.rstrip()
        if not raw:
            lines.append("")
            continue
        for i in range(0, len(raw), width):
            lines.append(raw[i : i + width])
    return lines


# ---- SVG ------------------------------------------------------------------------


def build_svg(doc: dict[str, Any]) -> str:
    """図を SVG の文字列にする（純関数）。ノードが無くても有効な SVG（空の地）を返す。"""
    frames = _frames(doc)
    edges = [e for e in doc.get("edges", []) if isinstance(e, dict)]

    if frames:
        min_x = min(f["cx"] - f["w"] / 2 for f in frames.values())
        min_y = min(f["cy"] - f["h"] / 2 for f in frames.values())
        max_x = max(f["cx"] + f["w"] / 2 for f in frames.values())
        max_y = max(f["cy"] + f["h"] / 2 for f in frames.values())
    else:
        min_x = min_y = 0.0
        max_x = max_y = 100.0
    min_x -= PAD
    min_y -= PAD
    max_x += PAD
    max_y += PAD
    width, height = round(max_x - min_x), round(max_y - min_y)

    p: list[str] = []
    p.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="{_f(min_x)} {_f(min_y)} {width} {height}">'
    )
    p.append(f'<rect x="{_f(min_x)}" y="{_f(min_y)}" width="{width}" height="{height}" fill="{BACKGROUND}"/>')
    p.append(
        '<defs><marker id="ag-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{ARROW}"/></marker></defs>'
    )

    # 枠（入れ物）は線とノードの背面。題は左上
    for fr in frames.values():
        if fr["shape"] == "frame":
            p.extend(_frame_svg(fr))

    # エッジ（背面）
    for e in edges:
        a, b = frames.get(e.get("source")), frames.get(e.get("target"))
        if a is None or b is None:
            continue
        color = _edge_color(e)
        w = e.get("width") if _num(e.get("width")) and e.get("width") > 0 else EDGE_WIDTH
        dash = ' stroke-dasharray="6,4"' if _flag(e.get("dashes")) else ""
        arrows = e.get("arrows") if isinstance(e.get("arrows"), str) else "to"
        mark_end = ' marker-end="url(#ag-arrow)"' if re.search(r"\bto\b", arrows) else ""
        mark_start = ' marker-start="url(#ag-arrow)"' if re.search(r"\bfrom\b", arrows) else ""
        if a is b:  # 自己ループ: ノードの上に小さな輪
            x0, y0 = a["cx"] - a["w"] / 4, a["cy"] - a["h"] / 2
            x1 = a["cx"] + a["w"] / 4
            d = f"M{_f(x0)},{_f(y0)} C{_f(x0)},{_f(y0 - 40)} {_f(x1)},{_f(y0 - 40)} {_f(x1)},{_f(y0)}"
            mid = ((x0 + x1) / 2, y0 - 30)
        else:
            sx, sy = _border_point(a, b["cx"], b["cy"])
            tx, ty = _border_point(b, a["cx"], a["cy"])
            d = f"M{_f(sx)},{_f(sy)} L{_f(tx)},{_f(ty)}"
            mid = ((sx + tx) / 2, (sy + ty) / 2)
        p.append(
            f'<path d="{d}" fill="none" stroke="{_attr(color)}" stroke-width="{_f(w)}"{dash}{mark_start}{mark_end}/>'
        )
        label = str(e.get("label") or "")
        if label:
            ln = len(label)
            p.append(
                f'<rect x="{_f(mid[0] - ln * 3.2 - 4)}" y="{_f(mid[1] - 9)}" width="{_f(ln * 6.4 + 8)}" height="16" '
                f'rx="3" fill="{LABEL_BG}"/>'
            )
            p.append(
                f'<text x="{_f(mid[0])}" y="{_f(mid[1])}" font-family="{FONT}" font-size="{EDGE_LABEL_FONT_PX}" '
                f'fill="{LABEL_TEXT}" text-anchor="middle" dominant-baseline="middle">{escape(label)}</text>'
            )

    # ノード（前面）
    for _nid, fr in frames.items():
        if fr["shape"] == "frame":
            continue
        n = fr["node"]
        bg, border, text = _node_colors(n)
        bw = n.get("borderWidth") if _num(n.get("borderWidth")) and n.get("borderWidth") > 0 else NODE_BORDER_WIDTH
        dash = ' stroke-dasharray="6,4"' if _flag(n.get("dashed")) else ""
        paint = f'fill="{_attr(bg)}" stroke="{_attr(border)}" stroke-width="{_f(bw)}"{dash}'
        x, y, w, h = fr["cx"] - fr["w"] / 2, fr["cy"] - fr["h"] / 2, fr["w"], fr["h"]
        cx, cy = fr["cx"], fr["cy"]
        shape = fr["shape"]
        if shape == "database":
            ry = min(14.0, h / 4)
            p.append(
                f'<path d="M{_f(x)},{_f(y + ry)} A{_f(w / 2)},{_f(ry)} 0 0 1 {_f(x + w)},{_f(y + ry)} V{_f(y + h - ry)} '
                f'A{_f(w / 2)},{_f(ry)} 0 0 1 {_f(x)},{_f(y + h - ry)} Z" {paint}/>'
            )
            p.append(
                f'<path d="M{_f(x)},{_f(y + ry)} A{_f(w / 2)},{_f(ry)} 0 0 0 {_f(x + w)},{_f(y + ry)}" fill="none" '
                f'stroke="{_attr(border)}" stroke-width="{_f(bw)}"/>'
            )
        elif shape in ("ellipse", "circle"):
            p.append(f'<ellipse cx="{_f(cx)}" cy="{_f(cy)}" rx="{_f(w / 2)}" ry="{_f(h / 2)}" {paint}/>')
        elif shape == "document":
            k = min(16.0, w / 4, h / 4)
            p.append(
                f'<path d="M{_f(x)},{_f(y)} H{_f(x + w - k)} L{_f(x + w)},{_f(y + k)} V{_f(y + h)} H{_f(x)} Z" {paint}/>'
            )
            p.append(
                f'<path d="M{_f(x + w - k)},{_f(y)} V{_f(y + k)} H{_f(x + w)}" fill="none" '
                f'stroke="{_attr(border)}" stroke-width="{_f(bw)}"/>'
            )
        elif shape == "diamond":
            p.append(
                f'<polygon points="{_f(cx)},{_f(y)} {_f(x + w)},{_f(cy)} {_f(cx)},{_f(y + h)} {_f(x)},{_f(cy)}" {paint}/>'
            )
        else:
            rounded = _flag(n.get("rounded")) if n.get("rounded") is not None else shape in ("box", "card")
            rx = NODE_RADIUS if rounded else 0
            p.append(f'<rect x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{_f(h)}" rx="{rx}" ry="{rx}" {paint}/>')

        label_lines = str(n.get("label") or "").split("\n")
        if shape == "card":
            desc = list(_wrap(str(n.get("description") or "").strip(), CARD_CHARS_PER_LINE))[:CARD_DESC_LINES_MAX]
            line_h = CARD_LINE_HEIGHT
            top = y + 12 + line_h / 2
            for i, ln in enumerate(label_lines):
                p.append(
                    f'<text x="{_f(x + 12)}" y="{_f(top + i * line_h)}" font-family="{FONT}" font-size="{NAME_FONT_PX + 1}" '
                    f'font-weight="bold" fill="{_attr(text)}" dominant-baseline="middle">{escape(ln)}</text>'
                )
            ry = top + len(label_lines) * line_h - line_h / 2
            p.append(f'<line x1="{_f(x + 12)}" y1="{_f(ry)}" x2="{_f(x + w - 12)}" y2="{_f(ry)}" stroke="{CARD_RULE}"/>')
            for i, ln in enumerate(desc):
                p.append(
                    f'<text x="{_f(x + 12)}" y="{_f(ry + line_h / 2 + 2 + i * line_h)}" font-family="{FONT}" '
                    f'font-size="{NAME_FONT_PX}" fill="{CARD_MUTED}" dominant-baseline="middle" '
                    f'xml:space="preserve">{escape(ln)}</text>'
                )
        elif label_lines != [""]:
            line_h = 16
            start_y = cy - (len(label_lines) - 1) * line_h / 2
            spans = "".join(
                f'<tspan x="{_f(cx)}" y="{_f(start_y + i * line_h)}">{escape(ln)}</tspan>'
                for i, ln in enumerate(label_lines)
            )
            p.append(
                f'<text font-family="{FONT}" font-size="{NAME_FONT_PX}" fill="{_attr(text)}" text-anchor="middle" '
                f'dominant-baseline="middle">{spans}</text>'
            )

    p.append("</svg>")
    return "\n".join(p)


def build_json(doc: dict[str, Any]) -> str:
    """図の保存形（v2）のまま JSON の文字列に（`board.dump`）。"""
    return B.dump(doc).decode("utf-8")


# ---- 住み家への書き出し ----------------------------------------------------------


def safe_stem(name: Any) -> str:
    """文書の名前 → ファイル名の幹。区切り・ドライブの `:`・制御文字・予約文字を落とし、`..` や先頭の `.` は残さない。"""
    s = str(name or "")
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    s = s[:NAME_MAX].strip(" .")
    if not s or s.replace("_", "") == "":
        return DEFAULT_NAME
    if s.split(".")[0].upper() in _RESERVED:  # Windows の予約名（CON.svg なども書けない）
        s = "_" + s
    return s


def check_kind(kind: Any) -> str:
    k = "svg" if kind is None or kind == "" else kind
    if not isinstance(k, str) or k.strip().lower() not in KINDS:
        raise ExportError(f"kind は 'svg' か 'json' で指定してください（{kind!r}）。PNG は窓から人が書き出します。")
    return k.strip().lower()


async def export_home(app: Any, snap: Any, kind: str = "svg") -> dict[str, Any]:
    """開いている文書 `snap`（`BoardSnapshot`）を `kind` で住み家の `exports/` へ書く。

    `app.home.write_export(filename, data)` を使い、
    `{"ok": True, "path": str(path), "name": path.name, "kind": kind, "bytes": len(data)}` を返す。
    """
    if snap is None:
        raise ExportError("文書が開いていません。comp_graph_docs の open か new で開くか作ってください。")
    k = check_kind(kind)
    text = build_svg(snap.doc) if k == "svg" else build_json(snap.doc)
    data = text.encode("utf-8")
    filename = f"{safe_stem(snap.name)}.{k}"
    try:
        written = app.home.write_export(filename, data)
        if inspect.isawaitable(written):
            written = await written
        path = Path(written)
    except Exception as e:  # noqa: BLE001 — 理由は呼び手へ。ログにも残す
        log.warning("degraded: export_home %s (%s) failed (%s: %s)", k, filename, type(e).__name__, e)
        raise
    log.info("export_home: %s %s (%d bytes, rev %s)", k, path, len(data), snap.revision)
    return {
        "ok": True,
        "path": str(path),
        "name": path.name,
        "kind": k,
        "bytes": len(data),
    }
