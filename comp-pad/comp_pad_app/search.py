"""メモ箱を探す。GUI の「探す」と MCP の `comp_pad_entries` が同じ物を使う。"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .attachments import Attachments
from .board import INBOX, category_label, title
from .reading import is_image

KINDS = ("image", "file", "text")
QUERY_MAX = 200
LIMIT_DEFAULT = 50
LIMIT_MAX = 200
_SNIPPET_WIDTH = 40
_MATCHES_MAX = 5
_MONTH = re.compile(r"\d{4}-\d{2}")
#: AI に渡す盤の要約に載せる件数。全部は `comp_pad_entries` で読む
_LLM_UNSORTED = 50
_LLM_RECENT = 20
#: 未分類のメモ 1 件を要約に載せる字数。本文の長さに上限は無いので、長い物は focus で読む
_LLM_TEXT = 4_000


def split_terms(query: str) -> list[str]:
    """空白（全角も）で区切った語。すべてを含むメモだけが当たる。"""
    return query.split()


def kinds_of(entry: dict[str, Any]) -> list[str]:
    kinds = {"image" if is_image(Path(a["filename"])) else "file" for a in entry["attachments"]}
    return sorted(kinds, reverse=True) or ["text"]  # 画像が先


def _searched(entry: dict[str, Any], files: Attachments) -> Iterator[tuple[str, dict[str, str], str]]:
    """検索が見る文字を (どこ, 添付, 中身) で: 本文、添付の名前、添付から読み取った文字。"""
    if entry["text"]:
        yield "text", {}, entry["text"]
    for a in entry["attachments"]:
        yield "name", a, a["filename"]
        if text := files.text(a["path"]):
            yield "ocr" if is_image(Path(a["filename"])) else "file_text", a, text


def _match(entry: dict[str, Any], files: Attachments, terms: list[re.Pattern[str]], either: re.Pattern[str]) -> list[dict[str, str]] | None:
    """どの語もどこかに当たれば、当たった所の並び。1 つでも外れたら None。"""
    places = list(_searched(entry, files))
    if not all(any(t.search(text) for _, _, text in places) for t in terms):
        return None
    return [
        {"where": where, "path": a.get("path", ""), "filename": a.get("filename", ""), "snippet": _snippet(text, hit)}
        for where, a, text in places if (hit := either.search(text))
    ][:_MATCHES_MAX]


def _snippet(text: str, hit: re.Match[str]) -> str:
    """当たった所の前後を 1 行で。"""
    start, end = max(0, hit.start() - _SNIPPET_WIDTH), hit.end() + _SNIPPET_WIDTH
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")


def facets(entries: list[dict[str, Any]]) -> dict[str, Any]:
    categories = Counter(e["category"] for e in entries)
    months = Counter(e["at"][:7] for e in entries)
    return {
        "categories": [{"name": n, "count": c} for n, c in sorted(categories.items(), key=lambda x: (x[0] != INBOX, -x[1], x[0]))],
        "months": [{"month": m, "count": c} for m, c in sorted(months.items(), reverse=True)],
    }


def search(
    doc: dict[str, Any], files: Attachments, *, q: str = "", category: str = "", kind: str = "", month: str = "",
    limit: int = LIMIT_DEFAULT, offset: int = 0,
) -> dict[str, Any]:
    if len(q) > QUERY_MAX:
        return {"ok": False, "code": "bad_query", "message": f"q は {QUERY_MAX} 字までです。"}
    if kind and kind not in KINDS:
        return {"ok": False, "code": "bad_kind", "message": f"kind は {'・'.join(KINDS)} のどれかです。"}
    if month and not _MONTH.fullmatch(month):
        return {"ok": False, "code": "bad_month", "message": "month は YYYY-MM の形です。"}
    terms = split_terms(q)
    patterns = [re.compile(re.escape(t), re.IGNORECASE) for t in terms]
    either = re.compile("|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True)), re.IGNORECASE)  # 長い語を先に
    hits = [
        (e, matches) for e in reversed(doc["entries"])
        if (not category or e["category"] == category)
        and (not month or e["at"].startswith(month))
        and (not kind or kind in kinds_of(e))
        and (matches := _match(e, files, patterns, either) if terms else []) is not None
    ]
    start, size = max(0, offset), max(1, min(limit, LIMIT_MAX))
    page = hits[start:start + size]
    return {
        "ok": True,
        "total": len(hits),
        "offset": start,
        "has_more": start + len(page) < len(hits),
        "terms": terms,
        "entries": [{**e, "kinds": kinds_of(e), "attachments": [files.view(a) for a in e["attachments"]], "matches": m} for e, m in page],
        **facets(doc["entries"]),
    }


def _head(entry: dict[str, Any], files: Attachments) -> str:
    text = entry["text"]
    if len(text) > _LLM_TEXT:
        text = f"{text[:_LLM_TEXT]}…\n（全 {len(text)} 字。続きは comp_pad_read(focus='{entry['id']}') で読む）"
    return _with_attachments(text, entry, files)


def _with_attachments(text: str, entry: dict[str, Any], files: Attachments) -> str:
    lines = [text] if text else []
    for a in map(files.view, entry["attachments"]):
        lines.append(f"{a['label']}: {a['filename']}" + (f" — {a['summary']}" if a["summary"] else "") + ("" if a["exists"] else "（原本なし）"))
    return "\n".join(lines)


def render_for_llm(files: Attachments, doc: dict[str, Any], focus: str = "") -> str:
    """AI に渡す要約: 既にあるカテゴリ、未分類のメモ、最近のメモ。"""
    entries = doc["entries"]
    picked = next((e for e in entries if focus and e["id"] == focus), None)
    if picked is not None:
        return f"[{picked['id']}] {picked['at']} {category_label(picked['category'])}\n{_with_attachments(picked['text'], picked, files)}"
    unsorted = [e for e in entries if e["category"] == INBOX]
    names = [f"{c['name']}（{c['count']}）" for c in facets(entries)["categories"] if c["name"] != INBOX]
    lines = [f"メモ箱: {len(entries)} 件（未分類 {len(unsorted)} 件）", "既存カテゴリ: " + ("・".join(names) or "まだ無し")]
    if unsorted:
        lines.append("\n## 未分類（仕分け待ち・古い順）")
        lines += [f"- [{e['id']}] {e['at']}\n  " + _head(e, files).replace("\n", "\n  ") for e in unsorted[:_LLM_UNSORTED]]
        if len(unsorted) > _LLM_UNSORTED:
            lines.append(f"（ほか {len(unsorted) - _LLM_UNSORTED} 件。comp_pad_entries(category='{INBOX}') で読む）")
    recent = [e for e in reversed(entries) if e["category"] != INBOX][:_LLM_RECENT]
    if recent:
        lines.append("\n## 仕分け済みの最近のメモ（1 行だけ。全文と検索は comp_pad_entries）")
        lines += [f"- [{e['id']}] {e['at']} {e['category']}: {title(e)}" for e in recent]
    return "\n".join(lines)
