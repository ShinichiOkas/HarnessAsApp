/* ============================================================================
 * comp-theme.js — スタンドアロン・オフライン テーマ管理（UI キット base 群）
 *
 * 外部サーバーには接続せず、localStorage('comp-theme') と OS の
 * prefers-color-scheme: dark に追随してライト／ダークを切り替える。
 *
 * API (window.CompTheme):
 *   CompTheme.set('light' | 'dark' | 'auto')
 *   CompTheme.toggle()     // 現在の実効テーマを反転（'light' <-> 'dark'）して保存
 *   CompTheme.mode()       // 設定値 ('light' | 'dark' | 'auto')
 *   CompTheme.effective()  // 実効テーマ ('light' | 'dark')
 *   CompTheme.onChange(fn) // fn(effective, mode) -> unsubscribe()
 * ============================================================================ */
(function (global) {
  'use strict';

  var STORAGE_KEY = 'comp-theme';
  var VALID_MODES = { light: true, dark: true, auto: true };
  var listeners = [];

  function readStoredMode() {
    try {
      var v = global.localStorage && global.localStorage.getItem(STORAGE_KEY);
      if (v && VALID_MODES[v]) return v;
    } catch (e) { /* localStorage 不可環境 */ }
    return 'auto';
  }

  function writeStoredMode(mode) {
    try {
      if (global.localStorage) global.localStorage.setItem(STORAGE_KEY, mode);
    } catch (e) { /* localStorage 不可環境 */ }
  }

  var mql = null;
  try {
    if (typeof global.matchMedia === 'function') {
      mql = global.matchMedia('(prefers-color-scheme: dark)');
    }
  } catch (e) { mql = null; }

  function systemPrefersDark() {
    return !!(mql && mql.matches);
  }

  var currentMode = readStoredMode();
  var currentEffective = 'light';

  function resolveEffective(mode) {
    if (mode === 'dark') return 'dark';
    if (mode === 'light') return 'light';
    return systemPrefersDark() ? 'dark' : 'light';
  }

  function ensureStyleMarker() {
    if (!global.document) return null;
    var head = global.document.head || global.document.getElementsByTagName('head')[0];
    if (!head) return null;
    var el = global.document.getElementById('themeVars');
    if (!el) {
      el = global.document.createElement('style');
      el.id = 'themeVars';
      head.appendChild(el);
    }
    return el;
  }

  function syncBodyAttr() {
    if (!global.document || !global.document.body) return;
    global.document.body.dataset.theme = currentEffective;
    global.document.body.dataset.themeMode = currentMode;
  }

  function apply(notify) {
    var nextEff = resolveEffective(currentMode);
    var changed = nextEff !== currentEffective;
    currentEffective = nextEff;

    if (global.document && global.document.documentElement) {
      global.document.documentElement.dataset.theme = currentEffective;
      global.document.documentElement.dataset.themeMode = currentMode;
    }
    var varsEl = ensureStyleMarker();
    if (varsEl) {
      // MutationObserver（CompCanvasKit.onThemeChange 等）が #themeVars の変化でも検知できるようにする
      varsEl.textContent = '/* comp-theme: ' + currentEffective + ' (' + currentMode + ') */';
    }
    syncBodyAttr();

    if (notify && changed) {
      for (var i = 0; i < listeners.length; i++) {
        try { listeners[i](currentEffective, currentMode); } catch (e) { /* 個別の例外は握りつぶす */ }
      }
      try {
        if (typeof global.CustomEvent === 'function' && typeof global.dispatchEvent === 'function') {
          global.dispatchEvent(new global.CustomEvent('comp-theme-change', {
            detail: { theme: currentEffective, mode: currentMode }
          }));
        }
      } catch (e) { /* CustomEvent 非対応 */ }
    }
    return currentEffective;
  }

  function set(mode) {
    var m = VALID_MODES[mode] ? mode : 'auto';
    currentMode = m;
    writeStoredMode(m);
    return apply(true);
  }

  function toggle() {
    var next = currentEffective === 'dark' ? 'light' : 'dark';
    return set(next);
  }

  function onChange(fn) {
    if (typeof fn !== 'function') return function () {};
    listeners.push(fn);
    return function () {
      var idx = listeners.indexOf(fn);
      if (idx >= 0) listeners.splice(idx, 1);
    };
  }

  if (mql) {
    var onMedia = function () {
      if (currentMode === 'auto') apply(true);
    };
    if (typeof mql.addEventListener === 'function') mql.addEventListener('change', onMedia);
    else if (typeof mql.addListener === 'function') mql.addListener(onMedia);
  }

  if (global.document) {
    if (global.document.readyState === 'loading') {
      global.document.addEventListener('DOMContentLoaded', syncBodyAttr, { once: true });
    }
  }

  // スクリプト読込直後に適用（フラッシュ防止）
  apply(false);

  global.CompTheme = {
    set: set,
    toggle: toggle,
    mode: function () { return currentMode; },
    effective: function () { return currentEffective; },
    get: function () { return currentEffective; },
    onChange: onChange,
  };
})(typeof window !== 'undefined' ? window : globalThis);
