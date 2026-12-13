"""ノート本文に対してマークアップ解析＋読み辞書適用を行い、読み（`Reading`）を組み立てる。**純関数**。

処理順:
1. `markup.parse_markup` で記法を解析する。誤りがあれば `issues` を返し読み上げない。
2. ノート内ルビ `{表記|よみ}` を読みに置き換える（読み辞書より優先）。
3. 残りの本文に `glossary.match_glossary` を適用する（ルビ区間には当てない）。
4. 実際に話す平文（`plain_text`）、構造化セグメント（`segments`）、辞書ヒット一覧（`glossary_hits`）を返す。
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import markup
from .glossary import GlossaryEntry, match_glossary
from .script import normalize_notes

_SPEAKABLE_RE = re.compile(r"\w")


@dataclass
class Reading:
    slide: int
    raw_notes: str
    plain_text: str = ""
    segments: list[dict[str, Any]] = field(default_factory=list)
    issues: list[markup.MarkupIssue] = field(default_factory=list)
    glossary_hits: list[dict[str, Any]] = field(default_factory=list)
    ruby_count: int = 0
    uses_markup: bool = False

    @property
    def ok(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "slide": self.slide,
            "ok": self.ok,
            "raw_notes": self.raw_notes,
            "plain_text": self.plain_text,
            "segments": self.segments,
            "issues": [e.to_dict() for e in self.issues],
            "glossary_hits": self.glossary_hits,
            "ruby_count": self.ruby_count,
            "uses_markup": self.uses_markup,
        }


def build_reading(
    slide_no: int,
    notes: str,
    glossary_entries: Iterable[GlossaryEntry | Mapping[str, Any]] = (),
) -> Reading:
    """ノート本文に対してマークアップ解析と読み辞書適用を行い `Reading` を返す。"""
    normalized = normalize_notes(notes)
    res = markup.parse_markup(normalized, slide=slide_no)
    reading = Reading(slide=slide_no, raw_notes=normalized)
    if res.issues:
        reading.issues = list(res.issues)
        return reading

    entries = list(glossary_entries or ())
    plain_parts: list[str] = []
    segments: list[dict[str, Any]] = []
    glossary_hits: list[dict[str, Any]] = []
    pos = 0

    # 現在のプロソディ状態 (rate, pitch, volume, emphasis)
    state_stack: list[dict[str, Any]] = []
    cur_state: dict[str, Any] = {"rate": 0, "pitch": 0, "volume": 0.0, "emphasis": False}

    def add_text(s: str) -> None:
        nonlocal pos
        if not s:
            return
        plain_parts.append(s)
        pos += len(s)
        if segments and segments[-1].get("kind") == "text" and segments[-1].get("prosody") == cur_state:
            segments[-1]["text"] += s
        else:
            segments.append({"kind": "text", "text": s, "prosody": dict(cur_state)})

    for tok in res.tokens:
        if tok.kind == "nl":
            add_text("\n")
        elif tok.kind == "text":
            last = 0
            for m in match_glossary(tok.text, entries):
                if m.start > last:
                    add_text(tok.text[last : m.start])
                original = tok.text[m.start : m.end]
                glossary_hits.append(
                    {
                        "term": m.term,
                        "reading": m.reading,
                        "original": original,
                        "start": pos,
                        "end": pos + len(m.reading),
                    }
                )
                add_text(m.reading)
                last = m.end
            if last < len(tok.text):
                add_text(tok.text[last:])
        elif tok.kind == "ruby":
            add_text(tok.text)
            reading.ruby_count += 1
        elif tok.kind == "break":
            reading.uses_markup = True
            segments.append({"kind": "break", "ms": tok.ms})
        elif tok.kind == "open":
            reading.uses_markup = True
            state_stack.append(dict(cur_state))
            if tok.style == "emphasis":
                cur_state["emphasis"] = True
            else:
                if "rate" in tok.attrs:
                    cur_state["rate"] = int(cur_state["rate"]) + int(tok.attrs["rate"])
                if "pitch" in tok.attrs:
                    cur_state["pitch"] = int(cur_state["pitch"]) + int(tok.attrs["pitch"])
                if "volume" in tok.attrs:
                    cur_state["volume"] = float(cur_state["volume"]) + float(tok.attrs["volume"])
        elif tok.kind == "close":
            if state_stack:
                cur_state = state_stack.pop()

    reading.plain_text = "".join(plain_parts)
    reading.segments = segments
    reading.glossary_hits = glossary_hits

    if reading.uses_markup and not _SPEAKABLE_RE.search(reading.plain_text):
        reading.issues = [
            markup.MarkupIssue(
                slide=slide_no,
                start=0,
                end=len(normalized),
                line=1,
                column=1,
                code="no_speech",
                message="読み上げる文字がありません（間だけの台本は音声にできません）",
                snippet=normalized[:40],
            )
        ]
        reading.plain_text = ""
        reading.segments = []
        return reading

    return reading
