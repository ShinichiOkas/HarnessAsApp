/* sources.js — comp-note の頁: 左「📎 資料」の中のソースフォルダの木。
 *
 * 置き場は殻 CompScribe の `left(el)` の口（資料の追加の列の下・資料の一覧の上）。
 * ツールは `comp_note_sources`（action = list / add / remove / reindex / files / read / open / search）と
 * `comp_note_exclude`（action = list / exclude / include。文書ごとに検索除外ファイルを永続化）。
 * 呼び出す口（CompClient.callTool・CompClient.dialog・CompMd）は毎回その場で引く。
 *
 * 持つもの: 登録フォルダごとの木（キャレット・📂/📁・拡張子アイコン・展開/折りたたみ永続化・索引状態ドット）／
 * ＋追加（ダイアログ。窓の外はパス手入力欄）・↻ 更新・⟳ 再インデックス・✎ 変更・🗑 外す／
 * 索引中だけ `list` を読み直す進捗バー／ファイル行のチェックボックス（検索に含む／除く → `comp_note_exclude` で文書ごとに永続化、
 * かつ送る文にも `excludedLine()` で添える）／Markdown ファイルのホバープレビュー（`CompMd.render`＝無害化済み）・
 * ダブルクリックで OS 起動（`comp_note_sources(action="open")`）。
 */
(function (global) {
    'use strict';

    var TOOL = 'comp_note_sources';
    var EXCLUDE_TOOL = 'comp_note_exclude';
    var LOG = '[comp-note sources]';
    var COLLAPSE_KEY = 'comp-note.srcCollapsed.';
    var MAX_DEPTH = 5;      // ツールの深さの上限と同じ
    var MAX_NODES = 3000;   // 1 フォルダの木の行数の上限（超えたら一部だけ出して理由を言う）

    // ── 純粋な部分（DOM なしで試験できる） ──
    function excludeKey(folder, rel) { return folder + '::' + rel; }
    function joinRel(sub, name) { return sub ? sub + '/' + name : name; }
    function normPath(p) { return String(p || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase(); }
    function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
    function errText(e) { return e && e.message ? e.message : String(e); }

    function fileIcon(name) {
        var ext = (String(name).split('.').pop() || '').toLowerCase();
        if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'ico'].indexOf(ext) >= 0) return '🖼';
        if (ext === 'pdf') return '📕';
        if (['csv', 'xlsx', 'xls', 'tsv'].indexOf(ext) >= 0) return '📊';
        if (['md', 'markdown', 'txt', 'rst', 'html', 'xml', 'json', 'yaml', 'yml', 'toml', 'ini', 'cfg',
             'py', 'ts', 'js', 'java', 'go', 'rs', 'c', 'cpp', 'h'].indexOf(ext) >= 0) return '📝';
        return '📄';
    }
    function isMd(name) { return /\.(md|markdown)$/i.test(String(name)); }

    // 索引の状態 → 点の class。知らない値は none（title に生の値を出す）
    function dotClass(status) {
        if (status === 'indexed') return 'nn-dot-indexed';
        if (status === 'pending') return 'nn-dot-pending';
        if (status === 'error') return 'nn-dot-error';
        return 'nn-dot-none';
    }

    // path の祖先のどれかが畳まれていれば隠す
    function pathHidden(path, collapsed) {
        var parts = String(path).split('/'), prefix = '';
        for (var i = 0; i < parts.length - 1; i++) {
            prefix = prefix ? prefix + '/' + parts[i] : parts[i];
            if (collapsed.has(prefix)) return true;
        }
        return false;
    }

    // list の返りが「まだ索引中」か（読み直しを続けるか）
    function shouldPoll(res) {
        if (!res) return false;
        if (res.busy_indexing) return true;
        return (res.folders || []).some(function (f) { return f && f.status === 'indexing'; });
    }

    // 木の組み立て。loadDir(subdir) → Promise<{ok, entries, truncated, error?}>（ツールの files）。
    // 返り: {nodes:[{name,type,size,modified,index_status,path,depth}…（フォルダの直後にその中身）], truncated, failed, rootError}
    function buildNodes(loadDir) {
        var truncated = false, failed = 0, rootError = null;
        function walk(sub, depth) {
            return Promise.resolve().then(function () { return loadDir(sub); }).catch(function (e) {
                return { ok: false, error: errText(e) };
            }).then(function (r) {
                if (!r || r.ok === false) {
                    failed += 1;
                    if (!sub) rootError = (r && r.error) || 'フォルダを読めません';
                    return [];
                }
                if (r.truncated) truncated = true;
                var entries = r.entries || [];
                return Promise.all(entries.map(function (e) {
                    return e.type === 'dir' && depth < MAX_DEPTH ? walk(joinRel(sub, e.name), depth + 1) : Promise.resolve([]);
                })).then(function (kids) {
                    var out = [];
                    entries.forEach(function (e, i) {
                        out.push(Object.assign({}, e, { path: joinRel(sub, e.name), depth: depth }));
                        kids[i].forEach(function (k) { out.push(k); });
                    });
                    return out;
                });
            });
        }
        return walk('', 0).then(function (nodes) {
            if (nodes.length > MAX_NODES) { nodes = nodes.slice(0, MAX_NODES); truncated = true; }
            return { nodes: nodes, truncated: truncated, failed: failed, rootError: rootError };
        });
    }

    // desired の順に parent の子を揃える。すでに正しい所にある物は動かさない（入力欄のフォーカスを保つ）
    function syncChildren(parent, desired) {
        var keep = new Set(desired);
        Array.prototype.slice.call(parent.children).forEach(function (c) { if (!keep.has(c)) parent.removeChild(c); });
        var ref = null;
        for (var i = desired.length - 1; i >= 0; i--) {
            var el = desired[i];
            if (el.parentNode !== parent || el.nextSibling !== ref) parent.insertBefore(el, ref);
            ref = el;
        }
    }

    function mk(tag, attrs, kids) {
        var el = document.createElement(tag);
        Object.keys(attrs || {}).forEach(function (k) {
            var v = attrs[k];
            if (v === undefined || v === null || v === false) return;
            if (k === 'class') el.className = v;
            else if (k === 'text') el.textContent = v;
            else el.setAttribute(k, v === true ? '' : String(v));
        });
        (kids || []).forEach(function (c) { if (c) el.appendChild(typeof c === 'string' ? document.createTextNode(c) : c); });
        return el;
    }

    var Sx = {
        POLL_MS: 2000, HOVER_DELAY_MS: 250,
        excludeKey: excludeKey, joinRel: joinRel, normPath: normPath, fileIcon: fileIcon, isMd: isMd,
        dotClass: dotClass, pathHidden: pathHidden, shouldPoll: shouldPoll, buildNodes: buildNodes, syncChildren: syncChildren,
    };

    // ── 状態 ──
    var root = null;                 // 節の外枠（mount 前は null）
    var body = null;                 // フォルダの枠を並べる所
    var blocks = new Map();          // folder path → block
    var folders = [];                // 直近の list の folders
    var seq = 0;                     // list の要求番号（古い返りを捨てる）
    var pollTimer = null;
    var msgEl = null, manualEl = null;
    var exclude = [];                // "<folder>::<rel>"（検索から除くファイル）

    function tool(args) {
        var cc = global.CompClient;
        if (!cc || typeof cc.callTool !== 'function') return Promise.reject(new Error('UI キットがありません（comp-note を起動して開いてください）'));
        return cc.callTool(TOOL, args);
    }
    // reject も {ok:false} にそろえる（呼び出し側は ok だけ見ればよい）
    function safe(args) {
        return tool(args).then(function (r) {
            return r && typeof r === 'object' ? r : { ok: false, error: 'ツールの返りが空です' };
        }, function (e) { return { ok: false, error: errText(e) }; });
    }

    // ── 節の中の一言 ──
    function layout() {
        if (!body) return;
        var desired = [msgEl, manualEl].filter(Boolean);
        blocks.forEach(function (b) { desired.push(b.el); });
        syncChildren(body, desired);
    }
    function showMsg(text, from) {
        if (!msgEl) msgEl = mk('div', { class: 'nn-fmsg', role: 'alert' });
        msgEl.textContent = text;
        msgEl.dataset.from = from || '';
        layout();
    }
    function clearMsg() {
        if (!msgEl) return;
        msgEl.remove();
        msgEl = null;
        layout();
    }
    function failMsg(what, r, from) {
        var code = r && r.code ? '（' + r.code + '）' : '';
        showMsg(what + ': ' + ((r && r.error) || '失敗しました') + code, from);
    }

    // ── 畳みの保存 ──
    function loadCollapsed(path) {
        try { return new Set(JSON.parse(localStorage.getItem(COLLAPSE_KEY + path) || '[]')); } catch (e) { return new Set(); }
    }
    function saveCollapsed(path, set) {
        try { localStorage.setItem(COLLAPSE_KEY + path, JSON.stringify(Array.from(set))); } catch (e) { /* 保存できなくても動く */ }
    }

    // ── 含む／除く（comp_note_exclude で文書ごとに永続化） ──
    function excludeSafe(args) {
        var cc = global.CompClient;
        if (!cc || typeof cc.callTool !== 'function') return Promise.resolve({ ok: false, error: 'UI キットがありません' });
        return cc.callTool(EXCLUDE_TOOL, args).then(function (r) {
            if (!r || typeof r !== 'object') return { ok: false, error: 'ツールの返りが空です' };
            if (r.ok === false && !r.error) r.error = r.message || '失敗しました';
            return r;
        }, function (e) { return { ok: false, error: errText(e) }; });
    }
    function applyIncluded(b, rel, included, li) {
        var k = excludeKey(b.path, rel), i = exclude.indexOf(k);
        if (included && i >= 0) exclude.splice(i, 1);
        if (!included && i < 0) exclude.push(k);
        if (li) li.classList.toggle('excluded', !included);
    }
    function setIncluded(b, rel, included, li, chk) {
        applyIncluded(b, rel, included, li);
        return excludeSafe({ action: included ? 'include' : 'exclude', folder: b.path, rel: rel }).then(function (r) {
            if (r.ok === false) {
                if (r.code === 'no_doc') return;
                console.warn(LOG + ' degraded: could not ' + (included ? 'include' : 'exclude') + ' ' + rel + ' - ' + r.error);
                applyIncluded(b, rel, !included, li);
                if (chk) chk.checked = !included;
                failMsg('検索の対象を切り替えられません', r, 'exclude');
                return;
            }
            if (msgEl && msgEl.dataset.from === 'exclude') clearMsg();
            if (Array.isArray(r.excluded)) syncExcludes(r.excluded);
        });
    }
    /* サーバーの除外一覧（["folder::rel", ...]）を頁の控えへ写して、開いている木のチェックを描き直す。 */
    function syncExcludes(list) {
        if (!Array.isArray(list)) return;
        var parsed = [];
        list.forEach(function (entry) {
            if (typeof entry !== 'string') return;
            var at = entry.indexOf('::');
            if (at < 0) return;
            parsed.push({ folder: entry.slice(0, at), rel: entry.slice(at + 2), raw: entry });
        });
        var next = [];
        var matchedBlocks = new Set();
        blocks.forEach(function (b) {
            var bp = normPath(b.path);
            matchedBlocks.add(bp);
            parsed.forEach(function (it) {
                if (normPath(it.folder) === bp) next.push(excludeKey(b.path, it.rel));
            });
        });
        parsed.forEach(function (it) {
            if (!matchedBlocks.has(normPath(it.folder))) next.push(it.raw);
        });
        exclude = next;
        blocks.forEach(function (b) {
            Array.prototype.forEach.call(b.tree.querySelectorAll('li[data-type=file]'), function (li) {
                var on = exclude.indexOf(excludeKey(b.path, li.dataset.path)) < 0;
                var chk = li.querySelector('input.rag-chk');
                if (chk) chk.checked = on;
                li.classList.toggle('excluded', !on);
            });
        });
    }
    // いま外しているファイルをサーバーから引く（文書を開き直した後も、チェックを控えどおりにする）
    function loadExcludes() {
        return excludeSafe({ action: 'list' }).then(function (r) {
            if (r.ok === false) {
                if (r.code === 'no_doc') return;
                console.warn(LOG + ' degraded: could not read the excluded files - ' + r.error);
                failMsg('検索から外したファイルを読めません', r, 'exclude');
                return;
            }
            if (msgEl && msgEl.dataset.from === 'exclude') clearMsg();
            syncExcludes(r.excluded || []);
        });
    }
    function dropExcludes(path) {
        var prefix = path + '::';
        for (var i = exclude.length - 1; i >= 0; i--) if (exclude[i].indexOf(prefix) === 0) exclude.splice(i, 1);
    }
    /* 送る文に添える一行。除いたファイルが無ければ空。検索から落とすのはバックエンドの除外管理。
       文でも伝えるのは、ホスト AI が「このファイルは人が外した」と分かって答えるため。 */
    function excludedLine() {
        if (!exclude.length) return '';
        return '検索から除くファイル: ' + exclude.map(function (k) {
            var at = k.indexOf('::');
            return at >= 0 ? k.slice(at + 2) : k;
        }).join('・');
    }

    // ── Markdown のホバー ──
    var hoverEl = null, hoverToken = 0, hoverTimer = null, hoverCache = new Map();
    function renderMdSafe(text) {
        // CompMd.render は無害化まで済ませて返す。無ければ HTML にせず文字として出す（生の HTML を入れない）
        if (typeof CompMd !== 'undefined' && CompMd && typeof CompMd.render === 'function') {
            var html = CompMd.render(text);
            if (html !== null && html !== undefined) return html;
        }
        console.warn(LOG + ' degraded: CompMd is missing; showing the Markdown as plain text');
        return '<pre>' + esc(text) + '</pre>';
    }
    function placeHover(li) {
        var r = li.getBoundingClientRect(), w = 520, left = r.right + 8;
        if (left + w > window.innerWidth) left = Math.max(8, r.left - w - 8);
        hoverEl.style.left = left + 'px';
        hoverEl.style.top = Math.max(8, Math.min(r.top, window.innerHeight - 360)) + 'px';
    }
    function hideHover() {
        hoverToken += 1;
        if (hoverTimer) { clearTimeout(hoverTimer); hoverTimer = null; }
        if (hoverEl) { hoverEl.hidden = true; hoverEl.textContent = ''; }
    }
    function showHover(li, b, rel) {
        var token = ++hoverToken;
        if (hoverTimer) clearTimeout(hoverTimer);
        hoverTimer = setTimeout(function () {
            hoverTimer = null;
            if (token !== hoverToken) return;
            if (!hoverEl) {
                hoverEl = mk('div', { id: 'nnMdHover', class: 'nn-md-hover', hidden: true });
                document.body.appendChild(hoverEl);
            }
            hoverEl.hidden = false;
            placeHover(li);
            var key = b.path + '::' + rel, html = hoverCache.get(key);
            if (html !== undefined) { hoverEl.innerHTML = html; placeHover(li); return; }
            hoverEl.textContent = '読み込み中…';
            safe({ action: 'read', path: b.path, file: rel }).then(function (r) {
                if (token !== hoverToken) return;
                if (r.ok === false || typeof r.text !== 'string') {
                    hoverEl.textContent = 'プレビューを読めません: ' + (r.error || '失敗しました');
                    return;
                }
                html = renderMdSafe(r.truncated ? r.text + '\n\n…(以下省略)' : r.text);
                hoverCache.set(key, html);
                hoverEl.innerHTML = html;
                placeHover(li);
            });
        }, Sx.HOVER_DELAY_MS);
    }

    // ── 開く ──
    function openPath(b, rel) {
        var args = { action: 'open', path: b.path };
        if (rel) args.file = rel;
        return safe(args).then(function (r) { if (r.ok === false) failMsg('開けません', r); });
    }

    // ── 木 ──
    function makeRow(b, node, dirsWithChildren) {
        var li = mk('li', { 'data-path': node.path, 'data-type': node.type });
        li.style.paddingLeft = (12 + node.depth * 14) + 'px';
        var caret = mk('span', { class: 'ctree-caret' });
        var icon = mk('span', { class: 'ctree-icon' });
        var name = mk('span', { class: 'ctree-name', text: node.name, title: node.path });
        if (node.type === 'dir') {
            li.classList.add('is-dir');
            icon.textContent = '📂';
            if (dirsWithChildren.has(node.path)) {
                caret.title = '展開 / 折りたたみ';
                caret.addEventListener('click', function (e) { e.stopPropagation(); toggleDir(b, node.path); });
            } else caret.classList.add('spacer');
            li.title = node.path + ' を開く（ダブルクリック）';
            li.addEventListener('dblclick', function () { openPath(b, node.path); });
            [caret, icon, name].forEach(function (c) { li.appendChild(c); });
            return li;
        }
        caret.classList.add('spacer');
        icon.textContent = fileIcon(node.name);
        var key = excludeKey(b.path, node.path);
        var chk = mk('input', { type: 'checkbox', class: 'rag-chk', title: '検索の対象に含める' });
        chk.checked = exclude.indexOf(key) < 0;
        li.classList.toggle('excluded', !chk.checked);
        chk.addEventListener('click', function (e) { e.stopPropagation(); setIncluded(b, node.path, chk.checked, li, chk); });
        li.addEventListener('click', function () { chk.checked = !chk.checked; setIncluded(b, node.path, chk.checked, li, chk); });
        li.addEventListener('dblclick', function (e) { e.stopPropagation(); openPath(b, node.path); });
        li.title = 'チェックで検索の対象に含む / 外す（ダブルクリックで開く）';
        var dot = mk('span', { class: 'nn-dot ' + dotClass(node.index_status), title: node.index_status ? String(node.index_status) : '未インデックス' });
        [caret, chk, icon, name, dot].forEach(function (c) { li.appendChild(c); });
        if (isMd(node.name)) {
            li.addEventListener('mouseenter', function () { showHover(li, b, node.path); });
            li.addEventListener('mouseleave', hideHover);
        }
        return li;
    }
    function applyVisibility(b) {
        Array.prototype.forEach.call(b.tree.querySelectorAll('li'), function (li) {
            li.style.display = pathHidden(li.dataset.path, b.collapsed) ? 'none' : '';
            if (li.classList.contains('is-dir')) {
                var c = b.collapsed.has(li.dataset.path);
                var caret = li.querySelector('.ctree-caret');
                if (caret && !caret.classList.contains('spacer')) caret.textContent = c ? '▸' : '▾';
                var ic = li.querySelector('.ctree-icon');
                if (ic) ic.textContent = c ? '📁' : '📂';
            }
        });
    }
    function toggleDir(b, path) {
        if (b.collapsed.has(path)) b.collapsed.delete(path); else b.collapsed.add(path);
        saveCollapsed(b.path, b.collapsed);
        applyVisibility(b);
    }
    function treeNote(b, text, cls) {
        b.tree.textContent = '';
        b.tree.appendChild(mk('div', { class: 'nn-fnote' + (cls ? ' ' + cls : ''), text: text }));
    }
    function renderTree(b, res) {
        if (res.rootError) {
            console.warn(LOG + ' degraded: files failed for ' + b.path + ' - ' + res.rootError);
            treeNote(b, '⚠ フォルダを読めません: ' + res.rootError, 'err');
            return;
        }
        if (!res.nodes.length) { treeNote(b, 'ファイルなし'); return; }
        var dirsWithChildren = new Set();
        res.nodes.forEach(function (n) {
            var parts = n.path.split('/'), prefix = '';
            for (var i = 0; i < parts.length - 1; i++) { prefix = prefix ? prefix + '/' + parts[i] : parts[i]; dirsWithChildren.add(prefix); }
        });
        b.tree.textContent = '';
        var ul = mk('ul');
        res.nodes.forEach(function (n) { ul.appendChild(makeRow(b, n, dirsWithChildren)); });
        b.tree.appendChild(ul);
        var notes = [];
        if (res.truncated) notes.push('項目が多いため、一部だけを表示しています');
        if (res.failed) notes.push(res.failed + ' 件のフォルダを読めませんでした');
        if (notes.length) b.tree.appendChild(mk('div', { class: 'nn-fnote', text: '… ' + notes.join('。') }));
        applyVisibility(b);
    }
    function loadTree(b) {
        var my = ++b.treeSeq;
        Array.from(hoverCache.keys()).forEach(function (k) { if (k.indexOf(b.path + '::') === 0) hoverCache.delete(k); });  // 読み直したら古いプレビューは捨てる
        if (!b.tree.firstChild) treeNote(b, '読み込み中…');
        return buildNodes(function (sub) { return safe({ action: 'files', path: b.path, subdir: sub }); }).then(function (res) {
            if (my !== b.treeSeq || !blocks.has(b.path)) return;   // 新しい読み込みか、解除済み
            renderTree(b, res);
        });
    }

    // ── フォルダ 1 件の枠 ──
    function iconButton(act, text, title, fn) {
        var btn = mk('button', { type: 'button', class: 'nn-fbtn', 'data-act': act, text: text, title: title });
        btn.addEventListener('click', fn);
        return btn;
    }
    function createBlock(f) {
        var b = { path: f.path, status: null, treeSeq: 0, collapsed: loadCollapsed(f.path) };
        b.nameEl = mk('span', { class: 'nn-folder-name' });
        b.nameEl.addEventListener('dblclick', function () { openPath(b, ''); });
        b.countEl = mk('span', { class: 'nn-folder-count' });
        var head = mk('div', { class: 'nn-folder-head' }, [
            mk('span', { text: '📁' }), b.nameEl, b.countEl,
            iconButton('reload', '↻', 'ファイル一覧を更新', function () { clearMsg(); loadTree(b); refresh(); }),
            iconButton('reindex', '⟳', '再インデックス', function () { reindexFolder(b.path); }),
            b.changeBtn = iconButton('change', '✎', 'フォルダを変更', function () { pickFolder(b.path); }),
            b.removeBtn = iconButton('remove', '🗑', '登録を外す（ファイルは消えません）', function () { removeFolder(b.path); }),
        ]);
        b.fillEl = mk('div', { class: 'nn-prog-fill' });
        b.progText = mk('div', { class: 'nn-prog-text' });
        b.progEl = mk('div', { class: 'nn-prog', hidden: true }, [mk('div', { class: 'nn-prog-bar' }, [b.fillEl]), b.progText]);
        b.warnEl = mk('div', { class: 'nn-fnote err', hidden: true });
        b.tree = mk('div', { class: 'workspace-tree-panel' });
        b.el = mk('div', { class: 'nn-folder', 'data-folder': f.path }, [head, b.progEl, b.warnEl, b.tree]);
        return b;
    }
    function updateBlock(b, f) {
        b.kind = f.kind || null;
        b.materialId = f.material_id || null;
        var fixed = f.kind === 'workspace';
        b.changeBtn.hidden = fixed;
        b.removeBtn.hidden = fixed;
        b.nameEl.textContent = (fixed ? '📌 ' : '') + (f.name || f.path);
        b.nameEl.title = f.path + (fixed ? '（ワークスペース・外せません）' : '') + '（ダブルクリックで開く）';
        var total = f.total || 0, done = f.indexed || 0;
        b.countEl.textContent = total ? done + '/' + total : '未';
        b.countEl.title = f.error ? 'エラー ' + f.error + ' 件' : '';
        var indexing = f.status === 'indexing';
        b.progEl.hidden = !indexing;
        if (indexing) {
            b.fillEl.style.width = (total ? Math.round(done / total * 100) : 0) + '%';
            b.progText.textContent = 'インデックス中… ' + done + '/' + total + (f.error ? '（エラー ' + f.error + ' 件）' : '');
        }
        var unusable = f.usable === false;
        b.warnEl.hidden = !unusable;
        b.warnEl.textContent = unusable ? '⚠ このフォルダは使えません' + (f.reason ? '（' + f.reason + '）' : '') : '';
        b.status = f.status;
    }

    // ── 一覧の読み直し ──
    function applyList(r) {
        folders = Array.isArray(r.folders) ? r.folders : [];
        var seen = new Set();
        folders.forEach(function (f) {
            if (!f || typeof f.path !== 'string') return;
            seen.add(f.path);
            var b = blocks.get(f.path), fresh = false;
            if (!b) { b = createBlock(f); blocks.set(f.path, b); fresh = true; }
            var was = b.status;
            updateBlock(b, f);
            if (fresh || (was === 'indexing' && f.status !== 'indexing')) loadTree(b);
        });
        Array.from(blocks.keys()).forEach(function (path) {
            if (seen.has(path)) return;
            blocks.get(path).el.remove();
            blocks.delete(path);
            dropExcludes(path);
        });
        if (!blocks.size && root) setEmpty(true); else setEmpty(false);
        layout();
        if (shouldPoll(r)) schedulePoll();
        else if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    }
    var emptyEl = null;
    function setEmpty(on) {
        if (!root) return;
        if (on && !emptyEl) { emptyEl = mk('div', { class: 'nn-fnote', text: 'ソースのフォルダはまだ登録されていません（「＋ 追加」）。' }); root.appendChild(emptyEl); }
        if (!on && emptyEl) { emptyEl.remove(); emptyEl = null; }
    }
    function schedulePoll() {
        if (pollTimer) return;
        pollTimer = setTimeout(function () { pollTimer = null; refresh(); }, Sx.POLL_MS);
    }
    function refresh() {
        var my = ++seq;
        return safe({ action: 'list' }).then(function (r) {
            if (my !== seq) return null;   // もっと新しい要求が走っている
            if (r.ok === false) {
                console.warn(LOG + ' degraded: list failed - ' + r.error);
                failMsg('ソースを読めません', r, 'list');
                return r;
            }
            if (msgEl && msgEl.dataset.from === 'list') clearMsg();
            applyList(r);
            return loadExcludes().then(function () { return r; });
        });
    }

    // ── 操作 ──
    function addFolder(path) {
        return safe({ action: 'add', path: path }).then(function (r) {
            if (r.ok === false) { failMsg('追加できません', r); return false; }
            return refresh().then(function () { return true; });
        });
    }
    function removeFolder(path) {
        clearMsg();
        return safe({ action: 'remove', path: path }).then(function (r) {
            if (r.ok === false) { failMsg('登録を外せません', r); return false; }
            dropExcludes(path);
            return refresh().then(function () { return true; });
        });
    }
    function reindexFolder(path) {
        clearMsg();
        return safe({ action: 'reindex', path: path }).then(function (r) {
            if (r.ok === false) { failMsg('再インデックスを始められません', r); return null; }
            return refresh();
        });
    }
    // path を登録する。replace があれば、登録できたあとで古い方を外す（「変更」）
    function submitPath(path, replace) {
        clearMsg();
        var p = String(path || '').trim();
        if (!p) { showMsg('フォルダのパスが空です'); return Promise.resolve(false); }
        if (replace && normPath(replace) === normPath(p)) { showMsg('同じフォルダです'); return Promise.resolve(false); }
        return addFolder(p).then(function (ok) {
            if (!ok) return false;
            return replace ? removeFolder(replace).then(function () { return true; }) : true;
        });
    }

    // ── フォルダの選び方（ダイアログ → 窓の外なら手入力欄） ──
    function closeManual() {
        if (!manualEl) return;
        manualEl.remove();
        manualEl = null;
        layout();
    }
    function openManual(replace) {
        closeManual();
        var input = mk('input', { type: 'text', id: 'nnPathInput', class: 'nn-finput', placeholder: 'C:\\Users\\…\\資料 または /home/…/docs', spellcheck: 'false' });
        var ok = mk('button', { type: 'button', id: 'nnPathOk', class: 'ms-btn sm primary', text: replace ? '変更' : '追加' });
        var cancel = mk('button', { type: 'button', id: 'nnPathCancel', class: 'ms-btn sm', text: 'キャンセル' });
        manualEl = mk('div', { class: 'nn-manual' }, [
            mk('div', { class: 'nn-fnote', text: replace ? '新しいフォルダのパスを入力してください（' + replace + ' から変更）'
                : 'フォルダのパスを入力して追加します（ダイアログを出せない環境です）' }),
            mk('div', { class: 'nn-manual-row' }, [input, ok, cancel]),
        ]);
        var submit = function () { return submitPath(input.value, replace).then(function (done) { if (done) closeManual(); }); };
        ok.addEventListener('click', submit);
        cancel.addEventListener('click', closeManual);
        input.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') { e.preventDefault(); submit(); } else if (e.key === 'Escape') closeManual();
        });
        layout();
        input.focus();
    }
    function pickFolder(replace) {
        clearMsg();
        var cc = global.CompClient;
        var dlg = (cc && typeof cc.dialog === 'function')
            ? Promise.resolve().then(function () { return cc.dialog('folder', {}); }).catch(function (e) { return { status: 'error', message: errText(e) }; })
            : Promise.resolve({ status: 'no_dialog' });
        return dlg.then(function (res) {
            var status = res && res.status;
            if (status === 'ok') {
                var path = res.path || (Array.isArray(res.paths) ? res.paths[0] : '');
                if (path) return submitPath(path, replace);
                showMsg('フォルダが選ばれませんでした');
            } else if (status === 'cancelled' || status === 'cancel') {
                return null;
            } else if (status === 'no_dialog') {
                console.warn(LOG + ' degraded: no dialog here; falling back to the typed path');
                openManual(replace);
            } else showMsg('フォルダを選べません: ' + ((res && res.message) || '不明なエラー'));
            return null;
        });
    }

    // ── 引用の行き先（フォルダの中のファイルなら木のその行を強調する）。返りは強調した行か null ──
    function expandAncestors(b, relPath) {
        var parts = String(relPath || '').split('/'), prefix = '', changed = false;
        for (var i = 0; i < parts.length - 1; i++) {
            prefix = prefix ? prefix + '/' + parts[i] : parts[i];
            if (b.collapsed.delete(prefix)) changed = true;
        }
        if (changed) { saveCollapsed(b.path, b.collapsed); applyVisibility(b); }
    }
    function rowForOrigin(origin) {
        var o = normPath(origin);
        if (!o) return null;
        var hit = null, hitBlock = null;
        blocks.forEach(function (b) {
            if (hit) return;
            var base = normPath(b.path);
            if (o.indexOf(base + '/') !== 0) return;
            var rel = o.slice(base.length + 1);
            Array.prototype.forEach.call(b.tree.querySelectorAll('li[data-type=file]'), function (li) {
                if (!hit && normPath(li.dataset.path) === rel) { hit = li; hitBlock = b; }
            });
        });
        if (!hit) {
            blocks.forEach(function (b) {
                if (hit) return;
                Array.prototype.forEach.call(b.tree.querySelectorAll('li[data-type=file]'), function (li) {
                    var lp = normPath(li.dataset.path);
                    if (!hit && (lp === o || lp.split('/').pop() === o)) { hit = li; hitBlock = b; }
                });
            });
        }
        if (hit && hitBlock) expandAncestors(hitBlock, hit.dataset.path);
        return hit;
    }

    // ── 殻の left(el) の口から呼ばれる ──
    function mount(el) {
        if (root === el) return;
        root = el;
        root.classList.add('nn-sources');
        body = mk('div', { class: 'nn-sources-body' });
        var reload = mk('button', { type: 'button', id: 'nnReloadFolders', class: 'ms-btn sm', text: '↻', title: 'ソースを読み直す' });
        reload.addEventListener('click', function () { clearMsg(); blocks.forEach(function (b) { loadTree(b); }); refresh(); });
        var add = mk('button', { type: 'button', id: 'nnAddFolder', class: 'ms-btn sm', text: '＋ 追加', title: 'ソースのフォルダを追加（中を索引して引用つきの質問に使う）' });
        add.addEventListener('click', function () { pickFolder(null); });
        root.appendChild(mk('div', { class: 'ms-sec-h nn-sources-h' }, [mk('span', { text: '📁 ソースのフォルダ' }), mk('span', { class: 'nn-grow' }), reload, add]));
        root.appendChild(body);
        refresh();
    }

    Sx.mount = mount;
    Sx.refresh = refresh;
    Sx.loadExcludes = loadExcludes;
    Sx.excluded = function () { return exclude.slice(); };
    Sx.excludedLine = excludedLine;
    Sx.rowForOrigin = rowForOrigin;
    Sx.loadTree = function (path) { var b = blocks.get(path); return b ? loadTree(b) : Promise.resolve(); };
    Sx.stop = function () {
        if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
        hideHover();
    };
    Sx.clearMessage = clearMsg;
    Sx.closeManual = closeManual;
    global.compNoteSources = Sx;
})(window);
