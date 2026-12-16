/* 「✏ 入力」タブ: メモを書いて送る。 */
(function () {
    'use strict';

    var textarea, statusEl, submitBtn, dropZone;

    function showText(message, kind) {
        statusEl.textContent = message;
        statusEl.className = 'status ' + kind;
    }

    function submitNote() {
        if (submitBtn.disabled) return;
        var typed = textarea.value.trim();
        if (!typed) { showText('テキストか添付を入力してください', 'error'); return; }
        submitBtn.disabled = true;
        showText('送信中…', 'info');
        Pad.tool('add', { text: typed }).then(function (r) {
            showText('OK → ' + r.path, 'ok');
            textarea.value = '';
            textarea.focus();
        }).catch(function (err) {
            showText('エラー: ' + err.message, 'error');   // 本文は消さない（書き直さずに再送できる）
        }).then(function () { submitBtn.disabled = false; });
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

    function notYet() { showText('添付の取り込みは未実装です', 'error'); }

    function setupFiles() {
        ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(function (name) {
            dropZone.addEventListener(name, function (e) {
                e.preventDefault();
                e.stopPropagation();
                dropZone.classList.toggle('dragging', name === 'dragenter' || name === 'dragover');
                if (name === 'drop' && e.dataTransfer.files.length) notYet();
            });
        });
        document.addEventListener('paste', function (e) {
            if (!e.clipboardData || !e.clipboardData.files.length || e.target.closest('.ms-right')) return;
            e.preventDefault();
            Pad.show('input');
            notYet();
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
        },
        shown: function () { textarea.focus(); },
    };
})();
