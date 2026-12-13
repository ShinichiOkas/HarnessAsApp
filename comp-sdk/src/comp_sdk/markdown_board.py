"""Markdown の盤の型（文書系アプリが共有する）。`app.whiteboard(**whiteboard_kwargs(...))` に渡すフックを純関数で持つ。

- 盤の中身は段落（空行で区切った行のまとまり）の並び。op は段落の差し替え（`replace`）・挿入（`insert`）・削除（`delete`）・全体の置き換え（`replace_all`）。
  鍵は `para:<段落 id>`（別の段落を直す 2 人は衝突しない）
- 住み家のファイルは素の Markdown だけ（`to_file`・印なし）。`doc_id` と段落 id は SDK 側の控えに持ち、
  SDK の住み家が `dump.file_layer`（`FILE_LAYER`）を見て読み書きする。`load`／`dump` は版の写しの形（本文 ＋ 末尾の印）
- どのフックも入力を書き換えない・同じ入力から同じ出力。誤りは例外にせず `OpFailure`（`load` だけは「この型でない」で例外）
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
import re
from typing import Any

from ._types import OpFailure

Doc = dict[str, Any]
Op = dict[str, Any]

__all__ = [
    "FORMAT", "SUFFIX", "KEY_PREFIX", "META_KEY", "TAUGHT_ACTIONS", "OP_EXAMPLES", "OPS_DOC",
    "empty", "apply", "touches", "sniff", "load", "dump", "render_for_llm", "describe", "diff", "restore",
    "whiteboard_kwargs", "text_of", "from_text", "split_blocks", "example_doc",
    "to_file", "from_file", "unmatched", "FILE_LAYER",
]

FORMAT = "comp-markdown/1"
SUFFIX = ".md"
KEY_PREFIX = "para:"
META_KEY = "meta"
DEFAULT_SEP = "\n\n"
TAUGHT_ACTIONS: tuple[str, ...] = ("replace", "insert", "delete", "replace_all")
ALL_ACTIONS: tuple[str, ...] = (*TAUGHT_ACTIONS, "format")
EOLS = ("\n", "\r\n")

TRAILER_HEAD = "<!-- comp-doc "
TRAILER_TAIL = " -->"
_TRAILER_RE = re.compile(r"^<!-- comp-doc (\{.*\}) -->[ \t]*$")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}\Z")
_AUTO_ID_RE = re.compile(r"^p(\d+)$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
HASH_LEN = 6


class _Reject(Exception):
    """1 つの op を当てない理由（`OpFailure.reason`）。"""


# ----------------------------------------------------------------------------
# 段落の分け方
# ----------------------------------------------------------------------------
def _lines(s: str) -> list[str]:
    parts = s.split("\n")
    out = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        out.append(parts[-1])
    return out


def _blank(line: str) -> bool:
    return line.strip() == ""


def split_blocks(text: str) -> tuple[str, list[tuple[str, str]], str]:
    """本文（改行は `\\n`）を `(lead, [(段落の本文, 次との間の空白)], tail)` に分ける。

    `lead + Σ(text + sep) の最後の sep を除く + tail == text`（最後の段落の sep は `""`）。
    """
    lines = _lines(text)
    lead_parts: list[str] = []
    blocks: list[list[str]] = []  # 段落の行
    gaps: list[list[str]] = []  # 段落の後の空行
    fence: tuple[str, int] | None = None  # (字, 長さ) か ("$$", 0) か ("---", 0)
    first_line = True
    for line in lines:
        body = line.rstrip("\n")
        if fence is not None:
            blocks[-1].append(line)
            kind, n = fence
            if kind == "$$":
                if body.strip() == "$$":
                    fence = None
            elif kind == "---":
                if body.rstrip() in ("---", "..."):
                    fence = None
            else:
                m = _FENCE_RE.match(body)
                if m and m.group(1)[0] == kind and len(m.group(1)) >= n and body.strip() == m.group(1).strip():
                    fence = None
            first_line = False
            continue
        if _blank(line):
            if blocks:
                gaps[-1].append(line)
            else:
                lead_parts.append(line)
            first_line = False
            continue
        if not blocks or gaps[-1]:
            blocks.append([])
            gaps.append([])
        blocks[-1].append(line)
        if first_line and body.rstrip() == "---":
            fence = ("---", 0)
        else:
            m = _FENCE_RE.match(body)
            if m:
                fence = (m.group(1)[0], len(m.group(1)))
            elif body.strip() == "$$":
                fence = ("$$", 0)
        first_line = False
    out: list[tuple[str, str]] = []
    tail = ""
    for i, (bl, gp) in enumerate(zip(blocks, gaps)):
        joined = "".join(bl)
        if joined.endswith("\n"):
            body, nl = joined[:-1], "\n"
        else:
            body, nl = joined, ""
        sep = nl + "".join(gp)
        if i == len(blocks) - 1:
            tail = sep
            sep = ""
        out.append((body, sep))
    lead = "".join(lead_parts)
    if not blocks:
        return lead, [], ""
    return lead, out, tail


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:HASH_LEN]


def _join(doc: Doc) -> str:
    blocks = doc.get("blocks") or []
    if not blocks:
        return str(doc.get("lead", ""))
    parts = [str(doc.get("lead", ""))]
    for i, b in enumerate(blocks):
        parts.append(b["text"])
        if i < len(blocks) - 1:
            sep = b.get("sep") or DEFAULT_SEP
            parts.append(sep if "\n\n" in sep.replace(" ", "").replace("\t", "") else DEFAULT_SEP)
    parts.append(str(doc.get("tail", "")))
    return "".join(parts)


def text_of(doc: Doc) -> str:
    """文書の Markdown の本文（末尾の印を含まない・改行は `\\n`）。"""
    return _join(doc)


def _next_number(doc: Doc) -> int:
    n = doc.get("next")
    n = n if isinstance(n, int) and not isinstance(n, bool) and n >= 1 else 1
    for b in doc.get("blocks") or []:
        m = _AUTO_ID_RE.match(str(b.get("id", "")))
        if m:
            n = max(n, int(m.group(1)) + 1)
    return n


def from_text(text: str, doc_id: str | None = None, *, eol: str = "\n") -> Doc:
    """本文から盤の中身を作る（段落 id は `p1`…）。"""
    lead, parts, tail = split_blocks(text)
    blocks = [{"id": f"p{i + 1}", "text": t, "sep": s or DEFAULT_SEP} for i, (t, s) in enumerate(parts)]
    if blocks:
        blocks[-1]["sep"] = DEFAULT_SEP
    meta: dict[str, Any] = {}
    if doc_id:
        meta["doc_id"] = doc_id
    return {"metadata": meta, "lead": lead, "blocks": blocks, "tail": tail, "eol": eol, "next": len(blocks) + 1}


# ----------------------------------------------------------------------------
# フック: empty・sniff・load・dump
# ----------------------------------------------------------------------------
def empty() -> Doc:
    """新しい空の文書（時刻・乱数を使わない）。"""
    return {"metadata": {}, "lead": "", "blocks": [], "tail": "", "eol": "\n", "next": 1}


def _valid_doc(doc: Any) -> bool:
    if not isinstance(doc, dict) or not isinstance(doc.get("blocks"), list):
        return False
    ids = set()
    for b in doc["blocks"]:
        if not (isinstance(b, dict) and isinstance(b.get("id"), str) and isinstance(b.get("text"), str)):
            return False
        if b["id"] in ids:
            return False
        ids.add(b["id"])
    return True


def sniff(doc: Any) -> bool:
    """`load` できた物はこの型（`.md` は全部）。"""
    return _valid_doc(doc)


def _split_trailer(text: str) -> tuple[str, dict[str, Any] | None]:
    """末尾の印の行を外す（直前の空行 1 つも）。印が無い・壊れていれば (本文, None)。"""
    stripped = text.rstrip("\n")
    nl = stripped.rfind("\n")
    last = stripped[nl + 1:]
    m = _TRAILER_RE.match(last)
    if not m:
        return text, None
    try:
        info = json.loads(m.group(1))
    except ValueError:
        return text, None
    if not isinstance(info, dict):
        return text, None
    body = stripped[:nl + 1] if nl >= 0 else ""
    if body.endswith("\n\n"):
        body = body[:-1]
    return body, info


def _decode(data: bytes) -> tuple[str, str]:
    raw = data.decode("utf-8-sig")
    eol = "\r\n" if "\r\n" in raw else "\n"
    return raw.replace("\r\n", "\n"), eol


def load(data: bytes) -> Doc:
    """版の写し（本文 ＋ 末尾の印）→ 盤の中身。印が無ければ `p1`…。UTF-8 でなければ例外（この型でない）。"""
    text, eol = _decode(data)
    body, info = _split_trailer(text)
    doc = from_text(body, eol=eol)
    if info is None:
        return doc
    _assign(doc, info)
    return doc


def _pairs_of(info: dict[str, Any]) -> list[tuple[str, str]]:
    old = info.get("blocks")
    pairs: list[tuple[str, str]] = []
    if isinstance(old, list):
        for item in old:
            if (isinstance(item, list) and len(item) == 2 and all(isinstance(x, str) for x in item)
                    and _ID_RE.match(item[0])):
                pairs.append((item[0], item[1]))
    seen_ids = [p[0] for p in pairs]
    if len(set(seen_ids)) != len(seen_ids):
        return []
    return pairs


def _matches(doc: Doc, info: dict[str, Any]) -> int:
    """控え（印）の段落のうち、本文のハッシュの並びで合う数。"""
    pairs = _pairs_of(info)
    new_hashes = [_hash(b["text"]) for b in doc["blocks"]]
    sm = difflib.SequenceMatcher(None, [h for _, h in pairs], new_hashes, autojunk=False)
    return sum(i2 - i1 for tag, i1, i2, _j1, _j2 in sm.get_opcodes() if tag == "equal")


def _assign(doc: Doc, info: dict[str, Any]) -> int:
    """控え（印）の `doc_id`・段落 id を doc に当てる（変わっていない段落は同じ id・ほかは `next` から）。合った数を返す。"""
    doc_id = info.get("doc_id")
    if isinstance(doc_id, str) and doc_id:
        doc["metadata"]["doc_id"] = doc_id
    old = info.get("blocks")
    nxt = info.get("next")
    nxt = nxt if isinstance(nxt, int) and not isinstance(nxt, bool) and nxt >= 1 else 1
    pairs: list[tuple[str, str]] = []
    if isinstance(old, list):
        for item in old:
            if (isinstance(item, list) and len(item) == 2 and all(isinstance(x, str) for x in item)
                    and _ID_RE.match(item[0])):
                pairs.append((item[0], item[1]))
    seen_ids = [p[0] for p in pairs]
    if len(set(seen_ids)) != len(seen_ids):
        pairs = []
    for pid, _ in pairs:
        m = _AUTO_ID_RE.match(pid)
        if m:
            nxt = max(nxt, int(m.group(1)) + 1)
    blocks = doc["blocks"]
    new_hashes = [_hash(b["text"]) for b in blocks]
    ids: list[str | None] = [None] * len(blocks)
    matched = 0
    sm = difflib.SequenceMatcher(None, [h for _, h in pairs], new_hashes, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                ids[j1 + k] = pairs[i1 + k][0]
                matched += 1
    for i, b in enumerate(blocks):
        if ids[i] is None:
            ids[i] = f"p{nxt}"
            nxt += 1
        b["id"] = ids[i]
    doc["next"] = nxt
    return matched


def _info(doc: Doc) -> dict[str, Any]:
    """控え（印）の中身: `doc_id`・`next`・段落の `[id, hash6]`。"""
    meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
    info: dict[str, Any] = {}
    if isinstance(meta.get("doc_id"), str) and meta["doc_id"]:
        info["doc_id"] = meta["doc_id"]
    info["next"] = _next_number(doc)
    info["blocks"] = [[b["id"], _hash(b["text"])] for b in doc.get("blocks") or []]
    return info


def _eol_bytes(text: str, doc: Doc) -> bytes:
    eol = doc.get("eol") if doc.get("eol") in EOLS else "\n"
    if eol != "\n":
        text = text.replace("\n", eol)
    return text.encode("utf-8")


def to_file(doc: Doc, path: str | None = None) -> tuple[bytes, dict[str, Any]]:
    """盤の中身 → (住み家のファイルの中身〈素の Markdown・印なし〉, 控えの中身)。

    `path` は住み家のファイルのパス（住み家が渡す）。この型は使わない（パスで本文を変える型のアプリが `file_layer` を差し替えるための口）。
    """
    return _eol_bytes(_join(doc), doc), _info(doc)


# `from_file` の `how`
HOW_LEGACY, HOW_OWN, HOW_OTHER, HOW_STALE, HOW_NONE = "legacy", "own", "other", "stale", "none"


def from_file(data: bytes, own: dict[str, Any] | None = None,
              others: Any = (), path: str | None = None) -> tuple[Doc, str]:
    """住み家のファイルの中身 ＋ 控え → (盤の中身, how)。UTF-8 でなければ例外（この型でない）。

    末尾の印があればそれを使う（`legacy`）。同じファイルの控え `own` が 1 段落でも合えば `own`（段落 0 の文書どうしは合う）。
    合わなければ `doc_id` も採らない（`stale`）。`own` が無ければ `others` のうち最も多く合う物が半分以上合えば `other`。
    `path` は `to_file` と同じ（この型は使わない）。
    """
    text, eol = _decode(data)
    body, info = _split_trailer(text)
    if info is not None:
        doc = from_text(body, eol=eol)
        _assign(doc, info)
        return doc, HOW_LEGACY
    doc = from_text(body, eol=eol)
    n = len(doc["blocks"])
    if isinstance(own, dict):
        if (n == 0 and not _pairs_of(own)) or _matches(doc, own) > 0:
            _assign(doc, own)
            return doc, HOW_OWN
        return doc, HOW_STALE
    best: dict[str, Any] | None = None
    best_n = 0
    for cand in others or ():
        if not isinstance(cand, dict):
            continue
        m = _matches(doc, cand)
        if m > best_n:
            best, best_n = cand, m
    if best is not None and best_n * 2 >= n:
        _assign(doc, best)
        return doc, HOW_OTHER
    return doc, HOW_NONE


def unmatched(doc: Doc, info: dict[str, Any] | None) -> int:
    """`doc` の段落のうち、控え `info` の id とハッシュの組に無い数（SDK が「合わない段落」を数えるため）。"""
    if not isinstance(info, dict):
        return len(doc.get("blocks") or [])
    have = {(i, h) for i, h in _pairs_of(info)}
    return sum(1 for b in doc.get("blocks") or [] if (b["id"], _hash(b["text"])) not in have)


def dump(doc: Doc) -> bytes:
    """盤の中身 → 版の写しの中身（本文 ＋ 空行 ＋ 末尾の印）。住み家のファイルには `to_file` を使う。"""
    body = _join(doc)
    if body and not body.endswith("\n"):
        body += "\n"
    info = _info(doc)
    trailer = TRAILER_HEAD + json.dumps(info, ensure_ascii=True, separators=(",", ":")) + TRAILER_TAIL
    out = body + ("\n" if body else "") + trailer + "\n"
    eol = doc.get("eol") if doc.get("eol") in EOLS else "\n"
    if eol != "\n":
        out = out.replace("\n", eol)
    return out.encode("utf-8")


# ----------------------------------------------------------------------------
# op の当て方
# ----------------------------------------------------------------------------
def _index(blocks: list[dict[str, Any]], pid: Any) -> int:
    if not isinstance(pid, str) or not pid:
        raise _Reject("id は段落の id（文字列）です")
    for i, b in enumerate(blocks):
        if b["id"] == pid:
            return i
    raise _Reject(f"段落 {pid} がありません")


def _range(blocks: list[dict[str, Any]], op: Op) -> tuple[int, int]:
    i = _index(blocks, op.get("id"))
    to = op.get("to")
    if to is None:
        return i, i
    j = _index(blocks, to)
    if j < i:
        raise _Reject(f"to（{to}）が id（{op.get('id')}）より前にあります")
    return i, j


def _text(op: Op, *, allow_empty: bool) -> str:
    t = op.get("text")
    if not isinstance(t, str):
        raise _Reject("text は文字列です")
    t = t.replace("\r\n", "\n")
    if not allow_empty and not t.strip():
        raise _Reject("insert の text が空です")
    return t


def _sep_of(op: Op) -> str | None:
    s = op.get("sep")
    if s is None:
        return None
    if not isinstance(s, str) or s.strip() != "" or "\n\n" not in s.replace(" ", "").replace("\t", ""):
        raise _Reject("sep は空行を含む空白です")
    return s


def _pieces(text: str) -> list[tuple[str, str]]:
    """op の text を段落に分ける（前後の空白は捨てる）。空なら []。"""
    _, parts, _ = split_blocks(text)
    return [(t, s or DEFAULT_SEP) for t, s in parts]


def _new_blocks(doc: Doc, pieces: list[tuple[str, str]], first_id: str | None, last_sep: str) -> tuple[list[dict], list[str]]:
    taken = {b["id"] for b in doc["blocks"]}
    out: list[dict] = []
    new_ids: list[str] = []
    n = _next_number(doc)
    for k, (t, s) in enumerate(pieces):
        if k == 0 and first_id is not None:
            pid = first_id
        else:
            while f"p{n}" in taken:
                n += 1
            pid = f"p{n}"
            n += 1
            new_ids.append(pid)
        taken.add(pid)
        out.append({"id": pid, "text": t, "sep": s if k < len(pieces) - 1 else last_sep})
    doc["next"] = max(n, _next_number({"blocks": doc["blocks"] + out, "next": doc.get("next")}))
    return out, new_ids


def _apply_replace(doc: Doc, op: Op) -> Op:
    blocks = doc["blocks"]
    if op.get("find") is not None and op.get("to") is not None:
        raise _Reject("find と to は一緒に使えません")
    i, j = _range(blocks, op)
    text = _text(op, allow_empty=True)
    sep = _sep_of(op)
    find = op.get("find")
    if find is not None:
        if not isinstance(find, str) or not find:
            raise _Reject("find は空でない文字列です")
        find = find.replace("\r\n", "\n")
        cur = blocks[i]["text"]
        n = cur.count(find)
        if n == 0:
            raise _Reject(f"段落 {blocks[i]['id']} に find の字句がありません")
        if n > 1:
            raise _Reject(f"段落 {blocks[i]['id']} に find の字句が {n} 回あります（1 回だけ現れる字句にしてください）")
        text = cur.replace(find, text, 1)
    pieces = _pieces(text)
    last_sep = sep if sep is not None else blocks[j].get("sep") or DEFAULT_SEP
    out = dict(op)
    if not pieces:
        del blocks[i:j + 1]
        out["new_ids"] = []
        return out
    first = blocks[i]["id"]
    removed = {b["id"] for b in blocks[i:j + 1]}
    rest = [b for b in blocks if b["id"] not in removed]
    tmp = dict(doc)
    tmp["blocks"] = rest
    new, new_ids = _new_blocks(tmp, pieces, first, last_sep)
    doc["next"] = tmp["next"]
    blocks[i:j + 1] = new
    out["new_ids"] = new_ids
    return out


def _apply_replace_all(doc: Doc, op: Op) -> Op:
    """文書の全部の段落で、字句 `find` を `text` に置き換える。段落の境（空行）をまたぐ字句・空行を足す置き換えは断る。"""
    find, text = op.get("find"), op.get("text")
    if not isinstance(find, str) or not find:
        raise _Reject("replace_all の find は空でない文字列です")
    if not isinstance(text, str):
        raise _Reject("replace_all の text は文字列です")
    find, text = find.replace("\r\n", "\n"), text.replace("\r\n", "\n")
    if "\n\n" in find or "\n\n" in text:
        raise _Reject("replace_all は段落の境（空行）をまたげません（段落ごとに replace を使ってください）")
    count = 0
    ids: list[str] = []
    for b in doc["blocks"]:
        n = b["text"].count(find)
        if n:
            b["text"] = b["text"].replace(find, text)
            count += n
            ids.append(b["id"])
    if not count:
        raise _Reject("文書に find の字句がありません")
    out = dict(op)
    out["count"] = count
    out["ids"] = ids
    return out


def _apply_insert(doc: Doc, op: Op) -> Op:
    blocks = doc["blocks"]
    after, before = op.get("after"), op.get("before")
    if after is not None and before is not None:
        raise _Reject("after と before は一緒に使えません")
    text = _text(op, allow_empty=False)
    sep = _sep_of(op)
    want = op.get("id")
    if want is not None:
        if not isinstance(want, str) or not _ID_RE.match(want):
            raise _Reject("id は英数字・_・- の 32 字までです")
        if any(b["id"] == want for b in blocks):
            raise _Reject(f"id {want} は使われています")
    if after is not None:
        pos = _index(blocks, after) + 1
    elif before is not None:
        pos = _index(blocks, before)
    else:
        pos = len(blocks)
    pieces = _pieces(text)
    if not pieces:
        raise _Reject("insert の text が空です")
    first_id = want
    new, new_ids = _new_blocks(doc, pieces, first_id, sep if sep is not None else DEFAULT_SEP)
    blocks[pos:pos] = new
    out = dict(op)
    if want is None:
        out["id"] = new_ids.pop(0)
    out["new_ids"] = new_ids
    return out


def _apply_delete(doc: Doc, op: Op) -> Op:
    blocks = doc["blocks"]
    i, j = _range(blocks, op)
    del blocks[i:j + 1]
    return dict(op)


def _apply_format(doc: Doc, op: Op) -> Op:
    for k in ("lead", "tail"):
        if k in op:
            v = op[k]
            if not isinstance(v, str) or v.strip() != "":
                raise _Reject(f"{k} は空白の文字列です")
    if "eol" in op and op["eol"] not in EOLS:
        raise _Reject("eol は \\n か \\r\\n です")
    for k in ("lead", "tail", "eol"):
        if k in op:
            doc[k] = op[k].replace("\r\n", "\n") if k != "eol" else op[k]
    return dict(op)


_HANDLERS = {
    "replace": _apply_replace,
    "insert": _apply_insert,
    "delete": _apply_delete,
    "format": _apply_format,
    "replace_all": _apply_replace_all,
}


def apply(doc: Doc, ops: list[Op]) -> tuple[Doc, list[Op], list[OpFailure]]:
    """ops を先頭から当てる。断った op は `failures`（その op だけ当たらない）。入力は書き換えない。"""
    new = copy.deepcopy(doc)
    if not isinstance(new.get("blocks"), list):
        new["blocks"] = []
    applied: list[Op] = []
    failures: list[OpFailure] = []
    for op in ops:
        if not isinstance(op, dict):
            failures.append(OpFailure({"action": None, "value": op}, "op は {\"action\": …} の形です"))
            continue
        h = _HANDLERS.get(op.get("action"))  # type: ignore[arg-type]
        if h is None:
            failures.append(OpFailure(op, f"知らない action です: {op.get('action')}（{'・'.join(TAUGHT_ACTIONS)}）"))
            continue
        trial = copy.deepcopy(new)
        try:
            done = h(trial, copy.deepcopy(op))
        except _Reject as e:
            failures.append(OpFailure(op, str(e)))
            continue
        new = trial
        applied.append(done)
    if applied:
        new["next"] = _next_number(new)
    return new, applied, failures


def _keys(ids: list[str]) -> set[str]:
    return {KEY_PREFIX + i for i in ids}


def touches(doc: Doc, op: Op) -> frozenset[str]:
    """op が触る鍵（`para:<id>`・`meta`）。範囲は `doc`（いま当てようとしている最新の盤）で求める。"""
    if not isinstance(op, dict):
        return frozenset()
    a = op.get("action")
    if a == "format":
        return frozenset({META_KEY})
    extra = [i for i in (op.get("new_ids") or []) if isinstance(i, str)]
    if a == "replace_all":
        done = [i for i in (op.get("ids") or []) if isinstance(i, str)]
        if not done:
            find = op.get("find")
            blocks = doc.get("blocks") or [] if isinstance(doc, dict) else []
            done = [b.get("id") for b in blocks if isinstance(find, str) and find and find in (b.get("text") or "")]
        return frozenset(_keys([i for i in done if isinstance(i, str)]))
    if a == "insert":
        ids = [op["id"]] if isinstance(op.get("id"), str) else []
        return frozenset(_keys(ids + extra))
    if a in ("replace", "delete"):
        blocks = doc.get("blocks") or [] if isinstance(doc, dict) else []
        pid, to = op.get("id"), op.get("to")
        ids = [pid] if isinstance(pid, str) else []
        if isinstance(pid, str) and isinstance(to, str):
            order = [b.get("id") for b in blocks]
            if pid in order and to in order and order.index(to) >= order.index(pid):
                ids = order[order.index(pid):order.index(to) + 1]
            else:
                ids = [pid, to]
        return frozenset(_keys(ids + extra))
    return frozenset()


# ----------------------------------------------------------------------------
# 見せ方（render_for_llm・describe）
# ----------------------------------------------------------------------------
EMPTY_TEXT = "（空の文書。insert で書き始めてください）"


def render_for_llm(doc: Doc, focus: str = "") -> str:
    """専門家に見せる盤: 段落ごとに頭に `[id]`。"""
    blocks = doc.get("blocks") or []
    if not blocks:
        return EMPTY_TEXT
    return "\n\n".join(f"[{b['id']}] {b['text']}" for b in blocks)


_WORDS = {
    "replace": "段落の差し替え",
    "insert": "挿入",
    "delete": "削除",
    "format": "書式",
    "replace_all": "全体の置き換え",
}


def describe(ops: list[Op]) -> str:
    counts: dict[str, int] = {}
    for op in ops:
        a = op.get("action") if isinstance(op, dict) else None
        if a in _WORDS:
            counts[a] = counts.get(a, 0) + 1
    return "・".join(f"{_WORDS[a]} {n}" if a != "format" else _WORDS[a] for a, n in counts.items())


# ----------------------------------------------------------------------------
# diff・restore（外の書き換えの取り込み・取り消し）
# ----------------------------------------------------------------------------
def _sep_at(blocks: list[dict], i: int) -> str:
    """段落 i の後の空白（最後の段落は使わないので ""）。"""
    if i >= len(blocks) - 1:
        return ""
    return blocks[i].get("sep") or DEFAULT_SEP


def diff(old: Doc, new: Doc) -> list[Op]:
    """old を new にする ops（段落の本文の並びを突き合わせる）。`dump(apply(old, ops)) == dump(new)`（id は違ってよい）。"""
    ob = old.get("blocks") or []
    nb = new.get("blocks") or []
    ops: list[Op] = []
    sm = difflib.SequenceMatcher(None, [b["text"] for b in ob], [b["text"] for b in nb], autojunk=False)
    prev_id: str | None = None
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                if _sep_at(nb, j1 + k) and (ob[i1 + k].get("sep") or DEFAULT_SEP) != _sep_at(nb, j1 + k):
                    ops.append({"action": "replace", "id": ob[i1 + k]["id"], "text": nb[j1 + k]["text"],
                                "sep": _sep_at(nb, j1 + k)})
            prev_id = ob[i2 - 1]["id"]
            continue
        common = min(i2 - i1, j2 - j1)
        for k in range(common):
            op: Op = {"action": "replace", "id": ob[i1 + k]["id"], "text": nb[j1 + k]["text"]}
            if _sep_at(nb, j1 + k):
                op["sep"] = _sep_at(nb, j1 + k)
            ops.append(op)
            prev_id = ob[i1 + k]["id"]
        for k in range(i1 + common, i2):
            ops.append({"action": "delete", "id": ob[k]["id"]})
        if j1 + common < j2:
            rest = range(j1 + common, j2)
            text = "".join(nb[k]["text"] + (_sep_at(nb, k) or DEFAULT_SEP) for k in list(rest)[:-1]) + nb[j2 - 1]["text"]
            op = {"action": "insert", "text": text}
            if _sep_at(nb, j2 - 1):
                op["sep"] = _sep_at(nb, j2 - 1)
            if prev_id is not None:
                op["after"] = prev_id
            elif i2 < len(ob):
                op["before"] = ob[i2]["id"]
            ops.append(op)
    fmt: dict[str, Any] = {}
    for k, dflt in (("lead", ""), ("tail", ""), ("eol", "\n")):
        if old.get(k, dflt) != new.get(k, dflt):
            fmt[k] = new.get(k, dflt)
    if fmt:
        ops.append({"action": "format", **fmt})
    return ops


def restore(doc: Doc, prev: Doc, keys: set[str]) -> list[Op]:
    """鍵の段落を prev の値へ戻す ops。prev に無い段落は消し、doc に無い段落は同じ id で prev の位置へ足し直す。"""
    want = {k[len(KEY_PREFIX):] for k in keys if isinstance(k, str) and k.startswith(KEY_PREFIX)}
    cur = {b["id"]: b for b in doc.get("blocks") or []}
    pb = prev.get("blocks") or []
    pmap = {b["id"]: b for b in pb}
    ops: list[Op] = []
    for pid in sorted(want):
        if pid in cur and pid not in pmap:
            ops.append({"action": "delete", "id": pid})
    for pid in sorted(want):
        if pid in cur and pid in pmap:
            c, p = cur[pid], pmap[pid]
            if c["text"] != p["text"] or (c.get("sep") or DEFAULT_SEP) != (p.get("sep") or DEFAULT_SEP):
                ops.append({"action": "replace", "id": pid, "text": p["text"], "sep": p.get("sep") or DEFAULT_SEP})
    present = {pid for pid in cur if pid not in want or pid in pmap}
    for idx, b in enumerate(pb):
        pid = b["id"]
        if pid in want and pid not in cur:
            op: Op = {"action": "insert", "id": pid, "text": b["text"], "sep": b.get("sep") or DEFAULT_SEP}
            anchor = next((pb[k]["id"] for k in range(idx - 1, -1, -1) if pb[k]["id"] in present), None)
            if anchor is not None:
                op["after"] = anchor
            else:
                nxt = next((pb[k]["id"] for k in range(idx + 1, len(pb)) if pb[k]["id"] in present), None)
                if nxt is not None:
                    op["before"] = nxt
            ops.append(op)
            present.add(pid)
    return ops


# ----------------------------------------------------------------------------
# 専門家に教える op の説明（例は盤に当てて試験する）
# ----------------------------------------------------------------------------
OP_EXAMPLES: dict[str, Op] = {
    "replace": {"action": "replace", "id": "p2", "text": "背景を一文で言い直した段落。"},
    "insert": {"action": "insert", "after": "p2", "text": "## 目的\n\n目的を書いた段落。"},
    "delete": {"action": "delete", "id": "p4"},
    "replace_all": {"action": "replace_all", "find": "来月", "text": "11 月"},
}
FIND_EXAMPLE: Op = {"action": "replace", "id": "p3", "find": "来月", "text": "11 月"}
RANGE_EXAMPLE: Op = {"action": "replace", "id": "p2", "to": "p3", "text": "二つの段落をまとめた一つの段落。"}


def example_doc() -> Doc:
    """`OP_EXAMPLES` が指す id（p1〜p4）がある盤。"""
    return from_text("# 企画書\n\n背景の段落。\n\n来月に始める。\n\n古いメモ。\n")


def _j(op: Op) -> str:
    return json.dumps(op, ensure_ascii=False)


OPS_DOC = f"""盤は Markdown の文書で、空行で区切った**段落**の並びです。盤の行は段落ごとに `[p3] 本文` の形で、`p3` が段落の id です。
`ops` は次の 4 種類の op の配列で、先頭から順に当たります。1 つの op が断られても、ほかの op は当たります。

- `replace`: 段落 `id` の本文を `text` に差し替える。
  `{_j(OP_EXAMPLES["replace"])}`
  - 長い段落の一部だけを直すときは `find`（その段落にちょうど 1 回だけ現れる字句。空白・改行まで正確に）を付けると、その字句だけが `text` に置き換わる。
    `{_j(FIND_EXAMPLE)}`
  - `to` を付けると `id` から `to` までの段落をまとめて差し替える（`find` と一緒には使えない）。
    `{_j(RANGE_EXAMPLE)}`
  - `text` に空行を入れると段落が分かれる（見出しと本文を分けるなど）。
- `insert`: 段落 `after` の後（または `before` の前）に `text` を足す。どちらも無ければ文書の末尾。空の文書はこれで書き始める。
  `{_j(OP_EXAMPLES["insert"])}`
- `delete`: 段落 `id`（`to` を付ければ `to` まで）を消す。頼まれたときだけ。
  `{_j(OP_EXAMPLES["delete"])}`
- `replace_all`: 文書の**全部の段落**で字句 `find` を `text` に置き換える（「すべて置き換えて」の依頼。盤の一部しか見えていなくても
  使える・段落に何回あってもよい・空行はまたげない）。
  `{_j(OP_EXAMPLES["replace_all"])}`

変えない段落は op に書かない。文書の全体を書き直さない（変わる段落だけを返す）。id は盤の行にある物だけを使う。
"""


class _FileLayer:
    """住み家のファイルと控えの組。SDK の住み家は `spec.dump.file_layer` を見てこれを使う。"""

    to_file = staticmethod(to_file)
    from_file = staticmethod(from_file)
    unmatched = staticmethod(unmatched)


FILE_LAYER = _FileLayer()
dump.file_layer = FILE_LAYER  # type: ignore[attr-defined]


def whiteboard_kwargs(*, format: str = FORMAT, suffix: str = SUFFIX, scratchpad: str = "docs",  # noqa: A002
                      history_keep: Any = None) -> dict[str, Any]:
    """`app.whiteboard(**whiteboard_kwargs(...))` に渡す組。"""
    kw: dict[str, Any] = {
        "format": format, "suffix": suffix, "scratchpad": scratchpad,
        "empty": empty, "apply": apply, "touches": touches, "sniff": sniff, "load": load, "dump": dump,
        "render_for_llm": render_for_llm, "describe": describe, "diff": diff, "restore": restore,
    }
    if history_keep is not None:
        kw["history_keep"] = history_keep
    return kw
