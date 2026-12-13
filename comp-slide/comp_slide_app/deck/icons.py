"""軽量なビルトイン標準アイコンカタログ（SVG 生成・色替え・PNG リカラー）。"""
from __future__ import annotations

import difflib
import io
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import svgcheck

logger = logging.getLogger("comp_slide_app.deck.icons")

__all__ = [
    "IconError",
    "IconNotFound",
    "IconColorError",
    "IconEntry",
    "list_icons",
    "resolve_icon_name",
    "normalize_color",
    "read_svg",
    "read_png",
    "svg_problem",
    "recolor_svg",
    "recolor_png",
]


class IconError(Exception):
    """アイコン操作の失敗の基底。"""


class IconNotFound(IconError):
    """指定された名前のアイコンが見つからない。"""


class IconColorError(IconError, ValueError):
    """色指定が不正。"""


@dataclass(frozen=True)
class IconEntry:
    name: str
    category: str
    svg_path: Path | None = None
    png_path: Path | None = None
    svg_content: str | None = None


_SVG_HEADER = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
    'fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round">'
)
_SVG_FOOTER = "</svg>"

# 最小限の標準アイコン群（24x24 ラインアイコン）
_BUILTIN_SVGS: dict[str, tuple[str, str]] = {
    "check": ("ui", '<polyline points="20 6 9 17 4 12"/>'),
    "check_circle": ("ui", '<circle cx="12" cy="12" r="10"/><polyline points="16 9 10.5 15 8 12.5"/>'),
    "x_circle": ("ui", '<circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>'),
    "arrow_right": ("ui", '<line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/>'),
    "arrow_down": ("ui", '<line x1="12" y1="5" x2="12" y2="19"/><polyline points="19 12 12 19 5 12"/>'),
    "info": ("ui", '<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>'),
    "warning": ("ui", '<polygon points="12 3 22 20 2 20 12 3"/><line x1="12" y1="9" x2="12" y2="14"/><line x1="12" y1="17" x2="12.01" y2="17"/>'),
    "star": ("ui", '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>'),
    "user": ("people", '<circle cx="12" cy="8" r="4"/><path d="M4 20c0-4 3.6-7 8-7s8 3 8 7"/>'),
    "users": ("people", '<circle cx="9" cy="8" r="3.5"/><path d="M2 20c0-3.5 3-6 7-6s7 2.5 7 6"/><circle cx="17" cy="9" r="2.5"/><path d="M17 14c2.8 0 5 2 5 5"/>'),
    "chart": ("business", '<line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/><line x1="3" y1="20" x2="21" y2="20"/>'),
    "trend_up": ("business", '<polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/>'),
    "target": ("business", '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>'),
    "lightbulb": ("business", '<path d="M9 18h6"/><path d="M10 22h4"/><path d="M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/>'),
    "clock": ("business", '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>'),
    "calendar": ("business", '<rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/>'),
    "document": ("doc", '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="14" y2="17"/>'),
    "folder": ("doc", '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>'),
    "search": ("ui", '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>'),
    "gear": ("tech", '<circle cx="12" cy="12" r="3"/><circle cx="12" cy="12" r="8" stroke-dasharray="4 3"/>'),
    "database": ("tech", '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4.03 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4.03 3 9 3s9-1.34 9-3"/>'),
    "cloud": ("tech", '<path d="M18 10h-1.26A8 8 0 1 0 9 20h9a5 5 0 0 0 0-10z"/>'),
    "lock": ("tech", '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>'),
    "shield": ("tech", '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>'),
    "layers": ("tech", '<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 12 12 17 22 12"/><polyline points="2 17 12 22 22 17"/>'),
    "code": ("tech", '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>'),
    "globe": ("tech", '<circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><ellipse cx="12" cy="12" rx="4" ry="10"/>'),
    "mail": ("comm", '<rect x="2" y="4" width="20" height="16" rx="2"/><polyline points="22 6 12 13 2 6"/>'),
    "rocket": ("business", '<path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/><path d="M12 15l-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/>'),
}

_HEX_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")
_ATTR_COLOR_RE = re.compile(r'\b(stroke|fill)="(?!none\b)([^"]+)"', re.IGNORECASE)


def _user_icons_dir() -> Path | None:
    raw = os.environ.get("COMP_SLIDE_ICONS_DIR", "").strip()
    if not raw:
        return None
    p = Path(raw)
    return p if p.is_dir() else None


def _load_entries() -> dict[str, IconEntry]:
    entries: dict[str, IconEntry] = {}
    for name, (cat, body) in _BUILTIN_SVGS.items():
        entries[name] = IconEntry(
            name=name,
            category=cat,
            svg_content=f"{_SVG_HEADER}{body}{_SVG_FOOTER}",
        )
    udir = _user_icons_dir()
    if udir is not None:
        svg_dirs = [udir, udir / "svg"]
        for sdir in svg_dirs:
            if not sdir.is_dir():
                continue
            for p in sorted(sdir.glob("*.svg")):
                stem = p.stem
                cat = stem.split("_", 1)[0] if "_" in stem else "other"
                png_cand = p.with_suffix(".png")
                if not png_cand.is_file():
                    alt = udir / "png" / f"{stem}.png"
                    png_cand = alt if alt.is_file() else None
                entries[stem] = IconEntry(name=stem, category=cat, svg_path=p, png_path=png_cand)
    return entries


def list_icons() -> list[dict]:
    """利用可能なアイコン一覧を返す。"""
    return [
        {"name": e.name, "category": e.category, "source": "user" if e.svg_path else "builtin"}
        for e in sorted(_load_entries().values(), key=lambda x: (x.category, x.name))
    ]


def resolve_icon_name(name: str) -> IconEntry:
    """アイコン名から `IconEntry` を解決する。見つからなければ候補付きで `IconNotFound`。"""
    if not isinstance(name, str) or not name.strip():
        raise IconNotFound("アイコン名が空です")
    key = name.strip()
    entries = _load_entries()
    if key in entries:
        return entries[key]
    lower_map = {k.lower(): v for k, v in entries.items()}
    if key.lower() in lower_map:
        return lower_map[key.lower()]
    # カテゴリ接頭辞の揺れを吸収（例: ui_check -> check）
    if "_" in key:
        tail = key.split("_", 1)[1].lower()
        if tail in lower_map:
            return lower_map[tail]
    cand = difflib.get_close_matches(key.lower(), list(lower_map.keys()), n=5, cutoff=0.4)
    hint = f"（候補: {', '.join(cand)}）" if cand else f"（利用可能: {', '.join(sorted(entries)[:10])} ...）"
    raise IconNotFound(f"アイコン「{key}」が見つかりません{hint}")


def normalize_color(color: str) -> str:
    """`#RRGGBB` へ正規化する。"""
    if not isinstance(color, str):
        raise IconColorError(f"色が文字列ではありません: {color!r}")
    m = _HEX_RE.match(color.strip())
    if not m:
        raise IconColorError(f"色は #RRGGBB 形式で指定してください: {color!r}")
    return "#" + m.group(1).upper()


def read_svg(entry: IconEntry) -> str:
    """`IconEntry` の SVG 文字列を読む。"""
    if entry.svg_path is not None:
        try:
            return entry.svg_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise IconError(f"アイコン {entry.name} の SVG を読めません: {exc}") from exc
    if entry.svg_content is not None:
        return entry.svg_content
    raise IconError(f"アイコン {entry.name} に SVG がありません")


def svg_problem(svg_text: str) -> str | None:
    """`svgcheck.validate_svg` で問題があれば理由を返す。問題なければ `None`。"""
    try:
        svgcheck.validate_svg(svg_text)
    except svgcheck.SvgError as exc:
        return str(exc)
    return None


def recolor_svg(svg_text: str, rgb: str) -> str:
    """SVG 内の `currentColor` および `none` 以外の stroke/fill 属性を指定色へ塗り替える。"""
    hex_color = normalize_color(rgb)
    out = svg_text.replace("currentColor", hex_color)
    out = _ATTR_COLOR_RE.sub(lambda m: f'{m.group(1)}="{hex_color}"', out)
    return out


def recolor_png(png_bytes: bytes, rgb: str) -> bytes:
    """透過 PNG のアルファチャンネルを保ったまま指定色へ塗り替える。"""
    hex_color = normalize_color(rgb)
    r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    try:
        from PIL import Image
    except ImportError as exc:
        raise IconError("Pillow が無いため PNG を塗り直せません") from exc
    try:
        img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
        alpha = img.getchannel("A")
        solid = Image.new("RGBA", img.size, (r, g, b, 255))
        solid.putalpha(alpha)
        buf = io.BytesIO()
        solid.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as exc:
        raise IconError(f"PNG の塗り替えに失敗しました: {exc}") from exc


def read_png(entry: IconEntry, rgb: str) -> bytes:
    """`IconEntry` に紐づく PNG を読み、指定色へ塗り替えて返す。"""
    if entry.png_path is None:
        raise IconNotFound(f"アイコン {entry.name} に PNG がありません")
    try:
        raw = entry.png_path.read_bytes()
    except OSError as exc:
        raise IconError(f"アイコン {entry.name} の PNG を読めません: {exc}") from exc
    return recolor_png(raw, rgb)
