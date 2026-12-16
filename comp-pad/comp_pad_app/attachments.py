"""添付の実体（アプリのデータ領域の `attachments/`）を扱う。盤にはファイルの場所だけを残す。

盤の添付: `{"label", "filename", "path"}`。`path` はデータ領域からの相対。
読み取った文字は原本の隣の `<名前>.md` にあり、盤には写さない（読み取りが後から終わっても、一覧と検索に出る）。
"""

from __future__ import annotations

import base64
import binascii
import io
import mimetypes
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .reading import is_image

FOLDER = "attachments"
LABEL = "添付"
BYTES_MAX = 8 * 1024 * 1024
THUMB_EDGE = 160
_EDGE_MIN, _EDGE_MAX = 16, 1024
_SUMMARY_MAX = 60
_SUMMARY_READ = 16_000
_OPEN_TIMEOUT = 10
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class AttachmentError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code

    def to_json(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "message": str(self)}


def safe_filename(name: object) -> str:
    """フォルダーの部分と、ファイル名に使えない字を落とす。残らなければ断る。"""
    base = re.split(r"[\\/]", str(name))[-1].strip().strip(".")
    safe = _BAD_NAME.sub("_", base)
    if not safe:
        raise AttachmentError("bad_name", "ファイル名がありません")
    if len(safe) > 200:  # 種類が分かるように拡張子は残す
        suffix = Path(safe).suffix[:20]
        safe = safe[:200 - len(suffix)] + suffix
    return safe


def decode(data: object) -> bytes:
    """base64 か data URI からファイルの中身を取り出す。"""
    too_large = AttachmentError("too_large", f"{BYTES_MAX // 1024 // 1024}MiB を超えています")
    if not isinstance(data, str) or not data:
        raise AttachmentError("bad_base64", "中身がありません")
    if data.startswith("data:"):
        data = data.partition(",")[2]
    if len(data) * 3 // 4 > BYTES_MAX + 4:  # 大きすぎる物は展開しない
        raise too_large
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise AttachmentError("bad_base64", "中身が壊れています（base64 ではありません）") from None
    if not raw:
        raise AttachmentError("bad_base64", "中身が空です")
    if len(raw) > BYTES_MAX:
        raise too_large
    return raw


def summarize(text: str) -> str:
    """読み取った文字から最初の本文 1 行。見出し・コードの囲み・区切りは飛ばす。"""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("#", "```", "~~~", "---", "===")):
            continue
        line = line.lstrip("-*>+ \t")
        if line:
            return line if len(line) <= _SUMMARY_MAX else line[:_SUMMARY_MAX] + "…"
    return ""


class Attachments:
    """`data_dir` は使う時に引く（`app.data_dir` は読むとフォルダーを作るため）。"""

    def __init__(self, data_dir: Callable[[], Path]) -> None:
        self._data_dir = data_dir

    def keep(self, name: str, content: bytes | Path, when: datetime) -> str:
        """日付のフォルダーへ残し（`content` がファイルの場所なら写し）、盤に書く `path` を返す。同じ名前があれば連番を付ける。"""
        folder = self._data_dir() / FOLDER / when.strftime("%Y-%m-%d")
        folder.mkdir(parents=True, exist_ok=True)
        target, n = folder / name, 0
        while True:
            try:
                with target.open("xb") as out:
                    if isinstance(content, bytes):
                        out.write(content)
                    else:
                        with content.open("rb") as src:
                            shutil.copyfileobj(src, out)
                return f"{FOLDER}/{folder.name}/{target.name}"
            except FileExistsError:
                n += 1
                target = folder / f"{Path(name).stem}_{n}{Path(name).suffix}"

    def resolve(self, path: str) -> Path:
        """データ領域の中にある実在のファイルだけを返す（リンクで外へ出る物も断る）。"""
        root = self._data_dir().resolve()
        try:
            target = (root / path).resolve()
        except (OSError, ValueError):
            raise AttachmentError("outside", f"読めない場所です: {path}") from None
        if not target.is_relative_to(root):
            raise AttachmentError("outside", f"アプリのデータ領域の外は扱いません: {path}")
        if not path or not target.is_file():
            raise AttachmentError("not_found", f"ファイルがありません: {path}")
        return target

    def converted(self, path: str) -> Path | None:
        """読み取った文字のファイル。まだ無い・読み取れなかった時は None。"""
        try:
            return self.resolve(path + ".md")
        except AttachmentError:
            return None

    def view(self, item: dict[str, Any]) -> dict[str, Any]:
        """画面と AI に見せる形。"""
        try:
            original: Path | None = self.resolve(item["path"])
        except AttachmentError:
            original = None
        text = self.converted(item["path"])
        summary = ""
        if text is not None:
            with text.open(encoding="utf-8", errors="replace") as f:
                summary = summarize(f.read(_SUMMARY_READ))
        return {
            **item,
            "is_image": is_image(Path(item["filename"])),
            "exists": original is not None,
            "file": str(original or ""),
            "summary": summary,
            "converted_file": str(text or ""),
        }

    def data_uri(self, path: str, *, thumb: bool, max_edge: int) -> dict[str, Any]:
        target = self.resolve(path)
        if thumb:
            mime, raw = _shrink(target, max(_EDGE_MIN, min(max_edge, _EDGE_MAX)))
        elif target.stat().st_size > BYTES_MAX:
            raise AttachmentError("too_large", f"{BYTES_MAX // 1024 // 1024}MiB を超えています（画像なら thumb=true）")
        else:
            mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            try:
                raw = target.read_bytes()
            except OSError as exc:
                raise AttachmentError("read_failed", f"読めません: {target.name}（{exc}）") from exc
        return {"ok": True, "mime": mime, "data_uri": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"}


def _shrink(target: Path, edge: int) -> tuple[str, bytes]:
    if not is_image(target):
        raise AttachmentError("not_image", f"画像ではありません: {target.name}")
    try:
        from PIL import Image, ImageOps  # 重いので使う時だけ

        with Image.open(target) as img:
            img.draft("RGB", (edge * 2, edge * 2))  # JPEG は縮めながら読むと速い
            img = ImageOps.exif_transpose(img)
            img.thumbnail((edge, edge))
            out = io.BytesIO()
            if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
                img.convert("RGBA").save(out, format="PNG", optimize=True)
                return "image/png", out.getvalue()
            img.convert("RGB").save(out, format="JPEG", quality=80)
            return "image/jpeg", out.getvalue()
    except Exception as exc:  # 壊れた画像・大きすぎる画像・Pillow が無い
        raise AttachmentError("not_image", f"画像を読めません: {target.name}（{type(exc).__name__}）") from exc


def open_in_os(target: Path) -> None:
    """OS の既定のアプリで開く。"""
    try:
        if sys.platform == "win32":
            os.startfile(target)  # type: ignore[attr-defined]
        else:
            subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(target)], check=True, timeout=_OPEN_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AttachmentError("open_failed", f"{target.name}（{exc}）") from exc
