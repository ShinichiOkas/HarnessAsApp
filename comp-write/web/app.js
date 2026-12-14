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
 * 盤の面（プレビュー ⇔ 直接編集）と書き出しは UI キットの CompMdEditor（comp-md-editor.js）。この頁は画像と設定を足す。
 */
(function (global) {
    'use strict';

    if (!global.CompScribe || !global.CompMdEditor) {
        document.body.textContent = 'UI キットが読み込まれていません。comp-write を起動して開いてください。';
        console.error('[comp-write] degraded: the UI kit is missing');
        return;
    }

    var LOG = '[comp-write]';
    var IMAGE_REF = /\/api\/images\/([^\s)"'>]+)/g;   // 本文の画像の参照（サーバーの IMAGE_URL_PATTERN と同じ形）
    var mk = global.CompDom.el;

    var imageCache = new Map();   // 画像の名前 → data URI
    var st = {
        images: [],
        dragging: null,     // 一覧からドラッグ中の画像
    };
    var ui = {};
    var editor = global.CompMdEditor.create({
        title: '📄 ドキュメント',
        placeholder: '# 新規ドキュメント...',
        empty: 'まだ何も書かれていません。会話で AI と話すか、「✏️ 直接編集」で書き始めてください。',
        defaultName: 'document',
        renderMarkdown: renderMd,
        onFace: function (parts) { wireDocDrop(parts.preview); wireDocDrop(parts.editor); },
        exportTool: 'comp_write_export_dialog',
        exported: function (r, path) {
            return '画像を埋め込んだ単一ファイルを書き出しました: ' + path + (typeof r.size === 'number' ? '（' + formatSize(r.size) + '）' : '');
        },
    });

    function tool(name, args) { return CompClient.callTool(name, args || {}); }

    function say(text, kind) {
        CompScribe.say(text, kind);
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
        if (editor.locked()) { say('読み取りだけの間は挿入できません', 'warn'); return Promise.resolve(null); }
        if (editor.state.editing) {
            var ed = editor.parts.editor;
            var at = (typeof index === 'number') ? index : (ed.selectionStart || 0);
            var before = ed.value.substring(0, at), after = ed.value.substring(at);
            var lead = (!before || /\n$/.test(before)) ? '' : '\n';
            var tail = (!after || /^\n/.test(after)) ? '\n' : '\n\n';
            var ins = lead + snippet + tail;   // 前後に改行を足して画像を行として独立させる
            ed.value = before + ins + after;
            ed.selectionStart = ed.selectionEnd = at + ins.length;
            editor.markDirty();
            return editor.commit();
        }
        return editor.send([{ action: 'insert', text: snippet }]);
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
    function render(el, doc, changes, opts) {
        editor.render(el, doc, changes, opts);
        var refs = referencedImages(editor.text());
        if (refs.some(function (n) { return !imageCache.has(n); })) {
            loadImageData(refs).then(function () { if (editor.state.doc === doc) editor.repaint(); });
        }
    }

    // 文書の面へのドロップ = 落とした位置に挿入（一覧からのドラッグと OS からのファイルの両方）
    function caretIndexFromPoint(x, y) {
        var ed = editor.parts.editor;
        try {
            if (document.caretRangeFromPoint) {
                var range = document.caretRangeFromPoint(x, y);
                if (range && typeof range.startOffset === 'number' && range.startOffset <= ed.value.length) return range.startOffset;
            }
        } catch (e) { /* 未対応 → カーソル位置 */ }
        return typeof ed.selectionStart === 'number' ? ed.selectionStart : ed.value.length;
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
            var at = editor.state.editing ? caretIndexFromPoint(e.clientX, e.clientY) : undefined;
            if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
                uploadFiles(e.dataTransfer.files).then(function (saved) {
                    return saved.reduce(function (c, entry) {
                        return c.then(function () {
                            var r = insertImage(entry, at);
                            if (typeof at === 'number') at = editor.parts.editor.selectionStart;
                            return r;
                        });
                    }, Promise.resolve());
                });
                return;
            }
            if (st.dragging) insertImage(st.dragging, at);
        });
    }

    // ------------------------------------------------------------ メニュー（設定を見る）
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
                    mk('div', { class: 'cw-ro', 'data-f': 'home', text: homeText(editor.state.meta && editor.state.meta.home) }),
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
        var intoEditor = editor.state.editing && document.activeElement === editor.parts.editor;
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
                var inside = t && t.closest && t.closest('.cw-img-drop, .mde-doc, .mde-editor, .ms-drop');
                if (!inside) e.preventDefault();   // ブラウザがファイルを開いてしまうのを防ぐ
            });
        });
    }

    // ------------------------------------------------------------ 起動
    function start() {
        CompScribe.mount({
            layout: 'document',
            agentLabel: '文書の専門家',
            render: render,
            highlight: editor.highlight,
            left: mountImages,
            chatCopy: true,
            menu: [
                { label: 'Markdown で書き出し…', sub: '画像を埋め込んだ単一ファイル', needsDoc: true, run: editor.exportDoc },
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
            return Object.assign(editor.snapshot(), { images: st.images.map(function (e) { return e.filename; }) });
        },
        opFor: CompMdEditor.opFor,
        textOf: CompMdEditor.textOf,
        toggleEdit: editor.toggleEdit,
        commit: editor.commit,
        insertImage: function (name, index) {
            var e = st.images.filter(function (x) { return x.filename === name; })[0];
            return e ? insertImage(e, index) : Promise.resolve(null);
        },
        uploadFiles: uploadFiles,
        exportDoc: editor.exportDoc,
        showSettings: showSettings,
    };

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})(window);
