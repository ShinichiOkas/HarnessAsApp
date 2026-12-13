"""動画生成エンジン: PowerPoint COM `CreateVideo` による音声付き MP4 書き出し + テスト用モックバックエンド。"""
from __future__ import annotations

import json
import logging
import math
import os
import secrets
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..deck.fileio import read_shared
from .script import read_notes_from_pptx, safe_doc_id
from .tts import audio_file_for_entry, load_audio_index, tts_dir_for

logger = logging.getLogger("comp_slide_app.media.video")

AUDIO_MARGIN_SECONDS = 0.5
MSO_ANIM_EFFECT_MEDIA_PLAY = 83
MSO_ANIM_TRIGGER_ON_PAGE_CLICK = 1
MSO_ANIM_TRIGGER_WITH_PREVIOUS = 2
MSO_ANIM_TRIGGER_AFTER_PREVIOUS = 3
OFFSLIDE_MARGIN_PT = 100.0

TASK_NONE, TASK_IN_PROGRESS, TASK_QUEUED, TASK_DONE, TASK_FAILED = 0, 1, 2, 3, 4
POLL_INTERVAL_SEC = 1.0
MAX_CONSECUTIVE_STATUS_ERRORS = 10

# テスト用モック MP4 の最小ヘッダ（ftyp + free ボックス）
_MOCK_MP4_BYTES = (
    b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41"
    b"\x00\x00\x00\x08free"
)


def video_dir_for(data_dir: Path, doc_id: str) -> Path:
    return Path(data_dir) / "media" / safe_doc_id(doc_id) / "video"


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


def load_video_meta(video_dir: Path) -> dict[str, Any] | None:
    p = Path(video_dir) / "video.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError) as exc:
        logger.warning("video.json is unreadable (%s): %s", p, exc)
        return None


def _resolve_backend(backend: str) -> str:
    env_val = os.environ.get("COMP_SLIDE_VIDEO_BACKEND", "").strip().lower()
    mode = (backend or "auto").strip().lower()
    if mode == "mock" or (mode == "auto" and env_val == "mock"):
        return "mock"
    if mode in ("auto", "com"):
        if sys.platform != "win32":
            raise RuntimeError("PowerPoint COM 動画生成は Windows 環境でのみ利用できます（mock バックエンドは全 OS 可）")
        return "com"
    raise ValueError(f"未対応の動画バックエンドです: {backend!r}（auto / com / mock）")


def _retime_existing_effects(seq: Any, audio_effect: Any) -> None:
    """既存のアニメーション効果がある場合、音声再生を先頭に置きクリック起動効果を同時開始へ寄せる。"""
    audio_effect.MoveTo(1)
    total = int(seq.Count)
    for k in range(2, total + 1):
        eff = seq.Item(k)
        trigger = int(eff.Timing.TriggerType)
        if (k == 2 or trigger == MSO_ANIM_TRIGGER_ON_PAGE_CLICK) and trigger != MSO_ANIM_TRIGGER_WITH_PREVIOUS:
            eff.Timing.TriggerType = MSO_ANIM_TRIGGER_WITH_PREVIOUS


def _render_com_video(
    pptx_path: Path,
    video_dir: Path,
    out_mp4: Path,
    slide_plans: list[dict[str, Any]],
    *,
    default_slide_sec: float,
    height: int,
    fps: int,
    quality: int,
) -> None:
    import pythoncom
    import win32com.client

    work_pptx = video_dir / "video_work.pptx"
    work_pptx.write_bytes(read_shared(pptx_path))

    pythoncom.CoInitialize()
    app = None
    pres = None
    try:
        app = win32com.client.DispatchEx("PowerPoint.Application")
        # Open(FileName, ReadOnly=False, Untitled=False, WithWindow=False)
        pres = app.Presentations.Open(str(work_pptx), False, False, False)
        total_slides = int(pres.Slides.Count)
        if total_slides != len(slide_plans):
            raise RuntimeError(
                f"コピーのスライド数（{total_slides}）が読み取り結果（{len(slide_plans)}）と一致しません"
            )
        slide_w = float(pres.PageSetup.SlideWidth)

        for sp in slide_plans:
            slide = pres.Slides.Item(sp["no"])
            trans = slide.SlideShowTransition
            audio_path = sp.get("audio_path")
            if audio_path:
                shape = slide.Shapes.AddMediaObject2(str(audio_path), 0, -1)
                seq = slide.TimeLine.MainSequence
                existing = int(seq.Count)
                effect = seq.AddEffect(
                    shape,
                    MSO_ANIM_EFFECT_MEDIA_PLAY,
                    0,
                    MSO_ANIM_TRIGGER_AFTER_PREVIOUS,
                )
                if existing > 0:
                    _retime_existing_effects(seq, effect)

                dur: float | None = None
                try:
                    ms = float(shape.MediaFormat.Length)
                    if ms > 0:
                        dur = ms / 1000.0
                except Exception as exc:
                    logger.warning("slide %s: MediaFormat.Length unreadable: %s", sp["no"], exc)
                if dur is None:
                    dur = float(sp.get("duration_sec") or default_slide_sec)

                advance = float(math.ceil(dur + AUDIO_MARGIN_SECONDS))
                sp["duration_sec"] = round(dur, 2)
                sp["advance_sec"] = advance

                trans.EntryEffect = 0
                trans.Duration = 0
                trans.AdvanceOnTime = -1
                trans.AdvanceTime = advance
                # スピーカーアイコンをスライド枠外へ逃がして音だけ残す
                shape.Left = slide_w + OFFSLIDE_MARGIN_PT
            else:
                advance = float(default_slide_sec)
                sp["advance_sec"] = advance
                trans.AdvanceOnTime = -1
                trans.AdvanceTime = advance

        pres.Save()
        pres.CreateVideo(
            str(out_mp4),
            True,
            float(default_slide_sec),
            int(height),
            int(fps),
            int(quality),
        )

        consecutive_errors = 0
        while True:
            time.sleep(POLL_INTERVAL_SEC)
            try:
                status = int(pres.CreateVideoStatus)
                consecutive_errors = 0
            except Exception as exc:
                consecutive_errors += 1
                logger.warning("CreateVideoStatus poll failed (%d): %s", consecutive_errors, exc)
                if consecutive_errors >= MAX_CONSECUTIVE_STATUS_ERRORS:
                    raise RuntimeError(f"PowerPoint の動画生成状態を取得できません: {exc}") from exc
                continue

            if status == TASK_DONE:
                break
            if status == TASK_FAILED:
                raise RuntimeError("PowerPoint CreateVideo が失敗しました（CreateVideoStatus=4）")
    finally:
        if pres is not None:
            try:
                pres.Close()
            except Exception:
                pass
        if app is not None:
            try:
                app.Quit()
            except Exception:
                pass
        pythoncom.CoUninitialize()


def render_deck_video(
    pptx_path: Path,
    data_dir: Path,
    doc_id: str,
    *,
    output_path: Path | None = None,
    default_slide_sec: float = 5.0,
    height: int = 720,
    fps: int = 30,
    quality: int = 85,
    backend: str = "auto",
) -> dict[str, Any]:
    """PPTX と合成済み音声から動画（MP4）を生成する。"""
    pptx_file = Path(pptx_path)
    data_root = Path(data_dir)
    video_dir = video_dir_for(data_root, doc_id)
    tts_dir = tts_dir_for(data_root, doc_id)
    video_dir.mkdir(parents=True, exist_ok=True)

    resolved_backend = _resolve_backend(backend)
    notes = read_notes_from_pptx(pptx_file)
    audio_index = load_audio_index(tts_dir)

    slide_plans: list[dict[str, Any]] = []
    for note in notes:
        entry = audio_index.get(str(note.slide_id))
        audio_file = audio_file_for_entry(tts_dir, entry)
        if audio_file is not None and entry is not None:
            dur = float(entry.get("duration_sec") or 0.0)
            advance = float(math.ceil(max(0.5, dur) + AUDIO_MARGIN_SECONDS))
            slide_plans.append(
                {
                    "no": note.index,
                    "slide_id": note.slide_id,
                    "has_audio": True,
                    "audio_path": str(audio_file),
                    "duration_sec": round(dur, 2),
                    "advance_sec": advance,
                }
            )
        else:
            slide_plans.append(
                {
                    "no": note.index,
                    "slide_id": note.slide_id,
                    "has_audio": False,
                    "audio_path": None,
                    "duration_sec": 0.0,
                    "advance_sec": float(default_slide_sec),
                }
            )

    out_mp4 = video_dir / "deck.mp4"

    if resolved_backend == "mock":
        out_mp4.write_bytes(_MOCK_MP4_BYTES)
    else:
        _render_com_video(
            pptx_file,
            video_dir,
            out_mp4,
            slide_plans,
            default_slide_sec=default_slide_sec,
            height=height,
            fps=fps,
            quality=quality,
        )

    final_path = out_mp4
    if output_path is not None:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_mp4, dest)
        final_path = dest

    total_sec = round(sum(float(sp["advance_sec"]) for sp in slide_plans), 2)
    size = final_path.stat().st_size if final_path.is_file() else 0

    result = {
        "ok": True,
        "backend": resolved_backend,
        "video_path": str(final_path),
        "filename": final_path.name,
        "size": size,
        "slide_count": len(slide_plans),
        "estimated_duration_sec": total_sec,
        "height": int(height),
        "fps": int(fps),
        "quality": int(quality),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "slides": slide_plans,
    }
    _atomic_write_json(video_dir / "video.json", result)
    return result
