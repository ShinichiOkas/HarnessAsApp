"""スライド本文やノートに紛れた内部出典 ID を取り除く純粋テキスト処理ユーティリティ。"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger("comp_slide_app.deck.citations")

_SEP = r"\s*[、，,;；/／・]\s*"
_ID = r"(?:cw|att|file):[^\s\[\]()（）【】「」、，,;；／]+#\d+"
_ID_SPACED = r"(?:cw|att|file):[^\n#\[\]()（）【】「」、，,;；／]+?#\d+"
_LABEL = r"(?:出典|参照|引用|根拠|sources?)\s*[:：]?\s*"
_IDS = rf"(?:{_LABEL}{_ID_SPACED}(?:{_SEP}{_ID_SPACED})*|{_ID}(?:{_SEP}{_ID})*)"
_CITE_GROUP_RE = re.compile(rf"[\[（(【]\s*{_IDS}\s*[\]）)】]|{_IDS}", re.IGNORECASE)
_ANY_RE = re.compile(r"(?:cw|att|file):[^\n]*?#\d+")
_ONE_RE = re.compile(r"(?:cw|att|file):[^\n#]*?#\d+")
_LEFTOVER_RE = re.compile(
    r"^[\s:：、，,。.・\-–—]*(?:(?:出典|参照|引用|根拠|sources?)[\s:：、，,。.・\-–—]*)?$",
    re.IGNORECASE,
)


def strip_cite_ids(text: str) -> tuple[str, list[str]]:
    """`cw:…#n`・`att:…#n`・`file:…#n`（と「出典:」の札・それを囲む括弧）を取り除いた文と、取り除いた id。

    id しか無かった行（「出典: cw:notes/trap.md#3」）は行ごと消す。id が無ければ同じ文字列をそのまま返す。
    人が書いた「出典: 総務省統計」のような id でない出典は残す（id の形だけを対象にする）。
    """
    if not text or not _ANY_RE.search(text):
        return text, []
    removed: list[str] = []

    def cut(m: re.Match) -> str:
        removed.extend(_ONE_RE.findall(m.group(0)))
        return ""

    lines = []
    for line in text.split("\n"):
        before = len(removed)
        cleaned = _CITE_GROUP_RE.sub(cut, line) if _ANY_RE.search(line) else line
        if len(removed) == before:
            lines.append(line)
            continue
        if _LEFTOVER_RE.match(cleaned):
            continue
        lines.append(re.sub(r"[ \t]{2,}", " ", cleaned).strip())
    if not removed:
        return text, []
    return "\n".join(lines).strip("\n"), removed
