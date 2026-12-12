/* ============================================================================
 * graph-page.js — comp-graphの頁（GN-3・Phase SWB）
 *
 * 仕様: comp-graph の共有キャンバス頁。
 * 区画の配置は殻（キットの群 scribe・comp-scribe.js）が持つ（図の型＝左パレット｜中央 盤＋会話（下）｜右タブ
 * ［プロパティ・📎 資料・🕘 履歴］）。この頁が書くのは CompScribe.mount の中身だけ:
 *
 *   render(el, board, changes, opts) … 盤の面（.ms-board-face）に vis-network を 1 度だけ作り、以後は毎回渡る盤の全体と
 *                                      id で突き合わせて足す・直す・消す（作り直さない＝表示位置が戻らない）
 *   highlight(keys)                  … 人でない書き手が変えた node:/edge: を --ext の色で光らせる（[] で戻す）
 *   palette(el)                      … 13 種のノード・自動整列／整列を戻す／クリア・書き出し（SVG・PNG）・状態の行
 *   inspector(el, sel)               … 選んだノード・線のプロパティ（右のタブ）
 *   zoom                             … HUD の拡大縮小
 *
 * 手の操作は op にして CompScribe.write で送る（op の当て方を JS に二重に書かない・D-21）。返りの版で描き直す。
 *   パレット → add_node（x・y つき）／ドラッグの終わり → move_nodes 1 つ／○ から線 → add_edge／
 *   張り替え → update_edge（source か target）／消す → delete_node・delete_edge／プロパティ → update_node・update_edge／
 *   自動整列・整列を戻す → move_nodes 1 つ／クリア → delete_node を全部
 * 確定の契機（§7.2・M7）: ドラッグは離したとき。プロパティの文字は欄を離れた・Enter・1 秒止まったのどれか早いとき。
 *   手の途中は CompScribe.busy(true)（殻が描き直しを溜める）。送った op が返るまで busy を下ろさない
 *   （先に下ろすと、溜めていた古い盤が描かれて動かしたノードが跳ね戻る）。返りの版を「この id はこの版まで盤の値を
 *   当てない」の印にして、印より古い版の盤ではその id の座標と欄を描き直さない（op を当てるのではなく古い描画を抑える）。
 * 読み取りだけ・過去の版を見ている間は手の操作を止める（canvas-kit の isLocked）。
 *
 * 純関数は旧 graph から写した graph-model.js（CompGraphModel・保存形と描画値）と graph-layout.js（CompLayout）。
 * 縮退: キットが無い・vis が無いときは console.error と盤の面の文で理由を出す（黙って白くしない）。
 * 試験の口: window.compGraphPage（読むだけ・手の操作の入口。画面の操作はここを通らない）・window.network／nodes／edges。
 * ============================================================================ */
(function () {
    'use strict';

    var LOG = '[comp-graph]';
    var COMMIT_IDLE_MS = 1000;           // §7.2: 1 秒止まったら確定
    var CLEAR_CONFIRM_MS = 3000;         // クリアの 2 度押しの猶予
    var HUD_PAD_Y = 52;                  // 全体表示で上下に空ける画面 px（殻の HUD〈↶↷ rev・凡例・拡大縮小〉に図が隠れない）
    var COLOR_DEFAULT_TEXT = '既定（テーマ色で表示）';
    var NEW_NODE_LABEL = '新しいノード';
    // 書き出した成果物の色（旧 graph §7.1「書き出し成果物の色」・DR-11 が許す 2 か所目。画面のテーマではない）
    var EXPORT_COLORS = Object.freeze({
        background: '#ffffff', arrow: '#94a3b8', labelText: '#64748b', labelBg: 'rgba(255, 255, 255, 0.95)',
        cardRule: 'rgba(0, 0, 0, 0.08)', cardCodeBg: 'rgba(0, 0, 0, 0.05)', cardQuote: '#24659a', cardMuted: '#526577'
    });
    var FILE_TYPES = { svg: ['SVG Image (*.svg)', 'All files (*.*)'], png: ['PNG Image (*.png)', 'All files (*.*)'] };
    var SHAPES = [['box', '長方形 (box)'], ['ellipse', '楕円 (ellipse)'], ['circle', '円 (circle)'],
                  ['diamond', 'ひし形 (diamond)'], ['database', 'データベース (database)'],
                  ['document', '文書 (document)'], ['frame', '枠 (frame)']];
    var ARROWS = [['to', '接続先へ (to)'], ['from', '接続元へ (from)'], ['to,from', '双方向 (to,from)'], ['none', 'なし (none)']];

    function missingKit() {
        return ['CompScribe', 'CompCanvasKit', 'CompGraphModel', 'CompLayout', 'CompMd', 'CompClient', 'vis']
            .filter(function (k) { return !window[k]; });
    }

    function boot() {
        var missing = missingKit();
        if (missing.length) {
            var msg = 'UI キットか頁の部品がありません（' + missing.join('・') + '）。comp-graph サーバー経由で起動してください';
            console.error(LOG + ' degraded: ' + msg);
            var p = document.createElement('p');
            p.className = 'mg-fatal';
            p.textContent = msg;
            document.body.appendChild(p);
            return;
        }
        start();
    }

    function start() {
        var S = window.CompScribe;
        var KIT = window.CompCanvasKit;
        var M = window.CompGraphModel;
        var KC = KIT.C;
        var DATA = KIT.DATA_COLORS;

        // ------------------------------------------------------------ 状態
        var nodes = new vis.DataSet([]);
        var edges = new vis.DataSet([]);
        var network = null;
        var container = null;
        var kitHandle = null;
        var tokens = null;
        var locked = false;            // 読み取りだけ・過去の版（opts）
        var lockText = '';
        var docName = 'graph';
        var revision = -1;             // いま描いている版
        var pending = null;            // {mode:'connect', from, origin, side} | {mode:'reconnect', edgeId, end}
        var dragState = null;          // {id, from, scale}
        var exporting = false;
        var hl = {};                   // 光らせている鍵 'node:id' / 'edge:id'
        var guard = {};                // id → 版（この版より古い盤ではこの項目を描き直さない）
        var wantSelect = null;         // 足したノード・線が描かれたら選ぶ
        var layoutUndo = null;         // 自動整列の直前の座標（1 回分）
        var clearArmed = 0;
        var lastCardSelected = null;
        var pointerWorld = null;
        var lastDownWorld = null;
        var lastWheelMode = 0;
        var ui = {};                   // パレットの部品
        var insp = null;               // いまのプロパティの欄 {sel, fields}
        var counts = { write: 0 };
        var customDirty = false;       // 枠・文書の形（vis の custom）を更新した。大きさは描いたあとに vis が知るので、もう 1 回描く

        // ------------------------------------------------------------ 小道具
        function readTokens() {
            var cs = getComputedStyle(document.documentElement);
            var v = function (name) { return cs.getPropertyValue(name).trim(); };
            return {
                bubbleAi: v('--bubble-ai'), ink: v('--ink'), muted: v('--muted'), accent: v('--accent'),
                panel: v('--panel'), line: v('--line'), lineSoft: v('--line-soft'), ext: v(S.HIGHLIGHT_TOKEN),
                codeInlineBg: v('--code-inline-bg'), fontBody: v('--font-body') || 'sans-serif'
            };
        }
        function exportTokens() {
            return Object.assign({}, tokens, { exportLabel: EXPORT_COLORS.labelText, exportLabelBg: EXPORT_COLORS.labelBg });
        }
        function setStatus(msg, kind) {
            if (!ui.msg) return;
            ui.msg.textContent = msg || '';
            ui.msg.classList.toggle('err', kind === 'err');
            if (msg) console.info(LOG + ' ' + msg);
        }
        function newId(prefix, ds) {
            // 人と AI の id が重ならない形（同じ id の add_node は更新として当たる＝黙って合体するため・⚠ AI 判断）
            for (var i = 0; i < 20; i++) {
                var id = prefix + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 6);
                if (!ds.get(id)) return id;
            }
            return prefix + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
        }
        function labelOf(id) {
            var n = nodes.get(id);
            return n && n.v2.label ? n.v2.label : String(id);
        }
        function edgesOfNode(id) {
            return edges.get().filter(function (e) { return e.v2.source === id || e.v2.target === id; })
                .map(function (e) { return String(e.id); });
        }
        function selection() {
            if (!network) return null;
            var n = network.getSelectedNodes();
            if (n.length) return { kind: 'node', id: String(n[0]) };
            var e = network.getSelectedEdges();
            if (e.length) return { kind: 'edge', id: String(e[0]) };
            return null;
        }
        function viewSize() {
            var r = container.getBoundingClientRect();
            return { width: r.width, height: r.height, left: r.left, top: r.top };
        }
        function toWorld(cx, cy) {
            var v = viewSize();
            return network.DOMtoCanvas({ x: cx - v.left, y: cy - v.top });
        }
        function round1(v) { return Math.round(v * 10) / 10; }

        // ------------------------------------------------------------ カード（説明つきのノード・旧 G-N8 のまま）
        function cardPalette(col, exp) {
            return exp
                ? { text: col.text, rule: EXPORT_COLORS.cardRule, codeBg: EXPORT_COLORS.cardCodeBg,
                    quote: EXPORT_COLORS.cardQuote, muted: EXPORT_COLORS.cardMuted, font: tokens.fontBody }
                : { text: col.text, rule: tokens.line, codeBg: tokens.codeInlineBg,
                    quote: tokens.accent, muted: tokens.muted, font: tokens.fontBody };
        }
        // カードの SVG は XML。CompMd.render の HTML（<br>・<hr>・<img src="x">・&nbsp; など）のままでは XML として不正で、画像として読めない。
        // 無害化済みの HTML を inert な DOM（DOMParser は script も画像の読みも走らせない）に通し、XHTML として直列化してから foreignObject へ入れる。
        // 注意: <style> の本文も XML として直列化される（`>` は &gt; になる）。cardInnerHtml の CSS に `a > b` を書いても XML 側で元に戻るので害はない。
        function toXhtml(innerHtml) {
            var clean = String(innerHtml).replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\uFFFE\uFFFF]/g, '');  // XML に書けない制御文字
            var doc = new DOMParser().parseFromString('<!doctype html><body>' + clean, 'text/html');
            return new XMLSerializer().serializeToString(doc.body.firstElementChild);
        }
        function measureCardHeight(inner) {
            var probe = document.createElement('div');
            probe.className = 'mg-card-measure';
            probe.innerHTML = inner;  // 中身は CompMd.render を通した無害化済みの HTML
            document.body.appendChild(probe);
            var h = Math.ceil(probe.offsetHeight);
            probe.remove();
            return h;
        }
        function makeCard(exp) {
            return function (v2, col, selected) {
                var html = CompMd.render(v2.description, { math: false });
                var pal = cardPalette(col, exp);
                var height = measureCardHeight(M.cardInnerHtml(v2.label, html, pal, false));
                var key = 'node:' + v2.id;
                var stroke = !exp && hl[key] ? tokens.ext : (selected ? tokens.accent : col.border);
                var width = selected || (!exp && hl[key]) ? KC.SELECTED_NODE_BORDER : v2.borderWidth;
                var dashed = v2.dashed === true || v2.dashed === 'true';
                return { image: M.cardSvgDataUri(toXhtml(M.cardInnerHtml(v2.label, html, pal, false)), height, col.background, stroke, width, dashed) };
            };
        }

        // ------------------------------------------------------------ 描画値
        function visNodeFor(v2, exp) {
            var sel = selection();
            var glow = !exp && hl['node:' + v2.id];
            var forVis = glow && v2.shape === 'document'
                ? Object.assign({}, v2, { borderColor: tokens.ext, borderWidth: KC.SELECTED_NODE_BORDER }) : v2;
            var vis = M.toVisNode(forVis, {
                tokens: exp ? exportTokens() : tokens,
                selected: !!sel && sel.kind === 'node' && sel.id === v2.id,
                exporting: !!exp,
                card: makeCard(!!exp)
            });
            vis.v2 = v2;
            if (vis.shape === 'custom') customDirty = true;   // vis は custom の大きさを 1 回描いてから知る → 描いた後にもう 1 回描く
            if (glow) {
                vis.color = Object.assign({}, vis.color, { border: tokens.ext });
                vis.borderWidth = KC.SELECTED_NODE_BORDER;
                vis.shadow = { enabled: true, color: tokens.ext, size: 14, x: 0, y: 0 };
            }
            return vis;
        }
        function renderEdges(ids, exp) {
            var all = edges.get();
            if (!all.length || !network) return;
            var pairs = M.pairInfo(all.map(function (e) { return e.v2; }));
            var pos = network.getPositions();
            var want = ids ? new Set(ids.map(String)) : null;
            var t = exp ? exportTokens() : tokens;
            edges.update(all.filter(function (e) { return !want || want.has(String(e.id)); }).map(function (e) {
                var vis = M.toVisEdge(e.v2, {
                    tokens: t, exporting: !!exp, pair: pairs[e.id], from: pos[e.v2.source], to: pos[e.v2.target],
                    ghost: !exp && !!pending && pending.mode === 'reconnect' && pending.edgeId === String(e.id)
                });
                if (!exp && hl['edge:' + e.id]) {
                    vis.color = Object.assign({}, vis.color, { color: tokens.ext, hover: tokens.ext });
                    vis.width = (vis.width || KC.EDGE_WIDTH) + 2;
                }
                return vis;
            }));
        }
        function renderNodes(ids, exp) {
            var want = ids ? new Set(ids.map(String)) : null;
            var list = nodes.get().filter(function (n) { return !want || want.has(String(n.id)); });
            if (list.length) nodes.update(list.map(function (n) { return visNodeFor(n.v2, exp); }));
        }
        function renderAll(exp) { renderNodes(null, exp); renderEdges(null, exp); }

        // ------------------------------------------------------------ 盤の面（1 度だけ作る）
        function ensureNetwork(el) {
            if (network) {
                if (container.parentNode !== el) el.appendChild(container);
                return;
            }
            tokens = readTokens();
            container = document.createElement('div');
            container.className = 'mg-canvas';
            container.setAttribute('data-testid', 'graph-canvas');
            el.appendChild(container);
            network = new vis.Network(container, { nodes: nodes, edges: edges }, {
                nodes: { shape: 'box', borderWidth: KC.NODE_BORDER_WIDTH, margin: M.G.NODE_MARGIN, shadow: false,
                         font: { size: KC.NAME_FONT_PX, multi: 'markdown' } },
                edges: { width: KC.EDGE_WIDTH, selectionWidth: KC.SELECTED_EDGE_EXTRA, shadow: false,
                         smooth: M.smoothFor(undefined, null), font: { size: KC.EDGE_LABEL_FONT_PX, strokeWidth: 0, align: 'top' } },
                physics: { enabled: false },   // D-G3: 座標はいつも状態に持つ（物理演算はしない）
                // 操作の規則は canvas-kit（G-S1）。ノードは kit の dragMove が動かす（vis 自身には動かさせない）
                interaction: { dragView: false, zoomView: false, multiselect: false, selectConnectedEdges: false,
                               dragNodes: false, selectable: false, hover: false, keyboard: false }
            });
            window.network = network;
            window.nodes = nodes;
            window.edges = edges;
            container.addEventListener('pointerdown', function (e) { lastDownWorld = toWorld(e.clientX, e.clientY); }, true);
            container.addEventListener('pointermove', function (e) {
                pointerWorld = toWorld(e.clientX, e.clientY);
                if (pending && pending.mode === 'connect') network.redraw();
            });
            container.addEventListener('wheel', function (e) { lastWheelMode = e.deltaMode; }, { capture: true, passive: true });
            network.on('beforeDrawing', drawGrid);
            network.on('beforeDrawing', drawFrames);
            network.on('afterDrawing', function () {
                if (!customDirty) return;
                customDirty = false;
                setTimeout(function () { if (network) network.redraw(); }, 0);
            });
            network.on('afterDrawing', drawOverlay);
            kitHandle = KIT.attach(container, adapter());
            KIT.onThemeChange(function () {
                tokens = readTokens();
                renderAll(false);
                network.redraw();
                paintPaletteSwatches();
            });
        }

        function drawGrid(ctx) {
            if (exporting) return;
            var s = network.getScale(), v = viewSize();
            var tl = network.DOMtoCanvas({ x: 0, y: 0 }), br = network.DOMtoCanvas({ x: v.width, y: v.height });
            var g = KC.GRID;
            ctx.save();
            ctx.strokeStyle = tokens.lineSoft;
            ctx.lineWidth = 1 / s;
            ctx.beginPath();
            for (var x = Math.floor(tl.x / g) * g; x <= br.x; x += g) { ctx.moveTo(x, tl.y); ctx.lineTo(x, br.y); }
            for (var y = Math.floor(tl.y / g) * g; y <= br.y; y += g) { ctx.moveTo(tl.x, y); ctx.lineTo(br.x, y); }
            ctx.stroke();
            ctx.restore();
        }
        // 枠（入れ物）は線とノードの背面に描く。vis の枠のノードは大きさだけ持つ（graph-model の frameRenderer）
        function drawFrames(ctx) {
            var items = nodes.get().filter(function (n) { return M.isFrameNode(n.v2); });
            if (!items.length) return;
            var pos = network.getPositions(items.map(function (n) { return n.id; }));
            var sel = selection();
            var tk = exporting ? exportTokens() : tokens;
            items.forEach(function (n) {
                var p = pos[n.id];
                if (!p) return;
                var st = M.frameStyle(n.v2, tk, exporting);
                var selected = !exporting && !!sel && sel.kind === 'node' && sel.id === n.v2.id;
                if (!exporting && hl['node:' + n.v2.id]) { st.border = tokens.ext; st.borderWidth = KC.SELECTED_NODE_BORDER; }
                M.drawFrame(ctx, n.v2, p, st, selected);
            });
        }
        function traceGeometry(ctx, geo) {
            ctx.moveTo(geo.p0.x, geo.p0.y);
            if (geo.kind === 'cubic') ctx.bezierCurveTo(geo.c1.x, geo.c1.y, geo.c2.x, geo.c2.y, geo.p1.x, geo.p1.y);
            else if (geo.kind === 'quad') ctx.quadraticCurveTo(geo.c.x, geo.c.y, geo.p1.x, geo.p1.y);
            else ctx.lineTo(geo.p1.x, geo.p1.y);
        }
        function drawOverlay(ctx) {
            if (exporting) return;
            if (pending && pending.mode === 'connect' && pending.origin && pointerWorld) {
                ctx.save();
                ctx.strokeStyle = tokens.accent;
                ctx.lineWidth = KC.RUBBER_WIDTH;
                ctx.setLineDash([6, 4]);
                ctx.beginPath();
                traceGeometry(ctx, M.edgeGeometry(pending.origin, pointerWorld, M.smoothFor(undefined, null)));
                ctx.stroke();
                ctx.restore();
            }
            currentHandles().forEach(function (h) {
                var active = pending && ((pending.mode === 'connect' && pending.from === h.id && pending.side === h.side) ||
                    (pending.mode === 'reconnect' && pending.edgeId === h.id && pending.end === h.end));
                ctx.save();
                ctx.beginPath();
                ctx.arc(h.x, h.y, KC.HANDLE_RADIUS, 0, Math.PI * 2);
                ctx.fillStyle = active ? tokens.accent : tokens.bubbleAi;
                ctx.fill();
                ctx.lineWidth = KC.HANDLE_BORDER;
                ctx.strokeStyle = active ? tokens.accent : tokens.muted;
                ctx.stroke();
                ctx.restore();
            });
        }

        // ------------------------------------------------------------ 枠・接続口（旧 G-H0〜G-H2）
        var measureCtx = null;
        function measureText(text) {
            if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
            measureCtx.font = KC.NAME_FONT_PX + 'px ' + ((tokens && tokens.fontBody) || 'sans-serif');
            return measureCtx.measureText(text).width;
        }
        function frameOf(id) {
            var item = nodes.get(id);
            if (!item || !network) return null;
            if (item.v2.shape === 'frame' || (item.v2.shape === 'document' && !M.hasCard(item.v2))) {
                // 枠・文書の形（vis の custom）は大きさを v2 から（vis の外接矩形は custom では 50×50 のまま）
                var fp = network.getPositions([id])[id], sz = M.customSize(item.v2, measureText);
                return fp ? { left: fp.x - sz.width / 2, right: fp.x + sz.width / 2, top: fp.y - sz.height / 2, bottom: fp.y + sz.height / 2 } : null;
            }
            var bb;
            try { bb = network.getBoundingBox(id); } catch (e) { return null; }
            if (!bb || !isFinite(bb.left)) return null;
            var pos = network.getPositions([id])[id];
            return M.drawnFrame(bb, M.hasCard(item.v2) ? 'image' : item.v2.shape, pos);
        }
        function unionFrames() {
            var box = null;
            nodes.getIds().forEach(function (id) {
                var f = frameOf(id);
                if (!f) return;
                box = box ? { left: Math.min(box.left, f.left), right: Math.max(box.right, f.right),
                              top: Math.min(box.top, f.top), bottom: Math.max(box.bottom, f.bottom) } : f;
            });
            return box;
        }
        function edgeGeometryOf(item, pairs, positions) {
            var pos = positions || network.getPositions([item.v2.source, item.v2.target]);
            var a = pos[item.v2.source], b = pos[item.v2.target];
            if (!a || !b) return null;
            var pr = (pairs || M.pairInfo(edges.get().map(function (e) { return e.v2; })))[item.v2.id];
            return M.edgeGeometry(a, b, M.smoothFor(item.v2.lineShape, pr));
        }
        function currentHandles() {
            if (locked || exporting || !network) return [];
            var sel = selection();
            if (!sel) return [];
            if (sel.kind === 'node') {
                return M.handlePoints(frameOf(sel.id)).map(function (p) { return { x: p.x, y: p.y, id: sel.id, side: p.side }; });
            }
            var item = edges.get(sel.id);
            if (!item) return [];
            var geo = edgeGeometryOf(item);
            var ff = frameOf(item.v2.source), tf = frameOf(item.v2.target);
            if (!geo || !ff || !tf) return [];
            return M.reconnectPoints(geo, ff, tf, item.v2.width, KIT.handleHitRadius(network.getScale()))
                .map(function (p) { return { x: p.x, y: p.y, id: sel.id, end: p.end }; });
        }

        // ------------------------------------------------------------ 見る操作
        function setView(scale, position) {
            network.moveTo({ scale: scale, position: position, animation: false });
        }
        function fitAll() {
            if (!network) return;
            network.redraw();
            var v = viewSize();
            var fit = M.fitView(unionFrames(), v.width, Math.max(80, v.height - 2 * HUD_PAD_Y));
            setView(fit.scale, fit.center);
        }
        function zoomStep(dir) {
            if (!network) return;
            setView(KIT.nextZoom(network.getScale(), dir), network.getViewPosition());
        }

        // ------------------------------------------------------------ 盤を描く（render）
        function render(el, board, changes, opts) {
            ensureNetwork(el);
            opts = opts || {};
            var rev = typeof opts.revision === 'number' ? opts.revision : revision;
            var first = revision < 0 || !!opts.viewing !== !!render.viewing;
            render.viewing = !!opts.viewing;
            setLocked(!!opts.readonly || !!opts.viewing,
                      opts.viewing ? '過去の版を見ている間は描き換えられません（「今の版に戻る」で戻ります）'
                                   : '読み取りだけで開いています');
            if (opts.doc && opts.doc.name) docName = opts.doc.name;
            var docChanged = opts.doc && render.docId !== opts.doc.doc_id;
            if (opts.doc) render.docId = opts.doc.doc_id;
            if (docChanged) { guard = {}; layoutUndo = null; hl = {}; paintLayoutUndo(); }
            sync(board || {}, rev, !!opts.viewing);
            revision = rev;
            if (first || docChanged) fitAll();
            afterSync();
        }

        function sync(board, rev, viewing) {
            var rawNodes = Array.isArray(board.nodes) ? board.nodes : [];
            var rawEdges = Array.isArray(board.edges) ? board.edges : [];
            var guarded = function (id) { return !viewing && guard[id] !== undefined && rev < guard[id]; };
            var positions = network.getPositions();
            var keepN = {};
            var upN = [], moves = [];
            rawNodes.forEach(function (raw) {
                if (!raw || typeof raw.id !== 'string') return;
                keepN[raw.id] = true;
                if (guarded(raw.id) || (dragState && dragState.id === raw.id)) return;
                var v2 = M.normalizeNode(raw);
                var cur = nodes.get(raw.id);
                var pos = M.nodePosition(raw);
                if (!cur || JSON.stringify(cur.v2) !== JSON.stringify(v2)) {
                    var vis = visNodeFor(v2);
                    if (!cur && pos) { vis.x = pos.x; vis.y = pos.y; }
                    upN.push(vis);
                }
                if (cur && pos) {
                    var p = positions[raw.id];
                    if (!p || p.x !== pos.x || p.y !== pos.y) moves.push({ id: raw.id, x: pos.x, y: pos.y });
                }
            });
            var goneN = nodes.getIds().filter(function (id) { return !keepN[String(id)] && !guarded(String(id)); });
            if (goneN.length) nodes.remove(goneN);
            if (upN.length) nodes.update(upN);
            moves.forEach(function (m) { try { network.moveNode(m.id, m.x, m.y); } catch (e) { /* 消えた */ } });

            var keepE = {}, upE = [];
            rawEdges.forEach(function (raw) {
                if (!raw || typeof raw.id !== 'string') return;
                keepE[raw.id] = true;
                if (guarded(raw.id)) return;
                var v2 = M.normalizeEdge(raw);
                var cur = edges.get(raw.id);
                if (!cur || JSON.stringify(cur.v2) !== JSON.stringify(v2)) upE.push({ id: v2.id, v2: v2, from: v2.source, to: v2.target });
            });
            var goneE = edges.getIds().filter(function (id) { return !keepE[String(id)] && !guarded(String(id)); });
            if (goneE.length) edges.remove(goneE);
            if (upE.length) edges.update(upE);
            Object.keys(guard).forEach(function (id) { if (rev >= guard[id]) delete guard[id]; });
            renderEdges();
        }

        function afterSync() {
            var sel = selection();
            if (sel && !(sel.kind === 'node' ? nodes.get(sel.id) : edges.get(sel.id))) {
                network.unselectAll();
                sel = null;
                onSelectionChanged();
            }
            if (wantSelect && (wantSelect.kind === 'node' ? nodes.get(wantSelect.id) : edges.get(wantSelect.id))) {
                var w = wantSelect;
                wantSelect = null;
                if (w.kind === 'node') network.selectNodes([w.id], false); else network.selectEdges([w.id]);
                onSelectionChanged();
            } else if (insp) {
                refreshInspector();
            }
            paintStatus();
            network.redraw();
        }

        function setLocked(on, why) {
            if (on && pending) cancelPending();
            locked = on;
            lockText = on ? why : '';
            paintPaletteEnabled();
        }

        // ------------------------------------------------------------ 光らせる（highlight）
        function highlight(keys) {
            var before = Object.keys(hl);
            hl = {};
            (keys || []).forEach(function (k) { if (typeof k === 'string') hl[k] = true; });
            if (!network) return;
            var touched = before.concat(Object.keys(hl));
            var nids = [], eids = [];
            touched.forEach(function (k) {
                if (k.indexOf('node:') === 0 && nodes.get(k.slice(5))) nids.push(k.slice(5));
                else if (k.indexOf('edge:') === 0 && edges.get(k.slice(5))) eids.push(k.slice(5));
            });
            if (nids.length) renderNodes(nids);
            if (eids.length) renderEdges(eids);
            network.redraw();
        }

        // ------------------------------------------------------------ 送る
        function send(ops, note, ids) {
            if (locked) { setStatus(lockText, 'err'); return Promise.resolve({ ok: false, code: 'readonly' }); }
            counts.write++;
            return S.write(ops, note ? { note: note } : undefined).then(function (r) {
                if (r && r.ok && typeof r.revision === 'number') (ids || []).forEach(function (id) { guard[id] = r.revision; });
                if (!r || r.ok === false) console.info(LOG + ' write was not applied (' + (r && (r.code || r.message)) + ')');
                return r;
            });
        }

        // ------------------------------------------------------------ 手の操作 → op
        function estimateSize(label) {
            var longest = String(label || '').split('\n').reduce(function (m, s) { return Math.max(m, s.length); }, 0);
            return { width: Math.max(70, longest * 12 + 24), height: 44 };
        }
        function addNodeOfType(type) {
            if (refuseWhileLocked()) return;
            var id = newId('n-', nodes);
            var v = viewSize();
            var tl = network.DOMtoCanvas({ x: 0, y: 0 }), br = network.DOMtoCanvas({ x: v.width, y: v.height });
            var frames = nodes.getIds().map(frameOf).filter(Boolean);
            var spot = M.findPlacement({ left: tl.x, right: br.x, top: tl.y, bottom: br.y }, estimateSize(NEW_NODE_LABEL), frames, network.getScale());
            if (!spot.found) console.info(LOG + ' no free spot in the visible area; placed at the center (G-E1)');
            var op = { action: 'add_node', target_id: id, label: NEW_NODE_LABEL, type: type, shape: 'box',
                       x: round1(spot.x), y: round1(spot.y) };
            if (DATA.TYPE_BORDER[type]) op.borderColor = DATA.TYPE_BORDER[type];
            wantSelect = { kind: 'node', id: id };
            send([op]).then(function (r) { if (r && r.ok) setStatus(NEW_NODE_LABEL + '（' + type + '）を置きました'); });
        }

        // 枠・文書の形を置く（構造図の部品）。枠は 360×240 の大きさ・紫（データ色の control）の枠線で置く
        function addStructural(kind) {
            if (refuseWhileLocked()) return;
            var isFrame = kind === 'frame';
            var id = newId(isFrame ? 'f-' : 'n-', nodes);
            var v = viewSize();
            var tl = network.DOMtoCanvas({ x: 0, y: 0 }), br = network.DOMtoCanvas({ x: v.width, y: v.height });
            var size = isFrame ? { width: 360, height: 240 } : { width: 120, height: 90 };
            var spot = M.findPlacement({ left: tl.x, right: br.x, top: tl.y, bottom: br.y }, size,
                                       nodes.getIds().map(frameOf).filter(Boolean), network.getScale());
            var op = { action: 'add_node', target_id: id, label: isFrame ? '枠' : '文書', type: 'concept',
                       shape: kind, x: round1(spot.x), y: round1(spot.y) };
            if (isFrame) { op.width = size.width; op.height = size.height; op.borderColor = DATA.TYPE_BORDER.control; }
            wantSelect = { kind: 'node', id: id };
            send([op]).then(function (r) { if (r && r.ok) setStatus((isFrame ? '枠' : '文書の形') + 'を置きました'); });
        }

        function refuseWhileLocked() {
            if (!locked) return false;
            setStatus(lockText, 'err');
            return true;
        }

        function deleteSelection() {
            if (refuseWhileLocked()) return;
            var sel = selection();
            if (!sel) return;
            pending = null;
            if (sel.kind === 'node') {
                var n = nodes.get(sel.id);
                if (!n) return;
                var msg = (n.v2.label || n.v2.id) + ' を消しました';
                send([{ action: 'delete_node', target_id: sel.id }]).then(function (r) { if (r && r.ok) setStatus(msg); });
            } else {
                var e = edges.get(sel.id);
                if (!e) return;
                var emsg = labelOf(e.v2.source) + ' → ' + labelOf(e.v2.target) + ' の線を消しました';
                send([{ action: 'delete_edge', target_id: sel.id }]).then(function (r) { if (r && r.ok) setStatus(emsg); });
            }
            network.unselectAll();
            onSelectionChanged();
        }

        function startHandle(target) {
            if (refuseWhileLocked()) return;
            if (target.end) {
                pending = { mode: 'reconnect', edgeId: String(target.id), end: target.end };
                renderEdges([target.id]);
                setStatus('つなぎ直す先のノードをクリックしてください（Esc で取り消し）');
            } else {
                var hs = currentHandles().filter(function (h) { return h.id === target.id && !h.end; });
                var origin = hs[0] || null;
                if (lastDownWorld && origin) {
                    hs.forEach(function (h) {
                        if (Math.hypot(h.x - lastDownWorld.x, h.y - lastDownWorld.y) < Math.hypot(origin.x - lastDownWorld.x, origin.y - lastDownWorld.y)) origin = h;
                    });
                }
                pending = { mode: 'connect', from: String(target.id), origin: origin && { x: origin.x, y: origin.y }, side: origin && origin.side };
                setStatus('線を張る相手のノードをクリックしてください（Esc で取り消し）');
            }
            network.redraw();
        }
        function cancelPending() {
            if (!pending) return;
            var was = pending.mode === 'reconnect' ? pending.edgeId : null;
            pending = null;
            if (was && network) renderEdges([was]);
            setStatus('');
            if (network) network.redraw();
        }
        function connectTo(target) {
            if (!pending || target.kind !== 'node') return;
            if (refuseWhileLocked()) return;
            var p = pending;
            pending = null;
            var dst = String(target.id);
            if (p.mode === 'connect') {
                if (dst === p.from) { setStatus('同じノードには線を張れません'); network.redraw(); return; }
                var id = newId('e-', edges);
                wantSelect = null;
                send([{ action: 'add_edge', target_id: id, source: p.from, target: dst }]).then(function (r) {
                    if (r && r.ok) setStatus(labelOf(p.from) + ' → ' + labelOf(dst) + ' に線を張りました');
                });
                network.redraw();
                return;
            }
            var item = edges.get(p.edgeId);
            if (!item) { network.redraw(); return; }
            var other = p.end === 'from' ? item.v2.target : item.v2.source;
            if (dst === other) { renderEdges([p.edgeId]); setStatus('同じノードには線を張れません'); network.redraw(); return; }
            var op = { action: 'update_edge', target_id: p.edgeId };
            if (p.end === 'from') op.source = dst; else op.target = dst;
            renderEdges([p.edgeId]);
            send([op]).then(function (r) {
                if (r && r.ok) setStatus(labelOf(op.source || item.v2.source) + ' → ' + labelOf(op.target || item.v2.target) + ' につなぎ直しました');
            });
        }

        function isFrameId(id) { var n = nodes.get(id); return !!n && M.isFrameNode(n.v2); }
        function frameRects() {
            return nodes.getIds().filter(isFrameId).map(function (id) {
                var f = frameOf(id);
                return f ? { id: String(id), left: f.left, right: f.right, top: f.top, bottom: f.bottom } : null;
            }).filter(Boolean);
        }
        // 点の下にある枠でないノード（描いた枠の中）。見つからなければ null
        function nodeUnder(w) {
            var found = null;
            nodes.getIds().forEach(function (id) {
                if (found || isFrameId(id)) return;
                var f = frameOf(id);
                if (f && w.x >= f.left && w.x <= f.right && w.y >= f.top && w.y <= f.bottom) found = String(id);
            });
            return found;
        }
        function frameChromeAt(w) {
            var scale = network.getScale();
            var hits = frameRects().filter(function (r) { return M.onFrameChrome(r, w, scale); });
            hits.sort(function (a, b) { return (a.right - a.left) * (a.bottom - a.top) - (b.right - b.left) * (b.bottom - b.top); });
            return hits.length ? hits[0].id : null;
        }

        function adapter() {
            return {
                hitTest: function (cx, cy) {
                    var v = viewSize();
                    var dom = { x: cx - v.left, y: cy - v.top };
                    var w = network.DOMtoCanvas(dom);
                    var hs = currentHandles();
                    var i = KIT.hitHandle(hs, w.x, w.y, network.getScale());
                    if (i >= 0) {
                        var h = hs[i];
                        return h.end ? { kind: 'handle', id: h.id, end: h.end, owner: 'edge' } : { kind: 'handle', id: h.id, owner: 'node' };
                    }
                    var nid = network.getNodeAt(dom);
                    if (nid !== undefined && !isFrameId(nid)) return { kind: 'node', id: String(nid) };
                    var inner = nodeUnder(w);             // 枠の中のノード（vis は枠を上に返すことがある）
                    if (inner) return { kind: 'node', id: inner };
                    var fid = frameChromeAt(w);
                    if (fid) return { kind: 'node', id: fid };
                    var eid = network.getEdgeAt(dom);
                    if (eid !== undefined) return { kind: 'edge', id: String(eid) };
                    return { kind: 'background' };
                },
                panBy: function (dx, dy) {
                    var s = network.getScale(), p = network.getViewPosition();
                    setView(s, { x: p.x - dx / s, y: p.y - dy / s });
                },
                zoomAt: function (factor, cx, cy) {
                    var s = network.getScale(), s2 = KIT.clampZoom(s * factor);
                    if (s2 === s) return;
                    var v = viewSize();
                    var dom = { x: cx - v.left, y: cy - v.top };
                    var w = network.DOMtoCanvas(dom);
                    setView(s2, { x: w.x - (dom.x - v.width / 2) / s2, y: w.y - (dom.y - v.height / 2) / s2 });
                },
                scrollBy: function (dx, dy) {
                    var v = viewSize(), s = network.getScale();
                    var px = M.wheelPixels(dx, lastWheelMode, v.width), py = M.wheelPixels(dy, lastWheelMode, v.height);
                    var p = network.getViewPosition();
                    setView(s, { x: p.x + px / s, y: p.y + py / s });
                    return true;
                },
                select: function (target) {
                    if (target.kind === 'node' && nodes.get(target.id)) network.selectNodes([target.id], false);
                    else if (target.kind === 'edge' && edges.get(target.id)) network.selectEdges([target.id]);
                    onSelectionChanged();
                },
                clearSelection: function () { network.unselectAll(); onSelectionChanged(); },
                deleteSelection: deleteSelection,
                cancelPending: cancelPending,
                handle: startHandle,
                connectTo: connectTo,
                dragStart: function (target) {
                    var pos = target && nodes.get(target.id) ? network.getPositions([target.id])[target.id] : null;
                    dragState = pos ? { id: String(target.id), from: pos, scale: network.getScale() || 1, members: {} } : null;
                    if (dragState && isFrameId(target.id)) {   // 枠ごと動く: 中身の出発点も控える
                        var mids = nodes.get().filter(function (n) { return n.v2.parent === dragState.id; }).map(function (n) { return n.id; });
                        var mpos = mids.length ? network.getPositions(mids) : {};
                        mids.forEach(function (id) { if (mpos[id]) dragState.members[id] = { x: mpos[id].x, y: mpos[id].y }; });
                    }
                    if (!pos) { console.info(LOG + ' dragStart for an unknown node; ignored', target && target.id); return; }
                    S.busy(true);  // §7.1: 手の途中は描き直さない
                },
                dragMove: function (target, dx, dy) {
                    if (!dragState) return;
                    network.moveNode(dragState.id, dragState.from.x + dx / dragState.scale, dragState.from.y + dy / dragState.scale);
                    var touched = [dragState.id];
                    Object.keys(dragState.members).forEach(function (id) {
                        var m = dragState.members[id];
                        network.moveNode(id, m.x + dx / dragState.scale, m.y + dy / dragState.scale);
                        touched.push(id);
                    });
                    renderEdges(touched.reduce(function (acc, id) { return acc.concat(edgesOfNode(id)); }, []));
                },
                dragEnd: function (target, cancelled) {
                    var d = dragState;
                    if (!d) return;
                    if (cancelled) console.info(LOG + ' drag was cancelled (pointer lost); the node stays where it was dropped', d.id);
                    var now = network.getPositions([d.id])[d.id];
                    var memberIds = Object.keys(d.members || {});
                    renderEdges([d.id].concat(memberIds).reduce(function (acc, id) { return acc.concat(edgesOfNode(id)); }, []));
                    onSelectionChanged();
                    if (!now || (now.x === d.from.x && now.y === d.from.y)) { dragState = null; S.busy(false); return; }
                    var positions = {};
                    positions[d.id] = { x: round1(now.x), y: round1(now.y) };
                    network.moveNode(d.id, positions[d.id].x, positions[d.id].y);
                    memberIds.forEach(function (id) {       // 中身は同じ束に座標を書く（盤が二重に動かさない）
                        var mp = network.getPositions([id])[id];
                        if (!mp) return;
                        positions[id] = { x: round1(mp.x), y: round1(mp.y) };
                        network.moveNode(id, positions[id].x, positions[id].y);
                    });
                    // 離したときに 1 つの move_nodes（§7.2）。返るまで busy を下ろさない（跳ね戻りを防ぐ）
                    var ops = [{ action: 'move_nodes', positions: positions }];
                    var reparent = reparentOp(d.id, now);
                    if (reparent) ops.push(reparent);
                    send(ops, null, [d.id].concat(memberIds)).then(function () {
                        dragState = null;
                        S.busy(false);
                    }, function () { dragState = null; S.busy(false); });
                },
                isLocked: function () { return locked; },
                lockReason: function () { return lockText; },
                isPending: function () { return !!pending; },
                hasSelection: function () { return !!selection(); },
                notify: function (m) { setStatus(m); }
            };
        }

        // ------------------------------------------------------------ 選択とプロパティ
        // 離した所の枠へ入れる・枠の外へ出す（枠でないノードだけ。変わらなければ null）
        function reparentOp(id, center) {
            var item = nodes.get(id);
            if (!item || M.isFrameNode(item.v2) || !frameRects().length) return null;
            var target = M.frameContaining(frameRects(), center) || '';
            if (target === (item.v2.parent || '')) return null;
            setStatus(target ? labelOf(id) + ' を枠「' + labelOf(target) + '」に入れました' : labelOf(id) + ' を枠から出しました');
            return { action: 'update_node', target_id: id, parent: target };
        }

        function onSelectionChanged() {
            var sel = selection();
            var cardIds = [];
            if (lastCardSelected && nodes.get(lastCardSelected)) cardIds.push(lastCardSelected);
            lastCardSelected = null;
            if (sel && sel.kind === 'node') {
                var it = nodes.get(sel.id);
                if (it && M.hasCard(it.v2)) { lastCardSelected = sel.id; if (cardIds.indexOf(sel.id) < 0) cardIds.push(sel.id); }
            }
            if (cardIds.length) renderNodes(cardIds);
            var same = insp && sel && insp.sel.kind === sel.kind && insp.sel.id === sel.id;
            if (!same) {
                if (insp) flushInspector();
                S.select(sel);  // プロパティのタブに inspector を描き直す（選択が変わったときだけ）
            }
            paintStatus();
            if (network) network.redraw();
        }

        function field(label, input, extra) {
            var row = document.createElement('label');
            row.className = 'mg-field';
            var cap = document.createElement('span');
            cap.className = 'mg-field-label';
            cap.textContent = label;
            row.appendChild(cap);
            row.appendChild(input);
            (extra || []).forEach(function (x) { row.appendChild(x); });
            return row;
        }
        function mk(tag, attrs) {
            var el = document.createElement(tag);
            Object.keys(attrs || {}).forEach(function (k) {
                if (k === 'text') el.textContent = attrs[k];
                else if (k === 'class') el.className = attrs[k];
                else el.setAttribute(k, attrs[k]);
            });
            return el;
        }
        function selectOf(options, name) {
            var s = mk('select', { class: 'ms-field-v', 'data-field': name });
            options.forEach(function (o) { s.appendChild(mk('option', { value: o[0], text: o[1] })); });
            return s;
        }

        // 欄の確定（§7.2）: 文字は input で busy・1 秒止まる／blur／Enter で送る。選ぶ欄は change ですぐ送る
        function bindText(f, onEnter) {
            f.el.addEventListener('input', function () {
                f.dirty = true;
                S.busy(true);
                clearTimeout(f.timer);
                f.timer = setTimeout(function () { commitField(f); }, COMMIT_IDLE_MS);
                if (f.onInput) f.onInput();
            });
            f.el.addEventListener('blur', function () { commitField(f); });
            f.el.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' && !e.isComposing && onEnter(e)) { e.preventDefault(); commitField(f); }
            });
        }
        function bindChange(f) {
            f.el.addEventListener('change', function () { f.dirty = true; commitField(f); });
            if (f.el.type === 'color') {
                f.el.addEventListener('input', function () {
                    f.dirty = true;
                    S.busy(true);
                    clearTimeout(f.timer);
                    f.timer = setTimeout(function () { commitField(f); }, COMMIT_IDLE_MS);
                    if (f.onInput) f.onInput();
                });
            }
        }
        function commitField(f) {
            clearTimeout(f.timer);
            f.timer = null;
            if (!f.dirty || !insp || insp.fields.indexOf(f) < 0) { if (!anyFieldPending()) S.busy(false); return; }
            f.dirty = false;
            var sel = insp.sel;
            var patch = f.patch();
            if (patch === null) { if (!anyFieldPending()) S.busy(false); return; }
            var isNode = sel.kind === 'node';
            var item = isNode ? nodes.get(sel.id) : edges.get(sel.id);
            if (!item) { if (!anyFieldPending()) S.busy(false); return; }
            // 頁が自分で描く（返りの版が来るまで）。op の当て方ではなく、欄の値をそのまま見せるだけ
            var v2 = isNode ? M.normalizeNode(Object.assign({}, item.v2, patch.local || patch.op)) :
                              M.normalizeEdge(Object.assign({}, item.v2, patch.local || patch.op));
            if (isNode) { nodes.update(Object.assign(visNodeFor(v2), { id: v2.id })); renderEdges(edgesOfNode(v2.id)); }
            else { edges.update({ id: v2.id, v2: v2 }); renderEdges([v2.id]); }
            var op = Object.assign({ action: isNode ? 'update_node' : 'update_edge', target_id: sel.id }, patch.op);
            send([op], null, [sel.id]).then(function () { if (!anyFieldPending()) S.busy(false); },
                                            function () { if (!anyFieldPending()) S.busy(false); });
        }
        function anyFieldPending() {
            return !!insp && insp.fields.some(function (f) { return f.dirty; });
        }
        function flushInspector() {
            if (!insp) return;
            insp.fields.forEach(function (f) { if (f.dirty) commitField(f); });
        }

        function showColor(input, textEl, value, kind) {
            var hex = M.canonicalHex(value, kind === 'background');
            input.value = hex || (kind === 'edge' ? DATA.EDGE : (kind === 'background' ? DATA.NODE_BACKGROUND : (kind === 'text' ? DATA.NODE_TEXT : DATA.DEFAULT_BORDER)));
            textEl.textContent = kind && M.isDefaultColor(kind, value) ? COLOR_DEFAULT_TEXT : (value == null ? '' : String(value));
        }
        function readWidth(input) {
            var w = parseFloat(input.value);
            return isFinite(w) && w > 0 ? w : null;
        }
        function arrowsOption(value) {
            var s = typeof value === 'string' ? value.replace(/\s+/g, '') : 'to';
            if (s === '') return 'none';
            return ['to', 'from', 'to,from', 'none'].indexOf(s) >= 0 ? s : (s === 'from,to' ? 'to,from' : 'to');
        }

        function inspector(el, sel) {
            insp = null;
            if (!sel) return;
            var item = sel.kind === 'node' ? nodes.get(sel.id) : edges.get(sel.id);
            if (!item) return;
            var box = mk('div', { class: 'mg-insp', 'data-kind': sel.kind, 'data-id': sel.id });
            var head = mk('div', { class: 'mg-insp-title', text: sel.kind === 'node' ? 'ノードの編集' : '線の編集' });
            head.appendChild(mk('span', { class: 'mg-insp-id', text: sel.id }));
            box.appendChild(head);
            var fields = [];
            var add = function (f) { fields.push(f); return f; };
            if (sel.kind === 'node') buildNodeFields(box, add, item); else buildEdgeFields(box, add);
            var del = mk('button', { class: 'ms-btn sm danger mg-del', type: 'button',
                                     text: sel.kind === 'node' ? 'このノードを消す' : 'この線を消す' });
            del.addEventListener('click', deleteSelection);
            box.appendChild(del);
            el.appendChild(box);
            insp = { sel: sel, fields: fields, el: box };
            fillInspector();
            paintPaletteEnabled();
        }

        function buildNodeFields(box, add, item) {
            var label = add({ name: 'label', el: mk('textarea', { class: 'ms-field-v', rows: '2', 'data-field': 'label' }) });
            label.patch = function () { return { op: { label: label.el.value } }; };
            bindText(label, function (e) { return !e.shiftKey; });   // Enter で確定・Shift+Enter で改行
            box.appendChild(field('テキスト（ラベル）', label.el));

            var shape = add({ name: 'shape', el: selectOf(SHAPES, 'shape') });
            shape.patch = function () { return { op: { shape: shape.el.value } }; };
            bindChange(shape);
            box.appendChild(field('形', shape.el));

            var dashed = add({ name: 'dashed', el: selectOf([['solid', '実線'], ['dashed', '破線']], 'dashed') });
            dashed.patch = function () { return { op: { dashed: dashed.el.value === 'dashed' } }; };
            bindChange(dashed);
            box.appendChild(field('枠線の種類', dashed.el));

            var rounded = add({ name: 'rounded', el: mk('input', { type: 'checkbox', 'data-field': 'rounded' }) });
            rounded.patch = function () { return { op: { rounded: !!rounded.el.checked } }; };
            bindChange(rounded);
            box.appendChild(field('角を丸くする', rounded.el));

            [['backgroundColor', '背景', 'background'], ['borderColor', '枠線', null], ['textColor', '文字', 'text']].forEach(function (c) {
                var f = add({ name: c[0], kind: c[2], el: mk('input', { type: 'color', class: 'mg-color', 'data-field': c[0] }),
                              text: mk('span', { class: 'mg-color-text' }) });
                f.patch = function () { var o = {}; o[c[0]] = f.el.value; return { op: o }; };
                f.onInput = function () { f.text.textContent = f.el.value; };
                bindChange(f);
                box.appendChild(field('色: ' + c[1], f.el, [f.text]));
            });

            var bw = add({ name: 'borderWidth', el: mk('input', { type: 'number', class: 'ms-field-v', min: '0.5', max: '10', step: '0.5', 'data-field': 'borderWidth' }) });
            bw.patch = function () { var w = readWidth(bw.el); return w === null ? null : { op: { borderWidth: w } }; };
            bindText(bw, function () { return true; });
            box.appendChild(field('枠線の太さ', bw.el));

            [['width', '幅'], ['height', '高さ']].forEach(function (c) {
                var f = add({ name: c[0], el: mk('input', { type: 'number', class: 'ms-field-v', min: '10', step: '10', 'data-field': c[0],
                                                           placeholder: '自動（ラベルから）' }) });
                f.patch = function () {
                    var v = parseFloat(f.el.value), local = {}, op = {};
                    if (isFinite(v) && v > 0) { op[c[0]] = v; local[c[0]] = v; return { op: op }; }
                    local[c[0]] = null;                          // 空 → 指定を外す（ラベルから決まる大きさへ戻る）
                    return { op: { unset: [c[0]] }, local: local };
                };
                bindText(f, function () { return true; });
                box.appendChild(field('大きさ: ' + c[1], f.el));
            });

            if (item && !M.isFrameNode(item.v2)) {                   // 枠の中に入れる（枠は入れ子にしない）
                var opts = [['', '（枠に入れない）']].concat(nodes.get().filter(function (n) { return M.isFrameNode(n.v2); })
                    .map(function (n) { return [String(n.id), (n.v2.label || String(n.id)).split('\n')[0]]; }));
                var parent = add({ name: 'parent', el: selectOf(opts, 'parent') });
                parent.patch = function () { return { op: { parent: parent.el.value } }; };
                bindChange(parent);
                box.appendChild(field('入っている枠', parent.el));
            }

            var type = add({ name: 'type', el: selectOf(Object.keys(DATA.TYPE_BORDER).map(function (t) { return [t, t]; }), 'type') });
            type.patch = function () {
                var o = { type: type.el.value };
                if (DATA.TYPE_BORDER[o.type]) o.borderColor = DATA.TYPE_BORDER[o.type];  // 種別の枠線色へ連動（旧どおり）
                return { op: o };
            };
            bindChange(type);
            box.appendChild(field('タイプ（UML）', type.el));

            var desc = add({ name: 'description', el: mk('textarea', { class: 'ms-field-v', rows: '5', 'data-field': 'description',
                                                                      placeholder: 'Markdown で説明を書けます' }) });
            var preview = mk('div', { class: 'mg-md-preview' });
            desc.patch = function () { return { op: { description: desc.el.value } }; };
            desc.onInput = function () { renderPreview(preview, desc.el.value); };
            desc.preview = preview;
            bindText(desc, function (e) { return e.ctrlKey || e.metaKey; });  // 説明は複数行: Ctrl+Enter で確定
            box.appendChild(field('説明（Markdown）', desc.el, [preview]));
        }

        function buildEdgeFields(box, add) {
            var label = add({ name: 'label', el: mk('input', { type: 'text', class: 'ms-field-v', 'data-field': 'label' }) });
            label.patch = function () { return { op: { label: label.el.value } }; };
            bindText(label, function () { return true; });
            box.appendChild(field('テキスト（ラベル）', label.el));

            var color = add({ name: 'color', kind: 'edge', el: mk('input', { type: 'color', class: 'mg-color', 'data-field': 'color' }),
                              text: mk('span', { class: 'mg-color-text' }) });
            color.patch = function () { return { op: { color: color.el.value }, local: { color: { color: color.el.value } } }; };
            color.onInput = function () { color.text.textContent = color.el.value; };
            bindChange(color);
            box.appendChild(field('色: 線', color.el, [color.text]));

            var width = add({ name: 'width', el: mk('input', { type: 'number', class: 'ms-field-v', min: '0.5', max: '10', step: '0.5', 'data-field': 'width' }) });
            width.patch = function () { var w = readWidth(width.el); return w === null ? null : { op: { width: w } }; };
            bindText(width, function () { return true; });
            box.appendChild(field('線の太さ', width.el));

            var dashes = add({ name: 'dashes', el: selectOf([['false', '実線'], ['true', '破線']], 'dashes') });
            dashes.patch = function () { return { op: { dashes: dashes.el.value === 'true' } }; };
            bindChange(dashes);
            box.appendChild(field('線の種類', dashes.el));

            var shape = add({ name: 'lineShape', el: selectOf([['curve', '曲線'], ['straight', '直線']], 'lineShape') });
            shape.patch = function () { return { op: { lineShape: shape.el.value } }; };
            bindChange(shape);
            box.appendChild(field('線の形', shape.el));

            var arrows = add({ name: 'arrows', el: selectOf(ARROWS, 'arrows') });
            arrows.patch = function () { return { op: { arrows: arrows.el.value } }; };
            bindChange(arrows);
            box.appendChild(field('矢印の向き', arrows.el));
        }

        function renderPreview(el, desc) {
            if (desc) el.innerHTML = CompMd.render(desc);   // CompMd が無害化する（キットの 1 つ・U-9）
            else el.innerHTML = '<p class="mg-preview-empty">説明はありません。</p>';
        }

        // 欄の値を盤に合わせる（入力中・未確定の欄〈dirty〉は触らない＝相手の変更が来ても入力が消えない）。
        // フォーカスがあるだけで打っていない欄は合わせる（古い値のまま打ち始めて相手の変更を上書きしないため）
        function fillInspector() {
            if (!insp) return;
            var sel = insp.sel;
            var item = sel.kind === 'node' ? nodes.get(sel.id) : edges.get(sel.id);
            if (!item) return;
            var v2 = item.v2;
            insp.fields.forEach(function (f) {
                if (f.dirty) return;
                var v = v2[f.name];
                if (f.el.type === 'color') { showColor(f.el, f.text, f.name === 'color' ? M.edgeColorValue(v2) : v, f.kind); return; }
                if (f.el.type === 'checkbox') { f.el.checked = v === true || v === 'true'; return; }
                if (f.name === 'dashed') { f.el.value = v === true || v === 'true' ? 'dashed' : 'solid'; return; }
                if (f.name === 'dashes') { f.el.value = v === true || v === 'true' ? 'true' : 'false'; return; }
                if (f.name === 'arrows') { f.el.value = arrowsOption(v); return; }
                if (f.name === 'lineShape') { f.el.value = KIT.effectiveLineShape(v); return; }
                f.el.value = v == null ? '' : String(v);
                if (f.preview) renderPreview(f.preview, f.el.value);
            });
        }
        function refreshInspector() {
            if (!insp) return;
            if (!insp.el.isConnected) { insp = null; return; }
            fillInspector();
        }

        // ------------------------------------------------------------ 自動整列・クリア
        function measureNode(n) {
            if (n.v2.shape === 'document' && !M.hasCard(n.v2)) {
                var fr = frameOf(n.id);
                if (fr) return { width: fr.right - fr.left, height: fr.bottom - fr.top };
            }
            try {
                var bb = network.getBoundingBox(n.id);
                if (bb && isFinite(bb.left) && bb.right > bb.left && bb.bottom > bb.top) return { width: bb.right - bb.left, height: bb.bottom - bb.top };
            } catch (e) { /* 未描画 */ }
            console.info(LOG + ' node ' + n.id + ' has no bounding box yet; layout uses an estimated size');
            return estimateSize(n.v2.label);
        }
        function runAutoLayout() {
            if (refuseWhileLocked()) return;
            var all = nodes.get().filter(function (n) { return !M.isFrameNode(n.v2); });   // 枠は動かさない（中身を並べたあと、枠は手で合わせる）
            if (!all.length) { setStatus('整列するノードがありません。'); return; }
            var before = network.getPositions();
            var laidOut = {};
            all.forEach(function (n) { laidOut[String(n.id)] = true; });
            var result = CompLayout.computeLayout({
                nodes: all.map(function (n) { var s = measureNode(n); return { id: String(n.id), width: s.width, height: s.height }; }),
                edges: edges.get().filter(function (e) { return laidOut[String(e.v2.source)] && laidOut[String(e.v2.target)]; })
                    .map(function (e) { return { from: String(e.v2.source), to: String(e.v2.target) }; })
            }, { direction: 'LR' });
            var positions = {}, undo = {}, ids = [];
            all.forEach(function (n) {
                var p = result.positions[String(n.id)], b = before[n.id];
                if (!p || (b && b.x === p.x && b.y === p.y)) return;
                positions[n.id] = { x: p.x, y: p.y };
                undo[n.id] = b ? { x: b.x, y: b.y } : null;
                ids.push(String(n.id));
            });
            if (!ids.length) { setStatus('すでに整列済みです（動かすノードはありません）。'); return; }
            ids.forEach(function (id) { network.moveNode(id, positions[id].x, positions[id].y); });
            renderEdges();
            fitAll();
            send([{ action: 'move_nodes', positions: positions }], '自動整列', ids).then(function (r) {
                if (r && r.ok) {
                    layoutUndo = undo;
                    setStatus('自動整列しました（ノード ' + ids.length + '・交差 ' + result.crossings + '）');
                }
                paintLayoutUndo();
            });
        }
        function undoLayout() {
            if (refuseWhileLocked() || !layoutUndo) return;
            var positions = {}, ids = [];
            Object.keys(layoutUndo).forEach(function (id) {
                if (layoutUndo[id] && nodes.get(id)) { positions[id] = layoutUndo[id]; ids.push(id); }
            });
            layoutUndo = null;
            paintLayoutUndo();
            if (!ids.length) return;
            ids.forEach(function (id) { network.moveNode(id, positions[id].x, positions[id].y); });
            renderEdges();
            send([{ action: 'move_nodes', positions: positions }], '整列を戻す', ids).then(function (r) {
                if (r && r.ok) setStatus('整列する前の配置に戻しました');
            });
        }
        function clearAll(btn) {
            if (refuseWhileLocked()) return;
            var ids = nodes.getIds().map(String);
            if (!ids.length) { setStatus('消すノードがありません。'); return; }
            if (Date.now() - clearArmed > CLEAR_CONFIRM_MS) {
                clearArmed = Date.now();
                btn.textContent = 'もう一度押すと全部消す';
                setTimeout(function () { if (Date.now() - clearArmed >= CLEAR_CONFIRM_MS) btn.textContent = 'クリア'; }, CLEAR_CONFIRM_MS);
                return;
            }
            clearArmed = 0;
            btn.textContent = 'クリア';
            network.unselectAll();
            onSelectionChanged();
            send(ids.map(function (id) { return { action: 'delete_node', target_id: id }; }), 'クリア').then(function (r) {
                if (r && r.ok) setStatus('全部消しました（↶ で戻せます）');
            });
        }

        // ------------------------------------------------------------ 書き出し（SVG・PNG。JSON は文書のメニュー）
        function loadImage(src) {
            return new Promise(function (resolve) {
                var img = new Image();
                img.onload = function () { resolve(true); };
                img.onerror = function () { console.info(LOG + ' a card image failed to load before PNG export'); resolve(false); };
                img.src = src;
            });
        }
        function renderGraphPng() {
            var sel = selection();
            var view = { scale: network.getScale(), position: network.getViewPosition() };
            exporting = true;
            var restore = function () {
                exporting = false;
                if (sel && sel.kind === 'node' && nodes.get(sel.id)) network.selectNodes([sel.id], false);
                if (sel && sel.kind === 'edge' && edges.get(sel.id)) network.selectEdges([sel.id]);
                renderAll(false);
                setView(view.scale, view.position);
                network.redraw();
            };
            network.unselectAll();
            renderAll(true);
            var cards = nodes.get().filter(function (n) { return n.shape === 'image' && n.image; });
            return Promise.all(cards.map(function (n) { return loadImage(n.image); })).then(function () {
                fitAll();
                return new Promise(function (resolve, reject) {
                    network.once('afterDrawing', function (ctx) {
                        try {
                            var src = ctx.canvas, out = document.createElement('canvas');
                            out.width = src.width; out.height = src.height;
                            var o = out.getContext('2d');
                            o.fillStyle = EXPORT_COLORS.background;
                            o.fillRect(0, 0, out.width, out.height);
                            o.drawImage(src, 0, 0);
                            resolve(out.toDataURL('image/png'));
                        } catch (e) { reject(e); }
                    });
                    network.redraw();
                });
            }).then(function (url) { restore(); return url; }, function (e) { restore(); throw e; });
        }
        function buildGraphSvg() {
            var allNodes = nodes.get(), allEdges = edges.get();
            var positions = network.getPositions();
            var pairs = M.pairInfo(allEdges.map(function (e) { return e.v2; }));
            var ex = exportTokens();
            var font = String(tokens.fontBody).replace(/"/g, "'");
            var frames = {};
            var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
            allNodes.forEach(function (n) {
                var f = frameOf(n.id);
                if (!f) return;
                frames[n.id] = f;
                minX = Math.min(minX, f.left); minY = Math.min(minY, f.top);
                maxX = Math.max(maxX, f.right); maxY = Math.max(maxY, f.bottom);
            });
            if (!isFinite(minX)) { minX = 0; minY = 0; maxX = 100; maxY = 100; }
            var pad = 40;
            minX -= pad; minY -= pad; maxX += pad; maxY += pad;
            var width = Math.round(maxX - minX), height = Math.round(maxY - minY);
            var esc = M.escapeHtml;
            var flag = function (v) { return v === true || v === 'true'; };
            var parts = [];
            parts.push('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="' + width + '" height="' + height + '" viewBox="' + minX + ' ' + minY + ' ' + width + ' ' + height + '">');
            parts.push('<rect x="' + minX + '" y="' + minY + '" width="' + width + '" height="' + height + '" fill="' + EXPORT_COLORS.background + '"/>');
            parts.push('<defs><marker id="ag-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="' + EXPORT_COLORS.arrow + '"/></marker></defs>');
            allNodes.forEach(function (n) {            // 枠（入れ物）は線とノードの背面
                var f = frames[n.id];
                if (!f || !M.isFrameNode(n.v2)) return;
                var st = M.frameStyle(n.v2, ex, true);
                var fill = st.fill ? 'fill="' + esc(st.fill) + '" fill-opacity="' + M.G.FRAME_FILL_ALPHA + '"' : 'fill="none"';
                parts.push('<rect x="' + f.left + '" y="' + f.top + '" width="' + (f.right - f.left) + '" height="' + (f.bottom - f.top) +
                    '" rx="' + st.radius + '" ry="' + st.radius + '" ' + fill + ' stroke="' + esc(st.border) + '" stroke-width="' + st.borderWidth +
                    '"' + (st.dashed ? ' stroke-dasharray="6,4"' : '') + '/>');
                var title = String(n.v2.label == null ? '' : n.v2.label).split('\n')[0];
                if (title.trim()) parts.push('<text x="' + (f.left + 14) + '" y="' + (f.top + M.G.FRAME_TITLE_BAND / 2 + 2) + '" font-family="' + esc(font) +
                    '" font-size="' + (KC.NAME_FONT_PX + 1) + '" font-weight="600" fill="' + esc(st.text) + '" dominant-baseline="middle">' + esc(title) + '</text>');
            });
            allEdges.forEach(function (e) {
                var v2 = e.v2, geo = edgeGeometryOf(e, pairs, positions);
                if (!geo) return;
                var ff = frames[v2.source], tf = frames[v2.target];
                var cut = ff && tf ? M.borderParams(geo, ff, tf) : { t0: 0, t1: 1 };
                var d = M.geometryPath(M.subGeometry(geo, cut.t0, cut.t1));
                var color = M.edgeColor(v2, ex, true);
                var w = parseFloat(v2.width) || KC.EDGE_WIDTH;
                var dash = flag(v2.dashes) ? ' stroke-dasharray="6,4"' : '';
                var arrows = typeof v2.arrows === 'string' ? v2.arrows : 'to';
                var mEnd = /\bto\b/.test(arrows) ? ' marker-end="url(#ag-arrow)"' : '';
                var mStart = /\bfrom\b/.test(arrows) ? ' marker-start="url(#ag-arrow)"' : '';
                parts.push('<path d="' + d + '" fill="none" stroke="' + esc(color) + '" stroke-width="' + w + '"' + dash + mStart + mEnd + '/>');
                if (v2.label) {
                    var mid = M.pointAt(geo, 0.5), len = String(v2.label).length;
                    parts.push('<rect x="' + (mid.x - len * 3.2 - 4) + '" y="' + (mid.y - 9) + '" width="' + (len * 6.4 + 8) + '" height="16" rx="3" fill="' + EXPORT_COLORS.labelBg + '"/>');
                    parts.push('<text x="' + mid.x + '" y="' + mid.y + '" font-family="' + esc(font) + '" font-size="' + KC.EDGE_LABEL_FONT_PX + '" fill="' + EXPORT_COLORS.labelText + '" text-anchor="middle" dominant-baseline="middle">' + esc(v2.label) + '</text>');
                }
            });
            allNodes.forEach(function (n) {
                var v2 = n.v2, f = frames[n.id];
                if (!f) return;
                if (M.isFrameNode(v2)) return;
                var x = f.left, y = f.top, w = f.right - f.left, h = f.bottom - f.top;
                var cx = (f.left + f.right) / 2, cy = (f.top + f.bottom) / 2;
                var col = M.nodeColors(v2, ex, true);
                if (M.hasCard(v2)) {
                    var image = makeCard(true)(v2, col, false).image;
                    parts.push('<image x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" href="' + image + '" xlink:href="' + image + '"/>');
                    return;
                }
                var bw = parseFloat(v2.borderWidth) || KC.NODE_BORDER_WIDTH;
                var dash = flag(v2.dashed) ? ' stroke-dasharray="6,4"' : '';
                var paint = 'fill="' + esc(col.background) + '" stroke="' + esc(col.border) + '" stroke-width="' + bw + '"' + dash;
                if (v2.shape === 'database') {                  // 円柱（上下の弧）
                    var ry = Math.min(14, h / 4);
                    parts.push('<path d="M' + x + ',' + (y + ry) + ' A' + w / 2 + ',' + ry + ' 0 0 1 ' + f.right + ',' + (y + ry) + ' V' + (f.bottom - ry) +
                        ' A' + w / 2 + ',' + ry + ' 0 0 1 ' + x + ',' + (f.bottom - ry) + ' Z" ' + paint + '/>');
                    parts.push('<path d="M' + x + ',' + (y + ry) + ' A' + w / 2 + ',' + ry + ' 0 0 0 ' + f.right + ',' + (y + ry) + '" fill="none" stroke="' + esc(col.border) +
                        '" stroke-width="' + bw + '"/>');
                } else if (v2.shape === 'document') {           // 角が折れた紙
                    var k = Math.min(M.G.DOC_FOLD, w / 4, h / 4);
                    parts.push('<path d="M' + x + ',' + y + ' H' + (f.right - k) + ' L' + f.right + ',' + (y + k) + ' V' + f.bottom + ' H' + x + ' Z" ' + paint + '/>');
                    parts.push('<path d="M' + (f.right - k) + ',' + y + ' V' + (y + k) + ' H' + f.right + '" fill="none" stroke="' + esc(col.border) +
                        '" stroke-width="' + bw + '"/>');
                } else if (v2.shape === 'ellipse' || v2.shape === 'circle') {
                    parts.push('<ellipse cx="' + cx + '" cy="' + cy + '" rx="' + w / 2 + '" ry="' + h / 2 + '" ' + paint + '/>');
                } else if (v2.shape === 'diamond') {
                    parts.push('<polygon points="' + cx + ',' + y + ' ' + f.right + ',' + cy + ' ' + cx + ',' + f.bottom + ' ' + x + ',' + cy + '" ' + paint + '/>');
                } else {
                    var rx = flag(v2.rounded) ? KC.NODE_RADIUS : 0;
                    parts.push('<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="' + rx + '" ry="' + rx + '" ' + paint + '/>');
                }
                if (v2.label) {
                    var lines = String(v2.label).split('\n'), lineH = 16, startY = cy - ((lines.length - 1) * lineH) / 2;
                    var tspans = lines.map(function (ln, i) { return '<tspan x="' + cx + '" y="' + (startY + i * lineH) + '">' + esc(ln) + '</tspan>'; }).join('');
                    parts.push('<text font-family="' + esc(font) + '" font-size="' + KC.NAME_FONT_PX + '" fill="' + esc(col.text) + '" text-anchor="middle" dominant-baseline="middle">' + tspans + '</text>');
                }
            });
            parts.push('</svg>');
            return parts.join('\n');
        }
        function safeFileName(name, fallback) {
            return ((name || '').trim() || fallback).replace(/[\\/:*?"<>|]/g, '_');
        }
        function downloadDataUrl(url, filename) {
            var a = document.createElement('a');
            a.href = url; a.download = filename;
            document.body.appendChild(a); a.click(); a.remove();
        }
        // 窓の保存ダイアログで選んだパスへ（道具 comp_graph_export・人だけ）。窓の外はブラウザのダウンロードに落とす
        function exportAs(kind) {
            if (!network || !nodes.length) { setStatus('書き出す図がありません。'); return Promise.resolve(null); }
            var filename = safeFileName(docName, 'graph') + '.' + kind;
            var make = kind === 'svg' ? Promise.resolve(buildGraphSvg()) : renderGraphPng();
            return make.then(function (content) {
                return CompClient.dialog('save', { file_types: FILE_TYPES[kind], save_filename: filename }).then(function (picked) {
                    if (!picked || picked.status === 'no_dialog') {
                        console.info(LOG + ' degraded: no native dialog; falling back to a browser download (' + kind + ')');
                        downloadDataUrl(kind === 'svg' ? 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(content) : content, filename);
                        setStatus(filename + ' をダウンロードしました');
                        return { status: 'download' };
                    }
                    if (picked.status === 'cancelled') { setStatus('書き出しをやめました'); return { status: 'cancelled' }; }
                    if (picked.status !== 'ok' || !picked.path) throw new Error(picked.message || 'ダイアログを出せませんでした');
                    return CompClient.callTool('comp_graph_export', { path: picked.path, kind: kind, content: content }).then(function (r) {
                        if (!r || r.ok === false) throw new Error((r && (r.error || r.message)) || '書き出せませんでした');
                        setStatus('書き出しました: ' + (r.path || picked.path));
                        return { status: 'ok', path: r.path };
                    });
                });
            }).catch(function (e) {
                console.error(LOG + ' export failed', e);
                setStatus('書き出しに失敗しました: ' + (e && e.message ? e.message : e), 'err');
                return { status: 'error', message: String(e && e.message || e) };
            });
        }
        function copyPng() {
            if (!network || !nodes.length) { setStatus('書き出す図がありません。'); return Promise.resolve(null); }
            return renderGraphPng().then(function (url) {
                return fetch(url).then(function (r) { return r.blob(); }).then(function (blob) {
                    if (navigator.clipboard && window.ClipboardItem) {
                        return navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]).then(function () {
                            setStatus('PNG をクリップボードにコピーしました'); return 'clipboard';
                        });
                    }
                    throw new Error('Clipboard API が使えません');
                });
            }).catch(function (e) {
                console.info(LOG + ' degraded: copy to clipboard failed (' + e + ')');
                setStatus('コピーできませんでした（' + (e && e.message ? e.message : e) + '）。「PNG 保存」を使ってください', 'err');
                return 'error';
            });
        }

        // ------------------------------------------------------------ パレット（左）
        function palette(el) {
            var wrap = mk('div', { class: 'mg-palette' });
            wrap.appendChild(mk('div', { class: 'mg-pal-title', text: 'ノードを追加' }));
            var list = mk('div', { class: 'mg-pal-list', role: 'list' });
            ui.types = [];
            Object.keys(DATA.TYPE_BORDER).forEach(function (type) {
                var b = mk('button', { class: 'mg-pal-item', type: 'button', 'data-type': type, role: 'listitem', title: type + ' のノードを置く' });
                var sw = mk('span', { class: 'mg-swatch' });
                sw.style.backgroundColor = DATA.TYPE_BORDER[type];  // データ色（保存値の色・DR-11）
                b.appendChild(sw);
                b.appendChild(document.createTextNode(type));
                b.addEventListener('click', function () { addNodeOfType(type); });
                list.appendChild(b);
                ui.types.push(b);
            });
            wrap.appendChild(list);
            wrap.appendChild(mk('div', { class: 'mg-pal-hint', text: 'クリックすると、見えている範囲の空いた所に置きます' }));

            wrap.appendChild(mk('div', { class: 'mg-pal-title', text: '構造図の部品' }));
            ui.struct = [['frame', '枠（入れ物）', '他のノードを囲む題つきの枠を置く。ノードを枠の中へドラッグすると中身になり、枠を動かすと中身も動く'],
                         ['document', '文書の形', '角が折れた紙の形のノード（文書・チャット）を置く']].map(function (d) {
                var b = mk('button', { class: 'ms-btn sm mg-act', type: 'button', 'data-act': 'add-' + d[0], text: d[1], title: d[2] });
                b.addEventListener('click', function () { addStructural(d[0]); });
                wrap.appendChild(b);
                return b;
            });

            wrap.appendChild(mk('div', { class: 'mg-pal-title', text: '並べる' }));
            ui.layout = mk('button', { class: 'ms-btn sm mg-act', type: 'button', 'data-act': 'layout', text: '自動整列',
                                       title: '因果の矢印が左から右へ流れるように自動整列する（線の交差が最も少ない並び）' });
            ui.layout.addEventListener('click', runAutoLayout);
            ui.layoutUndo = mk('button', { class: 'ms-btn sm mg-act', type: 'button', 'data-act': 'layout-undo', text: '整列を戻す',
                                           title: '自動整列する直前の配置に戻す' });
            ui.layoutUndo.addEventListener('click', undoLayout);
            ui.clear = mk('button', { class: 'ms-btn sm danger mg-act', type: 'button', 'data-act': 'clear', text: 'クリア',
                                      title: 'ノードと線を全部消す（2 度押し・↶ で戻せる）' });
            ui.clear.addEventListener('click', function () { clearAll(ui.clear); });
            [ui.layout, ui.layoutUndo, ui.clear].forEach(function (b) { wrap.appendChild(b); });

            wrap.appendChild(mk('div', { class: 'mg-pal-title', text: '書き出し' }));
            ui.svg = mk('button', { class: 'ms-btn sm mg-act', type: 'button', 'data-act': 'export-svg', text: 'SVG 保存…' });
            ui.svg.addEventListener('click', function () { exportAs('svg'); });
            ui.png = mk('button', { class: 'ms-btn sm mg-act', type: 'button', 'data-act': 'export-png', text: 'PNG 保存…' });
            ui.png.addEventListener('click', function () { exportAs('png'); });
            ui.copy = mk('button', { class: 'ms-btn sm mg-act', type: 'button', 'data-act': 'copy-png', text: 'PNG コピー' });
            ui.copy.addEventListener('click', copyPng);
            [ui.svg, ui.png, ui.copy].forEach(function (b) { wrap.appendChild(b); });
            wrap.appendChild(mk('div', { class: 'mg-pal-hint', text: 'JSON の書き出し・取り込みは「文書 ▾」から' }));

            ui.status = mk('div', { class: 'mg-status', role: 'status' });
            ui.counts = mk('div', { class: 'mg-counts' });
            ui.selText = mk('div', { class: 'mg-sel' });
            ui.msg = mk('div', { class: 'mg-msg' });
            [ui.counts, ui.selText, ui.msg].forEach(function (x) { ui.status.appendChild(x); });
            wrap.appendChild(ui.status);
            el.appendChild(wrap);
            paintPaletteEnabled();
            paintLayoutUndo();
            paintStatus();
        }
        function paintPaletteSwatches() { /* 色はデータ色（保存値）なのでテーマで変わらない */ }
        function paintPaletteEnabled() {
            var why = locked ? lockText : '';
            (ui.types || []).concat(ui.struct || [], [ui.layout, ui.clear]).forEach(function (b) {
                if (!b) return;
                b.disabled = locked;
                if (locked) b.setAttribute('aria-disabled', 'true'); else b.removeAttribute('aria-disabled');
                if (why) b.dataset.why = why; else delete b.dataset.why;
            });
            paintLayoutUndo();
            if (insp) insp.fields.forEach(function (f) { f.el.disabled = locked; });
            if (insp) { var d = insp.el.querySelector('.mg-del'); if (d) d.disabled = locked; }
        }
        function paintLayoutUndo() { if (ui.layoutUndo) ui.layoutUndo.disabled = locked || !layoutUndo; }
        function paintStatus() {
            if (!ui.counts) return;
            ui.counts.textContent = 'ノード ' + nodes.length + '・線 ' + edges.length;
            var sel = selection();
            if (!sel) ui.selText.textContent = '';
            else if (sel.kind === 'node') ui.selText.textContent = '選択中: ' + labelOf(sel.id);
            else { var e = edges.get(sel.id); ui.selText.textContent = e ? '選択中: ' + labelOf(e.v2.source) + ' → ' + labelOf(e.v2.target) : ''; }
        }

        // ------------------------------------------------------------ 試験と調べ物の口（画面の操作はここを通らない）
        window.compGraphPage = {
            state: function () {
                return { revision: revision, locked: locked, pending: !!pending, dragging: !!dragState, guard: Object.assign({}, guard),
                         highlighted: Object.keys(hl), selection: selection(), writes: counts.write, layoutUndo: !!layoutUndo,
                         inspector: insp ? { kind: insp.sel.kind, id: insp.sel.id } : null };
            },
            positions: function () { return network ? network.getPositions() : {}; },
            view: function () { return network ? { scale: network.getScale(), position: network.getViewPosition() } : null; },
            toDom: function (id) {  // ノードの中心の画面座標（試験がポインタの事象を送るため）
                var p = network.getPositions([id])[id];
                if (!p) return null;
                var d = network.canvasToDOM(p), v = viewSize();
                return { x: d.x + v.left, y: d.y + v.top };
            },
            handles: function () {
                return currentHandles().map(function (h) {
                    var d = network.canvasToDOM({ x: h.x, y: h.y }), v = viewSize();
                    return { x: d.x + v.left, y: d.y + v.top, id: h.id, side: h.side, end: h.end };
                });
            },
            buildSvg: function () { return buildGraphSvg(); },
            rectOf: function (id) { return frameOf(id); },
            addStructural: addStructural,
            frameRects: frameRects,
            exportAs: exportAs,
            addNode: addNodeOfType,
            autoLayout: runAutoLayout
        };

        S.mount({
            render: render,
            highlight: highlight,
            palette: palette,
            inspector: inspector,
            legend: [{ label: '選んだ物', color: '--accent' }],
            zoom: {
                'in': function () { zoomStep(1); },
                out: function () { zoomStep(-1); },
                fit: fitAll,
                level: function () { return network ? network.getScale() : 1; }
            }
        });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
})();
