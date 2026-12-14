"""comp-slide の盤（ホワイトボード）データモデル・ストーリーボード操作・PPTX 同期ヘルパー。

- 盤の文書にはタイトル・目的・対象読者・スタイル・ストーリーボード配列・デッキ要約（`deck_summary`）を保持する。
- 実体の `.pptx` は `data_dir/decks/<doc_id>/deck.pptx`、
  レンダリング済み PNG プレビューは `data_dir/previews/<doc_id>/slide_NNN.png` に配置する。
- 盤のフック（`empty`, `apply`, `touches`, `sniff`, `describe`, `diff`, `restore`, `render_for_llm`）は
  すべて純関数（入力 `doc` を書き換えない）として実装する。
"""

from __future__ import annotations

import copy
import re
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from comp_sdk import REPLACE_ACTION, WILDCARD_KEY, Doc, Op, OpFailure

FORMAT_NAME = "comp-slide/1"
SUFFIX = ".json"
SCRATCHPAD = "decks"

ROLES: tuple[str, ...] = ("cover", "section", "summary", "body", "wrapup", "next")
ROLE_LABELS: dict[str, str] = {
    "cover": "表紙",
    "section": "章扉",
    "summary": "要約",
    "body": "本論",
    "wrapup": "まとめ",
    "next": "次のアクション",
}
CARD_STATES: tuple[str, ...] = ("draft", "generated", "edited")

TOP_KEYS: frozenset[str] = frozenset({"title", "goal", "audience", "style", "storyboard", "deck_summary"})
KEY_LABELS: dict[str, str] = {
    "title": "タイトル",
    "goal": "目的",
    "audience": "対象読者",
    "style": "スタイル",
    "storyboard": "ストーリーボード",
    "deck_summary": "デッキ要約",
}

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")

THEMES: dict[str, dict[str, str]] = {
    "clean": {
        "bg": "#F8FAFC",
        "surface": "#FFFFFF",
        "primary": "#1E3A5F",
        "accent": "#2563EB",
        "accent_soft": "#DBEAFE",
        "ink": "#0F172A",
        "muted": "#475569",
        "border": "#CBD5E1",
        "on_primary": "#FFFFFF",
    },
    "navy": {
        "bg": "#F1F5F9",
        "surface": "#FFFFFF",
        "primary": "#0F2942",
        "accent": "#0284C7",
        "accent_soft": "#E0F2FE",
        "ink": "#0F172A",
        "muted": "#475569",
        "border": "#CBD5E1",
        "on_primary": "#FFFFFF",
    },
    "forest": {
        "bg": "#F4F8F5",
        "surface": "#FFFFFF",
        "primary": "#14532D",
        "accent": "#15803D",
        "accent_soft": "#DCFCE7",
        "ink": "#14261C",
        "muted": "#4B6354",
        "border": "#BBF7D0",
        "on_primary": "#FFFFFF",
    },
    "warm": {
        "bg": "#FFFBF5",
        "surface": "#FFFFFF",
        "primary": "#7C2D12",
        "accent": "#D97706",
        "accent_soft": "#FEF3C7",
        "ink": "#291A12",
        "muted": "#6B4E3D",
        "border": "#FDE68A",
        "on_primary": "#FFFFFF",
    },
    "dark": {
        "bg": "#0F172A",
        "surface": "#1E293B",
        "primary": "#1E293B",
        "accent": "#38BDF8",
        "accent_soft": "#1E3A5F",
        "ink": "#F1F5F9",
        "muted": "#94A3B8",
        "border": "#334155",
        "on_primary": "#F8FAFC",
    },
}


# ---------------------------------------------------------------------------
# パス管理
# ---------------------------------------------------------------------------

def _safe_doc_id(doc_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", str(doc_id or "").strip()).strip("_")
    return cleaned or "default"


def decks_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "decks"


def previews_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "previews"


def pptx_path_for(data_dir: Path, doc_id: str) -> Path:
    return decks_dir(data_dir) / _safe_doc_id(doc_id) / "deck.pptx"


def preview_dir_for(data_dir: Path, doc_id: str) -> Path:
    return previews_dir(data_dir) / _safe_doc_id(doc_id)


# ---------------------------------------------------------------------------
# ドキュメント生成・正規化
# ---------------------------------------------------------------------------

def _new_sb_id() -> str:
    return f"sb_{uuid.uuid4().hex[:8]}"


def _default_style() -> dict[str, Any]:
    return {"theme": "clean", "aspect": "16:9", "font": "Meiryo UI"}


def _default_deck_summary() -> dict[str, Any]:
    return {
        "slide_count": 0,
        "width_in": 13.333,
        "height_in": 7.5,
        "layouts": [],
        "renderer": "",
        "rendered_at": "",
        "slides": [],
    }


def empty_deck_doc(title: str = "新しいスライド", doc_id: str | None = None) -> Doc:
    """新規 comp-slide ホワイトボード文書を生成する。"""
    t = str(title or "").strip() or "新しいスライド"
    meta: dict[str, Any] = {"title": t}
    if doc_id:
        meta["doc_id"] = str(doc_id)
    return {
        "format": FORMAT_NAME,
        "metadata": meta,
        "title": t,
        "goal": "",
        "audience": "",
        "style": _default_style(),
        "storyboard": [],
        "deck_summary": _default_deck_summary(),
    }


def empty() -> Doc:
    """`app.whiteboard(empty=...)` 用ファクトリ。"""
    return empty_deck_doc()


def sniff(doc: Any) -> bool:
    return isinstance(doc, dict) and doc.get("format") == FORMAT_NAME


def normalize_card(card: Any, index: int = 0) -> dict[str, Any]:
    """ストーリーボードの 1 カードを正規化する。"""
    src = card if isinstance(card, dict) else {}
    sb_id = str(src.get("sb_id") or src.get("id") or "").strip() or _new_sb_id()
    role = str(src.get("role") or "body").strip().lower()
    if role not in ROLES:
        role = "body"
    title = str(src.get("title") or "").strip()
    raw_points = src.get("points")
    if isinstance(raw_points, str):
        points = [ln.strip() for ln in raw_points.splitlines() if ln.strip()]
    elif isinstance(raw_points, list):
        points = [str(p).strip() for p in raw_points if str(p).strip()]
    else:
        points = []
    raw_visual = src.get("visual")
    if isinstance(raw_visual, dict):
        vtype = str(raw_visual.get("type") or "").strip()
        videa = str(raw_visual.get("idea") or "").strip()
        visual = f"{vtype}: {videa}" if (vtype and videa) else (videa or vtype)
    else:
        visual = str(raw_visual or "").strip()
    script = str(src.get("script") or src.get("notes") or "").strip()
    state = str(src.get("state") or "draft").strip().lower()
    if state not in CARD_STATES:
        state = "draft"
    raw_sid = src.get("slide_id")
    slide_id: int | None = None
    if isinstance(raw_sid, int) and not isinstance(raw_sid, bool):
        slide_id = raw_sid
    return {
        "sb_id": sb_id,
        "role": role,
        "title": title or f"スライド {index + 1}",
        "points": points,
        "visual": visual,
        "script": script,
        "state": state,
        "slide_id": slide_id,
    }


def normalize_doc(doc: Any) -> Doc:
    """任意の辞書を `comp-slide/1` の正規形へ揃える（入力は変更しない）。"""
    base = empty_deck_doc()
    if not isinstance(doc, dict):
        return base
    out = copy.deepcopy(base)
    meta = doc.get("metadata")
    if isinstance(meta, dict):
        out["metadata"].update(copy.deepcopy(meta))
    title = str(doc.get("title") or out["metadata"].get("title") or "新しいスライド").strip()
    out["title"] = title
    out["metadata"]["title"] = title
    out["goal"] = str(doc.get("goal") or "")
    out["audience"] = str(doc.get("audience") or "")
    style = doc.get("style")
    if isinstance(style, dict):
        out["style"].update(copy.deepcopy(style))
    raw_sb = doc.get("storyboard")
    if isinstance(raw_sb, list):
        seen: set[str] = set()
        cards: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_sb):
            c = normalize_card(item, index=idx)
            if c["sb_id"] in seen:
                c["sb_id"] = _new_sb_id()
            seen.add(c["sb_id"])
            cards.append(c)
        out["storyboard"] = cards
    ds = doc.get("deck_summary")
    if isinstance(ds, dict):
        out["deck_summary"].update(copy.deepcopy(ds))
        if not isinstance(out["deck_summary"].get("slides"), list):
            out["deck_summary"]["slides"] = []
        if not isinstance(out["deck_summary"].get("layouts"), list):
            out["deck_summary"]["layouts"] = []
    return out


# ---------------------------------------------------------------------------
# ホワイトボード op 適用（純関数）
# ---------------------------------------------------------------------------

def _card_payload_from_op(op: Op) -> dict[str, Any]:
    if isinstance(op.get("card"), dict):
        return dict(op["card"])
    if isinstance(op.get("patch"), dict):
        return dict(op["patch"])
    return {
        k: op[k]
        for k in ("sb_id", "id", "role", "title", "points", "visual", "script", "notes", "state", "slide_id")
        if k in op
    }


def apply(doc: Doc, ops: list[Op]) -> tuple[Doc, list[Op], list[OpFailure]]:
    """ホワイトボードへの op 配列を純関数として適用する。"""
    new = normalize_doc(doc)
    applied: list[Op] = []
    failures: list[OpFailure] = []

    for op in ops:
        if not isinstance(op, dict) or not isinstance(op.get("action"), str):
            failures.append(OpFailure(op, "op は action を持つ辞書である必要があります"))
            continue
        action = op["action"]

        if action == "set":
            key = op.get("key")
            value = op.get("value")
            if key not in TOP_KEYS:
                failures.append(OpFailure(op, f"未知のキーです: {key!r}（有効: {', '.join(sorted(TOP_KEYS))}）"))
                continue
            if key in ("title", "goal", "audience"):
                if not isinstance(value, str):
                    failures.append(OpFailure(op, f"{KEY_LABELS[key]}は文字列で指定してください"))
                    continue
                new[key] = value
                if key == "title":
                    new["metadata"]["title"] = value
            elif key == "style":
                if not isinstance(value, dict):
                    failures.append(OpFailure(op, "style は辞書で指定してください"))
                    continue
                st = _default_style()
                st.update(copy.deepcopy(value))
                new["style"] = st
            elif key == "storyboard":
                if not isinstance(value, list):
                    failures.append(OpFailure(op, "storyboard はカード配列で指定してください"))
                    continue
                new["storyboard"] = [normalize_card(c, i) for i, c in enumerate(value)]
            elif key == "deck_summary":
                if not isinstance(value, dict):
                    failures.append(OpFailure(op, "deck_summary は辞書で指定してください"))
                    continue
                ds = _default_deck_summary()
                ds.update(copy.deepcopy(value))
                new["deck_summary"] = ds
            applied.append(copy.deepcopy(op))
            continue

        if action in ("sb_set", "sb_replace"):
            cards = op.get("storyboard")
            if cards is None:
                cards = op.get("slides")
            if cards is None:
                cards = op.get("cards")
            if cards is None:
                cards = op.get("value")
            did_meta = False
            if isinstance(op.get("goal"), str):
                new["goal"] = op["goal"]
                did_meta = True
            if isinstance(op.get("audience"), str):
                new["audience"] = op["audience"]
                did_meta = True
            if isinstance(op.get("style"), dict):
                st = _default_style()
                st.update(copy.deepcopy(op["style"]))
                new["style"] = st
                did_meta = True
            if cards is None:
                if action == "sb_set" and did_meta:
                    applied.append(copy.deepcopy(op))
                    continue
                failures.append(OpFailure(op, f"{action} は storyboard / slides（カード配列）が必要です"))
                continue
            if not isinstance(cards, list):
                failures.append(OpFailure(op, f"{action} は storyboard（カード配列）が必要です"))
                continue
            new["storyboard"] = [normalize_card(c, i) for i, c in enumerate(cards)]
            applied.append(copy.deepcopy(op))
            continue

        if action == "sb_add":
            payload = _card_payload_from_op(op)
            sb = new["storyboard"]
            card = normalize_card(payload, index=len(sb))
            existing_ids = {c["sb_id"] for c in sb}
            if card["sb_id"] in existing_ids:
                card["sb_id"] = _new_sb_id()
            idx = op.get("index")
            if isinstance(idx, int) and not isinstance(idx, bool):
                pos = max(0, min(idx, len(sb)))
                sb.insert(pos, card)
            else:
                sb.append(card)
            applied.append(copy.deepcopy(op))
            continue

        if action == "sb_update":
            sb_id = str(op.get("sb_id") or "").strip()
            if not sb_id:
                failures.append(OpFailure(op, "sb_update には sb_id が必要です"))
                continue
            sb = new["storyboard"]
            pos = next((i for i, c in enumerate(sb) if c["sb_id"] == sb_id), None)
            if pos is None:
                failures.append(OpFailure(op, f"指定された sb_id が見つかりません: {sb_id}"))
                continue
            patch = _card_payload_from_op(op)
            merged = dict(sb[pos])
            for k, v in patch.items():
                if k in ("sb_id", "id"):
                    continue
                merged[k] = copy.deepcopy(v)
            sb[pos] = normalize_card(merged, index=pos)
            sb[pos]["sb_id"] = sb_id
            applied.append(copy.deepcopy(op))
            continue

        if action == "sb_delete":
            sb_id = str(op.get("sb_id") or "").strip()
            if not sb_id:
                failures.append(OpFailure(op, "sb_delete には sb_id が必要です"))
                continue
            sb = new["storyboard"]
            pos = next((i for i, c in enumerate(sb) if c["sb_id"] == sb_id), None)
            if pos is None:
                failures.append(OpFailure(op, f"指定された sb_id が見つかりません: {sb_id}"))
                continue
            sb.pop(pos)
            applied.append(copy.deepcopy(op))
            continue

        if action == "sb_move":
            sb_id = str(op.get("sb_id") or "").strip()
            to_idx = op.get("to_index") if "to_index" in op else op.get("index")
            if not sb_id:
                failures.append(OpFailure(op, "sb_move には sb_id が必要です"))
                continue
            if not isinstance(to_idx, int) or isinstance(to_idx, bool):
                failures.append(OpFailure(op, "sb_move には整数の to_index（または index）が必要です"))
                continue
            sb = new["storyboard"]
            pos = next((i for i, c in enumerate(sb) if c["sb_id"] == sb_id), None)
            if pos is None:
                failures.append(OpFailure(op, f"指定された sb_id が見つかりません: {sb_id}"))
                continue
            card = sb.pop(pos)
            target = max(0, min(to_idx, len(sb)))
            sb.insert(target, card)
            applied.append(copy.deepcopy(op))
            continue

        failures.append(
            OpFailure(
                op,
                f"未対応の action です: {action!r}（set / sb_set / sb_replace / sb_add / sb_update / sb_delete / sb_move）",
            )
        )

    return new, applied, failures


def touches(doc: Doc, op: Op) -> frozenset[str]:
    """衝突判定の粒度キーを返す。storyboard は sb_id 単位、その他はトップキー単位。

    ストーリーボード全体を差し替える op は、いまある全カードにも触れる（カード 1 枚の編集と衝突させる）。
    """
    whole = frozenset({"storyboard", *(f"sb:{c['sb_id']}" for c in normalize_doc(doc)["storyboard"])})
    if not isinstance(op, dict):
        return frozenset({WILDCARD_KEY})
    action = op.get("action")
    if action == "set":
        key = op.get("key")
        if key == "storyboard":
            return whole
        if isinstance(key, str) and key in TOP_KEYS:
            return frozenset({key})
        return frozenset({WILDCARD_KEY})
    if action in ("sb_update", "sb_delete", "sb_move"):
        sb_id = str(op.get("sb_id") or "").strip()
        return frozenset({f"sb:{sb_id}"}) if sb_id else frozenset({"storyboard"})
    if action == "sb_add":
        payload = _card_payload_from_op(op)
        sb_id = str(payload.get("sb_id") or payload.get("id") or "").strip()
        return frozenset({f"sb:{sb_id}"}) if sb_id else frozenset({"storyboard"})
    if action in ("sb_set", "sb_replace"):
        return whole
    return frozenset({WILDCARD_KEY})


def diff(old: Doc, new: Doc) -> list[Op]:
    a = normalize_doc(old)
    b = normalize_doc(new)
    ops: list[Op] = []
    for k in ("title", "goal", "audience", "style", "deck_summary"):
        if a.get(k) != b.get(k):
            ops.append({"action": "set", "key": k, "value": copy.deepcopy(b[k])})
    return ops + _diff_cards(a["storyboard"], b["storyboard"])


def _diff_cards(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[Op]:
    """カードごとの op。`diff` が絵コンテ全体を 1 つの op にすると、別のカードを直した人の変更まで巻き込む。"""
    had = {c["sb_id"]: c for c in old}
    order = [c["sb_id"] for c in new]
    ops: list[Op] = [{"action": "sb_delete", "sb_id": i} for i in had if i not in order]
    now = [i for i in had if i in order]
    blocks = SequenceMatcher(None, now, order, autojunk=False).get_matching_blocks()
    in_place = {i for m in blocks for i in now[m.a : m.a + m.size]}
    for n, card in enumerate(new):
        sb_id = card["sb_id"]
        if sb_id not in in_place:
            if sb_id in had:
                now.remove(sb_id)
            at = now.index(order[n - 1]) + 1 if n else 0
            now.insert(at, sb_id)
            if sb_id in had:
                ops.append({"action": "sb_move", "sb_id": sb_id, "to_index": at})
            else:
                ops.append({"action": "sb_add", "index": at, "card": copy.deepcopy(card)})
        changed = {k: copy.deepcopy(v) for k, v in card.items() if v != had.get(sb_id, card)[k]}
        if changed:
            ops.append({"action": "sb_update", "sb_id": sb_id, "patch": changed})
    return ops


def restore(doc: Doc, prev: Doc, keys: set[str]) -> list[Op]:
    ops = diff(doc, prev)
    if WILDCARD_KEY in keys:
        return ops
    want_sb = "storyboard" in keys or any(k.startswith("sb:") for k in keys)
    return [op for op in ops if op.get("key") in keys or (want_sb and op["action"].startswith("sb_"))]


def describe(ops: list[Op]) -> str:
    parts: list[str] = []
    for op in ops or []:
        if not isinstance(op, dict):
            continue
        act = op.get("action")
        if act == REPLACE_ACTION:
            parts.append("文書を置き換えた")
        elif act == "set":
            k = str(op.get("key") or "")
            parts.append(f"{KEY_LABELS.get(k, k)}を更新")
        elif act in ("sb_set", "sb_replace"):
            cards = op.get("storyboard") or op.get("cards") or op.get("value") or []
            parts.append(f"ストーリーボードを設定（{len(cards)} 枚）")
        elif act == "sb_add":
            parts.append("カードを追加")
        elif act == "sb_update":
            parts.append("カードを更新")
        elif act == "sb_delete":
            parts.append("カードを削除")
        elif act == "sb_move":
            parts.append("カードの順序を変更")
    return "・".join(dict.fromkeys(parts)) or "変更なし"


def render_for_llm(doc: Doc, focus: str = "") -> str:
    """ホスト AI 向けに盤の状態を簡潔な Markdown で要約する。"""
    d = normalize_doc(doc)
    st = d.get("style") or {}
    sb = d.get("storyboard") or []
    ds = d.get("deck_summary") or {}
    slides = ds.get("slides") or []

    lines: list[str] = [
        f"# スライド企画・デッキ（comp-slide）: {d['title']}",
        f"- goal: {d['goal'] or '（未設定）'}",
        f"- audience: {d['audience'] or '（未設定）'}",
        f"- style: theme={st.get('theme', 'clean')}, aspect={st.get('aspect', '16:9')}, font={st.get('font', 'Meiryo UI')}",
        f"- pptx_path: {ds.get('pptx_path') or '（comp_slide_deck(action=\"state\") で確認可能）'}",
        f"- PPTX: {ds.get('slide_count', 0)} 枚（{ds.get('width_in', 13.333)}×{ds.get('height_in', 7.5)} in / renderer={ds.get('renderer') or '未描画'}）",
    ]
    layouts = ds.get("layouts") or []
    if layouts:
        names = [str(x.get("name") if isinstance(x, dict) else x) for x in layouts[:12]]
        lines.append(f"- layouts: {', '.join(names)}")

    lines.append(f"\n## ストーリーボード（{len(sb)} 枚）")
    if not sb:
        lines.append("（カードなし。`comp_slide_write` の `sb_set` / `sb_add` で設計してください）")
    else:
        for i, c in enumerate(sb, 1):
            role_lbl = ROLE_LABELS.get(c["role"], c["role"])
            sid_txt = f" / slide_id={c['slide_id']}" if c.get("slide_id") is not None else ""
            lines.append(f"{i}. [{c['sb_id']}] ({role_lbl} / {c['state']}{sid_txt}) **{c['title']}**")
            for pt in c.get("points") or []:
                lines.append(f"   - {pt}")
            if c.get("visual"):
                lines.append(f"   - visual: {c['visual']}")
            if c.get("script"):
                lines.append(f"   - script: {c['script'][:140]}")

    lines.append(f"\n## 現在の PPTX スライド（{len(slides)} 枚）")
    if not slides:
        lines.append("（スライドなし。自由制作レーンで pptx_path を直接生成して `comp_slide_deck(action='sync')`、または `operations` / ラフ用 `build_from_storyboard` で作成できます）")
    else:
        for sl in slides:
            no = sl.get("no", "?")
            sid = sl.get("slide_id", "?")
            title = sl.get("title") or "（無題）"
            n_shapes = len(sl.get("shapes") or [])
            notes = str(sl.get("notes") or "").strip().replace("\n", " ")
            note_part = f" | notes: {notes[:80]}" if notes else ""
            lines.append(f"- #{no} (slide_id={sid}, shapes={n_shapes}): {title}{note_part}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# PPTX 同期・プレビュー連携
# ---------------------------------------------------------------------------

def sync_deck_summary(
    doc: dict[str, Any],
    data_dir: Path,
    doc_id: str,
    *,
    render: bool = False,
    renderer: str = "auto",
    preview_url: Callable[[str, str], str],
) -> dict[str, Any]:
    """`.pptx` を検査・必要に応じ PNG レンダリングし、`doc['deck_summary']` を最新化して返す。

    `preview_url(previews からの相対パス, 版)` は GUI が画像を読む URL を返す。
    """
    from .deck import create_blank_pptx, inspect_deck
    from .preview import render_deck_previews

    safe_id = _safe_doc_id(doc_id)
    pptx_path = pptx_path_for(data_dir, safe_id)
    if not pptx_path.is_file():
        pptx_path.parent.mkdir(parents=True, exist_ok=True)
        create_blank_pptx(pptx_path)

    info = inspect_deck(pptx_path)
    slides_raw = list(info.get("slides") or [])
    pdir = preview_dir_for(data_dir, safe_id)
    pdir.mkdir(parents=True, exist_ok=True)

    missing_png = any(
        not (pdir / f"slide_{int(sl.get('no', i + 1)):03d}.png").is_file()
        for i, sl in enumerate(slides_raw)
    )
    used_renderer = str((doc.get("deck_summary") or {}).get("renderer") or "")
    rendered_at = str((doc.get("deck_summary") or {}).get("rendered_at") or "")
    if slides_raw and (render or missing_png):
        rinfo = render_deck_previews(pptx_path, pdir, renderer=renderer)
        used_renderer = str(rinfo.get("renderer") or renderer)
        rendered_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    elif not slides_raw:
        # 既存 PNG が残っていれば掃除
        for old_png in pdir.glob("slide_*.png"):
            try:
                old_png.unlink()
            except OSError:
                pass

    stamp = str(int(time.time() * 1000))
    slides_out: list[dict[str, Any]] = []
    for i, sl in enumerate(slides_raw):
        no = int(sl.get("no", i + 1))
        fname = f"slide_{no:03d}.png"
        fpath = pdir / fname
        entry = copy.deepcopy(sl)
        entry["no"] = no
        entry["preview_url"] = preview_url(f"{safe_id}/{fname}", stamp) if fpath.is_file() else ""
        entry["preview_path"] = str(fpath) if fpath.is_file() else ""
        slides_out.append(entry)

    summary: dict[str, Any] = {
        "pptx_path": str(pptx_path),
        "slide_count": int(info.get("slide_count", len(slides_out))),
        "width_in": info.get("width_in", 13.333),
        "height_in": info.get("height_in", 7.5),
        "layouts": copy.deepcopy(info.get("layouts") or []),
        "renderer": used_renderer,
        "rendered_at": rendered_at,
        "pptx_path": str(pptx_path),
        "slides": slides_out,
    }
    if isinstance(doc, dict):
        doc["deck_summary"] = summary
    return summary


# ---------------------------------------------------------------------------
# ストーリーボード → PPTX operations 組み立て
# ---------------------------------------------------------------------------

def build_operations_from_storyboard(
    storyboard: list[dict[str, Any]],
    *,
    theme: str = "clean",
    clear_existing_ids: list[int] | None = None,
    layout_name: str = "Blank",
    font: str = "Meiryo UI",
) -> list[dict[str, Any]]:
    """ストーリーボード配列から 16:9 PPTX を生成する `deck` 操作配列を組み立てる。"""
    pal = THEMES.get(str(theme or "clean").lower(), THEMES["clean"])
    ea_font = str(font or "Meiryo UI").strip() or "Meiryo UI"
    ops: list[dict[str, Any]] = []

    if clear_existing_ids:
        for sid in clear_existing_ids:
            if isinstance(sid, int) and not isinstance(sid, bool):
                ops.append({"action": "delete_slide", "slide": sid})

    for idx, raw_card in enumerate(storyboard or []):
        card = normalize_card(raw_card, index=idx)
        ref = f"sb_slide_{idx + 1}"
        role = card["role"]
        title = card["title"]
        points = card["points"]
        visual = card["visual"]
        script = card["script"]
        role_label = ROLE_LABELS.get(role, role)

        ops.append({"action": "add_slide", "layout": {"master": 0, "name": layout_name}, "ref": ref})

        if role == "cover":
            # 表紙: 濃いプライマリ背景 + アクセントライン + 中央大タイトル + サブテキスト
            ops.append({"action": "set_background", "slide": ref, "fill": {"color": pal["primary"]}})
            ops.append(
                {
                    "action": "add_shape",
                    "slide": ref,
                    "kind": "rectangle",
                    "box": {"x": 0, "y": 0, "w": 2.2, "h": 100},
                    "fill": {"color": pal["accent"]},
                    "line": "none",
                }
            )
            ops.append(
                {
                    "action": "add_textbox",
                    "slide": ref,
                    "box": {"x": 8, "y": 24, "w": 84, "h": 24},
                    "paragraphs": [
                        {
                            "text": title,
                            "size": 40,
                            "bold": True,
                            "color": pal["on_primary"],
                            "font_ea": ea_font,
                        }
                    ],
                }
            )
            ops.append(
                {
                    "action": "add_shape",
                    "slide": ref,
                    "kind": "rectangle",
                    "box": {"x": 8, "y": 51, "w": 18, "h": 0.9},
                    "fill": {"color": pal["accent"]},
                    "line": "none",
                }
            )
            if points:
                ops.append(
                    {
                        "action": "add_textbox",
                        "slide": ref,
                        "box": {"x": 8, "y": 56, "w": 82, "h": 26},
                        "paragraphs": [
                            {
                                "text": pt,
                                "size": 18,
                                "color": pal["on_primary"],
                                "font_ea": ea_font,
                                "space_after": 6,
                            }
                            for pt in points[:5]
                        ],
                    }
                )
        elif role == "section":
            # 章扉: 落ち着いたアクセント背景 + 章ラベル + 中央タイトル
            ops.append({"action": "set_background", "slide": ref, "fill": {"color": pal["accent_soft"]}})
            ops.append(
                {
                    "action": "add_shape",
                    "slide": ref,
                    "kind": "rectangle",
                    "box": {"x": 0, "y": 0, "w": 100, "h": 2.2},
                    "fill": {"color": pal["primary"]},
                    "line": "none",
                }
            )
            ops.append(
                {
                    "action": "add_textbox",
                    "slide": ref,
                    "box": {"x": 8, "y": 26, "w": 30, "h": 6},
                    "paragraphs": [
                        {
                            "text": f"SECTION {idx + 1:02d}",
                            "size": 14,
                            "bold": True,
                            "color": pal["accent"],
                            "font_ea": ea_font,
                        }
                    ],
                }
            )
            ops.append(
                {
                    "action": "add_textbox",
                    "slide": ref,
                    "box": {"x": 8, "y": 34, "w": 84, "h": 24},
                    "paragraphs": [
                        {
                            "text": title,
                            "size": 36,
                            "bold": True,
                            "color": pal["primary"],
                            "font_ea": ea_font,
                        }
                    ],
                }
            )
            if points:
                ops.append(
                    {
                        "action": "add_textbox",
                        "slide": ref,
                        "box": {"x": 8, "y": 60, "w": 84, "h": 24},
                        "paragraphs": [
                            {
                                "text": pt,
                                "size": 16,
                                "color": pal["muted"],
                                "font_ea": ea_font,
                                "space_after": 6,
                            }
                            for pt in points[:4]
                        ],
                    }
                )
        else:
            # 通常スライド（summary / body / wrapup / next）: 背景 + 上部ヘッダー帯 + 箇条書き + 右ビジュアルヒント枠
            ops.append({"action": "set_background", "slide": ref, "fill": {"color": pal["bg"]}})
            ops.append(
                {
                    "action": "add_shape",
                    "slide": ref,
                    "kind": "rectangle",
                    "box": {"x": 0, "y": 0, "w": 100, "h": 14},
                    "fill": {"color": pal["primary"]},
                    "line": "none",
                }
            )
            ops.append(
                {
                    "action": "add_shape",
                    "slide": ref,
                    "kind": "rectangle",
                    "box": {"x": 0, "y": 14, "w": 100, "h": 0.7},
                    "fill": {"color": pal["accent"]},
                    "line": "none",
                }
            )
            ops.append(
                {
                    "action": "add_textbox",
                    "slide": ref,
                    "box": {"x": 4.5, "y": 2.5, "w": 78, "h": 9.5},
                    "paragraphs": [
                        {
                            "text": title,
                            "size": 24,
                            "bold": True,
                            "color": pal["on_primary"],
                            "font_ea": ea_font,
                        }
                    ],
                }
            )
            ops.append(
                {
                    "action": "add_textbox",
                    "slide": ref,
                    "box": {"x": 83, "y": 3.5, "w": 13, "h": 7},
                    "paragraphs": [
                        {
                            "text": f"{role_label} #{idx + 1}",
                            "size": 12,
                            "bold": True,
                            "color": pal["on_primary"],
                            "align": "right",
                            "font_ea": ea_font,
                        }
                    ],
                }
            )

            has_visual = bool(visual)
            body_w = 54 if has_visual else 90
            body_paras = [
                {
                    "text": pt,
                    "size": 18,
                    "color": pal["ink"],
                    "bullet": "bullet",
                    "space_after": 10,
                    "line_spacing": 1.25,
                    "font_ea": ea_font,
                }
                for pt in (points or ["（ここに要点を記述）"])
            ]
            ops.append(
                {
                    "action": "add_shape",
                    "slide": ref,
                    "kind": "rounded_rectangle",
                    "box": {"x": 4.5, "y": 19, "w": body_w, "h": 72},
                    "fill": {"color": pal["surface"]},
                    "line": {"color": pal["border"], "width": 1},
                }
            )
            ops.append(
                {
                    "action": "add_textbox",
                    "slide": ref,
                    "box": {"x": 7, "y": 22, "w": body_w - 5, "h": 66},
                    "paragraphs": body_paras,
                }
            )

            if has_visual:
                ops.append(
                    {
                        "action": "add_shape",
                        "slide": ref,
                        "kind": "rounded_rectangle",
                        "box": {"x": 61, "y": 19, "w": 34.5, "h": 72},
                        "fill": {"color": pal["accent_soft"]},
                        "line": {"color": pal["accent"], "width": 1.25, "dash": "dash"},
                    }
                )
                ops.append(
                    {
                        "action": "add_textbox",
                        "slide": ref,
                        "box": {"x": 63.5, "y": 23, "w": 29.5, "h": 8},
                        "paragraphs": [
                            {
                                "text": "ビジュアル構成案",
                                "size": 14,
                                "bold": True,
                                "color": pal["accent"],
                                "font_ea": ea_font,
                            }
                        ],
                    }
                )
                ops.append(
                    {
                        "action": "add_textbox",
                        "slide": ref,
                        "box": {"x": 63.5, "y": 33, "w": 29.5, "h": 54},
                        "paragraphs": [
                            {
                                "text": visual,
                                "size": 15,
                                "color": pal["ink"],
                                "line_spacing": 1.3,
                                "font_ea": ea_font,
                            }
                        ],
                    }
                )

        if script:
            ops.append({"action": "set_notes", "slide": ref, "text": script})

    return ops
