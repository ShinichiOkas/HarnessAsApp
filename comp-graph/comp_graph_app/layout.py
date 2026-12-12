"""自動整列（Sugiyama 階層レイアウト）—— web/graph-layout.js と座標完全一致の Python 実装。

盤にも SDK にも依存しない純関数群:
- `compute_layout(graph, options)` … JS 版 `CompLayout.computeLayout` と同一アルゴリズム・同一擬似乱数列（mulberry32）
- `estimate_size(node)` … ノードの寸法推定（カード・枠・文書・ラベル行数に対応）
- `layout_ops(doc, direction, scope)` … 盤の図から `move_nodes` op を生成
"""

from __future__ import annotations

import logging
import math
from typing import Any

log = logging.getLogger("comp_graph.layout")

DEFAULTS: dict[str, Any] = {
    "direction": "LR",      # "LR"（左→右）または "TB"（上→下）
    "nodeSep": 48,          # 同じ段の中でノード同士を離す最小間隔（cross 軸）
    "rankSep": 120,         # 段と段の間隔（rank 軸）
    "componentSep": 90,     # 非連結成分どうしの間隔
    "restarts": 8,          # 交差削減の初期順序を変えた試行回数
    "iterations": 8,        # 1試行あたりの上下スイープ回数
    "coordIterations": 10,  # 座標決定のスイープ回数
    "dummyExtent": None,    # 段をまたぐ辺に空ける「通り道」の幅（None=ノード寸法から自動）
    "seed": 0x5EED,
}

DIRECTIONS = ("LR", "TB")
SCOPE_ALL = "all"

CARD_WIDTH = 260
CARD_MIN_HEIGHT = 60
CARD_LINE_HEIGHT = 20
CARD_CHARS_PER_LINE = 22
CARD_DESC_LINES_MAX = 8
PLAIN_MIN_WIDTH = 70
PLAIN_CHAR_WIDTH = 12
PLAIN_PAD_WIDTH = 24
PLAIN_HEIGHT = 44
PLAIN_LINE_HEIGHT = 20
FRAME_DEFAULT_WIDTH = 320
FRAME_DEFAULT_HEIGHT = 200
DOCUMENT_MIN_WIDTH = 110
DOCUMENT_MIN_HEIGHT = 80

_M32 = 0xFFFFFFFF


def _js_round(v: float) -> int:
    """`Math.round`: .5 は +∞ 側へ（Python の round は偶数丸めのため JS と揃える）。"""
    return math.floor(v + 0.5)


def _imul(a: int, b: int) -> int:
    return ((a & _M32) * (b & _M32)) & _M32


def mulberry32(seed: int):
    """決定的な擬似乱数（JS の `mulberry32` と同じ列を返す）。"""
    state = [seed & _M32]

    def rnd() -> float:
        a = (state[0] + 0x6D2B79F5) & _M32
        state[0] = a
        t = _imul(a ^ (a >> 15), 1 | a)
        t = ((t + _imul(t ^ (t >> 7), 61 | t)) ^ t) & _M32
        return ((t ^ (t >> 14)) & _M32) / 4294967296

    return rnd


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    m = len(s) >> 1
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def _shuffle(arr: list, rnd) -> list:
    for i in range(len(arr) - 1, 0, -1):
        j = math.floor(rnd() * (i + 1))
        arr[i], arr[j] = arr[j], arr[i]
    return arr


# ---- 1. 閉路除去 ---------------------------------------------------------------


def _greedy_order(ids: list[str], links: list[dict]) -> list[str]:
    """greedy-FAS（Eades–Lin–Smyth）。JS 版と 1 行ずつ一致させてある。"""
    alive = {i: True for i in ids}
    out_adj: dict[str, list] = {i: [] for i in ids}
    in_adj: dict[str, list] = {i: [] for i in ids}
    out_deg = {i: 0 for i in ids}
    in_deg = {i: 0 for i in ids}
    for e in links:
        out_adj[e["from"]].append(e)
        in_adj[e["to"]].append(e)
        out_deg[e["from"]] += e["weight"]
        in_deg[e["to"]] += e["weight"]

    alive_count = [len(ids)]

    def remove(i: str) -> None:
        alive[i] = False
        alive_count[0] -= 1
        for e in out_adj[i]:
            if alive[e["to"]]:
                in_deg[e["to"]] -= e["weight"]
        for e in in_adj[i]:
            if alive[e["from"]]:
                out_deg[e["from"]] -= e["weight"]

    s1: list[str] = []
    s2: list[str] = []
    while alive_count[0] > 0:
        moved = True
        while moved:
            moved = False
            for i in ids:
                if alive[i] and out_deg[i] == 0:
                    remove(i)
                    s2.insert(0, i)
                    moved = True
            for i in ids:
                if alive[i] and in_deg[i] == 0:
                    remove(i)
                    s1.append(i)
                    moved = True
        if alive_count[0] == 0:
            break
        best = None
        best_val = -math.inf
        for i in ids:
            if not alive[i]:
                continue
            v = out_deg[i] - in_deg[i]
            if v > best_val:
                best_val = v
                best = i
        remove(best)  # type: ignore[arg-type]
        s1.append(best)  # type: ignore[arg-type]
    return s1 + s2


# ---- 2. 段の割当 ---------------------------------------------------------------


def _assign_ranks(ids: list[str], dag: list[dict]) -> dict[str, int]:
    rank = {i: 0 for i in ids}
    indeg = {i: 0 for i in ids}
    out_adj: dict[str, list] = {i: [] for i in ids}
    in_adj: dict[str, list] = {i: [] for i in ids}
    for e in dag:
        out_adj[e["from"]].append(e)
        in_adj[e["to"]].append(e)
        indeg[e["to"]] += 1

    queue = [i for i in ids if indeg[i] == 0]
    topo: list[str] = []
    left = dict(indeg)
    qi = 0
    while qi < len(queue):
        u = queue[qi]
        qi += 1
        topo.append(u)
        for e in out_adj[u]:
            w = e["to"]
            left[w] -= 1
            if left[w] == 0:
                queue.append(w)

    for n in topo:
        for e in out_adj[n]:
            t = e["to"]
            if rank[t] < rank[n] + 1:
                rank[t] = rank[n] + 1

    for p in range(4):
        order = list(reversed(topo)) if p % 2 == 0 else topo
        for v in order:
            lo = 0
            hi = math.inf
            in_w = 0
            out_w = 0
            for e in in_adj[v]:
                lo = max(lo, rank[e["from"]] + 1)
                in_w += e["weight"]
            for e in out_adj[v]:
                hi = min(hi, rank[e["to"]] - 1)
                out_w += e["weight"]
            if hi == math.inf:
                hi = lo
            if hi < lo:
                hi = lo
            rank[v] = int(hi if out_w > in_w else lo)

    min_rank = min(rank[i] for i in ids)
    for i in ids:
        rank[i] -= min_rank
    return rank


# ---- 3. 交差削減 ---------------------------------------------------------------


def _reindex(layers: list[list[str]], pos: dict[str, int]) -> None:
    for layer in layers:
        for i, k in enumerate(layer):
            pos[k] = i


def _total_crossings(layer_links: list[list[dict]], pos: dict[str, int]) -> int:
    total = 0
    for links in layer_links:
        n = len(links)
        for i in range(n):
            a = links[i]
            for j in range(i + 1, n):
                b = links[j]
                if (pos[a["u"]] - pos[b["u"]]) * (pos[a["v"]] - pos[b["v"]]) < 0:
                    total += a["weight"] * b["weight"]
    return total


def _wmedian(layers: list[list[str]], up: dict, down: dict, downward: bool, pos: dict[str, int]) -> None:
    if downward:
        rng = list(range(1, len(layers)))
    else:
        rng = list(range(len(layers) - 2, -1, -1))
    for r in rng:
        adj = up if downward else down
        entries = []
        for i, key in enumerate(layers[r]):
            vals = [pos[k] for k in adj.get(key, []) if k in pos]
            entries.append({"key": key, "idx": i, "med": _median(vals)})
        fixed_slots = [i for i, e in enumerate(entries) if e["med"] is None]
        movable = sorted((e for e in entries if e["med"] is not None), key=lambda e: (e["med"], e["idx"]))
        out: list[str | None] = [None] * len(entries)
        for i in fixed_slots:
            out[i] = entries[i]["key"]
        m = 0
        for i in range(len(out)):
            if out[i] is None:
                out[i] = movable[m]["key"]
                m += 1
        layers[r] = out  # type: ignore[assignment]
        for i, k in enumerate(out):
            pos[k] = i  # type: ignore[index]


def _pair_cross(av: list | None, aw: list | None, pos: dict[str, int]) -> int:
    if not av or not aw:
        return 0
    c = 0
    for a in av:
        pv = pos[a]
        for b in aw:
            if pos[b] < pv:
                c += 1
    return c


def _transpose(layers: list[list[str]], up: dict, down: dict, pos: dict[str, int]) -> None:
    improved = True
    guard = 0
    while improved and guard < 8:
        guard += 1
        improved = False
        for layer in layers:
            for i in range(len(layer) - 1):
                v, w = layer[i], layer[i + 1]
                cvw = _pair_cross(up.get(v), up.get(w), pos) + _pair_cross(down.get(v), down.get(w), pos)
                cwv = _pair_cross(up.get(w), up.get(v), pos) + _pair_cross(down.get(w), down.get(v), pos)
                if cwv < cvw:
                    layer[i] = w
                    layer[i + 1] = v
                    pos[w] = i
                    pos[v] = i + 1
                    improved = True


# ---- 4. 座標決定（優先度法）---------------------------------------------------


def _shift_toward(layer: list[dict], i: int, target: float, sep: float) -> None:
    delta = target - layer[i]["pos"]
    if abs(delta) < 0.01:
        return
    p = layer[i]["prio"]
    budget = 0.0
    n = len(layer)
    if delta > 0:
        j = i + 1
        while j < n:
            gap = (layer[j]["pos"] - layer[j]["ext"] / 2) - (layer[j - 1]["pos"] + layer[j - 1]["ext"] / 2) - sep
            budget += max(0, gap)
            if layer[j]["prio"] >= p:
                break
            j += 1
        if j >= n:
            budget = math.inf
        delta = min(delta, budget)
        if delta <= 0.01:
            return
        layer[i]["pos"] += delta
        for j in range(i + 1, n):
            need = layer[j - 1]["pos"] + layer[j - 1]["ext"] / 2 + sep + layer[j]["ext"] / 2
            if layer[j]["pos"] < need:
                layer[j]["pos"] = need
            else:
                break
    else:
        j = i - 1
        while j >= 0:
            gap = (layer[j + 1]["pos"] - layer[j + 1]["ext"] / 2) - (layer[j]["pos"] + layer[j]["ext"] / 2) - sep
            budget += max(0, gap)
            if layer[j]["prio"] >= p:
                break
            j -= 1
        if j < 0:
            budget = math.inf
        delta = max(delta, -budget)
        if delta >= -0.01:
            return
        layer[i]["pos"] += delta
        for j in range(i - 1, -1, -1):
            limit = layer[j + 1]["pos"] - layer[j + 1]["ext"] / 2 - sep - layer[j]["ext"] / 2
            if layer[j]["pos"] > limit:
                layer[j]["pos"] = limit
            else:
                break


def _assign_cross(layers, layer_links, up, down, vert, opts) -> dict[str, float]:
    slots: list[list[dict]] = []
    for layer in layers:
        run = 0.0
        row = []
        for key in layer:
            v = vert[key]
            run += v["crossExt"] / 2
            prio = (1 + len(up.get(key, [])) + len(down.get(key, []))) if v["real"] else 1e6
            row.append({"key": key, "pos": run, "ext": v["crossExt"], "prio": prio})
            run += v["crossExt"] / 2 + opts["nodeSep"]
        slots.append(row)

    index = {}
    for r, row in enumerate(slots):
        for i, s in enumerate(row):
            index[s["key"]] = (r, i)

    def pos_of(key: str) -> float:
        r, i = index[key]
        return slots[r][i]["pos"]

    def snapshot() -> dict[str, float]:
        return {s["key"]: s["pos"] for row in slots for s in row}

    def cost() -> float:
        c = 0.0
        for a in range(len(layers) - 1):
            for lk in layer_links[a]:
                c += lk["weight"] * abs(pos_of(lk["u"]) - pos_of(lk["v"]))
        return c

    best = snapshot()
    best_cost = cost()
    for p in range(opts["coordIterations"]):
        downward = p % 2 == 0
        if downward:
            order = list(range(1, len(layers)))
        else:
            order = list(range(len(layers) - 2, -1, -1))
        for r in order:
            adj = up if downward else down
            row = slots[r]
            desired = []
            for s in row:
                vals = []
                for nb in adj.get(s["key"], []):
                    ix = index.get(nb)
                    if ix:
                        vals.append(slots[ix[0]][ix[1]]["pos"])
                desired.append(_median(vals))
            by_prio = sorted(range(len(row)), key=lambda i: (-row[i]["prio"], i))
            for idx in by_prio:
                if desired[idx] is None:
                    continue
                _shift_toward(row, idx, desired[idx], opts["nodeSep"])
        c2 = cost()
        if c2 < best_cost:
            best_cost = c2
            best = snapshot()
    return best


# ---- 連結成分ごとのレイアウト --------------------------------------------------


def _layout_component(comp_ids: list[str], comp_links: list[dict], sizes: dict, opts: dict) -> dict:
    if len(comp_ids) == 1:
        only = comp_ids[0]
        sz = sizes[only]
        return {
            "positions": {only: {"rank": 0, "cross": 0}},
            "crossings": 0,
            "ranks": {only: 0},
            "reversedCount": 0,
            "extent": {"rankMin": -sz["rankExt"] / 2, "rankMax": sz["rankExt"] / 2,
                       "crossMin": -sz["crossExt"] / 2, "crossMax": sz["crossExt"] / 2},
        }

    order = _greedy_order(comp_ids, comp_links)
    seq = {k: i for i, k in enumerate(order)}
    dag: list[dict] = []
    reversed_count = 0
    for e in comp_links:
        if seq[e["from"]] > seq[e["to"]]:
            dag.append({"from": e["to"], "to": e["from"], "weight": e["weight"]})
            reversed_count += 1
        else:
            dag.append(e)

    rank = _assign_ranks(comp_ids, dag)
    max_rank = max(rank[i] for i in comp_ids)

    vert: dict[str, dict] = {}
    layers: list[list[str]] = [[] for _ in range(max_rank + 1)]
    for i in comp_ids:
        vert[i] = {"key": i, "real": True, "id": i, "rank": rank[i],
                   "rankExt": sizes[i]["rankExt"], "crossExt": sizes[i]["crossExt"]}
        layers[rank[i]].append(i)
    layer_links: list[list[dict]] = [[] for _ in range(max_rank)]
    dummy_seq = 0
    for d in dag:
        r0, r1 = rank[d["from"]], rank[d["to"]]
        if r1 == r0:
            continue
        if r1 - r0 == 1:
            layer_links[r0].append({"u": d["from"], "v": d["to"], "weight": d["weight"]})
            continue
        prev = d["from"]
        for r in range(r0 + 1, r1):
            dk = f" d{dummy_seq}"
            dummy_seq += 1
            vert[dk] = {"key": dk, "real": False, "rank": r, "rankExt": 0, "crossExt": opts["dummyExtent"]}
            layers[r].append(dk)
            layer_links[r - 1].append({"u": prev, "v": dk, "weight": d["weight"]})
            prev = dk
        layer_links[r1 - 1].append({"u": prev, "v": d["to"], "weight": d["weight"]})

    up: dict[str, list[str]] = {}
    down: dict[str, list[str]] = {}
    for links in layer_links:
        for lk in links:
            for _ in range(min(lk["weight"], 8)):
                down.setdefault(lk["u"], []).append(lk["v"])
                up.setdefault(lk["v"], []).append(lk["u"])

    rnd = mulberry32(opts["seed"])
    baseline = [list(layer) for layer in layers]
    best_layers = None
    best_cross = math.inf
    pos: dict[str, int] = {}
    for trial in range(max(1, opts["restarts"])):
        cur = [list(layer) for layer in baseline]
        if trial > 0:
            for layer in cur:
                _shuffle(layer, rnd)
        _reindex(cur, pos)
        local_best = [list(layer) for layer in cur]
        local_cross = _total_crossings(layer_links, pos)
        for it in range(opts["iterations"]):
            _wmedian(cur, up, down, it % 2 == 0, pos)
            _transpose(cur, up, down, pos)
            c = _total_crossings(layer_links, pos)
            if c < local_cross:
                local_cross = c
                local_best = [list(layer) for layer in cur]
        if local_cross < best_cross:
            best_cross = local_cross
            best_layers = local_best
        if best_cross == 0:
            break
    layers = best_layers  # type: ignore[assignment]

    cross_pos = _assign_cross(layers, layer_links, up, down, vert, opts)

    rank_pos: list[float] = []
    acc = 0.0
    for i, layer in enumerate(layers):
        max_ext = 0
        for k in layer:
            max_ext = max(max_ext, vert[k]["rankExt"])
        if i == 0:
            acc = max_ext / 2
        else:
            acc += opts["rankSep"] + max_ext / 2
        rank_pos.append(acc)
        acc += max_ext / 2

    positions: dict[str, dict] = {}
    ranks: dict[str, int] = {}
    rank_min = math.inf
    rank_max = -math.inf
    cross_min = math.inf
    cross_max = -math.inf
    for nid in comp_ids:
        rk = vert[nid]["rank"]
        positions[nid] = {"rank": rank_pos[rk], "cross": cross_pos[nid]}
        ranks[nid] = rk
        rank_min = min(rank_min, rank_pos[rk] - sizes[nid]["rankExt"] / 2)
        rank_max = max(rank_max, rank_pos[rk] + sizes[nid]["rankExt"] / 2)
        cross_min = min(cross_min, cross_pos[nid] - sizes[nid]["crossExt"] / 2)
        cross_max = max(cross_max, cross_pos[nid] + sizes[nid]["crossExt"] / 2)

    return {
        "positions": positions,
        "crossings": best_cross,
        "ranks": ranks,
        "reversedCount": reversed_count,
        "extent": {"rankMin": rank_min, "rankMax": rank_max, "crossMin": cross_min, "crossMax": cross_max},
    }


# ---- 入口 ----------------------------------------------------------------------


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _pos_size(v: Any, default: float) -> float:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 else default


def compute_layout(graph: dict[str, Any] | None, options: dict[str, Any] | None = None) -> dict[str, Any]:
    """`graph = {"nodes": [{id, width, height}], "edges": [{from, to}]}` → 配置。"""
    opts = dict(DEFAULTS)
    if options:
        for k, v in options.items():
            if v is not None:
                opts[k] = v

    raw_nodes = (graph or {}).get("nodes") or []
    raw_edges = (graph or {}).get("edges") or []
    vertical = opts["direction"] == "TB"

    ids: list[str] = []
    sizes: dict[str, dict] = {}
    for n in raw_nodes:
        if not isinstance(n, dict) or n.get("id") is None:
            continue
        nid = str(n["id"])
        if nid in sizes:
            continue
        w = _pos_size(n.get("width"), 140)
        h = _pos_size(n.get("height"), 44)
        sizes[nid] = {"rankExt": h, "crossExt": w} if vertical else {"rankExt": w, "crossExt": h}
        ids.append(nid)
    if not ids:
        return {"positions": {}, "crossings": 0, "ranks": {}, "reversedEdges": 0, "components": 0}

    if (not options or options.get("restarts") is None) and len(ids) > 250:
        opts["restarts"] = 4

    if not opts["dummyExtent"]:
        exts = sorted(sizes[i]["crossExt"] for i in ids)
        opts["dummyExtent"] = max(48, min(160, _js_round(exts[len(exts) >> 1] * 0.9)))

    bucket: dict[str, dict] = {}
    links: list[dict] = []
    for e in raw_edges:
        if not isinstance(e, dict):
            continue
        f, t = str(e.get("from")), str(e.get("to"))
        if f not in sizes or t not in sizes or f == t:
            continue
        k = f + " " + t
        if k in bucket:
            bucket[k]["weight"] += 1
            continue
        bucket[k] = {"from": f, "to": t, "weight": 1}
        links.append(bucket[k])

    adj: dict[str, list[str]] = {i: [] for i in ids}
    for lk in links:
        adj[lk["from"]].append(lk["to"])
        adj[lk["to"]].append(lk["from"])
    seen: set[str] = set()
    comps: list[list[str]] = []
    for i in ids:
        if i in seen:
            continue
        stack = [i]
        comp: list[str] = []
        seen.add(i)
        while stack:
            u = stack.pop()
            comp.append(u)
            for w in adj[u]:
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        comp.sort()
        comps.append(comp)

    comp_of = {nid: ci for ci, comp in enumerate(comps) for nid in comp}
    links_of: dict[int, list[dict]] = {ci: [] for ci in range(len(comps))}
    for lk in links:
        links_of[comp_of[lk["from"]]].append(lk)

    multi = [ci for ci, c in enumerate(comps) if len(c) > 1]
    singles = [ci for ci, c in enumerate(comps) if len(c) <= 1]
    multi.sort(key=lambda ci: (-len(comps[ci]), comps[ci][0]))

    positions: dict[str, dict] = {}
    ranks_out: dict[str, int] = {}
    total_cross = 0
    reversed_edges = 0
    cross_cursor = 0.0
    widest_rank = 0.0
    for ci in multi:
        res = _layout_component(comps[ci], links_of[ci], sizes, opts)
        total_cross += res["crossings"]
        reversed_edges += res["reversedCount"]
        d_rank = -res["extent"]["rankMin"]
        d_cross = cross_cursor - res["extent"]["crossMin"]
        for nid in comps[ci]:
            positions[nid] = {"rank": res["positions"][nid]["rank"] + d_rank,
                              "cross": res["positions"][nid]["cross"] + d_cross}
            ranks_out[nid] = res["ranks"][nid]
        widest_rank = max(widest_rank, res["extent"]["rankMax"] - res["extent"]["rankMin"])
        cross_cursor += (res["extent"]["crossMax"] - res["extent"]["crossMin"]) + opts["componentSep"]

    if singles:
        row_limit = max(widest_rank, 640)
        cursor_rank = 0.0
        row_cross = cross_cursor
        row_height = 0.0
        singles.sort(key=lambda ci: comps[ci][0])
        for ci in singles:
            sid = comps[ci][0]
            sz = sizes[sid]
            if cursor_rank > 0 and cursor_rank + sz["rankExt"] > row_limit:
                cursor_rank = 0.0
                row_cross += row_height + opts["componentSep"]
                row_height = 0.0
            positions[sid] = {"rank": cursor_rank + sz["rankExt"] / 2, "cross": row_cross + sz["crossExt"] / 2}
            ranks_out[sid] = 0
            cursor_rank += sz["rankExt"] + opts["componentSep"]
            row_height = max(row_height, sz["crossExt"])

    raw_xy: dict[str, list[float]] = {}
    for nid, pr in positions.items():
        raw_xy[nid] = [pr["cross"], pr["rank"]] if vertical else [pr["rank"], pr["cross"]]
    xs = [p[0] for p in raw_xy.values()]
    ys = [p[1] for p in raw_xy.values()]
    cx = (min(xs) + max(xs)) / 2
    cy = (min(ys) + max(ys)) / 2
    out = {nid: {"x": _js_round(p[0] - cx), "y": _js_round(p[1] - cy)} for nid, p in raw_xy.items()}

    return {"positions": out, "crossings": total_cross, "ranks": ranks_out,
            "reversedEdges": reversed_edges, "components": len(comps)}


# ---- 盤の図との橋渡し ---------------------------------------------------------


def estimate_size(node: dict[str, Any]) -> tuple[float, float]:
    """ノードの大きさの推定（幅, 高さ）。"""
    label = str(node.get("label") or "")
    desc = str(node.get("description") or "").strip()
    lines = label.split("\n") or [""]
    longest = max((len(s) for s in lines), default=0)
    if desc:
        desc_lines = 0
        for ln in desc.split("\n"):
            desc_lines += max(1, math.ceil(len(ln) / CARD_CHARS_PER_LINE))
        desc_lines = min(desc_lines, CARD_DESC_LINES_MAX)
        height = max(CARD_MIN_HEIGHT, 24 + CARD_LINE_HEIGHT * (len(lines) + desc_lines))
        return float(CARD_WIDTH), float(height)
    width = max(PLAIN_MIN_WIDTH, longest * PLAIN_CHAR_WIDTH + PLAIN_PAD_WIDTH)
    height = max(PLAIN_HEIGHT, PLAIN_LINE_HEIGHT * len(lines) + 4)
    shape = node.get("shape")
    if shape == "frame":
        width, height = FRAME_DEFAULT_WIDTH, FRAME_DEFAULT_HEIGHT
    elif shape == "document":
        width, height = max(DOCUMENT_MIN_WIDTH, width), max(DOCUMENT_MIN_HEIGHT, height + 24)
    if _is_num(node.get("width")) and node["width"] > 0:
        width = node["width"]
    if _is_num(node.get("height")) and node["height"] > 0:
        height = node["height"]
    return float(width), float(height)


class LayoutError(ValueError):
    """レイアウト引数の検証エラー。"""


def check_direction(direction: Any) -> str:
    d = "LR" if direction is None or direction == "" else direction
    if not isinstance(d, str) or d.upper() not in DIRECTIONS:
        raise LayoutError(f"direction は 'LR'（左→右）か 'TB'（上→下）で指定してください（{direction!r}）")
    return d.upper()


def resolve_scope(doc: dict[str, Any], scope: Any) -> list[str] | None:
    """`scope` を検める。None＝図の全部。返りは対象の id の列（図に在るものだけ。順は図の順）。"""
    if scope is None or scope == "" or (isinstance(scope, str) and scope.strip().lower() == SCOPE_ALL):
        return None
    if isinstance(scope, str):
        scope = [s.strip() for s in scope.split(",") if s.strip()]
    if not isinstance(scope, (list, tuple)) or not scope or not all(isinstance(s, str) for s in scope):
        raise LayoutError("scope は 'all'（図の全部）か、整えるノードの id の配列で指定してください")
    have = [n["id"] for n in doc.get("nodes", []) if isinstance(n, dict) and isinstance(n.get("id"), str)]
    missing = [s for s in scope if s not in have]
    if missing:
        raise LayoutError(f"scope のノードが図にありません: {', '.join(missing)}")
    wanted = set(scope)
    return [i for i in have if i in wanted]


def layout_ops(doc: dict[str, Any], direction: Any = "LR", scope: Any = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """盤の図 `doc` を自動整列して `(ops, info)` を返す。`ops` は `move_nodes` が 1 つ（動かす物が無ければ空）。"""
    d = check_direction(direction)
    nodes = [n for n in doc.get("nodes", []) if isinstance(n, dict) and isinstance(n.get("id"), str)]
    chosen = resolve_scope(doc, scope)
    if any(n.get("shape") == "frame" for n in nodes):
        log.info("layout: frames are left out of the layered layout (%d)", sum(1 for n in nodes if n.get("shape") == "frame"))
        frame_ids = {n["id"] for n in nodes if n.get("shape") == "frame"}
        nodes = [n for n in nodes if n["id"] not in frame_ids]
        chosen = None if chosen is None else [i for i in chosen if i not in frame_ids]
        if chosen is not None and not chosen:
            raise LayoutError("scope に整列できるノードがありません（枠だけが指定されています）")
    use = nodes if chosen is None else [n for n in nodes if n["id"] in set(chosen)]
    ids = {n["id"] for n in use}
    graph = {
        "nodes": [{"id": n["id"], "width": w, "height": h} for n in use for (w, h) in [estimate_size(n)]],
        "edges": [{"from": e.get("source"), "to": e.get("target")} for e in doc.get("edges", [])
                  if isinstance(e, dict) and e.get("source") in ids and e.get("target") in ids],
    }
    res = compute_layout(graph, {"direction": d})
    pos = res["positions"]

    if chosen is not None and pos:
        sz = {n["id"]: estimate_size(n) for n in use}
        placed = [n for n in use if _is_num(n.get("x")) and _is_num(n.get("y"))]
        if placed:
            old_left = min(n["x"] - sz[n["id"]][0] / 2 for n in placed)
            old_top = min(n["y"] - sz[n["id"]][1] / 2 for n in placed)
            new_left = min(p["x"] - sz[i][0] / 2 for i, p in pos.items())
            new_top = min(p["y"] - sz[i][1] / 2 for i, p in pos.items())
            dx, dy = _js_round(old_left - new_left), _js_round(old_top - new_top)
            pos = {k: {"x": v["x"] + dx, "y": v["y"] + dy} for k, v in pos.items()}

    cur = {n["id"]: n for n in nodes}
    moves = {}
    for nid, p in pos.items():
        n = cur[nid]
        if n.get("x") == p["x"] and n.get("y") == p["y"]:
            continue
        moves[nid] = {"x": p["x"], "y": p["y"]}
    info = {"direction": d, "nodes": len(use), "moved": len(moves), "crossings": res["crossings"],
            "components": res["components"], "reversed_edges": res["reversedEdges"]}
    log.info("layout: %s", info)
    ops = [{"action": "move_nodes", "positions": moves}] if moves else []
    return ops, info
