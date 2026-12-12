"""Per-document reference materials (`data_dir/scribe/materials/<doc_id>/`)
and bundled expertise references (`<expertise_dir>/reference/*.md`).

Uses zero external embedding APIs: extracts plain text locally and performs
lightweight keyword + CJK bi-gram paragraph scoring for `search`.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from ._ports import SYSTEM_CLOCK, Clock, Pulse
from ._types import (
    CALLERS,
    MATERIAL_ACTIONS_ALL,
    MATERIAL_ACTIONS_HUMAN_ONLY,
    NEED_READ_PART,
    SCRIBE_DIR,
    UPLOAD_MAX,
    Caller,
    Home,
    Material,
    Refusal,
    iso_at,
    no_doc_message,
)

MATERIALS_DIR = "materials"
TEXT_DIR = "text"
TRASH_DIR = "trash"
REFERENCE_DIR = "reference"
EXPERTISE_PINS_FILE = "expertise_pins.json"
INDEX_FILE = "index.json"
EXCLUDES_FILE = "excludes.json"

_EXCLUDE_ACTIONS = frozenset({"exclude", "include"})
_ID_RE = re.compile(r"m[1-9][0-9]{0,8}\Z")
_EXP_ID_RE = re.compile(r"e[1-9][0-9]{0,8}\Z")
_DOC_ID_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}\Z")
_BAD_NAME_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
_TOKEN_SPLIT_RE = re.compile(r"[\s、。,.!?！？;；:：/\\|()（）「」『』【】\[\]{}<>\"'`~〜・\-]+")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]+")

PARKED_MAX = 5
PARKED_TTL_S = 900.0
FOLDER_SCAN_MAX_FILES = 200
FOLDER_FILE_MAX_BYTES = 1_000_000
PARAGRAPH_MAX_CHARS = 800
SEARCH_DEFAULT_TOP_K = 10
SEARCH_MAX_TOP_K = 50

TEXT_EXTENSIONS = frozenset(
    {
        ".md",
        ".txt",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".csv",
        ".tsv",
        ".py",
        ".js",
        ".mjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".html",
        ".htm",
        ".css",
        ".svg",
        ".xml",
        ".sql",
        ".sh",
        ".bat",
        ".ps1",
        ".rs",
        ".go",
        ".java",
        ".c",
        ".cc",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".log",
    }
)

IsBoardFile = Callable[[str, str], Awaitable[bool]]


def _norm(p: Any) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(p)))


def _inside(path: str | os.PathLike[str], folder: str | os.PathLike[str]) -> bool:
    rp = _norm(os.path.realpath(os.fspath(path)))
    rf = _norm(os.path.realpath(os.fspath(folder))).rstrip("\\/")
    return rp == rf or rp.startswith(rf + os.sep)


def _safe_filename(name: Any) -> str | None:
    if not isinstance(name, str):
        return None
    base = re.split(r"[\\/]", name.strip())[-1].strip()
    base = _BAD_NAME_CHARS.sub("_", base).strip(" .")
    if not base or base in (".", ".."):
        return None
    if len(base) > 120:
        stem, dot, suf = base.rpartition(".")
        base = (stem[: 120 - len(suf) - 1] + "." + suf) if dot and len(suf) < 20 else base[:120]
    return base


def _rel_problem(rel: str) -> str | None:
    if PureWindowsPath(rel).drive or PureWindowsPath(rel).root or PurePosixPath(rel).is_absolute():
        return "相対パスで渡してください（絶対パスは受けません）"
    parts = PurePosixPath(rel.replace("\\", "/")).parts
    if ".." in parts:
        return "相対パスに `..` は使えません"
    if not parts or parts == (".",):
        return "ファイルの相対パスを渡してください"
    return None


def _rel_key(rel: str) -> str:
    return os.path.normcase(PurePosixPath(rel.replace("\\", "/")).as_posix())


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.03)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return None


def _extract_local_text(raw: bytes, filename: str = "") -> tuple[str, str | None]:
    """Decode local plain-text bytes safely without external services."""
    if not raw:
        return "", "本文が空です"
    sample = raw[:8192]
    if b"\x00" in sample:
        return "", f"バイナリファイルのため本文抽出を省略しました（{filename or 'binary'}）"
    for enc in ("utf-8-sig", "utf-8", "cp932"):
        try:
            text = raw.decode(enc)
            if not text.strip():
                return "", "本文が空です"
            return text, None
        except UnicodeDecodeError:
            continue
    text = raw.decode("utf-8", errors="replace")
    return text, None


def _query_terms(query: str) -> list[str]:
    """Split query into lowercase tokens plus CJK bi-grams for Japanese phrase matching."""
    q = query.strip().lower()
    if not q:
        return []
    raw_tokens = [t for t in _TOKEN_SPLIT_RE.split(q) if t]
    terms: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        if tok not in seen:
            seen.add(tok)
            terms.append(tok)
        for m in _CJK_RE.finditer(tok):
            seg = m.group(0)
            if len(seg) >= 3:
                for i in range(len(seg) - 1):
                    bg = seg[i : i + 2]
                    if bg not in seen:
                        seen.add(bg)
                        terms.append(bg)
    return terms


def _split_paragraphs(text: str) -> list[str]:
    """Split text into paragraph chunks up to `PARAGRAPH_MAX_CHARS`."""
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
    chunks: list[str] = []
    for blk in blocks:
        b = blk.strip()
        if not b:
            continue
        if len(b) <= PARAGRAPH_MAX_CHARS:
            chunks.append(b)
        else:
            for start in range(0, len(b), PARAGRAPH_MAX_CHARS):
                piece = b[start : start + PARAGRAPH_MAX_CHARS].strip()
                if piece:
                    chunks.append(piece)
    return chunks


def _score_paragraph(para: str, terms: list[str]) -> float:
    low = para.lower()
    matched = 0
    occurrences = 0
    for term in terms:
        cnt = low.count(term)
        if cnt > 0:
            matched += 1
            occurrences += min(cnt, 5)
    if matched == 0:
        return 0.0
    return round(matched * 10.0 + occurrences * 1.5, 2)


class Materials:
    """Per-document reference materials manager with local text search."""

    def __init__(
        self,
        app: Any,
        *,
        chat: Any,
        pulse: Pulse,
        clock: Clock = SYSTEM_CLOCK,
        expertise_dir: str | os.PathLike[str] | None = None,
    ) -> None:
        self._app = app
        self._expertise_src = Path(expertise_dir) / REFERENCE_DIR if expertise_dir is not None else None
        self._expertise: list[Material] = []
        self._chat = chat
        self._pulse = pulse
        self._clock = clock
        self._log = app.logger
        self._lock = asyncio.Lock()

        self._doc_id: str | None = None
        self._home: Home | None = None
        self._is_board_file: IsBoardFile | None = None
        self._materials: list[Material] = []
        self._excludes: dict[str, dict[str, Any]] = {}

        self._parked: list[tuple[Caller, str, str, bool, float]] = []
        self._attached: list[str] = []

    @property
    def _root(self) -> Path:
        return Path(self._app.data_dir) / SCRIBE_DIR / MATERIALS_DIR

    @property
    def _doc_dir(self) -> Path:
        assert self._doc_id is not None
        return self._root / self._doc_id

    @property
    def _text_dir(self) -> Path:
        return self._doc_dir / TEXT_DIR

    def _workspace_folder(self) -> str | None:
        ws = getattr(self._app, "workspace_dir", None)
        if ws is not None:
            return str(Path(ws).resolve())
        if self._home is not None and self._home.kind == "workspace":
            return self._home.folder
        return None

    def _folder_paths(self) -> list[str]:
        return [
            str(m.source.get("path"))
            for m in self._materials
            if m.kind == "folder" and isinstance(m.source.get("path"), str)
        ]

    def _find(self, material_id: Any) -> Material | None:
        if isinstance(material_id, str) and _EXP_ID_RE.fullmatch(material_id):
            return next((m for m in self._expertise if m.id == material_id), None)
        if not isinstance(material_id, str) or not _ID_RE.fullmatch(material_id):
            return None
        return next((m for m in self._materials if m.id == material_id), None)

    def _load_expertise_list(self) -> list[Material]:
        src = self._expertise_src
        if src is None or not src.is_dir():
            return []
        names = sorted(f.name for f in src.glob("*.md") if f.is_file())
        pins_path = self._doc_dir / EXPERTISE_PINS_FILE
        pins = _read_json(pins_path) if pins_path.exists() else None
        pinned_set = set(pins) if isinstance(pins, list) else set()
        out: list[Material] = []
        for i, name in enumerate(names, 1):
            st = (src / name).stat()
            out.append(
                Material(
                    id=f"e{i}",
                    kind="expertise",
                    title=Path(name).stem,
                    source={"file": name},
                    added_by="agent",
                    added_at=iso_at(st.st_mtime),
                    pinned=name in pinned_set,
                    size=int(st.st_size),
                )
            )
        return out

    async def open(self, *, doc_id: str, home: Home, is_board_file: IsBoardFile | None = None) -> None:
        if not isinstance(doc_id, str) or not _DOC_ID_RE.fullmatch(doc_id):
            raise ValueError(f"invalid doc_id: {doc_id!r}")
        if self._doc_id is not None:
            await self.close()
        self._doc_id = doc_id
        self._home = home
        self._is_board_file = is_board_file
        self._materials = await asyncio.to_thread(self._load_all)
        self._excludes = await asyncio.to_thread(self._load_excludes)
        try:
            self._expertise = await asyncio.to_thread(self._load_expertise_list)
        except OSError as exc:
            self._log.warning("materials: could not load expertise references (%s)", exc)
            self._expertise = []
        await self._attach_parked()
        self._pulse.bump()

    async def close(self) -> None:
        if self._doc_id is None:
            return
        self._doc_id = None
        self._home = None
        self._is_board_file = None
        self._materials = []
        self._expertise = []
        self._excludes = {}
        self._pulse.bump()

    def list(self) -> list[Material]:
        return list(self._materials) + list(self._expertise)

    def take_attached(self) -> list[str]:
        out, self._attached = self._attached, []
        return out

    def _load_all(self) -> list[Material]:
        self._text_dir.mkdir(parents=True, exist_ok=True)
        out: list[Material] = []
        for child in self._doc_dir.iterdir():
            if not child.is_dir() or not _ID_RE.fullmatch(child.name):
                continue
            try:
                m = Material.from_json(json.loads((child / "meta.json").read_text(encoding="utf-8")))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self._log.warning("materials: skipped unreadable material %s (%s)", child, exc)
                continue
            if m.id == child.name:
                out.append(m)
        out.sort(key=lambda m: int(m.id[1:]))
        return out

    # ------------------------------------------------------------------
    # Excludes
    # ------------------------------------------------------------------
    def _load_excludes(self) -> dict[str, dict[str, Any]]:
        data = _read_json(self._doc_dir / EXCLUDES_FILE)
        out: dict[str, dict[str, Any]] = {}
        for key, ent in (data.items() if isinstance(data, dict) else ()):
            files = ent.get("files") if isinstance(ent, dict) else None
            folder = ent.get("folder") if isinstance(ent, dict) else None
            if isinstance(folder, str) and isinstance(files, list):
                out[key] = {"folder": folder, "files": [f for f in files if isinstance(f, str) and f]}
        return out

    def _is_excluded(self, folder: str, rel_file: str) -> bool:
        ent = self._excludes.get(_norm(folder))
        if not ent:
            return False
        return _rel_key(rel_file) in {_rel_key(f) for f in ent["files"]}

    def excludes(self) -> list[dict[str, Any]]:
        return [{"folder": e["folder"], "files": list(e["files"])} for e in self._excludes.values() if e["files"]]

    def _scope_folder(self, path: Any) -> str | None:
        if not isinstance(path, str) or not path.strip():
            return None
        key = _norm(path)
        ws = self._workspace_folder()
        cands = [*self._folder_paths(), *([ws] if ws else [])]
        for cand in cands:
            if _norm(cand) == key:
                return cand
        return None

    async def _do_exclude(self, exclude: bool, args: dict[str, Any]) -> Refusal | None:
        folder = self._scope_folder(args.get("path"))
        if folder is None:
            return Refusal("not_found", f"この文書の資料フォルダまたはワークスペースではありません: {args.get('path')!r}")
        rel = args.get("file")
        if not isinstance(rel, str) or not rel.strip():
            return Refusal("bad_request", "exclude／include には file（フォルダ内の相対パス）が要ります")
        why = _rel_problem(rel.strip())
        if why is not None:
            return Refusal("bad_request", why)
        rel_posix = PurePosixPath(rel.strip().replace("\\", "/")).as_posix()
        key = _norm(folder)
        ent = self._excludes.get(key) or {"folder": folder, "files": []}
        files = [f for f in ent["files"] if _rel_key(f) != _rel_key(rel_posix)]
        if exclude:
            files.append(rel_posix)
        new = dict(self._excludes)
        if files:
            new[key] = {"folder": folder, "files": files}
        else:
            new.pop(key, None)
        await asyncio.to_thread(_write_json, self._doc_dir / EXCLUDES_FILE, new)
        self._excludes = new
        return None

    # ------------------------------------------------------------------
    # Parked `add_text` before a document is opened
    # ------------------------------------------------------------------
    def _park_text(self, caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
        prefix = self._app.manifest.tool_prefix
        text = args.get("text")
        if not isinstance(text, str) or not text.strip():
            return Refusal("bad_request", "add_text には text（資料の文）が要ります").to_json()
        size = len(text.encode("utf-8"))
        if size > UPLOAD_MAX:
            return Refusal("too_large", f"文が大きすぎます（{size} バイト・上限 {UPLOAD_MAX}）").to_json()
        if len(self._parked) >= PARKED_MAX:
            return Refusal("no_doc", no_doc_message(prefix) + f"（預かりが {PARKED_MAX} 件で一杯です）").to_json()
        title = args.get("title") if isinstance(args.get("title"), str) and args["title"].strip() else None
        if title is None:
            title = next((ln.strip() for ln in text.splitlines() if ln.strip()), "貼った文")[:40]
        self._parked.append((caller, text, title.strip(), args.get("pinned") is True, self._clock.monotonic()))
        return {
            "ok": True,
            "held": True,
            "message": (
                "文書がまだ開いていないので、この資料は一時預かりにしました。"
                f"先に {prefix}_docs の open か new で文書を開くと自動で添付されます。"
            ),
        }

    async def _attach_parked(self) -> None:
        self._attached = []
        parked, self._parked = self._parked, []
        now = self._clock.monotonic()
        for caller, text, title, pinned, at in parked:
            if now - at > PARKED_TTL_S:
                continue
            async with self._lock:
                m = await self._store(
                    caller, "text", title, {}, pinned=pinned, size=len(text.encode("utf-8")), text=text
                )
                await self._say(caller, self._added(m.title, pinned), m.id)
            self._attached.append(m.id)

    # ------------------------------------------------------------------
    # Main dispatcher (`<prefix>_materials`)
    # ------------------------------------------------------------------
    async def act(self, caller: Caller, action: str, **args: Any) -> dict[str, Any]:
        if caller not in CALLERS:
            return Refusal("bad_request", f"呼び手が不正です: {caller!r}").to_json()
        if not isinstance(action, str) or action not in MATERIAL_ACTIONS_ALL:
            return Refusal(
                "bad_request",
                f"action は {', '.join(MATERIAL_ACTIONS_ALL)} のどれかです（{action!r}）",
            ).to_json()
        if caller == "agent" and action in MATERIAL_ACTIONS_HUMAN_ONLY:
            return Refusal(
                "human_only",
                f"{action} は GUI ユーザー専用の操作です（AI は list / add_text / add_workspace / read / search / pin / unpin / remove を使ってください）。",
            ).to_json()

        if self._doc_id is None:
            if action == "add_text":
                return self._park_text(caller, args)
            return Refusal("no_doc", no_doc_message(self._app.manifest.tool_prefix)).to_json()

        if action == "list":
            return {"ok": True, "materials": [m.to_json() for m in self.list()], "excludes": self.excludes()}

        clean_args = {k: v for k, v in args.items() if v is not None}

        if action == "read":
            return await self._do_read(clean_args)
        if action == "search":
            return await self._do_search(clean_args)

        if action in _EXCLUDE_ACTIONS:
            async with self._lock:
                refusal = await self._do_exclude(action == "exclude", clean_args)
            if refusal is not None:
                return refusal.to_json()
            self._pulse.bump()
            return {"ok": True, "excludes": self.excludes()}

        async with self._lock:
            out = await getattr(self, f"_do_{action}")(caller, clean_args)
            if isinstance(out, Refusal):
                return out.to_json()
            if action == "remove":
                removed_id, said = out
                await self._say(caller, said, removed_id)
                self._pulse.bump()
                return {"ok": True, "removed": removed_id}
            material, said = out
            await self._say(caller, said, material.id)
        self._pulse.bump()
        return {"ok": True, "material": material.to_json()}

    async def _say(self, speaker: str, text: str, material_id: str | None = None) -> None:
        if self._chat is None or not getattr(self._chat, "is_open", False):
            return
        fields: dict[str, Any] = {"kind": "material"}
        if material_id is not None:
            fields["materials"] = [material_id]
        try:
            await self._chat.append(speaker, text, **fields)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("materials: could not append chat line (%s)", exc)

    # ------------------------------------------------------------------
    # Storage & Mutation actions
    # ------------------------------------------------------------------
    def _new_id_sync(self) -> str:
        idx = self._doc_dir / INDEX_FILE
        data = _read_json(idx)
        n = data.get("next_id") if isinstance(data, dict) else None
        if not isinstance(n, int) or n < 1:
            used = [int(c.name[1:]) for c in self._doc_dir.iterdir() if _ID_RE.fullmatch(c.name)]
            trash = Path(self._app.data_dir) / SCRIBE_DIR / TRASH_DIR / MATERIALS_DIR / str(self._doc_id)
            if trash.is_dir():
                used += [
                    int(mt.group(1)[1:])
                    for c in trash.iterdir()
                    if (mt := re.match(r"(m[1-9][0-9]*)-", c.name))
                ]
            n = 1 + max(used + [0])
        _write_json(idx, {"next_id": n + 1})
        return f"m{n}"

    async def _store(
        self,
        caller: Caller,
        kind: str,
        title: str,
        source: dict[str, str],
        *,
        pinned: bool,
        size: int | None,
        note: str | None = None,
        text: str | None = None,
        original: tuple[str, bytes | Path] | None = None,
    ) -> Material:
        def write() -> Material:
            mid = self._new_id_sync()
            d = self._doc_dir / mid
            d.mkdir(parents=True, exist_ok=False)
            if original is not None:
                name, data = original
                if isinstance(data, Path):
                    shutil.copyfile(data, d / name)
                else:
                    (d / name).write_bytes(data)
            if text is not None and text.strip():
                self._text_dir.mkdir(parents=True, exist_ok=True)
                (self._text_dir / f"{mid}.md").write_text(text, encoding="utf-8")
            m = Material(
                id=mid,
                kind=kind,  # type: ignore[arg-type]
                title=title,
                source=source,
                added_by=caller,
                added_at=iso_at(self._clock.now()),
                pinned=pinned,
                size=size,
                note=note,
            )
            _write_json(d / "meta.json", m.to_json())
            return m

        m = await asyncio.to_thread(write)
        self._materials.append(m)
        return m

    @staticmethod
    def _added(title: str, pinned: bool) -> str:
        return f"資料『{title}』を足してピン留めしました" if pinned else f"資料『{title}』を足しました"

    async def _do_add_text(self, caller: Caller, args: dict[str, Any]) -> tuple[Material, str] | Refusal:
        text = args.get("text")
        if not isinstance(text, str) or not text.strip():
            return Refusal("bad_request", "add_text には text（資料の文）が要ります")
        size = len(text.encode("utf-8"))
        if size > UPLOAD_MAX:
            return Refusal("too_large", f"文が大きすぎます（{size} バイト・上限 {UPLOAD_MAX}）")
        title = args.get("title") if isinstance(args.get("title"), str) and args["title"].strip() else None
        if title is None:
            first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "貼った文")
            title = first[:40]
        pinned = args.get("pinned") is True
        m = await self._store(caller, "text", title.strip(), {}, pinned=pinned, size=size, text=text)
        return m, self._added(m.title, pinned)

    async def _do_add_workspace(self, caller: Caller, args: dict[str, Any]) -> tuple[Material, str] | Refusal:
        rel = args.get("path")
        if not isinstance(rel, str) or not rel.strip():
            return Refusal("bad_request", "add_workspace には path（ワークスペース内の相対パス）が要ります")
        why = _rel_problem(rel.strip())
        if why is not None:
            return Refusal("bad_request", why)
        ws = self._workspace_folder()
        if ws is None:
            return Refusal("unsupported", "ワークスペースが指定されていません（--workspace 起動時のみ使えます）")
        rel_posix = PurePosixPath(rel.strip().replace("\\", "/")).as_posix()
        target = Path(ws) / PurePosixPath(rel_posix)
        if not _inside(target, ws):
            return Refusal("bad_request", "ワークスペースの外を指すパスは追加できません")
        try:
            st = await asyncio.to_thread(target.stat)
        except FileNotFoundError:
            return Refusal("not_found", f"ワークスペースにファイルがありません: {rel_posix}")
        except OSError as exc:
            return Refusal("bad_request", f"ファイルを読めません: {exc}")
        if not target.is_file():
            return Refusal("bad_request", f"ファイルではありません: {rel_posix}")
        size = int(st.st_size)
        if size > UPLOAD_MAX:
            return Refusal("too_large", f"ファイルが大きすぎます（{size} バイト・上限 {UPLOAD_MAX}）")
        raw = await asyncio.to_thread(target.read_bytes)
        text, note = _extract_local_text(raw, target.name)
        pinned = args.get("pinned") is True
        m = await self._store(
            caller,
            "workspace",
            target.name,
            {"rel_path": rel_posix},
            pinned=pinned,
            size=size,
            note=note,
            text=text,
        )
        return m, self._added(m.title, pinned)

    async def _do_add_upload(self, caller: Caller, args: dict[str, Any]) -> tuple[Material, str] | Refusal:
        filename = _safe_filename(args.get("filename"))
        data = args.get("data")
        if filename is None:
            return Refusal("bad_request", "add_upload には filename が要ります")
        if not isinstance(data, str) or not data.strip():
            return Refusal("bad_request", "add_upload には data（base64）が要ります")
        if len(data) // 4 * 3 > UPLOAD_MAX + 3:
            return Refusal("too_large", f"中身が大きすぎます（上限 {UPLOAD_MAX} バイト）")
        try:
            raw = base64.b64decode(data.strip(), validate=True)
        except (binascii.Error, ValueError):
            return Refusal("bad_request", "data が base64 として読めません")
        if len(raw) > UPLOAD_MAX:
            return Refusal("too_large", f"中身が大きすぎます（{len(raw)} バイト・上限 {UPLOAD_MAX}）")
        text, note = _extract_local_text(raw, filename)
        pinned = args.get("pinned") is True
        m = await self._store(
            caller,
            "file",
            filename,
            {"filename": filename, "via": "upload"},
            pinned=pinned,
            size=len(raw),
            note=note,
            text=text,
            original=(filename, raw),
        )
        return m, self._added(m.title, pinned)

    async def _do_add_file(self, caller: Caller, args: dict[str, Any]) -> tuple[Material, str] | Refusal:
        path = args.get("path")
        if not isinstance(path, str) or not path.strip() or not Path(path).is_absolute():
            return Refusal("bad_request", "add_file には絶対パスが要ります")
        p = Path(path)
        try:
            size = await asyncio.to_thread(lambda: p.stat().st_size if p.is_file() else None)
        except OSError as exc:
            return Refusal("not_found", f"ファイルを読めません: {p}（{exc}）")
        if size is None:
            return Refusal("not_found", f"ファイルがありません: {p}")
        filename = _safe_filename(p.name) or "file"
        if size > UPLOAD_MAX:
            note: str | None = f"大きすぎるため本文抽出を省略しました（{size} バイト・上限 {UPLOAD_MAX}）"
            text = ""
        else:
            raw = await asyncio.to_thread(p.read_bytes)
            text, note = _extract_local_text(raw, filename)
        pinned = args.get("pinned") is True
        m = await self._store(
            caller,
            "file",
            filename,
            {"filename": filename, "via": "file"},
            pinned=pinned,
            size=int(size),
            note=note,
            text=text,
            original=(filename, p),
        )
        return m, self._added(m.title, pinned)

    async def _do_add_folder(self, caller: Caller, args: dict[str, Any]) -> tuple[Material, str] | Refusal:
        path = args.get("path")
        if not isinstance(path, str) or not path.strip() or not Path(path).is_absolute():
            return Refusal("bad_request", "add_folder にはフォルダの絶対パスが要ります")
        p = Path(path)
        is_dir = await asyncio.to_thread(p.is_dir)
        if not is_dir:
            return Refusal("not_found", f"フォルダがありません: {p}")
        pinned = args.get("pinned") is True
        title = p.name or str(p)
        m = await self._store(caller, "folder", title, {"path": str(p.resolve())}, pinned=pinned, size=None)
        return m, self._added(m.title, pinned)

    async def _do_pin(self, caller: Caller, args: dict[str, Any]) -> tuple[Material, str] | Refusal:
        return await self._set_pin(args.get("material_id"), True)

    async def _do_unpin(self, caller: Caller, args: dict[str, Any]) -> tuple[Material, str] | Refusal:
        return await self._set_pin(args.get("material_id"), False)

    async def _set_pin(self, material_id: Any, pinned: bool) -> tuple[Material, str] | Refusal:
        m = self._find(material_id)
        if m is None:
            return Refusal("not_found", f"資料が見つかりません: {material_id!r}")
        updated = Material(
            id=m.id,
            kind=m.kind,
            title=m.title,
            source=m.source,
            added_by=m.added_by,
            added_at=m.added_at,
            pinned=pinned,
            size=m.size,
            note=m.note,
        )
        if m.kind == "expertise":
            self._expertise = [updated if x.id == m.id else x for x in self._expertise]
            pins = [x.source["file"] for x in self._expertise if x.pinned and "file" in x.source]
            await asyncio.to_thread(_write_json, self._doc_dir / EXPERTISE_PINS_FILE, pins)
        else:
            self._materials = [updated if x.id == m.id else x for x in self._materials]
            await asyncio.to_thread(_write_json, self._doc_dir / m.id / "meta.json", updated.to_json())
        verb = "ピン留めしました" if pinned else "ピン留めを外しました"
        return updated, f"資料『{m.title}』を{verb}"

    async def _do_remove(self, caller: Caller, args: dict[str, Any]) -> tuple[str, str] | Refusal:
        material_id = args.get("material_id")
        m = self._find(material_id)
        if m is None:
            return Refusal("not_found", f"資料が見つかりません: {material_id!r}")
        if m.kind == "expertise":
            return Refusal("readonly", "同梱の専門知識（expertise）は削除できません（unpin は可能です）。")

        src_dir = self._doc_dir / m.id
        text_file = self._text_dir / f"{m.id}.md"
        stamp = int(self._clock.now() * 1000)
        trash_dir = Path(self._app.data_dir) / SCRIBE_DIR / TRASH_DIR / MATERIALS_DIR / str(self._doc_id) / f"{m.id}-{stamp}"

        def move_to_trash() -> None:
            trash_dir.parent.mkdir(parents=True, exist_ok=True)
            if src_dir.exists():
                shutil.move(str(src_dir), str(trash_dir))
            else:
                trash_dir.mkdir(parents=True, exist_ok=True)
            if text_file.exists():
                shutil.move(str(text_file), str(trash_dir / text_file.name))

        await asyncio.to_thread(move_to_trash)
        self._materials = [x for x in self._materials if x.id != m.id]
        return m.id, f"資料『{m.title}』を外しました"

    # ------------------------------------------------------------------
    # Reading & Local Paragraph Search
    # ------------------------------------------------------------------
    async def _read_full_text(self, m: Material) -> str | Refusal:
        if m.kind == "expertise":
            if self._expertise_src is None:
                return Refusal("not_found", "専門知識フォルダがありません")
            p = self._expertise_src / m.source.get("file", "")
            try:
                return await asyncio.to_thread(p.read_text, encoding="utf-8")
            except OSError as exc:
                return Refusal("not_found", f"専門知識ファイルを読めません: {exc}")

        if m.kind == "workspace":
            ws = self._workspace_folder()
            rel = m.source.get("rel_path", "")
            if ws and rel:
                target = Path(ws) / PurePosixPath(rel)
                if _inside(target, ws) and target.is_file():
                    raw = await asyncio.to_thread(target.read_bytes)
                    txt, _ = _extract_local_text(raw, target.name)
                    if txt:
                        return txt

        if m.kind == "folder":
            folder = m.source.get("path", "")
            if not folder or not Path(folder).is_dir():
                return Refusal("not_found", f"フォルダが見つかりません: {folder}")
            files = await self._collect_folder_texts(folder)
            if not files:
                return "（このフォルダ内に読み取れるテキストファイルはありません）"
            combined = "\n\n".join(f"### {rel}\n{body}" for rel, body in files)
            return combined

        tf = self._text_dir / f"{m.id}.md"
        if tf.is_file():
            return await asyncio.to_thread(tf.read_text, encoding="utf-8")
        if m.note:
            return f"（本文なし: {m.note}）"
        return ""

    async def _collect_folder_texts(self, folder: str) -> list[tuple[str, str]]:
        root = Path(folder)

        def scan_candidates() -> list[tuple[str, Path]]:
            found: list[tuple[str, Path]] = []
            for p in sorted(root.rglob("*")):
                if len(found) >= FOLDER_SCAN_MAX_FILES:
                    break
                if not p.is_file():
                    continue
                if any(part.startswith(".") for part in p.relative_to(root).parts):
                    continue
                if p.suffix.lower() not in TEXT_EXTENSIONS:
                    continue
                try:
                    if p.stat().st_size > FOLDER_FILE_MAX_BYTES:
                        continue
                except OSError:
                    continue
                rel = p.relative_to(root).as_posix()
                found.append((rel, p))
            return found

        cands = await asyncio.to_thread(scan_candidates)
        results: list[tuple[str, str]] = []
        for rel, p in cands:
            if self._is_excluded(folder, rel):
                continue
            if self._is_board_file is not None:
                try:
                    if await self._is_board_file(folder, rel):
                        continue
                except Exception:  # noqa: BLE001
                    pass
            try:
                raw = await asyncio.to_thread(p.read_bytes)
            except OSError:
                continue
            txt, _ = _extract_local_text(raw, p.name)
            if txt.strip():
                results.append((rel, txt))
        return results

    async def _do_read(self, args: dict[str, Any]) -> dict[str, Any]:
        material_id = args.get("material_id")
        part_raw = args.get("part", 1)
        if isinstance(part_raw, bool) or not isinstance(part_raw, int) or part_raw < 1:
            return Refusal("bad_request", "part は 1 以上の整数で渡してください").to_json()
        m = self._find(material_id)
        if m is None:
            return Refusal("not_found", f"資料が見つかりません: {material_id!r}").to_json()
        full = await self._read_full_text(m)
        if isinstance(full, Refusal):
            return full.to_json()
        total = max(1, (len(full) + NEED_READ_PART - 1) // NEED_READ_PART)
        if part_raw > total:
            return Refusal("not_found", f"part {part_raw} は範囲外です（全 {total} パート）").to_json()
        start = (part_raw - 1) * NEED_READ_PART
        chunk = full[start : start + NEED_READ_PART]
        return {
            "ok": True,
            "material_id": m.id,
            "title": m.title,
            "part": part_raw,
            "total_parts": total,
            "has_more": part_raw < total,
            "text": chunk,
        }

    async def _do_search(self, args: dict[str, Any]) -> dict[str, Any]:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return Refusal("bad_request", "search には query（検索語）が要ります").to_json()
        top_k_raw = args.get("top_k", SEARCH_DEFAULT_TOP_K)
        if isinstance(top_k_raw, bool) or not isinstance(top_k_raw, int):
            top_k = SEARCH_DEFAULT_TOP_K
        else:
            top_k = min(max(top_k_raw, 1), SEARCH_MAX_TOP_K)

        terms = _query_terms(query)
        if not terms:
            return {"ok": True, "query": query, "hits": []}

        hits: list[dict[str, Any]] = []
        for m in self.list():
            if m.kind == "folder":
                folder = m.source.get("path", "")
                if not folder or not Path(folder).is_dir():
                    continue
                files = await self._collect_folder_texts(folder)
                for rel, body in files:
                    for idx, para in enumerate(_split_paragraphs(body), 1):
                        sc = _score_paragraph(para, terms)
                        if sc > 0:
                            hits.append(
                                {
                                    "material_id": m.id,
                                    "kind": m.kind,
                                    "title": f"{m.title}/{rel}",
                                    "file": rel,
                                    "paragraph": idx,
                                    "score": sc,
                                    "snippet": para,
                                }
                            )
                continue

            ws = self._workspace_folder()
            if m.kind == "workspace" and ws and self._is_excluded(ws, m.source.get("rel_path", "")):
                continue

            full = await self._read_full_text(m)
            if isinstance(full, Refusal) or not full.strip():
                continue
            for idx, para in enumerate(_split_paragraphs(full), 1):
                sc = _score_paragraph(para, terms)
                if sc > 0:
                    char_pos = full.find(para[:40])
                    part = (max(0, char_pos) // NEED_READ_PART) + 1
                    hits.append(
                        {
                            "material_id": m.id,
                            "kind": m.kind,
                            "title": m.title,
                            "part": part,
                            "paragraph": idx,
                            "score": sc,
                            "snippet": para,
                        }
                    )

        hits.sort(key=lambda h: (-float(h["score"]), str(h["material_id"]), int(h["paragraph"])))
        return {"ok": True, "query": query, "hits": hits[:top_k]}
