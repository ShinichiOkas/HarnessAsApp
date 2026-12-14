"""comp-slide の本体: 共有ホワイトボード（ストーリーボード・デッキ要約・会話・資料・履歴）と
PPTX 操作／プレビュー検証の MCP 固有 2 ツール、および GUI 専用操作（`@app.human_tool`）を束ねる。

MCP 公開ツールは厳密に 8 本（共通 6 本 ＋ 固有 2 本: `comp_slide_deck`, `comp_slide_preview`）。
"""

from __future__ import annotations

import asyncio
import copy
import os
import re
import shutil
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from comp_sdk import App, ToolRefused, no_doc_message

from . import store as S
from .expertise import EXPERTISE

PKG_DIR = Path(__file__).resolve().parent
ROOT = PKG_DIR.parent
FIRST_DECK = "新しいスライド"
_FILENAME_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _safe_filename(name: str, default: str = "deck") -> str:
    cleaned = _FILENAME_BAD.sub("_", str(name or "").strip()).strip(". ")
    return cleaned or default


def _require_doc(app: App) -> Any:
    snap = app.board.snapshot() if app.board is not None else None
    if snap is None:
        raise ToolRefused(no_doc_message("comp_slide"))
    return snap


def _setting(app: App, name: str) -> str:
    """アプリ固有の設定（`COMP_SLIDE_*`）。無ければ空文字。"""
    return str(app.environ.get(name) or "").strip()


def _renderer(app: App, renderer: str) -> str:
    """`auto` のとき、設定かヘッドレス起動に従って Pillow に決める。"""
    mode = str(renderer or "auto").strip().lower()
    if mode == "auto" and (_setting(app, "COMP_SLIDE_RENDERER").lower() == "pillow" or app.ui_mode == "headless"):
        return "pillow"
    return mode


def _backend(app: App, name: str, backend: str = "auto") -> str:
    """`auto` のとき、設定 `name` が `mock` なら模擬のバックエンドに決める。"""
    mode = str(backend or "auto").strip().lower()
    return "mock" if mode == "auto" and _setting(app, name).lower() == "mock" else mode


def _icons_dir(app: App) -> Path | None:
    raw = _setting(app, "COMP_SLIDE_ICONS_DIR")
    return Path(raw) if raw else None


def _pick_blank_layout(layouts: list[Any]) -> str:
    names: list[str] = []
    for item in layouts or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            names.append(item["name"])
        elif isinstance(item, str):
            names.append(item)
    for cand in ("Blank", "白紙", "空のスライド"):
        for n in names:
            if n.lower() == cand.lower():
                return n
    return names[-1] if names else "Blank"


def _ensure_pptx_sync(app: App, doc_id: str) -> Path:
    from .deck import create_blank_pptx

    p = S.pptx_path_for(app.data_dir, doc_id)
    if not p.is_file():
        p.parent.mkdir(parents=True, exist_ok=True)
        create_blank_pptx(p)
    return p


async def _commit_deck_summary(
    app: App,
    *,
    render: bool = False,
    renderer: str = "auto",
    extra_ops: list[dict[str, Any]] | None = None,
    by: str = "agent",
    note: str = "",
) -> tuple[dict[str, Any], int]:
    snap = _require_doc(app)
    doc_copy = copy.deepcopy(snap.doc)
    summary = await asyncio.to_thread(
        S.sync_deck_summary,
        doc_copy,
        app.data_dir,
        snap.doc_id,
        render=render,
        renderer=_renderer(app, renderer),
        preview_url=lambda rel, version: app.data_url("previews", rel, version=version),
    )
    ops: list[dict[str, Any]] = [{"action": "set", "key": "deck_summary", "value": summary}]
    if extra_ops:
        ops.extend(extra_ops)
    # 最新の revision を取り直して安全に反映する
    latest = app.board.snapshot()
    rev = latest.revision if latest is not None else snap.revision
    res = await app.board.apply(ops, rev, by=by, note=note)
    new_rev = getattr(res, "revision", rev)
    return summary, new_rev


async def _build_from_storyboard_impl(
    app: App,
    *,
    caller: str,
    replace: bool = True,
    theme: str = "",
    renderer: str = "auto",
) -> dict[str, Any]:
    from .deck import OperationError, apply_deck_operations, inspect_deck

    snap = _require_doc(app)
    doc = S.normalize_doc(snap.doc)
    sb = list(doc.get("storyboard") or [])
    if not sb:
        raise ToolRefused(
            "ストーリーボードが空です。先に comp_slide_write（sb_set / sb_add）または GUI のストーリーボードタブでカードを追加してください。"
        )

    pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
    info_before = await asyncio.to_thread(inspect_deck, pptx_path)
    existing_ids = (
        [int(sl["slide_id"]) for sl in (info_before.get("slides") or []) if "slide_id" in sl]
        if replace
        else None
    )
    layout_name = _pick_blank_layout(info_before.get("layouts") or [])
    style = doc.get("style") or {}
    use_theme = str(theme or style.get("theme") or "clean").strip() or "clean"
    use_font = str(style.get("font") or "Meiryo UI").strip() or "Meiryo UI"

    ops = S.build_operations_from_storyboard(
        sb,
        theme=use_theme,
        clear_existing_ids=existing_ids,
        layout_name=layout_name,
        font=use_font,
    )
    images_dir = app.data_dir / "images"
    try:
        applied_info = await asyncio.to_thread(
            apply_deck_operations,
            pptx_path,
            ops,
            images_dir=images_dir if images_dir.is_dir() else None,
            icons_dir=_icons_dir(app),
            dry_run=False,
        )
    except OperationError as exc:
        raise ToolRefused(f"ストーリーボードからの PPTX 生成に失敗しました: {exc}") from None

    info_after = await asyncio.to_thread(inspect_deck, pptx_path)
    after_slides = list(info_after.get("slides") or [])
    # 末尾から生成された枚数分の slide_id をストーリーボード各カードへ紐付け
    new_slides = after_slides[-len(sb) :] if len(after_slides) >= len(sb) else after_slides
    updated_sb: list[dict[str, Any]] = []
    for idx, card in enumerate(sb):
        c = copy.deepcopy(card)
        c["state"] = "generated"
        if idx < len(new_slides) and "slide_id" in new_slides[idx]:
            c["slide_id"] = int(new_slides[idx]["slide_id"])
        updated_sb.append(c)

    by = "human" if caller == "human" else "agent"
    summary, new_rev = await _commit_deck_summary(
        app,
        render=True,
        renderer=renderer,
        extra_ops=[{"action": "sb_set", "storyboard": updated_sb}],
        by=by,
        note="ストーリーボードから PPTX を生成",
    )
    return {
        "ok": True,
        "pptx_path": str(pptx_path),
        "slide_count": summary.get("slide_count", 0),
        "theme": use_theme,
        "applied": applied_info,
        "storyboard": updated_sb,
        "deck_summary": summary,
        "revision": new_rev,
    }


def build_app(environ: Mapping[str, str] | None = None, root: Path | None = None) -> App:
    """comp-slide の `App` インスタンスを構築する。"""
    base = Path(root) if root is not None else ROOT
    app = App(base, environ=environ)
    app.gui(base / "web", open_on_start=False)
    app.serve_data("previews", S.previews_dir(app.data_dir))
    app.serve_data("media", app.data_dir / "media")

    app.whiteboard(
        format=S.FORMAT_NAME,
        suffix=S.SUFFIX,
        scratchpad=S.SCRATCHPAD,
        first_doc=FIRST_DECK,
        empty=S.empty,
        apply=S.apply,
        touches=S.touches,
        sniff=S.sniff,
        describe=S.describe,
        render_for_llm=S.render_for_llm,
        diff=S.diff,
        restore=S.restore,
    )
    app.expertise(**EXPERTISE)

    known_pptx_sigs: dict[str, tuple[int, int]] = {}
    watch_task: list[asyncio.Task[Any]] = []

    def _file_sig(p: Path) -> tuple[int, int] | None:
        try:
            st = p.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _record_pptx_sig(doc_id: str, p: Path) -> None:
        sig = _file_sig(p)
        if sig is not None:
            known_pptx_sigs[doc_id] = sig

    async def _watch_pptx_loop() -> None:
        """外部（親エージェントの直接書き込み・PowerPoint 保存）による deck.pptx 更新を自動反映する。"""
        while True:
            try:
                await asyncio.sleep(2.0)
                snap = app.board.snapshot()
                if snap is None:
                    continue
                p = S.pptx_path_for(app.data_dir, snap.doc_id)
                sig = _file_sig(p)
                if sig is None:
                    continue
                prev = known_pptx_sigs.get(snap.doc_id)
                if prev is None:
                    known_pptx_sigs[snap.doc_id] = sig
                    continue
                if sig != prev:
                    known_pptx_sigs[snap.doc_id] = sig
                    try:
                        await _commit_deck_summary(
                            app,
                            render=True,
                            renderer="auto",
                            by="human",
                            note="PPTX ファイルの外部更新を自動反映",
                        )
                        _record_pptx_sig(snap.doc_id, p)
                    except Exception:  # noqa: BLE001
                        app.logger.debug("auto-sync skipped for %s (likely mid-write)", p)
            except asyncio.CancelledError:
                break
            except Exception:  # noqa: BLE001
                app.logger.debug("pptx watcher tick error", exc_info=True)

    @app.on_start
    async def _on_start() -> None:
        S.decks_dir(app.data_dir).mkdir(parents=True, exist_ok=True)
        S.previews_dir(app.data_dir).mkdir(parents=True, exist_ok=True)
        (app.data_dir / "media").mkdir(parents=True, exist_ok=True)
        if _setting(app, "COMP_SLIDE_WATCH").lower() not in ("0", "false", "off"):
            watch_task.append(asyncio.create_task(_watch_pptx_loop()))

    @app.on_first_use
    async def _on_first_use() -> None:
        snap = app.board.snapshot()
        if snap is not None:
            try:
                await _commit_deck_summary(app, render=False, by="human", note="初期同期")
                _record_pptx_sig(snap.doc_id, S.pptx_path_for(app.data_dir, snap.doc_id))
            except Exception:  # noqa: BLE001
                app.logger.exception("initial deck summary sync failed")

    # ------------------------------------------------------------------
    # 固有 MCP ツール 1: comp_slide_deck
    # ------------------------------------------------------------------
    @app.tool
    async def comp_slide_deck(
        caller: str,
        action: str = "state",
        operations: list[dict[str, Any]] | None = None,
        dry_run: bool = False,
        replace: bool = True,
        theme: str = "",
        source_path: str = "",
        output_path: str = "",
        renderer: str = "auto",
    ) -> dict[str, Any]:
        """PPTX デッキの検査・同期（自由制作レーン反映）・安全差分操作・ラフ一括生成・取込／書出を行う（action: state / sync / operations / build_from_storyboard / import_pptx / export_pptx / help）。"""
        from .deck import (
            OperationError,
            apply_deck_operations,
            check_deck_quality,
            inspect_deck,
            list_supported_actions,
        )

        act = str(action or "state").strip().lower()

        if act == "help":
            return {"ok": True, "actions": list_supported_actions()}

        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)

        if act == "state":
            info = await asyncio.to_thread(inspect_deck, pptx_path)
            return {
                "ok": True,
                "doc_id": snap.doc_id,
                "pptx_path": str(pptx_path),
                "deck": info,
            }

        if act == "sync":
            raw_src = str(source_path or "").strip().strip('"')
            if raw_src:
                src = Path(raw_src)
                if not src.is_file() or src.suffix.lower() != ".pptx":
                    raise ToolRefused(f"同期元の .pptx ファイルが見つかりません: {source_path}")
                pptx_path.parent.mkdir(parents=True, exist_ok=True)
                if src.resolve() != pptx_path.resolve():
                    await asyncio.to_thread(shutil.copy2, src, pptx_path)
            by = "human" if caller == "human" else "agent"
            summary, new_rev = await _commit_deck_summary(
                app,
                render=True,
                renderer=renderer,
                by=by,
                note="自由制作レーンの PPTX を同期・再描画",
            )
            _record_pptx_sig(snap.doc_id, pptx_path)
            quality = await asyncio.to_thread(check_deck_quality, pptx_path)
            images = [
                {
                    "no": sl.get("no"),
                    "path": sl.get("preview_path", ""),
                    "preview_url": sl.get("preview_url", ""),
                }
                for sl in (summary.get("slides") or [])
            ]
            return {
                "ok": True,
                "doc_id": snap.doc_id,
                "pptx_path": str(pptx_path),
                "slide_count": summary.get("slide_count", len(images)),
                "renderer": summary.get("renderer", ""),
                "images": images,
                "quality": quality,
                "deck_summary": summary,
                "revision": new_rev,
            }

        if act == "operations":
            if not isinstance(operations, list) or not operations:
                raise ToolRefused("operations は 1 件以上の操作配列で指定してください。")
            images_dir = app.data_dir / "images"
            try:
                res = await asyncio.to_thread(
                    apply_deck_operations,
                    pptx_path,
                    operations,
                    images_dir=images_dir if images_dir.is_dir() else None,
                    icons_dir=_icons_dir(app),
                    dry_run=bool(dry_run),
                )
            except OperationError as exc:
                raise ToolRefused(str(exc)) from None
            if dry_run:
                return {"ok": True, "dry_run": True, "result": res}
            by = "human" if caller == "human" else "agent"
            summary, new_rev = await _commit_deck_summary(
                app,
                render=True,
                renderer=renderer,
                by=by,
                note=f"PPTX を編集（{len(operations)} 操作）",
            )
            _record_pptx_sig(snap.doc_id, pptx_path)
            return {
                "ok": True,
                "result": res,
                "deck_summary": summary,
                "revision": new_rev,
            }

        if act == "build_from_storyboard":
            out = await _build_from_storyboard_impl(
                app,
                caller=caller,
                replace=bool(replace),
                theme=theme,
                renderer=renderer,
            )
            _record_pptx_sig(snap.doc_id, pptx_path)
            return out

        if act == "import_pptx":
            src = Path(str(source_path or "").strip().strip('"'))
            if not src.is_file() or src.suffix.lower() != ".pptx":
                raise ToolRefused(f"取り込める .pptx ファイルが見つかりません: {source_path}")
            pptx_path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(shutil.copy2, src, pptx_path)
            by = "human" if caller == "human" else "agent"
            summary, new_rev = await _commit_deck_summary(
                app,
                render=True,
                renderer=renderer,
                by=by,
                note=f"PPTX を取り込み: {src.name}",
            )
            _record_pptx_sig(snap.doc_id, pptx_path)
            quality = await asyncio.to_thread(check_deck_quality, pptx_path)
            return {
                "ok": True,
                "source_path": str(src),
                "pptx_path": str(pptx_path),
                "quality": quality,
                "deck_summary": summary,
                "revision": new_rev,
            }

        if act == "export_pptx":
            raw_out = str(output_path or "").strip().strip('"')
            if not raw_out:
                base_dir = app.workspace_dir or (app.data_dir / "exports")
                title = str((snap.doc or {}).get("title") or snap.name or "deck")
                dest = base_dir / f"{_safe_filename(title)}.pptx"
            else:
                dest = Path(raw_out)
                if dest.suffix.lower() != ".pptx":
                    dest = dest.with_suffix(".pptx")
            dest.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(shutil.copy2, pptx_path, dest)
            return {
                "ok": True,
                "output_path": str(dest),
                "size": dest.stat().st_size,
            }

        raise ToolRefused(
            f"未対応の action です: {action!r}（state / sync / operations / build_from_storyboard / import_pptx / export_pptx / help）"
        )

    # ------------------------------------------------------------------
    # 固有 MCP ツール 2: comp_slide_preview
    # ------------------------------------------------------------------
    @app.tool
    async def comp_slide_preview(
        caller: str,
        action: str = "render",
        slide_numbers: list[int] | None = None,
        renderer: str = "auto",
        width: int = 1280,
        height: int = 720,
        sub_action: str = "",
        slide_no: int = 0,
        text: str = "",
        term: str = "",
        reading: str = "",
        note: str = "",
        voice: str = "",
        rate: int | None = None,
        pitch: int | None = None,
        force: bool = False,
        locale: str = "ja",
        output_path: str = "",
        backend: str = "auto",
    ) -> dict[str, Any]:
        """スライドの PNG プレビュー（render）・品質検査（inspect）・台本（script）・読み辞書（glossary）・声設定（voices）・音声合成（tts）・動画作成（video）・メディア検証（verify）を行う。"""
        from .deck import OperationError, apply_deck_operations, check_deck_quality
        from .preview import render_deck_previews

        act = str(action or "render").strip().lower()
        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)

        if act == "render":
            pdir = S.preview_dir_for(app.data_dir, snap.doc_id)
            pdir.mkdir(parents=True, exist_ok=True)
            rinfo = await asyncio.to_thread(
                render_deck_previews,
                pptx_path,
                pdir,
                slide_numbers=slide_numbers,
                renderer=_renderer(app, renderer),
                width=int(width or 1280),
                height=int(height or 720),
            )
            by = "human" if caller == "human" else "agent"
            summary, new_rev = await _commit_deck_summary(
                app,
                render=False,
                renderer=str(rinfo.get("renderer") or renderer),
                by=by,
                note="プレビュー画像を更新",
            )
            # renderer / rendered_at を反映し直す（render=False だと旧値が残るため）
            summary["renderer"] = str(rinfo.get("renderer") or renderer)
            summary["rendered_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            stamp = str(int(time.time() * 1000))
            safe_id = pdir.name
            images_out: list[dict[str, Any]] = []
            for img in rinfo.get("images") or []:
                fname = str(img.get("filename") or f"slide_{int(img.get('no', 1)):03d}.png")
                images_out.append(
                    {
                        **img,
                        "preview_url": app.data_url("previews", f"{safe_id}/{fname}", version=stamp),
                    }
                )
            return {
                "ok": True,
                "renderer": rinfo.get("renderer"),
                "slide_count": rinfo.get("slide_count", len(images_out)),
                "images": images_out,
                "deck_summary": summary,
                "revision": new_rev,
            }

        if act == "inspect":
            quality = await asyncio.to_thread(check_deck_quality, pptx_path)
            return {
                "ok": True,
                "doc_id": snap.doc_id,
                "quality": quality,
            }

        if act == "script":
            from .media import SYNTAX_SUMMARY, get_script_report

            sub = str(sub_action or "").strip().lower()
            no = int(slide_no or 0)
            if no > 0 and (sub == "set" or text != ""):
                try:
                    await asyncio.to_thread(
                        apply_deck_operations,
                        pptx_path,
                        [{"action": "set_notes", "slide_no": no, "text": str(text)}],
                        dry_run=False,
                    )
                except OperationError as exc:
                    raise ToolRefused(str(exc)) from None
                by = "human" if caller == "human" else "agent"
                await _commit_deck_summary(
                    app,
                    render=False,
                    by=by,
                    note=f"スライド #{no} の台本を更新",
                )
                _record_pptx_sig(snap.doc_id, pptx_path)
            report = await asyncio.to_thread(get_script_report, pptx_path, app.data_dir, snap.doc_id)
            out = dict(report) if isinstance(report, dict) else {"report": report}
            out.setdefault("ok", True)
            out.setdefault("doc_id", snap.doc_id)
            out.setdefault("syntax_summary", SYNTAX_SUMMARY)
            return out

        if act == "glossary":
            from .media import (
                GlossaryError,
                add_glossary_entry,
                delete_glossary_entry,
                list_glossary,
                update_glossary_entry,
            )

            sub = str(sub_action or "list").strip().lower()
            try:
                if sub in ("", "list"):
                    entries = await asyncio.to_thread(list_glossary, app.data_dir)
                    return {"ok": True, "entries": entries}
                if sub == "add":
                    entry = await asyncio.to_thread(
                        add_glossary_entry,
                        app.data_dir,
                        str(term or ""),
                        str(reading or ""),
                        str(note or ""),
                    )
                elif sub == "update":
                    entry = await asyncio.to_thread(
                        update_glossary_entry,
                        app.data_dir,
                        str(term or ""),
                        str(reading or ""),
                        str(note or ""),
                    )
                elif sub == "delete":
                    entry = await asyncio.to_thread(
                        delete_glossary_entry,
                        app.data_dir,
                        str(term or ""),
                    )
                else:
                    raise ToolRefused(
                        f"未対応の glossary sub_action です: {sub_action!r}（list / add / update / delete）"
                    )
            except GlossaryError as exc:
                raise ToolRefused(str(exc)) from None
            entries = await asyncio.to_thread(list_glossary, app.data_dir)
            return {"ok": True, "entry": entry, "entries": entries}

        if act == "voices":
            from .media import list_voices, load_voice_settings, save_voice_settings, validate_voice_settings

            safe_id = S._safe_doc_id(snap.doc_id)
            tts_dir = app.data_dir / "media" / safe_id / "tts"
            current = await asyncio.to_thread(load_voice_settings, tts_dir)
            cur_d = current.to_dict()
            v_str = str(voice or "").strip()
            if v_str or rate is not None or pitch is not None:
                new_voice = v_str or str(cur_d.get("voice") or "ja-JP-NanamiNeural")
                new_rate = int(rate) if rate is not None else int(cur_d.get("rate") or 0)
                new_pitch = int(pitch) if pitch is not None else int(cur_d.get("pitch") or 0)
                try:
                    vs = validate_voice_settings(new_voice, new_rate, new_pitch)
                except ValueError as exc:
                    raise ToolRefused(str(exc)) from None
                await asyncio.to_thread(save_voice_settings, tts_dir, vs)
                current = vs
            voices = await list_voices(locale=str(locale or "ja"))
            return {
                "ok": True,
                "doc_id": snap.doc_id,
                "voice": current.to_dict(),
                "voices": voices,
            }

        if act == "tts":
            from .media import synthesize_deck

            try:
                res = await synthesize_deck(
                    pptx_path,
                    app.data_dir,
                    snap.doc_id,
                    voice=(str(voice or "").strip() or None),
                    rate=int(rate) if rate is not None else None,
                    pitch=int(pitch) if pitch is not None else None,
                    slide_numbers=slide_numbers,
                    force=bool(force),
                    backend=_backend(app, "COMP_SLIDE_TTS_BACKEND", backend),
                )
            except (RuntimeError, ValueError, OSError) as exc:
                raise ToolRefused(str(exc)) from None
            safe_id = S._safe_doc_id(snap.doc_id)
            stamp = str(int(time.time() * 1000))
            if isinstance(res, dict):
                for list_key in ("slides", "items", "results", "files"):
                    entries = res.get(list_key)
                    if isinstance(entries, list):
                        for item in entries:
                            if not isinstance(item, dict):
                                continue
                            fname = str(
                                item.get("audio_filename")
                                or item.get("filename")
                                or (Path(item["audio_path"]).name if item.get("audio_path") else "")
                            ).strip()
                            if fname and not item.get("audio_url"):
                                item["audio_url"] = app.data_url("media", f"{safe_id}/tts/{fname}", version=stamp)
            return res

        if act == "video":
            from .media import render_deck_video

            raw_out = str(output_path or "").strip().strip('"')
            out_p = Path(raw_out) if raw_out else None
            try:
                res = await asyncio.to_thread(
                    render_deck_video,
                    pptx_path,
                    app.data_dir,
                    snap.doc_id,
                    output_path=out_p,
                    height=int(height or 720),
                    backend=_backend(app, "COMP_SLIDE_VIDEO_BACKEND", backend),
                )
            except (RuntimeError, ValueError, OSError) as exc:
                raise ToolRefused(str(exc)) from None
            if isinstance(res, dict):
                safe_id = S._safe_doc_id(snap.doc_id)
                stamp = str(int(time.time() * 1000))
                fname = str(
                    res.get("filename")
                    or (Path(res["video_path"]).name if res.get("video_path") else "")
                ).strip()
                if fname and not res.get("video_url"):
                    res["video_url"] = app.data_url("media", f"{safe_id}/video/{fname}", version=stamp)
            return res

        if act == "verify":
            from .media import verify_deck_media

            return await asyncio.to_thread(verify_deck_media, pptx_path, app.data_dir, snap.doc_id)

        raise ToolRefused(
            f"未対応の action です: {action!r}（render / inspect / script / glossary / voices / tts / video / verify）"
        )

    # ------------------------------------------------------------------
    # GUI 専用ツール（@app.human_tool — MCP には公開しない）
    # ------------------------------------------------------------------
    @app.human_tool
    async def comp_slide_rerender(caller: str, renderer: str = "auto") -> dict[str, Any]:
        """現在の PPTX を再レンダリングし、最新の盤データと deck_summary を返す。"""
        summary, new_rev = await _commit_deck_summary(
            app,
            render=True,
            renderer=renderer,
            by="human",
            note="プレビューを再描画",
        )
        latest = app.board.snapshot()
        return {
            "ok": True,
            "deck_summary": summary,
            "doc": latest.doc if latest is not None else None,
            "revision": new_rev,
        }

    @app.human_tool
    async def comp_slide_export_pptx_dialog(caller: str, path: str = "") -> dict[str, Any]:
        """指定パス（空ならドキュメントと同名の .pptx）へ PPTX を書き出す。"""
        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        raw = str(path or "").strip().strip('"')
        if raw:
            dest = Path(raw)
            if dest.suffix.lower() != ".pptx":
                dest = dest.with_suffix(".pptx")
        else:
            base_dir = app.workspace_dir or (app.data_dir / "exports")
            title = str((snap.doc or {}).get("title") or snap.name or "deck")
            dest = base_dir / f"{_safe_filename(title)}.pptx"
        dest.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(shutil.copy2, pptx_path, dest)
        app.logger.info("exported pptx to %s", dest)
        return {"ok": True, "path": str(dest), "size": dest.stat().st_size}

    @app.human_tool
    async def comp_slide_open_powerpoint(caller: str) -> dict[str, Any]:
        """現在の PPTX を関連付けられた PowerPoint で開く（headless 時は安全にスキップ）。"""
        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        if app.ui_mode == "headless" or not hasattr(os, "startfile"):
            return {
                "ok": True,
                "opened": False,
                "path": str(pptx_path),
                "message": "ヘッドレスまたは非 Windows 環境のため PowerPoint 起動をスキップしました",
            }
        try:
            os.startfile(str(pptx_path))  # type: ignore[attr-defined]
        except OSError as exc:
            raise ToolRefused(f"PowerPoint を起動できませんでした: {exc}") from None
        return {"ok": True, "opened": True, "path": str(pptx_path)}

    @app.human_tool
    async def comp_slide_build_from_storyboard_ui(
        caller: str,
        replace: bool = True,
        theme: str = "",
    ) -> dict[str, Any]:
        """GUI ボタンからストーリーボード一括生成を実行する。"""
        return await _build_from_storyboard_impl(
            app,
            caller="human",
            replace=bool(replace),
            theme=theme,
        )

    @app.human_tool
    async def comp_slide_notify_ui(
        caller: str,
        slide_no: int = 0,
        message: str = "",
        mode: str = "slide",
    ) -> dict[str, Any]:
        """GUI から選択スライド・指示文をホスト AI（comp_slide_listen）へ通知する。"""
        snap = _require_doc(app)
        msg = str(message or "").strip()
        no = int(slide_no or 0)
        if no > 0:
            prefix = f"[GUI 相談: スライド #{no} ({mode})]"
        else:
            prefix = f"[GUI 相談: {snap.name} ({mode})]"
        full = f"{prefix} {msg}" if msg else f"{prefix} 現在のスライドを確認・改善してください。"
        return await app.notify_agent(full, speaker="human", wake_listener=True)

    @app.human_tool
    async def comp_slide_media_state(caller: str) -> dict[str, Any]:
        """GUI 表示用の台本・声設定・音声キャッシュ・読み辞書・最新動画の状態を返す。"""
        from .media import get_media_state

        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        state = await asyncio.to_thread(get_media_state, pptx_path, app.data_dir, snap.doc_id)
        out = dict(state) if isinstance(state, dict) else {"state": state}
        out.setdefault("ok", True)
        out.setdefault("doc_id", snap.doc_id)
        return out

    @app.human_tool
    async def comp_slide_script_save(
        caller: str,
        slide_no: int,
        text: str,
    ) -> dict[str, Any]:
        """指定スライドの台本（スピーカーノート）を PPTX へ保存し、最新のメディア状態を返す。"""
        from .deck import OperationError, apply_deck_operations
        from .media import get_media_state

        no = int(slide_no or 0)
        if no <= 0:
            raise ToolRefused("slide_no は 1 以上のスライド番号を指定してください。")
        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        try:
            await asyncio.to_thread(
                apply_deck_operations,
                pptx_path,
                [{"action": "set_notes", "slide_no": no, "text": str(text)}],
                dry_run=False,
            )
        except OperationError as exc:
            raise ToolRefused(str(exc)) from None
        await _commit_deck_summary(
            app,
            render=False,
            by="human",
            note=f"スライド #{no} の台本を保存",
        )
        _record_pptx_sig(snap.doc_id, pptx_path)
        state = await asyncio.to_thread(get_media_state, pptx_path, app.data_dir, snap.doc_id)
        out = dict(state) if isinstance(state, dict) else {"state": state}
        out.setdefault("ok", True)
        out.setdefault("doc_id", snap.doc_id)
        return out

    @app.human_tool
    async def comp_slide_glossary_op(
        caller: str,
        sub_action: str,
        term: str = "",
        reading: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """GUI から読み辞書（glossary）を操作し、最新一覧を返す。"""
        from .media import (
            GlossaryError,
            add_glossary_entry,
            delete_glossary_entry,
            list_glossary,
            update_glossary_entry,
        )

        sub = str(sub_action or "list").strip().lower()
        try:
            if sub in ("", "list"):
                entries = await asyncio.to_thread(list_glossary, app.data_dir)
                return {"ok": True, "entries": entries}
            if sub == "add":
                entry = await asyncio.to_thread(
                    add_glossary_entry,
                    app.data_dir,
                    str(term or ""),
                    str(reading or ""),
                    str(note or ""),
                )
            elif sub == "update":
                entry = await asyncio.to_thread(
                    update_glossary_entry,
                    app.data_dir,
                    str(term or ""),
                    str(reading or ""),
                    str(note or ""),
                )
            elif sub == "delete":
                entry = await asyncio.to_thread(
                    delete_glossary_entry,
                    app.data_dir,
                    str(term or ""),
                )
            else:
                raise ToolRefused(
                    f"未対応の glossary sub_action です: {sub_action!r}（list / add / update / delete）"
                )
        except GlossaryError as exc:
            raise ToolRefused(str(exc)) from None
        entries = await asyncio.to_thread(list_glossary, app.data_dir)
        return {"ok": True, "entry": entry, "entries": entries}

    @app.human_tool
    async def comp_slide_tts_run(
        caller: str,
        voice: str = "",
        rate: int = 0,
        pitch: int = 0,
        force: bool = False,
        slide_no: int = 0,
    ) -> dict[str, Any]:
        """GUI から差分音声合成（TTS・全枚または 1 枚）を実行し、最新のメディア状態を返す。"""
        from .media import get_media_state, synthesize_deck

        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        nums = [int(slide_no)] if int(slide_no or 0) > 0 else None
        try:
            tts_res = await synthesize_deck(
                pptx_path,
                app.data_dir,
                snap.doc_id,
                voice=(str(voice or "").strip() or None),
                rate=int(rate),
                pitch=int(pitch),
                slide_numbers=nums,
                force=bool(force),
                backend=_backend(app, "COMP_SLIDE_TTS_BACKEND"),
            )
        except (RuntimeError, ValueError, OSError) as exc:
            raise ToolRefused(str(exc)) from None
        state = await asyncio.to_thread(get_media_state, pptx_path, app.data_dir, snap.doc_id)
        out = dict(state) if isinstance(state, dict) else {"state": state}
        out["tts_result"] = tts_res
        out["doc_id"] = snap.doc_id
        out["ok"] = True
        return out

    @app.human_tool
    async def comp_slide_voice_save(
        caller: str,
        voice: str = "ja-JP-NanamiNeural",
        rate: int = 0,
        pitch: int = 0,
    ) -> dict[str, Any]:
        """GUI から声の設定（voice / rate / pitch）だけを保存する。"""
        from .media import get_media_state, save_voice_settings, validate_voice_settings

        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        safe_id = S._safe_doc_id(snap.doc_id)
        tts_dir = app.data_dir / "media" / safe_id / "tts"
        try:
            vs = validate_voice_settings(str(voice or "ja-JP-NanamiNeural"), int(rate), int(pitch))
        except ValueError as exc:
            raise ToolRefused(str(exc)) from None
        await asyncio.to_thread(save_voice_settings, tts_dir, vs)
        state = await asyncio.to_thread(get_media_state, pptx_path, app.data_dir, snap.doc_id)
        out = dict(state) if isinstance(state, dict) else {"state": state}
        out["ok"] = True
        out["voice"] = vs.to_dict()
        return out

    @app.human_tool
    async def comp_slide_video_run(
        caller: str,
        output_path: str = "",
        auto_tts: bool = True,
    ) -> dict[str, Any]:
        """GUI から動画 MP4 を生成する（古い・未作成音声があれば先に自動合成）。"""
        from .media import (
            get_media_state,
            render_deck_video,
            synthesize_deck,
        )

        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        if auto_tts:
            pre = await asyncio.to_thread(get_media_state, pptx_path, app.data_dir, snap.doc_id)
            needs = [
                int(sl["no"])
                for sl in (pre.get("slides") or [])
                if sl.get("has_script") and (sl.get("stale") or not sl.get("audio_filename")) and not (sl.get("issues") or [])
            ]
            if needs:
                try:
                    await synthesize_deck(
                        pptx_path,
                        app.data_dir,
                        snap.doc_id,
                        slide_numbers=needs,
                        force=False,
                        backend=_backend(app, "COMP_SLIDE_TTS_BACKEND"),
                    )
                except (RuntimeError, ValueError, OSError) as exc:
                    raise ToolRefused(f"動画作成前の音声合成に失敗しました: {exc}") from None
        raw_out = str(output_path or "").strip().strip('"')
        out_p = Path(raw_out) if raw_out else None
        try:
            vid_res = await asyncio.to_thread(
                render_deck_video,
                pptx_path,
                app.data_dir,
                snap.doc_id,
                output_path=out_p,
                backend=_backend(app, "COMP_SLIDE_VIDEO_BACKEND"),
            )
        except (RuntimeError, ValueError, OSError) as exc:
            raise ToolRefused(str(exc)) from None
        state = await asyncio.to_thread(get_media_state, pptx_path, app.data_dir, snap.doc_id)
        out = dict(state) if isinstance(state, dict) else {"state": state}
        out["video_result"] = vid_res
        out["doc_id"] = snap.doc_id
        out["ok"] = True
        return out

    @app.human_tool
    async def comp_slide_video_verify(caller: str) -> dict[str, Any]:
        """GUI から台本・音声・動画の整合性検証（verify）を実行する。"""
        from .media import verify_deck_media

        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        return await asyncio.to_thread(verify_deck_media, pptx_path, app.data_dir, snap.doc_id)

    @app.human_tool
    async def comp_slide_export_video(caller: str, path: str = "") -> dict[str, Any]:
        """生成済みの最新 MP4 動画を指定パス（空なら exports/<タイトル>.mp4）へ書き出す。"""
        from .media import get_media_state

        snap = _require_doc(app)
        pptx_path = await asyncio.to_thread(_ensure_pptx_sync, app, snap.doc_id)
        state = await asyncio.to_thread(get_media_state, pptx_path, app.data_dir, snap.doc_id)
        vid = state.get("video") or {}
        src_str = str(vid.get("video_path") or "").strip()
        src = Path(src_str) if src_str else None
        if src is None or not src.is_file():
            raise ToolRefused("まだ動画（MP4）が作成されていません。先に「動画 ▾ → 動画を作る」を実行してください。")
        raw = str(path or "").strip().strip('"')
        if raw:
            dest = Path(raw)
            if dest.suffix.lower() != ".mp4":
                dest = dest.with_suffix(".mp4")
        else:
            base_dir = app.workspace_dir or (app.data_dir / "exports")
            title = str((snap.doc or {}).get("title") or snap.name or "deck")
            dest = base_dir / f"{_safe_filename(title)}.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(shutil.copy2, src, dest)
        return {"ok": True, "path": str(dest), "size": dest.stat().st_size}

    @app.human_tool
    async def comp_slide_export_pngs(caller: str, folder: str = "") -> dict[str, Any]:
        """プレビュー用 PNG 一式を指定フォルダ（空なら exports/<タイトル>_pngs/）へ書き出す。"""
        snap = _require_doc(app)
        pdir = S.preview_dir_for(app.data_dir, snap.doc_id)
        pngs = sorted(pdir.glob("slide_*.png"))
        if not pngs:
            raise ToolRefused("プレビュー PNG がまだありません。先にプレビュー再描画を実行してください。")
        raw = str(folder or "").strip().strip('"')
        if raw:
            dest_dir = Path(raw)
        else:
            base_dir = app.workspace_dir or (app.data_dir / "exports")
            title = str((snap.doc or {}).get("title") or snap.name or "deck")
            dest_dir = base_dir / f"{_safe_filename(title)}_pngs"
        dest_dir.mkdir(parents=True, exist_ok=True)
        copied: list[str] = []
        for src in pngs:
            dst = dest_dir / src.name
            await asyncio.to_thread(shutil.copy2, src, dst)
            copied.append(str(dst))
        return {"ok": True, "folder": str(dest_dir), "count": len(copied), "files": copied}

    @app.human_tool
    async def comp_slide_icons_list(caller: str) -> dict[str, Any]:
        """ビルトインアイコン一覧（名前・カテゴリ・SVG）を返す。"""
        from .deck import icons as icons_mod

        items: list[dict[str, Any]] = []
        for entry in icons_mod.list_icons():
            if isinstance(entry, dict):
                name = str(entry.get("name") or "")
                category = str(entry.get("category") or "standard")
            else:
                name = str(getattr(entry, "name", entry))
                category = str(getattr(entry, "category", "standard"))
            if not name:
                continue
            svg = ""
            try:
                resolved = icons_mod.resolve_icon_name(name)
                raw_svg = icons_mod.read_svg(resolved)
                svg = raw_svg.decode("utf-8", errors="replace") if isinstance(raw_svg, (bytes, bytearray)) else str(raw_svg)
            except Exception:  # noqa: BLE001
                svg = ""
            items.append({"name": name, "category": category, "svg": svg})
        return {"ok": True, "count": len(items), "icons": items}

    return app
