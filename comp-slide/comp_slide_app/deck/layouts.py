"""レイアウトの型の辞書（SLD-57 後半・sprint slide-layout-patterns-20261020・D-2〜D-5）。

辞書の本文は知識ファイル `knowledge/layout_patterns.md`（常識 `slide_craft.md` と同じく system に載せる。載せるのは `prompts`）。
ここは**葉モジュール**（ディスクの読みは import 時に 1 回だけ。LLM もデッキも触らない）で、次を持つ:

- 辞書の本文（`PATTERNS_TEXT`）と id の一覧（`IDS`。見出し `### \\`<id>\\`` から機械で取り出す）
- 型の値の正規化（`normalize_type`）: `{main, sub[]}`。文字列 1 つ・配列も受ける（`design.type` と絵コンテの `visual.layout` の両方）
- 点検（`check_designs`）: `layout_unknown`（辞書に無い id）・`layout_mismatch`（生成した枚の `design.type.main` が絵コンテの `layout.main` と違う）・
  `layout_shape_missing`（型に要る要素がスライドに無い。差し戻し 1。スライドの事実は `figurecheck.layout_facts` が読む）。
  どちらも**警告だけ**（拒否しない）。形は図の点検（`figurecheck._finding`）と同じ `{code, slide, slide_no, shape, shapes, message, …}`

辞書を読めないとき（無い・空・id が 0 個）は `IDS` が空になり、**辞書に無い id の点検をしない**（全部の型が「無い id」になる誤検出を出さない。ログ）。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

logger = logging.getLogger("comp_slide_app.deck.layouts")

KNOWLEDGE_DIR = Path(__file__).resolve().parent / "knowledge"
LAYOUT_PATTERNS_FILE = KNOWLEDGE_DIR / "layout_patterns.md"

CODE_UNKNOWN = "layout_unknown"
CODE_MISMATCH = "layout_mismatch"
CODE_SHAPE = "layout_shape_missing"
CODES = (CODE_UNKNOWN, CODE_MISMATCH, CODE_SHAPE)

# 型の札と中身（差し戻し 1）: 型 → (主のときだけか, 要る事実のどれか, 人に見せる要素の名前)。事実は `figurecheck.slide_layout_facts`
REQUIREMENTS: dict[str, tuple[bool, tuple[str, ...], str]] = {
    "feedback_loop": (True, ("return",), "戻り（最後から最初へ戻る矢印・curved のコネクタ・circular_arrow など）"),
    "metric_figure": (False, ("chart", "big_number"), "数値の図（グラフか、本文の 1.8 倍以上の大きな数字）"),
    "comparison_table": (True, ("table",), "表"),
    "formula": (True, ("plus",), "「＋」の記号（「＋」だけの図形）"),
}

MAX_ID = 60          # 1 つの id の長さ（明らかな取り違え・暴走を縮めるだけ。⚠ AI 判断）
MAX_SUB = 5          # 副の型の数の上限（辞書は 0〜2 つの目安。超えても拒否せず縮める。⚠ AI 判断）

_ID_HEADING = re.compile(r"^###\s+`([^`\s]+)`", re.MULTILINE)


def load_patterns(path: Path | None = None) -> str:
    """辞書の本文。読めなければ空文字（辞書無しで動く縮退。ログを残す）。"""
    path = LAYOUT_PATTERNS_FILE if path is None else path
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.error("レイアウトの型の辞書を読めません。辞書無しのプロンプトで続けます（型の id は点検しません）（%s）: %s", path, exc)
        return ""
    if not text:
        logger.error("レイアウトの型の辞書が空です。辞書無しのプロンプトで続けます（型の id は点検しません）（%s）", path)
    return text


def pattern_ids(text: str) -> tuple[str, ...]:
    """辞書の本文から id を見出しの順に取り出す（見出し `### \\`<id>\\``。後ろに注記があってもよい。バッククォートの無い見出しは id ではない）。"""
    out: list[str] = []
    for m in _ID_HEADING.finditer(text or ""):
        if m.group(1) not in out:
            out.append(m.group(1))
    return tuple(out)


PATTERNS_TEXT = load_patterns()
IDS: tuple[str, ...] = pattern_ids(PATTERNS_TEXT)
if PATTERNS_TEXT and not IDS:
    logger.error("レイアウトの型の辞書に id の見出し（### `<id>`）が 1 つもありません。型の id は点検しません（%s）", LAYOUT_PATTERNS_FILE)


def _id(v) -> str | None:
    if not isinstance(v, str):
        return None
    v = v.strip().strip("`").strip()
    return v[:MAX_ID] if v else None


def normalize_type(raw) -> dict | None:
    """型の値を `{"main": id, "sub": [id, …]}` にする。読めなければ None。

    - 文字列 1 つ → 主だけ（`{"main": s, "sub": []}`）
    - 配列 → 先頭が主・残りが副（文字列でない要素・空は捨てる）
    - 辞書 → `main` と `sub`（`sub` は文字列 1 つでも配列でもよい）。`main` が無く `sub` だけなら読めない（None）
    - 副は主と同じ id・重複を除き、`MAX_SUB` 個までに縮める
    """
    if isinstance(raw, str):
        main, subs = _id(raw), []
    elif isinstance(raw, (list, tuple)):
        items = [x for x in (_id(v) for v in raw) if x]
        main, subs = (items[0], items[1:]) if items else (None, [])
    elif isinstance(raw, dict):
        main = _id(raw.get("main"))
        sub = raw.get("sub")
        subs = [_id(sub)] if isinstance(sub, str) else [_id(v) for v in sub] if isinstance(sub, (list, tuple)) else []
    else:
        return None
    if not main:
        return None
    out: list[str] = []
    for s in subs:
        if s and s != main and s not in out:
            out.append(s)
    return {"main": main, "sub": out[:MAX_SUB]}


def unknown_ids(layout: dict | None, ids: tuple[str, ...] | None = None) -> list[str]:
    """`{main, sub}` のうち辞書に無い id（並びのまま）。辞書を読めていない（id が 0 個）なら点検しない＝空。"""
    ids = IDS if ids is None else ids
    if not layout or not ids:
        return []
    return [x for x in [layout.get("main"), *(layout.get("sub") or [])] if x and x not in ids]


def describe(layout: dict | None) -> str:
    """人に見せる・指示に書く形（「flow（副: metric_figure）」）。"""
    if not layout:
        return ""
    sub = layout.get("sub") or []
    return str(layout.get("main", "")) + (f"（副: {'・'.join(sub)}）" if sub else "")


# 札を外した注記の短い名前（「（数値の図がありません）」。差し戻し 2）
SHORT_NAMES = {"feedback_loop": "戻り", "metric_figure": "数値の図", "comparison_table": "表", "formula": "「＋」"}


def missing_subs(layout: dict | None, have: dict | None) -> list[str]:
    """副（sub）の型のうち、要る要素がスライドに無いもの（差し戻し 2: 機械の仕上げが札を外す）。主の型・事実の無い枚は対象外（空）。"""
    if not layout or have is None:
        return []
    out = []
    for x in layout.get("sub") or []:
        req = REQUIREMENTS.get(x)
        if req and not req[0] and x != layout.get("main") and not any(have.get(k) for k in req[1]) and x not in out:
            out.append(x)
    return out


def required(layout: dict | None) -> list[tuple[str, tuple[str, ...], str]]:
    """`{main, sub}` のうち中身の点検が要る型 [(id, 要る事実, 要素の名前)]（主だけの型は主のときだけ）。"""
    if not layout:
        return []
    out = []
    for i, x in enumerate([layout.get("main"), *(layout.get("sub") or [])]):
        req = REQUIREMENTS.get(x)
        if req and (i == 0 or not req[0]) and all(o[0] != x for o in out):
            out.append((x, req[1], req[2]))
    return out


def needs_facts(design: dict | None) -> bool:
    """この design は中身の点検（スライドの事実）が要るか。"""
    raw = design.get("type") if isinstance(design, dict) else None
    return bool(required(normalize_type(raw))) if raw is not None else False


def _finding(code: str, slide_id: int, slide_no: int | None, message: str, **extra) -> dict:
    return {"code": code, "slide": slide_id, "slide_no": slide_no, "shape": None, "shapes": [], "message": message, **extra}


def check_designs(designs: dict | None, planned: dict | None, slide_nos: dict, slide_ids=None,
                  ids: tuple[str, ...] | None = None, facts: dict | None = None) -> list[dict]:
    """`designs`（{slide_id: design}）の `type` と、絵コンテの計画（`planned`＝{slide_id: {main, sub}}）を点検する。

    `slide_nos` はデッキにあるスライドの {slide_id: 何枚目か}（無いスライドは点検しない）。`slide_ids` を渡すとそれだけ。
    - `layout_unknown`: `design.type` の主・副に辞書に無い id がある（辞書を読めていなければ出さない）
    - `layout_mismatch`: 絵コンテの `layout.main` があり、`design.type.main` がそれと違う（`design.type` が無い枚は出さない）
    - `layout_shape_missing`: 型に要る要素がスライドに無い（`facts`＝{slide_id: `figurecheck.slide_layout_facts`}。事実の無い枚は点検しない。
      feedback_loop（主）＝戻り／metric_figure（主か副）＝グラフか大きな数字／comparison_table（主）＝表／formula（主）＝「＋」）
    """
    ids = IDS if ids is None else ids
    want = None if slide_ids is None else {int(s) for s in slide_ids}
    out: list[dict] = []
    for sid, no in slide_nos.items():
        if want is not None and sid not in want:
            continue
        design = (designs or {}).get(sid) or {}
        raw = design.get("type") if isinstance(design, dict) else None
        if raw is None:
            continue
        got = normalize_type(raw)
        where = f"{no} 枚目" if no else "このスライド"
        if got is None:
            logger.info("design.type の形が読めないので型の点検をしません slide=%s: %r", sid, raw)
            continue
        bad = unknown_ids(got, ids)
        if bad:
            out.append(_finding(CODE_UNKNOWN, sid, no,
                                f"{where}の design.type に辞書に無い型があります: {'・'.join(bad)}（【レイアウトの型の辞書】の id で書いてください）",
                                layout=got, unknown=bad))
        plan = (planned or {}).get(sid)
        if plan and plan.get("main") and got["main"] != plan["main"]:
            out.append(_finding(CODE_MISMATCH, sid, no,
                                f"{where}は絵コンテでは {describe(plan)} の型の予定ですが、design.type の主は {got['main']} です",
                                layout=got, planned=plan))
        have = (facts or {}).get(sid)
        if have is not None:
            for x, need, what in required(got):
                if not any(have.get(k) for k in need):
                    out.append(_finding(CODE_SHAPE, sid, no,
                                        f"{where}: 型 {x} に必要な{what}が見当たりません。描き足すか、型の札を合うものに直してください",
                                        layout=got, missing=x))
    return out
