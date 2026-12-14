"""Read-only data mount table for `/_sdk/data/<name>/<path>` with path traversal protection."""
from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote

from ._types import DefinitionError

_MOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")


def _norm(p: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(p)))


def _inside(path: Path, folder: Path) -> bool:
    rp = _norm(os.path.realpath(str(path)))
    rf = _norm(os.path.realpath(str(folder))).rstrip("\\/")
    return rp == rf or rp.startswith(rf + os.sep)


class DataMounts:
    """Manages named read-only static data mounts under `/_sdk/data/<name>/<path>`."""

    def __init__(self) -> None:
        self._mounts: dict[str, Path] = {}

    def mount(self, name: str, directory: Path) -> None:
        if not isinstance(name, str) or not _MOUNT_NAME_RE.match(name):
            raise DefinitionError(f"invalid data mount name: {name!r}")
        if name in self._mounts:
            raise DefinitionError(f"data mount {name!r} is already registered")
        self._mounts[name] = Path(directory).resolve()

    def names(self) -> tuple[str, ...]:
        return tuple(self._mounts.keys())

    def directory(self, name: str) -> Path | None:
        return self._mounts.get(name)

    def url(self, name: str, rel: str, version: object = None) -> str:
        """URL the GUI loads `rel` from. `version` defeats the browser cache when the file is rewritten."""
        if name not in self._mounts:
            raise DefinitionError(f"unknown data mount: {name!r} (call app.serve_data first)")
        path = quote(str(rel).replace("\\", "/").lstrip("/"), safe="/")
        tail = f"?v={quote(str(version), safe='')}" if version not in (None, "") else ""
        return f"/_sdk/data/{name}/{path}{tail}"

    def resolve(self, name: str, rel: str) -> Path | None:
        base = self._mounts.get(name)
        if base is None or not base.is_dir():
            return None
        if not isinstance(rel, str) or not rel or "\x00" in rel:
            return None
        norm_rel = rel.replace("\\", "/")
        if norm_rel.startswith("/") or PureWindowsPath(rel).drive or PureWindowsPath(rel).root:
            return None
        parts = PurePosixPath(norm_rel).parts
        if not parts or any(p in ("", ".", "..") for p in parts):
            return None
        target = (base / PurePosixPath(*parts)).resolve()
        if not _inside(target, base) or not target.is_file():
            return None
        return target
