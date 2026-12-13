"""資料フォルダの登録・永続化・ツリー走査・ローカル RAG 検索（`comp_note_sources` の実体）。

文書ごとに `data_dir / "note_folders" / f"{doc_id}.json"` へ
`{"folders": [path, ...], "excluded": ["norm_folder::rel", ...]}` を保存し、
`RagEngine`（SQLite 転置索引）と `tree`（安全なフォルダ走査）を連携させる。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import rag as rag_mod
from . import tree
from .rag import RagEngine
from .tree import TreeError, norm_key

logger = logging.getLogger("comp_note.sources")

OPEN_TIMEOUT = 30.0
#: OS の既定アプリで開かない拡張子（実行可能ファイル等）
UNSAFE_SUFFIXES: frozenset[str] = frozenset({
    ".exe", ".com", ".bat", ".cmd", ".msi", ".scr", ".ps1", ".psm1",
    ".vbs", ".vbe", ".wsf", ".wsh", ".hta", ".lnk", ".pif", ".reg",
    ".jar", ".dll", ".cpl", ".msc", ".sh", ".command", ".app", ".appref-ms", ".url",
})


class Forbidden(TreeError):
    code = "forbidden"


class Unsafe(TreeError):
    code = "unsafe"


def _fail(message: str, code: str = "error", **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": message, "code": code, **extra}


def _norm_rel(rel: str) -> str:
    return "/".join(tree.split_rel(rel or ""))


def _exclude_key(folder: str, rel: str) -> str:
    return f"{norm_key(folder)}::{_norm_rel(rel)}"


def _folder_entry(status_dict: dict[str, Any]) -> dict[str, Any]:
    path = str(status_dict.get("path", ""))
    out: dict[str, Any] = {
        "path": path,
        "name": status_dict.get("name") or Path(path).name or path,
        "status": status_dict.get("status", "not_started"),
        "indexed": int(status_dict.get("indexed", 0)),
        "total": int(status_dict.get("total", 0)),
        "pending": int(status_dict.get("pending", 0)),
        "error": int(status_dict.get("error", 0)),
        "last_scan": status_dict.get("last_scan"),
        "usable": bool(status_dict.get("usable", True)),
        "target": False,
        "kind": "folder",
    }
    if status_dict.get("reason"):
        out["reason"] = status_dict["reason"]
    return out


def _open_in_os(target: str) -> None:
    """OS 既定のアプリ／ファイルマネージャーで開く（ブロッキング呼び出し。`to_thread` 経由で実行）。"""
    if sys.platform == "win32":
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["open", target], check=True, timeout=OPEN_TIMEOUT)
    else:
        subprocess.run(["xdg-open", target], check=True, timeout=OPEN_TIMEOUT)


class Sources:
    """文書ごとの登録フォルダ・除外ファイル管理と RAG 検索の実装。"""

    def __init__(self, app: Any, rag: RagEngine) -> None:
        self.app = app
        self.rag = rag

    # --- 永続化（文書ごと JSON） -----------------------------------------
    def _current_doc_id(self) -> str:
        board = self.app.board
        if board is not None:
            snap = board.snapshot()
            if snap is not None and snap.doc_id:
                return str(snap.doc_id)
        return "_default"

    def _state_path(self, doc_id: str | None = None) -> Path:
        did = doc_id or self._current_doc_id()
        safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in did)
        return Path(self.app.data_dir) / "note_folders" / f"{safe}.json"

    def _load_state_sync(self, doc_id: str | None = None) -> dict[str, list[str]]:
        p = self._state_path(doc_id)
        if not p.is_file():
            return {"folders": [], "excluded": []}
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("sources: failed to load %s: %s", p, exc)
            return {"folders": [], "excluded": []}
        folders = [str(x) for x in (raw.get("folders") or []) if isinstance(x, str) and x.strip()]
        excluded = [str(x) for x in (raw.get("excluded") or []) if isinstance(x, str) and "::" in x]
        return {"folders": folders, "excluded": excluded}

    def _save_state_sync(self, state: dict[str, list[str]], doc_id: str | None = None) -> None:
        p = self._state_path(doc_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        payload = {
            "folders": list(dict.fromkeys(state.get("folders") or [])),
            "excluded": sorted(set(state.get("excluded") or [])),
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    def _find_registered_sync(self, path: str, doc_id: str | None = None) -> str | None:
        if not isinstance(path, str) or not path.strip():
            raise tree.BadRequest("path を指定してください")
        key = norm_key(path)
        state = self._load_state_sync(doc_id)
        for p in state["folders"]:
            if norm_key(p) == key:
                return p
        return None

    async def _require_registered(self, path: str) -> str:
        found = await asyncio.to_thread(self._find_registered_sync, path)
        if found is None:
            raise tree.Outside("この文書に登録された資料フォルダではありません")
        return found

    # --- 8 actions -------------------------------------------------------
    async def do_list(self) -> dict[str, Any]:
        doc_id = self._current_doc_id()

        def _work() -> list[dict[str, Any]]:
            state = self._load_state_sync(doc_id)
            return [_folder_entry(self.rag.folder_status(Path(p))) for p in state["folders"]]

        folders = await asyncio.to_thread(_work)
        return {
            "ok": True,
            "folders": folders,
            "busy_indexing": False,
        }

    async def do_add(self, caller: str, path: str) -> dict[str, Any]:
        _ = caller
        if not isinstance(path, str) or not path.strip():
            raise tree.BadRequest("path を指定してください")
        doc_id = self._current_doc_id()

        def _work() -> dict[str, Any]:
            full = str(Path(path.strip().strip('"')).resolve())
            if not os.path.isdir(full):
                raise tree.NotFound(f"フォルダがありません: {full}")
            state = self._load_state_sync(doc_id)
            key = norm_key(full)
            if not any(norm_key(p) == key for p in state["folders"]):
                state["folders"].append(full)
                self._save_state_sync(state, doc_id)
            status = self.rag.index_folder(Path(full), full=False)
            return {"ok": True, "folder": _folder_entry(status)}

        return await asyncio.to_thread(_work)

    async def do_remove(self, caller: str, path: str) -> dict[str, Any]:
        _ = caller
        registered = await self._require_registered(path)
        doc_id = self._current_doc_id()

        def _work() -> dict[str, Any]:
            key = norm_key(registered)
            state = self._load_state_sync(doc_id)
            state["folders"] = [p for p in state["folders"] if norm_key(p) != key]
            prefix = f"{key}::"
            state["excluded"] = [e for e in state["excluded"] if not e.startswith(prefix)]
            self._save_state_sync(state, doc_id)
            self.rag.remove_folder(Path(registered))
            return {"ok": True, "removed": True, "path": registered}

        return await asyncio.to_thread(_work)

    async def do_reindex(self, caller: str, path: str, full: bool = False) -> dict[str, Any]:
        _ = caller
        registered = await self._require_registered(path)
        status = await asyncio.to_thread(self.rag.index_folder, Path(registered), full=bool(full))
        return {"ok": True, "folder": _folder_entry(status)}

    async def do_files(self, caller: str, path: str, subdir: str = "") -> dict[str, Any]:
        _ = caller
        registered = await self._require_registered(path)
        doc_id = self._current_doc_id()

        def _work() -> dict[str, Any]:
            root = Path(registered)
            listing = tree.list_dir(root, subdir or "")
            rel_dir = _norm_rel(subdir or "")
            status_map = self.rag.file_statuses(root)
            state = self._load_state_sync(doc_id)
            excluded_set = set(state["excluded"])
            fkey = norm_key(root)
            entries: list[dict[str, Any]] = []
            for e in listing["entries"]:
                rel = f"{rel_dir}/{e['name']}" if rel_dir else e["name"]
                if e["type"] == "file":
                    e["index_status"] = status_map.get(rel)
                    e["excluded"] = f"{fkey}::{rel}" in excluded_set
                else:
                    e["index_status"] = None
                    e["excluded"] = False
                entries.append(e)
            return {"ok": True, "entries": entries, "truncated": listing["truncated"]}

        return await asyncio.to_thread(_work)

    async def do_read(self, caller: str, path: str, file: str) -> dict[str, Any]:
        _ = caller
        registered = await self._require_registered(path)

        def _work() -> dict[str, Any]:
            if not isinstance(file, str) or not tree.split_rel(file):
                raise tree.BadRequest("file を指定してください")
            root = Path(registered)
            target = tree.resolve_in(root, file)
            tree.check_visible(file)
            if not target.is_file():
                raise tree.NotFound(f"ファイルがありません: {file}")
            if target.suffix.lower() in rag_mod.OFFICE_EXTENSIONS:
                try:
                    full_text = rag_mod.extract_text(target)
                except Exception as exc:  # noqa: BLE001
                    raise tree.NotFound(f"Office ファイルを読めませんでした: {exc}") from exc
                limit = tree.PREVIEW_BYTES
                truncated = len(full_text) > limit
                return {"ok": True, "text": full_text[:limit], "truncated": truncated}
            got = tree.preview(root, file)
            return {"ok": True, **got}

        return await asyncio.to_thread(_work)

    async def do_open(self, caller: str, path: str, file: str = "") -> dict[str, Any]:
        if caller != "human":
            logger.warning("refused comp_note_sources open from %s: human only", caller)
            raise Forbidden("AI からは開けません（ユーザーの画面でアプリを開く操作です）")
        registered = await self._require_registered(path)
        root = Path(registered)
        if file:
            target = await asyncio.to_thread(tree.resolve_in, root, file)
            tree.check_visible(file)
            if await asyncio.to_thread(target.is_file) and target.suffix.lower() in UNSAFE_SUFFIXES:
                logger.warning("refused to open %s (unsafe suffix %s)", target, target.suffix)
                raise Unsafe(f"実行できる形式のファイルは開きません: {target.name}")
            if not await asyncio.to_thread(target.exists):
                raise tree.NotFound(f"ファイルがありません: {file}")
        else:
            target = root
        try:
            await asyncio.wait_for(asyncio.to_thread(_open_in_os, str(target)), OPEN_TIMEOUT)
        except (OSError, subprocess.SubprocessError, asyncio.TimeoutError) as exc:
            logger.warning("degraded: could not open %s (%s: %s)", target, type(exc).__name__, exc)
            return _fail(f"開けませんでした（{type(exc).__name__}）", "open_failed")
        return {"ok": True, "opened": str(target)}

    async def do_search(self, query: str, *, top_k: int = 8, path: str = "") -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise tree.BadRequest("query を指定してください")
        k = max(1, min(int(top_k or 8), 50))
        doc_id = self._current_doc_id()

        target_folders: list[Path]
        if path and path.strip():
            registered = await self._require_registered(path)
            target_folders = [Path(registered)]
        else:
            state = await asyncio.to_thread(self._load_state_sync, doc_id)
            target_folders = [Path(p) for p in state["folders"]]

        def _work() -> list[dict[str, Any]]:
            state = self._load_state_sync(doc_id)
            excluded = set(state["excluded"])
            return self.rag.search(q, folders=target_folders, excluded=excluded, top_k=k)

        hits = await asyncio.to_thread(_work)
        return {
            "ok": True,
            "query": q,
            "total_hits": len(hits),
            "hits": hits,
        }

    # --- 検索除外（GUI 専用 comp_note_exclude 用） -------------------------
    async def do_exclude(self, action: str = "list", folder: str = "", rel: str = "") -> dict[str, Any]:
        act = (action or "list").strip().lower()
        doc_id = self._current_doc_id()

        if act == "list":
            state = await asyncio.to_thread(self._load_state_sync, doc_id)
            return {"ok": True, "excluded": state["excluded"]}

        if act not in ("exclude", "include"):
            raise tree.BadRequest(f"未知の action です: {action!r}（list / exclude / include）")

        registered = await self._require_registered(folder)
        rel_norm = _norm_rel(rel)
        if not rel_norm:
            raise tree.BadRequest("rel を指定してください")
        ex_key = _exclude_key(registered, rel_norm)

        def _work() -> dict[str, Any]:
            state = self._load_state_sync(doc_id)
            ex_set = set(state["excluded"])
            if act == "exclude":
                ex_set.add(ex_key)
            else:
                ex_set.discard(ex_key)
            state["excluded"] = sorted(ex_set)
            self._save_state_sync(state, doc_id)
            return {
                "ok": True,
                "action": act,
                "key": ex_key,
                "excluded": state["excluded"],
            }

        return await asyncio.to_thread(_work)
