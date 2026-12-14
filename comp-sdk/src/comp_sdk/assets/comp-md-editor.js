/* comp-md-editor.js — Markdown の盤（Python の comp_sdk.markdown_board）の面。プレビュー ⇔ 直接編集と書き出し。
 *
 *   var editor = CompMdEditor.create({
 *     title: '📄 成果物',                     帯の題
 *     placeholder: '# 成果物...',             空の編集欄に出す文
 *     empty: 'まだ何も書かれていません。…',    段落が無いときのプレビューの文
 *     exportTool: 'comp_x_export_dialog',     書き出しのツール（人だけ・引数 path）
 *     exported: function (r, path) { … },     書き出せたときに出す文を返す
 *     toggleTitle, defaultName,               （任意）切り替えボタンの説明・名前の無い文書の書き出し名
 *     renderMarkdown: function (text) { … },  （任意）段落の HTML。null なら文字のまま出す。既定は CompMd.render
 *     onFace: function (parts) { … },         （任意）面を作った直後に 1 度。parts = { preview, editor, … }
 *     onParagraph: function (el, block) { … } （任意）段落を 1 つ描くたび
 *   });
 *   CompScribe.mount({ render: editor.render, highlight: editor.highlight, … });
 *
 * 頁は op を送り、返りの版で描き直す（JS で op を当てない）。直接編集は確定したとき、描いた版と比べて変わった段落の範囲を
 * 1 つの op で送る。確定の契機は、欄を離れた・プレビューへ戻した。打ち始めたら CompScribe.busy(true)（殻が相手の変化を溜める）、
 * 確定の返りで下ろす。 */
(function (global) {
    'use strict';

    var KEY = 'para:';
    var DEFAULT_SEP = '\n\n';
    var MD_FILE_TYPES = ['Markdown files (*.md)', 'All files (*.*)'];
    var el = global.CompDom.el;

    // ------------------------------------------------------------ 盤の本文（DOM に触れない）
    function blocksOf(doc) { return (doc && Array.isArray(doc.blocks)) ? doc.blocks : []; }

    function textOf(doc) {
        var bs = blocksOf(doc);
        var s = (doc && doc.lead) || '';
        bs.forEach(function (b, i) { s += b.text + (i < bs.length - 1 ? (b.sep || DEFAULT_SEP) : ''); });
        return s + ((doc && doc.tail) || '');
    }

    // 本文の中の各段落の位置 [{id, start, end}]（textOf と同じ順で数える）
    function spansOf(doc) {
        var bs = blocksOf(doc), at = ((doc && doc.lead) || '').length, out = [];
        bs.forEach(function (b, i) {
            out.push({ id: b.id, start: at, end: at + b.text.length });
            at += b.text.length + (i < bs.length - 1 ? (b.sep || DEFAULT_SEP).length : 0);
        });
        return out;
    }

    // 前後の空行（空白だけの行）を外す。最初の行の字下げは残す
    function stripBlank(s) {
        return String(s).replace(/^(?:[ \t]*\n)+/, '').replace(/\s+$/, '');
    }

    var AFTER_BOUNDARY = /^(?:[ \t]*\n){2}|^\s*$/;     // その位置の後ろが空行で始まる（か、空白しか無い）
    var BEFORE_BOUNDARY = /(?:\n[ \t]*\n)$|^\s*$/;      // その位置の前が空行で終わる（か、空白しか無い）

    /* 編集の欄の本文 `text` を、描いた盤 `doc` に対する 1 つの op にする。変わっていなければ null。
     * 前方一致・後方一致で変わっていない段落を前と後ろから除く。段落が「変わっていない」のは、本文が一致の中に収まり、かつ
     * 新しい本文でその境目がまだ段落の境（空行）であるときだけ（段落の末尾に字を足した・空行を消して 2 段落をつないだ、を拾う）。 */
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
        if (F + B >= n) {                       // 段落の間に足しただけ（か、空白だけの違い）
            if (!mid) return null;
            if (F > 0) return { action: 'insert', after: spans[F - 1].id, text: mid };
            if (n > 0) return { action: 'insert', before: spans[0].id, text: mid };
            return { action: 'insert', text: mid };
        }
        var op = { action: 'replace', id: spans[F].id, text: mid };
        if (n - B - 1 > F) op.to = spans[n - B - 1].id;
        return op;
    }

    function renderWithCompMd(text) { return global.CompMd ? global.CompMd.render(text) : null; }

    // ------------------------------------------------------------ 面
    function create(options) {
        var renderMarkdown = options.renderMarkdown || renderWithCompMd;
        var ui = {};
        var st = {
            doc: null,          // 描いた盤の中身（{blocks, lead, tail}）
            revision: -1,
            readonly: false,
            viewing: null,      // 過去の版を見ているときの版の番号
            meta: null,         // 殻が渡す文書の情報（名前・住み家・保存の状態）
            editing: false,     // 直接編集の欄を出しているか
            dirty: false,       // 欄に確定していない手があるか
            committing: false,
            highlighted: [],
            lastOps: null,      // 直近に送った op（試験と調べ物）
        };

        function say(text, kind) { global.CompScribe.say(text, kind); }
        function info(text) { console.info('[comp-md-editor] ' + text); }
        function locked() { return st.readonly || st.viewing !== null; }

        function buildFace(host) {
            if (ui.face === host) return;
            ui.face = host;
            host.classList.add('mde-face');
            ui.chip = el('span', { class: 'ms-chip ok mde-sync', text: '同期済み' });
            ui.count = el('span', { class: 'mde-count' });
            ui.toggle = el('button', { class: 'ms-btn mde-toggle', type: 'button', 'data-act': 'toggle-edit', text: '✏️ 直接編集', title: options.toggleTitle });
            ui.preview = el('article', { class: 'mde-doc markdown-body' });
            ui.editor = el('textarea', { class: 'mde-editor', spellcheck: 'false', placeholder: options.placeholder, hidden: true });
            host.appendChild(el('div', { class: 'mde-bar' }, [
                el('span', { class: 'mde-bar-title', text: options.title }), ui.chip, el('span', { class: 'mde-grow' }), ui.count, ui.toggle,
            ]));
            host.appendChild(ui.preview);
            host.appendChild(ui.editor);
            ui.toggle.addEventListener('click', toggleEdit);
            ui.editor.addEventListener('input', markDirty);
            ui.editor.addEventListener('blur', function () { if (st.dirty) commit(); });
            if (options.onFace) options.onFace(ui);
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
            ui.chip.className = 'ms-chip mde-sync ' + cls;
            ui.toggle.disabled = locked() && !st.editing;
            ui.editor.readOnly = locked();
        }

        function paintCount() {
            var chars = textOf(st.doc).replace(/\s/g, '').length;
            ui.count.textContent = '段落 ' + blocksOf(st.doc).length + '・約 ' + chars.toLocaleString() + ' 字';
        }

        // 今の盤のプレビューを描き直す（画像が後から届いたときなど、頁からも呼べる）
        function repaint() {
            var box = ui.preview, bs = blocksOf(st.doc);
            box.textContent = '';
            if (!bs.length) {
                box.appendChild(el('p', { class: 'mde-empty', text: options.empty }));
                return;
            }
            bs.forEach(function (b) {
                var para = el('div', { class: 'mde-para', 'data-key': KEY + b.id });
                var html = renderMarkdown(b.text);
                if (html === null) para.textContent = b.text; else para.innerHTML = html;
                if (options.onParagraph) options.onParagraph(para, b);
                if (st.highlighted.indexOf(KEY + b.id) >= 0) para.classList.add('mde-hl');
                box.appendChild(para);
            });
        }

        // 殻の render の口
        function render(host, doc, changes, opts) {
            opts = opts || {};
            buildFace(host);
            st.doc = doc;
            st.revision = opts.revision;
            st.readonly = !!opts.readonly;
            // 殻は現在の版でも viewing:false を渡す（過去の版のときだけ true）。過去の版の番号は opts.revision
            st.viewing = opts.viewing === true ? opts.revision : null;
            st.meta = opts.doc || st.meta;
            repaint();
            paintCount();
            // 欄を出していて手が無ければ、欄も今の盤に合わせる（手の途中は殻が描き直しを溜めるのでここへ来ない）
            if (st.editing && !st.dirty) {
                var pos = ui.editor.selectionStart;
                ui.editor.value = textOf(doc);
                try { ui.editor.selectionStart = ui.editor.selectionEnd = Math.min(pos, ui.editor.value.length); } catch (e) { /* 見えていない */ }
            }
            paintChip();
        }

        // 殻の highlight の口
        function highlight(keys) {
            st.highlighted = (keys || []).filter(function (k) { return String(k).indexOf(KEY) === 0; });
            if (!ui.preview) return;
            Array.prototype.forEach.call(ui.preview.querySelectorAll('.mde-para'), function (p) {
                p.classList.toggle('mde-hl', st.highlighted.indexOf(p.getAttribute('data-key')) >= 0);
            });
        }

        // ------------------------------------------------------------ 直接編集と送る
        function markDirty() {
            if (!st.dirty) { st.dirty = true; global.CompScribe.busy(true); }
            paintChip();
        }

        function send(ops) {
            st.lastOps = ops;
            return global.CompScribe.write(ops).then(function (r) {
                if (!r || r.ok === false) info('write was not applied: ' + ((r && (r.code || r.message)) || 'unknown'));
                return r;
            });
        }

        // 欄の本文を op にして送る。返りの版で殻が描き直す（送ったつもりの描画を残さない）
        function commit() {
            if (!st.dirty || st.committing) return Promise.resolve(null);
            var op = opFor(st.doc, ui.editor.value);
            st.dirty = false;   // 送る前に手の印を下ろす（殻が溜めた相手の変化は、返りの全体の読み直しで一緒に描く）
            if (!op) { global.CompScribe.busy(false); paintChip(); return Promise.resolve(null); }
            st.committing = true;
            paintChip();
            function settle() {
                st.committing = false;
                if (!st.dirty) global.CompScribe.busy(false);   // 送っている間に打ち足した手があれば、手の印は立てたまま
            }
            return send([op]).then(function (r) { settle(); paintChip(); return r; }, function (e) {
                settle();
                say('送れませんでした（' + e.message + '）', 'err');
                paintChip();
            });
        }

        function showEditor(on) {
            st.editing = on;
            ui.editor.hidden = !on;
            ui.preview.hidden = on;
            ui.toggle.textContent = on ? '👁 プレビュー' : '✏️ 直接編集';
            ui.toggle.classList.toggle('primary', on);
        }

        function toggleEdit() {
            if (st.editing) {
                var sent = commit();
                showEditor(false);
                paintChip();
                return sent;
            }
            if (!locked()) {
                ui.editor.value = textOf(st.doc);
                showEditor(true);
                ui.editor.focus();
                paintChip();
            }
            return Promise.resolve(null);
        }

        // ------------------------------------------------------------ 書き出し（文書メニューの口）
        function runExport(path) {
            return global.CompClient.callTool(options.exportTool, { path: path }).then(function (r) {
                if (r && r.ok) say(options.exported(r, r.file_path || r.path || ''), 'ok');
                else say((r && (r.error || r.message)) || '書き出せませんでした。', 'warn');
                return r;
            });
        }

        function exportDoc() {
            var name = ((st.meta && st.meta.name) || options.defaultName || 'document').replace(/\.md$/i, '') + '.md';
            return global.CompClient.dialog('save', { save_filename: name, file_types: MD_FILE_TYPES }).then(function (picked) {
                if (picked.status === 'ok' && picked.path) return runExport(picked.path);
                if (picked.status === 'cancel' || picked.status === 'cancelled') return null;
                // 窓の外（ブラウザ等）ではパスを打ってもらう。空なら既定先（exports/<文書名>.md）へ書き出す
                var input = global.prompt('書き出し先パスを入力してください（空のまま OK で exports/' + name + ' へ書き出します）', '');
                return input === null ? null : runExport(String(input).trim());
            }).catch(function (e) {
                console.error('[comp-md-editor] export failed', e);
                say('書き出しに失敗しました（' + e.message + '）', 'err');
            });
        }

        return {
            state: st,
            parts: ui,
            text: function () { return textOf(st.doc); },
            locked: locked,
            render: render,
            highlight: highlight,
            repaint: repaint,
            markDirty: markDirty,
            send: send,
            commit: commit,
            toggleEdit: toggleEdit,
            exportDoc: exportDoc,
            // 試験と調べ物のための写し
            snapshot: function () {
                return { revision: st.revision, readonly: st.readonly, viewing: st.viewing, editing: st.editing, dirty: st.dirty,
                         committing: st.committing, highlighted: st.highlighted.slice(), lastOps: st.lastOps, text: textOf(st.doc) };
            },
        };
    }

    global.CompMdEditor = { create: create, textOf: textOf, opFor: opFor, stripBlank: stripBlank };
})(window);
