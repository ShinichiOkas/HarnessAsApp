"""メモ箱の盤の型と操作。1 文書 = 1 つの箱で、中身は時系列のメモの並び。

メモ: `{"id", "at"（時差つき ISO 8601）, "category"（未分類は inbox）, "text", "attachments": [...]}`
本文とカテゴリは衝突判定のキーを分ける。人が本文を直している間に AI がカテゴリを付けても、両方が残る。
添付は場所だけを持つ（`attachments.py`）。付くのはメモを足す時だけで、後からは変えない。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime
from typing import Any

from comp_sdk import WILDCARD_KEY, OpFailure

FORMAT_NAME = "comp-pad/1"
INBOX = "inbox"
CATEGORY_MAX = 30
PARTS = ("text", "category", "attachments")
_ATTACHMENT = ("label", "filename", "path")
#: カテゴリはファイルへ書き出すときの名前にもなるので、ファイル名に使えない字を断る
_BAD_CATEGORY = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

OPS_DOC = """\
- `{"action": "add_entry", "text": "本文（Markdown 可）", "category": "会議"}`
  メモを 1 件足す。`category` を省くと `inbox`（未分類）。`id` と `at`（時刻）は省けば自動で付く。
- `{"action": "update_entry", "id": "<メモの id>", "category": "会議"}`
  仕分け。既にあるメモの `category` や `text` を変える。書いた欄だけが変わる。
- `{"action": "delete_entry", "id": "<メモの id>"}`
  メモを消す。ユーザーに頼まれたときだけ使う。
添付（`attachments`）は人が画面から足す。メモに付いた物はそのまま残り、後からは変えられない。"""


class _Refused(Exception):
    pass


def empty() -> dict[str, Any]:
    return {"format": FORMAT_NAME, "metadata": {}, "entries": []}


def sniff(doc: Any) -> bool:
    return isinstance(doc, dict) and isinstance(doc.get("entries"), list)


def load(data: bytes) -> dict[str, Any]:
    """ファイルから読む。外で手書きされて id の無いメモには、中身から決まる同じ id を付ける。"""
    doc = json.loads(data.decode("utf-8-sig"))
    if not sniff(doc):
        raise ValueError("メモ箱の形ではありません（entries の配列がありません）")
    seen: set[str] = set()
    entries = []
    for i, raw in enumerate(doc["entries"]):
        if not isinstance(raw, dict):
            raise ValueError(f"entries[{i}] がメモの形ではありません")
        entry = {
            **raw,
            "id": str(raw.get("id") or ""),
            "at": str(raw.get("at") or ""),
            "category": str(raw.get("category") or "").strip() or INBOX,
            "text": str(raw.get("text") or ""),
            "attachments": raw["attachments"] if isinstance(raw.get("attachments"), list) else [],
        }
        if not entry["id"] or entry["id"] in seen:
            entry["id"] = "m-" + hashlib.sha256(f"{i}\0{entry['at']}\0{entry['text']}".encode()).hexdigest()[:8]
        seen.add(entry["id"])
        entries.append(entry)
    return {**empty(), **doc, "entries": entries}


def find(doc: dict[str, Any], entry_id: Any) -> dict[str, Any] | None:
    return next((e for e in doc["entries"] if e["id"] == entry_id), None)


def _text(value: Any, *, has_attachments: bool = False) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text and not has_attachments:
        raise _Refused("本文が空です")
    return text


def _category(value: Any) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not name or name.lower() == INBOX:
        return INBOX
    if len(name) > CATEGORY_MAX or _BAD_CATEGORY.search(name):
        raise _Refused(f'カテゴリ名は {CATEGORY_MAX} 字まで、\\ / : * ? " < > | と改行は使えません: {name!r}')
    return name


def safe_category(name: str) -> str:
    """ほかから来た名前を、断られない形にする。"""
    return _category(_BAD_CATEGORY.sub("_", name).strip()[:CATEGORY_MAX])


def _at(value: Any) -> str:
    if not value:
        return datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        raise _Refused(f"at は ISO 8601 の時刻です: {value!r}") from None
    return (when if when.tzinfo else when.astimezone()).isoformat(timespec="seconds")


def _attachments(value: Any) -> list[dict[str, str]]:
    items = value or []
    if not isinstance(items, list) or not all(isinstance(a, dict) and all(isinstance(a.get(k), str) for k in _ATTACHMENT) for a in items):
        raise _Refused(f"attachments は {'・'.join(_ATTACHMENT)} を持つ物の並びです")
    return [{k: a[k] for k in _ATTACHMENT} for a in items]


def _add(doc: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    attachments = _attachments(op.get("attachments"))
    entry = {
        "id": str(op.get("id") or f"m-{uuid.uuid4().hex[:8]}"),
        "at": _at(op.get("at")),
        "category": _category(op.get("category")),
        "text": _text(op.get("text"), has_attachments=bool(attachments)),
        "attachments": attachments,
    }
    if find(doc, entry["id"]) is not None:
        raise _Refused(f"同じ id のメモがあります: {entry['id']}")
    doc["entries"].append(entry)
    return {"action": "add_entry", **entry}


def _update(doc: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    entry = _existing(doc, op)
    if "attachments" in op:
        raise _Refused("メモの attachments は後から変えられません")
    done: dict[str, Any] = {}
    if "text" in op:
        done["text"] = _text(op["text"], has_attachments=bool(entry["attachments"]))
    if "category" in op:
        done["category"] = _category(op["category"])
    if not done:
        raise _Refused("変える欄（text か category）がありません")
    entry.update(done)
    return {"action": "update_entry", "id": entry["id"], **done}


def _delete(doc: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    entry = _existing(doc, op)
    doc["entries"].remove(entry)
    return {"action": "delete_entry", "id": entry["id"]}


def _existing(doc: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    entry = find(doc, op.get("id"))
    if entry is None:
        raise _Refused(f"その id のメモはありません: {op.get('id')!r}")
    return entry


_ACTIONS = {"add_entry": _add, "update_entry": _update, "delete_entry": _delete}


def apply(doc: dict[str, Any], ops: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]], list[OpFailure]]:
    applied: list[dict[str, Any]] = []
    failures: list[OpFailure] = []
    for op in ops:
        run = _ACTIONS.get(op.get("action", ""))
        try:
            if run is None:
                raise _Refused(f"知らない action です: {op.get('action')!r}（使えるのは {'・'.join(_ACTIONS)}）")
            applied.append(run(doc, op))
        except _Refused as exc:
            failures.append(OpFailure(op, str(exc)))
    doc["entries"].sort(key=lambda e: _order(e["at"]))
    return doc, applied, failures


def _order(at: str) -> float:
    try:
        return datetime.fromisoformat(at).timestamp()
    except ValueError:
        return 0.0


def _key(entry_id: Any, part: str) -> str:
    return f"entry:{entry_id}:{part}"


def touches(_doc: dict[str, Any], op: dict[str, Any]) -> set[str]:
    action, entry_id = op.get("action"), op.get("id")
    if action == "add_entry":
        return {_key(entry_id, p) for p in PARTS} if entry_id else set()
    if action == "update_entry":
        return {_key(entry_id, p) for p in PARTS if p in op}
    if action == "delete_entry":
        return {_key(entry_id, p) for p in PARTS}
    return {WILDCARD_KEY}


def diff(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    return _ops_between(old, new, None)


def restore(doc: dict[str, Any], prev: dict[str, Any], keys: set[str]) -> list[dict[str, Any]]:
    """`keys` が指す所だけを `prev` の姿へ戻す操作。"""
    return _ops_between(doc, prev, keys)


def _ops_between(old: dict[str, Any], new: dict[str, Any], keys: set[str] | None) -> list[dict[str, Any]]:
    def wanted(entry_id: str, part: str) -> bool:
        return keys is None or _key(entry_id, part) in keys

    before = {e["id"]: e for e in old["entries"]}
    after = {e["id"]: e for e in new["entries"]}
    ops: list[dict[str, Any]] = []
    for entry_id, entry in after.items():
        if entry_id not in before:
            if wanted(entry_id, "text"):
                ops.append({"action": "add_entry", **entry})
            continue
        changed = {p: entry[p] for p in PARTS if wanted(entry_id, p) and entry[p] != before[entry_id][p]}
        if changed:
            ops.append({"action": "update_entry", "id": entry_id, **changed})
    ops += [{"action": "delete_entry", "id": i} for i in before if i not in after and wanted(i, "text")]
    return ops


def category_label(name: str) -> str:
    return "inbox（未分類）" if name == INBOX else name


def one_line(text: str, width: int = 40) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[:width] + "…"


def title(entry: dict[str, Any], width: int = 40) -> str:
    """メモを 1 行で。本文が無ければ添付の名前。"""
    return one_line(entry["text"] or "、".join(a["filename"] for a in entry["attachments"]), width)


def describe(ops: list[dict[str, Any]]) -> str:
    parts = []
    for op in ops:
        if op["action"] == "add_entry":
            parts.append(f"メモ「{title(op, 20)}」を{category_label(op['category'])}に追加")
        elif op["action"] == "delete_entry":
            parts.append(f"メモ {op['id']} を削除")
        elif "category" in op:
            parts.append(f"メモ {op['id']} を{category_label(op['category'])}へ" + ("（本文も変更）" if "text" in op else ""))
        else:
            parts.append(f"メモ {op['id']} の本文を変更")
    return "、".join(parts[:5]) + (f" ほか {len(parts) - 5} 件" if len(parts) > 5 else "")
