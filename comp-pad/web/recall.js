/* ☰ の中の「思い出す」: 言葉が違っても意味の近い過去のメモを見つける。言葉が空なら、期間のメモを古い順に全部出す。 */
(function () {
    'use strict';

    var PAGE_SIZE = 50;
    var el = CompDom.el;
    var ui = {};
    var seq = 0;

    function say(message, kind) {
        ui.note.textContent = message;
        ui.note.className = 'set-note ' + (kind || '');
    }

    function item(e) {
        var near = (e.matches || [])[0];
        var names = e.attachments.map(function (a) { return a.filename; }).join('、');
        var text = el('p', { text: near ? near.snippet : (e.text || names).slice(0, 120) });
        var whole = el('p', { class: 'recall-whole', hidden: true, text: e.text });
        var out = el('article', { class: 'recall-item', title: 'クリックで全文を表示 / 折りたたみ' }, [
            el('p', { class: 'set-state', text: e.at.slice(0, 16).replace('T', ' ') + '　' + e.category + (near && near.filename ? '　📎 ' + near.filename : names ? '　📎 ' + names : '') }),
            text, whole,
        ]);
        out.addEventListener('click', function () {
            if (!e.text || String(getSelection())) return;
            whole.hidden = !whole.hidden;
            text.hidden = !whole.hidden;
        });
        return out;
    }

    function section(title, entries) {
        if (entries.length) ui.results.append.apply(ui.results, [el('h3', { text: title })].concat(entries.map(item)));
    }

    function start(message) {
        ui.results.replaceChildren();
        ui.more.hidden = true;
        ui.fetch.hidden = true;
        say(message);
        return ++seq;
    }

    function failed(mine) { return function (e) { if (mine === seq) say(e.message, 'error'); }; }

    function recall(q) {
        var mine = start('思い出しています…');
        Pad.tool('entries', { action: 'recall', q: q, start: ui.start.value, end: ui.end.value }).then(function (r) {
            if (mine !== seq) return;
            var seen = {};
            r.past.forEach(function (e) { seen[e.id] = true; });
            section('過去の月（意味の近い順）', r.past);
            section('過去の月（同じ言葉のある物）', r.past_by_words.filter(function (e) { return !seen[e.id]; }));
            section('今月（同じ言葉のある物）', r.recent);
            ui.fetch.hidden = !r.meaning_error;
            if (r.meaning_error) say('意味では探せていません。' + r.meaning_error, 'error');
            else if (r.not_ready_months.length) say('意味で探す準備がまだの月があります: ' + r.not_ready_months.map(function (m) { return m.month; }).join('、') + '。少し待ってもう一度探してください');
            else say(ui.results.childElementCount ? '' : '見つかりませんでした');
        }).catch(failed(mine));
    }

    function period(offset) {
        var mine = offset ? ++seq : start('読み込み中…');
        Pad.tool('entries', { start: ui.start.value, end: ui.end.value, oldest_first: true, limit: PAGE_SIZE, offset: offset }).then(function (r) {
            if (mine !== seq) return;
            var left = r.total - offset - r.entries.length;
            ui.results.append.apply(ui.results, r.entries.map(item));
            ui.more.hidden = !left;
            ui.more.textContent = 'さらに表示（残り ' + left + ' 件）';
            ui.more.onclick = function () { period(offset + r.entries.length); };
            say(r.total + ' 件');
        }).catch(failed(mine));
    }

    function run() {
        var q = ui.q.value.trim();
        if (q) recall(q);
        else if (ui.start.value || ui.end.value) period(0);
        else say('思い出したいことか、期間を入れてください', 'error');
    }

    function fetchModel() {
        ui.fetch.disabled = true;
        say('モデルを取得しています。数分かかることがあります…');
        Pad.tool('fetch_model').then(function (r) {
            ui.fetch.hidden = true;
            say(r.message, 'ok');
        }).catch(function (e) { say(e.message, 'error'); }).then(function () { ui.fetch.disabled = false; });
    }

    Pad.recall = {
        mount: function (host) {
            host.appendChild(document.getElementById('pad-recall').content);
            [].forEach.call(host.querySelectorAll('[data-ui]'), function (n) { ui[n.dataset.ui] = n; });
            host.querySelector('form').addEventListener('submit', function (e) { e.preventDefault(); run(); });
            ui.fetch.addEventListener('click', fetchModel);
        },
    };
})();
