/* 「✏ 入力」タブ: メモを書き、添付と一緒に送る。 */
(function () {
    'use strict';

    var POLL_MS = 1000;
    var FILES_PER_CALL = 20;
    var BYTES_MAX = 8 * 1024 * 1024;

    var el = CompDom.el;
    var textarea, statusEl, submitBtn, dropZone, list, badge;
    var drawn = null;
    var epoch = 0;
    var polling = false;
    var pollFailed = false;

    function showText(message, kind) {
        pollFailed = false;
        statusEl.textContent = message;
        statusEl.className = 'status ' + kind;
    }

    function submitNote() {
        if (submitBtn.disabled) return;
        submitBtn.disabled = true;
        showText('送信中…', 'info');
        Pad.tool('add', { text: textarea.value.trim() }).then(function (r) {
            showSaved(r.path);
            textarea.value = '';
            textarea.focus();
        }).catch(function (err) {
            showText(err.code === 'empty' ? err.message : 'エラー: ' + err.message, 'error');   // 本文は消さない（書き直さずに再送できる）
        }).then(function () {
            submitBtn.disabled = false;
            return changed();
        });
    }

    function showSaved(path) {
        var link = el('a', { href: '#', class: 'path-link', title: 'クリックで OS の関連付けで開く', text: path });
        link.addEventListener('click', function (e) { e.preventDefault(); openFile(''); });
        showText('OK → ', 'ok');
        statusEl.appendChild(link);
    }

    // 「2026年9月11日：15時29分」。月・日・時はゼロ埋めしない
    function formatDateTime(d) {
        return d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日：' + d.getHours() + '時'
            + String(d.getMinutes()).padStart(2, '0') + '分';
    }

    function insertAtCursor(text) {
        textarea.focus();
        // execCommand なら Ctrl+Z で取り消せる
        if (!document.execCommand('insertText', false, text)) {
            textarea.setRangeText(text, textarea.selectionStart, textarea.selectionEnd, 'end');
        }
    }

    function setupResizer(handle, left, right) {
        var from = null;
        handle.addEventListener('mousedown', function (e) {
            from = { x: e.clientX, left: left.getBoundingClientRect().width, right: right.getBoundingClientRect().width };
            handle.classList.add('dragging');
            e.preventDefault();
        });
        document.addEventListener('mousemove', function (e) {
            if (!from) return;
            var nextLeft = from.left + e.clientX - from.x;
            var nextRight = from.right - (e.clientX - from.x);
            if (nextLeft < 160 || nextRight < 220) return;   // 潰れすぎを防ぐ
            left.style.flex = '0 0 ' + nextLeft + 'px';
            right.style.flex = '1 1 ' + nextRight + 'px';
        });
        document.addEventListener('mouseup', function () {
            from = null;
            handle.classList.remove('dragging');
        });
    }

    // ------------------------------------------------------------ 取り込み待ちの添付
    function openFile(path) {
        return Pad.tool('open', { path: path }).catch(function (err) { showText('開けませんでした: ' + err.message, 'error'); });
    }

    function row(att) {
        var thumb = el('div', { class: 'att-thumb' }, [el('span', { class: 'file-icon', text: '📄' })]);
        if (att.is_image) Pad.thumb(thumb, att);
        var remove = el('button', { type: 'button', class: 'att-remove', title: 'この添付を送信対象から外す' }, ['×']);
        remove.addEventListener('click', function (e) {
            e.stopPropagation();   // 行を押した時（開く）と分ける
            detach(att);
        });
        var out = el('div', { class: 'att-item clickable', title: 'クリックで開く: ' + att.filename }, [
            thumb,
            el('div', { class: 'att-meta' }, [
                el('div', { class: 'att-name', text: att.filename }),
                att.converting ? el('div', { class: 'att-summary converting', text: '変換中…' })
                    : att.summary ? el('div', { class: 'att-summary', title: att.summary, text: att.summary })
                    : el('div', { class: 'att-summary empty', text: '（OCR概要なし）' }),
            ]),
            remove,
        ]);
        out.addEventListener('click', function () { openFile(att.path); });
        return out;
    }

    function draw(items) {
        badge.textContent = String(items.length);   // 「探す」を見ている間に届いた添付にも気づけるように
        badge.hidden = !items.length;
        document.getElementById('attach-count').textContent = items.length + ' 件';
        document.getElementById('attach-empty').hidden = !!items.length;
        var now = JSON.stringify(items);
        if (now === drawn) return;
        drawn = now;
        list.replaceChildren.apply(list, items.map(row));
    }

    // 外した・送った後に、その前に始めた読み出しが返っても、古い一覧で復活させない（epoch）
    function poll() {
        if (polling) return Promise.resolve();
        polling = true;
        var started = epoch;
        return Pad.tool('attachments', { action: 'pending' }).then(function (r) {
            if (pollFailed) { pollFailed = false; showText('', 'info'); }
            if (started === epoch) draw(r.items);
        }, function (err) {
            if (pollFailed || statusEl.classList.contains('error')) return;   // 同じ知らせを重ねず、別の誤りを消さない
            showText('取り込み待ちを読めません: ' + err.message, 'error');
            pollFailed = true;
        }).then(function () { polling = false; });
    }

    function changed() {
        epoch += 1;
        return poll();
    }

    function detach(att) {
        epoch += 1;
        Pad.tool('detach', { path: att.path }).catch(function (err) {
            if (err.code !== 'not_found') showText('外せませんでした: ' + err.message, 'error');   // 無いのは、時間切れか送信済み
        }).then(changed);
    }

    // ------------------------------------------------------------ ドロップと貼り付け
    // クリップボードの画像はどれも image.png のような名前なので、時刻と番号を挟む
    function pasteName(file, index) {
        var dot = file.name.lastIndexOf('.');
        var stem = dot > 0 ? file.name.slice(0, dot) : file.name || 'pasted';
        var ext = dot > 0 ? file.name.slice(dot + 1) : ((file.type.split('/')[1] || '').split('+')[0] || 'bin').toLowerCase();
        return stem + '-' + new Date().toISOString().replace(/[:.]/g, '-') + '-' + index + '.' + ext;
    }

    // files が空で items だけが埋まる環境がある
    function pasted(clip) {
        if (!clip) return [];
        if (clip.files.length) return [].slice.call(clip.files);
        return [].slice.call(clip.items).filter(function (i) { return i.kind === 'file'; })
            .map(function (i) { return i.getAsFile(); }).filter(Boolean);
    }

    function read(file, name) {
        return new Promise(function (resolve, reject) {
            var reader = new FileReader();
            reader.onload = function () { resolve({ name: name, data_base64: String(reader.result) }); };
            reader.onerror = function () { reject(reader.error); };
            reader.readAsDataURL(file);
        });
    }

    async function upload(files, nameOf) {
        var problems = [];
        var ready = [];
        files.forEach(function (f, i) {
            var name = nameOf ? nameOf(f, i) : f.name;
            if (f.size > BYTES_MAX) problems.push(name + '（8MiB を超えています）'); else ready.push([f, name]);
        });
        if (!ready.length) { showText('取り込めません: ' + problems.join('、'), 'error'); return; }
        showText(ready.length + ' 件をアップロード中…', 'info');
        var count = 0;
        try {
            for (var i = 0; i < ready.length; i += FILES_PER_CALL) {
                var part = await Promise.all(ready.slice(i, i + FILES_PER_CALL).map(function (x) { return read(x[0], x[1]); }));
                var r = await Pad.tool('attach', { files: part });
                count += r.count;
                r.rejected.forEach(function (x) { problems.push(x.name + '（' + x.message + '）'); });
            }
            if (problems.length) showText(count + ' 件を取り込みキューに追加。取り込めなかった: ' + problems.join('、'), 'error');
            else showText(count + ' 件を取り込みキューに追加（バックグラウンドで分類中）', 'ok');
        } catch (err) {
            showText('エラー: ' + ((err && err.message) || err), 'error');
        }
        changed();
    }

    function setupFiles() {
        ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(function (name) {
            dropZone.addEventListener(name, function (e) {
                e.preventDefault();
                e.stopPropagation();
                dropZone.classList.toggle('dragging', name === 'dragenter' || name === 'dragover');
                if (name === 'drop' && e.dataTransfer.files.length) upload([].slice.call(e.dataTransfer.files));
            });
        });
        document.addEventListener('paste', function (e) {
            var files = pasted(e.clipboardData);
            if (!files.length || e.target.closest('.ms-right')) return;   // 文字だけなら普通の貼り付け
            e.preventDefault();
            Pad.show('input');   // 添付は入力タブにしか見えない
            upload(files, pasteName);
        });
        // 受け取る所の外へ落としたファイルを、窓が開いてしまわないように
        ['dragover', 'drop'].forEach(function (name) {
            document.addEventListener(name, function (e) { e.preventDefault(); });
        });
    }

    Pad.input = {
        start: function () {
            textarea = document.getElementById('note-text');
            statusEl = document.getElementById('status');
            submitBtn = document.getElementById('submit-btn');
            dropZone = document.getElementById('drop-zone');
            list = document.getElementById('attachments');
            badge = document.getElementById('tab-input-badge');
            document.getElementById('note-form').addEventListener('submit', function (e) { e.preventDefault(); submitNote(); });
            textarea.addEventListener('keydown', function (e) {
                if (e.key !== 'Enter' || !(e.ctrlKey || e.metaKey) || e.isComposing) return;
                e.preventDefault();
                submitNote();
            });
            var stamp = document.getElementById('insert-datetime-btn');
            stamp.addEventListener('mousedown', function (e) { e.preventDefault(); });   // 入力欄のカーソル位置を失わない
            stamp.addEventListener('click', function () { insertAtCursor(formatDateTime(new Date()) + '　'); });
            setupResizer(document.getElementById('resizer-attach'), document.getElementById('attach-panel'), document.getElementById('compose-panel'));
            setupFiles();
            setInterval(poll, POLL_MS);
        },
        shown: function () { textarea.focus(); poll(); },
    };
})();
