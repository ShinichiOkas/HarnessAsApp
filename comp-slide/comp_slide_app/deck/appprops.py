"""保存時に `docProps/app.xml` のスライド数・スライド題名を実態に合わせる（B3 の残件・設計保証 B3-5 の 6）。

python-pptx は `docProps/app.xml` に触らないので、テンプレ由来のスライドを消したり `add_slide`／`delete_slide` した後でも
`<Slides>`・`<Notes>`・`<HiddenSlides>` と `HeadingPairs`／`TitlesOfParts` の「スライド タイトル」の区画が**古いまま**残る
（PowerPoint は次の自分の保存で直す）。壊れはしないが、他のツール（エクスプローラのプロパティ・検索インデクサ）が古い題名を見る。

- 書き換えるのは `app.xml` **だけ**。他のパーツはバイト単位で同じ（ラベルのパーツに触れない＝D-7）
- `HeadingPairs` の**最後**の組を「スライド タイトル」の区画とみなす（PowerPoint の並び: フォント → テーマ → … → スライド タイトル）。
  区画の合計が `TitlesOfParts` の長さと合わない・構造が想定外のときは**書き換えず**理由を返す（推測で壊さない）
- 題名のないスライドは `Slide N`（PowerPoint が次の保存で自分の言葉に直す）
- 失敗しても保存は止めない（呼び出し側が WARNING を残して元のバイト列を使う）
"""
from __future__ import annotations

import io
import logging
import zipfile

from lxml import etree

logger = logging.getLogger("comp_slide_app.deck.appprops")

APP_PART = "docProps/app.xml"
_EP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
_VT = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"


def _slide_title(slide) -> str:
    try:
        title = slide.shapes.title
        if title is not None and title.has_text_frame:
            text = " ".join(title.text_frame.text.replace("\x0b", " ").split())
            if text:
                return text
    except Exception:
        pass
    return ""


def _set_text(root, local: str, value: int) -> bool:
    el = root.find(f"{{{_EP}}}{local}")
    if el is None:
        return False
    el.text = str(value)
    return True


def rewrite_app_xml(xml: bytes, titles: list[str], notes_count: int, hidden_count: int) -> tuple[bytes | None, str]:
    """app.xml のバイト列を実態に合わせる。戻り値は (新しいバイト列 or None, 状態)。None は「書き換えない」（理由が状態）。"""
    try:
        root = etree.fromstring(xml)
    except etree.XMLSyntaxError as exc:
        return None, f"skipped: app.xml is not well-formed ({exc})"
    if etree.QName(root).namespace != _EP or etree.QName(root).localname != "Properties":
        return None, "skipped: unexpected root element"
    _set_text(root, "Slides", len(titles))
    _set_text(root, "Notes", notes_count)
    _set_text(root, "HiddenSlides", hidden_count)

    hp = root.find(f"{{{_EP}}}HeadingPairs")
    tp = root.find(f"{{{_EP}}}TitlesOfParts")
    if hp is None or tp is None:
        # 題名の区画が無い（python-pptx の素の土台など）。枚数だけ直して終わる
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), "updated (counts only; no TitlesOfParts)"
    hp_vec = hp.find(f"{{{_VT}}}vector")
    tp_vec = tp.find(f"{{{_VT}}}vector")
    if hp_vec is None or tp_vec is None:
        return None, "skipped: HeadingPairs/TitlesOfParts have no vt:vector"
    variants = list(hp_vec)
    if len(variants) < 2 or len(variants) % 2 != 0:
        return None, "skipped: HeadingPairs has an unexpected shape"
    counts_el = [variants[i + 1].find(f"{{{_VT}}}i4") for i in range(0, len(variants), 2)]
    if any(c is None or not (c.text or "").strip().lstrip("-").isdigit() for c in counts_el):
        return None, "skipped: HeadingPairs counts are not integers"
    counts = [int(c.text) for c in counts_el]
    parts = list(tp_vec)
    if sum(counts) != len(parts):
        return None, f"skipped: HeadingPairs counts ({sum(counts)}) do not match TitlesOfParts ({len(parts)})"
    old_slide_count = counts[-1]
    keep = parts[: len(parts) - old_slide_count]
    for el in parts[len(parts) - old_slide_count:]:
        tp_vec.remove(el)
    for t in titles:
        item = etree.SubElement(tp_vec, f"{{{_VT}}}lpstr")
        item.text = t
    counts_el[-1].text = str(len(titles))
    tp_vec.set("size", str(len(keep) + len(titles)))
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), "updated"


def sync_app_properties(pptx_bytes: bytes, prs) -> tuple[bytes, str]:
    """保存する pptx のバイト列の `docProps/app.xml` を、開いている `prs` の実態に合わせる。

    戻り値は (バイト列, 状態)。状態は "updated"／"unchanged"（app.xml が無い）／"skipped: 理由"。
    書き換えない場合は**入力のバイト列をそのまま**返す。
    """
    try:
        with zipfile.ZipFile(io.BytesIO(pptx_bytes)) as zin:
            if APP_PART not in zin.namelist():
                return pptx_bytes, "unchanged (no docProps/app.xml)"
            titles, notes_count, hidden = [], 0, 0
            for i, slide in enumerate(prs.slides, start=1):
                titles.append(_slide_title(slide) or f"Slide {i}")
                if slide.has_notes_slide:
                    notes_count += 1
                if slide._element.get("show") in ("0", "false"):
                    hidden += 1
            new_xml, state = rewrite_app_xml(zin.read(APP_PART), titles, notes_count, hidden)
            if new_xml is None:
                logger.warning("docProps/app.xml was left as is: %s", state)
                return pptx_bytes, state
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as zout:
                for info in zin.infolist():
                    data = new_xml if info.filename == APP_PART else zin.read(info.filename)
                    zout.writestr(info, data)
            return out.getvalue(), state
    except Exception as exc:   # 保存は止めない（app.xml が古いままでも PowerPoint は開ける）
        logger.warning("docProps/app.xml could not be synchronized; saving it as is: %s: %s", type(exc).__name__, exc)
        return pptx_bytes, f"skipped: {type(exc).__name__}: {exc}"
