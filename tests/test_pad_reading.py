"""comp-pad の読み取り部品: 文書と画像を文字にする、方法を選ぶ、だめなら切り替える、理由を返す。"""

from __future__ import annotations

import io
import logging
import sys
import tempfile
import threading
import types
from pathlib import Path

import pytest
from PIL import Image

from comp_pad_app import reading as R
from comp_pad_app.reading import ndl_ocr, ocr_join, reader, windows_ocr
from comp_pad_app.reading.result import Unreadable

VISION = R.OcrConfig("vision")
WINDOWS = R.OcrConfig("windows")
NDL = R.OcrConfig("ndl", "/somewhere/ndlocr")


def picture(path: Path, mode: str = "RGBA") -> Path:
    Image.new(mode, (8, 8), (255, 0, 0, 128) if mode == "RGBA" else 1).save(path)
    return path


def leftovers() -> set[Path]:
    return set(Path(tempfile.gettempdir()).glob("comp_pad_ocr_*"))


@pytest.fixture
def windows_reads(monkeypatch):
    """Windows の OCR を、決めた文字を返す（例外なら投げる）偽物にする。渡された画像の (パス, モード) を残す。"""
    seen: list[tuple[Path, str]] = []

    def set_reply(reply: str | Exception):
        def fake(path: Path) -> str:
            with Image.open(path) as im:
                seen.append((path, im.mode))
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(windows_ocr, "run_ocr", fake)
        return seen

    set_reply(AssertionError("Windows の OCR は呼ばれてはいけない"))
    return set_reply


# --- 文書 ---


class FakeMarkItDown:
    def __init__(self, text: str | None = None, error: Exception | None = None) -> None:
        self.text, self.error = text, error
        self.paths: list[str] = []
        self.threads: list[int] = []

    def convert(self, path: str):
        self.paths.append(path)
        self.threads.append(threading.get_ident())
        if self.error:
            raise self.error
        return types.SimpleNamespace(text_content=self.text)


async def test_document_is_converted_off_the_event_loop(tmp_path, monkeypatch):
    md = FakeMarkItDown("# Title\n\nbody")
    monkeypatch.setattr(reader, "_get_markitdown", lambda: md)
    r = await R.read_file(tmp_path / "doc.pdf", ask_ai=True)
    assert (r.status, r.text, r.method, r.reason) == (R.READ, "# Title\n\nbody", "markitdown", "")
    assert md.paths == [str(tmp_path / "doc.pdf")]
    assert md.threads != [threading.get_ident()]


async def test_document_failure_gives_a_reason_and_a_log(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(reader, "_get_markitdown", lambda: FakeMarkItDown(error=RuntimeError("conversion failed")))
    r = await R.read_file(tmp_path / "b.xyz", ask_ai=True)
    assert r.status == R.FAILED and r.text == "" and "RuntimeError" in r.reason
    assert "conversion failed" in caplog.text


@pytest.mark.parametrize("text", ["   \n\n  ", "", None])
async def test_blank_document_is_not_read(tmp_path, monkeypatch, text):
    monkeypatch.setattr(reader, "_get_markitdown", lambda: FakeMarkItDown(text))
    r = await R.read_file(tmp_path / "e.pdf", ask_ai=True)
    assert (r.status, r.reason) == (R.FAILED, "文字がありませんでした")


# --- 画像の形式そろえ ---


async def test_picture_is_normalized_for_ocr_and_cleaned_up(tmp_path, windows_reads):
    before = leftovers()
    seen = windows_reads("  extracted text \n")
    r = await R.read_file(picture(tmp_path / "日本語 スペース.png"), WINDOWS, ask_ai=True)
    assert (r.status, r.text, r.method, r.reason) == (R.READ, "## OCR 抽出テキスト\n\nextracted text\n", "windows", "")
    [(path, mode)] = seen
    assert path.name.isascii() and path.name.startswith("comp_pad_ocr_") and path.suffix == ".png"
    assert mode == "RGB"
    assert leftovers() <= before


@pytest.mark.parametrize("suffix", [".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tiff", ".TIF"])
async def test_every_picture_format_reaches_ocr_as_png(tmp_path, windows_reads, suffix):
    seen = windows_reads("t")
    src = picture(tmp_path / f"a{suffix}", mode="L")
    assert (await R.read_file(src, WINDOWS, ask_ai=True)).status == R.READ
    assert [(p.suffix, mode) for p, mode in seen] == [(".png", "RGB")]


async def test_broken_picture_gives_a_reason_and_leaves_nothing(tmp_path, windows_reads, caplog):
    src = tmp_path / "broken.png"
    src.write_bytes(b"not an image")
    before = leftovers()
    for config in (WINDOWS, VISION, NDL):
        r = await R.read_file(src, config, ask_ai=True)
        assert r.status == R.FAILED and "画像を開けませんでした" in r.reason
    assert "Could not open image" in caplog.text
    assert leftovers() <= before


def test_is_image():
    assert R.is_image(Path("a.PNG")) and R.is_image(Path("a.webp"))
    assert not R.is_image(Path("a.pdf")) and not R.is_image(Path("noext"))


# --- AI に任せる（既定） ---


async def test_picture_is_handed_to_the_ai_by_default(tmp_path, windows_reads):
    r = await R.read_file(picture(tmp_path / "a.png"), ask_ai=True)
    assert (r.status, r.method, r.text) == (R.ASK_AI, "vision", "")
    with Image.open(io.BytesIO(r.png)) as im:
        assert (im.format, im.mode, im.size) == ("PNG", "RGB", (8, 8))
    assert "OCR" in R.AI_PROMPT and "[unreadable]" in R.AI_PROMPT


async def test_without_the_ai_windows_reads_and_says_why(tmp_path, windows_reads):
    windows_reads("win text")
    r = await R.read_file(picture(tmp_path / "a.png"), VISION, ask_ai=False)
    assert (r.status, r.method) == (R.READ, "windows") and "win text" in r.text
    assert "AI" in r.reason


async def test_neither_ai_nor_windows_gives_both_reasons(tmp_path, windows_reads):
    windows_reads(Unreadable("言語パックが無い"))
    r = await R.read_file(picture(tmp_path / "a.png"), VISION, ask_ai=False)
    assert r.status == R.FAILED and "AI" in r.reason and "言語パックが無い" in r.reason


def test_ai_text_gets_the_same_shape_and_keeps_its_markdown():
    r = R.from_ai("  ## 見出し\n\n- 項目 A \n")
    assert (r.status, r.method, r.text) == (R.READ, "vision", "## OCR 抽出テキスト\n\n## 見出し\n\n- 項目 A\n")
    assert R.from_ai("  \n").status == R.FAILED


# --- NDLOCR-Lite と切り替え ---


async def test_ndl_is_used_with_the_configured_folder(tmp_path, monkeypatch, windows_reads):
    seen: list[str] = []
    monkeypatch.setattr(ndl_ocr, "is_available", lambda d: not seen.append(d))
    monkeypatch.setattr(ndl_ocr, "run_ocr", lambda p, d: seen.append(d) or "ndl text")
    r = await R.read_file(picture(tmp_path / "a.png"), NDL, ask_ai=True)
    assert (r.method, r.reason) == ("ndl", "") and "ndl text" in r.text
    assert seen == ["/somewhere/ndlocr"] * 2


async def test_missing_ndl_falls_back_to_windows_and_says_why(tmp_path, windows_reads, caplog):
    windows_reads("win text")
    with caplog.at_level(logging.INFO, logger=reader.logger.name):
        r = await R.read_file(picture(tmp_path / "a.png"), NDL, ask_ai=True)
    assert r.method == "windows" and "win text" in r.text
    assert "NDLOCR-Lite が使えません" in r.reason and "Falling back to Windows OCR" in caplog.text


async def test_ndl_that_finds_nothing_falls_back_to_windows(tmp_path, monkeypatch, windows_reads):
    windows_reads("win text")
    monkeypatch.setattr(ndl_ocr, "is_available", lambda d: True)
    monkeypatch.setattr(ndl_ocr, "get_engine", lambda d: types.SimpleNamespace(recognize_text=lambda p: "  "))
    r = await R.read_file(picture(tmp_path / "a.png"), NDL, ask_ai=True)
    assert r.method == "windows" and "文字が見つかりませんでした" in r.reason


def test_ndl_folder_is_found_from_src_or_its_parent(tmp_path):
    for nothing in (None, "", "   ", tmp_path / "missing"):
        assert ndl_ocr.get_ndlocr_src_dir(nothing) is None
        assert not ndl_ocr.is_available(nothing)
    src = tmp_path / "clone" / "src"
    src.mkdir(parents=True)
    (src / "ocr.py").write_text("", encoding="utf-8")
    assert ndl_ocr.get_ndlocr_src_dir(src) == src
    assert ndl_ocr.get_ndlocr_src_dir(str(tmp_path / "clone")) == src


def test_ndl_needs_a_model(tmp_path):
    (tmp_path / "ocr.py").write_text("", encoding="utf-8")
    assert not ndl_ocr.is_available(tmp_path)
    (tmp_path / "model").mkdir()
    assert not ndl_ocr.is_available(tmp_path)
    (tmp_path / "model" / "m.onnx").write_bytes(b"")
    assert ndl_ocr.is_available(tmp_path)


def test_ndl_load_failure_is_remembered_until_reset():
    ndl_ocr.reset_engine()
    try:
        for folder in (None, "/elsewhere"):  # 2 回目は試さず、同じ理由を返す
            with pytest.raises(Unreadable, match="ndlocr_dir"):
                ndl_ocr.run_ocr(Path("x.png"), folder)
        assert ndl_ocr.preload(None) is False
    finally:
        ndl_ocr.reset_engine()
    assert ndl_ocr._engine_problem == ""


def test_ndl_recognition_error_becomes_a_reason(monkeypatch, caplog):
    class Boom:
        def recognize_text(self, p):
            raise RuntimeError("onnx")

    monkeypatch.setattr(ndl_ocr, "get_engine", lambda d: Boom())
    with pytest.raises(Unreadable, match="RuntimeError: onnx"):
        ndl_ocr.run_ocr(Path("x.png"), "/d")
    assert "NDLOCR-Lite failed" in caplog.text


# --- Windows の OCR ---


def fake_winrt(monkeypatch, lines: list[list[str]], *, language_pack: bool = True) -> None:
    """winrt を、語の並び `lines` を返す偽物にする。`result.text` は本物と同じく空白で刻まれている。"""

    def returns(value):
        async def call(*_):
            return value

        return staticmethod(call)

    words = [types.SimpleNamespace(words=[types.SimpleNamespace(text=w) for w in line]) for line in lines]
    result = types.SimpleNamespace(lines=words, text="\n".join(" ".join(line) for line in lines))
    engine = types.SimpleNamespace(recognize_async=returns(result).__func__) if language_pack else None
    stream = types.SimpleNamespace(close=lambda: None)
    file = types.SimpleNamespace(open_async=returns(stream).__func__)
    decoder = types.SimpleNamespace(get_software_bitmap_async=returns(object()).__func__)
    leaves = {
        "winrt.windows.graphics.imaging": {"BitmapDecoder": types.SimpleNamespace(create_async=returns(decoder).__func__)},
        "winrt.windows.media.ocr": {
            "OcrEngine": types.SimpleNamespace(try_create_from_user_profile_languages=lambda: engine)},
        "winrt.windows.storage": {
            "StorageFile": types.SimpleNamespace(get_file_from_path_async=returns(file).__func__),
            "FileAccessMode": types.SimpleNamespace(READ=0)},
    }
    modules: dict[str, types.ModuleType] = {}
    for name in leaves:
        parts = name.split(".")
        for i in range(1, len(parts) + 1):
            full = ".".join(parts[:i])
            if full not in modules:
                modules[full] = types.ModuleType(full)
                if i > 1:
                    setattr(modules[".".join(parts[:i - 1])], parts[i - 1], modules[full])
    for name, attrs in leaves.items():
        vars(modules[name]).update(attrs)
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(windows_ocr, "os", types.SimpleNamespace(name="nt"))


def test_windows_ocr_joins_words_itself(monkeypatch):
    fake_winrt(monkeypatch, [["記", "憶", "の", "設", "定"], ["Pad", "の", "設", "定"]])
    assert windows_ocr.run_ocr(Path("shot.png")) == "記憶の設定\nPadの設定"


def test_windows_ocr_says_why_it_read_nothing(monkeypatch):
    fake_winrt(monkeypatch, [[" "]])
    with pytest.raises(Unreadable, match="見つかりませんでした"):
        windows_ocr.run_ocr(Path("shot.png"))
    fake_winrt(monkeypatch, [], language_pack=False)
    with pytest.raises(Unreadable, match="言語パック"):
        windows_ocr.run_ocr(Path("shot.png"))


def test_windows_ocr_is_not_tried_on_other_systems(monkeypatch, caplog):
    async def must_not_run(_):
        raise AssertionError("winrt に触れてはいけない")

    monkeypatch.setattr(windows_ocr, "os", types.SimpleNamespace(name="posix"))
    monkeypatch.setattr(windows_ocr, "_recognize", must_not_run)
    with pytest.raises(Unreadable, match="この OS"):
        windows_ocr.run_ocr(Path("x.png"))
    assert "Traceback" not in caplog.text


def test_windows_ocr_failure_becomes_a_reason_and_a_log(monkeypatch, caplog):
    async def boom(_):
        raise RuntimeError("winrt down")

    monkeypatch.setattr(windows_ocr, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(windows_ocr, "_recognize", boom)
    with pytest.raises(Unreadable, match="winrt down"):
        windows_ocr.run_ocr(Path("x.png"))
    assert "Windows OCR failed" in caplog.text


# --- 日本語の余分な空白 ---


def test_join_words():
    assert ocr_join.join_ocr_words([["記", "憶", "の", "設", "定"]]) == "記憶の設定"
    assert ocr_join.join_ocr_words([["hello", "world"]]) == "hello world"
    assert ocr_join.join_ocr_words([["Pad", "の", "設", "定"]]) == "Padの設定"
    assert ocr_join.join_ocr_words([["a", "", "b"], ["日", "本"]]) == "a b\n日本"


def test_join_saved_text_uses_the_same_rule():
    assert R.join_saved_ocr_text("記 憶 の 設 定 Pad の 設 定") == "記憶の設定Padの設定"
    assert R.join_saved_ocr_text("hello  world") == "hello  world"
    assert ocr_join.is_cjk("あ") and not ocr_join.is_cjk("a")


# --- 設定と保存 ---


def test_config_defaults_and_normalization():
    assert R.OcrConfig.from_settings({}) == R.OcrConfig.from_settings(None) == R.OcrConfig("vision", "")
    assert R.OcrConfig.from_settings({"ocr_engine": " NDL ", "ndlocr_dir": " /x/y "}) == R.OcrConfig("ndl", "/x/y")


def test_config_bad_values_fall_back_with_a_log(caplog):
    assert R.OcrConfig.from_settings({"ocr_engine": "bogus", "ndlocr_dir": 5}) == R.OcrConfig("vision", "")
    assert "bogus" in caplog.text and "ndlocr_dir" in caplog.text


def test_text_is_saved_beside_the_original(tmp_path):
    original = tmp_path / "shot.png"
    original.write_bytes(b"x")
    target = R.save_beside(original, "# 変換\n\nhello")
    assert target == tmp_path / "shot.png.md"
    assert target.read_text(encoding="utf-8") == "# 変換\n\nhello"
    assert original.read_bytes() == b"x"
