"""資料フォルダの走査・安全な相対パス解決・ファイル先頭読み出し（純粋モジュール）。

人が選んだ資料フォルダを自前の pathlib で 1 階層ずつ列挙し、先頭のプレビューを読む。守る事:

- **登録フォルダの外へ出ない**: `Path.resolve()` ＋ `relative_to()` で検証する（`..`・絶対パス・シンボリックリンク／
  ジャンクションでの脱出は `Outside`）。列挙では外を指すリンク項目をスキップしてログに残す。
- **見せないもの**: 隠し（`.` 始まり）・依存や生成物の置き場（`node_modules` など）。
- 深さは `MAX_DEPTH`（`subdir` の階層）まで。1 フォルダの項目は `MAX_ENTRIES` まで（超えたら `truncated`）。
"""

from __future__ import annotations

import codecs
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("comp_note.tree")

MAX_DEPTH = 5
MAX_ENTRIES = 2000
PREVIEW_BYTES = 16384

#: ツリーおよび索引の対象から除外するフォルダ名（隠し `.` 始まりは別途除外）
IGNORED_DIRS = frozenset({
    "__pycache__",
    "node_modules",
    "venv",
    "env",
    "dist",
    "build",
})


class TreeError(Exception):
    """フォルダ走査・読み出しのエラー。`code` はツール返却の `code` にそのまま載る。"""

    code = "error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class Outside(TreeError):
    """登録フォルダの外（`..`・絶対パス・リンクでの脱出）。"""

    code = "outside"


class Hidden(TreeError):
    """隠し・対象外のフォルダ／ファイル。"""

    code = "hidden"


class TooDeep(TreeError):
    code = "too_deep"


class NotFound(TreeError):
    code = "not_found"


class BadRequest(TreeError):
    code = "bad_request"


class Binary(TreeError):
    code = "binary"


def norm_key(path: str | os.PathLike[str]) -> str:
    """フォルダの同一判定に使うキー（解決済み・大小無視〈Windows〉・末尾の区切りなし）。"""
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except (OSError, ValueError, RuntimeError):
        return os.path.normcase(os.path.normpath(str(path)))


def is_hidden_name(name: str, is_dir: bool = False) -> bool:
    return name.startswith(".") or (is_dir and name in IGNORED_DIRS)


def split_rel(rel: str) -> list[str]:
    return [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]


def resolve_in(root: str | os.PathLike[str], rel: str = "") -> Path:
    """`root` の下の `rel` を解決する。外に出れば `Outside`。`root` 自身（`rel` が空）も通す。"""
    if not isinstance(rel, str) or "\x00" in rel:
        raise BadRequest("パスが不正です")
    try:
        base = Path(root).resolve()
        target = (base / rel).resolve() if rel else base
        target.relative_to(base)
    except ValueError as e:
        raise Outside("登録したフォルダの外は扱えません") from e
    except OSError as e:
        raise NotFound(f"パスを解決できません: {e}") from e
    return target


def check_visible(rel: str, is_dir: bool = False) -> None:
    """`rel` の途中に隠し・対象外の名前があれば `Hidden`（列挙で出さないものを直指定で読ませない）。"""
    parts = split_rel(rel)
    for i, p in enumerate(parts):
        if p == "..":
            continue
        if is_hidden_name(p, is_dir=is_dir or i < len(parts) - 1):
            raise Hidden(f"隠しファイル／フォルダは扱えません: {p}")


def list_dir(root: str | os.PathLike[str], subdir: str = "") -> dict[str, Any]:
    """`root/subdir` の直下を 1 階層だけ列挙する。返り: `{"entries": [...], "truncated": bool}`。

    項目: `{name, type: "dir"|"file", size|None, modified}`。フォルダが先・名前順（大小無視）。
    """
    parts = split_rel(subdir)
    base = Path(root).resolve()
    target = resolve_in(base, "/".join(parts))
    if len(parts) > MAX_DEPTH:
        raise TooDeep(f"深さ {MAX_DEPTH} より深いフォルダは開けません")
    check_visible("/".join(parts), is_dir=True)
    if not target.is_dir():
        raise NotFound(f"フォルダがありません: {subdir or '.'}")
    items: list[tuple[bool, str, os.DirEntry[str]]] = []
    try:
        with os.scandir(target) as it:
            for de in it:
                try:
                    is_dir = de.is_dir()
                except OSError:
                    continue
                if is_hidden_name(de.name, is_dir):
                    continue
                items.append((not is_dir, de.name.lower(), de))
    except PermissionError as e:
        raise NotFound(f"フォルダを読めません: {subdir or '.'}") from e
    items.sort(key=lambda t: (t[0], t[1]))
    entries: list[dict[str, Any]] = []
    for is_file_flag, _key, de in items:
        if len(entries) >= MAX_ENTRIES:
            logger.warning("degraded: %s has more than %d entries; the list is cut", target, MAX_ENTRIES)
            return {"entries": entries, "truncated": True}
        try:
            resolved = Path(de.path).resolve()
            resolved.relative_to(base)
        except ValueError:
            logger.info("tree: skipped %s (a link that points outside the folder)", de.path)
            continue
        except OSError:
            continue
        try:
            st = de.stat()
        except OSError:
            continue
        entries.append({
            "name": de.name,
            "type": "file" if is_file_flag else "dir",
            "size": st.st_size if is_file_flag else None,
            "modified": datetime.fromtimestamp(st.st_mtime).isoformat(),
        })
    return {"entries": entries, "truncated": False}


def preview(root: str | os.PathLike[str], file: str, limit: int = PREVIEW_BYTES) -> dict[str, Any]:
    """`root/file` の先頭 `limit` バイトを文字にして返す。返り: `{"text", "truncated"}`。"""
    if not isinstance(file, str) or not split_rel(file):
        raise BadRequest("file を指定してください")
    target = resolve_in(root, file)
    check_visible(file)
    if not target.is_file():
        raise NotFound(f"ファイルがありません: {file}")
    try:
        with open(target, "rb") as f:
            data = f.read(limit + 1)
    except OSError as e:
        raise NotFound(f"ファイルを読めません: {e}") from e
    truncated = len(data) > limit
    data = data[:limit]
    if b"\x00" in data:
        raise Binary("テキストではないファイルです")
    text = codecs.getincrementaldecoder("utf-8")(errors="replace").decode(data, final=not truncated)
    return {"text": text, "truncated": truncated}
