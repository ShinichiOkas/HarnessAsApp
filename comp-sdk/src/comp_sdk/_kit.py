"""Bundled UI kit catalog, safe `/_sdk/kit/<rel>` resolution, and HTML `<head>` injection."""
from __future__ import annotations

import html
import json
import os
import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from ._types import CSRF_META_NAME, SCRIBE_PROTOCOL, DefinitionError

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
KIT_MANIFEST_NAME = "comp-kit.json"
KIT_URL_PREFIX = "/_sdk/kit"

_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_DOCTYPE_RE = re.compile(r"<!doctype\b[^>]*>", re.IGNORECASE)


def _norm(p: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(p)))


def _inside(path: Path, folder: Path) -> bool:
    rp = _norm(os.path.realpath(str(path)))
    rf = _norm(os.path.realpath(str(folder))).rstrip("\\/")
    return rp == rf or rp.startswith(rf + os.sep)


def _clean_rel(rel: str) -> str | None:
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
        return None
    if rel.startswith("/") or PureWindowsPath(rel).drive or PureWindowsPath(rel).root:
        return None
    parts = PurePosixPath(rel).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        return None
    return PurePosixPath(*parts).as_posix()


class KitCatalog:
    """Loads `comp-kit.json`, resolves safe asset paths, and injects tags into HTML."""

    def __init__(self, assets_dir: Path | None = None) -> None:
        self._assets_dir = Path(assets_dir or ASSETS_DIR).resolve()
        manifest_path = self._assets_dir / KIT_MANIFEST_NAME
        data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("groups"), dict):
            raise DefinitionError(f"invalid {KIT_MANIFEST_NAME}: missing 'groups' object")
        self._raw: dict[str, Any] = data
        self._groups: dict[str, dict[str, Any]] = data["groups"]
        self._always_groups: tuple[str, ...] = tuple(
            name for name, cfg in self._groups.items() if isinstance(cfg, dict) and cfg.get("always") is True
        )
        all_files: set[str] = set()
        for cfg in self._groups.values():
            if isinstance(cfg, dict):
                for f in cfg.get("files") or ():
                    cleaned = _clean_rel(str(f))
                    if cleaned:
                        all_files.add(cleaned)
        self._all_files: frozenset[str] = frozenset(all_files)

    @property
    def assets_dir(self) -> Path:
        return self._assets_dir

    @property
    def group_names(self) -> tuple[str, ...]:
        return tuple(self._groups.keys())

    @property
    def scribe_protocol(self) -> int:
        sc = self._groups.get("scribe")
        if isinstance(sc, dict) and isinstance(sc.get("scribe_protocol"), int):
            return int(sc["scribe_protocol"])
        return SCRIBE_PROTOCOL

    def validate_groups(self, groups: Sequence[str]) -> tuple[str, ...]:
        unknown = [g for g in groups if g not in self._groups]
        if unknown:
            raise DefinitionError(
                f"unknown ui.kit group(s): {unknown} (available: {list(self._groups.keys())})"
            )
        return tuple(groups)

    def _effective_groups(self, groups: Sequence[str]) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for g in (*self._always_groups, *groups):
            if g in self._groups and g not in seen:
                seen.add(g)
                ordered.append(g)
        return ordered

    def allowed_files(self, groups: Sequence[str] | None = None) -> frozenset[str]:
        if groups is None:
            return self._all_files
        out: set[str] = set()
        for g in self._effective_groups(groups):
            cfg = self._groups[g]
            for f in cfg.get("files") or ():
                cleaned = _clean_rel(str(f))
                if cleaned:
                    out.add(cleaned)
        return frozenset(out)

    def inject_paths(self, groups: Sequence[str]) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for g in self._effective_groups(groups):
            cfg = self._groups[g]
            for f in cfg.get("inject") or ():
                cleaned = _clean_rel(str(f))
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    ordered.append(cleaned)
        return ordered

    def resolve(self, rel: str, groups: Sequence[str] | None = None) -> Path | None:
        cleaned = _clean_rel(rel)
        if cleaned is None:
            return None
        if cleaned not in self.allowed_files(groups):
            return None
        target = (self._assets_dir / PurePosixPath(cleaned)).resolve()
        if not _inside(target, self._assets_dir) or not target.is_file():
            return None
        return target

    def tags_for(self, groups: Sequence[str] = (), *, csrf_token: str = "") -> str:
        lines: list[str] = []
        if csrf_token:
            lines.append(
                f'<meta name="{html.escape(CSRF_META_NAME, quote=True)}" '
                f'content="{html.escape(csrf_token, quote=True)}">'
            )
        for rel in self.inject_paths(groups):
            href = f"{KIT_URL_PREFIX}/{rel}"
            if rel.lower().endswith(".css"):
                lines.append(f'<link rel="stylesheet" href="{html.escape(href, quote=True)}">')
            elif rel.lower().endswith(".js"):
                lines.append(f'<script src="{html.escape(href, quote=True)}"></script>')
        return "\n".join(lines)

    def inject(self, html_text: str, groups: Sequence[str] = (), *, csrf_token: str = "") -> str:
        snippet = self.tags_for(groups, csrf_token=csrf_token)
        if not snippet:
            return html_text
        m = _HEAD_OPEN_RE.search(html_text)
        if m is not None:
            pos = m.end()
            return f"{html_text[:pos]}\n{snippet}\n{html_text[pos:]}"
        dm = _DOCTYPE_RE.search(html_text)
        if dm is not None:
            pos = dm.end()
            return f"{html_text[:pos]}\n<head>\n{snippet}\n</head>\n{html_text[pos:]}"
        return f"<head>\n{snippet}\n</head>\n{html_text}"


@lru_cache(maxsize=1)
def default_kit() -> KitCatalog:
    return KitCatalog()


def tags_for(groups: Sequence[str] = (), *, csrf_token: str = "") -> str:
    return default_kit().tags_for(groups, csrf_token=csrf_token)


def inject(html_text: str, groups: Sequence[str] = (), *, csrf_token: str = "") -> str:
    return default_kit().inject(html_text, groups, csrf_token=csrf_token)


def resolve_kit_file(rel: str, groups: Sequence[str] | None = None) -> Path | None:
    return default_kit().resolve(rel, groups=groups)
