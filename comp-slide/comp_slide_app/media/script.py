"""台本（各スライドのスピーカーノート）の読み取り・正規化・ハッシュ・発話尺推定。"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..deck.fileio import read_shared
from ..deck.model import open_presentation

logger = logging.getLogger("comp_slide_app.media.script")

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_LATIN_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_PAUSE_STRONG_RE = re.compile(r"[。！？!?.\n]")
_PAUSE_WEAK_RE = re.compile(r"[、，,]")


def safe_doc_id(doc_id: str) -> str:
    """`doc_id` をディレクトリ名として安全な文字列へ正規化する。"""
    cleaned = _SAFE_ID_RE.sub("_", str(doc_id or "").strip()).strip("_")
    return cleaned or "default"


@dataclass(frozen=True)
class SlideNote:
    index: int  # 1 始まり
    slide_id: int
    notes: str  # 正規化済みノート本文（空なら音声なし）

    @property
    def has_script(self) -> bool:
        return bool(self.notes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "slide_id": self.slide_id,
            "notes": self.notes,
            "has_script": self.has_script,
        }


def normalize_notes(text: str) -> str:
    """読み上げる本文を正規化する。`\\x0b`（段落内改行）と CRLF を `\\n` にそろえ、前後空白を落とす。"""
    return (text or "").replace("\x0b", "\n").replace("\r\n", "\n").replace("\r", "\n").strip()


def read_notes_from_presentation(prs: Any) -> list[SlideNote]:
    """開いた Presentation の各スライドからノートを順番に読む（`notes_slide` は自動作成しない）。"""
    out: list[SlideNote] = []
    for i, slide in enumerate(prs.slides, start=1):
        text = ""
        if slide.has_notes_slide:
            tf = slide.notes_slide.notes_text_frame
            if tf is not None:
                text = tf.text
        out.append(SlideNote(index=i, slide_id=int(slide.slide_id), notes=normalize_notes(text)))
    return out


def read_notes_from_pptx(pptx_path: Path) -> list[SlideNote]:
    """PPTX ファイルから各スライドのノートを共有読み込みで取得する。"""
    data = read_shared(Path(pptx_path))
    prs = open_presentation(data)
    return read_notes_from_presentation(prs)


def notes_hash(text: str, voice: str, rate: int, pitch: int) -> str:
    """「本文＋声の設定」の安定ハッシュ（16 文字 hex）。キャッシュ一致・stale 判定に使う。"""
    payload = json.dumps(
        {
            "text": normalize_notes(text),
            "voice": str(voice),
            "rate": int(rate),
            "pitch": int(pitch),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def estimate_speech_seconds(text: str, rate: int = 0) -> float:
    """平文テキストと話速（rate: -50〜+100%）から推定発話秒数を算出する。"""
    cleaned = normalize_notes(text)
    if not cleaned:
        return 0.0

    latin_words = _LATIN_WORD_RE.findall(cleaned)
    non_latin = _LATIN_WORD_RE.sub("", cleaned)
    non_latin_chars = sum(1 for ch in non_latin if not ch.isspace() and ch not in "。！？!?.,、，")

    strong_pauses = len(_PAUSE_STRONG_RE.findall(cleaned))
    weak_pauses = len(_PAUSE_WEAK_RE.findall(cleaned))

    # 日本語は約 5.5 文字/秒、英語は約 2.5 語/秒、句読点・改行で短い間を加算
    base_sec = (non_latin_chars / 5.5) + (len(latin_words) / 2.5) + (strong_pauses * 0.25) + (weak_pauses * 0.12)
    speed_factor = max(0.5, min(2.0, 1.0 + (int(rate) / 100.0)))
    estimated = base_sec / speed_factor
    return round(max(0.5, estimated), 2)
