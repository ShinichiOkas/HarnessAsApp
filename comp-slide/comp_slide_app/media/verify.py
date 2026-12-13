"""台本・音声キャッシュ・生成済み動画の検証レポートと状態要約。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .glossary import list_glossary, load_glossary_state
from .markup import SYNTAX_SUMMARY
from .reading import build_reading
from .script import estimate_speech_seconds, notes_hash, read_notes_from_pptx
from .tts import (
    audio_file_for_entry,
    load_audio_index,
    load_voice_settings,
    tts_dir_for,
)
from .video import load_video_meta, video_dir_for

logger = logging.getLogger("comp_slide_app.media.verify")

STATUS_EMPTY = "empty"
STATUS_FRESH = "fresh"
STATUS_STALE = "stale"
STATUS_MISSING = "missing"
STATUS_INVALID = "invalid"


def get_script_report(pptx_path: Path, data_dir: Path, doc_id: str) -> dict[str, Any]:
    """各スライドの台本・読み・マークアップ問題・辞書ヒット・推定尺の一覧を返す。"""
    pptx_file = Path(pptx_path)
    data_root = Path(data_dir)
    tts_dir = tts_dir_for(data_root, doc_id)
    settings = load_voice_settings(tts_dir)
    gstate = load_glossary_state(data_root)
    notes = read_notes_from_pptx(pptx_file)

    slides_out: list[dict[str, Any]] = []
    all_issues: list[dict[str, Any]] = []
    total_sec = 0.0

    for note in notes:
        if not note.has_script:
            slides_out.append(
                {
                    "no": note.index,
                    "slide_id": note.slide_id,
                    "has_script": False,
                    "raw_notes": "",
                    "plain_text": "",
                    "estimated_sec": 0.0,
                    "glossary_hits": [],
                    "issues": [],
                    "ok": True,
                }
            )
            continue

        reading = build_reading(note.index, note.notes, gstate.entries)
        slide_issues = [e.to_dict() for e in reading.issues]
        all_issues.extend(slide_issues)
        est_sec = estimate_speech_seconds(reading.plain_text, rate=settings.rate) if reading.ok else 0.0
        total_sec += est_sec
        slides_out.append(
            {
                "no": note.index,
                "slide_id": note.slide_id,
                "has_script": True,
                "raw_notes": reading.raw_notes,
                "plain_text": reading.plain_text,
                "estimated_sec": est_sec,
                "glossary_hits": reading.glossary_hits,
                "uses_markup": reading.uses_markup,
                "ruby_count": reading.ruby_count,
                "issues": slide_issues,
                "ok": reading.ok,
            }
        )

    return {
        "ok": True,
        "slide_count": len(notes),
        "scripted_count": sum(1 for s in slides_out if s["has_script"]),
        "estimated_total_sec": round(total_sec, 2),
        "voice": settings.to_dict(),
        "glossary_error": gstate.error,
        "issues": all_issues,
        "syntax_summary": SYNTAX_SUMMARY,
        "slides": slides_out,
    }


def verify_deck_media(pptx_path: Path, data_dir: Path, doc_id: str) -> dict[str, Any]:
    """台本・マークアップ・音声ファイルの存在と最新性・動画ファイルの存在とサイズを検証する。"""
    pptx_file = Path(pptx_path)
    data_root = Path(data_dir)
    tts_dir = tts_dir_for(data_root, doc_id)
    video_dir = video_dir_for(data_root, doc_id)

    settings = load_voice_settings(tts_dir)
    audio_index = load_audio_index(tts_dir)
    gstate = load_glossary_state(data_root)
    notes = read_notes_from_pptx(pptx_file)

    slides_out: list[dict[str, Any]] = []
    all_issues: list[dict[str, Any]] = []
    counts = {
        STATUS_EMPTY: 0,
        STATUS_FRESH: 0,
        STATUS_STALE: 0,
        STATUS_MISSING: 0,
        STATUS_INVALID: 0,
    }
    total_sec = 0.0

    for note in notes:
        entry = audio_index.get(str(note.slide_id))
        audio_path = audio_file_for_entry(tts_dir, entry)

        if not note.has_script:
            counts[STATUS_EMPTY] += 1
            slides_out.append(
                {
                    "no": note.index,
                    "slide_id": note.slide_id,
                    "has_script": False,
                    "status": STATUS_EMPTY,
                    "audio_exists": audio_path is not None,
                    "filename": audio_path.name if audio_path else None,
                    "duration_sec": 0.0,
                    "estimated_sec": 0.0,
                    "glossary_hits": [],
                    "issues": [],
                }
            )
            continue

        reading = build_reading(note.index, note.notes, gstate.entries)
        if not reading.ok:
            counts[STATUS_INVALID] += 1
            slide_issues = [e.to_dict() for e in reading.issues]
            all_issues.extend(slide_issues)
            slides_out.append(
                {
                    "no": note.index,
                    "slide_id": note.slide_id,
                    "has_script": True,
                    "status": STATUS_INVALID,
                    "audio_exists": audio_path is not None,
                    "filename": audio_path.name if audio_path else None,
                    "duration_sec": 0.0,
                    "estimated_sec": 0.0,
                    "glossary_hits": [],
                    "issues": slide_issues,
                }
            )
            continue

        expected_hash = notes_hash(reading.plain_text, settings.voice, settings.rate, settings.pitch)
        est_sec = estimate_speech_seconds(reading.plain_text, rate=settings.rate)

        if audio_path is None or entry is None:
            status = STATUS_MISSING
            dur_sec = 0.0
            total_sec += est_sec
        elif entry.get("hash") != expected_hash:
            status = STATUS_STALE
            dur_sec = float(entry.get("duration_sec") or 0.0)
            total_sec += dur_sec if dur_sec > 0 else est_sec
        else:
            status = STATUS_FRESH
            dur_sec = float(entry.get("duration_sec") or 0.0)
            total_sec += dur_sec if dur_sec > 0 else est_sec

        counts[status] += 1
        slides_out.append(
            {
                "no": note.index,
                "slide_id": note.slide_id,
                "has_script": True,
                "status": status,
                "hash": expected_hash,
                "audio_exists": audio_path is not None,
                "file": str(audio_path) if audio_path else None,
                "filename": audio_path.name if audio_path else None,
                "duration_sec": dur_sec,
                "estimated_sec": est_sec,
                "plain_text": reading.plain_text,
                "glossary_hits": reading.glossary_hits,
                "issues": [],
            }
        )

    video_meta = load_video_meta(video_dir)
    default_mp4 = video_dir / "deck.mp4"
    video_file: Path | None = None
    if video_meta and isinstance(video_meta.get("video_path"), str):
        cand = Path(video_meta["video_path"])
        if cand.is_file():
            video_file = cand
    if video_file is None and default_mp4.is_file():
        video_file = default_mp4

    video_info = {
        "exists": video_file is not None,
        "video_path": str(video_file) if video_file is not None else None,
        "filename": video_file.name if video_file is not None else None,
        "size": video_file.stat().st_size if video_file is not None else 0,
        "metadata": video_meta,
    }

    ready_for_video = (
        counts[STATUS_INVALID] == 0
        and counts[STATUS_STALE] == 0
        and counts[STATUS_MISSING] == 0
    )

    return {
        "ok": True,
        "ready_for_video": ready_for_video,
        "slide_count": len(notes),
        "scripted_count": len(notes) - counts[STATUS_EMPTY],
        "fresh_count": counts[STATUS_FRESH],
        "stale_count": counts[STATUS_STALE],
        "missing_count": counts[STATUS_MISSING],
        "invalid_count": counts[STATUS_INVALID],
        "empty_count": counts[STATUS_EMPTY],
        "estimated_total_sec": round(total_sec, 2),
        "voice": settings.to_dict(),
        "glossary_count": len(gstate.entries),
        "glossary_error": gstate.error,
        "issues": all_issues,
        "video": video_info,
        "slides": slides_out,
    }


def get_media_state(pptx_path: Path, data_dir: Path, doc_id: str) -> dict[str, Any]:
    """GUI・MCP 向けに検証レポート・読み辞書・記法サマリをまとめた状態辞書を返す。"""
    report = verify_deck_media(pptx_path, data_dir, doc_id)
    report["glossary"] = list_glossary(Path(data_dir))
    report["syntax_summary"] = SYNTAX_SUMMARY
    return report
