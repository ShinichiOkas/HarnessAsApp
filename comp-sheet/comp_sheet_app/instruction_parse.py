"""指示の「X列」を、読む列と書く列に分ける（LLM は使わない）。頁の web/instruction-parse.js と同じ規則。

決め方の順:
  1. 人が札を押して決めた列（prev_read / prev_write）はそのまま
  2. 書き先の形（書く側の節で、直後が「に／へ」「を埋め・記入」の列。「A列とB列」のように並んだ列はまとめて 1 つ）は書く列。
     書き先がある節・文では、直後が「の／を／から」「に入っている・書いてある・基づいて」「と同じ」などの列は材料＝読む列
     （「A列の桁数を B列に書く」の A は読む列）。書き先が無ければ次の 3 のまま
  3. 文の手掛かり: その列の言及がある節（「。」「、」で区切った単位・括弧の中は数えない）に
     書く動詞（記入・書く・書き込む・書き出す・入れる・出力・付ける・埋める）か読む語（参考・突合・読む・もとに・見て・から）があれば、
     その向き。複数の列が 1 つの動詞にかかる形（「CP列…CQ列…のそれぞれに〇を記入」）は同じ節の列が全部同じ側になる。
     手掛かりの無い節（「G列に分類、H列に理由を書く」の前半）は、同じ文の次の（無ければ前の）手掛かりのある節に倣う
  4. 手掛かりが無ければ、「対象の行がその列で全部空なら書く列・値があれば読む列」
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

# 手掛かりの語の表は頁と共有する web/instruction-cues.json（頁の instruction-parse.js の CUES は同じ内容の写しで、
# tests/test_instruction_parse.py が一致を検める。語を足すときは JSON と JS の CUES を揃える）
CUES_PATH = Path(__file__).resolve().parent.parent / "web" / "instruction-cues.json"
CUES: dict[str, list[str]] = json.loads(CUES_PATH.read_text(encoding="utf-8"))
WRITE_CUE = re.compile("|".join(re.escape(w) for w in CUES["write"]))
READ_CUE = re.compile("|".join(re.escape(w) for w in CUES["read"]))
COL_RE = re.compile(r"([A-Z]{1,3})列")
# 列の言及の直後の形（括弧を伏せた文で見る）。頁の instruction-parse.js にも同じ形がある
_JOIN = re.compile(r"\s*(?:と|や|・|及び|および|並びに|ならびに|/|／|&|＆)?\s*")  # 並んだ列のあいだ
_NI_SOURCE = (r"(?:基づ|もとづ|対し|対する|つい|関し|関する|応じ|よっ|より|よる|従っ|従い|沿っ|沿い|合わせ|あわせ|ある|あっ|含まれ"
              r"|書かれ|書いて[あい]|記入され|入力され|記載され|入っ)")  # 「に」でも書き先でない形
_FILL = r"(?:埋め|記入|更新|上書き|書き換え)"
DEST_AFTER = re.compile(r"\s*(?:の[^にへを、。]{0,8}(?:欄|セル))?(?:(?:に(?!" + _NI_SOURCE + r")|へ)|を" + _FILL + r")")
SOURCE_AFTER = re.compile(r"\s*(?:に" + _NI_SOURCE + r"|の(?!それぞれ|各)|を(?!" + _FILL + r")|から|で(?!き|す)|と(?:同じ|比べ|比較|照ら|一致))")
# 書き先が別の節にあるとき（「B列に、A列の桁数を書く」）は、形のはっきりした材料だけ
SOURCE_AFTER_FAR = re.compile(r"\s*(?:に" + _NI_SOURCE + r"|の(?!それぞれ|各)[^にへを、。]{0,20}を(?!" + _FILL + r")|から)")
_OPEN, _CLOSE = "（(「『[", "）)」』]"


def mentioned(text: str) -> list[str]:
    """指示に出てくる「G列」の列の文字（出てきた順・重複なし）。"""
    out: list[str] = []
    for m in COL_RE.finditer(text or ""):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def _mask(text: str) -> str:
    """括弧の中（見出しの注記など）を空白に替える（長さは変えない）。区切りと手掛かりを探すのはこちら。"""
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch in _OPEN:
            depth += 1
            out.append(" ")
        elif ch in _CLOSE and depth:
            depth -= 1
            out.append(" ")
        else:
            out.append(" " if depth else ch)
    return "".join(out)


def _cue_positions(masked: str, lo: int, hi: int) -> list[tuple[int, str]]:
    """[lo, hi) の中の手掛かり（位置・'w' か 'r'）を位置順に。"""
    seg = masked[lo:hi]
    found = [(lo + m.start(), "w") for m in WRITE_CUE.finditer(seg)] + [(lo + m.start(), "r") for m in READ_CUE.finditer(seg)]
    return sorted(found)


def _clauses(masked: str) -> list[list[tuple[int, int]]]:
    """文（。と改行で区切る）の並び。各文は節（、，, ；; で区切る）の (始め, 終わり) の並び。"""
    sentences: list[list[tuple[int, int]]] = []
    cur: list[tuple[int, int]] = []
    start = 0
    for i, ch in enumerate(masked):
        if ch in "、，,；;":
            cur.append((start, i))
            start = i + 1
        elif ch in "。！？!?\n":
            cur.append((start, i))
            start = i + 1
            sentences.append(cur)
            cur = []
    cur.append((start, len(masked)))
    sentences.append(cur)
    return sentences


def _groups(masked: str, mentions: list) -> list[list]:
    """隣り合って並んだ列の言及（「A列とB列」「G列（…）K列」）をまとめる。直後の助詞は並びの全部にかかる。"""
    groups: list[list] = []
    for m in mentions:
        if groups and _JOIN.fullmatch(masked[groups[-1][-1].end():m.start()]):
            groups[-1].append(m)
        else:
            groups.append([m])
    return groups


def cue_sides(text: str) -> dict[str, str]:
    """文の手掛かりで決まった列だけ {列: 'read' | 'write'}（決まらない列は含まない）。"""
    text = text or ""
    masked = _mask(text)
    sides: dict[str, str] = {}
    destinations: set[str] = set()
    for sentence in _clauses(masked):
        cues = [_cue_positions(masked, lo, hi) for lo, hi in sentence]
        infos = []
        for k, (lo, hi) in enumerate(sentence):
            own = cues[k]
            donor: list[tuple[int, str]] | None = None
            if not own:
                after = [c for c in cues[k + 1:] if c]
                before = [c for c in cues[:k] if c]
                donor = after[0] if after else (before[-1] if before else None)
            writing = any(c[1] == "w" for c in own) if own else bool(donor and donor[-1][1] == "w")
            groups = []
            for g in _groups(masked, list(COL_RE.finditer(text, lo, hi))):
                tail = masked[g[-1].end():hi]
                groups.append((g, tail, writing and bool(DEST_AFTER.match(tail))))
            infos.append((own, donor, writing, groups))
        sentence_has_dest = any(dest for info in infos for _g, _t, dest in info[3])
        for own, donor, writing, groups in infos:
            clause_has_dest = any(dest for _g, _t, dest in groups)
            source = SOURCE_AFTER if clause_has_dest else SOURCE_AFTER_FAR
            for g, tail, dest in groups:
                material = not dest and writing and sentence_has_dest and bool(source.match(tail))
                for m in g:
                    col = m.group(1)
                    if dest:
                        destinations.add(col)
                    if col in sides:
                        continue
                    if dest:
                        sides[col] = "write"
                    elif material:
                        sides[col] = "read"
                    elif own:
                        ahead = [c for c in own if c[0] >= m.end()]
                        sides[col] = "write" if (ahead[0] if ahead else own[-1])[1] == "w" else "read"
                    elif donor:
                        sides[col] = "write" if donor[-1][1] == "w" else "read"
    # 「A列の空白を除いて A列に書き戻す」のように、材料でもあり書き先でもある列は書く列
    for col in destinations:
        sides[col] = "write"
    return sides


def split_cols(text: str, headers: Mapping[str, Any] | None, rows_values: Sequence[Mapping[str, Any]],
               prev_read: Sequence[str] = (), prev_write: Sequence[str] = ()) -> tuple[list[str], list[str]]:
    """指示（text）に出てきた列を (読む列, 書く列) に分ける。rows_values は対象の行の {列: 値} の並び。"""
    sides = cue_sides(text)
    read: list[str] = []
    write: list[str] = []
    for c in mentioned(text):
        if c in prev_write:
            side = "write"
        elif c in prev_read:
            side = "read"
        elif c in sides:
            side = sides[c]
        else:
            side = "write" if all(not r.get(c) for r in rows_values) else "read"
        (write if side == "write" else read).append(c)
    return read, write
