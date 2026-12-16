"""The stored content of each revision of one document.

`<rev>.json` holds a whole version. A large document writes `<rev>.patch` instead: one JSON line
`{"base", "head", "tail", "crc"}` and the bytes that replace the middle of version `base`. Every edit of a
1 MB document would otherwise keep another 1 MB.
"""
from __future__ import annotations

import json
import os
import re
import zlib
from pathlib import Path

#: Smaller documents are always stored whole
PATCH_MIN_BYTES = 64 * 1024
#: A whole version is stored again after this many patches, so that reading one stays short
PATCH_CHAIN_MAX = 50
_VERSION_FILE = re.compile(r"(\d+)\.(?:json|patch)")


class VersionFiles:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._last: tuple[int, bytes, int] | None = None  # revision, content, patches since a whole version

    def write(self, revision: int, data: bytes) -> None:
        last, self._last = self._last, None  # stays unset when writing fails: the next version is whole
        middle = None
        depth = 0
        if last is not None and last[2] < PATCH_CHAIN_MAX:
            base, old, depth = last
            head = _common(old, data)
            tail = _common(old[head:], data[head:], end=True)
            middle = data[head:len(data) - tail]
        if middle is not None and len(middle) < len(data) // 4:
            info = {"base": base, "head": head, "tail": tail, "crc": zlib.crc32(data)}
            _replace(self._folder / f"{revision}.patch", json.dumps(info).encode() + b"\n" + middle)
            stale, depth = f"{revision}.json", depth + 1
        else:
            _replace(self._folder / f"{revision}.json", data)
            stale, depth = f"{revision}.patch", 0
        (self._folder / stale).unlink(missing_ok=True)  # left by a run that died before the index line
        if len(data) >= PATCH_MIN_BYTES:
            self._last = (revision, data, depth)


def read_version(folder: Path, revision: int) -> bytes | None:
    """The content of `revision`, or None when a file it needs is missing or damaged."""
    patches: list[tuple[dict, bytes]] = []
    while not (folder / f"{revision}.json").is_file():
        found = _patch(folder, revision)
        if found is None or len(patches) > PATCH_CHAIN_MAX:
            return None
        patches.append(found)
        revision = found[0]["base"]
    try:
        data = (folder / f"{revision}.json").read_bytes()
    except OSError:
        return None
    for info, middle in reversed(patches):
        data = data[:info["head"]] + middle + data[len(data) - info["tail"]:]
        if zlib.crc32(data) != info["crc"]:
            return None
    return data


def remove_versions(folder: Path, keep: set[int]) -> None:
    """Delete every stored version that neither is in `keep` nor is needed to read one that is."""
    needed = set(keep)
    for revision in keep:
        while revision - 1 not in keep:  # a run of kept versions can start on a patch of an older one
            found = _patch(folder, revision)
            if found is None:
                break
            revision = found[0]["base"]
            needed.add(revision)
    for p in folder.iterdir():
        m = _VERSION_FILE.fullmatch(p.name)
        if m and int(m[1]) not in needed:
            try:
                p.unlink()
            except OSError:
                pass


def _patch(folder: Path, revision: int) -> tuple[dict, bytes] | None:
    try:
        head, _, middle = (folder / f"{revision}.patch").read_bytes().partition(b"\n")
        info = json.loads(head)
        return (info, middle) if 0 < info["base"] < revision else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _common(a: bytes, b: bytes, *, end: bool = False) -> int:
    """How many bytes `a` and `b` share at the start (or at the end)."""
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        same = a[len(a) - mid:len(a) - lo] == b[len(b) - mid:len(b) - lo] if end else a[lo:mid] == b[lo:mid]
        lo, hi = (mid, hi) if same else (lo, mid - 1)
    return lo


def _replace(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
