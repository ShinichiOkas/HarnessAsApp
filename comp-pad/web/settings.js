/* ☰ の中の「⚙ 設定」: スクリーンショットの見張りと、画像の文字の読み取り方法。
 * 窓が開いたことを伝えるのもここ（見張りは、人が窓を開いた時に始まる）。 */
(function () {
    'use strict';

    var form, ui = {};

    function say(message, kind) {
        ui.note.textContent = message;
        ui.note.className = 'set-note ' + (kind || '');
    }

    function watchState(s) {
        if (!s.watch) return '止めています。';
        var there = s.folders.filter(function (f) { return f.exists; }).map(function (f) { return f.path; });
        if (there.length) return (s.watching ? '見張っています: ' : 'まだ見張っていません: ') + there.join('、');
        return s.folders.length ? '見張るフォルダーがまだありません: ' + s.folders.map(function (f) { return f.path; }).join('、')
            : '保存先が分かりません。フォルダーを指定してください。';
    }

    function show(s) {
        ui.watch.checked = s.watch;
        ui.dirs.value = s.watch_dir.join('\n');
        ui.engine.value = s.ocr_engine;
        ui.ndl.value = s.ndlocr_dir;
        ui.state.textContent = watchState(s);
        ui.ndlState.textContent = s.ndlocr_ready ? '使えます。' : s.ndlocr_dir ? 'この場所に NDLOCR-Lite がありません。Windows の OCR で読みます。'
            : '置き場所を決めるまでは、Windows の OCR で読みます。';
        engineChanged();
    }

    function engineChanged() { ui.ndlRow.hidden = ui.engine.value !== 'ndl'; }

    function save() {
        say('保存しています…');
        Pad.tool('settings', { values: {
            watch: ui.watch.checked,
            watch_dir: ui.dirs.value.split('\n').map(function (x) { return x.trim(); }).filter(Boolean),
            ocr_engine: ui.engine.value,
            ndlocr_dir: ui.ndl.value.trim(),
        } }).then(function (s) { show(s); say('保存しました', 'ok'); })
            .catch(function (e) { say('保存できませんでした: ' + e.message, 'error'); });
    }

    function pick(put) {
        CompClient.dialog('folder').then(function (r) {
            if (r.status === 'ok') put(r.path);
            else if (r.status !== 'cancelled') say('ここではフォルダーを選べません。場所を書き込んでください', 'error');
        });
    }

    Pad.settings = {
        mount: function (host) {
            host.appendChild(document.getElementById('pad-settings').content);
            form = host.querySelector('.pad-settings');
            [].forEach.call(form.querySelectorAll('[data-ui]'), function (n) { ui[n.dataset.ui] = n; });
            form.addEventListener('submit', function (e) { e.preventDefault(); save(); });
            form.addEventListener('input', function () { say(''); });
            ui.engine.addEventListener('change', engineChanged);
            ui.pickDir.addEventListener('click', function () {
                pick(function (path) { ui.dirs.value = (ui.dirs.value.trim() + '\n' + path).trim(); });
            });
            ui.pickNdl.addEventListener('click', function () { pick(function (path) { ui.ndl.value = path; }); });
        },
        opened: function () {
            return Pad.tool('opened').then(show).catch(function (e) {
                say('設定を読めませんでした: ' + e.message, 'error');
                CompScribe.say('スクリーンショットの見張りを始められませんでした: ' + e.message, 'err');
            });
        },
    };
})();
