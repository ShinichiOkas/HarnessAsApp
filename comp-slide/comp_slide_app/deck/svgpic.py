"""SVG 付きの画像を埋める（仕様 §20.4.8・探針 P1）。

PNG の代替画像を持つ `p:pic` を python-pptx で作り、`a:blip` に `a:extLst/a:ext uri="{96DAC541-…}"/asvg:svgBlip r:embed=<SVG の rId>` を足す。
SVG 本体は `/ppt/media/svgN.svg`（`image/svg+xml`）。PowerPoint は **描画を SVG から**行い（PNG 代替の色が違っても見た目は SVG どおり）、
COM では `Shape.Type = 28`（msoGraphic）になる。PNG 代替が効くのは SVG 非対応のビューアだけ。
"""
from __future__ import annotations

import hashlib
import io
import logging
from typing import Any

from lxml import etree
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.oxml.ns import qn

logger = logging.getLogger("comp_slide_app.deck.svgpic")

SVGBLIP_URI = "{96DAC541-7B7A-43D3-8B79-37D633B846F1}"
ASVG_NS = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"
SVG_CONTENT_TYPE = "image/svg+xml"


def dummy_png() -> bytes:
    """8×8 の透明 PNG（COM で PNG 代替を作れなかったときの代わり。探針 P2: PowerPoint の表示は SVG から行われ、代替は使われない）。"""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (8, 8), (0, 0, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


def _svg_part(slide, svg: bytes):
    """同じ中身の SVG part があれば使い回す（同じアイコンを何度置いてもパッケージが膨らまない）。"""
    package = slide.part.package
    digest = hashlib.sha1(svg).digest()
    for part in package.iter_parts():
        if str(part.partname).startswith("/ppt/media/svg") and str(part.partname).endswith(".svg"):
            try:
                if hashlib.sha1(part.blob).digest() == digest:
                    return part
            except Exception:  # 読めない part は飛ばして新しく作る
                continue
    partname = package.next_partname("/ppt/media/svg%d.svg")
    return Part(PackURI(str(partname)), SVG_CONTENT_TYPE, package, svg)


def embed_svg_picture(slide, svg: bytes, png: bytes, left: int, top: int, width: int, height: int, name: str) -> Any:
    """SVG（＋PNG 代替）の画像をスライドの最前面へ置く。置いた図形を返す。"""
    pic = slide.shapes.add_picture(io.BytesIO(png), left, top, width, height)
    part = _svg_part(slide, svg)
    rid = slide.part.relate_to(part, RT.IMAGE)
    blip = pic._element.find(".//" + qn("a:blip"))
    for old in blip.findall(qn("a:extLst")):
        blip.remove(old)
    ext_lst = etree.SubElement(blip, qn("a:extLst"))
    ext = etree.SubElement(ext_lst, qn("a:ext"))
    ext.set("uri", SVGBLIP_URI)
    svg_blip = etree.SubElement(ext, f"{{{ASVG_NS}}}svgBlip", nsmap={"asvg": ASVG_NS})
    svg_blip.set(qn("r:embed"), rid)
    pic.name = name
    return pic
