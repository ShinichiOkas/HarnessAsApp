/* app.js — comp-note の頁。殻 CompScribe（comp-scribe.js）の上の文書の型。
 *
 * 区画（殻が組む・文書の型）: 左 📎 資料（ソースフォルダの木・個別の資料）｜中央 盤（成果物の Markdown）｜
 * 右タブ［💬 会話・🕘 履歴］。
 *   成果物（Markdown）→ 中央の盤。プレビュー切り替えは盤の上の帯の「✏️ 直接編集」⇔「👁 プレビュー」
 *   チャット → 右の 💬 会話タブ（殻の会話の欄。ホスト AI が comp_note_listen で受け取る）
 *   モード切替（質問・要約・レポート・編集）→ 会話タブの入力欄の上の「モード」の札。レポート選択時に「構成」の欄が出る
 *   FAQ ボタン → モードの行の「FAQ をつくる」（押すとモード情報・除外ファイル情報を添えてチャット送信）
 *   「→ 成果物に追加」→ 回答の下のボタン／引用 → 回答の下の出典カード「→ 左で開く」（左の資料／フォルダの該当出典を強調）
 *   コピー・ファイル保存（.md）→ 文書メニューの「Markdown で書き出し…」「クリップボードへコピー」
 *
 * 引用: `[source: 出どころ#段落]` を Markdown 描画後のテキストノードでクリック可能な札に差し替える
 * （`data-source`・`data-para`。出どころの題は資料の一覧から引く。資料の id でなければパスの末尾）。
 *
 * 頁は op を送り、返りの版で描き直す（JS で op を当てない）。直接編集の確定は欄を離れた・プレビューへ戻したとき
 * 最小段落差分の 1 つの op で送る。編集中は CompScribe.busy(true) を立て、確定の返りで下ろす。
 */
(function (global) {
    'use strict';

    var LOG = '[comp-note]';
    var KEY = 'para:';
    var CITATION_RE = /\[source:[ \t]*([^\]\n#\s][^\]\n]*?)#(\d+)\]/g;
    var MODES = [
        { key: 'qa', label: '質問' },
        { key: 'summary', label: '要約' },
        { key: 'report', label: 'レポート' },
        { key: 'edit', label: '編集' },
    ];
    var FAQ_MODE = 'faq';
    var FAQ_PROMPT = 'これまでの会話と資料から FAQ を作って、成果物に足してください。';
    var DEFAULT_MODE = 'qa';
    var FOCUS_MS = 2000;

    var st = {
        doc: null, revision: -1, readonly: false, viewing: null, meta: null,
        editing: false, dirty: false, committing: false, highlighted: [], lastOps: null,
        prefix: null,
        mode: DEFAULT_MODE, faqBusy: false,
        materials: [], matLoading: null, matAt: 0,
    };
    var ui = {};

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

    function say(text, kind) {
        if (global.CompScribe && CompScribe.say) CompScribe.say(text, kind);
    }

    // 共通のツール（`<prefix>_docs`・`_materials`・`_say`）を呼ぶ。接頭辞は app.json の tool_prefix（殻と同じ）
    function common(tool, args) {
        var cc = global.CompClient;
        if (!cc || typeof cc.callTool !== 'function') return Promise.reject(new Error('UI キットがありません（comp-note を起動して開いてください）'));
        return cc.callTool((st.prefix || 'comp_note') + '_' + tool, args || {});
    }

    function appTool(name, args) {
        var cc = global.CompClient;
        if (!cc || typeof cc.callTool !== 'function') return Promise.reject(new Error('UI キットがありません（comp-note を起動して開いてください）'));
        return cc.callTool(name, args || {});
    }

    // ------------------------------------------------------------ 盤の本文（ブロック結合）
    function blocksOf(doc) { return (doc && Array.isArray(doc.blocks)) ? doc.blocks : []; }

    function textOf(doc) {
        var bs = blocksOf(doc);
        var s = (doc && doc.lead) || '';
        bs.forEach(function (b, i) { s += b.text + (i < bs.length - 1 ? (b.sep || '\n\n') : ''); });
        return s + ((doc && doc.tail) || '');
    }

    function spansOf(doc) {
        var bs = blocksOf(doc), at = ((doc && doc.lead) || '').length, out = [];
        bs.forEach(function (b, i) {
            out.push({ id: b.id, start: at, end: at + b.text.length });
            at += b.text.length + (i < bs.length - 1 ? (b.sep || '\n\n').length : 0);
        });
        return out;
    }

    function stripBlank(s) {
        return String(s).replace(/^(?:[ \t]*\n)+/, '').replace(/\s+$/, '');
    }

    var AFTER_BOUNDARY = /^(?:[ \t]*\n){2}|^\s*$/;
    var BEFORE_BOUNDARY = /(?:\n[ \t]*\n)$|^\s*$/;

    /* 編集の欄の本文 `text` を、描いた盤 `doc` に対する最小範囲の 1 つの op にする。変わっていなければ null。 */
    function opFor(doc, text) {
        var old = textOf(doc), neu = String(text).replace(/\r\n?/g, '\n');
        if (old === neu) return null;
        var spans = spansOf(doc), n = spans.length;
        var lo = old.length, ln = neu.length, p = 0, q = 0;
        while (p < lo && p < ln && old.charCodeAt(p) === neu.charCodeAt(p)) p++;
        while (q < lo - p && q < ln - p && old.charCodeAt(lo - 1 - q) === neu.charCodeAt(ln - 1 - q)) q++;
        var delta = ln - lo;
        var F = 0;
        while (F < n && spans[F].end <= p && AFTER_BOUNDARY.test(neu.slice(spans[F].end))) F++;
        var B = 0;
        while (B < n - F) {
            var sp = spans[n - 1 - B];
            if (sp.start >= lo - q && BEFORE_BOUNDARY.test(neu.slice(0, sp.start + delta))) B++;
            else break;
        }
        var from = F > 0 ? spans[F - 1].end : 0;
        var to = B > 0 ? spans[n - B].start + delta : ln;
        var mid = stripBlank(neu.slice(from, Math.max(from, to)));
        if (F + B >= n) {
            if (!mid) return null;
            if (F > 0) return { action: 'insert', after: spans[F - 1].id, text: mid };
            if (n > 0) return { action: 'insert', before: spans[0].id, text: mid };
            return { action: 'insert', text: mid };
        }
        var op = { action: 'replace', id: spans[F].id, text: mid };
        if (n - B - 1 > F) op.to = spans[n - B - 1].id;
        return op;
    }

    // ------------------------------------------------------------ 資料の一覧（引用の題を引く）
    function loadMaterials(force) {
        if (st.matLoading) return st.matLoading;
        if (!force && Date.now() - st.matAt < 1500) return Promise.resolve(st.materials);
        st.matLoading = common('materials', { action: 'list' }).then(function (r) {
            st.matLoading = null;
            st.matAt = Date.now();
            if (r && r.ok) { st.materials = r.materials || []; relabelCites(); }
            return st.materials;
        }, function (e) {
            st.matLoading = null;
            st.matAt = Date.now();
            console.info(LOG + ' degraded: could not list materials for citation titles (' + e.message + ')');
            return st.materials;
        });
        return st.matLoading;
    }

    function materialOf(origin) {
        var o = String(origin);
        for (var i = 0; i < st.materials.length; i++) if (st.materials[i].id === o) return st.materials[i];
        return null;
    }

    function baseName(p) {
        var s = String(p).replace(/[\\/]+$/, '');
        var i = Math.max(s.lastIndexOf('/'), s.lastIndexOf('\\'));
        return i >= 0 ? s.slice(i + 1) : s;
    }

    function titleOf(origin) {
        var m = materialOf(origin);
        if (m) return m.title || m.id;
        return /[\\/]/.test(origin) ? baseName(origin) : String(origin);
    }

    // ------------------------------------------------------------ 引用の札
    function citeChip(origin, para) {
        var t = titleOf(origin);
        return mk('span', { class: 'nn-cite', 'data-source': origin, 'data-para': para, role: 'button', tabindex: '0',
            text: '📎 ' + t + '・段落' + para,
            title: '出典: ' + t + '（段落 ' + para + '）— クリックで左の資料を強調' });
    }

    /* 描いた HTML のテキストノードから `[source: 出どころ#段落]` を探して札に差し替える（code・pre の中は触らない）。 */
    function citeify(root) {
        var found = [];
        if (!root || !document.createTreeWalker) return found;
        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
        var nodes = [], n;
        while ((n = walker.nextNode())) {
            if (n.parentNode && n.parentNode.closest && n.parentNode.closest('code, pre, .nn-cite')) continue;
            CITATION_RE.lastIndex = 0;
            if (CITATION_RE.test(n.nodeValue)) nodes.push(n);
        }
        nodes.forEach(function (node) {
            var s = node.nodeValue, frag = document.createDocumentFragment(), last = 0, m;
            CITATION_RE.lastIndex = 0;
            while ((m = CITATION_RE.exec(s)) !== null) {
                if (m.index > last) frag.appendChild(document.createTextNode(s.slice(last, m.index)));
                var origin = m[1].trim(), para = Number(m[2]);
                frag.appendChild(citeChip(origin, para));
                found.push({ origin: origin, para: para });
                last = m.index + m[0].length;
            }
            if (last < s.length) frag.appendChild(document.createTextNode(s.slice(last)));
            node.parentNode.replaceChild(frag, node);
        });
        return found;
    }

    // 資料の一覧が後から来たとき、描いた札の題を引き直す
    function relabelCites() {
        Array.prototype.forEach.call(document.querySelectorAll('.ms-shell .nn-cite, .ms-shell .nn-src'), function (c) {
            var origin = c.getAttribute('data-source'), para = c.getAttribute('data-para'), t = titleOf(origin);
            if (c.classList.contains('nn-cite')) {
                c.textContent = '📎 ' + t + '・段落' + para;
                c.title = '出典: ' + t + '（段落 ' + para + '）— クリックで左の資料を強調';
            } else {
                var tt = c.querySelector('.nn-src-t');
                if (tt) tt.textContent = t + '・段落 ' + para;
            }
        });
    }

    function needTitles(found) {
        if (found.some(function (f) { return !materialOf(f.origin) && !/[\\/]/.test(f.origin); })) loadMaterials(false);
    }

    /* 出典を左の資料／ソースフォルダの木で強調する。窓が狭くて左が畳まれていれば開く。 */
    function focusMaterial(origin) {
        var shell = document.querySelector('.ms-shell');
        var rows = Array.prototype.slice.call(document.querySelectorAll('.ms-shell .ms-mat[data-id]'));
        var row = rows.filter(function (r) { return r.getAttribute('data-id') === String(origin); })[0];
        if (!row) {
            var want = titleOf(origin);
            row = rows.filter(function (r) { var t = r.querySelector('.ms-mat-title'); return t && t.textContent === want; })[0];
        }
        if (!row && global.compNoteSources) row = global.compNoteSources.rowForOrigin(origin);
        if (!row) {
            say('出典「' + titleOf(origin) + '」は資料の一覧にありません（フォルダの中のファイルか、外した資料です）。', 'warn');
            return false;
        }
        if (shell) shell.classList.add('ms-left-open');
        Array.prototype.forEach.call(document.querySelectorAll('.ms-shell .nn-focus'), function (r) { r.classList.remove('nn-focus'); });
        row.classList.add('nn-focus');
        if (row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
        setTimeout(function () { row.classList.remove('nn-focus'); }, FOCUS_MS);
        return true;
    }

    function onCiteClick(e) {
        var t = e.target && e.target.closest && e.target.closest('.nn-cite, .nn-src');
        if (!t || !t.closest('.ms-shell')) return;
        e.preventDefault();
        e.stopPropagation();
        focusMaterial(t.getAttribute('data-source'));
    }

    // ------------------------------------------------------------ 盤の面（成果物）
    function buildFace(el) {
        if (ui.face === el) return;
        ui.face = el;
        el.classList.add('nn-face');
        ui.chip = mk('span', { class: 'ms-chip ok nn-sync', text: '同期済み' });
        ui.count = mk('span', { class: 'nn-count' });
        ui.toggle = mk('button', { class: 'ms-btn nn-toggle', type: 'button', 'data-act': 'toggle-edit', text: '✏️ 直接編集', title: '直接編集 / プレビュー' });
        ui.bar = mk('div', { class: 'nn-bar' }, [
            mk('span', { class: 'nn-bar-title', text: '📄 成果物' }), ui.chip, mk('span', { class: 'nn-grow' }), ui.count, ui.toggle,
        ]);
        ui.preview = mk('article', { class: 'nn-doc markdown-body' });
        ui.editor = mk('textarea', { class: 'nn-editor', spellcheck: 'false', placeholder: '# 成果物...', hidden: true });
        el.appendChild(ui.bar);
        el.appendChild(ui.preview);
        el.appendChild(ui.editor);
        ui.toggle.addEventListener('click', toggleEdit);
        ui.editor.addEventListener('input', markDirty);
        ui.editor.addEventListener('blur', function () { if (st.dirty) commit(); });
    }

    function markDirty() {
        if (!st.dirty) { st.dirty = true; CompScribe.busy(true); }
        paintChip();
    }

    function paintChip() {
        if (!ui.chip) return;
        var t, cls;
        if (st.viewing !== null) { t = '過去の版（rev ' + st.viewing + '）'; cls = 'info'; }
        else if (st.readonly) { t = '読み取りだけ'; cls = 'warn'; }
        else if (st.committing) { t = '送っています…'; cls = 'info'; }
        else if (st.dirty) { t = '編集中（欄を離れると送ります）'; cls = 'warn'; }
        else { t = '同期済み'; cls = 'ok'; }
        ui.chip.textContent = t;
        ui.chip.className = 'ms-chip nn-sync ' + cls;
        var locked = st.readonly || st.viewing !== null;
        ui.toggle.disabled = locked && !st.editing;
        ui.editor.readOnly = locked;
    }

    function paintCount(doc) {
        var t = textOf(doc);
        ui.count.textContent = '段落 ' + blocksOf(doc).length + '・約 ' + t.replace(/\s/g, '').length.toLocaleString() + ' 字';
    }

    function paintPreview(doc) {
        var box = ui.preview;
        box.textContent = '';
        var bs = blocksOf(doc), found = [];
        if (!bs.length) {
            box.appendChild(mk('p', { class: 'nn-empty', text: 'まだ何も書かれていません。会話で質問・要約・レポートを頼むか、「✏️ 直接編集」で書き始めてください。' }));
            return;
        }
        bs.forEach(function (b) {
            var para = mk('div', { class: 'nn-para', 'data-key': KEY + b.id });
            var html = (typeof CompMd === 'undefined') ? null : CompMd.render(b.text);
            if (html === null) para.textContent = b.text; else para.innerHTML = html;
            found = found.concat(citeify(para));
            if (st.highlighted.indexOf(KEY + b.id) >= 0) para.classList.add('nn-hl');
            box.appendChild(para);
        });
        needTitles(found);
    }

    function render(el, doc, changes, opts) {
        opts = opts || {};
        buildFace(el);
        var prevDocId = st.meta && st.meta.id;
        st.doc = doc;
        st.revision = opts.revision;
        st.readonly = !!opts.readonly;
        st.viewing = opts.viewing === true ? opts.revision : null;
        st.meta = opts.doc || st.meta;
        var nextDocId = st.meta && st.meta.id;
        if (nextDocId && nextDocId !== prevDocId) {
            loadMaterials(true);
            if (global.compNoteSources && typeof global.compNoteSources.loadExcludes === 'function') {
                global.compNoteSources.loadExcludes();
            }
        }
        paintPreview(doc);
        paintCount(doc);
        // 欄を出していて手が無ければ、欄も今の盤に合わせる（手の途中は殻が描き直しを溜めるのでここへ来ない）
        if (st.editing && !st.dirty) {
            var pos = ui.editor.selectionStart;
            ui.editor.value = textOf(doc);
            try { ui.editor.selectionStart = ui.editor.selectionEnd = Math.min(pos, ui.editor.value.length); } catch (e) { /* 見えていない */ }
        }
        paintChip();
        paintModes();
    }

    function highlight(keys) {
        st.highlighted = (keys || []).filter(function (k) { return String(k).indexOf(KEY) === 0; });
        if (!ui.preview) return;
        Array.prototype.forEach.call(ui.preview.querySelectorAll('.nn-para'), function (p) {
            p.classList.toggle('nn-hl', st.highlighted.indexOf(p.getAttribute('data-key')) >= 0);
        });
    }

    // ------------------------------------------------------------ 直接編集と送る
    function send(ops) {
        st.lastOps = ops;
        return CompScribe.write(ops).then(function (r) {
            if (!r || r.ok === false) console.info(LOG + ' write was not applied: ' + ((r && (r.code || r.message)) || 'unknown'));
            return r;
        });
    }

    function commit() {
        if (!st.dirty || st.committing) return Promise.resolve(null);
        var op = opFor(st.doc, ui.editor.value);
        if (!op) { st.dirty = false; CompScribe.busy(false); paintChip(); return Promise.resolve(null); }
        st.committing = true;
        paintChip();
        st.dirty = false;
        return send([op]).then(function (r) {
            st.committing = false;
            if (!st.dirty) CompScribe.busy(false);
            paintChip();
            return r;
        }, function (e) {
            st.committing = false;
            if (!st.dirty) CompScribe.busy(false);
            say('送れませんでした（' + e.message + '）', 'err');
            paintChip();
        });
    }

    function toggleEdit() {
        if (!st.editing) {
            if (st.readonly || st.viewing !== null) return Promise.resolve(null);
            st.editing = true;
            ui.editor.value = textOf(st.doc);
            ui.editor.hidden = false;
            ui.preview.hidden = true;
            ui.toggle.textContent = '👁 プレビュー';
            ui.toggle.classList.add('primary');
            ui.editor.focus();
            paintChip();
            return Promise.resolve(null);
        }
        var p = commit();
        st.editing = false;
        ui.editor.hidden = true;
        ui.preview.hidden = false;
        ui.toggle.textContent = '✏️ 直接編集';
        ui.toggle.classList.remove('primary');
        paintChip();
        return p;
    }

    // 回答を成果物の末尾へ（人の手の insert。返りの版で殻が描き直す）
    function addToBoard(text) {
        if (!st.doc) { say('文書が開いていません。', 'warn'); return Promise.resolve(null); }
        if (st.readonly || st.viewing !== null) { say('読み取りだけの間は成果物に足せません。', 'warn'); return Promise.resolve(null); }
        var t = stripBlank(text || '');
        if (!t) return Promise.resolve(null);
        return send([{ action: 'insert', text: t }]).then(function (r) {
            if (r && r.ok) say('回答を成果物に足しました（rev ' + r.revision + '）。', 'ok');
            return r;
        });
    }

    // ------------------------------------------------------------ 会話のモードの行・構成の欄（殻の chatTools の口）
    function mountChatTools(el) {
        ui.modeBtns = {};
        var row = mk('div', { class: 'nn-tools', role: 'group', 'aria-label': 'モード' }, [mk('span', { class: 'nn-tools-lbl', text: 'モード' })]);
        MODES.forEach(function (m) {
            var b = mk('button', { class: 'nn-mode', type: 'button', 'data-mode': m.key, text: m.label, title: m.label + 'のモードにする' });
            b.addEventListener('click', function () { setMode(m.key); });
            ui.modeBtns[m.key] = b;
            row.appendChild(b);
        });
        ui.faqBtn = mk('button', { class: 'nn-mode nn-faq', type: 'button', 'data-mode': FAQ_MODE, text: 'FAQ をつくる',
            title: 'これまでの会話と資料から FAQ を作って成果物へ' });
        ui.faqBtn.addEventListener('click', function () { makeFaq(); });
        row.appendChild(ui.faqBtn);
        ui.reportIn = mk('input', { type: 'text', placeholder: '例: 概要, 現状, 課題, 提案', 'aria-label': '構成' });
        ui.reportBar = mk('div', { class: 'nn-report', hidden: true }, [mk('label', { text: '構成（任意・カンマか改行で区切る）' }), ui.reportIn]);
        el.appendChild(row);
        el.appendChild(ui.reportBar);
        paintModes();
    }

    function modeLabel(key) {
        if (key === FAQ_MODE) return 'FAQ';
        for (var i = 0; i < MODES.length; i++) if (MODES[i].key === key) return MODES[i].label;
        return String(key);
    }

    function paintModes() {
        if (ui.modeBtns) {
            Object.keys(ui.modeBtns).forEach(function (k) {
                ui.modeBtns[k].classList.toggle('on', st.mode === k);
                ui.modeBtns[k].setAttribute('aria-pressed', st.mode === k ? 'true' : 'false');
            });
            ui.faqBtn.disabled = st.faqBusy || !st.doc;
            ui.faqBtn.textContent = st.faqBusy ? 'FAQ を依頼中…' : 'FAQ をつくる';
            ui.reportBar.hidden = st.mode !== 'report';
        }
        var s = document.querySelector('.ms-statusbar .nn-mode-status');
        if (s) s.textContent = 'モード: ' + modeLabel(st.faqBusy ? FAQ_MODE : st.mode);
    }

    function setMode(key) {
        st.mode = key;
        paintModes();
        return Promise.resolve({ ok: true, mode: key });
    }

    function composeOutgoing(text, modeKey) {
        var out = '[モード: ' + modeLabel(modeKey) + ']\n' + text;
        if (modeKey === 'report' && ui.reportIn) {
            var items = String(ui.reportIn.value || '').split(/[,，、\n]+/).map(function (s) { return s.trim(); }).filter(Boolean);
            if (items.length) out += '\n\n構成（見出し）: ' + items.join('・');
        }
        var ex = global.compNoteSources ? global.compNoteSources.excludedLine() : '';
        return ex ? out + '\n\n' + ex : out;
    }

    // 送る文にモード・構成・除外ファイル情報を添える（殻の beforeSend の口 → ホスト AI の comp_note_listen へ届く）
    function beforeSend(text) {
        return composeOutgoing(text, st.mode);
    }

    /* 「FAQ をつくる」: モード情報（FAQ）・除外ファイル情報を添えてチャット送信する。 */
    function makeFaq() {
        if (st.faqBusy) return Promise.resolve(null);
        if (!st.doc) { say('文書が開いていないので頼めません。先に開くか作ってください。', 'warn'); return Promise.resolve(null); }
        st.faqBusy = true;
        paintModes();
        var msg = composeOutgoing(FAQ_PROMPT, FAQ_MODE);
        return common('say', { message: msg }).then(function (r) {
            st.faqBusy = false;
            paintModes();
            if (r && r.ok === false) {
                say(r.message || 'FAQ を頼めませんでした。', 'warn');
            } else {
                var shell = global.CompScribe && CompScribe._internals && CompScribe._internals.shell && CompScribe._internals.shell();
                if (shell && typeof shell.refresh === 'function') shell.refresh(false);
            }
            return r;
        }, function (e) {
            st.faqBusy = false;
            paintModes();
            say('FAQ を頼めませんでした（' + e.message + '）', 'err');
            return null;
        });
    }

    // ------------------------------------------------------------ 会話の行の飾り（殻の chatDecorate の口）
    function decorateChat(col, ln) {
        if (!col || !ln) return;
        var bubble = col.querySelector('.bubble');
        var found = bubble ? citeify(bubble) : [];
        needTitles(found);
        if ((ln.speaker !== 'agent' && ln.speaker !== 'scribe') || !ln.text) return;
        var under = mk('div', { class: 'nn-under' });
        var seen = {};
        found.forEach(function (f) {
            var k = f.origin + '#' + f.para;
            if (seen[k]) return;
            seen[k] = true;
            under.appendChild(mk('div', { class: 'nn-src', 'data-source': f.origin, 'data-para': f.para, role: 'button', tabindex: '0',
                title: 'クリックで左の資料のその出典を強調' }, [
                mk('span', { class: 'nn-src-t', text: titleOf(f.origin) + '・段落 ' + f.para }),
                mk('span', { class: 'nn-src-go', text: '→ 左で開く' }),
            ]));
        });
        var add = mk('button', { class: 'ms-btn sm nn-add', type: 'button', text: '→ 成果物に追加', title: 'この回答を成果物の末尾に足す' });
        var text = String(ln.text);
        add.addEventListener('click', function (e) { e.stopPropagation(); addToBoard(text); });
        under.appendChild(mk('div', { class: 'nn-under-acts' }, [add]));
        col.appendChild(under);
    }

    // ------------------------------------------------------------ メニュー（書き出し・コピー）
    var MD_FILE_TYPES = ['Markdown files (*.md)', 'All files (*.*)'];

    function runExport(path) {
        return appTool('comp_note_export_dialog', { path: path || '' }).then(function (r) {
            if (r && r.ok) say('成果物を書き出しました: ' + (r.file_path || r.path || ''), 'ok');
            else say((r && (r.error || r.message)) || '書き出せませんでした。', 'warn');
            return r;
        });
    }

    function exportDoc() {
        var cc = global.CompClient;
        var name = ((st.meta && st.meta.name) || 'note').replace(/\.md$/i, '') + '.md';
        var pick = (cc && cc.dialog)
            ? cc.dialog('save', { save_filename: name, file_types: MD_FILE_TYPES })
            : Promise.resolve({ status: 'no_dialog' });
        return pick.then(function (picked) {
            if (picked && picked.status === 'ok' && picked.path) return runExport(picked.path);
            if (picked && (picked.status === 'cancel' || picked.status === 'cancelled')) return null;
            var input = global.prompt('書き出し先パスを入力してください（空のまま OK で exports/' + name + ' へ書き出します）', '');
            if (input === null) return null;
            return runExport(String(input).trim());
        }).catch(function (e) { console.error(LOG + ' export failed', e); say('書き出しに失敗しました（' + e.message + '）', 'err'); });
    }

    function copyDoc() {
        var text = textOf(st.doc);
        var fallback = function () {
            try {
                var ta = mk('textarea', { style: 'position:fixed;left:-9999px;top:0' });
                ta.value = text;
                document.body.appendChild(ta);
                ta.select();
                var ok = document.execCommand('copy');
                document.body.removeChild(ta);
                return ok;
            } catch (e) { return false; }
        };
        var p = (navigator.clipboard && navigator.clipboard.writeText)
            ? navigator.clipboard.writeText(text).then(function () { return true; }, function () { return fallback(); })
            : Promise.resolve(fallback());
        return p.then(function (ok) {
            if (ok) say('成果物の Markdown をクリップボードへコピーしました。', 'ok');
            else { console.info(LOG + ' degraded: clipboard copy failed'); say('クリップボードへコピーできませんでした。', 'warn'); }
            return ok;
        });
    }

    function paintStatusMode() {
        var bar = document.querySelector('.ms-statusbar');
        if (!bar || bar.querySelector('.nn-mode-status')) return;
        bar.appendChild(mk('span', { class: 'ms-status-item nn-mode-status', text: 'モード: ' + modeLabel(st.mode) }));
    }

    // ------------------------------------------------------------ 起動
    function start() {
        if (!global.CompScribe) {
            document.body.appendChild(mk('p', { class: 'nn-fatal', text: '殻（comp-scribe.js）が読み込まれていません。comp-note を起動して開いてください。' }));
            console.error(LOG + ' degraded: CompScribe is missing');
            return;
        }
        var cc = global.CompClient;
        Promise.resolve(cc && cc.ready).then(function (app) {
            st.prefix = (app && (app.tool_prefix || (app.scribe && app.scribe.prefix))) || 'comp_note';
        }, function () { st.prefix = 'comp_note'; });
        CompScribe.mount({
            layout: 'document',
            agentLabel: '資料の専門家',
            render: render,
            highlight: highlight,
            chatCopy: true,
            left: function (el) { if (global.compNoteSources) global.compNoteSources.mount(el); },
            chatTools: mountChatTools,
            beforeSend: beforeSend,
            chatDecorate: decorateChat,
            menu: [
                { label: 'Markdown で書き出し…', sub: 'ファイル保存（.md）', needsDoc: true, run: exportDoc },
                { label: 'クリップボードへコピー', sub: 'Markdown', needsDoc: true, run: copyDoc },
            ],
        }).then(function () {
            paintStatusMode();
            if (!ui.modeBtns) console.warn(LOG + ' degraded: the shell has no chatTools hook; the mode row is not shown');
            paintModes();
        });
        document.addEventListener('click', onCiteClick, true);
        document.addEventListener('keydown', function (e) {
            if ((e.key === 'Enter' || e.key === ' ') && e.target && e.target.classList &&
                (e.target.classList.contains('nn-cite') || e.target.classList.contains('nn-src'))) onCiteClick(e);
        });
    }

    global.compNotePage = {
        // 試験と調べ物のための口（頁の動きには使わない）
        state: function () {
            return { revision: st.revision, readonly: st.readonly, viewing: st.viewing, editing: st.editing, dirty: st.dirty,
                     committing: st.committing, highlighted: st.highlighted.slice(), lastOps: st.lastOps, text: textOf(st.doc),
                     mode: st.mode, faqBusy: st.faqBusy, prefix: st.prefix,
                     materials: st.materials.map(function (m) { return m.id; }) };
        },
        MODES: MODES.map(function (m) { return { key: m.key, label: m.label }; }),
        FAQ_MODE: FAQ_MODE,
        CITATION_RE: CITATION_RE.source,
        opFor: opFor,
        textOf: textOf,
        citeify: citeify,
        titleOf: titleOf,
        toggleEdit: toggleEdit,
        commit: commit,
        setMode: setMode,
        makeFaq: makeFaq,
        beforeSend: beforeSend,
        addToBoard: addToBoard,
        focusMaterial: focusMaterial,
        loadMaterials: function () { return loadMaterials(true); },
        exportDoc: exportDoc,
        copyDoc: copyDoc,
    };

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})(window);
