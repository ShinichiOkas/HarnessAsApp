"""画像添付 — 取り込み / リサイズ / 一覧 / 削除 / base64 Export。

本文には常に相対リンクを書き、base64 埋め込みは Export 専用にする。
base64 を本文に埋め込むとコンテキストのトークンが跳ね上がり、段落差分の推敲も破綻するため。

内部表現と書き出しの表現を分ける:

| 場面 | 本文中の参照 | 実体の置き場所 |
|---|---|---|
| 編集中（アプリ内） | `/api/images/<name>`（頁が data URI 等で表示） | `<data_dir>/images/`（`app.data_dir`） |
| 住み家の `.md` 保存時 | `<文書名>.assets/<name>` | `<文書名>.assets/`（`portable_images.py`） |
| Export した単一 `.md` | `data:image/png;base64,...` | 本文に埋め込み（実体なし） |
"""
from __future__ import annotations

import base64
import datetime
import io
import logging
import mimetypes
import re
from pathlib import Path

from PIL import Image

from .config import DEFAULT_IMAGE_MAX_EDGE, get_images_dir

logger = logging.getLogger("comp_write.images")

# 本文中の内部参照。markdown `![](...)` と <img src="..."> の双方に当たる。
IMAGE_URL_PATTERN = re.compile(r"/api/images/([^\s\)\"'>]+)")

DEFAULT_MAX_EDGE = DEFAULT_IMAGE_MAX_EDGE
# 拡張子 → Pillow の保存フォーマット。GIF はアニメーションを壊さないようリサイズしない。
_EXT_FORMAT = {"png": "PNG", "jpg": "JPEG", "webp": "WEBP"}
_ANIMATED_EXTS = {"gif"}
_SAFE_STEM = re.compile(r"[^0-9A-Za-z぀-ヿ一-鿿_-]+")


def get_max_edge(raw: object = None) -> int:
    """リサイズ後の長辺上限（px）。無い・正の整数でない値は既定（1600）。"""
    if raw is None or isinstance(raw, bool):
        return DEFAULT_MAX_EDGE
    try:
        value = int(str(raw).strip())
    except ValueError:
        return DEFAULT_MAX_EDGE
    return value if value > 0 else DEFAULT_MAX_EDGE


# ─────────────────────────────── 取り込み ───────────────────────────────

def _normalize_ext(mime_type: str, original_name: str | None) -> str:
    """mime / 元ファイル名から拡張子を決める（未知は png 扱い）。"""
    ext = ""
    if original_name and "." in original_name:
        ext = original_name.rsplit(".", 1)[-1].lower()
    if not ext and mime_type:
        guessed = mimetypes.guess_extension(mime_type.split(";")[0].strip()) or ""
        ext = guessed.lstrip(".").lower()
    if ext == "jpeg":
        ext = "jpg"
    if ext not in ("png", "jpg", "gif", "webp", "bmp"):
        ext = "png"
    return "png" if ext == "bmp" else ext   # bmp は無駄に大きいので png へ寄せる


def _build_filename(original_name: str | None, ext: str) -> str:
    """`<元の名前>-<timestamp>.<ext>`。元名が無ければ `image-<timestamp>.<ext>`。"""
    stem = ""
    if original_name:
        stem = original_name.rsplit(".", 1)[0] if "." in original_name else original_name
        stem = _SAFE_STEM.sub("_", stem).strip("_")[:40]
    timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S%f")
    return f"{stem or 'image'}-{timestamp}.{ext}"


def _resize(raw: bytes, ext: str, max_edge: int = DEFAULT_MAX_EDGE) -> tuple[bytes, int, int]:
    """長辺が上限を超えていれば縮小して返す。(bytes, width, height)。

    リサイズできない/する必要がないときは元の bytes をそのまま返す（劣化させない）。
    """
    if ext in _ANIMATED_EXTS:
        try:
            with Image.open(io.BytesIO(raw)) as img:
                return raw, img.width, img.height     # アニメ GIF は触らない
        except Exception:  # noqa: BLE001
            return raw, 0, 0

    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            if max(img.size) <= max_edge:
                return raw, img.width, img.height

            fmt = _EXT_FORMAT.get(ext, "PNG")
            resized = img.copy()
            resized.thumbnail((max_edge, max_edge), Image.LANCZOS)
            if fmt == "JPEG" and resized.mode not in ("RGB", "L"):
                resized = resized.convert("RGB")      # RGBA のままだと JPEG 保存できない

            buf = io.BytesIO()
            save_kwargs = {"quality": 88, "optimize": True} if fmt == "JPEG" else {}
            resized.save(buf, format=fmt, **save_kwargs)
            logger.info(
                "Image resized: %dx%d -> %dx%d (%d -> %d bytes)",
                img.width, img.height, resized.width, resized.height, len(raw), buf.tell(),
            )
            return buf.getvalue(), resized.width, resized.height
    except Exception as exc:  # noqa: BLE001
        logger.warning("Image resize skipped (%s). 原本のまま保存します。", exc)
        return raw, 0, 0


def save_image_bytes(raw: bytes, mime_type: str = "", original_name: str | None = None,
                     max_edge: int = DEFAULT_MAX_EDGE) -> dict:
    """画像バイト列をリサイズして `<data_dir>/images/` に保存し、一覧用の情報を返す。"""
    ext = _normalize_ext(mime_type, original_name)
    data, width, height = _resize(raw, ext, max_edge)
    filename = _build_filename(original_name, ext)
    dest = get_images_dir() / filename
    dest.write_bytes(data)
    logger.info("Image saved: %s (%d bytes)", filename, len(data))
    return _entry(dest, width=width, height=height)


def save_image_b64(data_b64: str, mime_type: str, original_name: str | None = None,
                   max_edge: int = DEFAULT_MAX_EDGE) -> dict:
    """base64（貼り付け・D&D・ファイル選択。頁が読んで送る）を取り込む。壊れた base64 は ValueError。"""
    return save_image_bytes(base64.b64decode(data_b64, validate=True), mime_type, original_name, max_edge)


# ─────────────────────────────── 一覧 / 削除 ───────────────────────────────

def _entry(path: Path, *, width: int = 0, height: int = 0) -> dict:
    stat = path.stat()
    if not width or not height:
        try:
            with Image.open(path) as img:
                width, height = img.size
        except Exception:  # noqa: BLE001
            width = height = 0
    return {
        "filename": path.name,
        "url": f"/api/images/{path.name}",
        "size": stat.st_size,
        "width": width,
        "height": height,
        "mtime": stat.st_mtime,
    }


def list_images() -> list[dict]:
    """作業中の画像を新しい順に返す（画像ペインの一覧）。

    ファイル名末尾のタイムスタンプを第 2 キーにする。連続で取り込むと mtime が
    同値になり得て、並びが不定になるため。
    """
    images_dir = get_images_dir()
    entries = [_entry(p) for p in images_dir.iterdir() if p.is_file()]
    entries.sort(key=lambda e: (e["mtime"], e["filename"]), reverse=True)
    return entries


def delete_image(filename: str) -> bool:
    """一覧からの削除。パス要素は捨てて images ディレクトリ内に閉じ込める。"""
    target = get_images_dir() / Path(filename).name
    if not target.is_file():
        return False
    target.unlink()
    logger.info("Image deleted: %s", target.name)
    return True


def embed_as_data_uris(document: str) -> str:
    """Export 用: 内部参照を data URI に置き換えて自己完結の `.md` にする。

    本文が巨大になるため編集中の本文には絶対に使わない。書き出し専用の経路からのみ呼ぶこと。
    """
    images_dir = get_images_dir()
    cache: dict[str, str] = {}

    def _embed(match: re.Match[str]) -> str:
        name = Path(match.group(1)).name
        if name in cache:
            return cache[name]
        src = images_dir / name
        if not src.is_file():
            return match.group(0)
        mime = mimetypes.guess_type(name)[0] or "image/png"
        payload = base64.b64encode(src.read_bytes()).decode("ascii")
        cache[name] = f"data:{mime};base64,{payload}"
        return cache[name]

    return IMAGE_URL_PATTERN.sub(_embed, document)
