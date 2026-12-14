"""作業ファイルの読み込み（共有フラグ付き）と保存（一時ファイル→`os.replace`・5 世代）。

- 読みは**バイト列に読んでから閉じる**（ハンドルを持ち続けない）。Windows では `FILE_SHARE_READ |
  FILE_SHARE_WRITE | FILE_SHARE_DELETE` 付きで開く（OneDrive 配下や他アプリで開いている間の読み失敗を回避）。
- 保存は `SAVE_STRATEGY`（`"atomic_replace"`）に従い、一時ファイルへ書き出してから `os.replace` で差し替える。
  失敗時に一時ファイルが残らないよう `finally` で必ず消す。
- 世代は保存の直前に取る。保存が PermissionError で失敗したときは取った世代を消す。
"""
from __future__ import annotations

import logging
import os
import secrets
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

SAVE_STRATEGY = "atomic_replace"
KEEP_GENERATIONS = 5


class SaveBlocked(Exception):
    """保存（または読み）が PermissionError で止まった＝他アプリが作業ファイルを開いている。"""

    def __init__(self, path: Path, cause: BaseException):
        super().__init__(f"{path} へ書けません（PowerPoint 等で開いている可能性）: {cause}")
        self.path = path
        self.cause = cause


class SaveFailed(Exception):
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
# 世代（history/）
# ---------------------------------------------------------------------------

def list_generations(history_dir: Path) -> list[dict]:
    """世代の一覧（新しい順）。`{name, size, saved_at(ISO)}`。"""
    if not history_dir.is_dir():
        return []
    out = []
    for f in sorted(history_dir.glob("*.pptx"), key=lambda p: p.name, reverse=True):
        try:
            st = f.stat()
        except OSError:
            continue
        out.append({
            "name": f.name,
            "size": st.st_size,
            "saved_at": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
        })
    return out


def _prune(history_dir: Path, keep: int) -> None:
    gens = sorted(history_dir.glob("*.pptx"), key=lambda p: p.name)
    for old in gens[: max(0, len(gens) - keep)]:
        try:
            old.unlink()
        except OSError as exc:
            logger.warning("history prune failed for %s: %s", old, exc)


def _snapshot_generation(target: Path, history_dir: Path, now: datetime) -> Path | None:
    """保存直前の現行ファイルを世代として写す。現行ファイルが無ければ何もしない。"""
    try:
        data = read_shared(target)
    except FileNotFoundError:
        return None
    history_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S-") + f"{now.microsecond // 1000:03d}"
    dest = history_dir / f"{stamp}.pptx"
    n = 0
    while dest.exists():
        n += 1
        dest = history_dir / f"{stamp}-{n}.pptx"
    dest.write_bytes(data)
    return dest


def keep_generation(target: Path) -> Path | None:
    """丸ごと入れ替える前の `target` を隣の `history/` に写す（新しい順に `KEEP_GENERATIONS` 個まで）。無ければ None。"""
    history = Path(target).parent / "history"
    kept = _snapshot_generation(Path(target), history, datetime.now())
    _prune(history, KEEP_GENERATIONS)
    return kept


# ---------------------------------------------------------------------------
# 保存
# ---------------------------------------------------------------------------

def save_bytes(
    data: bytes,
    target: str | os.PathLike,
    history_dir: str | os.PathLike | None = None,
    *,
    keep: int = KEEP_GENERATIONS,
    now: Callable[[], datetime] = datetime.now,
) -> None:
    """`data` を `target` へ保存する（世代 → 一時ファイル → `os.replace`）。

    - `os.replace` が PermissionError なら `SaveBlocked`（元ファイルは無傷・一時ファイルと世代は消す）
    - それ以外の OSError は `SaveFailed`
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    hist = Path(history_dir) if history_dir is not None else None
    if SAVE_STRATEGY in ("atomic_replace", "tmp_replace"):
        tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    else:
        tmp = None

    generation: Path | None = None
    committed = False
    try:
        if hist is not None:
            try:
                generation = _snapshot_generation(target, hist, now())
            except PermissionError as exc:
                raise SaveBlocked(target, exc) from exc
        if tmp is not None:
            try:
                with open(tmp, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
            except OSError as exc:
                raise SaveFailed(f"一時ファイルを書けません: {tmp}（{exc}）") from exc
            try:
                os.replace(tmp, target)
            except PermissionError as exc:
                raise SaveBlocked(target, exc) from exc
            except OSError as exc:
                raise SaveFailed(f"差し替えに失敗しました: {target}（{exc}）") from exc
        else:
            try:
                with open(target, "wb") as f:
                    f.write(data)
            except PermissionError as exc:
                raise SaveBlocked(target, exc) from exc
            except OSError as exc:
                raise SaveFailed(f"保存に失敗しました: {target}（{exc}）") from exc
        committed = True
    finally:
        if tmp is not None and tmp.exists():
            try:
                tmp.unlink()
            except OSError as exc:
                logger.warning("temporary save file could not be removed: %s (%s)", tmp, exc)
        if not committed and generation is not None:
            try:
                generation.unlink()
            except OSError as exc:
                logger.warning("history generation rollback failed: %s (%s)", generation, exc)
    if hist is not None:
        _prune(hist, keep)
