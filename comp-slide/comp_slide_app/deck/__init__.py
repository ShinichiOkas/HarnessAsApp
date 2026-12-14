"""PPTX デッキ操作エンジンの公開ファサード。"""
from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.util import Inches

from . import appprops, chart_ops, figurecheck, fileio, fontcheck, model, ops, stylecheck, visual_ops
from .ops import OperationError

# chart_ops / visual_ops の副作用（register_action）を確実に有効化する
_EXTENSIONS = (chart_ops, visual_ops)

logger = logging.getLogger(__name__)

__all__ = [
    "OperationError",
    "create_blank_pptx",
    "inspect_deck",
    "apply_deck_operations",
    "list_supported_actions",
    "check_deck_quality",
]

DEFAULT_WIDTH_IN = 13.333
DEFAULT_HEIGHT_IN = 7.5
EMU_PER_INCH = 914400
_TITLE_PH_TYPES = (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE)


def _new_blank_presentation() -> Presentation:
    prs = Presentation()
    prs.slide_width = Inches(DEFAULT_WIDTH_IN)
    prs.slide_height = Inches(DEFAULT_HEIGHT_IN)
    return prs


def create_blank_pptx(path: Path) -> None:
    """16:9 ワイドスクリーン (13.333" × 7.5") の空 PPTX を作成して保存する。"""
    p = Path(path)
    prs = _new_blank_presentation()
    buf = io.BytesIO()
    prs.save(buf)
    raw, _ = appprops.sync_app_properties(buf.getvalue(), prs)
    fileio.save_bytes(raw, p)


def _extract_slide_title(slide) -> str:
    """スライドのタイトル文字列を抽出する（タイトルプレースホルダ優先、無ければ先頭テキスト）。"""
    try:
        if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
            t = slide.shapes.title.text_frame.text.strip()
            if t:
                return t
    except Exception:
        pass
    for sh in slide.shapes:
        if sh.is_placeholder and sh.has_text_frame:
            try:
                if sh.placeholder_format.type in _TITLE_PH_TYPES:
                    t = sh.text_frame.text.strip()
                    if t:
                        return t
            except Exception:
                pass
    for sh in slide.shapes:
        if sh.has_text_frame:
            t = sh.text_frame.text.strip()
            if t:
                return t.splitlines()[0][:120]
    return ""


def _slide_summaries(prs) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, slide in enumerate(prs.slides, start=1):
        out.append({
            "no": i,
            "slide_id": slide.slide_id,
            "layout": slide.slide_layout.name,
            "title": _extract_slide_title(slide),
            "shape_count": len(slide.shapes),
        })
    return out


def inspect_deck(pptx_path: Path) -> dict[str, Any]:
    """PPTX の構造・スライド一覧・レイアウト一覧を JSON シリアライズ可能な dict で返す。"""
    p = Path(pptx_path)
    if not p.is_file():
        raise FileNotFoundError(f"PPTX ファイルが見つかりません: {p}")
    raw = fileio.read_shared(p)
    prs = model.open_presentation(raw)
    state = model.build_state(prs)
    titles = [_extract_slide_title(s) for s in prs.slides]
    for sl_dict, title in zip(state.get("slides", []), titles):
        sl_dict["title"] = title
    width_in = round(prs.slide_width / EMU_PER_INCH, 3)
    height_in = round(prs.slide_height / EMU_PER_INCH, 3)
    state["width_in"] = width_in
    state["height_in"] = height_in
    state["slide_count"] = len(prs.slides)
    return state


def apply_deck_operations(
    pptx_path: Path,
    operations: list[dict[str, Any]],
    *,
    images_dir: Path | None = None,
    icons_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """PPTX に対して操作列を検証・適用し、`dry_run=False` なら安全に保存する。"""
    p = Path(pptx_path)
    if p.is_file():
        raw = fileio.read_shared(p)
        prs = model.open_presentation(raw)
    else:
        if dry_run:
            prs = _new_blank_presentation()
        else:
            create_blank_pptx(p)
            raw = fileio.read_shared(p)
            prs = model.open_presentation(raw)

    ctx = ops.apply_to_presentation(
        prs,
        operations,
        images_dir=Path(images_dir) if images_dir is not None else None,
        icons_dir=icons_dir,
        dry_run=dry_run,
    )

    if not dry_run:
        buf = io.BytesIO()
        prs.save(buf)
        synced, _ = appprops.sync_app_properties(buf.getvalue(), prs)
        fileio.save_bytes(synced, p)

    return {
        "ok": True,
        "dry_run": dry_run,
        "applied_count": len(operations),
        "slide_refs": dict(getattr(ctx, "refs", {})),
        "shape_refs": dict(getattr(ctx, "shape_refs", {})),
        "cascaded": list(ctx.cascaded),
        "warnings": list(ctx.warnings),
        "slides": _slide_summaries(prs),
    }


def list_supported_actions() -> dict[str, dict[str, Any]]:
    """登録済みの全デッキ操作アクションとその必須・任意キー一覧を返す。"""
    result: dict[str, dict[str, Any]] = {}
    for name in sorted(ops.ACTIONS):
        req, opt, takes_target = ops.ACTIONS[name]
        result[name] = {
            "required": sorted(req),
            "optional": sorted(opt),
            "takes_target": bool(takes_target),
        }
    return result


def check_deck_quality(pptx_path: Path) -> dict[str, Any]:
    """スタイル一貫性・図形重なり・空タイトル・テキスト過多・フォント下限割れ等を検査して返す。"""
    p = Path(pptx_path)
    if not p.is_file():
        raise FileNotFoundError(f"PPTX ファイルが見つかりません: {p}")
    raw = fileio.read_shared(p)
    prs = model.open_presentation(raw)

    issues: list[dict[str, Any]] = []

    # 1. stylecheck（色・フォント・サイズの一貫性）
    try:
        for f in stylecheck.check_deck(prs):
            issues.append({
                "source": "stylecheck",
                "severity": "warning",
                "code": f.get("code", "style_inconsistency"),
                "slide_no": f.get("slide_no"),
                "slide_id": f.get("slide_id"),
                "shapes": f.get("shapes", []),
                "message": f.get("message", ""),
                "detail": f,
            })
    except Exception as exc:
        logger.warning("stylecheck failed: %s", exc)

    # 2. figurecheck（重なり・はみ出し・テキスト溢れ）
    try:
        for f in figurecheck.check_presentation(prs):
            issues.append({
                "source": "figurecheck",
                "severity": "warning",
                "code": f.get("code", "figure_issue"),
                "slide_no": f.get("slide_no"),
                "slide_id": f.get("slide_id"),
                "shapes": f.get("shapes", []),
                "message": f.get("message", ""),
                "detail": f,
            })
    except Exception as exc:
        logger.warning("figurecheck failed: %s", exc)

    # 3. 基本品質チェック（空タイトル・文字過多・極小フォント）
    width_pt = prs.slide_width / model.EMU_PER_PT
    mins = fontcheck.min_font_pt(width_pt)
    min_note_pt = float(mins.get("note", 10))
    for i, slide in enumerate(prs.slides, start=1):
        title = _extract_slide_title(slide)
        if not title:
            issues.append({
                "source": "basic",
                "severity": "warning",
                "code": "empty_title",
                "slide_no": i,
                "slide_id": slide.slide_id,
                "shapes": [],
                "message": f"スライド {i} にタイトルがありません。",
            })
        total_chars = 0
        small_shapes: list[int] = []
        for sh in slide.shapes:
            if not sh.has_text_frame:
                continue
            txt = sh.text_frame.text.strip()
            total_chars += len(txt)
            for para in sh.text_frame.paragraphs:
                for run in para.runs:
                    if run.font.size is not None:
                        pt = run.font.size.pt
                        if pt < min_note_pt and sh.shape_id not in small_shapes:
                            small_shapes.append(sh.shape_id)
        if total_chars > 450:
            issues.append({
                "source": "basic",
                "severity": "info",
                "code": "dense_text",
                "slide_no": i,
                "slide_id": slide.slide_id,
                "shapes": [],
                "message": f"スライド {i} のテキスト量が多いです（{total_chars} 文字）。分割または箇条書きの圧縮を検討してください。",
            })
        if small_shapes:
            issues.append({
                "source": "basic",
                "severity": "warning",
                "code": "font_below_minimum",
                "slide_no": i,
                "slide_id": slide.slide_id,
                "shapes": small_shapes,
                "message": f"スライド {i} に最小フォントサイズ ({min_note_pt}pt) 未満のテキストがあります。",
            })

    return {
        "slide_count": len(prs.slides),
        "issue_count": len(issues),
        "issues": issues,
    }
