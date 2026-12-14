"""作業ファイルの読み込み（共有フラグ付き）と保存と、入れ替える前の版の写し（5 世代）。

- 読みは**バイト列に読んでから閉じる**（ハンドルを持ち続けない）。Windows では `FILE_SHARE_READ |
  FILE_SHARE_WRITE | FILE_SHARE_DELETE` 付きで開く（OneDrive 配下や他アプリで開いている間の読み失敗を回避）。
- 保存は `comp_sdk.files` で差し替え、失敗を PPTX の言葉（`SaveBlocked`・`SaveFailed`）に直す。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from comp_sdk import ToolRefused, files

KEEP_GENERATIONS = 5


class SaveBlocked(ToolRefused):
    """保存（または読み）が PermissionError で止まった＝他アプリが作業ファイルを開いている。"""

    def __init__(self, path: Path, cause: BaseException):
        super().__init__(f"{path} へ書けません（PowerPoint 等で開いている可能性）: {cause}")
        self.path = path
        self.cause = cause


class SaveFailed(ToolRefused):
    """PermissionError 以外で保存できなかった（ディスク・容量・書き込み禁止フォルダ等）。"""


# ---------------------------------------------------------------------------
# 読み（共有フラグ付き）
# ---------------------------------------------------------------------------

def _read_win32_shared(path: Path) -> bytes:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    GENERIC_READ = 0x80000000
    FILE_SHARE_ALL = 0x1 | 0x2 | 0x4  # READ | WRITE | DELETE
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    INVALID = ctypes.c_void_p(-1).value

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = kernel32.CreateFileW(
        str(path), GENERIC_READ, FILE_SHARE_ALL, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None
    )
    if handle is None or handle == INVALID:
        err = ctypes.get_last_error()
        raise ctypes.WinError(err)
    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    with os.fdopen(fd, "rb") as f:
        return f.read()


def read_shared(path: str | os.PathLike) -> bytes:
    """作業ファイルを共有フラグ付きでバイト列に読む。

    読みの PermissionError はそのまま `PermissionError` で上げる。不在は `FileNotFoundError`。
    """
    p = Path(path)
    if sys.platform == "win32":
        try:
            return _read_win32_shared(p)
        except OSError as exc:
            if isinstance(exc, (PermissionError, FileNotFoundError)):
                raise
            if getattr(exc, "winerror", None) in (5, 32, 33):
                raise PermissionError(exc.errno, str(exc), str(p)) from exc
            if getattr(exc, "winerror", None) in (2, 3):
                raise FileNotFoundError(exc.errno, str(exc), str(p)) from exc
            raise
    return p.read_bytes()


# ---------------------------------------------------------------------------
# 保存
# ---------------------------------------------------------------------------

def keep_generation(target: Path) -> Path | None:
    """丸ごと入れ替える前の `target` を隣の `history/` に写す（新しい順に `KEEP_GENERATIONS` 個まで）。無ければ None。"""
    try:
        return files.keep_generation(target, Path(target).parent / "history", keep=KEEP_GENERATIONS)
    except OSError as exc:
        raise SaveFailed(f"入れ替える前の版を残せません: {target}（{exc}）") from exc


def save_bytes(data: bytes, target: str | os.PathLike) -> None:
    """`data` を `target` へ保存する。失敗しても元のファイルは無傷。

    他アプリが開いていて差し替えられなければ `SaveBlocked`、それ以外の失敗は `SaveFailed`。
    """
    target = Path(target)
    try:
        files.write_atomic(target, data)
    except PermissionError as exc:
        raise SaveBlocked(target, exc) from exc
    except OSError as exc:
        raise SaveFailed(f"保存に失敗しました: {target}（{exc}）") from exc
