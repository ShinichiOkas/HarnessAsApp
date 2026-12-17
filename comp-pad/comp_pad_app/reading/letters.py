"""PDF から出た、形が同じで符号の違う字を、人が打つ字に戻す。

Edge や Chrome が作る PDF は、游ゴシックやメイリオの「手」「日」「長」を、部首を表す別の字（⼿・⽇・⻑）として
返す。見た目は同じでも別の字なので、「手引き」で探しても当たらない。`ﬃ` のような英字の合字も同じ。

全角の英数字や丸数字は、書いた人の選んだ形なので変えない。
"""

from __future__ import annotations

import unicodedata

#: 康熙部首と英字の合字は、Unicode の決めた対応で戻せる
_PLAIN = {c: unicodedata.normalize("NFKC", chr(c)) for c in (*range(0x2F00, 0x2FD6), *range(0xFB00, 0xFB07))}
#: 対応の決まりが無い字。Windows の日本語フォントで作った PDF に実際に出る物（「⼾」の決まりは旧字の「戶」）
_PLAIN |= {ord(a): b for a, b in zip("⼾⺐⺓⺟⺠⻁⻄⻑⻘⻝⻤⻨⻩⻫⻭⻯⻲", "戸尢幺母民虎西長青食鬼麦黄斉歯竜亀", strict=True)}


def plain_letters(text: str) -> str:
    return text.translate(_PLAIN)
