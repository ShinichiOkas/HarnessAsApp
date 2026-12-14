"""Home directory management (`HomeKeeper`): workspace vs scratchpad, atomic local I/O,
debounced autosave, external file modification polling/merging, trash, and exports.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import os
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._board import Board
from ._outside import OutsideMerge
from ._ports import Clock, Pulse
from ._types import (
    AUTOSAVE_DEBOUNCE,
    EXTERNAL_POLL_INTERVAL,
    SCRIBE_DIR,
    Author,
    BoardSnapshot,
    Doc,
    DocEntry,
    Home,
    LoadFn,
    Refusal,
    SaveState,
    ToolRefused,
    WhiteboardSpec,
    iso_at,
    new_doc_id,
    no_doc_message,
)

STATE_FILE = "state.json"
TRASH_DIR = "trash"
EXPORTS_DIR = "exports"
EXTERNAL_KEEP = 50
SWITCH_WAIT_BUSY = 5.0
BUSY_STEP = 0.05

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_UNKNOWN = object()


class HomeIOError(Exception):
    """Local file I/O failure inside a Home."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def text(self) -> str:
        return f"{self.code}: {self.message}"


def _norm(p: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(p)))


def _inside(path: str | os.PathLike[str], folder: str | os.PathLike[str]) -> bool:
    """Return True if resolved realpath of `path` stays inside resolved realpath of `folder`."""
    rp = _norm(os.path.realpath(os.fspath(path)))
    rf = _norm(os.path.realpath(os.fspath(folder))).rstrip("\\/")
    return rp == rf or rp.startswith(rf + os.sep)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _importer_for(spec: WhiteboardSpec, filename: str) -> LoadFn | None:
    if not spec.importers:
        return None
    low = filename.lower()
    for ext, fn in spec.importers.items():
        e = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        if low.endswith(e):
            return fn
    return None


def _importer_suffixes(spec: WhiteboardSpec) -> tuple[str, ...]:
    if not spec.importers:
        return ()
    return tuple(ext if ext.startswith(".") else f".{ext}" for ext in spec.importers)


def _write_atomic(path: str, data: bytes) -> tuple[int, float]:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.comp-tmp")
    tmp.write_bytes(data)
    for attempt in range(20):
        try:
            os.replace(tmp, p)
            break
        except PermissionError:
            if attempt == 19:
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.03)
    st = p.stat()
    return (int(st.st_size), float(st.st_mtime))


def _listdir(folder: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in Path(folder).iterdir():
        try:
            st = c.stat()
        except OSError:
            continue
        out.append(
            {
                "name": c.name,
                "kind": "dir" if c.is_dir() else "file",
                "size": int(st.st_size),
                "mtime": float(st.st_mtime),
            }
        )
    return out


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, obj: Any) -> None:
    _write_atomic(str(path), json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


def _move_cross_drive(src: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(src, str(dst))


def _prune_external(hist: Path, keep: int) -> int:
    try:
        names = sorted(p.name for p in hist.glob("external-*.json"))
    except OSError:
        return 0
    gone = names[:-keep] if keep > 0 and len(names) > keep else []
    n = 0
    for name in gone:
        try:
            (hist / name).unlink(missing_ok=True)
            n += 1
        except OSError:
            pass
    return n


_FRESH_STAMP_S = 2.0  # coarsest file time stamp (FAT)


class _DirectIO:
    """Safe local filesystem I/O with atomic replacement."""

    async def read(self, path: str) -> bytes:
        try:
            return await asyncio.to_thread(Path(path).read_bytes)
        except FileNotFoundError as exc:
            raise HomeIOError("not_found", f"見つかりません: {path}") from exc
        except OSError as exc:
            raise HomeIOError("os_error", str(exc)) from exc

    async def write(self, path: str, data: bytes) -> tuple[int, float]:
        try:
            return await asyncio.to_thread(_write_atomic, path, data)
        except OSError as exc:
            raise HomeIOError("os_error", str(exc)) from exc

    async def listdir(self, folder: str) -> list[dict[str, Any]]:
        try:
            return await asyncio.to_thread(_listdir, folder)
        except FileNotFoundError as exc:
            raise HomeIOError("not_found", f"見つかりません: {folder}") from exc
        except OSError as exc:
            raise HomeIOError("os_error", str(exc)) from exc

    async def stat(self, path: str) -> tuple[int, float] | None:
        try:
            st = await asyncio.to_thread(os.stat, path)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise HomeIOError("os_error", str(exc)) from exc
        return (int(st.st_size), float(st.st_mtime))


@dataclass(frozen=True)
class HomeNotice:
    seq: int
    text: str
    at: str
    kind: str = "info"

    def to_json(self) -> dict[str, Any]:
        return {"seq": self.seq, "text": self.text, "at": self.at, "kind": self.kind}


class HomeKeeper:
    """Manages the active `Home` (`workspace` or `scratchpad`) and open document lifecycle."""

    def __init__(
        self,
        app: Any,
        spec: WhiteboardSpec,
        board: Board,
        *,
        pulse: Pulse,
        clock: Clock,
        chat: Any = None,
        materials: Any = None,
        before_close: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self._app = app
        self._spec = spec
        self._board = board
        self._pulse = pulse
        self._clock = clock
        self._chat = chat
        self._materials = materials
        self._before_close = before_close
        self._log = app.logger
        self._lock = asyncio.Lock()
        self._direct = _DirectIO()
        self._home: Home = self._compute_home()

        self._last_stat: tuple[int, float] | None = None
        self._file_missing = False
        self._halt: str | None = None
        self._pending_ext: bytes | None = None
        self._bad_hash: str | None = None
        self._orphan = False
        self._chat_open = False
        self._sniff_cache: dict[str, tuple[int, float, bool, str | None]] = {}
        self._layer: Any = getattr(spec.dump_fn, "file_layer", None)
        self._ids_cache: dict[str, dict[str, Any]] = {}
        self._assets_done: set[str] = set()

        self._want_save = False
        self._saver: asyncio.Task[None] | None = None
        self._poll: asyncio.Task[None] | None = None
        self._busy = False
        self._started = False

        self._notices: list[HomeNotice] = []
        self._notice_seq = 0
        self._dismissed = 0

        board.on_change(self._on_change)

    @property
    def home(self) -> Home:
        return self._home

    @property
    def orphaned(self) -> bool:
        return self._orphan

    @property
    def halted(self) -> str | None:
        return self._halt

    @property
    def notice(self) -> HomeNotice | None:
        if self._notices and self._notices[-1].seq > self._dismissed:
            return self._notices[-1]
        return None

    def dismiss_notice(self) -> None:
        self._dismissed = self._notice_seq
        self._pulse.bump()

    def notices_since(self, seq: int = 0) -> list[HomeNotice]:
        return [n for n in self._notices if n.seq > seq]

    def _add_notice(self, text: str, kind: str = "info") -> HomeNotice:
        self._notice_seq += 1
        n = HomeNotice(self._notice_seq, text, iso_at(self._clock.now()), kind)
        self._notices.append(n)
        if len(self._notices) > 50:
            del self._notices[:-50]
        self._pulse.bump()
        return n

    def _state_path(self) -> Path:
        return Path(self._app.data_dir) / SCRIBE_DIR / STATE_FILE

    def _scratch_folder(self) -> str:
        return str(Path(self._app.data_dir) / self._spec.scratchpad)

    def _compute_home(self) -> Home:
        ws = getattr(self._app, "workspace_dir", None)
        if ws is not None:
            return Home("workspace", str(Path(ws).resolve()))
        return Home("scratchpad", self._scratch_folder())

    def _entry_name(self, fname: str) -> str:
        sfx = self._spec.suffix
        return fname[: -len(sfx)] if fname.lower().endswith(sfx.lower()) else fname

    def _path_of(self, name: str, home: Home | None = None) -> str:
        base = Path((home or self._home).folder)
        target = base / f"{name}{self._spec.suffix}"
        return str(target)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._home = self._compute_home()
        if self._home.kind == "scratchpad":
            await asyncio.to_thread(lambda: Path(self._home.folder).mkdir(parents=True, exist_ok=True))
        self._log.info("home: %s (%s)", self._home.kind, self._home.folder)
        async with self._lock:
            if self._home.kind == "scratchpad":
                await self._restore_last_active_locked()
        self._poll = asyncio.ensure_future(self._poll_loop())

    async def stop(self) -> None:
        self._started = False
        for t in (self._poll, self._saver):
            if t is not None and not t.done() and t is not asyncio.current_task():
                t.cancel()
        for t in (self._poll, self._saver):
            if t is not None and t is not asyncio.current_task():
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
        self._poll = self._saver = None
        async with self._lock:
            try:
                await self._close_current_locked(save=True)
            except Exception:  # noqa: BLE001
                self._log.exception("home: closing at stop failed")
            await self._board.drain()

    async def _restore_last_active_locked(self) -> None:
        state = await asyncio.to_thread(_read_json, self._state_path())
        la = state.get("last_active") if isinstance(state, dict) else None
        if not isinstance(la, dict):
            return
        path = la.get("path")
        if not isinstance(path, str) or not path or not _inside(path, self._home.folder):
            return
        try:
            data = await self._direct.read(path)
        except HomeIOError:
            return
        doc, _why = await self._parse(data, path=path, home=self._home)
        if doc is None:
            return
        name = self._entry_name(Path(path).name)
        await self._activate_locked(doc, name=name, path=path, home=self._home, by="human", raw=data)

    async def _remember_last_active_locked(self) -> None:
        snap = self._board.snapshot()
        if snap is None or snap.home.kind != "scratchpad" or not snap.path:
            return
        obj = {"last_active": {"path": snap.path, "doc_id": snap.doc_id, "name": snap.name}}
        try:
            await asyncio.to_thread(_write_json, self._state_path(), obj)
        except OSError as exc:
            self._log.warning("home: could not write state.json (%s)", exc)

    async def _forget_last_active_locked(self, deleted_path: str) -> None:
        state = await asyncio.to_thread(_read_json, self._state_path())
        la = state.get("last_active") if isinstance(state, dict) else None
        if isinstance(la, dict) and isinstance(la.get("path"), str) and _norm(la["path"]) == _norm(deleted_path):
            with contextlib.suppress(OSError):
                await asyncio.to_thread(_write_json, self._state_path(), {"last_active": None})

    # ------------------------------------------------------------------
    # Document operations
    # ------------------------------------------------------------------
    async def list_docs(self) -> list[DocEntry] | Refusal:
        home = self._home
        try:
            ents = await self._direct.listdir(home.folder)
        except HomeIOError as exc:
            if exc.code == "not_found" and home.kind == "scratchpad":
                ents = []
            else:
                self._log.warning("home: could not list %s (%s)", home.folder, exc.text())
                return self._refusal(exc)

        snap = self._board.snapshot()
        open_path = _norm(snap.path) if snap is not None and snap.path else None
        sfx = self._spec.suffix.lower()
        cands = [
            e
            for e in ents
            if e.get("kind") != "dir"
            and not str(e.get("name", "")).startswith(".")
            and (
                str(e.get("name", "")).lower().endswith(sfx)
                or _importer_for(self._spec, str(e.get("name", ""))) is not None
            )
        ]

        out: list[DocEntry] = []
        for e in cands:
            name = str(e["name"])
            path = str(Path(home.folder) / name)
            if not _inside(path, home.folder):
                continue
            size, mtime = int(e.get("size", 0)), float(e.get("mtime", 0.0))
            if not name.lower().endswith(sfx):
                out.append(DocEntry(name, path, size, mtime, None, False, importable=True))
                continue
            is_open = open_path is not None and _norm(path) == open_path
            if is_open and snap is not None:
                out.append(DocEntry(self._entry_name(name), path, size, mtime, snap.doc_id, True))
                continue
            ok, doc_id = await self._sniff_entry(path, size, mtime)
            if not ok:
                continue
            out.append(DocEntry(self._entry_name(name), path, size, mtime, doc_id, False))

        out.sort(key=lambda d: (-(d.mtime or 0.0), d.name))
        return out

    async def _sniff_entry(self, path: str, size: int, mtime: float) -> tuple[bool, str | None]:
        hit = self._sniff_cache.get(path)
        if hit is not None and hit[0] == size and hit[1] == mtime:
            return hit[2], hit[3]
        try:
            data = await self._direct.read(path)
        except HomeIOError:
            return False, None
        doc, _why = await self._parse(data, path=path, home=self._home, others=False)
        doc_id = None
        if doc is not None:
            with contextlib.suppress(Exception):
                doc_id = self._spec.id_of_fn(doc)
        self._sniff_cache[path] = (size, mtime, doc is not None, doc_id)
        return doc is not None, doc_id

    async def _parse(
        self,
        data: bytes,
        *,
        path: str | None = None,
        home: Home | None = None,
        others: bool = True,
    ) -> tuple[Doc | None, str | None]:
        spec = self._spec
        layer = self._layer
        try:
            if layer is None:
                doc = spec.load_fn(data)
            else:
                own: dict[str, Any] | None = None
                cands: list[dict[str, Any]] = []
                if path and home is not None:
                    own, cands = await self._read_ids(path, home, others=others)
                doc, _how = await asyncio.to_thread(
                    functools.partial(layer.from_file, data, own, cands, path=path)
                )
        except Exception as exc:  # noqa: BLE001
            return None, f"読めません（{type(exc).__name__}: {exc}）"
        if spec.sniff is not None:
            try:
                ok = bool(spec.sniff(doc))
            except Exception as exc:  # noqa: BLE001
                return None, f"形式を確かめられません（{type(exc).__name__}: {exc}）"
            if not ok:
                return None, "この形式の文書ではありません"
        return doc, None

    # ------------------------------------------------------------------
    # Sidecar paragraph-id & asset layer (`dump.file_layer`)
    # ------------------------------------------------------------------
    def _ids_folder(self, home: Home) -> Path:
        h = hashlib.sha256(_norm(home.folder).encode("utf-8")).hexdigest()[:12]
        return Path(self._app.data_dir) / SCRIBE_DIR / "ids" / h

    @staticmethod
    def _ids_rel(path: str, home: Home) -> str:
        try:
            return os.path.relpath(path, home.folder).replace("\\", "/")
        except ValueError:
            return Path(path).name

    def _ids_path(self, path: str, home: Home) -> Path:
        rel = self._ids_rel(path, home)
        name = hashlib.sha256(rel.lower().encode("utf-8")).hexdigest()[:16] + ".ids.json"
        return self._ids_folder(home) / name

    def _file_bytes(self, doc: Doc, path: str | None = None, home: Home | None = None) -> bytes:
        if self._layer is not None:
            if path is None:
                snap = self._board.snapshot()
                if snap is not None:
                    path, home = snap.path, snap.home
            return self._layer.to_file(doc, path=path)[0]
        return self._spec.dump_fn(doc)

    async def _read_ids(
        self, path: str, home: Home, *, others: bool = True
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        folder = self._ids_folder(home)
        own_p = self._ids_path(path, home)
        rel = self._ids_rel(path, home)
        obj = await asyncio.to_thread(_read_json, own_p)
        if isinstance(obj, dict) and isinstance(obj.get("board"), dict) and obj.get("file") == rel:
            self._ids_cache[_norm(str(own_p))] = obj
            return obj["board"], []
        cands: list[dict[str, Any]] = []
        if isinstance(obj, dict) and isinstance(obj.get("board"), dict):
            cands.append(obj["board"])
        if not others or not await asyncio.to_thread(folder.is_dir):
            return None, cands
        try:
            ents = await asyncio.to_thread(_listdir, str(folder))
        except OSError:
            ents = []
        for e in ents:
            nm = str(e.get("name", ""))
            if e.get("kind") == "dir" or not nm.endswith(".ids.json") or nm == own_p.name:
                continue
            o = await asyncio.to_thread(_read_json, folder / nm)
            if isinstance(o, dict) and isinstance(o.get("board"), dict):
                cands.append(o["board"])
        return None, cands

    async def _keep_ids(self, doc: Doc, path: str | None, home: Home) -> None:
        if self._layer is None or not path:
            return
        try:
            info = self._layer.to_file(doc)[1]
        except Exception as exc:  # noqa: BLE001
            self._log.warning("home: could not keep ids for %s (%s)", path, exc)
            return
        p = self._ids_path(path, home)
        obj = {"file": self._ids_rel(path, home), "board": info}
        key = _norm(str(p))
        if self._ids_cache.get(key) == obj:
            return
        try:
            await asyncio.to_thread(_write_json, p, obj)
            self._ids_cache[key] = obj
        except OSError as exc:
            self._log.warning("home: could not write ids file %s (%s)", p, exc)

    async def _write_assets(self, doc: Doc, path: str | None) -> None:
        fn = getattr(self._layer, "asset_files", None)
        if fn is None or not path:
            return
        try:
            pairs = await asyncio.to_thread(fn, doc, path)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("home: asset_files failed for %s (%s)", path, exc)
            return
        for dest, src in pairs:
            key = _norm(dest)
            if key in self._assets_done:
                continue
            try:
                if await self._direct.stat(dest) is not None:
                    self._assets_done.add(key)
                    continue
            except HomeIOError:
                pass
            try:
                data = await asyncio.to_thread(Path(src).read_bytes)
            except OSError as exc:
                self._assets_done.add(key)
                self._log.warning("home: asset source missing %s (%s)", src, exc)
                continue
            try:
                await self._direct.write(dest, data)
            except HomeIOError as exc:
                self._log.warning("home: could not write asset %s (%s)", dest, exc.text())
                continue
            self._assets_done.add(key)

    async def open_doc(self, name: str, *, by: Author = "human") -> BoardSnapshot | Refusal:
        if isinstance(name, str) and _importer_for(self._spec, name.strip()) is not None:
            return await self._open_importable(name.strip(), by)
        nm = self._clean_name(name)
        if isinstance(nm, Refusal):
            return nm
        await self._wait_not_busy(by)
        async with self._lock:
            home = self._home
            path = self._path_of(nm, home)
            if not _inside(path, home.folder):
                return Refusal("bad_request", "住み家の外のパスは開けません。")
            try:
                data = await self._direct.read(path)
            except HomeIOError as exc:
                if exc.code == "not_found":
                    return Refusal("not_found", f"『{nm}』は住み家にありません。")
                return self._refusal(exc)
            doc, why = await self._parse(data, path=path, home=home)
            if doc is None:
                return Refusal("bad_request", f"『{nm}』は開けません: {why}")
            return await self._activate_locked(doc, name=nm, path=path, home=home, by=by, raw=data)

    async def new_doc(self, name: str = "", *, by: Author = "human") -> BoardSnapshot | Refusal:
        await self._wait_not_busy(by)
        async with self._lock:
            home = self._home
            await asyncio.to_thread(lambda: Path(home.folder).mkdir(parents=True, exist_ok=True))
            taken = await self._taken_names(home)
            if isinstance(taken, Refusal):
                return taken
            if name.strip():
                nm = self._clean_name(name)
                if isinstance(nm, Refusal):
                    return nm
                if nm.lower() in taken:
                    return Refusal("exists", f"『{nm}』は既にあります。", {"suggested": self._free_name(nm, taken)})
            else:
                nm = self._free_name("無題", taken, first_plain=True)
            path = self._path_of(nm, home)
            if not _inside(path, home.folder):
                return Refusal("bad_request", "住み家の外のパスには作れません。")
            doc = self._spec.empty()
            return await self._activate_locked(doc, name=nm, path=path, home=home, by=by, raw=None)

    async def ensure_first_doc(self, name: str) -> BoardSnapshot | None:
        """Create and open `name` when nothing is open and the home holds no document at all."""
        snap = self._board.snapshot()
        if snap is not None:
            return snap
        docs = await self.list_docs()
        if isinstance(docs, Refusal) or docs:
            return None  # unreadable home, or the user picks one from the list
        res = await self.new_doc(name, by="human")
        if isinstance(res, Refusal) and res.code == "exists":  # a file of another format has that name
            res = await self.new_doc(str(res.extra["suggested"]), by="human")
        if isinstance(res, Refusal):
            self._log.warning("home: cannot create the first document %r: %s", name, res.message)
            return None
        self._log.info("home: created the first document %r", res.name)
        return res

    async def import_doc(self, path: str, *, by: Author = "human") -> BoardSnapshot | Refusal:
        if not isinstance(path, str) or not path or not os.path.isabs(path):
            return Refusal("bad_request", "path は絶対パスで渡してください。")
        await self._wait_not_busy(by)
        async with self._lock:
            home = self._home
            inside = _inside(path, home.folder)
            try:
                data = await self._direct.read(path)
            except HomeIOError as exc:
                if exc.code == "not_found":
                    return Refusal("not_found", f"見つかりません: {path}")
                return self._refusal(exc)

            importer = _importer_for(self._spec, path)
            if importer is not None:
                return await self._import_other_locked(importer, data, path, home, by)

            doc, why = await self._parse(data, path=path if inside else None, home=home if inside else None)
            if doc is None:
                return Refusal("bad_request", f"このファイルは取り込めません: {why}{self._importers_hint()}")

            stem = Path(path).stem
            if inside and Path(path).parent.resolve() == Path(home.folder).resolve():
                if not path.lower().endswith(self._spec.suffix.lower()):
                    return Refusal("bad_request", f"拡張子が {self._spec.suffix} のファイルを選んでください。")
                return await self._activate_locked(doc, name=stem, path=str(Path(path)), home=home, by=by, raw=data)

            taken = await self._taken_names(home)
            if isinstance(taken, Refusal):
                return taken
            base = self._clean_name(stem)
            nm = self._free_name(base if isinstance(base, str) else "取り込み", taken, first_plain=True)
            try:
                copy_doc = self._spec.with_id_fn(doc, new_doc_id())
            except Exception as exc:  # noqa: BLE001
                return Refusal("bad_request", f"id を付けられません: {exc}")
            return await self._activate_locked(
                copy_doc, name=nm, path=self._path_of(nm, home), home=home, by=by, raw=None
            )

    def _importers_hint(self) -> str:
        sfx = _importer_suffixes(self._spec)
        return f"（このアプリは {'・'.join(sfx)} からも取り込めます）" if sfx else ""

    async def _import_other_locked(
        self,
        importer: LoadFn,
        data: bytes,
        path: str,
        home: Home,
        by: Author,
    ) -> BoardSnapshot | Refusal:
        try:
            doc = await asyncio.to_thread(importer, data)
        except Exception as exc:  # noqa: BLE001
            return Refusal("bad_request", f"このファイルは取り込めません（{type(exc).__name__}: {exc}）")
        if self._spec.sniff is not None:
            try:
                ok = bool(self._spec.sniff(doc))
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                return Refusal("bad_request", "このファイルは取り込めません（盤の形式ではありません）。")
        taken = await self._taken_names(home)
        if isinstance(taken, Refusal):
            return taken
        base = self._clean_name(Path(path).stem)
        nm = self._free_name(base if isinstance(base, str) else "取り込み", taken, first_plain=True)
        try:
            copy_doc = self._spec.with_id_fn(doc, new_doc_id())
        except Exception as exc:  # noqa: BLE001
            return Refusal("bad_request", f"id を付けられません: {exc}")
        return await self._activate_locked(
            copy_doc, name=nm, path=self._path_of(nm, home), home=home, by=by, raw=None
        )

    async def _open_importable(self, name: str, by: Author) -> BoardSnapshot | Refusal:
        if by != "human":
            return Refusal("human_only", f"『{name}』は他の形式のファイルです。取り込めるのはユーザーだけです。")
        if _BAD_CHARS.search(name) or name.startswith("."):
            return Refusal("bad_request", f"『{name}』は文書の名前に使えません。")
        return await self.import_doc(str(Path(self._home.folder) / name), by=by)

    async def export_json(self, path: str) -> dict[str, Any] | Refusal:
        snap = self._board.snapshot()
        if snap is None:
            return self._no_doc()
        if not isinstance(path, str) or not path or not os.path.isabs(path):
            return Refusal("bad_request", "path は絶対パスで渡してください。")
        try:
            data = self._file_bytes(snap.doc, path, snap.home)
        except Exception as exc:  # noqa: BLE001
            return Refusal("bad_request", f"書き出せません: {exc}")
        try:
            await self._direct.write(path, data)
        except HomeIOError as exc:
            return self._refusal(exc)
        return {"ok": True, "path": path, "size": len(data)}

    async def write_export(self, filename: str, data: bytes) -> Path:
        """Atomically write `data` to `<current_home>/exports/<safe_filename>` and return its `Path`."""
        if not isinstance(filename, str) or not filename.strip():
            raise ToolRefused("書き出しファイル名が空です。")
        raw_name = filename.strip()
        if any(sep in raw_name for sep in ("/", "\\")) or raw_name in (".", "..") or _BAD_CHARS.search(raw_name):
            raise ToolRefused(f"書き出しファイル名に使えない文字が含まれています: {filename!r}")
        stem = Path(raw_name).stem
        if not stem or stem.lower() in _RESERVED:
            raise ToolRefused(f"書き出しファイル名として使えません: {filename!r}")
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("write_export data must be bytes")

        exports_dir = Path(self._home.folder) / EXPORTS_DIR
        await asyncio.to_thread(lambda: exports_dir.mkdir(parents=True, exist_ok=True))
        target = exports_dir / raw_name
        if not _inside(target, exports_dir):
            raise ToolRefused("書き出し先が exports フォルダの外に出ています。")
        try:
            await self._direct.write(str(target), bytes(data))
        except HomeIOError as exc:
            raise ToolRefused(f"書き出しに失敗しました: {exc.message}") from exc
        return target

    async def rename(self, old_name: str, new_name: str) -> DocEntry | Refusal:
        src = self._clean_name(old_name)
        dst = self._clean_name(new_name)
        if isinstance(src, Refusal):
            return src
        if isinstance(dst, Refusal):
            return dst
        async with self._lock:
            home = self._home
            sp, dp = self._path_of(src, home), self._path_of(dst, home)
            if not _inside(sp, home.folder) or not _inside(dp, home.folder):
                return Refusal("bad_request", "住み家の外のファイルは変更できません。")
            taken = await self._taken_names(home)
            if isinstance(taken, Refusal):
                return taken
            if src.lower() not in taken:
                return Refusal("not_found", f"『{src}』は住み家にありません。")
            if dst.lower() in taken and src.lower() != dst.lower():
                return Refusal("exists", f"『{dst}』は既にあります。", {"suggested": self._free_name(dst, taken)})
            try:
                await asyncio.to_thread(os.replace, sp, dp)
            except OSError as exc:
                return Refusal("bad_request", f"名前を変えられません: {exc}")

            snap = self._board.snapshot()
            if snap is not None and snap.path and _norm(snap.path) == _norm(sp):
                self._board.set_location(name=dst, path=dp)
                self._last_stat = None
                await self._remember_last_active_locked()
            st = await self._safe_stat(dp)
            size, mtime = st if isinstance(st, tuple) else (None, None)
            snap = self._board.snapshot()
            is_open = snap is not None and bool(snap.path) and _norm(snap.path) == _norm(dp)
            return DocEntry(dst, dp, size, mtime, snap.doc_id if is_open and snap is not None else None, is_open)

    async def delete(self, name: str) -> dict[str, Any] | Refusal:
        """Move `<home>/<name><suffix>` into `data_dir/scribe/trash/` without physical deletion."""
        nm = self._clean_name(name)
        if isinstance(nm, Refusal):
            return nm
        async with self._lock:
            home = self._home
            sp = self._path_of(nm, home)
            if not _inside(sp, home.folder):
                return Refusal("bad_request", "住み家の外のファイルは削除できません。")
            taken = await self._taken_names(home)
            if isinstance(taken, Refusal):
                return taken
            if nm.lower() not in taken:
                return Refusal("not_found", f"『{nm}』は住み家にありません。")

            stamp = int(self._clock.now() * 1000)
            trash = Path(self._app.data_dir) / SCRIBE_DIR / TRASH_DIR / f"{nm}-{stamp}{self._spec.suffix}"
            snap = self._board.snapshot()
            was_open = bool(snap is not None and snap.path and _norm(snap.path) == _norm(sp))
            if was_open:
                await self._close_current_locked(save=False)
            try:
                await asyncio.to_thread(_move_cross_drive, sp, trash)
            except OSError as exc:
                return Refusal("bad_request", f"削除できません: {exc}")
            await self._forget_last_active_locked(sp)
            self._log.info("home: moved %s to trash %s", sp, trash)
            return {"ok": True, "trashed": str(trash), "was_open": was_open}

    # ------------------------------------------------------------------
    # Banner / conflict resolution operations
    # ------------------------------------------------------------------
    async def overwrite_with_app(self) -> dict[str, Any] | Refusal:
        async with self._lock:
            snap = self._board.snapshot()
            if snap is None:
                return self._no_doc()
            self._halt = None
            self._pending_ext = None
            self._bad_hash = None
            await self._save_locked(check_external=False, force=True)
            snap = self._board.snapshot()
            assert snap is not None
            return {"ok": snap.saved.ok, "saved": snap.saved.to_json()}

    async def accept_external(self) -> BoardSnapshot | Refusal:
        async with self._lock:
            snap = self._board.snapshot()
            if snap is None:
                return self._no_doc()
            data = self._pending_ext
            if data is None or self._halt != "replace_pending":
                return Refusal("not_found", "取り込み待ちの外の中身はありません。")
            doc, why = await self._parse(data, path=snap.path, home=snap.home, others=False)
            if doc is None:
                return Refusal("bad_request", f"外の中身を読めません: {why}")
            res = await self._board.replace(doc, snap.revision, by="external", summary="外の中身で置き換えた")
            if not getattr(res, "ok", False):
                return (
                    res
                    if isinstance(res, Refusal)
                    else Refusal("bad_request", getattr(res, "message", "置き換えられません"))
                )
            self._halt = None
            self._pending_ext = None
            snap = self._board.snapshot()
            assert snap is not None
            self._board.set_saved(SaveState(True, snap.revision, iso_at(self._clock.now()), None, _sha(data)))
            self._kick()
            return snap

    async def save_to_scratchpad(self) -> BoardSnapshot | Refusal:
        async with self._lock:
            snap = self._board.snapshot()
            if snap is None:
                return self._no_doc()
            home = Home("scratchpad", self._scratch_folder())
            await asyncio.to_thread(lambda: Path(home.folder).mkdir(parents=True, exist_ok=True))
            taken = await self._taken_names(home)
            if isinstance(taken, Refusal):
                return taken
            base = self._clean_name(snap.name)
            nm = self._free_name(base if isinstance(base, str) else "文書", taken, first_plain=True)
            path = self._path_of(nm, home)
            try:
                data = self._file_bytes(snap.doc, path, home)
                await self._direct.write(path, data)
            except Exception as exc:  # noqa: BLE001
                return Refusal("bad_request", f"保存できません: {exc}")
            await self._write_assets(snap.doc, path)
            await self._keep_ids(snap.doc, path, home)
            self._board.set_location(path=path)
            doc, _ = await self._parse(data, path=path, home=home)
            self._home = home
            self._orphan = False
            self._add_notice(f"スクラッチパッドに『{nm}』として保存しました")
            return await self._activate_locked(doc, name=nm, path=path, home=home, by="human", raw=data)

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)

    async def after_wait(self) -> None:
        if self._lock.locked():
            return
        try:
            async with self._lock:
                await self._check_external_locked()
        except Exception:  # noqa: BLE001
            self._log.exception("home: external check failed")

    async def check_external(self) -> bool:
        async with self._lock:
            return await self._check_external_locked()

    # ------------------------------------------------------------------
    # Activation & Autosave
    # ------------------------------------------------------------------
    async def _activate_locked(
        self,
        doc: Doc,
        *,
        name: str,
        path: str,
        home: Home,
        by: Author,
        raw: bytes | None,
    ) -> BoardSnapshot | Refusal:
        file_id: str | None = None
        if raw is not None:
            with contextlib.suppress(Exception):
                file_id = self._spec.id_of_fn(doc)
        if self._board.snapshot() is not None:
            await self._close_current_locked(save=True)
        self._orphan = False
        self._home = home

        chat_error: Exception | None = None
        materials_error: Exception | None = None
        self._chat_open = False

        async def open_parts(doc_id: str) -> None:
            nonlocal chat_error, materials_error
            if self._chat is not None:
                try:
                    await self._chat.open(doc_id=doc_id, name=name, home=home)
                    self._chat_open = True
                except Exception as exc:  # noqa: BLE001
                    chat_error = exc
                    self._log.warning("home: chat of %r unavailable (%s)", name, exc)
            if self._materials is not None:
                try:
                    await self._materials.open(doc_id=doc_id, home=home, is_board_file=self.is_board_file)
                except Exception as exc:  # noqa: BLE001
                    materials_error = exc
                    self._log.warning("home: materials of %r unavailable (%s)", name, exc)

        try:
            snap = await self._board.open(doc, name=name, path=path, home=home, by=by, before_visible=open_parts)
        except BaseException:
            if self._materials is not None:
                with contextlib.suppress(Exception):
                    await self._materials.close()
            if self._chat is not None and self._chat_open:
                with contextlib.suppress(Exception):
                    await self._chat.close()
            self._chat_open = False
            raise

        self._reset_file_state()
        if raw is not None:
            st = await self._safe_stat(path)
            if isinstance(st, tuple):
                self._remember_stat(st)
        saved = SaveState(True, snap.revision, iso_at(self._clock.now()), None, _sha(raw) if raw is not None else None)
        self._board.set_saved(saved)

        if self._board.open_notice:
            self._add_notice(self._board.open_notice)
        await asyncio.to_thread(_prune_external, self._board.history_dir(snap.doc_id), EXTERNAL_KEEP)

        if chat_error is not None:
            self._add_notice(f"この文書の会話の記録を開けません（{chat_error}）。盤は使えます。", "warn")
        if materials_error is not None:
            self._add_notice(f"資料を開けません（{materials_error}）。", "warn")
        if by == "agent":
            text = f"AI が『{name}』を開きました"
            self._add_notice(text)
            await self._chat_line(text, "opened")

        await self._remember_last_active_locked()
        if raw is None or file_id != snap.doc_id:
            await self._save_locked(check_external=False, force=True)
        self._pulse.bump()
        return self._board.snapshot() or snap

    async def _close_current_locked(self, *, save: bool) -> None:
        snap = self._board.snapshot()
        if snap is None:
            return
        if self._before_close is not None:
            try:
                await self._before_close()
            except Exception:  # noqa: BLE001
                self._log.exception("home: before_close hook failed")
        if save:
            try:
                await self._save_locked(check_external=True)
            except Exception:  # noqa: BLE001
                self._log.exception("home: last save before closing failed")
        if self._materials is not None:
            with contextlib.suppress(Exception):
                await self._materials.close()
        if self._chat is not None and self._chat_open:
            with contextlib.suppress(Exception):
                await self._chat.close()
        self._chat_open = False
        await self._board.close()
        self._reset_file_state()
        self._orphan = False

    def _remember_stat(self, st: tuple[int, float]) -> None:
        """Skip the file until its stamp changes, unless it is so fresh that a later write could carry the same one.

        `time.time()`, not the app clock: the stamp comes from the file system.
        """
        self._last_stat = st if time.time() - st[1] > _FRESH_STAMP_S else None

    def _reset_file_state(self) -> None:
        self._last_stat = None
        self._file_missing = False
        self._halt = None
        self._pending_ext = None
        self._bad_hash = None
        self._want_save = False

    async def _chat_line(self, text: str, kind: str = "notice") -> None:
        if self._chat is None or not self._chat_open:
            return
        with contextlib.suppress(Exception):
            await self._chat.append("system", text, kind=kind)

    def _on_change(self, _change: Any) -> None:
        snap = self._board.snapshot()
        if snap is None or snap.readonly or self._halt is not None:
            return
        self._kick()

    def _kick(self) -> None:
        self._want_save = True
        if self._saver is None or self._saver.done():
            self._saver = asyncio.ensure_future(self._saver_loop())

    async def _saver_loop(self) -> None:
        while self._want_save:
            self._want_save = False
            await self._clock.sleep(AUTOSAVE_DEBOUNCE)
            try:
                async with self._lock:
                    await self._save_locked(check_external=True)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                self._log.exception("home: autosave crashed")

    async def save_now(self) -> SaveState | None:
        async with self._lock:
            await self._save_locked(check_external=True)
        snap = self._board.snapshot()
        return snap.saved if snap is not None else None

    async def _save_locked(self, *, check_external: bool, force: bool = False) -> None:
        snap = self._board.snapshot()
        if snap is None or snap.readonly or not snap.path or (self._halt is not None and not force):
            return
        if check_external and not force:
            await self._check_external_locked()
            snap = self._board.snapshot()
            if snap is None or self._halt is not None:
                return
        at = iso_at(self._clock.now())
        old = snap.saved
        try:
            data = self._file_bytes(snap.doc, snap.path, snap.home)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("home: dump failed for %r (%s)", snap.name, exc)
            self._board.set_saved(SaveState(False, old.revision, at, f"dump: {exc}", old.hash))
            return

        h = _sha(data)
        rev = snap.revision
        if h == old.hash and not force and not self._file_missing:
            if old.revision != rev or not old.ok:
                self._board.set_saved(SaveState(True, rev, old.at or at, None, h))
            await self._write_assets(snap.doc, snap.path)
            await self._keep_ids(snap.doc, snap.path, snap.home)
            return
        if not _inside(snap.path, snap.home.folder):
            self._board.set_saved(SaveState(False, old.revision, at, "outside home folder", old.hash))
            return
        try:
            self._remember_stat(await self._direct.write(snap.path, data))
        except HomeIOError as exc:
            self._log.warning("home: could not save %r to %s (%s)", snap.name, snap.path, exc.text())
            self._board.set_saved(SaveState(False, old.revision, at, exc.text(), old.hash))
            return
        await self._write_assets(snap.doc, snap.path)
        await self._keep_ids(snap.doc, snap.path, snap.home)
        self._file_missing = False
        self._board.set_saved(SaveState(True, rev, at, None, h))

    # ------------------------------------------------------------------
    # External modification monitoring
    # ------------------------------------------------------------------
    async def _poll_loop(self) -> None:
        while True:
            await self._clock.sleep(EXTERNAL_POLL_INTERVAL)
            snap = self._board.snapshot()
            try:
                if snap is not None and not self._lock.locked():
                    async with self._lock:
                        await self._check_external_locked()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                self._log.exception("home: external poll failed")

    async def _safe_stat(self, path: str) -> Any:
        try:
            return await self._direct.stat(path)
        except HomeIOError as exc:
            self._log.warning("home: could not stat %s (%s)", path, exc.text())
            return _UNKNOWN

    async def _check_external_locked(self) -> bool:
        snap = self._board.snapshot()
        if snap is None or snap.readonly or not snap.path or self._orphan:
            return False
        st = await self._safe_stat(snap.path)
        if st is _UNKNOWN:
            return False
        if st is None:
            if snap.saved.hash is None:
                return False
            if not self._file_missing:
                self._file_missing = True
                self._add_notice(
                    "文書のファイルが見つかりません（外で名前を変えた・消した？）。次の保存で同じ名前に書き直します。",
                    "warn",
                )
            return False
        if st == self._last_stat:
            return False
        try:
            data = await self._direct.read(snap.path)
        except HomeIOError:
            return False
        self._remember_stat(st)
        self._file_missing = False
        h = _sha(data)
        if h == snap.saved.hash or h == self._bad_hash:
            return False
        return await self._import_external_locked(snap, data, h)

    async def _import_external_locked(self, snap: BoardSnapshot, data: bytes, h: str) -> bool:
        spec = self._spec
        at = iso_at(self._clock.now())
        saved = snap.saved
        doc, why = await self._parse(data, path=snap.path, home=snap.home, others=False)
        if doc is None:
            self._halt = "unreadable"
            self._bad_hash = h
            self._board.set_saved(SaveState(False, saved.revision, at, f"外の書き換えを読めません: {why}", saved.hash))
            text = f"ファイルが外で書き換えられましたが読めません。アプリの版（rev {snap.revision}）で上書きするまで保存を止めます"
            self._add_notice(text, "warn")
            await self._chat_line(text)
            return True

        base_rev = saved.revision
        clean = base_rev == snap.revision
        old = self._board.doc_at(base_rev) if base_rev >= 1 else None
        if old is not None:
            with contextlib.suppress(Exception):
                if self._file_bytes(old, snap.path, snap.home) == self._file_bytes(doc, snap.path, snap.home):
                    self._board.set_saved(SaveState(True, saved.revision, saved.at or at, None, h))
                    return False

        merge = await self._board.merge_outside(doc, base_rev, by="external") if base_rev >= 1 else None
        if merge is not None and getattr(merge.result, "ok", False):
            cur = self._board.snapshot()
            assert cur is not None
            text = merge.message()
            in_step = cur.revision == base_rev + bool(merge.result.applied)  # a person may have edited meanwhile
            if in_step and not (merge.kept or merge.result.dropped or merge.result.failures):
                self._board.set_saved(SaveState(True, cur.revision, at, None, h))
            else:
                # The file is behind the board: remember what it holds now and write the merged board over it.
                self._board.set_saved(SaveState(True, saved.revision, at, None, h))
                if text:
                    await self._keep_external(snap, data)
                self._kick()
            await self._tell(text)
            return bool(merge.result.applied or text)

        if clean and not (merge is not None and (merge.kept or merge.overwritten)):
            res = await self._board.replace(doc, snap.revision, by="external", summary="外の書き換えを取り込んだ")
            if getattr(res, "ok", False):
                cur = self._board.snapshot()
                assert cur is not None
                self._board.set_saved(SaveState(True, cur.revision, at, None, h))
                return True

        await self._keep_external(snap, data)
        self._halt = "replace_pending"
        self._pending_ext = data
        self._board.set_saved(SaveState(False, saved.revision, at, "外でも書き換えられました（選択待ち）", saved.hash))
        text = "ファイルが外でも書き換えられました。「上書きする」か「外の中身で置き換える」を選んでください。"
        self._add_notice(text, "warn")
        await self._chat_line(text)
        return True

    async def merge_outside(self, doc: Doc, *, by: Author, note: str = "") -> OutsideMerge:
        """Merge a file from outside the home into the open document, and tell everybody what did not go through."""
        async with self._lock:
            merge = await self._board.merge_outside(doc, self._board.revision, by=by, note=note)
            await self._tell(merge.message())
        return merge

    async def _tell(self, text: str) -> None:
        if text:
            self._add_notice(text, "warn")
            await self._chat_line(text)

    async def _keep_external(self, snap: BoardSnapshot, data: bytes) -> Path | None:
        hist = self._board.history_dir(snap.doc_id)
        p = hist / f"external-{int(self._clock.now() * 1000)}.json"
        try:
            await self._direct.write(str(p), data)
            return p
        except HomeIOError:
            return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def is_board_file(self, folder: str, rel_file: str) -> bool:
        target = Path(folder) / rel_file
        snap = self._board.snapshot()
        if snap is not None and snap.path and _norm(str(target)) == _norm(snap.path):
            return True
        if _norm(str(target.parent)) == _norm(self._home.folder) and target.name.lower().endswith(
            self._spec.suffix.lower()
        ):
            try:
                st = await self._direct.stat(str(target))
            except HomeIOError:
                return False
            if st is not None:
                ok, _ = await self._sniff_entry(str(target), st[0], st[1])
                return ok
        return False

    def _clean_name(self, name: Any) -> str | Refusal:
        if not isinstance(name, str):
            return Refusal("bad_request", "文書の名前を文字列で渡してください。")
        nm = name.strip()
        if nm.lower().endswith(self._spec.suffix.lower()):
            nm = nm[: -len(self._spec.suffix)].strip()
        if not nm:
            return Refusal("bad_request", "文書の名前が空です。")
        if len(nm) > 120:
            return Refusal("bad_request", "文書の名前が長すぎます（120 文字まで）。")
        if nm.startswith(".") or nm.endswith(".") or _BAD_CHARS.search(nm) or nm.lower() in _RESERVED:
            return Refusal("bad_request", f"『{nm}』は文書の名前に使えません。")
        return nm

    async def _taken_names(self, home: Home) -> set[str] | Refusal:
        try:
            ents = await self._direct.listdir(home.folder)
        except HomeIOError as exc:
            if exc.code == "not_found":
                return set()
            return self._refusal(exc)
        sfx = self._spec.suffix.lower()
        return {
            str(e["name"])[: -len(sfx)].lower()
            for e in ents
            if str(e.get("name", "")).lower().endswith(sfx)
        }

    @staticmethod
    def _free_name(base: str, taken: set[str], *, first_plain: bool = False) -> str:
        if first_plain and base.lower() not in taken:
            return base
        i = 2
        while f"{base} ({i})".lower() in taken:
            i += 1
        return f"{base} ({i})"

    async def _wait_not_busy(self, by: Author) -> None:
        if by != "agent" or not self._busy:
            return
        deadline = self._clock.monotonic() + SWITCH_WAIT_BUSY
        while self._busy and self._clock.monotonic() < deadline:
            await self._clock.sleep(BUSY_STEP)

    def _no_doc(self) -> Refusal:
        m = getattr(self._app, "manifest", None)
        prefix = str(getattr(m, "tool_prefix", "") or "app")
        return Refusal("no_doc", no_doc_message(prefix))

    @staticmethod
    def _refusal(exc: HomeIOError) -> Refusal:
        code = "not_found" if exc.code == "not_found" else "bad_request"
        return Refusal(code, exc.message)  # type: ignore[arg-type]
