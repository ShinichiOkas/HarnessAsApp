"""グラフの操作 `add_chart`・`update_chart`（仕様 §20.4.6・§20.5 V-1・V-13）。

`ops.py` の末尾から import され、`register_action` で登録する（`visual_ops.py` と同じ作法）。検証・作成・読み戻しの本体は
`charts.py`（純関数）。ここは宛先の解決・保護要素の判定・`OperationError` への変換だけ。

- 作ったグラフの名前は `comp-chart <shape_id>`（V-1。人間のグラフと見分ける。LLM が名前を書く経路は無い）
- `update_chart` は **comp-slide が作ったグラフだけ**（人間のグラフは保護要素＝拒否）。種類・積み上げは変えられない
- `update_chart` はグラフを動かさない（位置・大きさを変えるのは `move_shape`。そちらが `_geometry_changed` を呼ぶ）
"""
from __future__ import annotations

import logging

from . import charts
from .model import shape_kind
from .ops import (
    OperationError,
    _check_box,
    _ensure_unprotected,
    _register_ref,
    register_action,
)

logger = logging.getLogger("comp_slide_app.deck.chart_ops")

UPDATE_KEYS = ("categories", "series", "title", "legend", "data_labels", "axis_titles")
WARNING_SERIES_REMOVED = "chart_series_removed"
CHANGE_TYPE_REASON = "グラフの種類（type・grouping）は変えられません。種類を変えるには delete_shape して add_chart し直してください"


# ---------------------------------------------------------------------------
# ① 形の検証
# ---------------------------------------------------------------------------

def _no_nulls(op: dict, keys: tuple[str, ...]) -> str | None:
    for k in keys:
        if k in op and op[k] is None:
            return f"{k} に null は指定できません（使わないなら書かないでください）"
    return None


def _check_add_chart(op: dict) -> str | None:
    msg = _check_box(op["box"])
    if msg:
        return msg
    msg = _no_nulls(op, ("grouping", "categories", "title", "legend", "data_labels", "axis_titles"))
    if msg:
        return msg
    ctype = op["type"]
    msg = charts.check_type(ctype)
    if msg:
        return msg
    if "grouping" in op:
        msg = charts.check_grouping(ctype, op["grouping"])
        if msg:
            return msg
    msg = charts.check_data(ctype, None, op.get("categories"), op["series"])
    if msg:
        return msg
    return charts.check_options(ctype, title=op.get("title"), legend=op.get("legend"),
                                data_labels=op.get("data_labels"), axis_titles=op.get("axis_titles"))


def _check_update_chart(op: dict) -> str | None:
    if "type" in op or "grouping" in op:
        return CHANGE_TYPE_REASON
    if not (set(UPDATE_KEYS) & set(op)):
        return "update_chart は " + "・".join(UPDATE_KEYS) + " のどれか 1 つ以上が要ります"
    # 種類はグラフの実物を見るまで分からないので、ここでは値の形だけ（個別の型との整合は適用時に検べる）
    if "categories" in op:
        msg = charts._check_categories("column", op["categories"])
        if msg:
            return msg
    if "series" in op and not (isinstance(op["series"], list) and op["series"]):
        return f"series は {{name, values, color?, point_colors?}} の配列（1〜{charts.MAX_SERIES} 個）です"
    for k, allowed in (("legend", charts.LEGENDS), ("data_labels", charts.DATA_LABELS)):
        if k in op and op[k] not in allowed:
            return f"{k} は " + "・".join(allowed) + " のどれかです"
    if "title" in op and op["title"] is not None and not isinstance(op["title"], str):
        return "title は文字列です（null か空文字で題を消せます）"
    if "axis_titles" in op:
        at = op["axis_titles"]
        if not isinstance(at, dict) or set(at) - {"x", "y"} or any(not (v is None or isinstance(v, str)) for v in at.values()):
            return "axis_titles は {\"x\"?: 文字列, \"y\"?: 文字列}（null か空文字で消せます）です"
    return None


# ---------------------------------------------------------------------------
# ② 適用
# ---------------------------------------------------------------------------

def _op_add_chart(ctx, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    ctype = op["type"]
    series = op["series"]
    left, top, width, height = ctx.emu(op["box"])
    try:
        data = charts.build_chart_data(ctype, op.get("categories"), series)
        gf = slide.shapes.add_chart(charts.xl_chart_type(ctype, op.get("grouping")), left, top, width, height, data)
        gf.name = f"comp-chart {gf.shape_id}"
        chart = gf.chart
        charts.apply_series_colors(chart, ctype, series, reset=False)
        charts.set_title(chart, op.get("title"))
        charts.set_legend(chart, op.get("legend") or charts.default_legend(ctype, len(series)))
        charts.set_data_labels(chart, op.get("data_labels", "none"))
        charts.set_axis_titles(chart, op.get("axis_titles") or {})
    except OperationError:
        raise
    except Exception as exc:   # python-pptx が受け付けなかった（想定外の値）。配列全体が拒否されるので理由とログを残す
        logger.warning("add_chart: グラフを作れませんでした（type=%s）: %s: %s", ctype, type(exc).__name__, exc)
        raise OperationError(f"グラフを作れませんでした（{type(exc).__name__}: {exc}）。type・categories・series の値を見直してください") from exc
    _register_ref(ctx, op, slide, gf)


def _removed_series(cur: dict, op: dict) -> list[str]:
    """`series` の全置換で消える系列の名前。今より少ない数を渡したときだけ（同数以上は []）。名前で突き合わせ、突き合わせで
    決まらないとき（名前を変えて減らした）は今の系列の末尾（超過分）を消えるものとする。"""
    old = [str(s.get("name", "")) for s in cur.get("series") or []]
    new = [str(s.get("name", "")) for s in op["series"] if isinstance(s, dict)]
    if len(new) >= len(old):
        return []
    gone = [n for n in old if n not in new]
    return gone if gone else old[len(new):]


def _op_update_chart(ctx, op: dict) -> None:
    slide = ctx.find_slide(op["slide"])
    shape = ctx.find_shape(slide, {"shape": op["shape"]}, children=True)
    _ensure_unprotected(shape, "更新")   # 人間が作ったグラフは保護要素（PowerPoint で直接直す）
    kind = shape_kind(shape)
    if kind != "chart":
        raise OperationError(f"図形 {shape.shape_id}（{kind}）はグラフではありません（update_chart はグラフだけ）")
    try:
        cur = charts.read_state(shape)
    except Exception as exc:
        logger.warning("update_chart: グラフ %s を読めませんでした: %s: %s", shape.shape_id, type(exc).__name__, exc)
        cur = None
    if cur is None:
        raise OperationError(
            f"グラフ {shape.shape_id} の種類は update_chart で扱えません（3D・複合グラフなど。delete_shape して add_chart し直してください）"
        )
    ctype = cur["type"]
    data_changed = "categories" in op or "series" in op
    categories = series = None
    if data_changed:
        categories = op["categories"] if "categories" in op else cur.get("categories")
        series = op["series"] if "series" in op else cur["series"]
        msg = charts.check_data(ctype, None, categories, series)
        if msg:
            if "series" not in op:
                msg += "（categories だけを変えるときは個数を変えられません。個数を変えるなら series も一緒に書いてください）"
            raise OperationError(msg)
    msg = charts.check_options(ctype, title=op.get("title"), legend=op.get("legend"), data_labels=op.get("data_labels"),
                               axis_titles=op.get("axis_titles"), allow_null_title=True)
    if msg:
        raise OperationError(msg)
    removed = _removed_series(cur, op) if "series" in op else []
    chart = shape.chart
    try:
        if data_changed:
            chart.replace_data(charts.build_chart_data(ctype, categories, series))
            charts.apply_series_colors(chart, ctype, series, reset=True)
        if "title" in op:
            charts.set_title(chart, op["title"])
        charts.apply_options(chart, ctype, legend=op.get("legend"), data_labels=op.get("data_labels"),
                             axis_titles=op.get("axis_titles"))
    except Exception as exc:
        logger.warning("update_chart: グラフ %s を更新できませんでした: %s: %s", shape.shape_id, type(exc).__name__, exc)
        raise OperationError(f"グラフ {shape.shape_id} を更新できませんでした（{type(exc).__name__}: {exc}）") from exc
    if removed:   # series は全置換。今より少ない系列を渡すと残りは消える。拒否はせず、消えたことを知らせる（黙って消さない）
        msg = (f"グラフ {shape.shape_id} の系列 {'・'.join(removed)} が消えました（series は全置換で、今の {len(cur['series'])} 系列より少ない "
               f"{len(op['series'])} 系列を渡したため）。残したい系列は series に含めて書き直してください")
        logger.info("chart_series_removed: %s", msg)
        ctx.warnings.append({"code": WARNING_SERIES_REMOVED, "message": msg, "shape": shape.shape_id, "removed": removed})


# ---------------------------------------------------------------------------
# 登録
# ---------------------------------------------------------------------------

_MAKES = {"ref"}

register_action("add_chart", {"slide", "box", "type", "series"},
                {"grouping", "categories", "title", "legend", "data_labels", "axis_titles"} | _MAKES,
                check=_check_add_chart, apply=_op_add_chart)
register_action("update_chart", {"slide", "shape"}, {"type", "grouping"} | set(UPDATE_KEYS),
                check=_check_update_chart, apply=_op_update_chart)
