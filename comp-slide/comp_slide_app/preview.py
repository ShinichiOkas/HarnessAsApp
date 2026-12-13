"""スライド PNG プレビューレンダラー（PowerPoint COM + Pure-Python Pillow フォールバック）。"""
from __future__ import annotations

import io
import logging
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.enum.dml import MSO_FILL
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn

from .deck import fileio

logger = logging.getLogger("comp_slide_app.preview")

__all__ = ["render_deck_previews"]

_SLIDE_PNG_RE = re.compile(r"^slide_(\d+)\.png$", re.IGNORECASE)

# 日本語対応フォントの探索順（Windows / 汎用）
_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\meiryo.ttc",
    r"C:\Windows\Fonts\YuGothM.ttc",
    r"C:\Windows\Fonts\YuGothR.ttc",
    r"C:\Windows\Fonts\msgothic.ttc",
    r"C:\Windows\Fonts\BIZ-UDGothicR.ttc",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
)
_BOLD_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\meiryob.ttc",
    r"C:\Windows\Fonts\YuGothB.ttc",
    r"C:\Windows\Fonts\meiryo.ttc",
    r"C:\Windows\Fonts\msgothic.ttc",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
)

_FONT_PATH_CACHE: dict[bool, str | None] = {}
_FONT_OBJ_CACHE: dict[tuple[bool, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def _find_font_path(bold: bool = False) -> str | None:
    if bold in _FONT_PATH_CACHE:
        return _FONT_PATH_CACHE[bold]
    candidates = _BOLD_FONT_CANDIDATES if bold else _FONT_CANDIDATES
    for path in candidates:
        if os.path.isfile(path):
            _FONT_PATH_CACHE[bold] = path
            return path
    _FONT_PATH_CACHE[bold] = None
    return None


def _get_font(size_px: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    px = max(8, min(144, int(round(size_px))))
    key = (bold, px)
    cached = _FONT_OBJ_CACHE.get(key)
    if cached is not None:
        return cached
    fpath = _find_font_path(bold=bold)
    if fpath:
        try:
            font = ImageFont.truetype(fpath, px)
            _FONT_OBJ_CACHE[key] = font
            return font
        except Exception:
            pass
    font = ImageFont.load_default()
    _FONT_OBJ_CACHE[key] = font
    return font


def _cleanup_stale_pngs(out_dir: Path, slide_count: int) -> None:
    """スライド数が減ったときに古い余分な `slide_*.png` を削除する。"""
    if not out_dir.is_dir():
        return
    for p in out_dir.iterdir():
        if not p.is_file():
            continue
        m = _SLIDE_PNG_RE.match(p.name)
        if m and int(m.group(1)) > slide_count:
            try:
                p.unlink()
            except OSError as exc:
                logger.warning("stale preview cleanup failed for %s: %s", p, exc)


def _choose_renderer(renderer: str) -> str:
    mode = (renderer or "auto").strip().lower()
    if mode in ("com", "pillow"):
        return mode
    env_renderer = os.environ.get("COMP_SLIDE_RENDERER", "").strip().lower()
    if env_renderer == "pillow":
        return "pillow"
    if os.environ.get("COMP_APP_UI", "").strip().lower() == "headless":
        return "pillow"
    if sys.platform != "win32":
        return "pillow"
    return "com"


# ---------------------------------------------------------------------------
# PowerPoint COM レンダラー (Windows)
# ---------------------------------------------------------------------------

def _render_com(
    pptx_path: Path,
    out_dir: Path,
    slide_numbers: list[int] | None,
    width: int,
    height: int,
) -> dict[str, Any]:
    import pythoncom
    import win32com.client

    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="comp_slide_com_"))
    tmp_pptx = tmp_dir / pptx_path.name
    shutil.copy2(pptx_path, tmp_pptx)

    pythoncom.CoInitialize()
    app = None
    pres = None
    try:
        app = win32com.client.DispatchEx("PowerPoint.Application")
        pres = app.Presentations.Open(str(tmp_pptx), True, False, False)
        total = int(pres.Slides.Count)
        targets = (
            [n for n in slide_numbers if 1 <= n <= total]
            if slide_numbers is not None
            else list(range(1, total + 1))
        )
        images: list[dict[str, Any]] = []
        for no in targets:
            filename = f"slide_{no:03d}.png"
            dest = out_dir / filename
            pres.Slides(no).Export(str(dest), "PNG", int(width), int(height))
            images.append({"no": no, "filename": filename, "path": str(dest)})
        _cleanup_stale_pngs(out_dir, total)
        return {"renderer": "com", "slide_count": total, "images": images}
    finally:
        if pres is not None:
            try:
                pres.Close()
            except Exception:
                pass
        if app is not None:
            try:
                app.Quit()
            except Exception:
                pass
        pythoncom.CoUninitialize()
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Pure-Python Pillow レンダラー
# ---------------------------------------------------------------------------

def _hex_to_rgb(hex_str: str | None) -> tuple[int, int, int] | None:
    if not hex_str or not isinstance(hex_str, str):
        return None
    s = hex_str.strip().lstrip("#")
    if len(s) != 6:
        return None
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return None


def _color_from_dml(color_format) -> tuple[int, int, int] | None:
    try:
        if color_format is None or color_format.type is None:
            return None
        rgb = color_format.rgb
        if rgb is not None:
            return (rgb[0], rgb[1], rgb[2])
    except Exception:
        pass
    return None


def _fill_rgb(fill) -> tuple[int, int, int] | None:
    try:
        if fill is None or fill.type is None:
            return None
        if fill.type == MSO_FILL.SOLID:
            return _color_from_dml(fill.fore_color)
        if fill.type == MSO_FILL.GRADIENT:
            stops = getattr(fill, "gradient_stops", None)
            if stops and len(stops) > 0:
                return _color_from_dml(stops[0].color)
    except Exception:
        pass
    return None


def _line_rgb(line) -> tuple[int, int, int] | None:
    try:
        if line is None or line.fill is None:
            return None
        if line.fill.type == MSO_FILL.SOLID:
            return _color_from_dml(line.color)
    except Exception:
        pass
    return None


def _slide_bg_rgb(slide) -> tuple[int, int, int]:
    for owner in (slide, getattr(slide, "slide_layout", None), getattr(getattr(slide, "slide_layout", None), "slide_master", None)):
        if owner is None:
            continue
        try:
            bg = owner.background
            if bg is not None and bg.fill is not None:
                c = _fill_rgb(bg.fill)
                if c is not None:
                    return c
        except Exception:
            pass
    return (255, 255, 255)


def _is_dark(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return (0.299 * r + 0.587 * g + 0.114 * b) < 128


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int]:
    if not text:
        return (0, 0)
    bbox = draw.textbbox((0, 0), text, font=font)
    return (max(0, bbox[2] - bbox[0]), max(0, bbox[3] - bbox[1]))


def _wrap_line(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    if not text:
        return [""]
    if max_w <= 20:
        return [text]
    lines: list[str] = []
    cur = ""
    for ch in text:
        cand = cur + ch
        w, _ = _measure_text(draw, cand, font)
        if w <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines or [""]


def _draw_text_frame(
    draw: ImageDraw.ImageDraw,
    tf,
    rect: tuple[int, int, int, int],
    scale_pt: float,
    default_fg: tuple[int, int, int],
    *,
    default_pt: float = 16.0,
) -> None:
    x0, y0, x1, y1 = rect
    pad_x = max(4, int(round(6 * scale_pt)))
    pad_y = max(3, int(round(4 * scale_pt)))
    avail_w = max(12, (x1 - x0) - pad_x * 2)
    avail_h = max(12, (y1 - y0) - pad_y * 2)

    rendered_lines: list[tuple[str, Any, tuple[int, int, int], Any, int]] = []
    for para in tf.paragraphs:
        raw_text = para.text or ""
        # 代表的なフォントサイズ・太字・色を先頭ランまたは段落から取得
        pt = default_pt
        bold = False
        fg = default_fg
        if para.font is not None:
            if para.font.size is not None:
                pt = para.font.size.pt
            if para.font.bold:
                bold = True
            c = _color_from_dml(para.font.color)
            if c is not None:
                fg = c
        for run in para.runs:
            if run.text:
                if run.font.size is not None:
                    pt = run.font.size.pt
                if run.font.bold is not None:
                    bold = bool(run.font.bold)
                c = _color_from_dml(run.font.color)
                if c is not None:
                    fg = c
                break

        font = _get_font(max(9, int(round(pt * scale_pt))), bold=bold)
        _, sample_h = _measure_text(draw, "Agあ", font)
        line_h = max(12, int(round(sample_h * 1.25)))
        align = para.alignment
        prefix = "• " if (para.level or 0) > 0 and raw_text.strip() else ""
        for sub in raw_text.split("\n"):
            wrapped = _wrap_line(draw, prefix + sub, font, avail_w)
            prefix = ""
            for wline in wrapped:
                rendered_lines.append((wline, font, fg, align, line_h))

    if not rendered_lines:
        return

    total_h = sum(item[4] for item in rendered_lines)
    anchor = getattr(tf, "vertical_anchor", None)
    if anchor == MSO_ANCHOR.MIDDLE:
        cur_y = y0 + pad_y + max(0, (avail_h - total_h) // 2)
    elif anchor == MSO_ANCHOR.BOTTOM:
        cur_y = y1 - pad_y - total_h
    else:
        cur_y = y0 + pad_y

    for line_text, font, fg, align, line_h in rendered_lines:
        if cur_y > y1 - 2:
            break
        if line_text:
            tw, _ = _measure_text(draw, line_text, font)
            if align == PP_ALIGN.CENTER:
                tx = x0 + pad_x + max(0, (avail_w - tw) // 2)
            elif align == PP_ALIGN.RIGHT:
                tx = x1 - pad_x - tw
            else:
                tx = x0 + pad_x
            draw.text((tx, cur_y), line_text, fill=fg, font=font)
        cur_y += line_h


def _draw_table(
    draw: ImageDraw.ImageDraw,
    table,
    rect: tuple[int, int, int, int],
    scale_pt: float,
) -> None:
    x0, y0, x1, y1 = rect
    nrows = len(table.rows)
    ncols = len(table.columns)
    if nrows == 0 or ncols == 0:
        return

    total_w = sum(c.width for c in table.columns) or 1
    total_h = sum(r.height for r in table.rows) or 1
    col_xs = [x0]
    acc = 0
    for c in table.columns:
        acc += c.width
        col_xs.append(x0 + int(round((x1 - x0) * acc / total_w)))
    row_ys = [y0]
    acc = 0
    for r in table.rows:
        acc += r.height
        row_ys.append(y0 + int(round((y1 - y0) * acc / total_h)))

    for ri in range(nrows):
        for ci in range(ncols):
            cell = table.cell(ri, ci)
            if getattr(cell, "is_spanned", False):
                continue
            c_x0, c_y0 = col_xs[ci], row_ys[ri]
            c_x1 = col_xs[min(ncols, ci + getattr(cell, "span_width", 1))]
            c_y1 = row_ys[min(nrows, ri + getattr(cell, "span_height", 1))]
            bg = _fill_rgb(cell.fill)
            if bg is None:
                bg = (226, 234, 246) if ri == 0 else ((248, 250, 252) if ri % 2 == 1 else (255, 255, 255))
            draw.rectangle((c_x0, c_y0, c_x1, c_y1), fill=bg, outline=(180, 190, 205), width=1)
            fg = (255, 255, 255) if _is_dark(bg) else (30, 41, 59)
            if cell.text_frame is not None:
                _draw_text_frame(draw, cell.text_frame, (c_x0, c_y0, c_x1, c_y1), scale_pt, fg, default_pt=12.0)


def _draw_chart_placeholder(
    draw: ImageDraw.ImageDraw,
    shape,
    rect: tuple[int, int, int, int],
    scale_pt: float,
) -> None:
    x0, y0, x1, y1 = rect
    draw.rectangle(rect, fill=(248, 250, 252), outline=(148, 163, 184), width=2)
    title = ""
    try:
        if shape.chart.has_title and shape.chart.chart_title.has_text_frame:
            title = shape.chart.chart_title.text_frame.text.strip()
    except Exception:
        pass
    header = title or "Chart"
    font = _get_font(max(11, int(round(13 * scale_pt))), bold=True)
    draw.text((x0 + 10, y0 + 8), header, fill=(30, 41, 59), font=font)
    # 簡易バー描画
    inner_x0, inner_y0 = x0 + 24, y0 + 38
    inner_x1, inner_y1 = x1 - 24, y1 - 20
    if inner_x1 > inner_x0 + 40 and inner_y1 > inner_y0 + 30:
        draw.line((inner_x0, inner_y1, inner_x1, inner_y1), fill=(100, 116, 139), width=2)
        draw.line((inner_x0, inner_y0, inner_x0, inner_y1), fill=(100, 116, 139), width=2)
        heights = (0.45, 0.72, 0.58, 0.88, 0.65)
        colors = ((59, 130, 246), (16, 185, 129), (245, 158, 11), (99, 102, 241), (236, 72, 153))
        slot = (inner_x1 - inner_x0) / len(heights)
        bar_w = max(8, int(slot * 0.55))
        for idx, (ratio, col) in enumerate(zip(heights, colors)):
            bx0 = int(inner_x0 + slot * idx + (slot - bar_w) / 2)
            bh = int((inner_y1 - inner_y0) * ratio)
            draw.rectangle((bx0, inner_y1 - bh, bx0 + bar_w, inner_y1 - 1), fill=col)


def _draw_shape(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    shape,
    sx: float,
    sy: float,
    scale_pt: float,
    bg_rgb: tuple[int, int, int],
    offset: tuple[int, int] = (0, 0),
) -> None:
    if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        # グループ内図形を再帰描画
        ox, oy = offset
        try:
            grp_el = shape._element
            xfrm = grp_el.find(qn("p:grpSpPr")).find(qn("a:xfrm"))
            off = xfrm.find(qn("a:off"))
            ext = xfrm.find(qn("a:ext"))
            ch_off = xfrm.find(qn("a:chOff"))
            ch_ext = xfrm.find(qn("a:chExt"))
            gx = int(off.get("x")) if off is not None else (shape.left or 0)
            gy = int(off.get("y")) if off is not None else (shape.top or 0)
            cx0 = int(ch_off.get("x")) if ch_off is not None else 0
            cy0 = int(ch_off.get("y")) if ch_off is not None else 0
            gsx = (int(ext.get("cx")) / int(ch_ext.get("cx"))) if (ext is not None and ch_ext is not None and int(ch_ext.get("cx"))) else 1.0
            gsy = (int(ext.get("cy")) / int(ch_ext.get("cy"))) if (ext is not None and ch_ext is not None and int(ch_ext.get("cy"))) else 1.0
            for child in shape.shapes:
                _draw_shape(
                    img,
                    draw,
                    child,
                    sx * gsx,
                    sy * gsy,
                    scale_pt,
                    bg_rgb,
                    offset=(ox + int(round((gx - cx0 * gsx) * sx)), oy + int(round((gy - cy0 * gsy) * sy))),
                )
        except Exception:
            for child in shape.shapes:
                _draw_shape(img, draw, child, sx, sy, scale_pt, bg_rgb, offset=offset)
        return

    left = getattr(shape, "left", None)
    top = getattr(shape, "top", None)
    w = getattr(shape, "width", None)
    h = getattr(shape, "height", None)
    if None in (left, top, w, h):
        return

    ox, oy = offset
    x0 = ox + int(round(left * sx))
    y0 = oy + int(round(top * sy))
    x1 = ox + int(round((left + w) * sx))
    y1 = oy + int(round((top + h) * sy))
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    rect = (x0, y0, x1, y1)

    # コネクタ / 線
    if shape.shape_type == MSO_SHAPE_TYPE.LINE:
        line_col = _line_rgb(getattr(shape, "line", None)) or (100, 116, 139)
        draw.line((x0, y0, x1, y1), fill=line_col, width=max(1, int(round(2 * scale_pt))))
        return

    # テーブル
    if getattr(shape, "has_table", False):
        _draw_table(draw, shape.table, rect, scale_pt)
        return

    # チャート
    if getattr(shape, "has_chart", False):
        _draw_chart_placeholder(draw, shape, rect, scale_pt)
        return

    # 画像
    if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
        pasted = False
        try:
            blob = shape.image.blob
            pic = Image.open(io.BytesIO(blob)).convert("RGBA")
            pw = max(1, x1 - x0)
            ph = max(1, y1 - y0)
            pic = pic.resize((pw, ph), Image.Resampling.LANCZOS)
            img.paste(pic, (x0, y0), pic)
            pasted = True
        except Exception:
            pass
        if not pasted:
            draw.rectangle(rect, fill=(241, 245, 249), outline=(148, 163, 184), width=1)
            font = _get_font(max(10, int(round(11 * scale_pt))))
            draw.text((x0 + 6, y0 + 6), shape.name or "Image", fill=(71, 85, 105), font=font)
        return

    # オートシェイプ / テキストボックス / プレースホルダ
    fill_col = _fill_rgb(getattr(shape, "fill", None))
    line_col = _line_rgb(getattr(shape, "line", None))
    line_w = 1
    try:
        if shape.line and shape.line.width:
            line_w = max(1, int(round(shape.line.width.pt * scale_pt)))
    except Exception:
        pass

    auto_type = None
    if shape.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE:
        try:
            auto_type = shape.auto_shape_type
        except Exception:
            auto_type = None

    if fill_col is not None or line_col is not None:
        if auto_type == MSO_SHAPE.OVAL:
            draw.ellipse(rect, fill=fill_col, outline=line_col, width=line_w)
        elif auto_type == MSO_SHAPE.ROUNDED_RECTANGLE:
            radius = max(4, min(24, int(min(x1 - x0, y1 - y0) * 0.15)))
            draw.rounded_rectangle(rect, radius=radius, fill=fill_col, outline=line_col, width=line_w)
        else:
            draw.rectangle(rect, fill=fill_col, outline=line_col, width=line_w)

    if getattr(shape, "has_text_frame", False):
        surface = fill_col if fill_col is not None else bg_rgb
        default_fg = (255, 255, 255) if _is_dark(surface) else (30, 41, 59)
        default_pt = 26.0 if getattr(shape, "is_placeholder", False) and shape == getattr(shape.part, "_title", None) else 16.0
        _draw_text_frame(draw, shape.text_frame, rect, scale_pt, default_fg, default_pt=default_pt)


def _draw_slide_badge(draw: ImageDraw.ImageDraw, no: int, total: int, width: int, height: int, bg_rgb: tuple[int, int, int]) -> None:
    label = f"{no} / {total}"
    font = _get_font(12, bold=True)
    tw, th = _measure_text(draw, label, font)
    pad_x, pad_y = 8, 4
    bx1 = width - 12
    by1 = height - 10
    bx0 = bx1 - tw - pad_x * 2
    by0 = by1 - th - pad_y * 2
    badge_bg = (51, 65, 85) if not _is_dark(bg_rgb) else (226, 232, 240)
    badge_fg = (248, 250, 252) if not _is_dark(bg_rgb) else (15, 23, 42)
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=6, fill=badge_bg)
    draw.text((bx0 + pad_x, by0 + pad_y - 1), label, fill=badge_fg, font=font)


def _render_pillow(
    pptx_path: Path,
    out_dir: Path,
    slide_numbers: list[int] | None,
    width: int,
    height: int,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = fileio.read_shared(pptx_path)
    prs = Presentation(io.BytesIO(raw))
    total = len(prs.slides)

    sx = width / float(prs.slide_width or 1)
    sy = height / float(prs.slide_height or 1)
    width_pt = (prs.slide_width or 1) / 12700.0
    scale_pt = width / width_pt

    targets = (
        [n for n in slide_numbers if 1 <= n <= total]
        if slide_numbers is not None
        else list(range(1, total + 1))
    )
    images: list[dict[str, Any]] = []
    for no in targets:
        slide = prs.slides[no - 1]
        bg_rgb = _slide_bg_rgb(slide)
        img = Image.new("RGB", (width, height), bg_rgb)
        draw = ImageDraw.Draw(img)

        for shape in slide.shapes:
            _draw_shape(img, draw, shape, sx, sy, scale_pt, bg_rgb)

        _draw_slide_badge(draw, no, total, width, height, bg_rgb)

        filename = f"slide_{no:03d}.png"
        dest = out_dir / filename
        img.save(dest, format="PNG")
        images.append({"no": no, "filename": filename, "path": str(dest)})

    _cleanup_stale_pngs(out_dir, total)
    return {"renderer": "pillow", "slide_count": total, "images": images}


# ---------------------------------------------------------------------------
# 公開 API
# ---------------------------------------------------------------------------

def render_deck_previews(
    pptx_path: Path,
    out_dir: Path,
    *,
    slide_numbers: list[int] | None = None,
    renderer: str = "auto",
    width: int = 1280,
    height: int = 720,
) -> dict[str, Any]:
    """PPTX の各スライドを PNG 画像へレンダリングする。

    `renderer == "auto"` のとき、Windows デスクトップ環境では PowerPoint COM を試し、
    失敗・不在またはヘッドレス環境では自動的に Pure-Python Pillow レンダラーへフォールバックする。
    """
    p = Path(pptx_path)
    if not p.is_file():
        raise FileNotFoundError(f"PPTX ファイルが見つかりません: {p}")
    out = Path(out_dir)

    chosen = _choose_renderer(renderer)
    if chosen == "com":
        try:
            return _render_com(p, out, slide_numbers, width, height)
        except Exception as exc:
            logger.info("PowerPoint COM preview failed, falling back to Pillow: %s", exc)
            return _render_pillow(p, out, slide_numbers, width, height)
    return _render_pillow(p, out, slide_numbers, width, height)
