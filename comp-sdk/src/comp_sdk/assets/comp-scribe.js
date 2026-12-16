/* ============================================================================
 * comp-scribe.js — 共有ホワイトボード頁の殻（UI キット scribe 群・window.CompScribe）
 *
 * MCP ホスト AI（Claude Code / Antigravity 等）とユーザーが 1 つの GUI 盤を共有して
 * リアルタイムに共同編集・対話するための共通シェル。
 *
 * 区画の配置（/_sdk/app.json の scribe.layout）:
 *   図の型（canvas）   左＝パレット｜中央＝盤（上）＋会話（下）｜右＝タブ［プロパティ・資料・履歴］
 *   文書の型（document）左＝資料｜中央＝盤｜右＝タブ［会話・履歴］
 *   文書の型で scribe.panels が folded のときは、窓のすべてを盤に使う。会話・履歴・資料・文書の操作は
 *   右上の ☰ で開く区画に入る（窓が小さいアプリ向け）。タイトルバーの空きは titlebar(el) でアプリが使う
 *
 * 公開 API (window.CompScribe):
 *   CompScribe.mount({ render(el, doc, changes, opts), highlight(keys), palette(el),
 *                      inspector(el, selection), legend: [...], tabs: [...], zoom: {...},
 *                      titlebar(el) })
 *   await CompScribe.write(ops, {note})
 *   CompScribe.busy(true|false)
 *   CompScribe.select(selection)  // プロパティ更新 ＋ docs(action:'select') でサーバーへ選択同期
 *   CompScribe.say(text, kind)
 *   await CompScribe.refresh()    // サーバーの今の盤と会話を読み直す
 * ============================================================================ */
(function (global) {
  'use strict';

  // ---------------------------------------------------------------- 1. 定数
  var PROTOCOL = 1;
  var SEND_RETRY_MS = [1000, 2000, 4000];
  var HIGHLIGHT_MS = 2000;
  var READ_WAIT_S = 10;
  var READ_RETRY_MS = 1000;
  var UPLOAD_MAX = 20 * 1024 * 1024;
  var MATERIALS_RETRY_MS = 400;
  var MATERIALS_RETRY_MAX = 5;
  var HIGHLIGHT_TOKEN = '--ext';
  var LOG = '[comp-scribe]';

  var cfg = { sendRetryMs: SEND_RETRY_MS, highlightMs: HIGHLIGHT_MS, readWaitS: READ_WAIT_S,
              readRetryMs: READ_RETRY_MS, uploadMax: UPLOAD_MAX };

  var WHO = { human: '人', agent: 'AI', external: '外の書き換え', board: '盤', system: 'お知らせ' };
  var AVATAR = { human: ['usr', '人'], agent: ['ai', 'AI'], external: ['ext', '外'] };
  var KIND_LABEL = { file: 'ファイル', text: '貼った文', workspace: 'ワークスペース',
                     folder: 'フォルダ', expertise: '作法' };
  var KIND_CHIP = { file: 'info', text: 'note', workspace: 'ok', folder: 'warn', expertise: '' };

  function warn(msg) { try { console.warn(LOG + ' ' + msg); } catch (e) { /* console が無い */ } }
  function info(msg) { try { console.info(LOG + ' ' + msg); } catch (e) { /* console が無い */ } }

  // ---------------------------------------------------------------- 2. 純関数

  function othersKeys(changes, self) {
    var seen = {}, out = [];
    (changes || []).forEach(function (c) {
      if (!c || c.by === (self || 'human')) return;
      (c.keys || []).forEach(function (k) {
        if (typeof k === 'string' && k !== '*' && !seen[k]) { seen[k] = true; out.push(k); }
      });
    });
    return out;
  }

  function findPrefix(app) {
    if (app && typeof app.tool_prefix === 'string' && app.tool_prefix) return app.tool_prefix;
    if (app && app.scribe && typeof app.scribe.prefix === 'string' && app.scribe.prefix) return app.scribe.prefix;
    var names = ((app && app.tools) || []).map(function (t) { return typeof t === 'string' ? t : (t && t.name); });
    for (var i = 0; i < names.length; i++) {
      var n = names[i];
      if (typeof n === 'string' && /_read$/.test(n)) {
        var p = n.slice(0, -5);
        if (names.indexOf(p + '_docs') >= 0 && names.indexOf(p + '_write') >= 0) return p;
      }
    }
    return null;
  }

  function protocolProblem(app) {
    var sp = app && app.scribe ? app.scribe.protocol : undefined;
    if (sp === PROTOCOL) return null;
    if (sp === undefined || sp === null) return null;
    return '頁の殻と SDK のプロトコル番号が一致しません（殻 ' + PROTOCOL + '・SDK ' + sp + '）。SDK を更新してください。';
  }

  function hhmm(at) {
    var m = /T(\d{2}):(\d{2})/.exec(String(at || ''));
    return m ? m[1] + ':' + m[2] : '';
  }

  function homeLabel(home) {
    if (!home) return '';
    if (home.kind === 'scratchpad') return 'スクラッチパッド';
    var f = String(home.folder || '').replace(/[\\/]+$/, '');
    return f.split(/[\\/]/).pop() || f || 'ワークスペース';
  }

  function saveLabel(doc, unsent) {
    if (unsent > 0) return { text: '未送信 ' + unsent + ' 件', cls: 'error' };
    if (!doc) return { text: '', cls: '' };
    var s = doc.saved || {};
    if (s.ok === false) return { text: '保存できていません（' + (s.error || '理由不明') + '）', cls: 'error' };
    if (s.revision === doc.revision) return { text: '保存済み・rev ' + doc.revision, cls: 'connected' };
    return { text: '保存中…・rev ' + doc.revision, cls: 'connecting' };
  }

  function whoLabel(by, agentLabel) {
    if (by === 'agent') return agentLabel || WHO.agent;
    return WHO[by] || by;
  }

  function staleText(r, agentLabel) {
    var cs = (r && r.changes) || [];
    var who = cs.length ? cs.map(function (c) {
      return whoLabel(c.by, agentLabel) + '（rev ' + c.revision + '・' + (c.summary || '') + '）';
    }).join('、') : '';
    return 'あなたの変更は盤に入っていません。' + (who ? '先に ' + who + ' が同じ所を変えました。' : ((r && r.message) || '')) +
      '最新の盤で描き直しました。';
  }

  function failuresText(r) {
    var fs = (r && r.failures) || [];
    return '当たらなかった操作が ' + fs.length + ' 件あります: ' +
      fs.slice(0, 3).map(function (f) { return f.reason; }).join('／') + (fs.length > 3 ? ' ほか' : '');
  }

  function isEditable(t) {
    if (!t || !t.tagName) return false;
    var n = t.tagName.toLowerCase();
    return n === 'input' || n === 'textarea' || n === 'select' || !!t.isContentEditable;
  }

  /**
   * CompScribe.select(selection) からサーバーへ送る選択 ID 配列を抽出する。
   * 例: {kind: 'node', id: 'node-1'} -> ['node:node-1']
   *     ['node:node-1', 'edge:edge-2'] -> ['node:node-1', 'edge:edge-2']
   *     null / undefined -> []
   */
  function extractSelectionIds(selection) {
    if (!selection) return [];
    var items = Array.isArray(selection) ? selection : [selection];
    var out = [];
    var seen = {};
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var key = '';
      if (typeof it === 'string') {
        key = it.trim();
      } else if (it && typeof it === 'object' && it.id !== undefined && it.id !== null && String(it.id) !== '') {
        var kind = typeof it.kind === 'string' && it.kind.trim() ? it.kind.trim() : '';
        key = kind ? (kind + ':' + String(it.id)) : String(it.id);
      }
      if (key && !seen[key]) {
        seen[key] = true;
        out.push(key);
      }
    }
    return out;
  }

  // ---------------------------------------------------------------- 3. 送る待ち行列
  function SendQueue(send, hooks) {
    this.items = [];
    this.sending = false;
    this.failed = false;
    this.send = send;
    this.hooks = hooks || {};
  }
  SendQueue.prototype.push = function (payload) {
    var self = this;
    return new Promise(function (resolve) {
      self.items.push({ payload: payload, resolve: resolve, tries: 0 });
      self.pump();
    });
  };
  SendQueue.prototype.unsent = function () { return this.failed ? this.items.length : 0; };
  SendQueue.prototype.pump = function () {
    if (this.sending || this.failed || !this.items.length) return;
    this.sending = true;
    this._try(this.items[0]);
  };
  SendQueue.prototype._try = function (item) {
    var self = this;
    Promise.resolve().then(function () { return self.send(item.payload); }).then(function (r) {
      self.items.shift();
      self.sending = false;
      item.resolve(r);
      if (self.hooks.done) self.hooks.done(r, item.payload);
      self.pump();
    }, function (err) {
      var delays = cfg.sendRetryMs;
      if (item.tries < delays.length) {
        var d = delays[item.tries];
        item.tries += 1;
        info('送れませんでした（' + ((err && err.message) || err) + '）— ' + d + 'ms 後に送り直します（' + item.tries + '/' + delays.length + '）');
        setTimeout(function () { self._try(item); }, d);
        return;
      }
      self.sending = false;
      self.failed = true;
      warn('degraded: 送れない変更が ' + self.items.length + ' 件あります（' + ((err && err.message) || err) + '）。人の判断を待ちます');
      if (self.hooks.stuck) self.hooks.stuck(self.items.length);
    });
  };
  SendQueue.prototype.resend = function () {
    if (!this.failed) return;
    this.failed = false;
    if (this.items.length) this.items[0].tries = 0;
    this.pump();
  };
  SendQueue.prototype.discard = function () {
    var items = this.items;
    this.items = [];
    this.failed = false;
    items.forEach(function (it) {
      it.resolve({ ok: false, code: 'discarded', message: '送れなかった変更を捨てました。' });
    });
    return items.length;
  };

  // ---------------------------------------------------------------- 4. DOM の小道具
  function h(tag, attrs, kids) {
    var el = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v === undefined || v === null || v === false) return;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k.slice(0, 2) === 'on' && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else el.setAttribute(k, v === true ? '' : String(v));
      });
    }
    (kids || []).forEach(function (c) {
      if (c === null || c === undefined || c === false) return;
      el.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    });
    return el;
  }
  function clear(el) { while (el && el.firstChild) el.removeChild(el.firstChild); }
  function mdInto(el, text) {
    var md = global.CompMd;
    if (md && typeof md.render === 'function') {
      try { el.innerHTML = md.render(String(text || '')); return; } catch (e) { warn('CompMd.render が失敗しました（' + e + '）'); }
    }
    el.textContent = String(text || '');
  }
  function copyText(text) {
    var fallback = function () {
      var ta = h('textarea', { style: 'position:fixed;top:-9999px' });
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      ta.parentNode.removeChild(ta);
      if (!ok) warn('degraded: クリップボードへ書けません');
      return ok;
    };
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return fallback(); });
      }
    } catch (e) { /* 下へ */ }
    return Promise.resolve(fallback());
  }

  function store(key, val) {
    try {
      if (val === undefined) return global.localStorage.getItem(key);
      global.localStorage.setItem(key, String(val));
    } catch (e) { /* 保存できない環境 */ }
    return null;
  }

  // ---------------------------------------------------------------- 5. 殻
  var S = null;

  function Shell(opts, app) {
    this.opts = opts || {};
    this.app = app || {};
    this.prefix = this.opts.prefix || findPrefix(this.app);
    var lay = this.opts.layout
      || (this.app.scribe && this.app.scribe.layout)
      || (this.app.ui && this.app.ui.scribe && this.app.ui.scribe.layout)
      || 'canvas';
    this.layout = lay === 'document' ? 'document' : 'canvas';
    this.folded = this.layout === 'document' && !!this.app.scribe && this.app.scribe.panels === 'folded';
    this.agentLabel = (this.app && typeof this.app.agent_label === 'string' && this.app.agent_label.trim())
      || this.opts.agentLabel
      || WHO.agent;
    this.st = {
      doc: null, fetched: -1, shown: -1, chatSeq: -1, chat: [],
      agent: { state: 'idle', turn: 0, queued: 0, listening: false, progress: '' },
      presence: { active: [], agent_stopped: false, listening: false },
      serverNotice: null, dismissed: null,
      latest: null, held: [], dirty: false, busy: false, viewing: null, conn: 'connecting',
      materials: [], history: [], pins: [], selection: null, syncedSelectionKey: '',
    };
    this.local = null;
    this.running = false;
    this.gen = 0;
    this.hlTimer = null;
    var self = this;
    this.queue = new SendQueue(function (p) { return self.call('write', p.build()); }, {
      done: function (r) { self.afterWrite(r); },
      stuck: function () { self.paintTitle(); },
    });
  }

  Shell.prototype.hasTool = function (suffix) {
    if (!this.prefix) return false;
    var target = this.prefix + '_' + suffix;
    var tools = (this.app && this.app.tools) || [];
    for (var i = 0; i < tools.length; i++) {
      var n = typeof tools[i] === 'string' ? tools[i] : (tools[i] && tools[i].name);
      if (n === target) return true;
    }
    return false;
  };

  Shell.prototype.call = function (tool, args) {
    var cc = global.CompClient;
    if (this.stopped) return Promise.reject(new Error('殻を外しました'));
    if (!cc || typeof cc.callTool !== 'function') return Promise.reject(new Error('CompClient がありません'));
    if (!this.prefix) return Promise.reject(new Error('共通のツールが見つかりません'));
    return cc.callTool(this.prefix + '_' + tool, args || {});
  };
  Shell.prototype.docs = function (action, extra) {
    var a = { action: action };
    Object.keys(extra || {}).forEach(function (k) { a[k] = extra[k]; });
    return this.call('docs', a);
  };

  // ---- 5.1 骨組み
  Shell.prototype.build = function (root) {
    var self = this, o = this.opts, canvas = this.layout === 'canvas', folded = this.folded;
    var appId = this.app.id || 'app';
    this.key = function (k) { return 'comp-scribe:' + appId + ':' + k; };

    this.el = {};
    var E = this.el;
    E.logo = h('span', { class: 'titlebar-logo', text: ((this.app.icon ? this.app.icon + ' ' : '') + ((!folded && this.app.label) || appId)) });
    E.docName = h('span', { class: 'ms-doc-name' });
    E.home = h('span', { class: 'ms-home' });
    E.saveDot = h('span', { class: 'status-dot' });
    E.saveText = h('span', { class: 'ms-save-text' });
    E.resend = h('button', { class: 'ms-btn sm', text: '送り直す', title: '送れなかった変更をもう一度送ります', onclick: function () { self.queue.resend(); self.paintTitle(); } });
    E.discard = h('button', { class: 'ms-btn sm danger', text: '捨てて読み直す', title: '送れなかった変更を捨てて、盤を読み直します', onclick: function () { self.queue.discard(); self.paintTitle(); self.refresh(true); } });
    E.save = h('span', { class: 'ms-save' }, [E.saveDot, E.saveText, E.resend, E.discard]);
    E.presence = h('div', { class: 'ms-presence', title: '現在の作業状態' });
    E.themeBtn = h('button', {
      class: 'ms-icon-btn ms-theme-btn',
      type: 'button',
      text: '🌓',
      title: 'テーマを切り替え（ライト／ダーク）',
      onclick: function (e) {
        e.stopPropagation();
        if (global.CompTheme && typeof global.CompTheme.toggle === 'function') global.CompTheme.toggle();
      },
    });
    E.menuBtn = h('button', { class: 'ms-btn', text: '文書 ▾', 'aria-haspopup': 'menu', onclick: function (e) { e.stopPropagation(); self.toggleMenu(); } });
    E.menu = h('div', { class: 'ms-menu', role: 'menu', hidden: true });
    var docLine = h('div', { class: 'titlebar-sub ms-titlebar-sub' }, [E.docName, E.home, E.save]);
    var actions = h('div', { class: 'ms-title-actions' }, [
      E.themeBtn,
      h('div', { class: 'ms-menu-wrap' }, [E.menuBtn, E.menu]),
    ]);
    if (folded) {
      E.titleApp = h('div', { class: 'ms-title-app' });
      E.foldBtn = h('button', { class: 'ms-icon-btn ms-fold-btn', type: 'button', text: '☰', 'aria-expanded': 'false', onclick: function () { self.toggleFold(); } });
    }
    var titlebar = h('header', { class: 'titlebar ms-titlebar' }, folded
      ? [E.logo, E.titleApp, E.foldBtn]
      : [E.logo, docLine, E.presence, actions]);

    E.notices = h('div', { class: 'ms-notices' });
    E.nServer = this.makeNotice('server');
    E.nLocal = this.makeNotice('local');
    E.nReadonly = this.makeNotice('readonly');
    E.nViewing = this.makeNotice('viewing');
    [E.nServer, E.nLocal, E.nReadonly, E.nViewing].forEach(function (n) { E.notices.appendChild(n.box); });

    // 盤（中央・常時）
    E.face = h('div', { class: 'ms-board-face' });
    E.empty = h('div', { class: 'ms-empty', hidden: true }, [
      h('div', { class: 'ms-empty-title', text: '文書が開いていません' }),
      h('div', { class: 'ms-empty-sub', text: (folded ? '右上の ☰ を押し、' : 'タイトルバーの') + '「文書 ▾」から新しく作るか開いてください。' + this.agentLabel + ' が開くと、ここに出ます。' }),
    ]);
    E.undo = h('button', { class: 'ms-icon-btn', text: '↶', title: '取り消し（Ctrl+Z）', onclick: function () { self.undoRedo('undo'); } });
    E.redo = h('button', { class: 'ms-icon-btn', text: '↷', title: 'やり直し（Ctrl+Y）', onclick: function () { self.undoRedo('redo'); } });
    E.rev = h('span', { class: 'ms-rev', text: 'rev —' });
    var hudTL = h('div', { class: 'ms-hud ms-hud-tl' }, [E.undo, E.redo, E.rev]);
    var legendItems = (o.legend || []).map(function (it) { return self.legendItem(it.label, it.color); });
    legendItems.push(this.legendItem('相手の変更（光る）', HIGHLIGHT_TOKEN, true));
    var hudBL = h('div', { class: 'ms-hud ms-hud-bl ms-legend' }, legendItems);
    var hud = folded ? [] : [hudTL, hudBL];
    if (o.zoom && typeof o.zoom === 'object') {
      E.zoomLevel = h('span', { class: 'ms-rev', text: '' });
      hud.push(h('div', { class: 'ms-hud ms-hud-br' }, [
        h('button', { class: 'ms-icon-btn', text: '−', title: '縮小', onclick: function () { self.zoom('out'); } }),
        E.zoomLevel,
        h('button', { class: 'ms-icon-btn', text: '＋', title: '拡大', onclick: function () { self.zoom('in'); } }),
        h('button', { class: 'ms-icon-btn', text: '⌂', title: '全体を表示', onclick: function () { self.zoom('fit'); } }),
      ]));
    }
    E.board = h('main', { class: 'ms-board' + (canvas ? '' : ' doc') }, [E.face, E.empty].concat(hud));

    // 会話・資料・履歴
    E.chat = this.buildChat();
    E.materials = this.buildMaterials();
    E.history = this.buildHistory();

    var center = h('div', { class: 'ms-center' }, [E.board]);
    var tabs = [];
    var left = null;
    if (canvas) {
      E.dock = h('section', { class: 'panel ms-dock' }, [E.chat]);
      var hsplit = h('div', { class: 'ms-hsplit', title: '高さを変える' });
      center.appendChild(hsplit);
      center.appendChild(E.dock);
      this.dragSize(hsplit, E.dock, 'dock', 'y');
      E.props = h('div', { class: 'ms-scroll ms-props' });
      tabs.push({ id: 'props', label: 'プロパティ', el: E.props, rail: '属性' });
      tabs.push({ id: 'materials', label: '📎 資料', el: E.materials, rail: '資料', count: true });
      tabs.push({ id: 'history', label: '🕘 履歴', el: E.history, rail: '履歴' });
      if (typeof o.palette === 'function') {
        E.palette = h('div', { class: 'ms-palette' });
        left = { id: 'palette', label: 'パレット', rail: '道具', el: h('div', { class: 'ms-left-stack' }, [E.palette]) };
      }
    } else {
      tabs.push({ id: 'chat', label: '💬 会話', el: E.chat, rail: '会話' });
      tabs.push({ id: 'history', label: '🕘 履歴', el: E.history, rail: '履歴' });
      left = { id: 'materials', label: '📎 資料', rail: '資料', el: h('div', { class: 'ms-left-stack' }, [E.materials]), header: true };
      if (typeof o.palette === 'function') info('文書の型では左は資料です。palette は使いません');
      if (typeof o.inspector === 'function') info('文書の型にはプロパティのタブがありません。inspector は使いません');
    }
    if (folded) {
      tabs.push({ id: 'materials', label: '📎 資料', el: E.materials, rail: '資料', count: true });
      left = null;
    }
    (o.tabs || []).forEach(function (t) {
      if (!t || !t.id || typeof t.mount !== 'function') return;
      var el = h('div', { class: 'ms-scroll ms-tab-extra' });
      tabs.push({ id: 'x-' + t.id, label: t.label || t.id, el: el, rail: String(t.label || t.id).slice(0, 2), mount: t.mount });
    });

    // 左
    var body = h('div', { class: 'app-container ms-body' });
    if (left) {
      E.left = h('aside', { class: 'panel ms-left ms-left-' + left.id }, [
        left.header ? h('div', { class: 'panel-header' }, [h('span', {}, [left.label + ' ', E.matCountL = h('span', { class: 'ms-n', text: '0' })])]) : null,
        left.el,
      ]);
      E.railL = h('nav', { class: 'ms-rail-l', 'aria-label': '左の区画' }, [
        h('button', { class: 'ms-rb', text: left.rail, title: left.label, onclick: function () { self.root.classList.toggle('ms-left-open'); } }),
      ]);
      body.appendChild(E.railL);
      body.appendChild(E.left);
      var rl = h('div', { class: 'resizer ms-resizer-l', title: '幅を変える' });
      body.appendChild(rl);
      this.dragSize(rl, E.left, 'left', 'x');
    } else {
      this.noLeft = true;
    }
    body.appendChild(center);
    var rr = h('div', { class: 'resizer ms-resizer-r', title: '幅を変える' });
    body.appendChild(rr);

    // 右のタブ
    E.tabBar = h('div', { class: 'ms-tabs', role: 'tablist' });
    E.right = h('aside', { class: 'panel ms-right' }, folded
      ? [h('div', { class: 'ms-fold-head' }, [docLine, actions, hudTL, E.presence]), E.tabBar]
      : [E.tabBar]);
    E.rail = h('nav', { class: 'ms-rail', 'aria-label': '右のタブ' });
    this.tabs = tabs;
    tabs.forEach(function (t) {
      t.btn = h('button', { class: 'ms-tab', role: 'tab', 'data-tab': t.id, onclick: function () { self.showTab(t.id); } }, [t.label]);
      if (t.count) { t.n = h('span', { class: 'ms-n', text: '0' }); t.btn.appendChild(t.n); }
      if (t.id === 'history') { t.n = h('span', { class: 'ms-n', text: '' }); t.btn.appendChild(t.n); }
      t.rb = h('button', { class: 'ms-rb', 'data-tab': t.id, title: t.label, text: t.rail, onclick: function () {
        var already = self.cur === t.id && self.root.classList.contains('ms-right-open');
        self.showTab(t.id);
        self.root.classList.toggle('ms-right-open', !already);
      } });
      t.body = h('section', { class: 'ms-tab-body', 'data-body': t.id }, [t.el]);
      E.tabBar.appendChild(t.btn);
      E.right.appendChild(t.body);
      E.rail.appendChild(t.rb);
      if (t.mount) { try { t.mount(t.el); } catch (e) { warn('タブ ' + t.id + ' の mount が例外を投げました（' + e + '）'); } }
    });
    body.appendChild(E.right);
    body.appendChild(E.rail);
    this.dragSize(rr, E.right, 'right', 'x', true);

    // ステータスバー
    E.connDot = h('span', { class: 'status-dot connecting' });
    E.connText = h('span', { text: '読み込み中…' });
    E.statusDoc = h('span', { class: 'ms-status-item' });
    var statusbar = h('footer', { class: 'statusbar ms-statusbar' }, [
      h('span', { class: 'ms-status-item' }, [E.connDot, E.connText]), E.statusDoc,
    ]);
    if (folded) E.right.appendChild(statusbar);

    this.root = h('div', { class: 'ms-shell' + (this.noLeft ? ' ms-no-left' : '') + (folded ? ' ms-folded' : ''), 'data-layout': this.layout },
      [titlebar, E.notices, body, folded ? null : statusbar]);
    (root || document.body).appendChild(this.root);
    if (left && left.id === 'palette') { try { o.palette(E.palette); } catch (e) { warn('palette が例外を投げました（' + e + '）'); } }
    if (typeof o.titlebar === 'function') {
      if (!folded) info('titlebar は scribe.panels が folded のときだけ使います');
      else { try { o.titlebar(E.titleApp); } catch (e) { warn('titlebar が例外を投げました（' + e + '）'); } }
    }
    if (E.leftApp) { try { o.left(E.leftApp); } catch (e) { warn('left が例外を投げました（' + e + '）'); } }
    if (E.chatTools) { try { o.chatTools(E.chatTools); } catch (e) { warn('chatTools が例外を投げました（' + e + '）'); } }
    this.showTab(tabs[0].id);
    this.paintProps();
    this.paintMaterials();
    this.paintHistory();
    document.addEventListener('click', function () { self.toggleMenu(false); });
    document.addEventListener('keydown', function (e) { self.onKey(e); });
    window.addEventListener('resize', function () { if (self.chatVisible()) self.clearUnreadChat(); });
    this.paintAll();
  };

  // たたんだ区画の開け閉め。たたんだままでも、読んでいない発言と保存・接続の異常は ☰ の印で分かる
  Shell.prototype.toggleFold = function (on) {
    this.root.classList.toggle('ms-right-open', on);
    if (this.root.classList.contains('ms-right-open')) this.showTab(this.cur);
    this.paintFold();
  };
  Shell.prototype.paintFold = function () {
    var b = this.el.foldBtn;
    if (!b || !this.root) return;
    var open = this.root.classList.contains('ms-right-open');
    var t = this.chatTab();
    var unread = !!t && t.btn.classList.contains('ms-unread');
    var saved = this.st.doc && this.st.doc.saved;
    var trouble = this.st.conn === 'down' ? 'サーバーにつながりません'
      : this.queue.unsent() ? '送れていない変更があります'
      : saved && saved.ok === false ? '保存できていません' : '';
    b.setAttribute('aria-expanded', String(open));
    b.classList.toggle('ms-unread', unread && !trouble);
    b.classList.toggle('ms-trouble', !!trouble);
    b.title = trouble || (unread ? this.agentLabel + ' から読んでいない発言があります' : open ? '閉じる' : '会話・履歴・資料・文書の操作を開く');
  };

  Shell.prototype.legendItem = function (label, color, isChange) {
    var sw = h('span', { class: 'ms-sw' + (isChange ? ' chg' : '') });
    if (color && !isChange) sw.style.borderColor = /^--/.test(color) ? 'var(' + color + ')' : String(color);
    return h('span', { class: 'ms-lg' }, [sw, String(label || '')]);
  };

  Shell.prototype.makeNotice = function (slot) {
    var self = this;
    var text = h('span', { class: 'ms-grow' });
    var acts = h('span', { class: 'ms-notice-acts' });
    var close = h('button', { class: 'ms-notice-close', title: '閉じる', text: '✕', onclick: function () { self.closeNotice(slot); } });
    var box = h('div', { class: 'ms-notice', 'data-slot': slot, role: 'status', hidden: true }, [text, acts, close]);
    return { box: box, text: text, acts: acts, close: close };
  };

  Shell.prototype.setNotice = function (n, msg, kind, actions, closable) {
    if (!msg) { n.box.hidden = true; return; }
    n.box.hidden = false;
    n.box.setAttribute('data-kind', kind || 'warn');
    n.text.textContent = msg;
    n.text.title = msg;
    clear(n.acts);
    (actions || []).forEach(function (a) {
      n.acts.appendChild(h('button', { class: 'ms-btn sm', text: a.label, onclick: a.run }));
    });
    n.close.hidden = closable === false;
  };

  Shell.prototype.closeNotice = function (slot) {
    if (slot === 'local') { this.local = null; this.paintNotices(); return; }
    if (slot === 'server') {
      this.st.dismissed = this.st.serverNotice;
      this.paintNotices();
      this.docs('dismiss').catch(function (e) { warn('帯を閉じられません（' + e.message + '）'); });
    }
  };

  Shell.prototype.say = function (text, kind) {
    this.local = text ? { text: text, kind: kind || 'warn' } : null;
    if (text) info('帯: ' + text);
    this.paintNotices();
  };

  // ---- 5.2 会話の欄
  Shell.prototype.buildChat = function () {
    var self = this, E = this.el;
    E.messages = h('div', { class: 'messages ms-messages', 'aria-live': 'polite' });
    E.scribeDot = h('span', { class: 'status-dot' });
    E.scribeText = h('span', { class: 'ms-scribe-text' });
    E.scribeStop = h('button', {
      class: 'ms-btn sm danger',
      text: 'キャンセル',
      title: '現在の待受・処理をキャンセルします',
      hidden: true,
      onclick: function () { self.cancelAgent(); },
    });
    var stateRow = h('div', { class: 'ms-scribe-state' }, [E.scribeDot, E.scribeText, h('span', { class: 'ms-grow' }), E.scribeStop]);
    E.pins = h('div', { class: 'ms-pins' });
    E.compose = h('textarea', { class: 'ms-compose', rows: '1', placeholder: this.agentLabel + ' にメッセージを送る' });
    E.compose.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        self.send();
      }
    });
    E.fileInput = h('input', { type: 'file', multiple: true, hidden: true });
    E.fileInput.addEventListener('change', function () {
      var files = [].slice.call(E.fileInput.files || []);
      E.fileInput.value = '';
      self.attachFiles(files, true);
    });
    E.attach = h('button', { class: 'ms-icon-btn ms-attach', text: '📎', title: '添付（資料に足して、この発言で参照する）', onclick: function () { E.fileInput.click(); } });
    E.sendBtn = h('button', { id: 'sendBtn', text: '送信', onclick: function () { self.send(); } });
    E.stopBtn = h('button', { id: 'stopBtn', text: '止める', title: '現在の処理をキャンセルします', onclick: function () { self.cancelAgent(); } });
    var input = h('div', { class: 'input-area ms-input' }, [
      E.pins,
      h('div', { class: 'input-row' }, [E.attach, E.compose, E.sendBtn, E.stopBtn]),
      h('div', { class: 'ms-hint', text: 'Enter で送信・Shift+Enter で改行' }),
      E.fileInput,
    ]);
    E.chatTools = typeof this.opts.chatTools === 'function' ? h('div', { class: 'ms-chat-tools' }) : null;
    return h('div', { class: 'ms-chat' }, [E.messages, stateRow, E.chatTools, input]);
  };

  Shell.prototype.chatLine = function (ln) {
    var sp = ln.speaker;
    var who = sp === 'agent' ? this.agentLabel : (WHO[sp] || sp);
    if (sp === 'system' && ln.kind === 'summary') {
      return h('div', { class: 'ms-divider', 'data-seq': ln.seq, title: ln.text || '' }, ['ここまでを要約しました']);
    }
    var head = h('div', { class: 'ms-who' }, [h('b', { text: '【' + who + '】' }), h('span', { text: hhmm(ln.at) })]);
    var bubble = h('div', { class: 'bubble' });
    var row;
    if (sp === 'board' || sp === 'system') {
      bubble.className = 'bubble system' + (ln.kind === 'error' ? ' err' : '');
      bubble.textContent = ln.text || '';
      row = h('div', { class: 'msg system ms-evt ms-sp-' + sp + (ln.kind ? ' ms-k-' + ln.kind : ''), 'data-seq': ln.seq },
        [h('div', { class: 'ms-col' }, [head, bubble])]);
      return row;
    }
    var av = sp === 'agent' ? ['ai', String(this.agentLabel || 'AI').slice(0, 2)] : (AVATAR[sp] || ['sys', '?']);
    bubble.className = 'bubble ' + (sp === 'human' ? 'user' : sp === 'external' ? 'ext' : 'ai');
    mdInto(bubble, ln.text);
    var chips = h('div', { class: 'ms-chips' });
    var self = this;
    (ln.materials || []).forEach(function (id) { chips.appendChild(h('span', { class: 'ms-chip ext', 'data-mid': id, text: '📌 ' + self.materialTitle(id) })); });
    if (sp === 'agent') {
      if (typeof ln.revision === 'number') chips.appendChild(h('span', { class: 'ms-chip info', text: 'rev ' + ln.revision }));
      if (ln.applied) chips.appendChild(h('span', { class: 'ms-chip ok', text: ln.applied }));
      if (ln.failed && ln.failed.length) chips.appendChild(h('span', { class: 'ms-chip warn', text: '当たらなかった ' + ln.failed.length }));
      if (ln.dropped && ln.dropped.length) chips.appendChild(h('span', { class: 'ms-chip warn', text: '外した ' + ln.dropped.length }));
    }
    if (this.opts.chatCopy && ln.text) {
      var src = String(ln.text);
      var cp = h('button', { class: 'ms-copy', type: 'button', title: 'この発言をコピー', text: '📋', onclick: function (e) {
        e.stopPropagation();
        copyText(src).then(function (ok) {
          cp.textContent = ok ? '✓' : '✕';
          setTimeout(function () { cp.textContent = '📋'; }, 1200);
        });
      } });
      bubble.appendChild(cp);
    }
    var col = h('div', { class: 'ms-col' }, [head, bubble, chips.childNodes.length ? chips : null]);
    if (typeof this.opts.chatDecorate === 'function') {
      try { this.opts.chatDecorate(col, ln); } catch (e) { warn('chatDecorate が例外を投げました（' + e + '）'); }
    }
    return h('div', { class: 'msg ms-sp-' + sp + (sp === 'human' ? ' user' : ''), 'data-seq': ln.seq }, [
      h('div', { class: 'avatar ms-avatar ' + av[0], title: who, text: av[1] }), col,
    ]);
  };

  Shell.prototype.addChat = function (lines) {
    var self = this, E = this.el, added = false, materialsChanged = false, heard = false;
    var atBottom = E.messages.scrollHeight - E.messages.scrollTop - E.messages.clientHeight < 40;
    (lines || []).forEach(function (ln) {
      if (!ln || typeof ln.seq !== 'number' || ln.seq <= self.st.chatSeq) return;
      self.st.chatSeq = ln.seq;
      self.st.chat.push(ln);
      E.messages.appendChild(self.chatLine(ln));
      added = true;
      if (ln.kind === 'material') materialsChanged = true;
      if (ln.speaker === 'agent') heard = true;
    });
    if (added && atBottom) E.messages.scrollTop = E.messages.scrollHeight;
    if (materialsChanged) this.loadMaterials();
    if (heard) this.markUnreadChat();
  };

  Shell.prototype.chatTab = function () {
    for (var i = 0; i < (this.tabs || []).length; i++) if (this.tabs[i].id === 'chat') return this.tabs[i];
    return null;
  };
  Shell.prototype.chatVisible = function () {
    return this.cur === 'chat' && !!this.el.right && this.el.right.offsetParent !== null;
  };
  Shell.prototype.markUnreadChat = function () {
    var t = this.chatTab();
    if (!t || this.chatVisible()) return;
    t.rb.classList.add('ms-unread'); t.btn.classList.add('ms-unread');
    t.rb.title = t.label + '（未読あり）';
    this.paintFold();
  };
  Shell.prototype.clearUnreadChat = function () {
    var t = this.chatTab();
    if (!t) return;
    t.rb.classList.remove('ms-unread'); t.btn.classList.remove('ms-unread');
    t.rb.title = t.label;
    this.paintFold();
  };

  Shell.prototype.resetChat = function () {
    this.st.chat = [];
    this.st.chatSeq = -1;
    clear(this.el.messages);
  };

  Shell.prototype.postChatMessage = function (msg, mats) {
    var self = this;
    var primary = this.hasTool('say') ? 'say' : 'reply';
    var secondary = primary === 'reply' ? 'say' : 'reply';
    var payload = mats && mats.length ? { message: msg, materials: mats } : { message: msg };
    return this.call(primary, payload).then(function (r) {
      if (r && r.ok === false && r.code === 'agent_only') {
        return self.call(secondary, payload);
      }
      return r;
    }, function (err) {
      var em = String((err && err.message) || err);
      if (/unknown tool|not found|404|agent_only/i.test(em)) {
        return self.call(secondary, payload);
      }
      if (/unexpected keyword argument.*message/i.test(em)) {
        var alt = mats && mats.length ? { text: msg, materials: mats } : { text: msg };
        return self.call(primary, alt);
      }
      throw err;
    });
  };

  Shell.prototype.send = function () {
    var self = this, E = this.el;
    var text = String(E.compose.value || '').trim();
    if (!text) return;
    if (!this.st.doc) { this.say('文書が開いていないので送信できません。先に開くか作ってください。', 'warn'); return; }
    var mats = this.st.pins.map(function (p) { return p.id; });
    E.sendBtn.disabled = true;
    var msg = text;
    if (typeof this.opts.beforeSend === 'function') {
      try { var t2 = this.opts.beforeSend(text); if (typeof t2 === 'string' && t2.trim()) msg = t2; }
      catch (e) { warn('beforeSend が例外を投げました（' + e + '）。元の文で送ります'); }
    }
    this.postChatMessage(msg, mats).then(function (r) {
      E.sendBtn.disabled = false;
      if (r && r.ok !== false) {
        E.compose.value = '';
        self.st.pins = [];
        self.paintPins();
        self.refresh(false);
      } else {
        self.say((r && r.message) || '送れませんでした。', 'warn');
      }
    }, function (e) {
      E.sendBtn.disabled = false;
      self.say('送れませんでした（' + e.message + '）。文は残しています。', 'err');
    });
  };

  Shell.prototype.cancelAgent = function () {
    var self = this;
    this.docs('cancel').then(function () { self.refresh(false); }, function (e) { self.say('キャンセルできません（' + e.message + '）', 'err'); });
  };

  // ---- 5.3 資料
  Shell.prototype.buildMaterials = function () {
    var self = this, E = this.el;
    E.drop = h('div', { class: 'drop-zone ms-drop', text: 'ここへファイルを落として資料に足す' });
    E.drop.addEventListener('dragover', function (e) { e.preventDefault(); E.drop.classList.add('over'); });
    E.drop.addEventListener('dragleave', function () { E.drop.classList.remove('over'); });
    E.drop.addEventListener('drop', function (e) {
      e.preventDefault();
      E.drop.classList.remove('over');
      self.attachFiles([].slice.call((e.dataTransfer && e.dataTransfer.files) || []), false);
    });
    var add = function (label, fn, title) { return h('button', { class: 'ms-btn sm', text: label, title: title, onclick: fn }); };
    E.matList = h('div', { class: 'ms-mat-list' });
    E.matHead = h('span', { text: '資料の一覧（0）' });
    if (this.layout === 'document' && typeof this.opts.left === 'function') E.leftApp = h('div', { class: 'ms-left-app' });
    else if (typeof this.opts.left === 'function') info('図の型の左はパレットです。left は使いません');
    return h('div', { class: 'ms-scroll ms-materials' }, [
      E.drop,
      h('div', { class: 'ms-add-row' }, [
        add('＋ ファイル', function () { self.addFile(); }, 'ファイルを選んで資料に足す'),
        add('＋ 貼る', function () { self.addText(); }, '文を貼って資料に足す'),
        add('＋ ワークスペース', function () { self.addWorkspace(); }, 'ワークスペース内のファイルを相対パスで資料に足す'),
        add('＋ フォルダ', function () { self.addFolder(); }, 'フォルダを選んで資料に足す'),
      ]),
      E.leftApp || null,
      h('div', { class: 'ms-sec-h ms-stack' }, [E.matHead, h('span', { text: '📌 = ピン留めして ' + this.agentLabel + ' に参照させる' })]),
      E.matList,
    ]);
  };

  Shell.prototype.materialTitle = function (id) {
    var m = this.st.materials.filter(function (x) { return x.id === id; })[0];
    return m ? m.title : id;
  };

  Shell.prototype.loadMaterials = function (tries) {
    var self = this, n = typeof tries === 'number' ? tries : 0;
    if (!this.st.doc) { this.st.materials = []; this.paintMaterials(); return Promise.resolve(); }
    return this.call('materials', { action: 'list' }).then(function (r) {
      if (r && r.ok) { self.st.materials = r.materials || []; self.paintMaterials(); }
      else if (r && r.code === 'no_doc') {
        if (n + 1 < MATERIALS_RETRY_MAX) {
          info('資料の一覧は開く途中で断られました（no_doc）。' + MATERIALS_RETRY_MS + 'ms 後に取り直します（' + (n + 1) + '/' + MATERIALS_RETRY_MAX + '）');
          setTimeout(function () { if (!self.stopped && self.st.doc) self.loadMaterials(n + 1); }, MATERIALS_RETRY_MS);
        } else warn('degraded: 資料の一覧が no_doc のまま続きます');
      }
      else if (r) self.say(r.message || '資料の一覧を読めません。', 'warn');
    }, function (e) { warn('資料の一覧を読めません（' + e.message + '）'); });
  };

  Shell.prototype.materialAct = function (args, okText) {
    var self = this;
    return this.call('materials', args).then(function (r) {
      if (!r || !r.ok) { self.say((r && r.message) || '資料を足せません。', 'warn'); return null; }
      if (okText) self.say(okText, 'ok');
      self.loadMaterials();
      return r;
    }, function (e) { self.say('資料の操作に失敗しました（' + e.message + '）', 'err'); return null; });
  };

  Shell.prototype.attachFiles = function (files, pinForMessage) {
    var self = this;
    files.forEach(function (f) {
      if (f.size > cfg.uploadMax) {
        self.say('「' + f.name + '」は大きすぎます（' + Math.round(f.size / 1048576) + 'MB・20MB まで）。「＋ ファイル」で選べば大きくても足せます。', 'warn');
        return;
      }
      var rd = new FileReader();
      rd.onload = function () {
        var data = String(rd.result || '').replace(/^data:[^,]*,/, '');
        self.materialAct({ action: 'add_upload', filename: f.name, data: data }).then(function (r) {
          if (r && r.material && pinForMessage) { self.st.pins.push({ id: r.material.id, title: r.material.title }); self.paintPins(); }
        });
      };
      rd.onerror = function () { self.say('「' + f.name + '」を読めません。', 'err'); };
      rd.readAsDataURL(f);
    });
  };

  Shell.prototype.addFile = function () {
    var self = this, cc = global.CompClient;
    var dlg = cc && cc.dialog ? cc.dialog('open', { multiple: true }) : Promise.resolve({ status: 'no_dialog' });
    dlg.then(function (r) {
      if (r.status === 'ok') (r.paths || [r.path]).forEach(function (p) { if (p) self.materialAct({ action: 'add_file', path: p }); });
      else if (r.status === 'no_dialog') self.el.fileInput.click();
      else if (r.status === 'error') self.say('ダイアログを出せません（' + r.message + '）', 'err');
    });
  };
  Shell.prototype.addFolder = function () {
    var self = this, cc = global.CompClient;
    var dlg = cc && cc.dialog ? cc.dialog('folder', {}) : Promise.resolve({ status: 'no_dialog' });
    dlg.then(function (r) {
      if (r.status === 'ok' && r.path) self.materialAct({ action: 'add_folder', path: r.path });
      else if (r.status === 'no_dialog') self.say('窓の外ではフォルダを選べません（アプリの窓から開いてください）。', 'warn');
      else if (r.status === 'error') self.say('ダイアログを出せません（' + r.message + '）', 'err');
    });
  };
  Shell.prototype.addText = function () {
    var self = this;
    this.ask('文を貼って資料に足す', [{ name: 'title', label: '題' }, { name: 'text', label: '本文', multiline: true }]).then(function (v) {
      if (v && v.text) self.materialAct({ action: 'add_text', text: v.text, title: v.title || '' });
    });
  };
  Shell.prototype.addWorkspace = function () {
    var self = this;
    this.ask('ワークスペース内のファイル', [{ name: 'path', label: '相対パス' }]).then(function (v) {
      if (v && v.path) self.materialAct({ action: 'add_workspace', path: v.path });
    });
  };

  // ---- 5.4 履歴
  Shell.prototype.buildHistory = function () {
    var E = this.el;
    E.histList = h('div', { class: 'ms-hist-list' });
    return h('div', { class: 'ms-scroll ms-history' }, [
      h('div', { class: 'ms-sec-h' }, [h('span', { text: '版の一覧' }), h('span', { text: '「この版を見る」は読み取りだけで盤に出します' })]),
      E.histList,
    ]);
  };

  Shell.prototype.loadHistory = function () {
    var self = this;
    if (!this.st.doc) { this.st.history = []; this.paintHistory(); return Promise.resolve(); }
    return this.docs('history').then(function (r) {
      if (r && r.ok) { self.st.history = r.history || []; self.histRev = self.st.fetched; self.paintHistory(); }
    }, function (e) { warn('履歴を読めません（' + e.message + '）'); });
  };

  Shell.prototype.viewRevision = function (rev) {
    var self = this;
    return this.docs('history', { revision: rev }).then(function (r) {
      if (!r || !r.ok || !r.view) { self.say((r && r.message) || 'その版を読めません。', 'warn'); return; }
      self.st.viewing = r.view.revision;
      self.renderBoard(r.view.board, [], { readonly: true, revision: r.view.revision, viewing: true });
      self.paintAll();
    }, function (e) { self.say('その版を読めません（' + e.message + '）', 'err'); });
  };

  Shell.prototype.leaveView = function () {
    if (this.st.viewing === null) return;
    this.st.viewing = null;
    this.st.dirty = true;
    this.flush();
    this.paintAll();
  };

  Shell.prototype.revert = function (rev) {
    var self = this;
    return this.docs('revert', { revision: rev }).then(function (r) {
      if (r && r.ok === false) self.say(r.code === 'stale' ? staleText(r, self.agentLabel) : (r.message || '戻せません。'), 'warn');
      self.st.viewing = null;
      self.refresh(true);
    }, function (e) { self.say('戻せません（' + e.message + '）', 'err'); });
  };

  Shell.prototype.undoRedo = function (action) {
    var self = this;
    if (!this.st.doc || this.st.doc.readonly || this.st.viewing !== null) return Promise.resolve();
    return this.docs(action).then(function (r) {
      if (r && r.ok === false) self.say(r.message || (action === 'undo' ? '取り消せません。' : 'やり直せません。'), 'warn');
      self.refresh(true);
    }, function (e) { self.say('操作できません（' + e.message + '）', 'err'); });
  };

  // ---- 5.5 文書のメニュー
  Shell.prototype.toggleMenu = function (on) {
    var m = this.el.menu, open = on === undefined ? m.hidden : !!on;
    if (open) this.paintMenu();
    m.hidden = !open;
  };

  Shell.prototype.paintMenu = function () {
    var self = this, m = this.el.menu, hasDoc = !!this.st.doc;
    clear(m);
    var item = function (label, sub, fn, opts) {
      var el = h('button', { class: 'ms-item' + (opts && opts.danger ? ' danger' : ''), role: 'menuitem',
        disabled: opts && opts.disabled, title: opts && opts.disabled ? opts.why : null,
        onclick: function (e) { e.stopPropagation(); self.toggleMenu(false); fn(); } }, [label, sub ? h('small', { text: sub }) : null]);
      m.appendChild(el);
    };
    var why = '文書が開いていません';
    item('新規…', '', function () { self.docNew(); });
    item('開く…', '住み家の文書', function () { self.docOpen(); });
    item('名前を変える…', '', function () { self.docRename(); }, { disabled: !hasDoc, why: why });
    m.appendChild(h('div', { class: 'ms-sep' }));
    item('取り込み…', 'ファイルから', function () { self.docImport(); });
    item('書き出し…', 'JSON', function () { self.docExport(); }, { disabled: !hasDoc, why: why });
    (this.opts.menu || []).forEach(function (it) {
      if (!it || !it.label || typeof it.run !== 'function') return;
      item(String(it.label), it.sub ? String(it.sub) : '', function () {
        try { it.run(); } catch (e) { warn('menu の「' + it.label + '」が例外を投げました（' + e + '）'); }
      }, { disabled: !!it.needsDoc && !hasDoc, why: why });
    });
    m.appendChild(h('div', { class: 'ms-sep' }));
    item('削除（住み家から外す）', '', function () { self.docDelete(); }, { danger: true, disabled: !hasDoc, why: why });
  };

  Shell.prototype.docResult = function (r, failText) {
    if (r && r.ok) { this.refresh(true); return true; }
    var msg = (r && r.message) || failText;
    if (r && r.code === 'exists' && r.suggested) msg += '（空いている名前: ' + r.suggested + '）';
    this.say(msg, 'warn');
    return false;
  };
  Shell.prototype.docNew = function () {
    var self = this;
    this.ask('新しい文書', [{ name: 'name', label: '名前' }]).then(function (v) {
      if (v && v.name) self.docs('new', { name: v.name }).then(function (r) { self.docResult(r, '作れません。'); }, function (e) { self.say(e.message, 'err'); });
    });
  };
  function docChoices(docs) {
    return (Array.isArray(docs) ? docs : []).filter(function (d) { return d && typeof d.name === 'string'; })
      .map(function (d) { return (typeof d.label === 'string' && d.label) ? { value: d.name, text: d.label } : d.name; });
  }

  Shell.prototype.docOpen = function () {
    var self = this;
    this.docs('list').then(function (r) {
      if (!r || !r.ok) { self.say((r && r.message) || '一覧を読めません。', 'warn'); return; }
      var names = docChoices(r.docs);
      if (!names.length) { self.say('住み家に文書がありません。「新規…」で作ってください。', 'warn'); return; }
      self.ask('文書を開く（' + homeLabel(r.home) + '）', [{ name: 'name', label: '文書', choices: names }]).then(function (v) {
        if (v && v.name) self.docs('open', { name: v.name }).then(function (x) { self.docResult(x, '開けません。'); }, function (e) { self.say(e.message, 'err'); });
      });
    }, function (e) { self.say('一覧を読めません（' + e.message + '）', 'err'); });
  };
  Shell.prototype.docRename = function () {
    var self = this;
    this.ask('名前を変える', [{ name: 'name', label: '新しい名前', value: this.st.doc ? this.st.doc.name : '' }]).then(function (v) {
      if (v && v.name) self.docs('rename', { name: v.name }).then(function (r) { self.docResult(r, '名前を変えられません。'); }, function (e) { self.say(e.message, 'err'); });
    });
  };
  Shell.prototype.docImport = function () {
    var self = this, cc = global.CompClient;
    (cc && cc.dialog ? cc.dialog('open', {}) : Promise.resolve({ status: 'no_dialog' })).then(function (r) {
      if (r.status === 'ok' && r.path) self.docs('import', { path: r.path }).then(function (x) { self.docResult(x, '取り込めません。'); }, function (e) { self.say(e.message, 'err'); });
      else if (r.status === 'no_dialog') self.say('窓の外ではファイルを選べません（アプリの窓から開いてください）。', 'warn');
    });
  };
  Shell.prototype.docExport = function () {
    var self = this, cc = global.CompClient;
    var name = (this.st.doc ? this.st.doc.name : 'doc') + '.json';
    (cc && cc.dialog ? cc.dialog('save', { save_filename: name }) : Promise.resolve({ status: 'no_dialog' })).then(function (r) {
      if (r.status === 'ok' && r.path) self.docs('export_json', { path: r.path }).then(function (x) {
        if (x && x.ok) self.say('書き出しました: ' + r.path, 'ok'); else self.say((x && x.message) || '書き出せません。', 'warn');
      }, function (e) { self.say(e.message, 'err'); });
      else if (r.status === 'no_dialog') self.say('窓の外では書き出し先を選べません（アプリの窓から開いてください）。', 'warn');
    });
  };
  Shell.prototype.docDelete = function () {
    var self = this, name = this.st.doc && this.st.doc.name;
    if (!name) return;
    this.ask('「' + name + '」を住み家から外しますか（写しは残ります）', []).then(function (v) {
      if (v) self.docs('delete', { name: name }).then(function (r) { self.docResult(r, '外せません。'); }, function (e) { self.say(e.message, 'err'); });
    });
  };

  Shell.prototype.ask = function (title, fields) {
    var self = this;
    return new Promise(function (resolve) {
      var inputs = {};
      var rows = fields.map(function (f) {
        var el;
        if (f.choices) {
          el = h('select', { class: 'ms-field-v' }, f.choices.map(function (c) {
            return (c && typeof c === 'object') ? h('option', { value: c.value, text: c.text }) : h('option', { value: c, text: c });
          }));
        } else if (f.multiline) {
          el = h('textarea', { class: 'ms-field-v', rows: '5' });
        } else {
          el = h('input', { class: 'ms-field-v', type: 'text' });
        }
        if (f.value) el.value = f.value;
        inputs[f.name] = el;
        return h('label', { class: 'ms-field' }, [h('span', { text: f.label }), el]);
      });
      var done = function (ok) {
        self.root.removeChild(back);
        if (!ok) { resolve(null); return; }
        var out = {};
        Object.keys(inputs).forEach(function (k) { out[k] = String(inputs[k].value || '').trim(); });
        resolve(out);
      };
      var okBtn = h('button', { class: 'ms-btn primary', text: 'OK', onclick: function () { done(true); } });
      var box = h('div', { class: 'ms-modal', role: 'dialog', 'aria-label': title }, [
        h('div', { class: 'ms-modal-title', text: title }),
      ].concat(rows).concat([h('div', { class: 'ms-modal-acts' }, [
        h('button', { class: 'ms-btn', text: 'やめる', onclick: function () { done(false); } }), okBtn,
      ])]));
      var back = h('div', { class: 'ms-backdrop' }, [box]);
      box.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') { e.preventDefault(); done(false); }
        else if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229 && e.target.tagName !== 'TEXTAREA') { e.preventDefault(); done(true); }
      });
      self.root.appendChild(back);
      var first = fields.length ? inputs[fields[0].name] : okBtn;
      try { first.focus(); } catch (e) { /* 見えていない */ }
    });
  };

  // ---- 5.6 区画の大きさ
  Shell.prototype.dragSize = function (handle, target, name, axis, fromRight) {
    var self = this;
    var saved = parseInt(store(this.key('size:' + name)) || '', 10);
    if (!(saved > 0)) { var dflt = this.opts.sizes && parseInt(this.opts.sizes[name], 10); if (dflt > 0) saved = dflt; }
    if (saved > 0) target.style[axis === 'x' ? 'width' : 'height'] = saved + 'px';
    handle.addEventListener('pointerdown', function (e) {
      e.preventDefault();
      var start = axis === 'x' ? e.clientX : e.clientY;
      var r = target.getBoundingClientRect();
      var base = axis === 'x' ? r.width : r.height;
      try { handle.setPointerCapture(e.pointerId); } catch (x) { /* 取れない環境 */ }
      var move = function (ev) {
        var d = (axis === 'x' ? ev.clientX : ev.clientY) - start;
        var size = Math.max(160, Math.round(base + ((axis === 'x' && fromRight) || axis === 'y' ? -d : d)));
        target.style[axis === 'x' ? 'width' : 'height'] = size + 'px';
      };
      var up = function () {
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', up);
        var rr = target.getBoundingClientRect();
        store(self.key('size:' + name), Math.round(axis === 'x' ? rr.width : rr.height));
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', up);
    });
  };

  Shell.prototype.showTab = function (id) {
    this.cur = id;
    var self = this;
    this.tabs.forEach(function (t) {
      var on = t.id === id;
      t.btn.classList.toggle('active', on);
      t.rb.classList.toggle('active', on);
      t.body.classList.toggle('active', on);
    });
    if (id === 'history') this.loadHistory();
    if (id === 'materials') this.loadMaterials();
    if (id === 'chat') { var m = self.el.messages; m.scrollTop = m.scrollHeight; this.clearUnreadChat(); }
  };

  Shell.prototype.onKey = function (e) {
    if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
    if (isEditable(e.target)) return;
    var k = String(e.key || '').toLowerCase();
    if (k === 'z' && !e.shiftKey) { e.preventDefault(); this.undoRedo('undo'); }
    else if (k === 'y' || (k === 'z' && e.shiftKey)) { e.preventDefault(); this.undoRedo('redo'); }
  };

  Shell.prototype.zoom = function (what) {
    var z = this.opts.zoom, fn = z && z[what];
    if (typeof fn === 'function') { try { fn(); } catch (e) { warn('拡大縮小が例外を投げました（' + e + '）'); } }
    this.paintZoom();
  };
  Shell.prototype.paintZoom = function () {
    var z = this.opts.zoom;
    if (!this.el.zoomLevel || !z || typeof z.level !== 'function') return;
    try { this.el.zoomLevel.textContent = Math.round(Number(z.level()) * 100) + '%'; } catch (e) { /* 出さない */ }
  };

  // ---- 選択同期
  Shell.prototype.setSelection = function (selection) {
    this.st.selection = selection === undefined ? null : selection;
    this.paintProps();
    var ids = extractSelectionIds(this.st.selection);
    var key = JSON.stringify(ids);
    if (key !== this.st.syncedSelectionKey) {
      this.st.syncedSelectionKey = key;
      if (this.st.doc && !this.stopped) {
        this.call('docs', { action: 'select', selection: ids }).catch(function () {
          /* 選択の通知失敗で UI 操作は止めない */
        });
      }
    }
  };

  // ---------------------------------------------------------------- 6. 読み直しの輪と描画
  Shell.prototype.start = function () {
    if (this.running) return;
    this.running = true;
    var gen = ++this.gen;
    var self = this;
    var loop = function () {
      if (!self.running || gen !== self.gen) return;
      var first = !self.readOnce;
      var args = { since_revision: first ? -1 : (self.st.doc ? self.st.fetched : 0), chat_since: self.st.chatSeq,
                   wait: first ? 0 : cfg.readWaitS };
      self.call('read', args).then(function (r) {
        self.readOnce = true;
        return self.absorb(r, false);
      }).then(function () {
        self.setConn('ok');
        setTimeout(loop, 0);
      }, function (e) {
        self.setConn('down', e && e.message);
        setTimeout(loop, cfg.readRetryMs);
      });
    };
    loop();
  };

  Shell.prototype.stop = function () { this.running = false; this.stopped = true; this.gen++; };

  Shell.prototype.refresh = function (force) {
    var self = this;
    return this.call('read', { since_revision: -1, chat_since: this.st.chatSeq, wait: 0 }).then(function (r) {
      return self.absorb(r, !!force);
    }, function (e) { self.setConn('down', e && e.message); });
  };

  Shell.prototype.absorb = function (r, force) {
    var self = this, st = this.st;
    if (!r || r.ok === false) {
      if (r) warn('読み直しが断られました（' + (r.code || '') + ' ' + (r.message || '') + '）');
      return Promise.resolve();
    }
    var oldId = st.doc ? st.doc.doc_id : null, newId = r.doc ? r.doc.doc_id : null;
    var switched = oldId !== newId;
    st.agent = r.agent || r.scribe || st.agent;
    st.presence = r.presence || st.presence;
    st.serverNotice = r.notice || null;
    if (switched) {
      st.doc = r.doc || null;
      st.viewing = null;
      st.history = [];
      st.materials = [];
      st.pins = [];
      st.syncedSelectionKey = '';
      st.latest = null; st.held = []; st.dirty = false; st.fetched = -1; st.shown = -1;
      this.resetChat();
      this.paintMaterials();
      this.paintHistory();
      if (!r.doc) {
        this.paintAll();
        return Promise.resolve();
      }
      return this.call('read', { since_revision: -1, chat_since: -1, wait: 0 }).then(function (full) {
        if (!full || full.ok === false || !full.doc || full.doc.doc_id !== newId) return self.absorb(full, true);
        st.doc = full.doc;
        st.agent = full.agent || full.scribe || st.agent;
        st.presence = full.presence || st.presence;
        self.addChat(full.chat);
        self.clearUnreadChat();
        self.offer(full.board, full.doc.revision, [], true);
        self.loadMaterials();
        if (self.cur === 'history') self.loadHistory();
        self.paintAll();
      });
    }
    st.doc = r.doc || null;
    this.addChat(r.chat);
    if (!r.doc) { this.paintAll(); return Promise.resolve(); }
    var rev = r.doc.revision;
    if (r.board !== undefined && r.board !== null) {
      this.offer(r.board, rev, r.changes || [], force);
    } else if (r.changes && r.changes.length) {
      var changes = r.changes;
      return this.call('read', { since_revision: -1, chat_since: st.chatSeq, wait: 0 }).then(function (full) {
        if (full && full.ok !== false && full.doc && full.doc.doc_id === newId) {
          st.doc = full.doc;
          st.agent = full.agent || full.scribe || st.agent;
          st.presence = full.presence || st.presence;
          self.addChat(full.chat);
          self.offer(full.board, full.doc.revision, changes, force);
        }
        self.paintAll();
      });
    } else if (force && st.latest) {
      this.offer(st.latest.board, st.latest.rev, [], true);
    }
    this.paintAll();
    return Promise.resolve();
  };

  Shell.prototype.offer = function (board, rev, changes, force) {
    var st = this.st;
    if (st.latest && rev < st.latest.rev && !force) return;
    if (st.latest && rev === st.latest.rev && !force && !(changes && changes.length)) return;
    st.latest = { board: board, rev: rev };
    st.fetched = Math.max(st.fetched, rev);
    if (force) st.fetched = rev;
    st.held = st.held.concat(changes || []);
    st.dirty = true;
    this.flush();
  };

  Shell.prototype.canRender = function () { return !this.st.busy && this.st.viewing === null; };

  Shell.prototype.flush = function () {
    var st = this.st;
    if (!st.dirty || !st.latest || !this.canRender()) return false;
    var changes = st.held;
    st.held = [];
    st.dirty = false;
    st.shown = st.latest.rev;
    this.renderBoard(st.latest.board, changes, { readonly: !!(st.doc && st.doc.readonly), revision: st.shown, viewing: false });
    var keys = othersKeys(changes, 'human');
    if (keys.length) this.highlight(keys);
    if (this.cur === 'history' && this.histRev !== st.fetched) this.loadHistory();
    this.paintAll();
    return true;
  };

  Shell.prototype.renderBoard = function (board, changes, opts) {
    var r = this.opts.render;
    opts.doc = this.st.doc;
    this.el.face.setAttribute('data-readonly', opts.readonly ? 'true' : 'false');
    if (typeof r !== 'function') return;
    try { r(this.el.face, board, changes, opts); } catch (e) { warn('render が例外を投げました（' + (e && e.stack || e) + '）'); }
    this.paintZoom();
  };

  Shell.prototype.highlight = function (keys) {
    var fn = this.opts.highlight, self = this;
    if (typeof fn !== 'function') return;
    try { fn(keys); } catch (e) { warn('highlight が例外を投げました（' + e + '）'); }
    if (this.hlTimer) clearTimeout(this.hlTimer);
    this.hlTimer = setTimeout(function () {
      self.hlTimer = null;
      try { fn([]); } catch (e) { warn('highlight([]) が例外を投げました（' + e + '）'); }
    }, cfg.highlightMs);
  };

  Shell.prototype.setBusy = function (on) {
    on = !!on;
    if (on === this.st.busy) return;
    this.st.busy = on;
    var self = this;
    this.docs(on ? 'busy' : 'idle').catch(function (e) { warn('手の途中の印を送れません（' + e.message + '）'); });
    if (!on) this.flush();
    self.paintTitle();
  };

  // ---- 書く
  Shell.prototype.write = function (ops, opts) {
    var st = this.st, self = this;
    if (!st.doc) return Promise.resolve({ ok: false, code: 'no_doc', message: '文書が開いていません。' });
    if (st.doc.readonly || st.viewing !== null) {
      var why = st.viewing !== null ? '過去の版を見ている間は書けません（「今の版に戻る」で戻ります）。' : '読み取りだけで開いています。';
      this.say(why, 'warn');
      this.refresh(true);
      return Promise.resolve({ ok: false, code: 'readonly', message: why });
    }
    var note = (opts && opts.note) || '';
    var list = Array.isArray(ops) ? ops : [ops];
    var p = this.queue.push({ build: function () { return { ops: list, base_revision: self.st.shown, note: note }; } });
    this.paintTitle();
    return p;
  };

  Shell.prototype.afterWrite = function (r) {
    if (!r || r.ok === false) {
      if (r && r.code === 'stale') this.say(staleText(r, this.agentLabel), 'warn');
      else if (r && r.code !== 'discarded') this.say((r && r.message) || '書けませんでした。', 'warn');
      this.refresh(true);
    } else if (r.failures && r.failures.length) {
      this.say(failuresText(r), 'warn');
      this.refresh(true);
    } else if (!r.applied) {
      this.refresh(true);
    }
    this.paintTitle();
  };

  // ---------------------------------------------------------------- 7. 描く（状態 → DOM）
  Shell.prototype.setConn = function (c, why) {
    if (this.st.conn === c && !why) return;
    this.st.conn = c;
    var E = this.el;
    E.connDot.className = 'status-dot ' + (c === 'ok' ? 'connected' : c === 'down' ? 'error' : 'connecting');
    E.connText.textContent = c === 'ok' ? 'つながっています' : c === 'down' ? 'つながりません（' + cfg.readRetryMs / 1000 + ' 秒後に読み直します）' : '読み込み中…';
    this.paintFold();
    if (c === 'down') warn('degraded: 読み直しが切れました（' + (why || '') + '）');
  };

  Shell.prototype.paintAll = function () {
    this.paintTitle();
    this.paintNotices();
    this.paintChatState();
    this.paintBoardChrome();
    this.paintPins();
  };

  Shell.prototype.paintTitle = function () {
    var st = this.st, E = this.el, doc = st.doc;
    if (typeof this.opts.onDoc === 'function') {
      try { this.opts.onDoc(doc); } catch (e) { warn('onDoc が例外を投げました（' + e + '）'); }
    }
    E.docName.textContent = doc ? doc.name : '（文書なし）';
    E.docName.title = doc ? doc.name : '';
    E.home.textContent = doc ? '🗂 ' + homeLabel(doc.home) : '';
    E.home.title = doc && doc.home ? '住み家: ' + (doc.home.kind === 'workspace' ? doc.home.folder : 'スクラッチパッド') : '';
    E.home.hidden = !doc;
    var unsent = this.queue.unsent();
    var s = saveLabel(doc, unsent);
    E.saveText.textContent = s.text;
    E.saveDot.className = 'status-dot ' + s.cls;
    E.saveDot.hidden = !s.text;
    E.save.setAttribute('data-state', unsent ? 'unsent' : (doc && doc.saved && doc.saved.ok === false ? 'error' : 'ok'));
    E.resend.hidden = E.discard.hidden = !unsent;

    this.paintFold();

    // タイトルバーの在席バッジ
    clear(E.presence);
    var self = this, pr = st.presence || {}, act = Array.isArray(pr.active) ? pr.active : [];
    var aiName = this.agentLabel;
    if (pr.agent_stopped) {
      E.presence.appendChild(h('span', { class: 'ms-pz agent stopped' }, [
        aiName + ' の編集を停止中',
        h('button', {
          class: 'ms-btn sm',
          text: '再開',
          title: aiName + ' の盤編集を再開します',
          onclick: function () { self.docs('resume_agent').catch(function (e) { self.say(e.message, 'err'); }); },
        }),
      ]));
    } else if (act.indexOf('agent') >= 0) {
      E.presence.appendChild(h('span', { class: 'ms-pz agent' }, [
        '✎ ' + aiName + ' が編集中',
        h('button', {
          class: 'ms-btn sm danger',
          text: '止める',
          title: aiName + ' の盤編集を停止します',
          onclick: function () { self.docs('stop_agent').catch(function (e) { self.say(e.message, 'err'); }); },
        }),
      ]));
    }
    if (pr.listening && !pr.agent_stopped) {
      E.presence.appendChild(h('span', { class: 'ms-pz listening', text: '🟢 ' + aiName + ' 同席中' }));
    }
    if (act.indexOf('human') >= 0) {
      E.presence.appendChild(h('span', { class: 'ms-pz human', text: '✎ 人が編集中' }));
    }

    this.tabs.forEach(function (t) { if (t.id === 'history' && t.n) t.n.textContent = doc ? String(doc.revision) : ''; });
    E.statusDoc.textContent = doc ? (homeLabel(doc.home) + '・rev ' + (st.shown >= 0 ? st.shown : doc.revision) + (st.busy ? '・手の途中（描き直しを待っています）' : '')) : '文書が開いていません';
  };

  Shell.prototype.paintNotices = function () {
    var st = this.st, E = this.el, self = this;
    var sn = st.serverNotice && st.serverNotice !== st.dismissed ? st.serverNotice : null;
    this.setNotice(E.nServer, sn, 'warn');
    this.setNotice(E.nLocal, this.local ? this.local.text : null, this.local ? this.local.kind : 'warn');
    this.setNotice(E.nReadonly, st.doc && st.doc.readonly ? '読み取りだけで開いています。盤の手の操作は止めています。' : null, 'warn', [
      { label: 'スクラッチパッドに保存', run: function () { self.docs('save_to_scratchpad').then(function (r) { self.docResult(r, '保存できません。'); }, function (e) { self.say(e.message, 'err'); }); } },
    ], false);
    this.setNotice(E.nViewing, st.viewing !== null ? 'rev ' + st.viewing + ' を読み取りだけで見ています。' : null, 'ok', [
      { label: '今の版に戻る', run: function () { self.leaveView(); } },
    ], false);
  };

  Shell.prototype.paintChatState = function () {
    var st = this.st, E = this.el, s = st.agent || {};
    var aiName = this.agentLabel;
    var isThinking = s.state === 'thinking';
    var isListening = !isThinking && !!(s.listening || s.state === 'listening');
    var isError = s.state === 'error';
    var text;
    if (!st.doc) {
      text = aiName + ': 文書が開いていません';
    } else if (isThinking) {
      text = '🟡 ' + aiName + ': 応答・編集中…' + (s.progress ? '（' + s.progress + '）' : '');
    } else if (isListening) {
      text = '🟢 ' + aiName + ': ライブ待受中（チャット送信で即応答）';
    } else if (isError) {
      text = '🔴 ' + aiName + ': エラー（会話の欄を確認してください）';
    } else {
      text = '⚪ ' + aiName + ': ターミナル待機（発言は記録され次のAI操作時に届きます' + (s.queued ? '・未読 ' + s.queued + ' 件' : '') + '）';
    }
    E.scribeText.textContent = text;
    E.scribeDot.className = 'status-dot ' + (!st.doc ? '' : isThinking ? 'connecting' : isListening ? 'connected' : isError ? 'error' : '');
    var cancellable = !!st.doc && (isThinking || isListening);
    E.scribeStop.hidden = !cancellable;
    E.scribeStop.textContent = isListening ? '待受解除' : 'キャンセル';
    E.stopBtn.style.display = isThinking ? 'inline-block' : 'none';
    var off = !st.doc;
    E.compose.disabled = off;
    E.sendBtn.disabled = off;
    E.attach.disabled = off;
    var why = off ? '文書が開いていません（「文書 ▾」から開くか作ってください）' : '';
    E.compose.title = E.sendBtn.title = why;
    E.attach.title = off ? why : '添付（資料に足して、この発言で参照する）';
    this.root.classList.toggle('ms-no-doc', off);
  };

  Shell.prototype.paintBoardChrome = function () {
    var st = this.st, E = this.el, doc = st.doc;
    E.empty.hidden = !!doc;
    E.rev.textContent = st.viewing !== null ? 'rev ' + st.viewing + '（見ているだけ）' : (st.shown >= 0 ? 'rev ' + st.shown : 'rev —');
    var off = !doc || doc.readonly || st.viewing !== null;
    E.undo.disabled = E.redo.disabled = off;
    var why = !doc ? '文書が開いていません' : doc.readonly ? '読み取りだけで開いています' : st.viewing !== null ? '過去の版を見ています' : '';
    E.undo.title = why || '取り消し（Ctrl+Z）';
    E.redo.title = why || 'やり直し（Ctrl+Y）';
    this.root.classList.toggle('ms-readonly', !!(doc && doc.readonly));
    this.root.classList.toggle('ms-viewing', st.viewing !== null);
  };

  Shell.prototype.paintMaterials = function () {
    var self = this, E = this.el, ms = this.st.materials;
    E.matHead.textContent = '資料の一覧（' + ms.length + '）';
    if (E.matCountL) E.matCountL.textContent = String(ms.length);
    this.tabs.forEach(function (t) { if (t.id === 'materials' && t.n) t.n.textContent = String(ms.length); });
    [].slice.call(this.root ? this.root.querySelectorAll('.ms-messages [data-mid]') : []).forEach(function (c) {
      c.textContent = '📌 ' + self.materialTitle(c.getAttribute('data-mid'));
    });
    clear(E.matList);
    if (!ms.length) E.matList.appendChild(h('div', { class: 'ms-empty-line', text: this.st.doc ? 'まだ資料はありません。' : '文書が開いていません。' }));
    ms.forEach(function (m) {
      var fixed = m.kind === 'expertise';
      var pin = h('button', { class: 'ms-pin' + (m.pinned ? ' on' : ''), text: '📌', disabled: fixed,
        title: fixed ? '作法は常時公開されます' : (m.pinned ? 'ピン留め中（押すと外す）' : 'ピン留めする'),
        onclick: function () { self.materialAct({ action: m.pinned ? 'unpin' : 'pin', material_id: m.id }); } });
      var who = m.added_by === 'agent' ? self.agentLabel : '人';
      var main = h('div', { class: 'ms-mat-main' }, [
        h('div', { class: 'ms-mat-meta' }, [h('span', { class: 'ms-chip ' + (KIND_CHIP[m.kind] || ''), text: KIND_LABEL[m.kind] || m.kind }),
          h('span', { class: 'ms-chip' + (m.added_by === 'agent' ? ' ext' : ''), text: who })]),
        h('div', { class: 'ms-mat-title', text: m.title || m.id, title: m.title || m.id }),
        m.note ? h('div', { class: 'ms-mat-note', text: m.note }) : null,
      ]);
      var rm = fixed ? null : h('button', { class: 'ms-btn sm', text: '外す', title: 'この文書の資料から外します',
        onclick: function () { self.materialAct({ action: 'remove', material_id: m.id }); } });
      E.matList.appendChild(h('div', { class: 'ms-mat', 'data-id': m.id }, [pin, main, h('div', { class: 'ms-mat-acts' }, [rm])]));
    });
  };

  Shell.prototype.paintHistory = function () {
    var self = this, E = this.el, hs = this.st.history, cur = this.st.doc ? this.st.doc.revision : -1;
    clear(E.histList);
    if (!hs.length) E.histList.appendChild(h('div', { class: 'ms-empty-line', text: this.st.doc ? '版はまだありません。' : '文書が開いていません。' }));
    hs.forEach(function (c) {
      var isCur = c.revision === cur, viewing = self.st.viewing === c.revision;
      var acts = [];
      if (!isCur) {
        acts.push(h('button', { class: 'ms-btn sm', text: viewing ? '見ています' : 'この版を見る', disabled: viewing, onclick: function () { self.viewRevision(c.revision); } }));
        acts.push(h('button', { class: 'ms-btn sm', text: 'この版に戻す', title: 'この版の中身に戻す版を新しく作ります（履歴は消えません）', onclick: function () { self.revert(c.revision); } }));
      }
      E.histList.appendChild(h('div', { class: 'ms-rev-row' + (isCur ? ' cur' : '') + (viewing ? ' viewing' : ''), 'data-rev': c.revision }, [
        h('div', { class: 'ms-rev-no', text: 'rev ' + c.revision }),
        h('div', { class: 'ms-rev-main' }, [isCur ? h('span', { class: 'ms-chip ok', text: '現在' }) : null, ' ' + (c.summary || ''),
          h('div', { class: 'ms-rev-who', text: whoLabel(c.by, self.agentLabel) + '・' + hhmm(c.at) })]),
        h('div', { class: 'ms-rev-acts' }, acts),
      ]));
    });
  };

  Shell.prototype.paintPins = function () {
    var self = this, E = this.el;
    clear(E.pins);
    this.st.pins.forEach(function (p, i) {
      E.pins.appendChild(h('span', { class: 'ms-chip pin' }, ['📌 ' + (p.title || p.id),
        h('button', { title: 'この発言から外す', text: '✕', onclick: function () { self.st.pins.splice(i, 1); self.paintPins(); } })]));
    });
    E.pins.hidden = !this.st.pins.length;
  };

  Shell.prototype.paintProps = function () {
    var E = this.el, insp = this.opts.inspector;
    if (!E.props) return;
    clear(E.props);
    if (typeof insp !== 'function' || this.st.selection === null || this.st.selection === undefined) {
      E.props.appendChild(h('div', { class: 'ms-empty-line', text: '盤で選ぶと、ここにプロパティが出ます。' }));
      return;
    }
    var host = h('div', { class: 'ms-props-host' });
    E.props.appendChild(host);
    try { insp(host, this.st.selection); } catch (e) { warn('inspector が例外を投げました（' + e + '）'); }
  };

  // ---------------------------------------------------------------- 8. 公開の口
  function mount(opts) {
    if (S) { warn('CompScribe.mount は 1 度だけです（2 度目は無視します）'); return Promise.resolve(global.CompScribe); }
    opts = opts || {};
    var cc = global.CompClient;
    var ready = cc && cc.ready ? Promise.resolve(cc.ready) : Promise.resolve(null);
    return ready.then(function (app) {
      if (!app) warn('degraded: /_sdk/app.json を読めません — 型・ツールの名前は mount の引数か既定で決めます');
      var shell = new Shell(opts, app || {});
      S = shell;
      var go = function () {
        shell.build(opts.root);
        var prob = app ? protocolProblem(app) : null;
        if (!cc || typeof cc.callTool !== 'function') {
          shell.say('CompClient がありません（キットが差し込まれていません）。ツールを呼べないので盤を読めません。', 'err');
          warn('degraded: CompClient がありません');
        } else if (!shell.prefix) {
          shell.say('共通のツール（_read・_write・_docs）が見つかりません。アプリが app.whiteboard(...) を呼んでいるか確かめてください。', 'err');
          warn('degraded: 共通のツールが見つかりません');
        } else {
          if (prob) { shell.say(prob, 'err'); warn('degraded: ' + prob); }
          shell.start();
        }
        return global.CompScribe;
      };
      if (document.body && document.readyState !== 'loading') return go();
      return new Promise(function (resolve) {
        document.addEventListener('DOMContentLoaded', function () { resolve(go()); }, { once: true });
      });
    });
  }

  function write(ops, opts) {
    if (!S || !S.root) return Promise.resolve({ ok: false, code: 'not_mounted', message: 'CompScribe.mount の前です。' });
    return S.write(ops, opts);
  }

  function busy(flag) {
    if (!S) return false;
    if (flag === undefined) return S.st.busy;
    S.setBusy(flag);
    return S.st.busy;
  }

  function select(selection) {
    if (!S) return;
    S.setSelection(selection);
  }

  function say(text, kind) {
    if (!S || !S.root) return;
    S.say(text, kind);
  }

  // サーバーの今の盤と会話を読み直す（送れていない変更は残す）
  function refresh() {
    if (!S || !S.root) return Promise.resolve();
    return Promise.resolve(S.refresh(false));
  }

  global.CompScribe = {
    PROTOCOL: PROTOCOL,
    HIGHLIGHT_TOKEN: HIGHLIGHT_TOKEN,
    mount: mount,
    write: write,
    busy: busy,
    select: select,
    say: say,
    refresh: refresh,
    _internals: {
      othersKeys: othersKeys, findPrefix: findPrefix, protocolProblem: protocolProblem, saveLabel: saveLabel,
      homeLabel: homeLabel, staleText: staleText, extractSelectionIds: extractSelectionIds,
      SendQueue: SendQueue, cfg: cfg, docChoices: docChoices,
      configure: function (o) { Object.keys(o || {}).forEach(function (k) { cfg[k] = o[k]; }); },
      shell: function () { return S; },
      reset: function () { if (S) { S.stop(); if (S.root && S.root.parentNode) S.root.parentNode.removeChild(S.root); } S = null; },
    },
  };
})(typeof window !== 'undefined' ? window : globalThis);
