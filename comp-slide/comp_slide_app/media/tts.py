"""音声合成（TTS）エンジン: Edge-TTS + テスト用モック WAV 合成、声の設定と音声キャッシュ台帳管理。"""
from __future__ import annotations

import json
import logging
import math
import os
import secrets
import struct
import wave
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .glossary import load_glossary
from .reading import build_reading
from .script import estimate_speech_seconds, notes_hash, read_notes_from_pptx, safe_doc_id

logger = logging.getLogger("comp_slide_app.media.tts")

DEFAULT_VOICE = "ja-JP-NanamiNeural"
RATE_RANGE = (-50, 100)
PITCH_RANGE = (-50, 50)
AUDIO_INDEX_VERSION = 1

RECOMMENDED_VOICES: list[dict[str, str]] = [
    {
        "ShortName": "ja-JP-NanamiNeural",
        "FriendlyName": "Japanese (Japan) - Nanami (Female)",
        "Locale": "ja-JP",
        "Gender": "Female",
    },
    {
        "ShortName": "ja-JP-KeitaNeural",
        "FriendlyName": "Japanese (Japan) - Keita (Male)",
        "Locale": "ja-JP",
        "Gender": "Male",
    },
    {
        "ShortName": "ja-JP-MayuNeural",
        "FriendlyName": "Japanese (Japan) - Mayu (Female)",
        "Locale": "ja-JP",
        "Gender": "Female",
    },
    {
        "ShortName": "ja-JP-DaichiNeural",
        "FriendlyName": "Japanese (Japan) - Daichi (Male)",
        "Locale": "ja-JP",
        "Gender": "Male",
    },
    {
        "ShortName": "en-US-AriaNeural",
        "FriendlyName": "English (US) - Aria (Female)",
        "Locale": "en-US",
        "Gender": "Female",
    },
    {
        "ShortName": "en-US-GuyNeural",
        "FriendlyName": "English (US) - Guy (Male)",
        "Locale": "en-US",
        "Gender": "Male",
    },
    {
        "ShortName": "en-US-JennyNeural",
        "FriendlyName": "English (US) - Jenny (Female)",
        "Locale": "en-US",
        "Gender": "Female",
    },
]


def tts_dir_for(data_dir: Path, doc_id: str) -> Path:
    return Path(data_dir) / "media" / safe_doc_id(doc_id) / "tts"


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# 声の設定（voice.json）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class VoiceSettings:
    voice: str = DEFAULT_VOICE
    rate: int = 0
    pitch: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_voice_settings(voice: Any, rate: Any, pitch: Any) -> VoiceSettings:
    """声の設定を検証する。不正は `ValueError`。"""
    if not isinstance(voice, str) or not voice.strip() or len(voice) > 80 or any(c.isspace() for c in voice):
        raise ValueError(f"voice が不正です: {voice!r}（例: {DEFAULT_VOICE}）")
    for name, val, (lo, hi), unit in (
        ("rate", rate, RATE_RANGE, "%"),
        ("pitch", pitch, PITCH_RANGE, "Hz"),
    ):
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError(f"{name} は整数で指定してください: {val!r}")
        if not lo <= val <= hi:
            raise ValueError(f"{name} は {lo}〜{hi}{unit} の範囲で指定してください: {val}")
    return VoiceSettings(voice=voice.strip(), rate=int(rate), pitch=int(pitch))


def load_voice_settings(media_dir: Path) -> VoiceSettings:
    """`media_dir / "voice.json"` から声の設定を読む。無い・壊れた値は既定値へ。"""
    p = Path(media_dir) / "voice.json"
    if not p.is_file():
        return VoiceSettings()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("voice.json is unreadable (%s); using defaults: %s", p, exc)
        return VoiceSettings()
    if not isinstance(raw, dict):
        return VoiceSettings()
    try:
        return validate_voice_settings(
            raw.get("voice", DEFAULT_VOICE),
            raw.get("rate", 0),
            raw.get("pitch", 0),
        )
    except ValueError as exc:
        logger.warning("voice.json has invalid settings (%s); using defaults: %s", p, exc)
        return VoiceSettings()


def save_voice_settings(media_dir: Path, settings: VoiceSettings) -> dict[str, Any]:
    """`media_dir / "voice.json"` に声の設定を保存する。"""
    validated = validate_voice_settings(settings.voice, settings.rate, settings.pitch)
    data = validated.to_dict()
    _atomic_write_json(Path(media_dir) / "voice.json", data)
    return data


# ---------------------------------------------------------------------------
# 音声キャッシュ台帳（audio.json）
# ---------------------------------------------------------------------------

def load_audio_index(media_dir: Path) -> dict[str, Any]:
    """`media_dir / "audio.json"` のスライド辞書（`{str(slide_id): {...}}`）を読む。"""
    p = Path(media_dir) / "audio.json"
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("audio.json is unreadable (%s); treated as empty: %s", p, exc)
        return {}
    if isinstance(raw, dict) and isinstance(raw.get("slides"), dict):
        return dict(raw["slides"])
    return {}


def save_audio_index(media_dir: Path, index: dict[str, Any]) -> None:
    """`media_dir / "audio.json"` を原子的に保存する。"""
    payload = {
        "version": AUDIO_INDEX_VERSION,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "slides": index,
    }
    _atomic_write_json(Path(media_dir) / "audio.json", payload)


def audio_file_for_entry(media_dir: Path, entry: dict[str, Any] | None) -> Path | None:
    """`audio.json` のエントリが指す実ファイル（`media_dir` 配下に限る）。無ければ None。"""
    if not isinstance(entry, dict):
        return None
    rel = entry.get("filename") or entry.get("file")
    if not isinstance(rel, str) or not rel:
        return None
    base = Path(media_dir).resolve()
    cand = Path(rel)
    if not cand.is_absolute():
        cand = (base / rel).resolve()
    else:
        cand = cand.resolve()
    if not cand.is_relative_to(base) or not cand.is_file():
        return None
    return cand


# ---------------------------------------------------------------------------
# 音声一覧
# ---------------------------------------------------------------------------

async def list_voices(locale: str = "ja") -> list[dict[str, Any]]:
    """利用可能な音声一覧を返す。オフライン・失敗時は `RECOMMENDED_VOICES` を返す。"""
    loc = (locale or "").strip().lower()

    def _filter(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not loc:
            return items
        matched = [
            v
            for v in items
            if str(v.get("Locale", "")).lower().startswith(loc)
            or str(v.get("ShortName", "")).lower().startswith(loc)
        ]
        return matched

    try:
        import edge_tts

        raw_voices = await edge_tts.list_voices()
        normalized: list[dict[str, Any]] = []
        for v in raw_voices or []:
            if not isinstance(v, dict) or not v.get("ShortName"):
                continue
            normalized.append(
                {
                    "ShortName": str(v.get("ShortName", "")),
                    "FriendlyName": str(v.get("FriendlyName") or v.get("ShortName", "")),
                    "Locale": str(v.get("Locale", "")),
                    "Gender": str(v.get("Gender", "")),
                }
            )
        filtered = _filter(normalized)
        if filtered:
            return filtered
    except Exception as exc:
        logger.debug("edge_tts.list_voices failed; falling back to recommended voices: %s", exc)

    fallback = _filter(RECOMMENDED_VOICES)
    return [dict(v) for v in (fallback or RECOMMENDED_VOICES)]


# ---------------------------------------------------------------------------
# バックエンド合成
# ---------------------------------------------------------------------------

def _resolve_backend(backend: str) -> str:
    env_val = os.environ.get("COMP_SLIDE_TTS_BACKEND", "").strip().lower()
    mode = (backend or "auto").strip().lower()
    if mode == "mock" or (mode == "auto" and env_val == "mock"):
        return "mock"
    if mode in ("auto", "edge"):
        return "edge"
    raise ValueError(f"未対応の TTS バックエンドです: {backend!r}（auto / edge / mock）")


def _write_mock_wav(out_path: Path, text: str, rate: int) -> float:
    """テスト用の軽量 16kHz モノラル PCM WAV を決定的に生成する（ネットワーク不要）。"""
    est = estimate_speech_seconds(text, rate=rate)
    duration = round(min(1.5, max(0.5, est)), 2)
    sample_rate = 16000
    n_frames = int(sample_rate * duration)
    freq = 220.0 + (sum(ord(c) for c in text) % 220)
    amplitude = 1200  # 控えめな静穏トーン

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with wave.open(str(tmp), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            frames = bytearray(n_frames * 2)
            two_pi_f = 2.0 * math.pi * freq / sample_rate
            for i in range(n_frames):
                # 端のクリックノイズを防ぐ簡易フェードイン/アウト
                env = 1.0
                if i < 400:
                    env = i / 400.0
                elif i > n_frames - 400:
                    env = max(0.0, (n_frames - i) / 400.0)
                sample = int(amplitude * env * math.sin(two_pi_f * i))
                struct.pack_into("<h", frames, i * 2, sample)
            wf.writeframes(bytes(frames))
        os.replace(tmp, out_path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return duration


async def _synthesize_edge_mp3(out_path: Path, text: str, settings: VoiceSettings) -> float:
    """`edge-tts` で MP3 を生成し、推定/実測尺（秒）を返す。"""
    import edge_tts

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.name}.{secrets.token_hex(4)}.tmp")
    rate_str = f"{settings.rate:+d}%"
    pitch_str = f"{settings.pitch:+d}Hz"
    try:
        comm = edge_tts.Communicate(text, voice=settings.voice, rate=rate_str, pitch=pitch_str)
        await comm.save(str(tmp))
        os.replace(tmp, out_path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass

    size = out_path.stat().st_size if out_path.is_file() else 0
    if size >= 1200:
        # Edge-TTS の既定 MP3 は 24kHz / 48kbps (= 6000 bytes/sec)
        return round(max(0.5, size / 6000.0), 2)
    return estimate_speech_seconds(text, rate=settings.rate)


# ---------------------------------------------------------------------------
# デッキ単位の音声合成
# ---------------------------------------------------------------------------

async def synthesize_deck(
    pptx_path: Path,
    data_dir: Path,
    doc_id: str,
    *,
    voice: str | None = None,
    rate: int | None = None,
    pitch: int | None = None,
    slide_numbers: list[int] | None = None,
    force: bool = False,
    backend: str = "auto",
) -> dict[str, Any]:
    """PPTX の各スライド台本から音声を合成（キャッシュ一致時は再利用）する。"""
    pptx_file = Path(pptx_path)
    data_root = Path(data_dir)
    media_dir = tts_dir_for(data_root, doc_id)
    media_dir.mkdir(parents=True, exist_ok=True)

    resolved_backend = _resolve_backend(backend)
    current_voice = load_voice_settings(media_dir)
    settings = validate_voice_settings(
        current_voice.voice if voice is None else voice,
        current_voice.rate if rate is None else rate,
        current_voice.pitch if pitch is None else pitch,
    )
    if (
        voice is not None
        or rate is not None
        or pitch is not None
        or not (media_dir / "voice.json").is_file()
    ):
        save_voice_settings(media_dir, settings)

    notes = read_notes_from_pptx(pptx_file)
    glossary_entries = load_glossary(data_root)
    audio_index = load_audio_index(media_dir)
    target_set = set(int(n) for n in slide_numbers) if slide_numbers is not None else None

    synthesized = 0
    cached = 0
    skipped = 0
    issues: list[dict[str, Any]] = []
    slides_out: list[dict[str, Any]] = []

    for note in notes:
        if target_set is not None and note.index not in target_set:
            continue

        if not note.has_script:
            skipped += 1
            slides_out.append(
                {
                    "no": note.index,
                    "slide_id": note.slide_id,
                    "has_script": False,
                    "cached": False,
                    "file": None,
                    "filename": None,
                    "duration_sec": 0.0,
                    "plain_text": "",
                    "glossary_hits": [],
                }
            )
            continue

        reading = build_reading(note.index, note.notes, glossary_entries)
        if not reading.ok:
            skipped += 1
            slide_issues = [e.to_dict() for e in reading.issues]
            issues.extend(slide_issues)
            slides_out.append(
                {
                    "no": note.index,
                    "slide_id": note.slide_id,
                    "has_script": True,
                    "cached": False,
                    "file": None,
                    "filename": None,
                    "duration_sec": 0.0,
                    "plain_text": "",
                    "glossary_hits": [],
                    "issues": slide_issues,
                }
            )
            continue

        h = notes_hash(reading.plain_text, settings.voice, settings.rate, settings.pitch)
        key = str(note.slide_id)
        existing = audio_index.get(key)
        existing_path = audio_file_for_entry(media_dir, existing)

        if not force and existing and existing.get("hash") == h and existing_path is not None:
            cached += 1
            slides_out.append(
                {
                    "no": note.index,
                    "slide_id": note.slide_id,
                    "has_script": True,
                    "cached": True,
                    "file": str(existing_path),
                    "filename": existing_path.name,
                    "duration_sec": float(existing.get("duration_sec") or 0.0),
                    "plain_text": reading.plain_text,
                    "glossary_hits": reading.glossary_hits,
                }
            )
            continue

        ext = "wav" if resolved_backend == "mock" else "mp3"
        filename = f"slide_{note.index:03d}_{h[:8]}.{ext}"
        out_path = media_dir / filename

        if resolved_backend == "mock":
            dur = _write_mock_wav(out_path, reading.plain_text, settings.rate)
        else:
            dur = await _synthesize_edge_mp3(out_path, reading.plain_text, settings)

        audio_index[key] = {
            "slide": note.index,
            "slide_id": note.slide_id,
            "hash": h,
            "filename": filename,
            "file": filename,
            "format": ext,
            "duration_sec": dur,
            "voice": settings.voice,
            "rate": settings.rate,
            "pitch": settings.pitch,
            "plain_text": reading.plain_text,
            "backend": resolved_backend,
            "synthesized_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        synthesized += 1
        slides_out.append(
            {
                "no": note.index,
                "slide_id": note.slide_id,
                "has_script": True,
                "cached": False,
                "file": str(out_path),
                "filename": filename,
                "duration_sec": dur,
                "plain_text": reading.plain_text,
                "glossary_hits": reading.glossary_hits,
            }
        )

    save_audio_index(media_dir, audio_index)
    return {
        "ok": True,
        "backend": resolved_backend,
        "voice": settings.to_dict(),
        "synthesized": synthesized,
        "cached": cached,
        "skipped": skipped,
        "issues": issues,
        "slides": slides_out,
    }
