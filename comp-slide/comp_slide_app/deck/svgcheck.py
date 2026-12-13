"""LLM が書いた SVG の検証（仕様 §20.4.8 `add_svg`・§20.5 V-4）。Presentation を知らない純関数。

規則（どれか 1 つでも当たれば拒否。**当たった規則を 1 つずつ挙げる**）:

1. UTF-8 で 200,000 バイト以下
2. lxml で解析（`resolve_entities=False`・`no_network=True`・`load_dtd=False`）。**DOCTYPE があれば拒否**。解析エラーは行・桁つき
3. ルートが SVG 名前空間の `<svg>`
4. **`viewBox` 必須**（数 4 つ・幅と高さが正）
5. 禁止要素: `script`・`foreignObject`・`image`・**`filter` と全 `fe*`**・`animate`・`animateMotion`・`animateTransform`・`set`
   （探針 P2: `feDropShadow` を使った要素は PowerPoint で**要素ごと消える**。効くものと効かないものを LLM に区別させず一律に禁止）
6. 禁止属性: `on*`・`filter` 属性・style 内の `filter:`・`#` で始まらない `href`／`xlink:href`・`#` で始まらない `url(…)`・
   `<style>` 内の `@import`（外部の内容をデッキに引き込ませない）
7. 要素数 5,000 以下

⚠ AI 判断: 要素名は大小を区別せず照合する（`<Script>` も拒否＝保守側）。`xml-stylesheet` 処理命令は外部参照なので拒否する。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from lxml import etree

SVG_NS = "http://www.w3.org/2000/svg"
MAX_BYTES = 200_000
MAX_ELEMENTS = 5_000

FORBIDDEN_ELEMENTS = frozenset({
    "script", "foreignobject", "image", "filter", "animate", "animatemotion", "animatetransform", "set",
})

_DOCTYPE = re.compile(rb"<!\s*DOCTYPE", re.IGNORECASE)
_URL_REF = re.compile(r"""url\(\s*(["']?)\s*([^)"']*)""", re.IGNORECASE)
_FILTER_DECL = re.compile(r"(?<![\w\-])filter\s*:", re.IGNORECASE)
_IMPORT = re.compile(r"@import", re.IGNORECASE)
_NUMS = re.compile(r"[,\s]+")


class SvgError(ValueError):
    """SVG が規則に当たった。`reasons` に 1 つずつ（日本語 1 文）。`str()` は全部をつないだ文。"""

    def __init__(self, reasons: list[str]):
        self.reasons = reasons
        super().__init__("／".join(reasons))


@dataclass(frozen=True)
class SvgInfo:
    width: float            # viewBox の幅
    height: float           # viewBox の高さ
    elements: int           # 要素数

    @property
    def aspect(self) -> float:
        """幅 / 高さ（viewBox）。"""
        return self.width / self.height


def _local(tag) -> str | None:
    if not isinstance(tag, str):
        return None
    return etree.QName(tag).localname


def parse_viewbox(value: str | None) -> tuple[float, float, float, float] | None:
    """`viewBox` の文字列 → (min-x, min-y, width, height)。数 4 つ・有限・幅と高さが正でなければ None。"""
    if value is None:
        return None
    parts = [p for p in _NUMS.split(value.strip()) if p]
    if len(parts) != 4:
        return None
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if not all(math.isfinite(n) for n in nums) or nums[2] <= 0 or nums[3] <= 0:
        return None
    return nums[0], nums[1], nums[2], nums[3]


def _check_url_refs(text: str, where: str, reasons: list[str]) -> None:
    for m in _URL_REF.finditer(text):
        if not m.group(2).strip().startswith("#"):
            reasons.append(f"{where} に # で始まらない url(…)（外部参照）があります: {m.group(2).strip()[:60]!r}")
            return


def validate_svg(svg: str | bytes) -> SvgInfo:
    """検証して `SvgInfo`（viewBox の寸法・要素数）を返す。規則に当たれば `SvgError`（当たった規則すべて）。"""
    if isinstance(svg, str):
        data = svg.encode("utf-8")
    elif isinstance(svg, (bytes, bytearray)):
        data = bytes(svg)
    else:
        raise SvgError(["svg は SVG の文字列です"])
    if not data.strip():
        raise SvgError(["svg が空です"])
    if len(data) > MAX_BYTES:
        raise SvgError([f"SVG が大きすぎます（{len(data):,} バイト。上限 {MAX_BYTES:,} バイト。図を簡単にしてください）"])
    if _DOCTYPE.search(data):
        raise SvgError(["DOCTYPE は使えません（外部実体・実体展開の攻撃を避けるため。<svg> から書き始めてください）"])

    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        line, col = (exc.position if getattr(exc, "position", None) else (None, None))
        where = f"（{line} 行 {col} 桁）" if line else ""
        raise SvgError([f"SVG を XML として解析できません{where}: {exc.msg if hasattr(exc, 'msg') else exc}"]) from exc
    except ValueError as exc:
        raise SvgError([f"SVG を XML として解析できません: {exc}"]) from exc

    reasons: list[str] = []
    if root.tag != f"{{{SVG_NS}}}svg":
        reasons.append(f"ルート要素が SVG 名前空間の <svg> ではありません（{root.tag}。xmlns=\"{SVG_NS}\" を付けた <svg> から書いてください）")

    vb = parse_viewbox(root.get("viewBox"))
    if vb is None:
        reasons.append("viewBox が必須です（例 viewBox=\"0 0 800 450\"。数 4 つで幅と高さが正。無いと寸法と縦横比が決まらず、外側は切れます）")

    count = 0
    seen: set[str] = set()

    def note(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            reasons.append(msg)

    # ルートの前後の処理命令（`<?xml-stylesheet …?>` はここ。`root.iter()` はルートの外の兄弟を訪れない）
    outside = list(root.itersiblings(preceding=True)) + list(root.itersiblings())
    for el in outside + list(root.iter()):
        if isinstance(el, etree._ProcessingInstruction):
            if (el.target or "").lower() == "xml-stylesheet":
                note("xml-stylesheet（外部のスタイルシート参照）は使えません")
            continue
        if not isinstance(el.tag, str):
            continue
        count += 1
        name = _local(el.tag) or ""
        low = name.lower()
        if low in FORBIDDEN_ELEMENTS:
            note(f"禁止の要素 <{name}> があります（script・foreignObject・image・filter と fe*・animate・animateMotion・animateTransform・set は使えません）")
        elif low.startswith("fe"):
            note(f"禁止の要素 <{name}> があります（filter と fe* は PowerPoint で要素ごと消えるため一律に使えません。影が要るなら別の図形を重ねてください）")
        for key, value in el.attrib.items():
            attr = _local(key) or ""
            alow = attr.lower()
            if alow.startswith("on"):
                note(f"禁止の属性 {attr}（on* のイベント属性）があります")
            if alow == "filter":
                note("禁止の属性 filter があります（filter は使えません）")
            if alow == "href" and not value.strip().startswith("#"):
                note(f"# で始まらない {attr}（外部参照）があります: {value.strip()[:60]!r}")
            if alow == "style" and _FILTER_DECL.search(value):
                note("style の中に filter: があります（filter は使えません）")
            if "url(" in value.lower():
                tmp: list[str] = []
                _check_url_refs(value, f"属性 {attr}", tmp)
                for r in tmp:
                    note(r)
        if low == "style":
            css = el.text or ""
            if _IMPORT.search(css):
                note("<style> の中に @import があります（外部参照）")
            if _FILTER_DECL.search(css):
                note("<style> の中に filter: があります（filter は使えません）")
            tmp = []
            _check_url_refs(css, "<style>", tmp)
            for r in tmp:
                note(r)

    if count > MAX_ELEMENTS:
        reasons.append(f"要素が多すぎます（{count:,} 個。上限 {MAX_ELEMENTS:,} 個。図を簡単にしてください）")

    if reasons:
        raise SvgError(reasons)
    assert vb is not None
    return SvgInfo(width=vb[2], height=vb[3], elements=count)
