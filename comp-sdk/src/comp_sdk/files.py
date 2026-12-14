"""Writing files whole or not at all: small records, and files a person or the AI asked to export."""
from __future__ import annotations

import contextlib
import glob
import json
import logging
import os
import re
import secrets
import shutil
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from ._types import ToolRefused

__all__ = ["export_target", "keep_generation", "replacing", "safe_stem", "write_atomic", "write_export", "write_json"]

logger = logging.getLogger(__name__)

_STEM_MAX = 80
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_REPLACE_TRIES = 20
_REPLACE_WAIT_S = 0.03


@contextlib.contextmanager
def replacing(path: str | os.PathLike[str]) -> Iterator[Path]:
    """Yields a temporary path beside `path`; what the block wrote there becomes `path` when the block ends.

    After an exception, or when another program holds `path` (`PermissionError`), the old file is untouched.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{secrets.token_hex(4)}.comp-tmp")
    try:
        yield tmp
        for left in range(_REPLACE_TRIES - 1, -1, -1):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:  # a virus scanner or an indexer holds it for a moment
                if not left:
                    raise
                time.sleep(_REPLACE_WAIT_S)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def write_atomic(path: str | os.PathLike[str], data: bytes) -> None:
    """Replace `path` with `data`; after a failure the old file is untouched. Creates the folder. Raises `OSError`."""
    with replacing(path) as tmp:
        tmp.write_bytes(data)


def keep_generation(path: str | os.PathLike[str], folder: str | os.PathLike[str], *, keep: int) -> Path | None:
    """Copy `path` into `folder` before it is replaced, and drop all but the newest `keep` copies.

    Returns the copy, or None if there is no such file yet. Raises `OSError`.
    """
    p, to = Path(path), Path(folder)
    if not p.is_file():
        return None
    to.mkdir(parents=True, exist_ok=True)
    copy = to / f"{p.stem}.{datetime.now():%Y%m%d-%H%M%S.%f}{p.suffix}"
    shutil.copy2(p, copy)
    for old in sorted(to.glob(f"{glob.escape(p.stem)}.*{p.suffix}"))[:-keep]:
        with contextlib.suppress(OSError):
            old.unlink(missing_ok=True)
    return copy


def write_json(path: str | os.PathLike[str], obj: Any, *, indent: int | None = 2) -> None:
    """`write_atomic` for a JSON record."""
    write_atomic(path, json.dumps(obj, ensure_ascii=False, indent=indent).encode("utf-8"))


def safe_stem(name: object, default: str) -> str:
    """A document name or title as a file name without its extension, valid on Windows; `default` if nothing is left."""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name or ""))
    s = re.sub(r"\s+", " ", s).strip(" .")[:_STEM_MAX].strip(" .")
    if not s.replace("_", ""):
        return default
    return f"_{s}" if s.split(".")[0].upper() in _RESERVED else s


def export_target(path: str, suffix: str) -> Path:
    """The file to export to for an absolute `path` somebody gave; `suffix` (`.md`) is put on if it is missing."""
    cleaned = str(path or "").strip().strip('"')
    if not cleaned or "\x00" in cleaned or not os.path.isabs(cleaned):
        raise ToolRefused("書き出し先のパス（絶対パス）が要ります。")
    target = Path(cleaned)
    if target.suffix.lower() != suffix:
        target = target.with_suffix(suffix)
    if target.is_dir():
        raise ToolRefused("書き出し先がフォルダです。ファイル名を指定してください。")
    return target


def write_export(target: Path, data: bytes) -> Path:
    """`write_atomic` whose failure is a refusal the person and the AI can read."""
    try:
        write_atomic(target, data)
    except OSError as exc:
        logger.error("degraded: export to %s failed: %s", target, exc)
        raise ToolRefused(f"書き出せませんでした（{exc}）。") from exc
    logger.info("exported %s (%d bytes)", target, len(data))
    return target
