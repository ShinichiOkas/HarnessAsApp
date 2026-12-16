/* ☰ の中の「出し入れ」: 以前のメモの取り込みと、月とカテゴリごとの Markdown への書き出し。
 * 取り込みは、件数を見てからでないと始められない。 */
(function () {
    'use strict';

    var el = CompDom.el;
    var ui = {};

    // 知らせは、押したボタンのすぐ下に出す
    function sayIn(note) {
        return function (message, kind) {
            ui[note].textContent = message;
            ui[note].className = 'set-note ' + (kind || '');
        };
    }
    var say = sayIn('note');
    var sayWrote = sayIn('wrote');

    function some(title, lines, count) {
        if (!count) return null;
        return el('details', {}, [el('summary', { text: title + ' ' + count + ' 件' + (count > lines.length ? '（先頭の ' + lines.length + ' 件）' : '') })]
            .concat(lines.map(function (x) { return el('p', { class: 'set-state', text: x }); })));
    }

    function report(r) {
        var n = r.notes, a = r.attachments;
        var lines = [
            (r.dry_run ? '取り込むと増えるメモ: ' : '取り込んだメモ: ') + n.added + ' 件'
                + (n.already ? '（もう箱にある ' + n.already + ' 件は入れません）' : ''),
            '期間: ' + (n.found ? n.first + ' 〜 ' + n.last : '—'),
            'カテゴリ: ' + r.categories.map(function (c) { return c.name + ' ' + c.count; }).join('・'),
            '添付: ' + a.found + ' 件' + (a.already ? '（うち ' + a.already + ' 件はもうあります）' : ''),
        ];
        ui.report.replaceChildren.apply(ui.report, lines.map(function (t) { return el('p', { text: t }); }).concat([
            some('読めなかった所', r.unreadable.map(function (p) { return p.file + (p.line ? ' の ' + p.line + ' 行目' : '') + ': ' + p.head; }), r.unreadable_count),
            some('原本が見つからない添付', a.missing, a.missing_count),
            some('同じ名前の違うファイルがあり、番号を付ける添付', a.renamed, a.renamed_count),
            some('入らなかったメモ', r.failed.map(function (f) { return f.at + ' ' + f.head + ': ' + f.reason; }), r.failed.length),
        ].filter(Boolean)));
    }

    function busy(on) { [ui.count, ui.take, ui.write].forEach(function (b) { b.disabled = on; }); }

    // 押してから終わるまで、ほかのボタンは押せない
    function run(tell, args, waiting, done) {
        busy(true);
        tell(waiting);
        Pad.tool('entries', args).then(done).catch(function (e) { tell(e.message, 'error'); }).then(function () { busy(false); });
    }

    function forget() {   // 場所を変えたら、数え直すまで取り込めない
        ui.take.hidden = true;
        ui.report.replaceChildren();
        say('');
    }

    function count() {
        forget();
        var path = ui.from.value.trim();
        if (!path) { say('以前のメモのフォルダーを選んでください', 'error'); return; }
        run(say, { action: 'import', path: path, dry_run: true }, '数えています…', function (r) {
            if (ui.from.value.trim() !== path) return;
            report(r);
            say(r.notes.added || r.attachments.copied ? 'まだ何も取り込んでいません。よければ「取り込む」を押してください' : '新しく取り込む物はありません', 'ok');
            ui.take.hidden = !(r.notes.added || r.attachments.copied);
        });
    }

    function take() {
        run(say, { action: 'import', path: ui.from.value.trim(), dry_run: false }, '取り込んでいます…', function (r) {
            report(r);
            ui.take.hidden = true;
            say(r.message, 'ok');
        });
    }

    function write() {
        run(sayWrote, { action: 'export', path: ui.to.value.trim() }, '書き出しています…', function (r) {
            sayWrote(r.count + ' 件を書き出しました: ' + r.folder + (r.missing.length ? '（原本の無い添付 ' + r.missing.length + ' 件は、メモの中の名前だけです）' : ''), 'ok');
        });
    }

    Pad.transfer = {
        mount: function (host) {
            host.appendChild(document.getElementById('pad-transfer').content);
            [].forEach.call(host.querySelectorAll('[data-ui]'), function (n) { ui[n.dataset.ui] = n; });
            ui.from.addEventListener('input', forget);
            ui.pickFrom.addEventListener('click', function () { Pad.pickFolder(function (path) { ui.from.value = path; forget(); }, say); });
            ui.pickTo.addEventListener('click', function () { Pad.pickFolder(function (path) { ui.to.value = path; }, sayWrote); });
            ui.count.addEventListener('click', count);
            ui.take.addEventListener('click', take);
            ui.write.addEventListener('click', write);
        },
    };
})();
