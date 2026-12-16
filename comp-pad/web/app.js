/* comp-pad の頁の組み立て: 殻（CompScribe）を載せ、「入力」と「探す」の 2 つのタブを切り替える。
 * 入力の中身は input.js、探すの中身は browse.js（どちらも Pad に足す）。会話・履歴・資料などの共通の仕組みは ☰ の中にある。 */
(function (global) {
    'use strict';

    var INBOX = 'inbox';
    var NOT_YET = [
        ['スクリーンショット', '撮ると自動で取り込む'],
        ['画像の文字', '接続中の AI に読ませる・読み取り方法を選ぶ'],
        ['添付の中身から探す', '読み取った文字でも当たり、当たった所を見せる'],
        ['意味で探す', '言葉が違っても近い内容のメモを見つける'],
        ['まとめ', '1 日のまとめ・期間やトピックの要約・やることの抜き出し'],
        ['ファイルとの行き来', '月とカテゴリごとの Markdown への書き出し・以前のメモの取り込み'],
        ['設定', '見張るフォルダー・文字の読み取り方法'],
    ];
    var el = CompDom.el;
    var pad = global.Pad = {};
    var tabs, views, ask;
    var thumbs = {};   // 添付の場所 → 縮小画像の data URI（取れなければ空）

    // 返りが {ok:false} なら理由つきの Error にして、呼び手は失敗の 1 経路だけ見ればよいようにする
    pad.tool = function (name, args) {
        return CompClient.callTool('comp_pad_' + name, args || {}).then(function (r) {
            if (r && r.ok === false) throw Object.assign(new Error(r.message || r.code || '失敗しました'), { code: r.code });
            return r;
        });
    };

    // 添付の縮小画像の <img>。取れなければ null（呼び手はアイコンのままにする）
    pad.thumb = function (att) {
        var ready = att.path in thumbs ? Promise.resolve(thumbs[att.path])
            : pad.tool('attachments', { action: 'get', path: att.path, thumb: true }).then(function (r) { return r.data_uri; }, function (err) {
                console.info('[comp-pad] 縮小画像なし: ' + att.filename + ': ' + err.message);
                return '';
            });
        return ready.then(function (uri) {
            thumbs[att.path] = uri;
            return uri ? el('img', { src: uri, alt: att.filename }) : null;
        });
    };

    pad.show = function (name) {
        tabs.forEach(function (t) {
            var on = t.dataset.view === name;
            t.classList.toggle('active', on);
            t.setAttribute('aria-selected', String(on));
        });
        if (!views) return;
        Object.keys(views).forEach(function (k) { views[k].hidden = k !== name; });
        (name === 'browse' ? pad.browse : pad.input).shown();
    };

    function fill(host, template) { host.appendChild(document.getElementById(template).content); }

    function mountTabs(bar) {
        fill(bar, 'pad-title');
        tabs = [].slice.call(bar.querySelectorAll('.view-tab'));
        tabs.forEach(function (t) { t.addEventListener('click', function () { pad.show(t.dataset.view); }); });
    }

    // 盤が変わるたびに呼ばれる。入力欄は最初の 1 度しか作らない（AI が仕分けた瞬間に書きかけの文が消えないように）
    function render(face, doc) {
        if (!views) {
            var root = face.appendChild(el('div', { class: 'pad' }));
            fill(root, 'pad-views');
            views = { input: document.getElementById('view-input'), browse: document.getElementById('view-browse') };
            pad.input.start();
            pad.browse.start();
            pad.show('input');
        }
        var unsorted = ((doc && doc.entries) || []).filter(function (e) { return e.category === INBOX; }).length;
        ask.hidden = !unsorted;
        ask.firstChild.textContent = '未分類 ' + unsorted + ' 件';
        if (!views.browse.hidden) pad.browse.changed();
    }

    function mountAsk(host) {
        var run = el('button', { type: 'button', class: 'ms-btn sm' }, ['AI に仕分けを頼む']);
        run.addEventListener('click', function () {
            pad.tool('ask_sort').then(function (r) {
                CompScribe.say(r.listening ? r.count + ' 件の仕分けを頼みました'
                    : r.count + ' 件の仕分けを頼みました。AI が待ち受けを始めると届きます', 'ok');
            }).catch(function (e) { CompScribe.say(e.message, 'err'); });
        });
        ask = host.appendChild(el('div', { class: 'pad-ask', hidden: true }, [el('span'), run]));
    }

    function mountNotYet(host) {
        host.appendChild(el('div', { class: 'pad-later' }, [el('p', { text: 'これから入る機能です。今は動きません。' })].concat(
            NOT_YET.map(function (n) { return el('p', {}, [el('strong', { text: n[0] }), n[1]]); }))));
    }

    function start() {
        CompScribe.mount({
            agentLabel: 'メモの仕分け役',
            titlebar: mountTabs,
            chatTools: mountAsk,
            chatCopy: true,
            tabs: [{ id: 'later', label: '🚧 未実装', mount: mountNotYet }],
            render: render,
            highlight: function (keys) { pad.browse.highlight(keys.map(function (k) { return k.split(':')[1]; })); },
        });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})(window);
