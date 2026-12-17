"""comp-pad の読み取りを、代役を使わず本物の部品（markitdown・Windows の OCR・onnxruntime・fastembed）に通す。

意味検索のモデル（約 250 MB）はここでは使わない。モデルまで通す手順は comp-pad/docs/features.md の §13。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from comp_pad_app import reading as R
from comp_pad_app.attachments import Attachments
from comp_sdk import ToolRefused
from comp_sdk.embedding import LocalEmbedder

XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def word(path: Path) -> Path:
    """Word の最小の文書。lxml の版によっては、読む前の手直しで名前空間が落ちて読めなくなる形。"""
    def p(*runs: str) -> str:
        return "<w:p>" + "".join(f"<w:r>{'<w:rPr><w:b/></w:rPr>' * (i % 2)}<w:t>{t}</w:t></w:r>" for i, t in enumerate(runs)) + "</w:p>"

    table = "<w:tbl><w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in ("宿泊費", "12,000円")) + "</w:tr></w:tbl>"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", f'{XML}<Types xmlns="{PACKAGE}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("_rels/.rels", f'{XML}<Relationships xmlns="{PACKAGE}/relationships"><Relationship Id="rId1" Type="{OFFICE}/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml", f'{XML}<w:document xmlns:w="{WORD}"><w:body>{p("領収書は", "月末", "までに出す。")}{table}</w:body></w:document>')
    return path


def excel(path: Path) -> Path:
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "在庫"
    for row in (["品名", "数"], ["消しゴム", 12]):
        book.active.append(row)
    book.save(path)
    return path


def powerpoint(path: Path) -> Path:
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "提案の骨子"
    slide.notes_slide.notes_text_frame.text = "ここで実演する"
    deck.save(path)
    return path


def pdf(path: Path, text: str) -> Path:
    """1 行だけの PDF。文字の番号から文字への対応表は、`text` の字をそのまま返す（ブラウザーが作る物と同じ仕組み）。"""
    codes = "".join(f"{i:04X}" for i in range(1, len(text) + 1))
    pairs = "\n".join(f"<{i:04X}> <{c.encode('utf-16-be').hex()}>" for i, c in enumerate(text, 1))
    show = f"BT /F 20 Tf 60 700 Td <{codes}> Tj ET".encode()
    table = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def /CMapType 2 def\n"
             f"1 begincodespacerange <0000> <FFFF> endcodespacerange\n{len(text)} beginbfchar\n{pairs}\nendbfchar\n"
             "endcmap CMapName currentdict /CMap defineresource pop end end").encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(show), show),
        b"<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H /DescendantFonts [6 0 R] /ToUnicode 7 0 R >>",
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /X /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 1000 >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(table), table),
    ]
    out, places = b"%PDF-1.7\n", []
    for i, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    out += b"xref\n0 8\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % p for p in places)
    path.write_bytes(out + b"trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % out.index(b"xref\n0 8"))
    return path


async def read(path: Path) -> str:
    """読み取って隣に残し、箱が使う文字を返す。"""
    r = await R.read_file(path, ask_ai=False)
    assert (r.status, r.method) == (R.READ, "markitdown"), r.reason
    R.save_beside(path, r.text)
    return Attachments(lambda: path.parent).text(path.name)


async def test_office_files_are_read(tmp_path):
    assert "領収書は**月末**までに出す。" in (text := await read(word(tmp_path / "精算 規程.docx"))) and "| 宿泊費 | 12,000円 |" in text
    assert "## 在庫" in (text := await read(excel(tmp_path / "在庫.xlsx"))) and "| 消しゴム | 12 |" in text
    assert "# 提案の骨子" in (text := await read(powerpoint(tmp_path / "提案.pptx"))) and "ここで実演する" in text


async def test_a_pdf_from_a_browser_is_found_by_the_letters_people_type(tmp_path):
    """Edge と Chrome は、游ゴシックやメイリオの「手」「長」などを、形が同じで符号の違う部首の字にして PDF に書く。"""
    written = "⼿引き ⽇⽉ 課⻑ ⻄⼝ ⼾⺠⻘⻩⻝ oﬃce ①Ａ"
    assert (await read(pdf(tmp_path / "手引き.pdf", written))).split() == "手引き 日月 課長 西口 戸民青黄食 office ①Ａ".split()


ONE_PROCESS = r"""
import asyncio, json, sys
from pathlib import Path
from comp_pad_app import reading as R
sys.stdout.reconfigure(encoding="utf-8")
for name in sys.argv[1:]:
    if name == "onnxruntime":
        from onnxruntime.capi import _pybind_state
        print(json.dumps(["loaded", ""]))
    else:
        r = asyncio.run(R.read_file(Path(name), R.OcrConfig("windows"), ask_ai=False))
        print(json.dumps([r.text, r.reason]))
"""


@pytest.mark.parametrize("picture_first", [True, False])
def test_pictures_and_documents_are_read_in_one_process_in_either_order(tmp_path, picture_first):
    """winrt と onnxruntime（文書の種類の見分けと意味検索が使う）は、載せる順によって片方が壊れたことがある。"""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (900, 160), "white")
    if sys.platform == "win32":
        ImageDraw.Draw(image).text((40, 40), "記憶の設定を確認する", font=ImageFont.truetype("msgothic.ttc", 48), fill="black")
    image.save(shot := tmp_path / "画面.png")
    order = [str(shot), str(word(tmp_path / "a.docx")), "onnxruntime"]
    order = order if picture_first else order[::-1]
    done = subprocess.run([sys.executable, "-P", "-c", ONE_PROCESS, *order], capture_output=True, encoding="utf-8", timeout=120,
                          env={**os.environ, "COMP_APP_HOME": str(tmp_path)})
    assert done.returncode == 0, done.stderr
    said = dict(zip(order, map(json.loads, done.stdout.splitlines()), strict=True))
    assert "月末" in said[order[1]][0] and said["onnxruntime"][0] == "loaded"
    text, reason = said[str(shot)]
    if reads_japanese():
        assert "記憶の設定を確認する" in text  # 1 文字ずつ空白で刻まれていない
    else:
        assert text or reason


def reads_japanese() -> bool:
    """この PC の Windows の OCR が日本語を読むか。"""
    if sys.platform != "win32":
        return False
    code = ("from winrt.windows.media.ocr import OcrEngine as E; e = E.try_create_from_user_profile_languages(); "
            "print(e.recognizer_language.language_tag if e else '')")
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout.startswith("ja")


def test_the_installed_library_knows_the_model_and_does_not_fetch_it(tmp_path):
    from fastembed import TextEmbedding

    [known] = [m for m in TextEmbedding.list_supported_models() if m["model"] == LocalEmbedder.name]
    assert known["sources"]["hf"].lower() == "qdrant/paraphrase-multilingual-minilm-l12-v2-onnx-q"  # SDK が写すフォルダーの名前の元
    with pytest.raises(ToolRefused, match="モデルを開けませんでした"):
        LocalEmbedder(tmp_path / "models").embed(["確かめ"])
