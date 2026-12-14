"""What every Markdown companion needs around the board of `markdown_board`: expertise, export and sync.

`expertise_kwargs` builds the arguments of `app.expertise(...)`, and `MarkdownFiles` moves the open document
out to a `.md` file and back in. The page side of the same apps is the `md-editor` UI kit (`CompMdEditor`).
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import markdown_board as MB
from ._types import Op, ToolRefused
from .files import export_target, write_export

__all__ = ["MarkdownFiles", "expertise_kwargs", "op_json"]


def op_json(op: Op) -> str:
    """An op as the one-line JSON shown in `ops_notes`."""
    return json.dumps(op, ensure_ascii=False)


def expertise_kwargs(package: str, *, name: str, system: str, ops_notes: str) -> dict[str, Any]:
    """Arguments of `app.expertise(...)`: the board's op reference followed by the app's own `ops_notes`.

    `package` is the app's import package; its `expertise/` folder holds `rules/` and `reference/`.
    """
    return {
        "system": system,
        "ops_doc": MB.OPS_DOC.rstrip("\n") + "\n\n" + ops_notes,
        "name": name,
        "knowledge_dir": f"{package}/expertise",
    }


class MarkdownFiles:
    """Exports the open document to a `.md` file and syncs an outside `.md` file into it.

    `encode(text)` turns the board text into the text to export (e.g. embed images). `decode(raw, path)` turns
    the bytes of an outside file into the form the board keeps. Both run off the event loop.
    """

    def __init__(
        self,
        app: Any,
        *,
        max_bytes: int,
        encode: Callable[[str], str] | None = None,
        decode: Callable[[bytes, Path], bytes] | None = None,
    ) -> None:
        self._app = app
        self._max_bytes = max_bytes
        self._encode = encode
        self._decode = decode

    async def export(self, path: str = "") -> dict[str, Any]:
        """Write the open document to the absolute `path`, or to `exports/<name>.md` of the home if it is empty."""
        snap = self._open_document("文書が開いていません。{docs} の open か new で開くか作ってください。")
        text = MB.text_of(snap.doc)
        cleaned = (path or "").strip()
        if cleaned:
            target = export_target(cleaned, ".md")
            data = await asyncio.to_thread(self._export_bytes, text)
            return _exported(await asyncio.to_thread(write_export, target, data), len(data))
        data = await asyncio.to_thread(self._export_bytes, text)
        filename = f"{snap.name}.md"
        home = self._app.home
        if home is None:
            target = Path(self._app.data_dir) / "exports" / filename
            return _exported(await asyncio.to_thread(write_export, target, data), len(data))
        return _exported(await home.write_export(filename, data), len(data))

    async def sync(self, source_path: str) -> dict[str, Any]:
        """Merge the `.md` file at `source_path` into the open document.

        `kept` lists changes by others that the file did not know about; they stay on the board, and `message`
        says so.
        """
        cleaned = (source_path or "").strip().strip('"')
        if not cleaned:
            raise ToolRefused("sync には source_path（読み込む .md ファイルのパス）が必要です。")
        src = Path(cleaned)
        if not src.is_file():
            raise ToolRefused(f"ファイルが見つかりません: {src}")
        self._open_document("文書が開いていません。先に {docs} の open か new で文書を開いてください。")
        try:
            new_doc = await asyncio.to_thread(self._read, src)
        except Exception as exc:  # noqa: BLE001
            raise ToolRefused(f"外部ファイルを読めませんでした（{type(exc).__name__}: {exc}）。") from exc

        source = str(src.resolve())
        merge = await self._app.home.merge_outside(new_doc, by="agent", note=f"外部ファイルから同期: {src.name}")
        if merge.result is None:
            raise ToolRefused("外部ファイルとの差を取れませんでした。盤は変えていません。")
        out = {**merge.result.to_json(), "changed": bool(getattr(merge.result, "applied", ())), "source_path": source}
        if out["ok"] and not out["changed"] and not merge.message():
            out["summary"] = "変更なし"
        if merge.message():
            out["message"] = merge.message()
        if merge.kept:
            out["kept"] = [{"revision": c.revision, "by": c.by, "summary": c.summary} for c in merge.kept]
        return out

    def _open_document(self, closed: str) -> Any:
        board = self._app.board
        if board is None:
            raise ToolRefused("盤がまだ使えません（アプリの準備中です）。")
        snap = board.snapshot()
        if snap is None:
            raise ToolRefused(closed.format(docs=f"{self._app.manifest.tool_prefix}_docs"))
        return snap

    def _read(self, src: Path) -> dict[str, Any]:
        raw = src.read_bytes()
        doc, _how = MB.from_file(self._decode(raw, src) if self._decode else raw)
        return doc

    def _export_bytes(self, text: str) -> bytes:
        data = (self._encode(text) if self._encode else text).encode("utf-8")
        if len(data) > self._max_bytes:
            raise ToolRefused(f"書き出す中身が大きすぎます（{self._max_bytes // (1024 * 1024)}MB まで）。")
        return data


def _exported(target: Path, size: int) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "ok",
        "file_path": str(target.absolute()),
        "file_name": target.name,
        "size": size,
    }
