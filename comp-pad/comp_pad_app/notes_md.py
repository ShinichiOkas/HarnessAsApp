"""月とカテゴリごとの Markdown（`notes/YYYY-MM/<カテゴリ>.md`）の形。ファイルには触らず、文字列だけを扱う。

    # 会議

    ## 2026-09-01 09:30:00 (JST)

    本文

    スクリーンショット: shot.png — 読み取った文字の 1 行目

    - [原本](../../attachments/2026-09-01/shot.png)
    - [テキスト変換](../../attachments/2026-09-01/shot.png.md)

    ---

時刻は日本時間で、秒まで。メモの終わりは「空行・`---`・改行」。前のアプリはここで機械的に切るので、本文の中の
同じ並びは `---` の後ろに空白を 1 つ足して書き、読む時に戻す（Markdown の区切り線としては同じ）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
LABELS = ("スクリーンショット", "添付")
_SEPARATOR = "\n\n---\n"
_STAMP = re.compile(r"^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \(JST\)[ \t]*(?:\n|\Z)", re.MULTILINE)
_HEADER = re.compile(rf"({'|'.join(LABELS)})[:：] (.+?)(?: — (.*))?")
#: 名前に括弧のある物も読めるように、行の終わりか次のリンクの手前の `)` までを場所とする。「元ファイル」は古い書き方
_LINK = re.compile(r"\[(原本|元ファイル|テキスト変換)\]\((?!\w{2,}://)(.+?)\)(?=\s*(?:$|[\[|/・、,]))")
_UNREAD = "内容未解析"
_RULE = re.compile(r"(\A|\n\n)---(?=\n|\Z)")
_MARKED_RULE = re.compile(r"(\A|\n\n)--- (?=\n|\Z)")
_FENCE = re.compile(r"(?:`{3,}|~{3,})\S*")


@dataclass(frozen=True)
class Link:
    """メモに書かれた添付。`original` と `converted` は書かれたままの場所。"""

    label: str
    original: str
    summary: str = ""
    converted: str = ""

    @property
    def name(self) -> str:
        return re.split(r"[\\/]", self.original)[-1]


@dataclass(frozen=True)
class Memo:
    at: datetime
    text: str
    links: tuple[Link, ...] = ()
    #: 本文の中の区切り線で切れていて、続きをつないだ
    joined: bool = False


@dataclass(frozen=True)
class Broken:
    """読めなかった塊。"""

    line: int
    head: str


def read(content: str) -> tuple[list[Memo], list[Broken]]:
    """1 つのカテゴリのファイルを読む。読めない塊は飛ばさずに知らせる。

    時刻の行が無い塊は、前のメモの本文に区切り線があって切れた続きなので、前のメモに戻す。
    """
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    memos: list[Memo] = []
    broken: list[Broken] = []
    at: datetime | None = None
    body, joined, start = "", False, 1

    def finish() -> None:
        if at is None:
            return
        text, links = read_body(_MARKED_RULE.sub(r"\1---", body.strip()))
        if text or links:
            memos.append(Memo(at, text, links, joined))
        else:
            broken.append(Broken(start, f"{at:%Y-%m-%d %H:%M:%S}（本文なし）"))

    line = 1
    for i, block in enumerate(content.split(_SEPARATOR)):
        stamp = _STAMP.search(block)
        before = block[:stamp.start()] if stamp else block
        if i == 0:
            before = re.sub(r"\A\s*# [^\n]*", "", before)  # 先頭のカテゴリ名
        if before.strip():
            if at is None:
                broken.append(Broken(line + _blank_lines(before), _head(before)))
            else:
                body += "\n\n---" if before.strip() == "---" else _SEPARATOR + before
                joined = True
        if stamp:
            finish()
            start = line + block.count("\n", 0, stamp.start())
            body, joined = block[stamp.end():], False
            try:
                at = datetime.strptime(stamp[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=JST)
            except ValueError:
                at = None
                broken.append(Broken(start, _head(block[stamp.start():])))
        line += block.count("\n") + _SEPARATOR.count("\n")
    finish()
    return memos, broken


def _blank_lines(text: str) -> int:
    return text[:len(text) - len(text.lstrip())].count("\n")


def _head(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= 60 else flat[:60] + "…"


def read_body(body: str) -> tuple[str, tuple[Link, ...]]:
    """メモの中身を、書いた本文と添付に分ける。リンクの続かない「添付: …」の行と、文の中のリンクは本文。"""
    text: list[str] = []
    links: list[Link] = []
    header: re.Match[str] | None = None
    held: list[str] = []  # リンクが続くか分かるまで、本文に入れずに持っておく行
    for line in body.split("\n"):
        found = {} if _LINK.sub("", line).strip(" \t-*[]|/・、,") else dict(_LINK.findall(line))  # 文の中のリンクは本文
        original = found.get("原本") or found.get("元ファイル")
        converted = found.get("テキスト変換", "")
        if original:
            label, summary = (header[1], header[3] or "") if header else (LABELS[1], "")
            links.append(Link(label, original.strip(), "" if _FENCE.fullmatch(summary.strip()) else summary.strip(), converted))
            header, held = None, []
        elif converted and links and not header:
            links[-1] = Link(links[-1].label, links[-1].original, links[-1].summary, converted.strip())
        elif links and not header and line.strip().startswith("-") and _UNREAD in line:
            pass
        elif again := _HEADER.fullmatch(line.strip()):
            text += held
            header, held = again, [line]
        elif header and not line.strip():
            held.append(line)
        else:
            text += [*held, line]
            header, held = None, []
    joined = "\n".join(text + held)
    if links:  # 添付を抜いた跡の空行
        joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip(), tuple(links)


def write(category: str, memos: Iterable[Memo]) -> str:
    """1 つのカテゴリのファイルの中身。メモは渡された順に並ぶ。"""
    return f"# {category}\n\n" + "".join(
        f"## {m.at.astimezone(JST):%Y-%m-%d %H:%M:%S} (JST)\n\n{_write_body(m)}{_SEPARATOR}" for m in memos)


def _write_body(memo: Memo) -> str:
    text = _RULE.sub(r"\1--- ", memo.text.replace("\r\n", "\n").strip())
    return "\n\n".join([text] * bool(text) + [_write_link(a) for a in memo.links])


def _write_link(a: Link) -> str:
    return "\n".join([
        f"{a.label}: {a.name}" + (f" — {a.summary}" if a.summary else ""),
        "",
        f"- [原本]({a.original})",
        f"- [テキスト変換]({a.converted})" if a.converted else f"- {_UNREAD} (markitdown 変換失敗)",
    ])
