/* comp-pad の頁: 盤の面を「入力」と「探す」の 2 つのタブで使う。
 * 盤が変わるたびに render が呼ばれるが、入力欄と検索欄は最初に 1 度だけ作る。
 * AI が仕分けた瞬間に、書きかけの本文や検索語が消えないようにするため。 */
(function (global) {
    'use strict';

    var el = CompDom.el;
    function button(attrs, label, run) {
        var b = el('button', Object.assign({ type: 'button' }, attrs), [].concat(label));
        b.addEventListener('click', run);
        return b;
    }
    var INBOX = 'inbox';
    var DEBOUNCE_MS = 300;
    var PAGE = 50;
    var KINDS = [['', 'すべて'], ['image', '🖼 画像'], ['file', '📄 ファイル'], ['text', '📝 テキスト']];
    var KIND_ICONS = { image: '🖼', file: '📄', text: '📝' };
    var NOT_YET = [
        ['添付', 'ファイルのドロップ・Ctrl+V の貼り付け・サムネイル・原本を開く'],
        ['スクリーンショット', '撮ると自動で取り込む・文字の読み取り（OCR）'],
        ['文書の中身', 'Word・Excel・PowerPoint・PDF を文字にして探せるようにする'],
        ['意味で探す', '言葉が違っても近い内容のメモを見つける'],
        ['まとめ', '1 日のまとめ・期間やトピックの要約・やることの抜き出し'],
        ['ファイルとの行き来', '月とカテゴリごとの Markdown への書き出し・以前のメモの取り込み'],
        ['設定', '見張るフォルダー・文字の読み取り方法'],
    ];

    var ui = null;
    var st = { q: '', category: '', month: '', kind: '', shown: PAGE, seq: 0, sending: false, expanded: {}, changed: [] };

    function categoryLabel(name) { return name === INBOX ? 'inbox（未分類）' : name; }
    function tool(name, args) {
        return CompClient.callTool(name, args || {}).then(function (r) {
            if (r && r.ok === false) throw new Error(r.message || r.code || '失敗しました');
            return r;
        });
    }
    function notYet(what) { CompScribe.say(what + 'は未実装です', 'warn'); }
    function badge() { return el('span', { class: 'cp-not-yet', text: '未実装' }); }

    // ------------------------------------------------------------ 骨組み（1 度だけ）
    function build(face) {
        ui = {};
        ui.tabInput = button({ class: 'cp-tab', role: 'tab' }, '✏ 入力', function () { show('input'); });
        ui.tabBrowse = button({ class: 'cp-tab', role: 'tab' }, '🔍 探す', function () { show('browse'); });
        ui.unsorted = el('span', { class: 'cp-unsorted' });
        ui.ask = button({ class: 'ms-btn sm' }, 'AI に仕分けを頼む', askSort);
        ui.input = buildInput();
        ui.browse = buildBrowse();
        ui.root = el('div', { class: 'cp-root' }, [
            el('div', { class: 'cp-bar' }, [
                el('div', { class: 'cp-tabs', role: 'tablist' }, [ui.tabInput, ui.tabBrowse]),
                el('span', { class: 'cp-grow' }), ui.unsorted, ui.ask,
            ]),
            ui.input, ui.browse,
        ]);
        face.appendChild(ui.root);
        show('input');
    }

    function buildInput() {
        ui.text = el('textarea', { class: 'cp-text', placeholder: '思いついたことを書いて Ctrl+Enter で送信', 'aria-label': 'メモ' });
        ui.text.addEventListener('keydown', function (e) {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.isComposing) { e.preventDefault(); send(); }
        });
        ui.send = button({ class: 'ms-btn primary' }, '送信 (Ctrl+Enter)', send);
        ui.status = el('span', { class: 'cp-status', role: 'status' });
        ui.recent = el('div', { class: 'cp-recent' });
        var stamp = button({ class: 'ms-btn sm', title: 'カーソル位置に今の日付と時刻を入れます' }, '🕒 日時', insertStamp);
        stamp.addEventListener('mousedown', function (e) { e.preventDefault(); });   // 入力欄のカーソル位置を失わない
        ui.drop = el('div', { class: 'cp-drop', tabindex: '0' }, ['ここにファイルをドロップ、または Ctrl+V', el('br'), '（PDF・Word・画像など）', el('br'), badge()]);
        return el('section', { class: 'cp-view cp-input' }, [
            el('div', { class: 'cp-attach' }, [
                el('h2', {}, ['📎 添付 ', badge()]),
                el('p', { class: 'cp-hint', text: '撮ったスクリーンショットも、ここに自動で並ぶ予定です。' }),
                ui.drop,
            ]),
            el('div', { class: 'cp-compose' }, [
                el('div', { class: 'cp-row' }, [stamp]),
                ui.text,
                el('div', { class: 'cp-row' }, [ui.send, ui.status]),
                el('h2', { text: '最近のメモ' }),
                ui.recent,
            ]),
        ]);
    }

    function buildBrowse() {
        var timer = null;
        ui.q = el('input', { type: 'search', class: 'cp-q', maxlength: '200', autocomplete: 'off', placeholder: 'メモの本文から探す（空白区切りですべてを含む）', 'aria-label': '探す言葉' });
        ui.q.addEventListener('input', function () {
            clearTimeout(timer);
            timer = setTimeout(function () { filter('q', ui.q.value.trim()); }, DEBOUNCE_MS);
        });
        ui.q.addEventListener('keydown', function (e) {
            if (e.key !== 'Enter' || e.isComposing) return;
            clearTimeout(timer);
            filter('q', ui.q.value.trim());
        });
        ui.kinds = KINDS.map(function (k) {
            var later = k[0] === 'image' || k[0] === 'file';
            return button({ class: 'cp-chip', 'data-kind': k[0] }, [k[1], later ? badge() : null], function () {
                if (later) notYet('添付の絞り込み'); else filter('kind', k[0]);
            });
        });
        ui.category = el('select', { 'aria-label': 'カテゴリで絞る' });
        ui.month = el('select', { 'aria-label': '月で絞る' });
        ui.category.addEventListener('change', function () { filter('category', ui.category.value); });
        ui.month.addEventListener('change', function () { filter('month', ui.month.value); });
        ui.count = el('span', { class: 'cp-count' });
        ui.results = el('div', { class: 'cp-results' });
        ui.more = button({ class: 'ms-btn', hidden: true }, '', function () { st.shown += PAGE; search(); });
        return el('section', { class: 'cp-view cp-browse' }, [
            el('div', { class: 'cp-row' }, [ui.q, ui.count]),
            el('div', { class: 'cp-row' }, ui.kinds.concat([ui.category, ui.month])),
            el('div', { class: 'cp-scroll' }, [ui.results, ui.more]),
        ]);
    }

    function show(name) {
        var input = name === 'input';
        ui.input.hidden = !input;
        ui.browse.hidden = input;
        ui.tabInput.setAttribute('aria-selected', String(input));
        ui.tabBrowse.setAttribute('aria-selected', String(!input));
        (input ? ui.text : ui.q).focus();
        if (!input) search();
    }

    // ------------------------------------------------------------ 入力
    function status(text, kind) {
        ui.status.textContent = text;
        ui.status.className = 'cp-status' + (kind ? ' ' + kind : '');
    }

    function send() {
        var text = ui.text.value.trim();
        if (st.sending) return;
        if (!text) { status('本文を書いてください', 'err'); return; }
        st.sending = ui.send.disabled = true;
        status('送信中…');
        tool('comp_pad_add', { text: text }).then(function (r) {
            if (ui.text.value.trim() === text) ui.text.value = '';
            status(r.listening ? '残しました。AI が仕分けます' : '未分類で残しました（AI はまだ待っていません）', 'ok');
            return CompScribe.refresh();
        }).catch(function (e) {
            status('送れませんでした: ' + e.message, 'err');   // 本文は残す
        }).then(function () {
            st.sending = ui.send.disabled = false;
            ui.text.focus();
        });
    }

    function insertStamp() {
        var d = new Date();
        var text = d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日：' + d.getHours() + '時'
            + String(d.getMinutes()).padStart(2, '0') + '分　';
        ui.text.focus();
        // execCommand なら Ctrl+Z で取り消せる
        if (!document.execCommand('insertText', false, text)) ui.text.setRangeText(text, ui.text.selectionStart, ui.text.selectionEnd, 'end');
    }

    function askSort() {
        tool('comp_pad_ask_sort').then(function (r) {
            CompScribe.say(!r.count ? '未分類のメモはありません'
                : r.listening ? r.count + ' 件の仕分けを頼みました'
                : r.count + ' 件の仕分けを頼みました。AI が待ち受けを始めると届きます', 'ok');
        }).catch(function (e) { CompScribe.say(e.message, 'err'); });
    }

    // ------------------------------------------------------------ 探す
    function filter(key, value) {
        st[key] = value;
        st.shown = PAGE;
        search();
    }

    function search() {
        var seq = ++st.seq;
        var got = [];
        function page() {
            return tool('comp_pad_entries', { q: st.q, category: st.category, month: st.month, kind: st.kind, limit: Math.min(200, st.shown - got.length), offset: got.length })
                .then(function (r) {
                    got = got.concat(r.entries);
                    return r.has_more && got.length < st.shown ? page() : r;
                });
        }
        page().then(function (r) {
            if (seq !== st.seq) return;   // 後から打った検索が先に返った
            fill(ui.category, 'すべてのカテゴリ', r.categories.map(function (c) { return [c.name, categoryLabel(c.name) + '（' + c.count + '）']; }), st.category);
            fill(ui.month, 'すべての月', r.months.map(function (m) { return [m.month, m.month + '（' + m.count + '）']; }), st.month);
            ui.kinds.forEach(function (b) { b.setAttribute('aria-pressed', String(b.getAttribute('data-kind') === st.kind)); });
            ui.count.textContent = r.total + ' 件';
            ui.results.replaceChildren.apply(ui.results, got.length
                ? got.map(function (e) { return card(e, r.terms); })
                : [el('p', { class: 'cp-hint', text: r.months.length ? '見つかりません。言葉を減らすか、絞り込みを外してください。' : 'まだメモがありません。「入力」から書いてください。' })]);
            ui.more.hidden = !r.has_more;
            ui.more.textContent = 'さらに表示（残り ' + (r.total - got.length) + ' 件）';
        }).catch(function (e) {
            if (seq !== st.seq) return;
            ui.count.textContent = '';
            ui.results.replaceChildren(el('p', { class: 'cp-hint err', text: '探せませんでした: ' + e.message }));
            ui.more.hidden = true;
        });
    }

    function fill(select, all, options, value) {
        // 絞り込み中の値が 0 件になっても、選んだ状態は見せ続ける
        if (value && !options.some(function (o) { return o[0] === value; })) options = options.concat([[value, categoryLabel(value) + '（0）']]);
        select.replaceChildren.apply(select, [['', all]].concat(options).map(function (o) { return el('option', { value: o[0], text: o[1] }); }));
        select.value = value;
    }

    function card(entry, terms) {
        var body = el('div', { class: 'cp-body md' + (st.expanded[entry.id] ? ' expanded' : ''), title: 'クリックで全文を表示／折りたたみ' });
        body.innerHTML = CompMd.render(entry.text);   // 無害化は CompMd の中
        if (terms && terms.length) mark(body, terms);
        body.addEventListener('click', function (e) {
            if (e.target.closest('a')) { e.preventDefault(); return; }   // メモの中のリンクで頁を移らない
            if (String(global.getSelection())) return;                     // 文字を選んでいる最中
            st.expanded[entry.id] = body.classList.toggle('expanded');
        });
        return el('article', { class: 'cp-card' + (st.changed.indexOf(entry.id) >= 0 ? ' changed' : ''), 'data-id': entry.id }, [
            el('header', {}, [
                el('time', { text: entry.at.slice(0, 16).replace('T', ' ') }),
                button({ class: 'cp-cat' + (entry.category === INBOX ? ' inbox' : ''), title: 'このカテゴリで絞る' }, categoryLabel(entry.category), function () {
                    st.category = entry.category;
                    st.shown = PAGE;
                    show('browse');
                }),
                el('span', { text: (entry.kinds || ['text']).map(function (k) { return KIND_ICONS[k]; }).join(' ') }),
            ]),
            body,
        ]);
    }

    function mark(root, terms) {
        var pattern = new RegExp('(' + terms.slice().sort(function (a, b) { return b.length - a.length; })
            .map(function (t) { return t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }).join('|') + ')', 'gi');
        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        var nodes = [];
        while (walker.nextNode()) nodes.push(walker.currentNode);
        nodes.forEach(function (n) {
            var parts = n.nodeValue.split(pattern);
            if (parts.length < 2) return;
            n.replaceWith.apply(n, parts.map(function (p, i) { return i % 2 ? el('mark', { text: p }) : p; }));
        });
    }

    // ------------------------------------------------------------ 盤
    function render(face, doc) {
        if (!ui) build(face);
        var entries = (doc && doc.entries) || [];
        var unsorted = entries.filter(function (e) { return e.category === INBOX; }).length;
        ui.unsorted.textContent = unsorted ? '未分類 ' + unsorted + ' 件' : '';
        ui.ask.hidden = !unsorted;
        ui.recent.replaceChildren.apply(ui.recent, entries.slice(-5).reverse().map(function (e) { return card(e); }));
        if (!ui.browse.hidden) search();
    }

    function highlight(keys) {
        st.changed = keys.map(function (k) { return k.split(':')[1]; });   // 「探す」は後から描くので覚えておく
        ui.root.querySelectorAll('.cp-card').forEach(function (c) { c.classList.toggle('changed', st.changed.indexOf(c.getAttribute('data-id')) >= 0); });
    }

    function listNotYet(tab) {
        tab.appendChild(el('div', { class: 'cp-later' }, [el('p', { class: 'cp-hint', text: 'これから入る機能です。今は動きません。' })].concat(
            NOT_YET.map(function (n) { return el('div', {}, [el('strong', { text: n[0] }), badge(), el('p', { class: 'cp-hint', text: n[1] })]); }))));
    }

    function hasFiles(data) { return !!data && Array.prototype.indexOf.call(data.types || [], 'Files') >= 0; }

    function start() {
        CompScribe.mount({
            layout: 'document',
            agentLabel: 'メモの仕分け役',
            render: render,
            highlight: highlight,
            chatCopy: true,
            tabs: [{ id: 'later', label: '🚧 未実装', mount: listNotYet }],
        });
        // 受け取れないファイルで頁が移らないように止め、取り込んでいないことを言う
        ['dragover', 'drop'].forEach(function (name) {
            document.addEventListener(name, function (e) {
                if (!hasFiles(e.dataTransfer) || e.target.closest('.ms-drop')) return;
                e.preventDefault();
                if (name === 'drop') notYet('ファイルの取り込み');
            });
        });
        document.addEventListener('paste', function (e) {
            if (!hasFiles(e.clipboardData) || !ui || !ui.root.contains(e.target)) return;
            e.preventDefault();
            notYet('画像・ファイルの貼り付け');
        });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})(window);
