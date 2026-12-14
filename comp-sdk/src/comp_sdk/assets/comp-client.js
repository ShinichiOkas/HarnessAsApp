/* ============================================================================
 * comp-client.js — comp-sdk フロントエンド起動部・クライアント橋（UI キット base 群）
 *
 * SDK がアプリの .html の <head> 先頭へ comp-tokens.css → comp-components.css →
 * comp-theme.js → このファイルの順に注入する（comp-kit.json）。
 *
 * やること:
 *   1. 同一オリジンの GET /_sdk/app.json を読む（id・label・tools 等）
 *   2. document.body.dataset.compApp = app.id
 *   3. <meta name="comp-csrf-token" content="..."> から CSRF トークンを読み取り、
 *      POST /api/tools/<name> 呼び出し時に必ずヘッダ X-Comp-Token: <token> を付与する
 *   4. CompClient.callTool(name, args) —— アプリのツールを人（GUI）として呼ぶ
 *   5. CompClient.dialog(kind, options) —— pywebview.api.dialog 橋（窓外では {status: 'no_dialog'}）
 *   6. CompClient.appInfo() —— いまの /_sdk/app.json を取り直す
 *   7. CompClient.window.{state,setOnTop,hide,setExtent,setShape,reveal,onVisibility}
 * ============================================================================ */
(function (global) {
  'use strict';

  var LOG_PREFIX = '[comp-client]';
  var CSRF_META_NAME = 'comp-csrf-token';
  var CSRF_HEADER = 'X-Comp-Token';
  var fallbackToken = '';

  function info(msg) {
    try { console.info(LOG_PREFIX + ' ' + msg); } catch (e) { /* console が無い */ }
  }

  function whenBody() {
    return new Promise(function (resolve) {
      if (global.document && global.document.body && global.document.readyState !== 'loading') {
        resolve(global.document.body);
        return;
      }
      if (!global.document) { resolve(null); return; }
      global.document.addEventListener('DOMContentLoaded', function () {
        resolve(global.document.body);
      }, { once: true });
    });
  }

  function csrfToken() {
    if (global.document && typeof global.document.querySelector === 'function') {
      var meta = global.document.querySelector('meta[name="' + CSRF_META_NAME + '"]');
      if (meta) {
        var c = meta.getAttribute('content');
        if (typeof c === 'string' && c.length > 0) return c;
      }
    }
    return fallbackToken;
  }

  var ready = fetch('/_sdk/app.json', { cache: 'no-store' })
    .then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    })
    .then(function (app) {
      app = app || {};
      if (typeof app.csrf_token === 'string' && app.csrf_token && !fallbackToken) {
        fallbackToken = app.csrf_token;
      }
      return whenBody().then(function (body) {
        if (app.id && body) body.dataset.compApp = String(app.id);
        return app;
      });
    })
    .catch(function (e) {
      info('/_sdk/app.json を読めません（' + (e && e.message ? e.message : e) + '）— 素の見た目で動きます');
      return null;
    });

  function appInfo() {
    return fetch('/_sdk/app.json', { cache: 'no-store' })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (app) {
        if (app && typeof app.csrf_token === 'string' && app.csrf_token && !fallbackToken) {
          fallbackToken = app.csrf_token;
        }
        return app;
      })
      .catch(function (e) {
        info('/_sdk/app.json を取り直せません（' + (e && e.message ? e.message : e) + '）');
        return null;
      });
  }

  function callTool(name, args) {
    var headers = { 'Content-Type': 'application/json' };
    headers[CSRF_HEADER] = csrfToken();
    return fetch('/api/tools/' + encodeURIComponent(name), {
      method: 'POST',
      headers: headers,
      body: JSON.stringify(args || {}),
    })
      .then(function (r) {
        return r.json()
          .then(function (d) { return { httpOk: r.ok, status: r.status, data: d }; })
          .catch(function () { return { httpOk: false, status: r.status, data: { ok: false, error: 'HTTP ' + r.status } }; });
      })
      .then(function (res) {
        var d = res.data;
        if (d && typeof d === 'object') {
          if (d.ok === true && Object.prototype.hasOwnProperty.call(d, 'result')) {
            return d.result;
          }
          if (!res.httpOk) {
            throw new Error((d.error || d.message) || ('HTTP ' + res.status));
          }
          if (d.ok === false && typeof d.error === 'string' && !Object.prototype.hasOwnProperty.call(d, 'code')) {
            throw new Error(d.error || 'tool call failed');
          }
          return d;
        }
        if (res.httpOk) return d;
        throw new Error('tool call failed');
      });
  }

  var BRIDGE_WAIT_MS = 3000;
  function bridge(method) {
    var pv = global.pywebview;
    method = method || 'dialog';
    return pv && pv.api && typeof pv.api[method] === 'function' ? pv.api : null;
  }
  function waitBridge(method) {
    if (bridge(method)) return Promise.resolve(bridge(method));
    if (!global.pywebview) return Promise.resolve(null);
    return new Promise(function (resolve) {
      var done = false;
      function finish() { if (!done) { done = true; resolve(bridge(method)); } }
      global.addEventListener('pywebviewready', finish, { once: true });
      setTimeout(finish, BRIDGE_WAIT_MS);
    });
  }
  function dialog(kind, options) {
    return waitBridge('dialog').then(function (api) {
      if (!api) {
        info('ダイアログを出せません（窓の外）— no_dialog');
        return { status: 'no_dialog' };
      }
      return Promise.resolve(api.dialog(String(kind || ''), options || {})).then(function (res) {
        return res && typeof res === 'object' && res.status ? res : { status: 'error', message: 'no result' };
      }, function (e) {
        return { status: 'error', message: String((e && e.message) || e) };
      });
    });
  }

  function callWindow(method, args) {
    return waitBridge(method).then(function (api) {
      if (!api) {
        info('窓の操作ができません（窓の外）— no_window（' + method + '）');
        return { status: 'no_window' };
      }
      return Promise.resolve(api[method].apply(api, args)).then(function (res) {
        return res && typeof res === 'object' && res.status ? res : { status: 'error', message: 'no result' };
      }, function (e) {
        return { status: 'error', message: String((e && e.message) || e) };
      });
    }).catch(function (e) {
      return { status: 'error', message: String((e && e.message) || e) };
    });
  }

  function onVisibility(fn) {
    if (typeof fn !== 'function') return function () {};
    function handler(ev) {
      var d = ev && ev.detail;
      try { fn(!!(d && d.visible), ev); } catch (e) {
        info('onVisibility の購読が例外を投げました（' + ((e && e.message) || e) + '）');
      }
    }
    global.addEventListener('comp-window-visibility', handler);
    return function () { global.removeEventListener('comp-window-visibility', handler); };
  }

  var windowApi = {
    state: function () { return callWindow('window_state', []); },
    setOnTop: function (on) { return callWindow('window_set_on_top', [!!on]); },
    hide: function () { return callWindow('window_hide', []); },
    setExtent: function (ext) {
      var e = ext || {};
      var n = function (v) { return v === undefined || v === null ? 0 : v; };
      return callWindow('window_set_extent', [n(e.left), n(e.top), n(e.right), n(e.bottom)]);
    },
    setShape: function (rects) { return callWindow('window_set_shape', [Array.isArray(rects) ? rects : null]); },
    reveal: function () { return callWindow('window_reveal', []); },
    onVisibility: onVisibility,
  };

  // app.serve_data(name, ...) で公開したファイルの URL。version を変えるとブラウザのキャッシュを避ける
  function dataUrl(name, path, version) {
    var rel = String(path || '').replace(/\\/g, '/').replace(/^\/+/, '').split('/').map(encodeURIComponent).join('/');
    var tail = version === undefined || version === null || version === '' ? '' : '?v=' + encodeURIComponent(version);
    return '/_sdk/data/' + encodeURIComponent(name) + '/' + rel + tail;
  }

  global.CompClient = {
    ready: ready,
    appInfo: appInfo,
    callTool: callTool,
    dataUrl: dataUrl,
    csrfToken: csrfToken,
    dialog: dialog,
    window: windowApi,
  };
})(typeof window !== 'undefined' ? window : globalThis);
