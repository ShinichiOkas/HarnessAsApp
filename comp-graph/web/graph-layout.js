/* comp-graph 自動整列（Sugiyama 階層レイアウト）— Phase GL
 * ==================================================================
 * 「因果の矢印が左から右へ向かい、線の交差が少ない」配置を作る純粋関数。
 * DOM にも vis-network にも依存しない（index.js が測ったサイズを受け取るだけ）ので、
 * node からそのまま呼べる＝テストできる。
 *
 * ■ なぜ Sugiyama（＝Graphviz dot と同じ枠組み）か
 *   開発者の評価尺度は「①因果が左→右に流れる ②交差が少ない」の2つ。
 *   力学モデル（現行の physics）は①を一切考慮しないので、そもそも土俵が違う。
 *   Sugiyama は①を段（rank）の割当で構造的に保証し、②を専用フェーズで直接減らす。
 *   交差数を評価関数にした山登りより、構成的で速く、結果も安定する。
 *
 *   1. 閉路除去   greedy-FAS（Eades–Lin–Smyth）で線形順序を作り、逆行する辺だけ反転して DAG 化。
 *                 反転した辺は描画時に右→左へ向く＝「フィードバック」として正しく見える。
 *   2. 段の割当   最長経路法で仮の段を置き、辺長の総和を減らす方向へ局所改善する
 *                 （辺長コストは段位置について線形なので、可動域の端どちらかが最適）。
 *   3. 交差削減   段をまたぐ長い辺にダミー節点を挿し、median ヒューリスティック＋
 *                 隣接交換（transpose）を上下スイープ。初期順序を変えて複数回試し、
 *                 **交差数が最小のものを採用する**（開発者の尺度をそのまま最適化に使う）。
 *   4. 座標決定   優先度法。ダミー節点の優先度を最大にして長い辺をまっすぐ通し、
 *                 実ノードは隣接段の中央値へ寄せる。ノードの実寸（260px カード等）を
 *                 そのまま間隔計算に使うので、大きいカードでも重ならない。
 *
 * ■ 座標系
 *   内部はすべて「rank 軸 / cross 軸」で計算し、最後に direction で x/y へ割り当てる。
 *   LR: x=rank, y=cross（段は縦の列・段内は上から下）／ TB: x=cross, y=rank。
 */
(function (global) {
    "use strict";

    var DEFAULTS = {
        direction: "LR",      // "LR"（左→右）または "TB"（上→下）
        nodeSep: 48,          // 同じ段の中でノード同士を離す最小間隔（cross 軸）
        rankSep: 120,         // 段と段の間隔（rank 軸）
        componentSep: 90,     // 非連結成分どうしの間隔
        restarts: 8,          // 交差削減の初期順序を変えた試行回数
        iterations: 8,        // 1試行あたりの上下スイープ回数
        coordIterations: 10,  // 座標決定のスイープ回数
        dummyExtent: null,    // 段をまたぐ辺に space を空ける「通り道」の幅（null=ノード寸法から自動）
        seed: 0x5eed
    };

    // ---- 小道具 ---------------------------------------------------------

    // 決定的な擬似乱数（同じ入力なら毎回同じ配置になるように自前で持つ）
    function mulberry32(a) {
        return function () {
            a |= 0; a = (a + 0x6D2B79F5) | 0;
            var t = Math.imul(a ^ (a >>> 15), 1 | a);
            t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
            return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
        };
    }

    function median(values) {
        if (!values.length) return null;
        var s = values.slice().sort(function (a, b) { return a - b; });
        var m = s.length >> 1;
        return (s.length % 2) ? s[m] : (s[m - 1] + s[m]) / 2;
    }

    function shuffle(arr, rnd) {
        for (var i = arr.length - 1; i > 0; i--) {
            var j = Math.floor(rnd() * (i + 1));
            var t = arr[i]; arr[i] = arr[j]; arr[j] = t;
        }
        return arr;
    }

    // ---- 1. 閉路除去 ----------------------------------------------------

    // greedy-FAS（Eades–Lin–Smyth）: sink を後ろへ・source を前へ剥がし、
    // 残りは out-in が最大のものを前へ出す。得られた線形順序に逆行する辺が
    // フィードバック辺（反転対象）になる。
    function greedyOrder(ids, links) {
        var alive = {}, outAdj = {}, inAdj = {}, outDeg = {}, inDeg = {};
        var i;
        for (i = 0; i < ids.length; i++) {
            alive[ids[i]] = true; outAdj[ids[i]] = []; inAdj[ids[i]] = [];
            outDeg[ids[i]] = 0; inDeg[ids[i]] = 0;
        }
        for (i = 0; i < links.length; i++) {
            var e = links[i];
            outAdj[e.from].push(e); inAdj[e.to].push(e);
            outDeg[e.from] += e.weight; inDeg[e.to] += e.weight;
        }

        var aliveCount = ids.length;
        function remove(id) {
            alive[id] = false; aliveCount--;
            var k;
            for (k = 0; k < outAdj[id].length; k++) {
                if (alive[outAdj[id][k].to]) inDeg[outAdj[id][k].to] -= outAdj[id][k].weight;
            }
            for (k = 0; k < inAdj[id].length; k++) {
                if (alive[inAdj[id][k].from]) outDeg[inAdj[id][k].from] -= inAdj[id][k].weight;
            }
        }

        var s1 = [], s2 = [];
        while (aliveCount > 0) {
            var moved = true;
            while (moved) {
                moved = false;
                for (i = 0; i < ids.length; i++) {
                    if (alive[ids[i]] && outDeg[ids[i]] === 0) { remove(ids[i]); s2.unshift(ids[i]); moved = true; }
                }
                for (i = 0; i < ids.length; i++) {
                    if (alive[ids[i]] && inDeg[ids[i]] === 0) { remove(ids[i]); s1.push(ids[i]); moved = true; }
                }
            }
            if (aliveCount === 0) break;
            var best = null, bestVal = -Infinity;
            for (i = 0; i < ids.length; i++) {
                if (!alive[ids[i]]) continue;
                var v = outDeg[ids[i]] - inDeg[ids[i]];
                if (v > bestVal) { bestVal = v; best = ids[i]; }
            }
            remove(best); s1.push(best);
        }
        return s1.concat(s2);
    }

    // ---- 2. 段の割当 ----------------------------------------------------

    // 最長経路法 → 局所改善。辺長の総和 Σw·(rank(v)-rank(u)) は各ノードの段について
    // 線形（傾き = 入次数重み − 出次数重み）なので、可動域 [lo,hi] のどちらかの端が最適。
    function assignRanks(ids, dag) {
        var rank = {}, indeg = {}, outAdj = {}, inAdj = {};
        var i, k;
        for (i = 0; i < ids.length; i++) { rank[ids[i]] = 0; indeg[ids[i]] = 0; outAdj[ids[i]] = []; inAdj[ids[i]] = []; }
        for (i = 0; i < dag.length; i++) {
            outAdj[dag[i].from].push(dag[i]); inAdj[dag[i].to].push(dag[i]); indeg[dag[i].to]++;
        }

        // Kahn の位相ソート（DAG 化済みなので必ず全ノードが並ぶ）
        var queue = [], topo = [];
        for (i = 0; i < ids.length; i++) if (indeg[ids[i]] === 0) queue.push(ids[i]);
        var left = {};
        for (i = 0; i < ids.length; i++) left[ids[i]] = indeg[ids[i]];
        while (queue.length) {
            var u = queue.shift();
            topo.push(u);
            for (k = 0; k < outAdj[u].length; k++) {
                var w = outAdj[u][k].to;
                if (--left[w] === 0) queue.push(w);
            }
        }

        for (i = 0; i < topo.length; i++) {
            var n = topo[i];
            for (k = 0; k < outAdj[n].length; k++) {
                var t = outAdj[n][k].to;
                if (rank[t] < rank[n] + 1) rank[t] = rank[n] + 1;
            }
        }

        // 局所改善（辺長総和を縮める）。段が動くと隣の可動域も変わるので数回まわす。
        for (var pass = 0; pass < 4; pass++) {
            var order = (pass % 2 === 0) ? topo.slice().reverse() : topo;
            for (i = 0; i < order.length; i++) {
                var v = order[i];
                var lo = 0, hi = Infinity, inW = 0, outW = 0;
                for (k = 0; k < inAdj[v].length; k++) {
                    lo = Math.max(lo, rank[inAdj[v][k].from] + 1);
                    inW += inAdj[v][k].weight;
                }
                for (k = 0; k < outAdj[v].length; k++) {
                    hi = Math.min(hi, rank[outAdj[v][k].to] - 1);
                    outW += outAdj[v][k].weight;
                }
                if (hi === Infinity) hi = lo;      // sink は可能な限り左（＝入力に密着）
                if (hi < lo) hi = lo;
                rank[v] = (outW > inW) ? hi : lo;  // 傾きの符号で端が決まる
            }
        }

        var minRank = Infinity;
        for (i = 0; i < ids.length; i++) minRank = Math.min(minRank, rank[ids[i]]);
        for (i = 0; i < ids.length; i++) rank[ids[i]] -= minRank;
        return rank;
    }

    // ---- 3. 交差削減 ----------------------------------------------------

    // 段内の並び順（key → その段での添字）。全段ぶんを1つの表で持ち、
    // 入れ替えのたびに差分更新する（毎回作り直すと transpose が支配的に遅くなる）。
    function reindex(layers, pos) {
        for (var r = 0; r < layers.length; r++) {
            for (var i = 0; i < layers[r].length; i++) pos[layers[r][i]] = i;
        }
        return pos;
    }

    // 交差の総数（重み付き）。段ごとの辺の本数は多くないので素直な二重ループで数える。
    function totalCrossings(layerLinks, pos) {
        var total = 0;
        for (var r = 0; r < layerLinks.length; r++) {
            var links = layerLinks[r];
            for (var i = 0; i < links.length; i++) {
                for (var j = i + 1; j < links.length; j++) {
                    var a = links[i], b = links[j];
                    if ((pos[a.u] - pos[b.u]) * (pos[a.v] - pos[b.v]) < 0) total += a.weight * b.weight;
                }
            }
        }
        return total;
    }

    // median ヒューリスティック: 隣接段での位置の中央値順に並べ替える。
    // 隣接が無いノード（median=null）は元の位置に留める。
    function wmedian(layers, up, down, downward, pos) {
        var r, i;
        var range = [];
        if (downward) { for (r = 1; r < layers.length; r++) range.push(r); }
        else { for (r = layers.length - 2; r >= 0; r--) range.push(r); }

        for (var q = 0; q < range.length; q++) {
            r = range[q];
            var adj = downward ? up : down;
            var entries = [];
            for (i = 0; i < layers[r].length; i++) {
                var key = layers[r][i];
                var vals = [];
                var nb = adj[key] || [];
                for (var k = 0; k < nb.length; k++) {
                    if (pos[nb[k]] !== undefined) vals.push(pos[nb[k]]);
                }
                entries.push({ key: key, idx: i, med: median(vals) });
            }
            // median を持つものだけを並べ替え、持たないものは元の枠に残す
            var fixedSlots = [], movable = [];
            for (i = 0; i < entries.length; i++) {
                if (entries[i].med === null) fixedSlots.push(i); else movable.push(entries[i]);
            }
            movable.sort(function (a, b) { return (a.med - b.med) || (a.idx - b.idx); });
            var out = new Array(entries.length);
            for (i = 0; i < fixedSlots.length; i++) out[fixedSlots[i]] = entries[fixedSlots[i]].key;
            var m = 0;
            for (i = 0; i < out.length; i++) if (out[i] === undefined) out[i] = movable[m++].key;
            layers[r] = out;
            for (i = 0; i < out.length; i++) pos[out[i]] = i;
        }
    }

    // v を左・w を右に置いたときに v-w 間だけで生じる交差数。
    // 段全体を数え直さずに済むので、隣接交換の判定がノード次数の積で終わる。
    function pairCross(av, aw, pos) {
        if (!av || !aw || !av.length || !aw.length) return 0;
        var c = 0;
        for (var i = 0; i < av.length; i++) {
            var pv = pos[av[i]];
            for (var j = 0; j < aw.length; j++) if (pos[aw[j]] < pv) c++;
        }
        return c;
    }

    // 隣接交換: 入れ替えて交差が減るならその場で確定する（Gansner らの transpose）。
    function transpose(layers, up, down, pos) {
        var improved = true, guard = 0;
        while (improved && guard++ < 8) {
            improved = false;
            for (var r = 0; r < layers.length; r++) {
                var layer = layers[r];
                for (var i = 0; i + 1 < layer.length; i++) {
                    var v = layer[i], w = layer[i + 1];
                    var cvw = pairCross(up[v], up[w], pos) + pairCross(down[v], down[w], pos);
                    var cwv = pairCross(up[w], up[v], pos) + pairCross(down[w], down[v], pos);
                    if (cwv < cvw) {
                        layer[i] = w; layer[i + 1] = v;
                        pos[w] = i; pos[v] = i + 1;
                        improved = true;
                    }
                }
            }
        }
    }

    // ---- 4. 座標決定（優先度法）-----------------------------------------

    // layer の i 番目を target へ寄せる。自分より優先度の低い後続は押しのけてよいが、
    // 高い（＝既に決まった）ノードは動かせない。押しのけられる範囲は
    // 「壁までの隙間（slack）の合計」で決まる。
    function shiftToward(layer, i, target, sep) {
        var delta = target - layer[i].pos;
        if (Math.abs(delta) < 0.01) return;
        var p = layer[i].prio;
        var budget = 0, j, gap;

        if (delta > 0) {
            for (j = i + 1; j < layer.length; j++) {
                gap = (layer[j].pos - layer[j].ext / 2) - (layer[j - 1].pos + layer[j - 1].ext / 2) - sep;
                budget += Math.max(0, gap);
                if (layer[j].prio >= p) break;
            }
            if (j >= layer.length) budget = Infinity;
            delta = Math.min(delta, budget);
            if (delta <= 0.01) return;
            layer[i].pos += delta;
            for (j = i + 1; j < layer.length; j++) {
                var need = layer[j - 1].pos + layer[j - 1].ext / 2 + sep + layer[j].ext / 2;
                if (layer[j].pos < need) layer[j].pos = need; else break;
            }
        } else {
            for (j = i - 1; j >= 0; j--) {
                gap = (layer[j + 1].pos - layer[j + 1].ext / 2) - (layer[j].pos + layer[j].ext / 2) - sep;
                budget += Math.max(0, gap);
                if (layer[j].prio >= p) break;
            }
            if (j < 0) budget = Infinity;
            delta = Math.max(delta, -budget);
            if (delta >= -0.01) return;
            layer[i].pos += delta;
            for (j = i - 1; j >= 0; j--) {
                var limit = layer[j + 1].pos - layer[j + 1].ext / 2 - sep - layer[j].ext / 2;
                if (layer[j].pos > limit) layer[j].pos = limit; else break;
            }
        }
    }

    function assignCross(layers, layerLinks, up, down, vert, opts) {
        var r, i, k;
        var slots = [];   // slots[r] = [{key, pos, ext, prio}]
        for (r = 0; r < layers.length; r++) {
            var run = 0, row = [];
            for (i = 0; i < layers[r].length; i++) {
                var key = layers[r][i], v = vert[key];
                run += v.crossExt / 2;
                row.push({ key: key, pos: run, ext: v.crossExt, prio: v.real ? (1 + (up[key] || []).length + (down[key] || []).length) : 1e6 });
                run += v.crossExt / 2 + opts.nodeSep;
            }
            slots.push(row);
        }

        var snapshot = function () {
            var s = {};
            for (var a = 0; a < slots.length; a++) for (var b = 0; b < slots[a].length; b++) s[slots[a][b].key] = slots[a][b].pos;
            return s;
        };
        var cost = function () {
            var c = 0;
            for (var a = 0; a + 1 < layers.length; a++) {
                for (var b = 0; b < layerLinks[a].length; b++) {
                    var L = layerLinks[a][b];
                    c += L.weight * Math.abs(posOf(L.u) - posOf(L.v));
                }
            }
            return c;
        };
        var index = {};
        for (r = 0; r < slots.length; r++) for (i = 0; i < slots[r].length; i++) index[slots[r][i].key] = { r: r, i: i };
        function posOf(key) { var ix = index[key]; return slots[ix.r][ix.i].pos; }

        var best = snapshot(), bestCost = cost();

        for (var pass = 0; pass < opts.coordIterations; pass++) {
            var downward = (pass % 2 === 0);
            var order = [];
            if (downward) { for (r = 1; r < layers.length; r++) order.push(r); }
            else { for (r = layers.length - 2; r >= 0; r--) order.push(r); }

            for (var q = 0; q < order.length; q++) {
                r = order[q];
                var adj = downward ? up : down;
                var row = slots[r];
                var desired = [];
                for (i = 0; i < row.length; i++) {
                    var nb = adj[row[i].key] || [];
                    var vals = [];
                    for (k = 0; k < nb.length; k++) {
                        var ix = index[nb[k]];
                        if (ix) vals.push(slots[ix.r][ix.i].pos);
                    }
                    desired.push(median(vals));
                }
                var byPrio = [];
                for (i = 0; i < row.length; i++) byPrio.push(i);
                byPrio.sort(function (a, b) { return (row[b].prio - row[a].prio) || (a - b); });
                for (i = 0; i < byPrio.length; i++) {
                    var idx = byPrio[i];
                    if (desired[idx] === null) continue;
                    shiftToward(row, idx, desired[idx], opts.nodeSep);
                }
            }
            var c2 = cost();
            if (c2 < bestCost) { bestCost = c2; best = snapshot(); }
        }
        return best;
    }

    // ---- 連結成分ごとのレイアウト ---------------------------------------

    function layoutComponent(compIds, compLinks, sizes, opts) {
        var i, k;
        if (compIds.length === 1) {
            var only = compIds[0];
            return {
                positions: (function () { var p = {}; p[only] = { rank: 0, cross: 0 }; return p; })(),
                crossings: 0,
                ranks: (function () { var r = {}; r[only] = 0; return r; })(),
                extent: { rankMin: -sizes[only].rankExt / 2, rankMax: sizes[only].rankExt / 2, crossMin: -sizes[only].crossExt / 2, crossMax: sizes[only].crossExt / 2 }
            };
        }

        // 1. 閉路除去
        var order = greedyOrder(compIds, compLinks);
        var seq = {};
        for (i = 0; i < order.length; i++) seq[order[i]] = i;
        var dag = [], reversed = [];
        for (i = 0; i < compLinks.length; i++) {
            var e = compLinks[i];
            if (seq[e.from] > seq[e.to]) { dag.push({ from: e.to, to: e.from, weight: e.weight }); reversed.push(e); }
            else dag.push(e);
        }

        // 2. 段の割当
        var rank = assignRanks(compIds, dag);
        var maxRank = 0;
        for (i = 0; i < compIds.length; i++) maxRank = Math.max(maxRank, rank[compIds[i]]);

        // 3. ダミー節点を挿して、すべての辺を隣接段の間に収める
        var vert = {}, layers = [];
        for (i = 0; i <= maxRank; i++) layers.push([]);
        for (i = 0; i < compIds.length; i++) {
            var id = compIds[i];
            vert[id] = { key: id, real: true, id: id, rank: rank[id], rankExt: sizes[id].rankExt, crossExt: sizes[id].crossExt };
            layers[rank[id]].push(id);
        }
        var layerLinks = [];
        for (i = 0; i < maxRank; i++) layerLinks.push([]);
        var dummySeq = 0;
        for (i = 0; i < dag.length; i++) {
            var d = dag[i];
            var r0 = rank[d.from], r1 = rank[d.to];
            if (r1 === r0) continue;                 // 起こらないはずだが保険
            if (r1 - r0 === 1) { layerLinks[r0].push({ u: d.from, v: d.to, weight: d.weight }); continue; }
            var prev = d.from;
            for (var r = r0 + 1; r < r1; r++) {
                var dk = " d" + (dummySeq++);
                vert[dk] = { key: dk, real: false, rank: r, rankExt: 0, crossExt: opts.dummyExtent };
                layers[r].push(dk);
                layerLinks[r - 1].push({ u: prev, v: dk, weight: d.weight });
                prev = dk;
            }
            layerLinks[r1 - 1].push({ u: prev, v: d.to, weight: d.weight });
        }

        // 隣接リスト（交差削減・座標決定の両方で使う）。多重辺は重みぶん重複して入れる
        // ＝ median も交差判定も自然に重み付きになる。
        var up = {}, down = {};
        for (i = 0; i < layerLinks.length; i++) {
            for (k = 0; k < layerLinks[i].length; k++) {
                var L = layerLinks[i][k];
                var rep = Math.min(L.weight, 8);
                for (var t = 0; t < rep; t++) {
                    (down[L.u] = down[L.u] || []).push(L.v);
                    (up[L.v] = up[L.v] || []).push(L.u);
                }
            }
        }

        // 4. 交差削減（初期順序を変えて複数回試し、交差数が最小のものを採る）
        var rnd = mulberry32(opts.seed);
        var baseline = layers.map(function (l) { return l.slice(); });
        var bestLayers = null, bestCross = Infinity;
        var pos = {};
        for (var trial = 0; trial < Math.max(1, opts.restarts); trial++) {
            var cur = baseline.map(function (l) { return l.slice(); });
            if (trial > 0) for (i = 0; i < cur.length; i++) shuffle(cur[i], rnd);
            reindex(cur, pos);
            var localBest = cur.map(function (l) { return l.slice(); });
            var localCross = totalCrossings(layerLinks, pos);
            for (var it = 0; it < opts.iterations; it++) {
                wmedian(cur, up, down, it % 2 === 0, pos);
                transpose(cur, up, down, pos);
                var c = totalCrossings(layerLinks, pos);
                if (c < localCross) { localCross = c; localBest = cur.map(function (l) { return l.slice(); }); }
            }
            if (localCross < bestCross) { bestCross = localCross; bestLayers = localBest; }
            if (bestCross === 0) break;
        }
        layers = bestLayers;

        // 5. 座標決定
        var crossPos = assignCross(layers, layerLinks, up, down, vert, opts);

        // rank 軸: 段ごとの最大幅を積み上げる
        var rankPos = [], acc = 0;
        for (i = 0; i < layers.length; i++) {
            var maxExt = 0;
            for (k = 0; k < layers[i].length; k++) maxExt = Math.max(maxExt, vert[layers[i][k]].rankExt);
            if (i === 0) acc = maxExt / 2; else acc += opts.rankSep + maxExt / 2;
            rankPos.push(acc);
            acc += maxExt / 2;
        }

        var positions = {}, ranks = {};
        var rankMin = Infinity, rankMax = -Infinity, crossMin = Infinity, crossMax = -Infinity;
        for (i = 0; i < compIds.length; i++) {
            var nid = compIds[i];
            var rk = vert[nid].rank;
            positions[nid] = { rank: rankPos[rk], cross: crossPos[nid] };
            ranks[nid] = rk;
            rankMin = Math.min(rankMin, rankPos[rk] - sizes[nid].rankExt / 2);
            rankMax = Math.max(rankMax, rankPos[rk] + sizes[nid].rankExt / 2);
            crossMin = Math.min(crossMin, crossPos[nid] - sizes[nid].crossExt / 2);
            crossMax = Math.max(crossMax, crossPos[nid] + sizes[nid].crossExt / 2);
        }

        return {
            positions: positions,
            crossings: bestCross,
            ranks: ranks,
            reversedCount: reversed.length,
            extent: { rankMin: rankMin, rankMax: rankMax, crossMin: crossMin, crossMax: crossMax }
        };
    }

    // ---- 入口 -----------------------------------------------------------

    /**
     * @param {{nodes: Array<{id:string,width:number,height:number}>,
     *          edges: Array<{from:string,to:string}>}} graph
     * @param {object} [options] DEFAULTS 参照
     * @returns {{positions: Object<string,{x:number,y:number}>, crossings:number,
     *            ranks: Object<string,number>, reversedEdges:number, components:number}}
     */
    function computeLayout(graph, options) {
        var opts = {};
        var key;
        for (key in DEFAULTS) if (Object.prototype.hasOwnProperty.call(DEFAULTS, key)) opts[key] = DEFAULTS[key];
        if (options) for (key in options) if (options[key] !== undefined && options[key] !== null) opts[key] = options[key];

        var rawNodes = (graph && graph.nodes) || [];
        var rawEdges = (graph && graph.edges) || [];
        var vertical = (opts.direction === "TB");

        var ids = [], sizes = {}, i;
        for (i = 0; i < rawNodes.length; i++) {
            var n = rawNodes[i];
            if (n == null || n.id === undefined || n.id === null) continue;
            var id = String(n.id);
            if (sizes[id]) continue;                                  // 同一 id の重複は先勝ち
            var w = (typeof n.width === "number" && isFinite(n.width) && n.width > 0) ? n.width : 140;
            var h = (typeof n.height === "number" && isFinite(n.height) && n.height > 0) ? n.height : 44;
            sizes[id] = vertical ? { rankExt: h, crossExt: w } : { rankExt: w, crossExt: h };
            ids.push(id);
        }
        if (!ids.length) return { positions: {}, crossings: 0, ranks: {}, reversedEdges: 0, components: 0 };

        // 交差削減は節点数に対して重い。明示指定が無いときだけ、大きなグラフで試行回数を落とす
        // （ボタンを押してから数秒固まるより、少し交差が残るほうがまし）。
        // 実測: 200ノード/380辺で既定 8 試行 ≒ 0.2 秒、400ノード級で 4 試行 ≒ 0.5 秒。
        if ((!options || options.restarts === undefined) && ids.length > 250) opts.restarts = 4;

        // 段をまたぐ長い辺の「通り道」の幅。vis は辺を直線で描くので、ダミー節点で
        // 場所だけ空けておかないと、長い辺が無関係なノードを串刺しにする。
        // 実測（14ノードの因果図）: 幅0 で貫通9本 → ノード寸法なりに広げると1本まで減る。
        // ノードが大きいグラフでは通り道も広く要るので、寸法の中央値から決める。
        if (!opts.dummyExtent) {
            var exts = ids.map(function (id) { return sizes[id].crossExt; })
                .sort(function (a, b) { return a - b; });
            opts.dummyExtent = Math.max(48, Math.min(160, Math.round(exts[exts.length >> 1] * 0.9)));
        }

        // 多重辺は重みへ畳み、自己ループは配置計算から外す（vis 側がループとして描く）
        var bucket = {}, links = [];
        for (i = 0; i < rawEdges.length; i++) {
            var e = rawEdges[i];
            if (!e) continue;
            var f = String(e.from), t = String(e.to);
            if (!sizes[f] || !sizes[t] || f === t) continue;
            var k = f + " " + t;
            if (bucket[k]) { bucket[k].weight++; continue; }
            bucket[k] = { from: f, to: t, weight: 1 };
            links.push(bucket[k]);
        }

        // 弱連結成分に分ける
        var adj = {};
        for (i = 0; i < ids.length; i++) adj[ids[i]] = [];
        for (i = 0; i < links.length; i++) { adj[links[i].from].push(links[i].to); adj[links[i].to].push(links[i].from); }
        var seen = {}, comps = [];
        for (i = 0; i < ids.length; i++) {
            if (seen[ids[i]]) continue;
            var stack = [ids[i]], comp = [];
            seen[ids[i]] = true;
            while (stack.length) {
                var u = stack.pop(); comp.push(u);
                for (var q = 0; q < adj[u].length; q++) if (!seen[adj[u][q]]) { seen[adj[u][q]] = true; stack.push(adj[u][q]); }
            }
            comp.sort();
            comps.push(comp);
        }

        var linksOf = {};
        for (i = 0; i < comps.length; i++) linksOf[i] = [];
        var compOf = {};
        for (i = 0; i < comps.length; i++) for (var j = 0; j < comps[i].length; j++) compOf[comps[i][j]] = i;
        for (i = 0; i < links.length; i++) linksOf[compOf[links[i].from]].push(links[i]);

        // 大きい成分から上に積む。単独ノード（辺なし）は最後にまとめて格子詰めする。
        var multi = [], singles = [];
        for (i = 0; i < comps.length; i++) (comps[i].length > 1 ? multi : singles).push(i);
        multi.sort(function (a, b) { return (comps[b].length - comps[a].length) || (comps[a][0] < comps[b][0] ? -1 : 1); });

        var positions = {}, ranksOut = {}, totalCross = 0, reversedEdges = 0;
        var crossCursor = 0, widestRank = 0;
        for (var m = 0; m < multi.length; m++) {
            var ci = multi[m];
            var res = layoutComponent(comps[ci], linksOf[ci], sizes, opts);
            totalCross += res.crossings;
            reversedEdges += res.reversedCount || 0;
            var dRank = -res.extent.rankMin;
            var dCross = crossCursor - res.extent.crossMin;
            for (var p = 0; p < comps[ci].length; p++) {
                var nid = comps[ci][p];
                positions[nid] = { rank: res.positions[nid].rank + dRank, cross: res.positions[nid].cross + dCross };
                ranksOut[nid] = res.ranks[nid];
            }
            widestRank = Math.max(widestRank, res.extent.rankMax - res.extent.rankMin);
            crossCursor += (res.extent.crossMax - res.extent.crossMin) + opts.componentSep;
        }

        // 単独ノード: 本体の幅に収まる行へ順に詰める
        if (singles.length) {
            var rowLimit = Math.max(widestRank, 640);
            var cursorRank = 0, rowCross = crossCursor, rowHeight = 0;
            singles.sort(function (a, b) { return comps[a][0] < comps[b][0] ? -1 : 1; });
            for (i = 0; i < singles.length; i++) {
                var sid = comps[singles[i]][0];
                var sz = sizes[sid];
                if (cursorRank > 0 && cursorRank + sz.rankExt > rowLimit) {
                    cursorRank = 0;
                    rowCross += rowHeight + opts.componentSep;
                    rowHeight = 0;
                }
                positions[sid] = { rank: cursorRank + sz.rankExt / 2, cross: rowCross + sz.crossExt / 2 };
                ranksOut[sid] = 0;
                cursorRank += sz.rankExt + opts.componentSep;
                rowHeight = Math.max(rowHeight, sz.crossExt);
            }
        }

        // rank/cross を実座標へ。全体を原点中心に寄せる。
        var xs = [], ys = [], out = {};
        for (var id2 in positions) {
            if (!Object.prototype.hasOwnProperty.call(positions, id2)) continue;
            var pr = positions[id2];
            var x = vertical ? pr.cross : pr.rank;
            var y = vertical ? pr.rank : pr.cross;
            out[id2] = { x: x, y: y };
            xs.push(x); ys.push(y);
        }
        var cx = (Math.min.apply(null, xs) + Math.max.apply(null, xs)) / 2;
        var cy = (Math.min.apply(null, ys) + Math.max.apply(null, ys)) / 2;
        for (var id3 in out) {
            if (!Object.prototype.hasOwnProperty.call(out, id3)) continue;
            out[id3].x = Math.round(out[id3].x - cx);
            out[id3].y = Math.round(out[id3].y - cy);
        }

        return {
            positions: out,
            crossings: totalCross,
            ranks: ranksOut,
            reversedEdges: reversedEdges,
            components: comps.length
        };
    }

    // 出来上がった配置の交差数を数え直す（テスト・検証用の独立した物差し）。
    // 内部の段構造ではなく、最終座標の線分同士で数えるので実装の言い値にならない。
    function countSegmentCrossings(edges, positions) {
        var segs = [];
        var i, j;
        for (i = 0; i < edges.length; i++) {
            var a = positions[String(edges[i].from)], b = positions[String(edges[i].to)];
            if (!a || !b) continue;
            if (String(edges[i].from) === String(edges[i].to)) continue;
            segs.push({ x1: a.x, y1: a.y, x2: b.x, y2: b.y, u: String(edges[i].from), v: String(edges[i].to) });
        }
        var count = 0;
        for (i = 0; i < segs.length; i++) {
            for (j = i + 1; j < segs.length; j++) {
                var s = segs[i], t = segs[j];
                // 端点を共有する辺は「交差」と数えない
                if (s.u === t.u || s.u === t.v || s.v === t.u || s.v === t.v) continue;
                if (properIntersect(s, t)) count++;
            }
        }
        return count;
    }

    function properIntersect(s, t) {
        function cross(ax, ay, bx, by) { return ax * by - ay * bx; }
        var d1 = cross(t.x2 - t.x1, t.y2 - t.y1, s.x1 - t.x1, s.y1 - t.y1);
        var d2 = cross(t.x2 - t.x1, t.y2 - t.y1, s.x2 - t.x1, s.y2 - t.y1);
        var d3 = cross(s.x2 - s.x1, s.y2 - s.y1, t.x1 - s.x1, t.y1 - s.y1);
        var d4 = cross(s.x2 - s.x1, s.y2 - s.y1, t.x2 - s.x1, t.y2 - s.y1);
        return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
    }

    var CompLayout = {
        computeLayout: computeLayout,
        countSegmentCrossings: countSegmentCrossings,
        DEFAULTS: DEFAULTS,
        // テスト用に内部フェーズを公開する（本番コードからは呼ばない）
        _internals: { greedyOrder: greedyOrder, assignRanks: assignRanks, median: median }
    };

    global.CompLayout = CompLayout;
    if (typeof module !== "undefined" && module.exports) module.exports = CompLayout;
})(typeof window !== "undefined" ? window : globalThis);
