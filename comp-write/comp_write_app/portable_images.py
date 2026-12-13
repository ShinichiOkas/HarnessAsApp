"""住み家の `.md` の画像の参照を、アプリの外でも開けるようにする。

盤の中の参照は `![](/api/images/<name>)`（頁が描画時に参照・AI へ送る本文も短いまま）。
住み家のファイルへ書くときだけ `.md` の隣の `<文書名>.assets/<name>` への相対参照にし、
画像のファイルもそこへ書く。開くときは逆に戻す。

- 住み家（SDK の `_home`）は `dump.file_layer` の `to_file(doc, path=)`／`from_file(..., path=)`／`asset_files(doc, path)` を呼ぶ。
  ここは Markdown の盤の型（`comp_sdk.markdown_board`）の `FILE_LAYER` を包み、本文の書き換えだけを足す。
- 書き換えは本文のバイト列に対して行う（段落 id の控えは盤の本文のハッシュで合わせるので、盤の本文を変えない）。
- 戻すのはこの文書の `<文書名>.assets/` だけ（ほかの相対参照・外部参照はそのまま）。
"""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from comp_sdk import markdown_board as MB

__all__ = [
    "ASSETS_SUFFIX",
    "API_PREFIX",
    "PortableImageLayer",
    "externalize",
    "internalize",
    "assets_dir_name",
    "make_layer",
]

ASSETS_SUFFIX = ".assets"
API_PREFIX = "/api/images/"
# 盤の中の参照（images.py の IMAGE_URL_PATTERN と同じ形。名前にフォルダの区切りは含めない）
_API_RE = re.compile(r"/api/images/([^\s)\"'>/\\]+)")
_NAME = r"([^\s)\"'>/\\]+)"
_BOUNDARY = r"(?<![^\s(\"'=<\[])"  # 参照の頭（前が空白・括弧・引用符・= ・< ・[ ・先頭）。長い相対パスの途中には当てない
_UNSAFE = re.compile(r"[ %()#?\"'<>\\]")


def _stem(path: str) -> str:
    return Path(path).stem


def _quote(folder: str) -> str:
    """参照に書くフォルダ名（空白・括弧など Markdown の参照を壊す字だけ `%XX` にする。日本語はそのまま）。"""
    return _UNSAFE.sub(lambda m: f"%{ord(m.group()):02X}", folder)


def assets_dir_name(path: str) -> str:
    """`<文書名>.assets`（住み家の `.md` の隣のフォルダ名）。"""
    return _stem(path) + ASSETS_SUFFIX


def _safe_name(name: str) -> bool:
    return bool(name) and name not in (".", "..") and name == Path(name).name


def _decode(data: bytes) -> str | None:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None  # この型の `from_file` が「この型でない」と断る（ここでは触らない）


def externalize(data: bytes, path: str) -> bytes:
    """盤の本文（`/api/images/<name>`）→ 住み家のファイルの本文（`<文書名>.assets/<name>`）。"""
    text = _decode(data)
    if text is None or API_PREFIX not in text:
        return data
    folder = _quote(assets_dir_name(path))

    def one(m: re.Match[str]) -> str:
        return m.group(0) if not _safe_name(m.group(1)) else f"{folder}/{m.group(1)}"

    return _API_RE.sub(one, text).encode("utf-8")


def _assets_re(path: str) -> re.Pattern[str]:
    folder = assets_dir_name(path)
    forms = {_quote(folder), folder}
    alt = "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True))
    return re.compile(rf"{_BOUNDARY}(?:\./)?(?:{alt})/{_NAME}")


def internalize(data: bytes, path: str) -> bytes:
    """住み家のファイルの本文 → 盤の本文。BOM は外さない（外すのは `from_file`）。"""
    text = _decode(data)
    if text is None or ASSETS_SUFFIX not in text:
        return data
    pat = _assets_re(path)

    def one(m: re.Match[str]) -> str:
        return m.group(0) if not _safe_name(m.group(1)) else API_PREFIX + m.group(1)

    return pat.sub(one, text).encode("utf-8")


class PortableImageLayer:
    """`dump.file_layer` の型（SDK の `_home` が呼ぶ）。`images_dir` は画像の実体の置き場（`data_dir/images/`）を返す。"""

    def __init__(self, images_dir: Callable[[], Path]) -> None:
        self._images_dir = images_dir
        self.unmatched = MB.unmatched

    def to_file(self, doc: dict[str, Any], path: str | None = None) -> tuple[bytes, dict[str, Any]]:
        data, info = MB.to_file(doc)
        return (externalize(data, path) if path else data), info

    def from_file(self, data: bytes, own: dict[str, Any] | None = None, others: Any = (),
                  path: str | None = None) -> tuple[dict[str, Any], str]:
        return MB.from_file(internalize(data, path) if path else data, own, others)

    def asset_files(self, doc: dict[str, Any], path: str) -> list[tuple[str, str]]:
        """本文が `/api/images/<name>` で指す画像のうち、実体のあるものの `(行き先, 元)`。行き先は `.md` の隣の `<文書名>.assets/<name>`。"""
        text = MB.text_of(doc)
        names: list[str] = []
        for m in _API_RE.finditer(text):
            n = m.group(1)
            if _safe_name(n) and n not in names:
                names.append(n)
        if not names:
            return []
        src_dir = Path(self._images_dir())
        dest_dir = Path(path).parent / assets_dir_name(path)
        return [(str(dest_dir / n), str(src_dir / n)) for n in names]


def make_layer(images_dir: Callable[[], Path]) -> PortableImageLayer:
    return PortableImageLayer(images_dir)
