"""ファイルの種類と設定から読み取り方法を選び、だめなら次の方法に切り替える。

| 設定 ocr_engine | 画像の読み方 |
|---|---|
| `vision`（既定） | 接続中の AI に任せる。AI がいない・読めない時は Windows の OCR |
| `windows` | Windows の OCR |
| `ndl` | 外に置いた NDLOCR-Lite。使えない・読めない時は Windows の OCR |

画像でないファイルは markitdown で Markdown にする。重い処理は作業スレッドで行う。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from comp_sdk.files import write_atomic

from . import ndl_ocr, windows_ocr
from .result import ASK_AI, FAILED, READ, Reading, Unreadable

logger = logging.getLogger(__name__)

#: 後ろの 4 つは Windows の OCR が直接は読めず、PNG にそろえてから読む
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tiff", ".tif"})

OCR_ENGINES = ("vision", "windows", "ndl")
DEFAULT_OCR_ENGINE = "vision"

#: 画像を AI に渡す時の指示文
AI_PROMPT = """\
この画像内のテキストを、可能な限り正確に抽出（OCR）してください。
【指示】
- 読み取れるテキストをすべて書き出してください。
- 構造（ヘッダー、リスト、表など）をMarkdown形式で維持してください。
- 読み取りにくい部分は無理に推測せず、[unreadable] と記述してください。
- 画像の内容に関する説明や要約は一切不要です。テキストのみを返してください。
- 事実に基づいた正確な抽出を最優先してください。
"""

_markitdown: Any = None


def is_image(path: Path) -> bool:
    return path.suffix.lower() in _IMAGE_EXTENSIONS


@dataclass(frozen=True)
class OcrConfig:
    engine: str = DEFAULT_OCR_ENGINE
    ndlocr_dir: str = ""

    @classmethod
    def from_settings(cls, settings: Any) -> OcrConfig:
        """設定の `ocr_engine` と `ndlocr_dir` から作る。おかしな値は既定に倒し、記録に残す。"""
        data = settings if isinstance(settings, dict) else {}
        engine = str(data.get("ocr_engine") or DEFAULT_OCR_ENGINE).strip().lower()
        if engine not in OCR_ENGINES:
            logger.warning("Unknown ocr_engine %r; using %r", data.get("ocr_engine"), DEFAULT_OCR_ENGINE)
            engine = DEFAULT_OCR_ENGINE
        folder = data.get("ndlocr_dir") or ""
        if not isinstance(folder, str):
            logger.warning("Ignoring ndlocr_dir %r: not a string", folder)
            folder = ""
        return cls(engine, folder.strip())


async def read_file(source: Path, ocr: OcrConfig | None = None, *, ask_ai: bool) -> Reading:
    """ファイルの中身を文字にする。例外は出さず、読めなければ理由を返す。

    `ask_ai` は、画像を接続中の AI に任せてよいか。AI が待ち受けていない時と、AI が読めなかった後は偽にする。
    """
    try:
        if not is_image(source):
            return Reading(READ, await asyncio.to_thread(_convert_document, source), "markitdown")
        return await asyncio.to_thread(_read_image, source, ocr or OcrConfig(), ask_ai)
    except Unreadable as exc:
        logger.info("Could not read %s: %s", source, exc)
        return Reading(FAILED, reason=str(exc))


def from_ai(text: str) -> Reading:
    """AI が画像から読んだ文字を、ほかの方法で読んだ時と同じ形にする。"""
    if not text.strip():
        return Reading(FAILED, reason="AI から文字が返りませんでした")
    return _image_text(text, "vision")


def save_beside(original: Path, text: str) -> Path:
    """読んだ文字を、元のファイルの隣に `<元の名前>.md` で残す。"""
    target = original.with_name(original.name + ".md")
    write_atomic(target, text.encode("utf-8"))
    return target


def _image_text(text: str, method: str, reason: str = "") -> Reading:
    return Reading(READ, f"## OCR 抽出テキスト\n\n{text.strip()}\n", method, reason)


def _read_image(source: Path, ocr: OcrConfig, ask_ai: bool) -> Reading:
    with _as_png(source) as png:
        why = ""
        if ocr.engine == "vision":
            if ask_ai:
                return Reading(ASK_AI, method="vision", png=png.read_bytes())
            why = "AI に任せられませんでした"
        elif ocr.engine == "ndl":
            try:
                return _image_text(_run_ndl(png, ocr.ndlocr_dir), "ndl")
            except Unreadable as exc:
                why = str(exc)
        if why:
            logger.info("Falling back to Windows OCR for %s: %s", source, why)
        try:
            return _image_text(windows_ocr.run_ocr(png), "windows", why)
        except Unreadable as exc:
            raise Unreadable("。".join(filter(None, (why, str(exc))))) from exc


def _run_ndl(png: Path, ndlocr_dir: str) -> str:
    if not ndl_ocr.is_available(ndlocr_dir):
        raise Unreadable("NDLOCR-Lite が使えません（設定 ndlocr_dir の場所に ocr.py とモデルがありません）")
    return ndl_ocr.run_ocr(png, ndlocr_dir)


@contextlib.contextmanager
def _as_png(source: Path) -> Iterator[Path]:
    """透過の無い PNG にそろえた一時ファイル。名前は英数字だけにする。

    Windows の OCR は透過のある画像を、NDLOCR-Lite は日本語や空白の入った名前を読めないことがある。
    """
    with tempfile.NamedTemporaryFile(suffix=".png", prefix="comp_pad_ocr_", delete=False) as f:
        tmp = Path(f.name)
    try:
        try:
            from PIL import Image

            with Image.open(source) as im:
                im.convert("RGB").save(tmp, format="PNG")
        except Exception as exc:
            logger.warning("Could not open image %s", source, exc_info=True)
            raise Unreadable(f"画像を開けませんでした（{type(exc).__name__}）") from exc
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def _get_markitdown() -> Any:
    global _markitdown
    if _markitdown is None:
        from markitdown import MarkItDown  # 読み込みが重いので、最初に使う時まで待つ

        _markitdown = MarkItDown()
    return _markitdown


def _convert_document(source: Path) -> str:
    try:
        text = _get_markitdown().convert(str(source)).text_content
    except Exception as exc:
        logger.warning("Could not convert %s", source, exc_info=True)
        raise Unreadable(f"文字にできませんでした（{type(exc).__name__}）") from exc
    if not text or not text.strip():
        raise Unreadable("文字がありませんでした")
    return text
