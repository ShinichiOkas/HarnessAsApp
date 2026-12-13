"""台本（ノート欄）の記法の字句・構造解析。**純関数**（I/O なし）。

| 記法 | 意味 |
|---|---|
| `**重要**` | 強調 |
| `[間1秒]` `[間0.5秒]` `[間500ms]` | 無音（0 より大きく 10 秒まで） |
| `[大きく]…[/]` `[小さく]…[/]` | 音量 ±6dB |
| `[ゆっくり]…[/]` `[速く]…[/]` | 話速 ∓15% |
| `[高く]…[/]` `[低く]…[/]` | 高さ ±15Hz |
| `[音量+3dB]…[/]` `[速さ-10%]…[/]` `[高さ+10Hz]…[/]` | 数値指定（符号が要る） |
| `{表記|よみ}` | ルビ（読みに置き換えて話す） |
| `\\[` `\\]` `\\*` `\\{` `\\}` `\\|` `\\\\`（と全角の `［］＊｛｝｜`） | 記号そのもの（それ以外の `\\` は文字のまま） |

- 入れ子は可。`[/]` は直近の開き記法を閉じる。
- 全角: `［間1秒］` `｛表記｜よみ｝` `＊＊強調＊＊` のように、既知の記法と一致するものだけ全角でも記法として受ける。
  中身が既知でない全角括弧（`［参考］`）は普通の文字。半角 `[...]` で未知の中身は誤り。
- 記法は段落（改行）をまたげない（またいだら誤り）。
- 誤りは黙って読まない・捨てない: `MarkupIssue`（スライド番号・行・桁・理由）をすべて返す。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

MAX_BREAK_MS = 10_000
MAX_BRACKET_LEN = 60
MAX_RUBY_LEN = 120

ESCAPABLE = "[]*{}|\\" + "［］＊｛｝｜"

PROSODY_LIMITS: dict[str, tuple[int | float, int | float]] = {
    "volume": (-20.0, 20.0),
    "rate": (-50, 100),
    "pitch": (-50, 50),
}
PROSODY_UNITS: dict[str, str] = {"volume": "dB", "rate": "%", "pitch": "Hz"}
PROSODY_NAMES: dict[str, str] = {"音量": "volume", "速さ": "rate", "高さ": "pitch"}

WORDS: dict[str, tuple[str, int | float]] = {
    "大きく": ("volume", 6.0),
    "小さく": ("volume", -6.0),
    "ゆっくり": ("rate", -15),
    "速く": ("rate", 15),
    "高く": ("pitch", 15),
    "低く": ("pitch", -15),
}

_BREAK_RE = re.compile(r"間\s*(\d+(?:\.\d+)?)\s*(秒|ms|s|ミリ秒)", re.IGNORECASE)
_NUM_RE = re.compile(r"(音量|速さ|高さ)\s*([+\-])?\s*(\d+(?:\.\d+)?)\s*(dB|%|Hz)", re.IGNORECASE)
_RUBY_SPLIT_RE = re.compile(r"[|｜]")

SYNTAX_SUMMARY = (
    "使える記法: **強調** ／ [間1秒] [間0.5秒] [間500ms] ／ [大きく]…[/] [小さく]…[/] [ゆっくり]…[/] [速く]…[/] "
    "[高く]…[/] [低く]…[/] ／ [音量+3dB]…[/] [速さ-10%]…[/] [高さ+10Hz]…[/] ／ {表記|よみ} ／ 記号そのものは \\[ \\* \\{"
)


@dataclass(frozen=True)
class MarkupIssue:
    """記法の誤り 1 件（スライド番号・位置・理由）。"""

    slide: int
    start: int
    end: int
    line: int
    column: int
    code: str
    message: str
    snippet: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "slide": self.slide,
            "line": self.line,
            "column": self.column,
            "start": self.start,
            "end": self.end,
            "code": self.code,
            "message": self.message,
            "snippet": self.snippet,
        }

    def describe(self) -> str:
        return f"スライド {self.slide} の {self.line} 行 {self.column} 桁目: {self.message}"


@dataclass
class Token:
    kind: str  # text | nl | ruby | break | open | close | emph
    start: int
    end: int
    text: str = ""
    base: str = ""
    ms: int = 0
    style: str = ""
    attrs: dict[str, int | float] = field(default_factory=dict)
    label: str = ""
    fullwidth: bool = False


@dataclass
class ParseResult:
    tokens: list[Token]
    issues: list[MarkupIssue]

    @property
    def ok(self) -> bool:
        return not self.issues


def _fold(s: str) -> str:
    """記法の中身を解析用にそろえる（全角英数字・記号・符号）。位置には使わない。"""
    return unicodedata.normalize("NFKC", s).replace("−", "-").strip()


class _Ctx:
    def __init__(self, source: str, slide: int) -> None:
        self.source = source
        self.slide = slide
        self.issues: list[MarkupIssue] = []

    def issue(self, start: int, end: int, code: str, message: str) -> None:
        src = self.source
        start = max(0, min(start, len(src)))
        end = max(start, min(end, len(src)))
        line = src.count("\n", 0, start) + 1
        column = start - (src.rfind("\n", 0, start) + 1) + 1
        snippet = src[start:end]
        if len(snippet) > 40:
            snippet = snippet[:40] + "…"
        self.issues.append(MarkupIssue(self.slide, start, end, line, column, code, message, snippet))


def _find_closer(text: str, i: int, openers: str, closers: str, limit: int) -> int:
    """`i` の開き記号に対応する閉じの位置。同じ行の中・`limit` 文字以内・途中に別の開きが無いときだけ。"""
    n = len(text)
    k = i + 1
    while k < n and k - i <= limit:
        c = text[k]
        if c in "\n\r" or c in openers:
            return -1
        if c in closers:
            return k
        k += 1
    return -1


def _classify_bracket(ctx: _Ctx, content: str, start: int, end: int):
    """括弧の中身を分類する。"""
    c = _fold(content)
    if c == "/":
        return ("close",)
    m = _BREAK_RE.fullmatch(c)
    if m:
        value, unit = Decimal(m.group(1)), m.group(2).lower()
        ms_dec = value * (1000 if unit in ("秒", "s") else 1)
        ms = int(ms_dec.quantize(Decimal(1), rounding=ROUND_HALF_UP))
        if ms < 1:
            ctx.issue(start, end, "break_zero", "間の長さは 0 より大きくしてください（例: [間1秒]）")
            return ("error",)
        if ms > MAX_BREAK_MS:
            ctx.issue(
                start,
                end,
                "break_too_long",
                f"間が長すぎます（最大 {MAX_BREAK_MS // 1000} 秒。丸めません）。例: [間1秒]",
            )
            return ("error",)
        return ("break", ms)
    if c in WORDS:
        kind, val = WORDS[c]
        return ("prosody", {kind: val}, f"[{c}]")
    m = _NUM_RE.fullmatch(c)
    if m:
        name, sign, num, unit = m.group(1), m.group(2), m.group(3), m.group(4)
        kind = PROSODY_NAMES[name]
        expect = PROSODY_UNITS[kind]
        label = f"[{c}]"
        if unit.lower() != expect.lower():
            ex = "+3" if kind == "volume" else ("-10" if kind == "rate" else "+10")
            ctx.issue(start, end, "bad_unit", f"{name}の単位は {expect} です（例: [{name}{ex}{expect}]）")
            return ("error",)
        if sign is None:
            ctx.issue(
                start,
                end,
                "missing_sign",
                f"{name}には符号（+ か -）が要ります（例: [{name}+3{expect}] [{name}-3{expect}]）",
            )
            return ("error",)
        if kind != "volume" and "." in num:
            ctx.issue(start, end, "not_integer", f"{name}は整数で指定してください（{num}{expect}）")
            return ("error",)
        value: int | float = float(num) if kind == "volume" else int(num)
        if sign == "-":
            value = -value
        lo, hi = PROSODY_LIMITS[kind]
        if not lo <= value <= hi:
            ctx.issue(
                start,
                end,
                "out_of_range",
                f"{name}は {lo:+g}〜{hi:+g}{expect} の範囲で指定してください（{value:+g}{expect}）",
            )
            return ("error",)
        return ("prosody", {kind: value}, label)
    return None


def tokenize(text: str, slide: int = 1) -> tuple[list[Token], _Ctx]:
    ctx = _Ctx(text, slide)
    toks: list[Token] = []
    buf: list[str] = []
    buf_start = 0
    n = len(text)

    def flush(upto: int) -> None:
        nonlocal buf
        if buf:
            toks.append(Token("text", buf_start, upto, text="".join(buf)))
            buf = []

    def put(ch: str, pos: int) -> None:
        nonlocal buf_start
        if not buf:
            buf_start = pos
        buf.append(ch)

    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in ESCAPABLE:
            put(text[i + 1], i)
            i += 2
            continue
        if ch in "\n\r":
            flush(i)
            toks.append(Token("nl", i, i + 1, text="\n"))
            i += 1
            continue
        if ch in "*＊" and i + 1 < n and text[i + 1] == ch:
            flush(i)
            toks.append(Token("emph", i, i + 2, label="**", fullwidth=(ch == "＊")))
            i += 2
            continue
        if ch in "[［":
            half = ch == "["
            k = _find_closer(text, i, "[［", "]］", MAX_BRACKET_LEN)
            if k < 0:
                if half:
                    ctx.issue(
                        i,
                        min(n, i + 1),
                        "unclosed_bracket",
                        "[ に対応する ] が同じ行に見つかりません。記号そのものなら \\[ と書きます",
                    )
                    i += 1
                    continue
                put(ch, i)
                i += 1
                continue
            content = text[i + 1 : k]
            got = _classify_bracket(ctx, content, i, k + 1)
            if got is None:
                if half:
                    c = _fold(content)
                    if c.startswith("間"):
                        ctx.issue(i, k + 1, "bad_break", "間の書式が違います。例: [間1秒] [間0.5秒] [間500ms]")
                    elif c.startswith(tuple(PROSODY_NAMES)):
                        ctx.issue(
                            i,
                            k + 1,
                            "bad_numeric",
                            "数値指定の書式が違います。例: [音量+3dB] [速さ-10%] [高さ+10Hz]",
                        )
                    else:
                        ctx.issue(i, k + 1, "unknown_tag", f"未対応の記法 [{content}] です。{SYNTAX_SUMMARY}")
                    i = k + 1
                    continue
                put(ch, i)
                i += 1
                continue
            flush(i)
            if got[0] == "close":
                toks.append(Token("close", i, k + 1, label="[/]"))
            elif got[0] == "break":
                toks.append(Token("break", i, k + 1, ms=got[1]))
            elif got[0] == "prosody":
                toks.append(Token("open", i, k + 1, style="prosody", attrs=got[1], label=got[2]))
            i = k + 1
            continue
        if ch in "{｛":
            half = ch == "{"
            k = _find_closer(text, i, "{｛", "}｝", MAX_RUBY_LEN)
            if k < 0:
                if half:
                    ctx.issue(
                        i,
                        min(n, i + 1),
                        "unclosed_ruby",
                        "{ に対応する } が同じ行に見つかりません。記号そのものなら \\{ と書きます",
                    )
                    i += 1
                    continue
                put(ch, i)
                i += 1
                continue
            parts = _RUBY_SPLIT_RE.split(text[i + 1 : k])
            if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
                if half:
                    ctx.issue(
                        i,
                        k + 1,
                        "bad_ruby",
                        "ルビの書式が違います。{表記|よみ}（表記とよみの両方が要ります）",
                    )
                    i = k + 1
                    continue
                put(ch, i)
                i += 1
                continue
            flush(i)
            toks.append(Token("ruby", i, k + 1, base=parts[0].strip(), text=parts[1].strip()))
            i = k + 1
            continue
        put(ch, i)
        i += 1
    flush(n)
    return toks, ctx


def _has_speech(toks: list[Token]) -> bool:
    for t in toks:
        if t.kind == "ruby" or (t.kind == "text" and t.text.strip()):
            return True
    return False


def parse_markup(text: str, slide: int = 1) -> ParseResult:
    """ノート本文を記法として解析する。誤りはすべて集める。"""
    toks, ctx = tokenize(text, slide)
    out: list[Token] = []
    stack: list[tuple[Token, int, dict[str, int | float]]] = []
    reported: set[int] = set()

    def totals() -> dict[str, int | float]:
        return dict(stack[-1][2]) if stack else {}

    def demote_or_report(items, code: str, message_fn) -> None:
        for tok, _, _ in items:
            if tok.style == "emphasis" and tok.fullwidth:
                tok.kind, tok.text = "text", "＊＊"
                continue
            if id(tok) not in reported:
                ctx.issue(tok.start, tok.end, code, message_fn(tok))

    for tok in toks:
        if tok.kind == "nl":
            if stack:
                demote_or_report(
                    stack,
                    "crosses_paragraph",
                    lambda t: f"{t.label} が段落（改行）をまたいでいます。同じ行の中で閉じてください",
                )
                stack.clear()
            out.append(tok)
            continue
        if tok.kind == "emph":
            if stack and stack[-1][0].style == "emphasis":
                open_tok, idx, _ = stack.pop()
                if not _has_speech(out[idx + 1 :]):
                    ctx.issue(open_tok.start, tok.end, "empty_markup", "強調の中に読む文字がありません")
                out.append(Token("close", tok.start, tok.end, style="emphasis", label="**"))
            elif any(s[0].style == "emphasis" for s in stack):
                inner = stack[-1][0]
                ctx.issue(
                    tok.start,
                    tok.end,
                    "cross_nesting",
                    f"{inner.label} が閉じる前に ** で強調を閉じようとしています（入れ子の順序が交差しています）",
                )
                for s in stack:
                    if s[0].style == "emphasis":
                        reported.add(id(s[0]))
            else:
                o = Token("open", tok.start, tok.end, style="emphasis", label="**", fullwidth=tok.fullwidth)
                stack.append((o, len(out), totals()))
                out.append(o)
            continue
        if tok.kind == "close":
            if not stack:
                ctx.issue(
                    tok.start,
                    tok.end,
                    "stray_close",
                    "[/] で閉じる相手がありません（直前に開いた記法がありません）",
                )
            elif stack[-1][0].style == "emphasis":
                ctx.issue(
                    tok.start,
                    tok.end,
                    "close_emphasis_with_tag",
                    "[/] は強調 ** を閉じられません。強調は ** で閉じてください",
                )
                reported.add(id(stack[-1][0]))
            else:
                open_tok, idx, _ = stack.pop()
                if not _has_speech(out[idx + 1 :]):
                    ctx.issue(open_tok.start, tok.end, "empty_markup", f"{open_tok.label} の中に読む文字がありません")
                out.append(Token("close", tok.start, tok.end, style="prosody", label="[/]"))
            continue
        if tok.kind == "open":
            sums = totals()
            (kind, val), = tok.attrs.items()
            new = sums.get(kind, 0) + val
            lo, hi = PROSODY_LIMITS[kind]
            if not lo <= new <= hi:
                ctx.issue(
                    tok.start,
                    tok.end,
                    "out_of_range",
                    f"入れ子の合計が範囲外です（{new:+g}{PROSODY_UNITS[kind]}。許される範囲 {lo:+g}〜{hi:+g}）",
                )
            sums[kind] = new
            stack.append((tok, len(out), sums))
            out.append(tok)
            continue
        out.append(tok)

    if stack:
        demote_or_report(
            stack,
            "unclosed",
            lambda t: f"{t.label} が閉じられていません"
            + ("（** で閉じます）" if t.style == "emphasis" else "（[/] で閉じます）"),
        )
    return ParseResult(out, ctx.issues)


parse = parse_markup
