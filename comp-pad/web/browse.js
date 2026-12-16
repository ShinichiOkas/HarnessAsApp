/* 「🔍 探す」タブ: 検索・絞り込み・一覧。読むだけで、メモは書き換えない。
 * 検索語の <mark> は描いたあとの DOM の文字に付ける（innerHTML に検索語を混ぜない）。 */
(function () {
    'use strict';

    var PAGE_SIZE = 50;
    var DEBOUNCE_MS = 300;
    var WHERE_LABELS = { ocr: '画像の文字', file_text: '添付の中身' };
    var KIND_ICONS = { image: '🖼', file: '📄', text: '📝' };
    var FILTERS = ['q', 'category', 'month', 'kind'];

    var el = CompDom.el;
    var ui = {};
    var state = { q: '', category: '', month: '', kind: '', offset: 0, total: 0 };
    var timer = null;
    var seq = 0;
    var stale = false;       // 人が読み進めている間に盤が変わった
    var watcher = null;      // 見える所に来た縮小画像だけを取りに行く
    var expanded = {};

    function setStatus(message, isError) {
        ui.status.textContent = message;
        ui.status.classList.toggle('error', !!isError);
    }

    function categoryLabel(name) { return name === 'inbox' ? 'inbox（未分類）' : name; }

    function fillSelect(select, allLabel, options, selected) {
        select.replaceChildren.apply(select, [['', allLabel]].concat(options).map(function (o) {
            return el('option', { value: o[0], text: o[1] });
        }));
        select.value = options.some(function (o) { return o[0] === selected; }) ? selected : '';
    }

    function run(opts) {
        var mine = ++seq;
        var offset = opts.reset ? 0 : state.offset;
        var args = { limit: PAGE_SIZE, offset: offset };
        FILTERS.forEach(function (k) { if (state[k]) args[k] = state[k]; });
        if (opts.reset) stale = false;
        setStatus('読み込み中…');
        ui.more.disabled = true;
        Pad.tool('entries', args).then(function (r) {
            if (mine !== seq) return;   // 後から打った検索がある
            if (opts.facets) {
                fillSelect(ui.category, 'すべてのカテゴリ', r.categories.map(function (c) { return [c.name, categoryLabel(c.name) + '（' + c.count + '）']; }), state.category);
                fillSelect(ui.month, 'すべての月', r.months.map(function (m) { return [m.month, m.month + '（' + m.count + '）']; }), state.month);
            }
            if (opts.reset) {
                watcher.disconnect();
                ui.results.replaceChildren();
                ui.body.scrollTop = 0;
            }
            r.entries.forEach(function (e) { ui.results.appendChild(card(e, r.terms)); });
            state.offset = offset + r.entries.length;
            state.total = r.total;
            footer();
        }).catch(function (err) {
            if (mine !== seq) return;
            if (opts.reset) {   // 古い一覧を、合っていない絞り込みの下に残さない
                ui.results.replaceChildren();
                state.offset = state.total = 0;
                ui.count.textContent = '— 件';
                ui.more.hidden = true;
            }
            setStatus('読み込めませんでした: ' + err.message, true);
        }).then(function () { if (mine === seq) ui.more.disabled = false; });
    }

    function footer() {
        ui.count.textContent = state.total + ' 件';
        var filtered = FILTERS.some(function (k) { return state[k]; });
        setStatus(state.total ? '' : filtered ? '該当するメモはありません' : 'まだメモがありません');
        ui.more.hidden = state.offset >= state.total;
        ui.more.textContent = 'さらに表示（残り ' + (state.total - state.offset) + ' 件）';
    }

    function filter(key, value) {
        state[key] = value;
        if (key === 'category') ui.category.value = value;
        if (key === 'month') ui.month.value = value;
        if (key === 'kind') ui.kinds.forEach(function (b) { b.classList.toggle('active', b.dataset.kind === value); });
        run({ reset: true });
    }

    function searchNow() {
        clearTimeout(timer);
        timer = null;
        filter('q', ui.q.value.trim());
    }

    function reading() { return ui.body.scrollTop > 8 || state.offset > PAGE_SIZE; }

    // 盤が変わった。人が先頭を見ているときだけ取り直す（読み進めた位置を飛ばさない）
    function changed() {
        if (timer) return;   // 検索語を打っている途中。打ち終わりに読み直される
        if (!reading()) { run({ reset: true, facets: true }); return; }
        stale = true;
        setStatus('新しい記録があります（一覧の先頭へ戻ると更新されます）');
    }

    function card(entry, terms) {
        var cat = el('button', { type: 'button', class: 'entry-cat' + (entry.category === 'inbox' ? ' inbox' : ''), title: 'このカテゴリで絞る' }, [categoryLabel(entry.category)]);
        cat.addEventListener('click', function () { filter('category', entry.category); });
        var out = el('article', { class: 'entry', 'data-id': entry.id }, [
            el('div', { class: 'entry-head' }, [
                el('span', { class: 'entry-date', text: entry.at.slice(0, 16).replace('T', ' ') }),
                cat,
                el('span', { class: 'entry-kinds', text: entry.kinds.map(function (k) { return KIND_ICONS[k]; }).join(' ') }),
            ]),
        ]);
        if (entry.text) out.appendChild(body(entry, terms));
        if (entry.attachments.length) out.appendChild(el('div', { class: 'entry-atts' }, entry.attachments.map(function (a) {
            return attachment(a, terms, (entry.matches || []).filter(function (m) { return m.path === a.path && WHERE_LABELS[m.where]; }));
        })));
        return out;
    }

    function open(path) {
        Pad.tool('open', { path: path }).catch(function (err) { setStatus('開けませんでした: ' + err.message, true); });
    }

    function link(label, path) {
        var a = el('a', { href: '#', text: label });
        a.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); open(path); });
        return a;
    }

    // 読み取った文字に当たったら、要約の代わりに当たった所を出す。本文と名前に当たった物は、その場の強調で分かる
    function attachment(att, terms, hits) {
        var thumb = el('div', { class: 'att-thumb' }, [el('span', { class: 'file-icon', text: att.is_image ? '🖼' : '📄' })]);
        var name = el('div', { class: 'att-name', title: att.filename, text: att.filename });
        var found = hits.map(function (m) {
            return el('div', { class: 'att-hit' }, [el('span', { class: 'hit-where', text: WHERE_LABELS[m.where] }), el('span', { text: m.snippet })]);
        });
        if (!found.length && att.summary) found = [el('div', { class: 'att-summary', text: att.summary })];
        mark(name, terms);
        found.forEach(function (f) { mark(f.lastElementChild || f, terms); });
        var out = el('div', { class: 'res-att' + (att.exists ? ' clickable' : '') }, [
            thumb,
            el('div', { class: 'att-meta' }, [name].concat(found, [
                el('div', { class: 'att-links' }, [
                    att.exists ? link('原本を開く', att.path) : el('span', { class: 'missing', text: '原本が見つかりません' }),
                    att.converted_file ? link('テキストを開く', att.path + '.md') : null,
                ]),
            ])),
        ]);
        if (att.exists) {
            out.title = 'クリックで原本を開く: ' + att.filename;
            out.addEventListener('click', function () { open(att.path); });
            if (att.is_image) {
                thumb.load = function () { Pad.thumb(thumb, att); };
                watcher.observe(thumb);
            }
        }
        return out;
    }

    function body(entry, terms) {
        var text = el('div', { class: 'entry-text md' + (expanded[entry.id] ? ' expanded' : ''), title: 'クリックで全文を表示 / 折りたたみ' });
        text.innerHTML = CompMd.render(entry.text);   // 無害化は CompMd の中
        mark(text, terms);
        text.addEventListener('click', function (e) {
            if (e.target.closest('a')) { e.preventDefault(); return; }   // メモの中のリンクで頁を移らない
            expanded[entry.id] = text.classList.toggle('expanded');
        });
        return text;
    }

    // 数式（.katex）の中は、囲むと崩れるので触らない
    function mark(root, terms) {
        if (!terms.length) return;
        var pattern = new RegExp('(' + terms.slice().sort(function (a, b) { return b.length - a.length; })
            .map(function (t) { return t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }).join('|') + ')', 'gi');
        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        var nodes = [];
        while (walker.nextNode()) if (!walker.currentNode.parentElement.closest('.katex')) nodes.push(walker.currentNode);
        nodes.forEach(function (n) {
            var parts = n.nodeValue.split(pattern);
            if (parts.length > 1) n.replaceWith.apply(n, parts.map(function (p, i) { return i % 2 ? el('mark', { text: p }) : p; }));
        });
    }

    Pad.browse = {
        start: function () {
            ['q', 'category', 'month', 'body', 'results', 'count', 'status', 'more'].forEach(function (k) { ui[k] = document.getElementById('browse-' + k); });
            watcher = new IntersectionObserver(function (seen) {
                seen.forEach(function (s) {
                    if (!s.isIntersecting) return;
                    watcher.unobserve(s.target);
                    s.target.load();
                });
            }, { root: ui.body, rootMargin: '200px' });
            ui.kinds = [].slice.call(document.querySelectorAll('.kind-btn'));
            ui.q.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(searchNow, DEBOUNCE_MS); });
            ui.q.addEventListener('keydown', function (e) {
                if (e.key !== 'Enter' || e.isComposing) return;   // 変換を確定する Enter では探さない
                e.preventDefault();
                searchNow();
            });
            ui.category.addEventListener('change', function () { filter('category', ui.category.value); });
            ui.month.addEventListener('change', function () { filter('month', ui.month.value); });
            ui.kinds.forEach(function (b) { b.addEventListener('click', function () { filter('kind', b.dataset.kind); }); });
            ui.more.addEventListener('click', function () { run({ reset: false }); });
            ui.body.addEventListener('scroll', function () { if (stale && ui.body.scrollTop <= 8) run({ reset: true, facets: true }); });
        },
        shown: function () { run({ reset: true, facets: true }); ui.q.focus(); },
        changed: changed,
    };
})();
