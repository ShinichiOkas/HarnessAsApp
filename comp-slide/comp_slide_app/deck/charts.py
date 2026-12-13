"""グラフ（仕様 §20.4.6・§20.5 V-1・V-13）の純関数: 検証・作成・更新・状態の読み戻し。

ここは python-pptx と XML だけを触る（`ops`／`OpContext` は知らない。`ops` 側は `chart_ops.py`）。
`model._shape_state` が `read_state` を使うので、`ops` を import しない（循環を避ける）。

- 9 種: `bar`（横棒）・`column`（縦棒）・`line`（マーカー付き）・`pie`・`doughnut`・`area`・`radar`（マーカー付き）・`scatter`・`bubble`
- 積み上げ（`grouping`）は `bar`・`column`・`line`・`area` だけ
- 系列の色は `a:schemeClr`／`a:srgbClr` で明示（`fmt.build_color`）。`line`・`radar` は**線とマーカーの両方**（探針 P3: 線だけ指定するとマーカーは
  既定色のまま）。`scatter` は**マーカーだけ**（python-pptx の散布図は線なし `a:ln/a:noFill`。線に色を足すと点を結ぶ線が出てしまうため）
- `update` はデータを丸ごと置き換える（python-pptx `replace_data`）。置き換えで系列の書式が複製・残留するので、色を一度全部消して
  操作の `color`／`point_colors` から付け直す
"""
from __future__ import annotations

import logging
from typing import Any

from lxml import etree
from pptx.chart.data import BubbleChartData, CategoryChartData, XyChartData
from pptx.enum.chart import XL_CHART_TYPE as XT
from pptx.enum.chart import XL_LEGEND_POSITION
from pptx.oxml.ns import qn

from . import fmt

logger = logging.getLogger("comp_slide_app.deck.charts")

CHART_TYPES = ("bar", "column", "line", "pie", "doughnut", "area", "radar", "scatter", "bubble")
GROUPINGS = ("clustered", "stacked", "percent_stacked")
GROUPING_TYPES = ("bar", "column", "line", "area")
XY_TYPES = ("scatter", "bubble")
POINT_COLOR_TYPES = ("pie", "doughnut", "bar", "column")
LEGENDS = ("none", "bottom", "top", "right", "left")
DATA_LABELS = ("none", "value", "percent", "category")
NO_AXIS_TITLE_TYPES = ("pie", "doughnut", "radar")
MAX_CATEGORIES = 100
MAX_SERIES = 20

_XL_TYPE = {
    ("bar", "clustered"): XT.BAR_CLUSTERED, ("bar", "stacked"): XT.BAR_STACKED, ("bar", "percent_stacked"): XT.BAR_STACKED_100,
    ("column", "clustered"): XT.COLUMN_CLUSTERED, ("column", "stacked"): XT.COLUMN_STACKED,
    ("column", "percent_stacked"): XT.COLUMN_STACKED_100,
    ("line", "clustered"): XT.LINE_MARKERS, ("line", "stacked"): XT.LINE_MARKERS_STACKED,
    ("line", "percent_stacked"): XT.LINE_MARKERS_STACKED_100,
    ("area", "clustered"): XT.AREA, ("area", "stacked"): XT.AREA_STACKED, ("area", "percent_stacked"): XT.AREA_STACKED_100,
    ("pie", None): XT.PIE, ("doughnut", None): XT.DOUGHNUT, ("radar", None): XT.RADAR_MARKERS,
    ("scatter", None): XT.XY_SCATTER, ("bubble", None): XT.BUBBLE,
}
_LEGEND_POS = {"bottom": XL_LEGEND_POSITION.BOTTOM, "top": XL_LEGEND_POSITION.TOP,
               "right": XL_LEGEND_POSITION.RIGHT, "left": XL_LEGEND_POSITION.LEFT}
_LEGEND_FROM_XML = {"b": "bottom", "t": "top", "r": "right", "l": "left", "tr": "right"}
_GROUPING_FROM_XML = {"standard": "clustered", "clustered": "clustered", "stacked": "stacked", "percentStacked": "percent_stacked"}

_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_PLOT_TAGS = {"barChart": "bar", "lineChart": "line", "pieChart": "pie", "doughnutChart": "doughnut",
              "areaChart": "area", "radarChart": "radar", "scatterChart": "scatter", "bubbleChart": "bubble"}


class ChartSpecError(ValueError):
    """グラフの指定が不正（日本語 1 文。直し方を添える）。"""


def default_legend(ctype: str, n_series: int) -> str:
    return "bottom" if n_series >= 2 or ctype in ("pie", "doughnut") else "none"


# ---------------------------------------------------------------------------
# 検証（純関数。返り値は理由か None）
# ---------------------------------------------------------------------------

def _type_forms() -> str:
    return "type は " + "・".join(CHART_TYPES) + " のどれかです"


def check_type(v: Any) -> str | None:
    return None if isinstance(v, str) and v in CHART_TYPES else _type_forms()


def check_grouping(ctype: str, v: Any) -> str | None:
    if v not in GROUPINGS:
        return "grouping は clustered（既定）・stacked・percent_stacked のどれかです"
    if ctype not in GROUPING_TYPES:
        return f"grouping は {'・'.join(GROUPING_TYPES)} だけに指定できます（{ctype} には指定できません）"
    return None


def _check_categories(ctype: str, v: Any) -> str | None:
    if ctype in XY_TYPES:
        return f"{ctype} には categories を指定できません（点は series の values に [x, y{', 大きさ' if ctype == 'bubble' else ''}] で書きます）"
    if not isinstance(v, list) or not (1 <= len(v) <= MAX_CATEGORIES):
        return f"categories は文字列の配列（1〜{MAX_CATEGORIES} 個）です"
    for i, c in enumerate(v):
        if not isinstance(c, str):
            return f"categories[{i}] は文字列です（年などの数も \"2024\" のように文字列で書いてください）"
    return None


def _check_values(ctype: str, values: Any, n_categories: int | None, where: str) -> str | None:
    if ctype in XY_TYPES:
        width = 3 if ctype == "bubble" else 2
        form = "[x, y, 大きさ（正の数）]" if ctype == "bubble" else "[x, y]"
        if not isinstance(values, list) or not values:
            return f"{where}.values は {form} の配列（1 点以上）です"
        for j, pt in enumerate(values):
            if not (isinstance(pt, list) and len(pt) == width and all(fmt.is_num(n) for n in pt)):
                return f"{where}.values[{j}] は数 {width} つの {form} です"
            if ctype == "bubble" and pt[2] <= 0:
                return f"{where}.values[{j}] の大きさ（3 つ目）は 0 より大きい数です"
        return None
    if not isinstance(values, list) or len(values) != n_categories:
        got = len(values) if isinstance(values, list) else "配列ではない"
        return f"{where}.values は categories と同じ個数（{n_categories}）の数か null の配列です（今: {got}）"
    for j, n in enumerate(values):
        if n is not None and not fmt.is_num(n):
            return f"{where}.values[{j}] は数か null です"
    return None


def check_data(ctype: str, grouping: Any, categories: Any, series: Any) -> str | None:
    """type・grouping・categories・series の組み合わせの検証（`add_chart` と `update_chart`＝置き換え後の全体 で共通）。"""
    msg = check_type(ctype)
    if msg:
        return msg
    if grouping is not None:
        msg = check_grouping(ctype, grouping)
        if msg:
            return msg
    n_categories = None
    if ctype in XY_TYPES:
        if categories is not None:
            return _check_categories(ctype, categories)
    else:
        if categories is None:
            return f"{ctype} には categories（文字列の配列）が要ります"
        msg = _check_categories(ctype, categories)
        if msg:
            return msg
        n_categories = len(categories)
    if not isinstance(series, list) or not (1 <= len(series) <= MAX_SERIES):
        return f"series は {{name, values, color?, point_colors?}} の配列（1〜{MAX_SERIES} 個）です"
    if ctype == "pie" and len(series) > 1:
        return "pie は系列を 1 つだけ持てます（複数の系列を重ねるなら doughnut にしてください）"
    for i, s in enumerate(series):
        where = f"series[{i}]"
        if not isinstance(s, dict):
            return f"{where} は {{name, values, color?, point_colors?}} の辞書です"
        extra = set(s) - {"name", "values", "color", "point_colors"}
        if extra:
            return f"{where} に未対応のキー {sorted(extra)} があります（使えるキー: name・values・color・point_colors）"
        if not isinstance(s.get("name"), str):
            return f"{where}.name は系列名の文字列です"
        if "values" not in s:
            return f"{where}.values がありません"
        msg = _check_values(ctype, s["values"], n_categories, where)
        if msg:
            return msg
        if "color" in s:
            msg = fmt.check_color(s["color"], f"{where}.color")
            if msg:
                return msg
        if "point_colors" in s:
            pc = s["point_colors"]
            if ctype not in POINT_COLOR_TYPES:
                return f"point_colors は {'・'.join(POINT_COLOR_TYPES)} だけに指定できます（{ctype} には指定できません。系列ごとの色は color で）"
            if not isinstance(pc, list):
                return f"{where}.point_colors は Color か null の配列です"
            if len(pc) > len(s["values"]):
                return f"{where}.point_colors（{len(pc)} 個）が values（{len(s['values'])} 個）より多いです"
            for j, c in enumerate(pc):
                if c is not None:
                    msg = fmt.check_color(c, f"{where}.point_colors[{j}]")
                    if msg:
                        return msg
    return None


def check_options(ctype: str, *, title: Any = None, legend: Any = None, data_labels: Any = None, axis_titles: Any = None,
                  allow_null_title: bool = False) -> str | None:
    """題・凡例・データラベル・軸題の検証（与えられたものだけ）。`ctype` はグラフの種類。"""
    if title is not None and not isinstance(title, str):
        return "title は文字列です" + ("（null か空文字で題を消せます）" if allow_null_title else "")
    if legend is not None and legend not in LEGENDS:
        return "legend は " + "・".join(LEGENDS) + " のどれかです"
    if data_labels is not None:
        if data_labels not in DATA_LABELS:
            return "data_labels は " + "・".join(DATA_LABELS) + " のどれかです"
        if data_labels == "percent" and ctype not in ("pie", "doughnut"):
            return f"data_labels の percent は pie・doughnut だけです（{ctype} には value か category を）"
    if axis_titles is not None:
        if ctype in NO_AXIS_TITLE_TYPES:
            return f"{ctype} には axis_titles を指定できません（軸がありません・または軸題を持てません）"
        if not isinstance(axis_titles, dict) or set(axis_titles) - {"x", "y"}:
            return "axis_titles は {\"x\"?: 文字列, \"y\"?: 文字列}（分類軸・値軸。scatter・bubble は X 軸・Y 軸）です"
        for k, v in axis_titles.items():
            if not (isinstance(v, str) or (v is None and allow_null_title)):
                return f"axis_titles.{k} は文字列です" + ("（null か空文字で消せます）" if allow_null_title else "")
    return None


# ---------------------------------------------------------------------------
# 作成・更新
# ---------------------------------------------------------------------------

def xl_chart_type(ctype: str, grouping: str | None):
    return _XL_TYPE[(ctype, (grouping or "clustered") if ctype in GROUPING_TYPES else None)]


def build_chart_data(ctype: str, categories: list | None, series: list[dict]):
    if ctype == "scatter":
        cd = XyChartData()
        for s in series:
            ser = cd.add_series(s["name"])
            for x, y in s["values"]:
                ser.add_data_point(x, y)
        return cd
    if ctype == "bubble":
        cd = BubbleChartData()
        for s in series:
            ser = cd.add_series(s["name"])
            for x, y, size in s["values"]:
                ser.add_data_point(x, y, size)
        return cd
    cd = CategoryChartData()
    cd.categories = list(categories)
    for s in series:
        cd.add_series(s["name"], list(s["values"]))
    return cd


def _solid(color: Any):
    sf = etree.Element(qn("a:solidFill"))
    sf.append(fmt.build_color(color))
    return sf


def _reset_series_format(ser_el, ctype: str) -> None:
    """系列の色の書式を消す（`replace_data` が最後の系列の書式を新しい系列へ複製・残すため）。散布図の線なし（`a:ln/a:noFill`）は残す。"""
    for dpt in ser_el.findall(qn("c:dPt")):
        ser_el.remove(dpt)
    sp_pr = ser_el.find(qn("c:spPr"))
    if sp_pr is not None and ctype != "scatter":
        for tag in ("a:noFill", "a:solidFill", "a:gradFill", "a:pattFill", "a:blipFill"):
            for e in sp_pr.findall(qn(tag)):
                sp_pr.remove(e)
        ln = sp_pr.find(qn("a:ln"))
        if ln is not None:
            for tag in ("a:noFill", "a:solidFill", "a:gradFill", "a:pattFill"):
                for e in ln.findall(qn(tag)):
                    ln.remove(e)
            if len(ln) == 0 and not ln.attrib:
                sp_pr.remove(ln)
        if len(sp_pr) == 0:
            ser_el.remove(sp_pr)
    marker = ser_el.find(qn("c:marker"))
    if marker is not None:
        m_sp = marker.find(qn("c:spPr"))
        if m_sp is not None:
            marker.remove(m_sp)
        if len(marker) == 0:
            ser_el.remove(marker)


def _color_marker(series, color: Any) -> None:
    sp_pr = series.marker.format._element.get_or_add_spPr()
    fmt.set_child(sp_pr, _solid(color), fmt.SPPR_ORDER)
    fmt.apply_line(sp_pr, {"color": color}, fmt.SPPR_ORDER)


def _apply_series_color(series, ctype: str, color: Any) -> None:
    if ctype == "scatter":
        _color_marker(series, color)   # 線なしのまま、点だけ色を付ける
    elif ctype in ("line", "radar"):
        fmt.apply_line(series.format._element.get_or_add_spPr(), {"color": color}, fmt.SPPR_ORDER)
        _color_marker(series, color)
    else:
        fmt.set_child(series.format._element.get_or_add_spPr(), _solid(color), fmt.SPPR_ORDER)


def apply_series_colors(chart, ctype: str, series: list[dict], *, reset: bool) -> None:
    for ser, spec in zip(chart.plots[0].series, series):
        if reset:
            _reset_series_format(ser._element, ctype)
        if spec.get("color") is not None:
            _apply_series_color(ser, ctype, spec["color"])
        for j, c in enumerate(spec.get("point_colors") or []):
            if c is not None:
                sp_pr = ser.points[j].format._element.get_or_add_spPr()
                fmt.set_child(sp_pr, _solid(c), fmt.SPPR_ORDER)


def set_title(chart, title: str | None) -> None:
    if title:
        chart.has_title = True
        chart.chart_title.text_frame.text = title
    else:
        chart.has_title = False   # autoTitleDeleted=1（単一系列の自動の題＝系列名を出さない）


def set_legend(chart, legend: str) -> None:
    if legend == "none":
        chart.has_legend = False
        return
    chart.has_legend = True
    chart.legend.position = _LEGEND_POS[legend]
    chart.legend.include_in_layout = False


def _set_scatter_data_labels(plot_el, mode: str) -> None:
    """散布図は python-pptx の `CT_ScatterChart` に `dLbls` が無い（`plot.has_data_labels` が AttributeError）ので XML で書く。"""
    for e in plot_el.findall(qn("c:dLbls")):
        plot_el.remove(e)
    if mode == "none":
        return
    dl = etree.Element(qn("c:dLbls"))
    for tag, on in (("showLegendKey", False), ("showVal", mode == "value"), ("showCatName", mode == "category"),
                    ("showSerName", False), ("showPercent", False), ("showBubbleSize", False)):
        etree.SubElement(dl, qn("c:" + tag)).set("val", "1" if on else "0")
    plot_el.find(qn("c:axId")).addprevious(dl)   # ser* → dLbls → axId+ の順


def set_data_labels(chart, mode: str) -> None:
    plot = chart.plots[0]
    if plot._element.tag == qn("c:scatterChart"):
        _set_scatter_data_labels(plot._element, mode)
        return
    if mode == "none":
        plot.has_data_labels = False
        return
    plot.has_data_labels = True
    dl = plot.data_labels
    dl.show_legend_key = False
    dl.show_value = mode == "value"
    dl.show_percentage = mode == "percent"
    dl.show_category_name = mode == "category"
    dl.show_series_name = False


def set_axis_titles(chart, axis_titles: dict) -> None:
    for key, axis in (("x", "category_axis"), ("y", "value_axis")):
        if key not in axis_titles:
            continue
        ax = getattr(chart, axis)
        text = axis_titles[key]
        if text:
            ax.has_title = True
            ax.axis_title.text_frame.text = text
        else:
            ax.has_title = False


def apply_options(chart, ctype: str, *, title=None, legend=None, data_labels=None, axis_titles=None) -> None:
    """与えられたものだけを当てる（`None` は変えない。題を消すときは呼び出し側が `set_title(chart, None)`）。"""
    if title is not None:
        set_title(chart, title)
    if legend is not None:
        set_legend(chart, legend)
    if data_labels is not None:
        set_data_labels(chart, data_labels)
    if axis_titles:
        set_axis_titles(chart, axis_titles)


# ---------------------------------------------------------------------------
# 状態の読み戻し（`add_chart` と同じ形。そのまま書き戻せる）
# ---------------------------------------------------------------------------

def _plot_element(chart_space):
    plot_area = chart_space.find(_C + "chart/" + _C + "plotArea")
    if plot_area is None:
        return None
    plots = [c for c in plot_area if isinstance(c.tag, str) and etree.QName(c).localname.endswith("Chart")]
    return plots[0] if len(plots) == 1 and etree.QName(plots[0]).localname in _PLOT_TAGS else None


def kind_of(chart_space) -> tuple[str, str | None] | None:
    """(type, grouping|None)。扱えない種類（3D・複合・株価など）は None。"""
    plot = _plot_element(chart_space)
    if plot is None:
        return None
    local = etree.QName(plot).localname
    ctype = _PLOT_TAGS[local]
    if local == "barChart":
        bar_dir = plot.find(_C + "barDir")
        ctype = "bar" if bar_dir is not None and bar_dir.get("val") == "bar" else "column"
    if ctype in GROUPING_TYPES:
        g = plot.find(_C + "grouping")
        return ctype, _GROUPING_FROM_XML.get(g.get("val") if g is not None else "standard", "clustered")
    return ctype, None


def _num(text: str | None):
    if text is None:
        return None
    try:
        f = float(text)
    except ValueError:
        return None
    return int(f) if f.is_integer() else f


def _pts(parent) -> list[str | None]:
    """`c:cat`／`c:val` 等の下の `c:pt` を idx 順に（`c:ptCount` 個。欠けた点は None）。"""
    if parent is None:
        return []
    count_el = parent.find(".//" + _C + "ptCount")
    pts = {int(p.get("idx")): (p.findtext(_C + "v")) for p in parent.iter(_C + "pt")}
    n = int(count_el.get("val")) if count_el is not None else (max(pts) + 1 if pts else 0)
    return [pts.get(i) for i in range(n)]


def _color_of(el) -> Any:
    if el is None:
        return None
    sf = el.find(qn("a:solidFill"))
    rc = fmt.read_color(sf) if sf is not None else None
    return rc[0] if rc is not None else None


def _series_color(ser_el, ctype: str) -> Any:
    if ctype == "scatter":
        return _color_of(ser_el.find(qn("c:marker") + "/" + qn("c:spPr")))
    sp_pr = ser_el.find(qn("c:spPr"))
    if sp_pr is None:
        return None
    if ctype in ("line", "radar"):
        return _color_of(sp_pr.find(qn("a:ln")))
    return _color_of(sp_pr)


def _point_colors(ser_el) -> list:
    out: dict[int, Any] = {}
    for dpt in ser_el.findall(qn("c:dPt")):
        idx = dpt.find(qn("c:idx"))
        c = _color_of(dpt.find(qn("c:spPr")))
        if idx is not None and c is not None:
            out[int(idx.get("val"))] = c
    return [out.get(i) for i in range(max(out) + 1)] if out else []


def _text_of(title_el) -> str | None:
    if title_el is None:
        return None
    text = "".join(t.text or "" for t in title_el.iter(qn("a:t")))
    return text or None


def read_state(shape) -> dict | None:
    """comp-slide が作ったグラフの状態（`add_chart` の形）。扱えない種類は None。"""
    cs = shape.chart._chartSpace
    kind = kind_of(cs)
    if kind is None:
        return None
    ctype, grouping = kind
    plot = _plot_element(cs)
    sers = plot.findall(_C + "ser")
    d: dict = {"type": ctype}
    if grouping is not None:
        d["grouping"] = grouping
    series = []
    for ser in sers:
        name = ser.findtext(_C + "tx//" + _C + "v") or ""
        s: dict = {"name": name}
        if ctype == "scatter":
            xs, ys = _pts(ser.find(_C + "xVal")), _pts(ser.find(_C + "yVal"))
            s["values"] = [[_num(x), _num(y)] for x, y in zip(xs, ys)]
        elif ctype == "bubble":
            xs, ys, zs = (_pts(ser.find(_C + t)) for t in ("xVal", "yVal", "bubbleSize"))
            s["values"] = [[_num(x), _num(y), _num(z)] for x, y, z in zip(xs, ys, zs)]
        else:
            s["values"] = [_num(v) for v in _pts(ser.find(_C + "val"))]
        color = _series_color(ser, ctype)
        if color is not None:
            s["color"] = color
        if ctype in POINT_COLOR_TYPES:
            pc = _point_colors(ser)
            if pc:
                s["point_colors"] = pc
        series.append(s)
    if ctype not in XY_TYPES and sers:
        d["categories"] = [c if c is not None else "" for c in _pts(sers[0].find(_C + "cat"))]
    d["series"] = series
    chart_el = cs.find(_C + "chart")
    title = _text_of(chart_el.find(_C + "title")) if chart_el is not None else None
    if title:
        d["title"] = title
    legend = chart_el.find(_C + "legend") if chart_el is not None else None
    if legend is None:
        d["legend"] = "none"
    else:
        pos = legend.find(_C + "legendPos")
        d["legend"] = _LEGEND_FROM_XML.get(pos.get("val") if pos is not None else "r", "right")
    d["data_labels"] = _read_data_labels(plot)
    axis_titles = _read_axis_titles(cs, ctype)
    if axis_titles:
        d["axis_titles"] = axis_titles
    return d


def _flag(dlbls, tag: str) -> bool:
    el = dlbls.find(_C + tag)
    return el is not None and el.get("val") in ("1", "true")


def _read_data_labels(plot) -> str:
    dl = plot.find(_C + "dLbls")
    if dl is None:
        return "none"
    if _flag(dl, "showPercent"):
        return "percent"
    if _flag(dl, "showCatName"):
        return "category"
    if _flag(dl, "showVal"):
        return "value"
    return "none"


def _read_axis_titles(cs, ctype: str) -> dict:
    if ctype in NO_AXIS_TITLE_TYPES:
        return {}
    plot_area = cs.find(_C + "chart/" + _C + "plotArea")
    axes = [a for a in plot_area if etree.QName(a).localname in ("catAx", "valAx", "dateAx")]
    out: dict = {}
    if not axes:
        return out
    x_axis = axes[0]
    y_axis = axes[1] if len(axes) > 1 else None
    for key, ax in (("x", x_axis), ("y", y_axis)):
        if ax is None:
            continue
        t = _text_of(ax.find(_C + "title"))
        if t:
            out[key] = t
    return out
