"""Windows に入っている OCR（Windows.Media.Ocr）。"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from .ocr_join import join_ocr_words
from .result import Unreadable

logger = logging.getLogger(__name__)


async def _recognize(image_path: Path) -> str:
    import winrt.windows.graphics.imaging as imaging
    import winrt.windows.media.ocr as ocr
    import winrt.windows.storage as storage

    engine = ocr.OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise Unreadable("Windows の OCR の言語パックが入っていません")
    file = await storage.StorageFile.get_file_from_path_async(str(image_path.resolve()))
    stream = await file.open_async(storage.FileAccessMode.READ)
    try:
        decoder = await imaging.BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await engine.recognize_async(bitmap)
        # result.text は語を空白でつないでいて、日本語が 1 文字ずつ刻まれる
        return join_ocr_words([[w.text or "" for w in line.words] for line in result.lines]).strip()
    finally:
        stream.close()


def run_ocr(image_path: Path) -> str:
    """画像の文字を返す。重いので作業スレッドから呼ぶ。読めなければ `Unreadable`。"""
    if os.name != "nt":
        raise Unreadable("この OS では Windows の OCR を使えません")
    try:
        text = asyncio.run(_recognize(image_path))
    except Unreadable:
        raise
    except Exception as exc:
        logger.warning("Windows OCR failed: %s", image_path, exc_info=True)
        raise Unreadable(f"Windows の OCR が失敗しました（{type(exc).__name__}: {exc}）") from exc
    if not text:
        raise Unreadable("Windows の OCR では文字が見つかりませんでした")
    return text
