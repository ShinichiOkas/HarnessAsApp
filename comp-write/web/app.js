/* app.js — comp-write の頁。殻 CompScribe（comp-scribe.js）の上の文書の型。
 *
 * 区画（殻が組む・文書の型）: 左 📎 資料（この頁が「画像」の節を足す）｜中央 盤（Markdown）｜右タブ［💬 会話・🕘 履歴］。
 * 機能の置き場:
 *   画像の一覧・追加・ドロップ・Ctrl+V・クリック／ドラッグで挿入・削除 → 資料の「画像」の節
 *   プレビュー／直接編集 → 盤の上の帯の「✏️ 直接編集」
 *   書き出し（画像を埋め込んだ単一 .md）・設定を見る（image_max_edge・画像保存先・住み家） → 文書メニュー（殻の menu の口）
 *   発言のコピー → 吹き出しのホバー（殻の chatCopy）
 *   会話・自動保存・↶↷・履歴は殻と SDK に委譲
 *
 * 頁は op を送り、返りの版で描き直す（JS で op を当てない）。直接編集は確定したとき、描いた版と比べて変わった
 * 段落の範囲を 1 つの op で送る。確定の契機: 欄を離れた・プレビューへ戻した。
 * 打ち始めたら CompScribe.busy(true)（殻が相手の変化を溜める）、確定の返りで下ろす。
 */
(function (global) {
    'use strict';

    var LOG = '[comp-write]';
    var IMAGE_REF = /\/api\/images\/([^\s)"'>]+)/g;   // 本文の画像の参照（サーバーの IMAGE_URL_PATTERN と同じ形）
    var KEY = 'para:';

    var imageCache = new Map();   // 画像の名前 → data URI
    var st = {
        doc: null,          // 描いた盤の中身（{blocks, lead, tail}）
        revision: -1,
        readonly: false,
        viewing: null,
        meta: null,         // opts.doc（名前・住み家・保存の状態）
        editing: false,     // 直接編集の欄を出しているか
        dirty: false,       // 欄に確定していない手があるか
        committing: false,
        images: [],
        highlighted: [],
        dragging: null,     // 一覧からドラッグ中の画像
        lastOps: null,      // 直近に送った op（試験と調べ物）
    };
    var ui = {};

    function tool(name, args) {
        var cc = global.CompClient;
        if (!cc || typeof cc.callTool !== 'function') return Promise.reject(new Error('UI キットがありません（comp-write から起動してください）'));
        return cc.callTool(name, args || {});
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

    function say(text, kind) {
        if (global.CompScribe && CompScribe.say) CompScribe.say(text, kind);
    }

    // ------------------------------------------------------------ 盤の本文（ブロック結合）
    function blocksOf(doc) { return (doc && Array.isArray(doc.blocks)) ? doc.blocks : []; }

    function textOf(doc) {
        var bs = blocksOf(doc);
        var s = (doc && doc.lead) || '';
        bs.forEach(function (b, i) { s += b.text + (i < bs.length - 1 ? (b.sep || '\n\n') : ''); });
        return s + ((doc && doc.tail) || '');
    }

    // 本文の中の各段落の位置 [{id, start, end}]（textOf と同じ順で数える）
    function spansOf(doc) {
        var bs = blocksOf(doc), at = ((doc && doc.lead) || '').length, out = [];
        bs.forEach(function (b, i) {
            out.push({ id: b.id, start: at, end: at + b.text.length });
            at += b.text.length + (i < bs.length - 1 ? (b.sep || '\n\n').length : 0);
        });
        return out;
    }

    // 前後の空行（空白だけの行）を外す。最初の行の字下げは残す
    function stripBlank(s) {
        return String(s).replace(/^(?:[ \t]*\n)+/, '').replace(/\s+$/, '');
    }

    var AFTER_BOUNDARY = /^(?:[ \t]*\n){2}|^\s*$/;     // その位置の後ろが空行で始まる（か、空白しか無い）
    var BEFORE_BOUNDARY = /(?:\n[ \t]*\n)$|^\s*$/;      // その位置の前が空行で終わる（か、空白しか無い）

    /* 直接編集の欄の本文 `text` を、描いた盤 `doc` に対する 1 つの op にする。変わっていなければ null。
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

    // ------------------------------------------------------------ 画像（comp_write_images）
    function imageNameOf(encoded) {
        try { return decodeURIComponent(encoded); } catch (e) { return encoded; }
    }

    function referencedImages(text) {
        var names = new Set(), m;
        IMAGE_REF.lastIndex = 0;
        while ((m = IMAGE_REF.exec(String(text || ''))) !== null) names.add(imageNameOf(m[1]));
        return Array.from(names);
    }

    // 足りない画像を読んで cache に入れる（読めないものは飛ばす＝元の参照のまま描く＝壊れた画像になる）
    function loadImageData(names) {
        var missing = names.filter(function (n) { return !imageCache.has(n); });
        return Promise.all(missing.map(function (n) {
            return tool('comp_write_images', { action: 'get', name: n }).then(function (r) {
                if (r && r.ok) imageCache.set(n, 'data:' + r.mime_type + ';base64,' + r.data);
                else console.info(LOG + ' degraded: could not read image ' + n + ' (' + ((r && r.error) || 'no data') + ')');
            }, function (e) { console.warn(LOG + ' degraded: could not read image ' + n, e); });
        }));
    }

    // Markdown の描画の単一の入口。画像の参照を data URI に差し替えてから CompMd.render（無害化つき）へ
    function renderMd(text) {
        var src = String(text || '').replace(IMAGE_REF, function (m, enc) { return imageCache.get(imageNameOf(enc)) || m; });
        if (typeof CompMd === 'undefined') return null;
        return CompMd.render(src);
    }

    function formatSize(bytes) {
        if (bytes >= 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' MB';
        if (bytes >= 1024) return Math.round(bytes / 1024) + ' KB';
        return bytes + ' B';
    }

    // Markdown の () や空白を壊さないよう、リンクの中で問題になる字だけ退避する
    function imageMarkdown(entry) {
        var alt = String(entry.filename).replace(/[\[\]]/g, '');
        var url = String(entry.url).replace(/[()\s]/g, encodeURIComponent);
        return '![' + alt + '](' + url + ')';
    }

    function loadImages() {
        return tool('comp_write_images', { action: 'list' }).then(function (data) {
            var entries = (data && data.images) || [];
            return loadImageData(entries.map(function (e) { return e.filename; })).then(function () {
                st.images = entries;
                paintImages();
            });
        }, function (e) { console.error(LOG + ' could not list images', e); });
    }

    function readAsBase64(file) {
        return new Promise(function (resolve, reject) {
            var reader = new FileReader();
            reader.onload = function () { var s = String(reader.result || ''); resolve(s.slice(s.indexOf(',') + 1)); };
            reader.onerror = function () { reject(reader.error || new Error('read failed')); };
            reader.readAsDataURL(file);
        });
    }

    // ファイル群（ドロップ・ファイル選択・クリップボード）を 1 枚ずつ取り込む。返り: 足した画像の一覧
    function uploadFiles(fileList) {
        var files = Array.prototype.slice.call(fileList || []).filter(function (f) { return /^image\//.test(f.type || ''); });
        if (!files.length) return Promise.resolve([]);
        var saved = [], failed = 0;
        return files.reduce(function (chain, f) {
            return chain.then(function () {
                return readAsBase64(f).then(function (data) {
                    return tool('comp_write_images', { action: 'add', data: data, mime_type: f.type, filename: f.name || '' });
                }).then(function (r) {
                    if (r && r.ok) saved.push(r.image); else { failed += 1; console.info(LOG + ' image refused: ' + ((r && r.error) || '')); }
                }, function (e) { failed += 1; console.error(LOG + ' image upload failed', e); });
            });
        }, Promise.resolve()).then(function () {
            if (failed) say('画像を取り込めませんでした（' + failed + ' 枚）', 'warn');
            return loadImages().then(function () { return saved; });
        });
    }

    function deleteImage(entry) {
        return tool('comp_write_images', { action: 'delete', name: entry.filename }).then(function (r) {
            if (!r || !r.ok) say((r && r.error) || '画像を消せませんでした', 'warn');
            imageCache.delete(entry.filename);
            return loadImages();
        }, function (e) { say('画像を消せませんでした（' + e.message + '）', 'err'); });
    }

    // 画像を本文へ。直接編集中は欄のカーソル（か落とした位置）へ差し込んで確定、プレビュー中は文書の末尾へ insert の op
    function insertImage(entry, index) {
        var snippet = imageMarkdown(entry);
        if (st.readonly || st.viewing !== null) { say('読み取りだけの間は挿入できません', 'warn'); return Promise.resolve(null); }
        if (st.editing) {
            var ed = ui.editor;
            var at = (typeof index === 'number') ? index : (ed.selectionStart || 0);
            var before = ed.value.substring(0, at), after = ed.value.substring(at);
            var lead = (!before || /\n$/.test(before)) ? '' : '\n';
            var tail = (!after || /^\n/.test(after)) ? '\n' : '\n\n';
            var ins = lead + snippet + tail;   // 前後に改行を足して画像を行として独立させる
            ed.value = before + ins + after;
            ed.selectionStart = ed.selectionEnd = at + ins.length;
            markDirty();
            return commit();
        }
        return send([{ action: 'insert', text: snippet }]);
    }

    function paintImages() {
        if (!ui.imgList) return;
        ui.imgList.textContent = '';
        ui.imgCount.textContent = '画像（' + st.images.length + '）';
        ui.imgEmpty.hidden = st.images.length > 0;
        st.images.forEach(function (entry) {
            var item = mk('div', { class: 'ms-mat cw-img', draggable: 'true', 'data-name': entry.filename,
                title: 'クリックで挿入 / ドキュメントへドラッグで任意の位置に挿入' });
            var img = mk('img', { class: 'cw-thumb', alt: entry.filename });
            img.src = imageCache.get(entry.filename) || '';
            var sub = (entry.width && entry.height) ? entry.width + '×' + entry.height + ' / ' + formatSize(entry.size) : formatSize(entry.size);
            var main = mk('div', { class: 'cw-img-main' }, [
                mk('div', { class: 'cw-img-name', text: entry.filename, title: entry.filename }),
                mk('div', { class: 'cw-img-sub', text: sub }),
            ]);
            var ins = mk('button', { class: 'ms-btn sm', type: 'button', 'data-act': 'insert', text: '挿入', title: 'カーソル位置（プレビュー中は末尾）に挿入' });
            var del = mk('button', { class: 'ms-btn sm', type: 'button', 'data-act': 'delete', text: '✕', title: 'この画像を削除' });
            ins.addEventListener('click', function (e) { e.stopPropagation(); insertImage(entry); });
            del.addEventListener('click', function (e) { e.stopPropagation(); deleteImage(entry); });
            item.addEventListener('click', function () { insertImage(entry); });
            item.addEventListener('dragstart', function (e) {
                st.dragging = entry;
                item.classList.add('dragging');
                e.dataTransfer.effectAllowed = 'copy';
                e.dataTransfer.setData('text/plain', imageMarkdown(entry));
            });
            item.addEventListener('dragend', function () { st.dragging = null; item.classList.remove('dragging'); });
            item.appendChild(img);
            item.appendChild(main);
            item.appendChild(mk('div', { class: 'cw-img-acts' }, [ins, del]));
            ui.imgList.appendChild(item);
        });
    }

    // 左の資料の「画像」の節（殻の left の口）
    function mountImages(el) {
        ui.imgInput = mk('input', { type: 'file', accept: 'image/*', multiple: true, hidden: true });
        ui.imgCount = mk('span', { text: '画像（0）' });
        ui.imgAdd = mk('button', { class: 'ms-btn sm', type: 'button', 'data-act': 'add-image', text: '＋ 画像', title: '画像ファイルを選んで追加' });
        ui.imgDrop = mk('div', { class: 'drop-zone cw-img-drop', text: 'ここに画像をドロップ、または Ctrl+V で貼り付け' });
        ui.imgList = mk('div', { class: 'cw-img-list' });
        ui.imgEmpty = mk('div', { class: 'cw-img-empty', text: 'まだ画像がありません。' });
        el.appendChild(mk('div', { class: 'cw-images' }, [
            mk('div', { class: 'ms-sec-h' }, [ui.imgCount, mk('span', { text: 'クリックで挿入' })]),
            ui.imgDrop, ui.imgAdd, ui.imgList, ui.imgEmpty,
            mk('p', { class: 'cw-hint', text: 'サムネイルをクリックでカーソル位置に挿入、ドキュメントへドラッグで落とした位置に挿入します。' }),
            ui.imgInput,
        ]));
        ui.imgAdd.addEventListener('click', function () { ui.imgInput.click(); });
        ui.imgDrop.addEventListener('click', function () { ui.imgInput.click(); });
        ui.imgInput.addEventListener('change', function () {
            uploadFiles(ui.imgInput.files).then(function (saved) {
                ui.imgInput.value = '';
                if (saved.length) say('画像を ' + saved.length + ' 枚追加しました（一覧からクリック／ドラッグで挿入できます）', 'ok');
            });
        });
        ['dragenter', 'dragover'].forEach(function (ev) {
            ui.imgDrop.addEventListener(ev, function (e) { e.preventDefault(); e.stopPropagation(); ui.imgDrop.classList.add('over'); });
        });
        ['dragleave', 'drop'].forEach(function (ev) {
            ui.imgDrop.addEventListener(ev, function (e) { e.preventDefault(); e.stopPropagation(); ui.imgDrop.classList.remove('over'); });
        });
        ui.imgDrop.addEventListener('drop', function (e) {
            if (!e.dataTransfer || !e.dataTransfer.files.length) return;
            uploadFiles(e.dataTransfer.files).then(function (saved) {
                if (saved.length) say('画像を ' + saved.length + ' 枚追加しました（一覧からクリック／ドラッグで挿入できます）', 'ok');
            });
        });
        paintImages();
    }

    // ------------------------------------------------------------ 盤の面
    function buildFace(el) {
        if (ui.face === el) return;
        ui.face = el;
        el.classList.add('cw-face');
        ui.chip = mk('span', { class: 'ms-chip ok cw-sync', text: '同期済み' });
        ui.count = mk('span', { class: 'cw-count' });
        ui.toggle = mk('button', { class: 'ms-btn cw-toggle', type: 'button', 'data-act': 'toggle-edit', text: '✏️ 直接編集' });
        ui.bar = mk('div', { class: 'cw-bar' }, [
            mk('span', { class: 'cw-bar-title', text: '📄 ドキュメント' }), ui.chip, mk('span', { class: 'cw-grow' }), ui.count, ui.toggle,
        ]);
        ui.preview = mk('article', { class: 'cw-doc markdown-body' });
        ui.editor = mk('textarea', { class: 'cw-editor', spellcheck: 'false', placeholder: '# 新規ドキュメント...', hidden: true });
        el.appendChild(ui.bar);
        el.appendChild(ui.preview);
        el.appendChild(ui.editor);
        ui.toggle.addEventListener('click', toggleEdit);
        ui.editor.addEventListener('input', markDirty);
        ui.editor.addEventListener('blur', function () { if (st.dirty) commit(); });
        wireDocDrop(ui.preview);
        wireDocDrop(ui.editor);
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
        ui.chip.className = 'ms-chip cw-sync ' + cls;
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
        var bs = blocksOf(doc);
        if (!bs.length) {
            box.appendChild(mk('p', { class: 'cw-empty', text: 'まだ何も書かれていません。会話で AI と話すか、「✏️ 直接編集」で書き始めてください。' }));
            return;
        }
        bs.forEach(function (b) {
            var para = mk('div', { class: 'cw-para', 'data-key': KEY + b.id });
            var html = renderMd(b.text);
            if (html === null) para.textContent = b.text; else para.innerHTML = html;
            if (st.highlighted.indexOf(KEY + b.id) >= 0) para.classList.add('cw-hl');
            box.appendChild(para);
        });
    }

    function render(el, doc, changes, opts) {
        opts = opts || {};
        buildFace(el);
        st.doc = doc;
        st.revision = opts.revision;
        st.readonly = !!opts.readonly;
        // 殻は現在の版でも viewing:false を渡す（過去の版のときだけ true）。過去の版の番号は opts.revision
        st.viewing = opts.viewing === true ? opts.revision : null;
        st.meta = opts.doc || st.meta;
        var refs = referencedImages(textOf(doc));
        var draw = function () {
            paintPreview(doc);
            paintCount(doc);
            // 欄を出していて手が無ければ、欄も今の盤に合わせる（手の途中は殻が描き直しを溜めるのでここへ来ない）
            if (st.editing && !st.dirty) {
                var pos = ui.editor.selectionStart;
                ui.editor.value = textOf(doc);
                try { ui.editor.selectionStart = ui.editor.selectionEnd = Math.min(pos, ui.editor.value.length); } catch (e) { /* 見えていない */ }
            }
            paintChip();
        };
        draw();
        if (refs.some(function (n) { return !imageCache.has(n); })) {
            loadImageData(refs).then(function () { if (st.doc === doc) paintPreview(doc); });
        }
    }

    function highlight(keys) {
        st.highlighted = (keys || []).filter(function (k) { return String(k).indexOf(KEY) === 0; });
        if (!ui.preview) return;
        Array.prototype.forEach.call(ui.preview.querySelectorAll('.cw-para'), function (p) {
            p.classList.toggle('cw-hl', st.highlighted.indexOf(p.getAttribute('data-key')) >= 0);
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

    // 欄の本文を op にして送る。返りの版で殻が描き直す（送ったつもりの描画を残さない）
    function commit() {
        if (!st.dirty || st.committing) return Promise.resolve(null);
        var op = opFor(st.doc, ui.editor.value);
        if (!op) { st.dirty = false; CompScribe.busy(false); paintChip(); return Promise.resolve(null); }
        st.committing = true;
        paintChip();
        // 送る前に手の印を下ろす（殻が溜めた相手の変化は、返りの全体の読み直しで一緒に描く）
        st.dirty = false;
        return send([op]).then(function (r) {
            st.committing = false;
            if (!st.dirty) CompScribe.busy(false);   // 送っている間に打ち足した手があれば、手の印は立てたまま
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
            if (st.readonly || st.viewing !== null) return;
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

    // 文書の面へのドロップ = 落とした位置に挿入（一覧からのドラッグと OS からのファイルの両方）
    function caretIndexFromPoint(x, y) {
        try {
            if (document.caretRangeFromPoint) {
                var range = document.caretRangeFromPoint(x, y);
                if (range && typeof range.startOffset === 'number' && range.startOffset <= ui.editor.value.length) return range.startOffset;
            }
        } catch (e) { /* 未対応 → カーソル位置 */ }
        return typeof ui.editor.selectionStart === 'number' ? ui.editor.selectionStart : ui.editor.value.length;
    }

    function wireDocDrop(target) {
        ['dragenter', 'dragover'].forEach(function (ev) {
            target.addEventListener(ev, function (e) {
                e.preventDefault(); e.stopPropagation();
                if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
                target.classList.add('drop-target');
            });
        });
        ['dragleave', 'drop'].forEach(function (ev) {
            target.addEventListener(ev, function (e) { e.preventDefault(); e.stopPropagation(); target.classList.remove('drop-target'); });
        });
        target.addEventListener('drop', function (e) {
            var at = st.editing ? caretIndexFromPoint(e.clientX, e.clientY) : undefined;
            if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
                uploadFiles(e.dataTransfer.files).then(function (saved) {
                    return saved.reduce(function (c, entry) {
                        return c.then(function () {
                            var r = insertImage(entry, at);
                            if (typeof at === 'number') at = ui.editor.selectionStart;
                            return r;
                        });
                    }, Promise.resolve());
                });
                return;
            }
            if (st.dragging) insertImage(st.dragging, at);
        });
    }

    // ------------------------------------------------------------ メニュー（書き出し・設定を見る）
    var MD_FILE_TYPES = ['Markdown files (*.md)', 'All files (*.*)'];

    function runExport(path) {
        return tool('comp_write_export_dialog', { path: path || '' }).then(function (r) {
            if (r && r.ok) {
                var outPath = r.file_path || r.path || '';
                var sizePart = (typeof r.size === 'number') ? '（' + formatSize(r.size) + '）' : '';
                say('画像を埋め込んだ単一ファイルを書き出しました: ' + outPath + sizePart, 'ok');
            } else {
                say((r && (r.error || r.message)) || '書き出せませんでした。', 'warn');
            }
            return r;
        });
    }

    function exportDoc() {
        var cc = global.CompClient;
        var name = ((st.meta && st.meta.name) || 'document').replace(/\.md$/i, '') + '.md';
        var pick = (cc && cc.dialog)
            ? cc.dialog('save', { save_filename: name, file_types: MD_FILE_TYPES })
            : Promise.resolve({ status: 'no_dialog' });
        return pick.then(function (picked) {
            if (picked && picked.status === 'ok' && picked.path) {
                return runExport(picked.path);
            }
            if (picked && picked.status === 'cancel') return null;
            // 窓の外（ブラウザ等）ではパス入力プロンプトで任意パスまたは既定先（空文字 → exports/<文書名>.md）へ書き出す
            var input = global.prompt('書き出し先パスを入力してください（空のまま OK で exports/' + name + ' へ書き出します）', '');
            if (input === null) return null;
            return runExport(String(input).trim());
        }).catch(function (e) { console.error(LOG + ' export failed', e); say('書き出しに失敗しました（' + e.message + '）', 'err'); });
    }

    function homeText(home) {
        if (!home) return '（文書が開いていません）';
        if (home.kind === 'workspace') return 'ワークスペース: ' + (home.label || home.folder || home.path || '');
        if (home.kind === 'scratchpad') return 'スクラッチパッド（アプリの置き場）';
        return home.label || home.kind || '';
    }

    function showSettings() {
        closeSettings();
        return tool('comp_write_settings', {}).catch(function (e) {
            console.warn(LOG + ' could not read settings', e);
            return null;
        }).then(function (cfg) {
            var maxEdge = (cfg && typeof cfg.image_max_edge === 'number') ? cfg.image_max_edge : '';
            var imagesDir = (cfg && cfg.images_dir) ? cfg.images_dir : '（取得できませんでした）';
            var edgeInput = mk('input', {
                class: 'cw-input',
                type: 'number',
                min: '64',
                max: '8192',
                step: '1',
                'data-f': 'image_max_edge',
                value: maxEdge !== '' ? String(maxEdge) : '',
                placeholder: '例: 1600',
            });
            var saveBtn = mk('button', { class: 'ms-btn primary', type: 'button', text: '保存' });
            var closeBtn = mk('button', { class: 'ms-btn', type: 'button', text: '閉じる' });
            var box = mk('div', { class: 'cw-modal', role: 'dialog', 'aria-label': '設定を見る' }, [
                mk('h3', { text: '設定を見る' }),
                mk('div', { class: 'cw-field' }, [
                    mk('label', { text: '画像リサイズ長辺上限（image_max_edge / px）' }),
                    edgeInput,
                    mk('p', { class: 'cw-hint', text: '画像を取り込むときに長辺がこのピクセル数を超える場合、自動で縮小します。' }),
                ]),
                mk('div', { class: 'cw-field' }, [
                    mk('label', { text: '画像の保存先（images_dir）' }),
                    mk('div', { class: 'cw-ro', 'data-f': 'images_dir', text: imagesDir }),
                ]),
                mk('div', { class: 'cw-field' }, [
                    mk('label', { text: '文書の保存先（🗂 住み家）' }),
                    mk('div', { class: 'cw-ro', 'data-f': 'home', text: homeText(st.meta && st.meta.home) }),
                ]),
                mk('div', { class: 'cw-modal-acts' }, [closeBtn, saveBtn]),
            ]);
            ui.modal = mk('div', { class: 'cw-backdrop' }, [box]);
            saveBtn.addEventListener('click', function () {
                var val = parseInt(edgeInput.value, 10);
                if (!(val > 0)) { say('画像リサイズ長辺上限には正の整数を入力してください。', 'warn'); return; }
                saveBtn.disabled = true;
                tool('comp_write_settings', { image_max_edge: val }).then(function (r) {
                    saveBtn.disabled = false;
                    if (r && r.ok !== false) {
                        say('画像リサイズ長辺上限を ' + (r.image_max_edge || val) + ' px に更新しました。', 'ok');
                        closeSettings();
                    } else {
                        say((r && (r.error || r.message)) || '設定を保存できませんでした。', 'warn');
                    }
                }, function (e) {
                    saveBtn.disabled = false;
                    say('設定を保存できませんでした（' + e.message + '）', 'err');
                });
            });
            closeBtn.addEventListener('click', closeSettings);
            ui.modal.addEventListener('click', function (e) { if (e.target === ui.modal) closeSettings(); });
            (document.querySelector('.ms-shell') || document.body).appendChild(ui.modal);
            return true;
        });
    }

    function closeSettings() {
        if (ui.modal && ui.modal.parentNode) ui.modal.parentNode.removeChild(ui.modal);
        ui.modal = null;
    }

    // ------------------------------------------------------------ Ctrl+V の画像・余所へのドロップ
    function onPaste(e) {
        var cd = e.clipboardData;
        if (!cd) return;
        var files = [];
        if (cd.files && cd.files.length) {
            Array.prototype.forEach.call(cd.files, function (f) { files.push(f); });
        } else if (cd.items) {   // 一部の環境は files が空で items だけ埋まる
            Array.prototype.forEach.call(cd.items, function (it) { if (it.kind === 'file') { var f = it.getAsFile(); if (f) files.push(f); } });
        }
        var imgs = files.filter(function (f) { return /^image\//.test(f.type || ''); });
        if (!imgs.length) return;   // 文字だけ → 既定の貼り付け
        e.preventDefault();
        var intoEditor = st.editing && document.activeElement === ui.editor;
        uploadFiles(imgs).then(function (saved) {
            if (!saved.length) return null;
            if (intoEditor) {
                return saved.reduce(function (c, entry) { return c.then(function () { return insertImage(entry); }); }, Promise.resolve()).then(function () {
                    say('画像を ' + saved.length + ' 枚追加し、カーソル位置に挿入しました', 'ok');
                });
            }
            say('画像を ' + saved.length + ' 枚追加しました（一覧からクリック／ドラッグで挿入できます）', 'ok');
            return null;
        });
    }

    function guardStrayDrops() {
        ['dragover', 'drop'].forEach(function (ev) {
            document.addEventListener(ev, function (e) {
                var t = e.target;
                var inside = t && t.closest && t.closest('.cw-img-drop, .cw-doc, .cw-editor, .ms-drop');
                if (!inside) e.preventDefault();   // ブラウザがファイルを開いてしまうのを防ぐ
            });
        });
    }

    // ------------------------------------------------------------ 起動
    function start() {
        if (!global.CompScribe) {
            var p = mk('p', { class: 'cw-fatal', text: '殻（comp-scribe.js）が読み込まれていません。comp-write を起動して開いてください。' });
            document.body.appendChild(p);
            console.error(LOG + ' degraded: CompScribe is missing');
            return;
        }
        CompScribe.mount({
            layout: 'document',
            agentLabel: '文書の専門家',
            render: render,
            highlight: highlight,
            left: mountImages,
            chatCopy: true,
            menu: [
                { label: 'Markdown で書き出し…', sub: '画像を埋め込んだ単一ファイル', needsDoc: true, run: exportDoc },
                { label: '設定を見る', sub: '画像上限・保存先', run: showSettings },
            ],
        }).then(function () {
            loadImages();
        });
        document.addEventListener('paste', onPaste);
        guardStrayDrops();
    }

    global.compWritePage = {
        // 試験と調べ物のための口（頁の動きには使わない）
        state: function () {
            return { revision: st.revision, readonly: st.readonly, viewing: st.viewing, editing: st.editing, dirty: st.dirty,
                     committing: st.committing, highlighted: st.highlighted.slice(), images: st.images.map(function (e) { return e.filename; }),
                     lastOps: st.lastOps, text: textOf(st.doc) };
        },
        opFor: opFor,
        textOf: textOf,
        toggleEdit: toggleEdit,
        commit: commit,
        insertImage: function (name, index) {
            var e = st.images.filter(function (x) { return x.filename === name; })[0];
            return e ? insertImage(e, index) : Promise.resolve(null);
        },
        uploadFiles: uploadFiles,
        exportDoc: exportDoc,
        showSettings: showSettings,
    };

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})(window);
