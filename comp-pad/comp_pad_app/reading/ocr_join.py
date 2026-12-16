"""OCR の語の連結。日本語が 1 文字ずつ空白で刻まれるのを防ぐ、ただ 1 つの判定点。

Windows の OCR は日本語を 1 文字 = 1 語で返す。空白でつなぐと「記 憶 の 設 定」になり、「記憶」で探しても
当たらない。そこで、空白は両側とも日本語でない時だけ入れる（`Padの設定`・`ファイル(F)` は詰まり、
`hello world` は残る）。英数字や記号どうしの空白は、本物の区切りと見分けられないので残す。

AI が返した Markdown には当てない。`## 見出し` や `- 項目` の目印まで詰まる。
"""

from __future__ import annotations


def is_cjk(ch: str) -> bool:
    """日本語（かな・漢字・全角の記号と英数字）か。"""
    o = ord(ch)
    return (
        0x3040 <= o <= 0x30FF  # ひらがな・カタカナ・長音
        or 0x4E00 <= o <= 0x9FFF  # 漢字
        or 0x3000 <= o <= 0x303F  # 。、「」など
        or 0xFF01 <= o <= 0xFF60  # 全角の英数字と記号
    )


def _needs_space(left: str, right: str) -> bool:
    return not (is_cjk(left) or is_cjk(right))


def join_ocr_words(lines: list[list[str]]) -> str:
    """行ごとの語の並びを 1 つの文字列にする。行は改行でつなぐ。"""
    out = []
    for words in lines:
        buf = ""
        for w in filter(None, words):
            if buf and _needs_space(buf[-1], w[0]):
                buf += " "
            buf += w
        out.append(buf)
    return "\n".join(out)


def join_saved_ocr_text(text: str) -> str:
    """空白で刻まれたまま保存された文字を、`join_ocr_words` と同じ判定で詰め直す。"""
    out: list[str] = []
    prev = ""
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == " " and prev:
            j = i
            while j < n and text[j] == " ":
                j += 1
            if j < n and not _needs_space(prev, text[j]):
                i = j
                continue
        out.append(ch)
        if ch != " ":
            prev = ch
        i += 1
    return "".join(out)
