"""読み取りの結果の形。"""

from __future__ import annotations

from dataclasses import dataclass, field

READ = "read"
ASK_AI = "ask_ai"
FAILED = "failed"


@dataclass(frozen=True)
class Reading:
    status: str
    text: str = ""
    #: 読んだ方法: markitdown・vision・windows・ndl
    method: str = ""
    #: 読めなかった理由。読めた時は、選んだ方法が使えず別の方法で読んだ理由（そのまま読めれば空）
    reason: str = ""
    #: ASK_AI の時に AI へ渡す、形式をそろえた画像
    png: bytes = field(default=b"", repr=False)


class Unreadable(Exception):
    """その方法では読めなかった。文は利用者に見せる理由になる。"""
