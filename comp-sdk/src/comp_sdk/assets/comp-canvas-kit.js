/* ============================================================================
 * comp-canvas-kit.js — キャンバス型コンパニオンの共有部品（UI キット canvas 群）
 *
 * 操作規則・右クリックメニュー・ロック表示・ツールバーの畳み・描画規格の定数・
 * データ色表・線の形の既定を 1 か所に置く。アプリはアダプタを渡す。
 *
 * 構成:
 *   1. 定数・データ色表（直値カラーは DATA_COLORS の中だけに許す）
 *   2. 純関数（effectiveLineShape / clampZoom / nextZoom / handleHitRadius / hitHandle /
 *             placeMenu / decideToolbar / menuOwner / menuItemState / isEditableTarget /
 *             isThemeMutation / step）
 *   3. DOM の取り付け口（attach / openMenu / closeMenu / attachToolbarCollapse / onThemeChange）
 * ============================================================================ */
(function (root) {
  'use strict';

  var LOG_PREFIX = '[comp-canvas-kit]';

  // ---------------------------------------------------------------- 1. 定数

  var C = Object.freeze({
    DRAG_THRESHOLD_PX: 4,
    ZOOM_MIN: 0.35,
    ZOOM_MAX: 2.5,
    ZOOM_STEP: 1.15,
    GRID: 24,
    NODE_RADIUS: 8,
    CARD_RADIUS: 10,
    NAME_FONT_PX: 12,
    NAME_FONT_WEIGHT: 400,
    SUB_FONT_PX: 10,
    CARD_TITLE_FONT_PX: 14,
    CARD_TITLE_FONT_WEIGHT: 600,
    CARD_BODY_FONT_PX: 12,
    SELECTED_NODE_BORDER: 2,
    SELECTED_EDGE_EXTRA: 1.5,
    EDGE_WIDTH: 2,
    EDGE_LABEL_FONT_PX: 11,
    RUBBER_WIDTH: 1.5,
    HANDLE_RADIUS: 4.5,
    HANDLE_BORDER: 1.2,
    HANDLE_HIT_PX: 8,
    KIND_BORDER_WIDTH: 1.5,
    NODE_BORDER_WIDTH: 1.5,
    MENU_EDGE_MARGIN: 4,
    TOOLBAR_RESTORE_MARGIN_PX: 24,
    WHEEL_LINE_PX: 16,
  });

  /** データ色表。直値カラーはこの表だけに許す。保存 JSON に載る色とその既定値。 */
  var DATA_COLORS = Object.freeze({
    TYPE_BORDER: Object.freeze({
      concept: '#94a3b8',
      actor: '#93c5fd',
      event: '#fca5a5',
      interface: '#22d3ee',
      boundary: '#fbbf24',
      control: '#a78bfa',
      entity: '#34d399',
      usecase: '#fb923c',
      component: '#38bdf8',
      artifact: '#a3e635',
      node: '#e879f9',
      signal: '#fb7185',
      class: '#818cf8',
    }),
    DEFAULT_BORDER: '#cbd5e1',
    NODE_BACKGROUND: '#ffffff',
    NODE_TEXT: '#1e293b',
    EDGE: '#94a3b8',
    FLOW_KIND_BORDER: Object.freeze({
      agent: '#a78bfa',
      llm: '#38bdf8',
      other: '#94a3b8',
    }),
  });

  var LINE_SHAPES = Object.freeze(['curve', 'straight']);
  var DEFAULT_LINE_SHAPE = 'curve';

  var MENU_LABELS = Object.freeze({
    deleteNode: 'このノードを消す',
    deleteEdge: 'この線を消す',
  });

  var DEFAULT_LOCK_REASON = 'いまは編集できません';

  // ---------------------------------------------------------------- 2. 純関数

  function effectiveLineShape(value) {
    return value === 'straight' ? 'straight' : DEFAULT_LINE_SHAPE;
  }

  function isKnownLineShape(value) {
    return LINE_SHAPES.indexOf(value) >= 0;
  }

  function clampZoom(z) {
    var n = Number(z);
    if (!isFinite(n)) return 1;
    n = Math.round(n * 100) / 100;
    return Math.min(C.ZOOM_MAX, Math.max(C.ZOOM_MIN, n));
  }

  function nextZoom(current, direction) {
    var cur = Number(current) || 1;
    if (direction > 0) return clampZoom(cur * C.ZOOM_STEP);
    if (direction < 0) return clampZoom(cur / C.ZOOM_STEP);
    return clampZoom(cur);
  }

  function wheelDeltaPx(delta, mode, viewSize) {
    var d = Number(delta) || 0;
    if (mode === 1) return d * C.WHEEL_LINE_PX;
    if (mode === 2) {
      var v = Number(viewSize);
      return d * (v > 0 ? v : 0);
    }
    return d;
  }

  function handleHitRadius(scale) {
    var s = Number(scale);
    if (!(s > 0)) s = 1;
    return Math.max(C.HANDLE_RADIUS, C.HANDLE_HIT_PX / s);
  }

  function hitHandle(points, x, y, scale) {
    if (!points || !points.length) return -1;
    var r = handleHitRadius(scale);
    var best = -1;
    var bestD = Infinity;
    for (var i = 0; i < points.length; i++) {
      var p = points[i];
      if (!p || !isFinite(p.x) || !isFinite(p.y)) continue;
      var d = Math.sqrt((p.x - x) * (p.x - x) + (p.y - y) * (p.y - y));
      if (d <= r && d < bestD) { best = i; bestD = d; }
    }
    return best;
  }

  function placeMenu(x, y, width, height, viewWidth, viewHeight) {
    var m = C.MENU_EDGE_MARGIN;
    var left = x;
    var top = y;
    if (left + width > viewWidth - m) left = viewWidth - m - width;
    if (top + height > viewHeight - m) top = viewHeight - m - height;
    if (left < m) left = m;
    if (top < m) top = m;
    return { left: left, top: top };
  }

  function decideToolbar(m) {
    var left = Math.max(0, Number(m.leftWidth) || 0);
    var right = Math.max(0, Number(m.rightWidth) || 0);
    var more = Math.max(0, Number(m.moreWidth) || 0);
    var gap = Math.max(0, Number(m.gap) || 0);
    var area = Math.max(0, Number(m.areaWidth) || 0);
    var wasCollapsed = !!m.collapsed;
    if (right <= 0) return { collapsed: false, overflow: left > area };
    var expanded = left + gap + right;
    var collapsed = wasCollapsed
      ? area < expanded + C.TOOLBAR_RESTORE_MARGIN_PX
      : expanded > area;
    if (!collapsed) return { collapsed: false, overflow: false };
    return { collapsed: true, overflow: left + gap + more > area };
  }

  function normalizeTarget(t) {
    if (!t || typeof t !== 'object') return { kind: 'background' };
    var k = t.kind;
    if (k !== 'handle' && k !== 'node' && k !== 'edge' && k !== 'background') {
      return { kind: 'background' };
    }
    return t;
  }

  function menuOwner(target) {
    var t = normalizeTarget(target);
    if (t.kind !== 'handle') return t;
    var owner = t.owner === 'edge' || t.owner === 'node' ? t.owner
      : (t.end !== undefined && t.end !== null ? 'edge' : 'node');
    return { kind: owner, id: t.id };
  }

  function menuItemState(item, locked, lockReason) {
    var disabled = !!(item && (item.disabled || (locked && item.edit)));
    var title = item && item.title ? String(item.title) : '';
    if (locked && item && item.edit) title = lockReason || DEFAULT_LOCK_REASON;
    return { disabled: disabled, title: title };
  }

  function isEditableTarget(el) {
    if (!el) return false;
    if (el.isContentEditable) return true;
    var tag = String(el.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
  }

  function isThemeMutation(rec) {
    if (!rec) return false;
    var ids = { themeVars: 1, themeCss: 1 };
    function hit(node) {
      for (var n = node; n; n = n.parentNode) {
        if (n.id && ids[n.id]) return true;
      }
      return false;
    }
    if (rec.type === 'attributes') return rec.attributeName === 'data-theme';
    if (hit(rec.target)) return true;
    var lists = [rec.addedNodes, rec.removedNodes];
    for (var i = 0; i < lists.length; i++) {
      var l = lists[i];
      if (!l) continue;
      for (var j = 0; j < l.length; j++) {
        if (l[j] && l[j].id && ids[l[j].id]) return true;
      }
    }
    return false;
  }

  function initialState() {
    return { g: null, menuOpen: false };
  }

  function eff(type, fields) {
    var o = { type: type };
    if (fields) for (var k in fields) if (Object.prototype.hasOwnProperty.call(fields, k)) o[k] = fields[k];
    return o;
  }

  function step(state, ev, ctx) {
    var s = state || initialState();
    var c = ctx || {};
    var out = [];
    var g = s.g;
    var menuOpen = s.menuOpen;
    var th = C.DRAG_THRESHOLD_PX;

    function closeMenuIfOpen() {
      if (menuOpen) { out.push(eff('closeMenu')); menuOpen = false; }
    }

    switch (ev && ev.type) {
      case 'down': {
        closeMenuIfOpen();
        if (g) break;
        if (ev.button !== 0 && ev.button !== 2) break;
        g = { button: ev.button, target: normalizeTarget(ev.target),
              x0: ev.x, y0: ev.y, lx: ev.x, ly: ev.y, mode: 'press' };
        break;
      }
      case 'move': {
        if (!g) break;
        var dx0 = ev.x - g.x0;
        var dy0 = ev.y - g.y0;
        if (g.mode === 'press' && Math.sqrt(dx0 * dx0 + dy0 * dy0) >= th) {
          if (g.button === 2) {
            if (g.target.kind === 'background') {
              g = assign(g, { mode: 'pan' });
              out.push(eff('panStart'));
              out.push(eff('panBy', { dx: dx0, dy: dy0 }));
            } else {
              g = assign(g, { mode: 'void' });
            }
          } else if (g.target.kind === 'node') {
            if (c.locked) {
              g = assign(g, { mode: 'void' });
              out.push(eff('refused'));
            } else {
              g = assign(g, { mode: 'drag' });
              out.push(eff('select', { target: g.target }));
              out.push(eff('dragStart', { target: g.target }));
              out.push(eff('dragMove', { target: g.target, dx: dx0, dy: dy0 }));
            }
          } else {
            g = assign(g, { mode: 'void' });
          }
        } else if (g.mode === 'pan') {
          out.push(eff('panBy', { dx: ev.x - g.lx, dy: ev.y - g.ly }));
        } else if (g.mode === 'drag') {
          out.push(eff('dragMove', { target: g.target, dx: dx0, dy: dy0 }));
        }
        g = assign(g, { lx: ev.x, ly: ev.y });
        break;
      }
      case 'up': {
        if (!g) break;
        if (ev.button !== undefined && ev.button !== g.button) break;
        var t = g.target;
        if (g.mode === 'press') {
          if (g.button === 2) {
            if (t.kind !== 'background') {
              var owner = menuOwner(t);
              out.push(eff('select', { target: owner }));
              out.push(eff('openMenu', { target: owner, x: ev.x, y: ev.y }));
              menuOpen = true;
            }
          } else if (t.kind === 'handle') {
            out.push(c.locked ? eff('refused') : eff('handle', { target: t }));
          } else if (t.kind === 'node') {
            if (c.pending) {
              out.push(c.locked ? eff('refused') : eff('connectTo', { target: t }));
            } else {
              out.push(eff('select', { target: t }));
            }
          } else if (t.kind === 'edge') {
            if (c.pending) out.push(eff('cancel'));
            out.push(eff('select', { target: t }));
          } else {
            out.push(eff('clearSelection'));
            out.push(eff('cancel'));
          }
        } else if (g.mode === 'pan') {
          out.push(eff('panEnd'));
        } else if (g.mode === 'drag') {
          out.push(eff('dragEnd', { target: t, cancelled: false }));
        } else if (g.mode === 'void' && g.button === 0 && t.kind === 'background') {
          out.push(eff('clearSelection'));
          out.push(eff('cancel'));
        }
        g = null;
        break;
      }
      case 'cancel': {
        closeMenuIfOpen();
        if (g && g.mode === 'pan') out.push(eff('panEnd'));
        if (g && g.mode === 'drag') out.push(eff('dragEnd', { target: g.target, cancelled: true }));
        g = null;
        break;
      }
      case 'wheel': {
        closeMenuIfOpen();
        var rawY = Number(ev.deltaY) || 0;
        var rawX = Number(ev.deltaX) || 0;
        var mode = ev.deltaMode || 0;
        var dY = wheelDeltaPx(ev.deltaY, mode, ev.viewHeight);
        var dX = wheelDeltaPx(ev.deltaX, mode, ev.viewWidth);
        if (ev.ctrl) {
          if (rawY < 0) out.push(eff('zoom', { factor: C.ZOOM_STEP }));
          else if (rawY > 0) out.push(eff('zoom', { factor: 1 / C.ZOOM_STEP }));
        } else if (ev.shift) {
          var h = rawX !== 0 ? dX : dY;
          if (h !== 0) out.push(eff('scroll', { dx: h, dy: 0 }));
        } else if (dX !== 0 || dY !== 0) {
          out.push(eff('scroll', { dx: dX, dy: dY }));
        }
        break;
      }
      case 'key': {
        if (ev.key === 'Delete') {
          if (ev.inEditable || !c.hasSelection) break;
          out.push(c.locked ? eff('refused') : eff('delete'));
        } else if (ev.key === 'Escape') {
          closeMenuIfOpen();
          out.push(eff('cancel'));
        }
        break;
      }
      default:
        break;
    }
    return { state: { g: g, menuOpen: menuOpen }, effects: out };
  }

  function assign(a, b) {
    var o = {};
    var k;
    for (k in a) if (Object.prototype.hasOwnProperty.call(a, k)) o[k] = a[k];
    for (k in b) if (Object.prototype.hasOwnProperty.call(b, k)) o[k] = b[k];
    return o;
  }

  // ---------------------------------------------------------------- 3. DOM の取り付け口

  var hasDom = typeof document !== 'undefined' && !!document.createElement;

  var KIT_CSS = [
    '/* comp-canvas-kit: .ctx-menu */',
    '.ctx-menu { position: fixed; display: none; background: var(--bubble-ai); color: var(--ink);',
    '  border: 1px solid var(--line-strong); border-radius: 8px; box-shadow: var(--shadow-pop);',
    '  z-index: 500; font-family: var(--font-body); font-size: 12px; min-width: 160px; padding: 4px 0; }',
    '.ctx-menu.open { display: block; }',
    '.ctx-menu-item { padding: 6px 14px; cursor: pointer; color: var(--ink); }',
    '.ctx-menu-item:hover { background: var(--accent-soft); color: var(--accent); }',
    '.ctx-menu-item.disabled { opacity: .5; cursor: not-allowed; }',
    '.ctx-menu-item.disabled:hover { background: transparent; color: var(--ink); }',
    '.ctx-menu-sep { height: 1px; background: var(--line); margin: 3px 0; }',
    '.ctx-menu-label { padding: 4px 14px 2px; font-size: 10px; font-weight: 700; color: var(--muted);',
    '  text-transform: uppercase; letter-spacing: .06em; }',
    '.ctx-menu-row { display: flex; align-items: center; }',
    '.ctx-menu-value { flex: 1; text-align: center; padding: 6px 4px; color: var(--ink); }',
    '.comp-canvas-panning, .comp-canvas-panning * { cursor: grabbing !important; }',
  ].join('\n');

  function injectCss() {
    if (!hasDom || document.getElementById('compCanvasKitCss')) return;
    var head = document.head || document.getElementsByTagName('head')[0];
    if (!head) return;
    var st = document.createElement('style');
    st.id = 'compCanvasKitCss';
    st.textContent = KIT_CSS;
    head.insertBefore(st, head.firstChild);
  }

  var warnedOnce = {};
  function logOnce(key, msg) {
    if (warnedOnce[key]) return;
    warnedOnce[key] = true;
    try { console.info(LOG_PREFIX + ' ' + msg); } catch (e) { /* console が無い */ }
  }

  var menuEl = null;
  var menuOnClose = null;
  var menuAnchor = null;

  function ensureMenu() {
    if (menuEl) return menuEl;
    menuEl = document.createElement('div');
    menuEl.className = 'ctx-menu';
    menuEl.setAttribute('role', 'menu');
    menuEl.addEventListener('contextmenu', function (e) { e.preventDefault(); });
    document.body.appendChild(menuEl);
    document.addEventListener('pointerdown', function (e) {
      if (!isMenuOpen()) return;
      if (menuEl.contains(e.target)) return;
      if (menuAnchor && menuAnchor.contains(e.target)) return;
      closeMenu();
    }, true);
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeMenu(); }, true);
    window.addEventListener('wheel', function () { closeMenu(); }, { capture: true, passive: true });
    window.addEventListener('blur', function () { closeMenu(); });
    return menuEl;
  }

  function isMenuOpen() {
    return !!(menuEl && menuEl.classList.contains('open'));
  }

  function closeMenu() {
    if (!menuEl || !menuEl.classList.contains('open')) return;
    menuEl.classList.remove('open');
    menuEl.textContent = '';
    var cb = menuOnClose;
    menuOnClose = null;
    menuAnchor = null;
    if (cb) { try { cb(); } catch (e) { logOnce('menuOnClose', 'onClose threw: ' + e); } }
  }

  function openMenu(items, clientX, clientY, opts) {
    if (!hasDom) return null;
    var o = opts || {};
    closeMenu();
    var el = ensureMenu();
    var list = items || [];
    var render = function () {
      el.textContent = '';
      for (var i = 0; i < list.length; i++) el.appendChild(renderItem(list[i], o, render));
    };
    render();
    if (!list.length) { logOnce('emptyMenu', 'openMenu called with no items; not shown'); return null; }
    el.classList.add('open');
    var vw = window.innerWidth || document.documentElement.clientWidth;
    var vh = window.innerHeight || document.documentElement.clientHeight;
    var pos = placeMenu(clientX, clientY, el.offsetWidth, el.offsetHeight, vw, vh);
    el.style.left = pos.left + 'px';
    el.style.top = pos.top + 'px';
    menuOnClose = o.onClose || null;
    menuAnchor = o.anchor || null;
    return el;
  }

  function renderItem(item, o, rerender) {
    var d;
    if (!item) { d = document.createElement('div'); return d; }
    if (item.sep) {
      d = document.createElement('div');
      d.className = 'ctx-menu-sep';
      return d;
    }
    if (item.heading) {
      d = document.createElement('div');
      d.className = 'ctx-menu-label';
      d.textContent = String(item.heading);
      return d;
    }
    if (item.row) {
      d = document.createElement('div');
      d.className = 'ctx-menu-row';
      for (var i = 0; i < item.row.length; i++) {
        var part = item.row[i];
        if (part && part.run) {
          d.appendChild(itemEl(assign(part, { edit: part.edit || item.edit }), o, false, rerender));
        } else {
          var v = document.createElement('span');
          v.className = 'ctx-menu-value';
          var text = part && typeof part.text === 'function' ? part.text() : (part && part.text);
          v.textContent = text == null ? '' : String(text);
          d.appendChild(v);
        }
      }
      return d;
    }
    return itemEl(item, o, true, rerender);
  }

  function itemEl(item, o, closes, rerender) {
    var d = document.createElement('div');
    var st = menuItemState(item, !!o.locked, o.lockReason);
    d.className = 'ctx-menu-item' + (st.disabled ? ' disabled' : '');
    d.setAttribute('role', 'menuitem');
    if (st.disabled) d.setAttribute('aria-disabled', 'true');
    if (st.title) d.title = st.title;
    d.textContent = String(item.label == null ? '' : item.label);
    d.addEventListener('click', function (e) {
      e.stopPropagation();
      if (st.disabled) {
        if (o.locked && item.edit && o.notify) o.notify(st.title);
        return;
      }
      if (closes) closeMenu();
      try { item.run(); } catch (err) { logOnce('menuRun', 'menu item threw: ' + err); }
      if (!closes && rerender && isMenuOpen()) rerender();
    });
    return d;
  }

  function attach(element, adapter) {
    if (!hasDom || !element) {
      logOnce('attachNoElement', 'attach() needs a DOM element; nothing attached');
      return { destroy: function () {}, state: function () { return initialState(); } };
    }
    var a = adapter || {};
    if (typeof a.hitTest !== 'function') {
      logOnce('attachNoHitTest', 'adapter.hitTest is missing; every press is treated as background');
    }
    var state = initialState();
    var captured = null;

    function call(name) {
      var fn = a[name];
      if (typeof fn !== 'function') {
        logOnce('missing:' + name, 'adapter has no ' + name + '(); effect ignored');
        return undefined;
      }
      try {
        return fn.apply(a, Array.prototype.slice.call(arguments, 1));
      } catch (e) {
        logOnce('threw:' + name, 'adapter.' + name + ' threw: ' + e);
        return undefined;
      }
    }
    function ask(name, fallback) {
      return typeof a[name] === 'function' ? !!call(name) : fallback;
    }
    function reason() {
      var r = typeof a.lockReason === 'function' ? call('lockReason') : '';
      return r ? String(r) : DEFAULT_LOCK_REASON;
    }
    function ctx() {
      return { locked: ask('isLocked', false), pending: ask('isPending', false),
               hasSelection: ask('hasSelection', true) };
    }

    function run(ev, domEv) {
      var r = step(state, ev, ctx());
      state = r.state;
      var handled = false;
      for (var i = 0; i < r.effects.length; i++) {
        var e = r.effects[i];
        switch (e.type) {
          case 'select': call('select', e.target); break;
          case 'clearSelection': call('clearSelection'); break;
          case 'cancel': call('cancelPending'); closeMenu(); break;
          case 'closeMenu': closeMenu(); break;
          case 'openMenu': showMenuFor(e.target, e.x, e.y); break;
          case 'panStart':
            closeMenu();
            element.classList.add('comp-canvas-panning');
            break;
          case 'panBy': call('panBy', e.dx, e.dy); break;
          case 'panEnd': element.classList.remove('comp-canvas-panning'); release(); break;
          case 'dragStart':
            if (domEv) capture(domEv.pointerId);
            call('dragStart', e.target);
            break;
          case 'dragMove': call('dragMove', e.target, e.dx, e.dy); break;
          case 'dragEnd': call('dragEnd', e.target, e.cancelled); release(); break;
          case 'handle': call('handle', e.target); break;
          case 'connectTo': call('connectTo', e.target); break;
          case 'zoom':
            call('zoomAt', e.factor, domEv ? domEv.clientX : 0, domEv ? domEv.clientY : 0);
            handled = true;
            break;
          case 'scroll':
            if (typeof a.scrollBy === 'function' && call('scrollBy', e.dx, e.dy) === true) handled = true;
            break;
          case 'delete': call('deleteSelection'); handled = true; break;
          case 'refused': call('notify', reason()); break;
          default: break;
        }
      }
      return handled;
    }

    function showMenuFor(target, x, y) {
      var items = typeof a.menuItems === 'function' ? call('menuItems', target) : defaultMenuItems(target, a);
      if (!items || !items.length) return;
      openMenu(items, x, y, {
        locked: ask('isLocked', false), lockReason: reason(),
        notify: typeof a.notify === 'function' ? function (m) { call('notify', m); } : null,
        onClose: function () { state = assign(state, { menuOpen: false }); },
      });
    }

    function capture(pointerId) {
      if (pointerId === undefined || pointerId === null) return;
      try { element.setPointerCapture(pointerId); captured = pointerId; } catch (e) {
        logOnce('capture', 'setPointerCapture failed (continuing without capture): ' + e);
      }
    }
    function release() {
      if (captured === null) return;
      try { element.releasePointerCapture(captured); } catch (e) { /* 既に外れている */ }
      captured = null;
    }

    function target(e) {
      return typeof a.hitTest === 'function' ? call('hitTest', e.clientX, e.clientY) : null;
    }

    var onDown = function (e) {
      if (e.button === 2) {
        e.preventDefault();
        capture(e.pointerId);
      }
      state = assign(state, { menuOpen: isMenuOpen() });
      run({ type: 'down', button: e.button, x: e.clientX, y: e.clientY, target: target(e) }, e);
    };
    var onMove = function (e) {
      if (!state.g) return;
      run({ type: 'move', x: e.clientX, y: e.clientY }, e);
    };
    var onUp = function (e) {
      if (!state.g) return;
      var was = state.g;
      run({ type: 'up', button: e.button, x: e.clientX, y: e.clientY }, e);
      if (state.g !== was) release();
    };
    var onCancel = function (e) {
      if (!state.g) return;
      run({ type: 'cancel' }, e);
      release();
    };
    function overCanvas(e) {
      if (e.target && element.contains(e.target)) return true;
      var x = e.clientX, y = e.clientY;
      if (typeof x !== 'number' || typeof y !== 'number' || (x <= 0 && y <= 0)) return false;
      var r = element.getBoundingClientRect();
      return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
    }
    var onContext = function (e) {
      if (!overCanvas(e)) return;
      e.preventDefault();
    };
    var onWheel = function (e) {
      state = assign(state, { menuOpen: isMenuOpen() });
      if (run({ type: 'wheel', deltaX: e.deltaX, deltaY: e.deltaY, ctrl: e.ctrlKey, shift: e.shiftKey,
                deltaMode: e.deltaMode, viewWidth: element.clientWidth, viewHeight: element.clientHeight }, e)) {
        e.preventDefault();
      }
    };
    var onKey = function (e) {
      if (e.key !== 'Delete' && e.key !== 'Escape') return;
      state = assign(state, { menuOpen: isMenuOpen() });
      var active = document.activeElement;
      var editable = isEditableTarget(e.target) || isEditableTarget(active);
      if (run({ type: 'key', key: e.key, inEditable: editable }, e)) e.preventDefault();
    };
    var onBlur = function () {
      if (state.g) { run({ type: 'cancel' }, null); release(); }
    };

    element.addEventListener('pointerdown', onDown);
    element.addEventListener('pointermove', onMove);
    element.addEventListener('pointerup', onUp);
    element.addEventListener('pointercancel', onCancel);
    element.addEventListener('lostpointercapture', onCancelIfDragging);
    window.addEventListener('contextmenu', onContext, true);
    element.addEventListener('wheel', onWheel, { passive: false });
    document.addEventListener('keydown', onKey);
    window.addEventListener('blur', onBlur);

    function onCancelIfDragging(e) {
      if (state.g && captured !== null && e.pointerId === captured) {
        captured = null;
        run({ type: 'cancel' }, e);
      }
    }

    return {
      destroy: function () {
        element.removeEventListener('pointerdown', onDown);
        element.removeEventListener('pointermove', onMove);
        element.removeEventListener('pointerup', onUp);
        element.removeEventListener('pointercancel', onCancel);
        element.removeEventListener('lostpointercapture', onCancelIfDragging);
        window.removeEventListener('contextmenu', onContext, true);
        element.removeEventListener('wheel', onWheel, { passive: false });
        document.removeEventListener('keydown', onKey);
        window.removeEventListener('blur', onBlur);
        element.classList.remove('comp-canvas-panning');
        release();
      },
      state: function () { return state; },
    };
  }

  function defaultMenuItems(target, adapter) {
    var t = normalizeTarget(target);
    var del = function () {
      if (adapter && typeof adapter.deleteSelection === 'function') adapter.deleteSelection();
      else logOnce('missing:deleteSelection', 'adapter has no deleteSelection(); menu item did nothing');
    };
    if (t.kind === 'node') return [{ label: MENU_LABELS.deleteNode, edit: true, run: del }];
    if (t.kind === 'edge') return [{ label: MENU_LABELS.deleteEdge, edit: true, run: del }];
    return [];
  }

  function attachToolbarCollapse(opts) {
    var o = opts || {};
    if (!hasDom || !o.toolbar || !o.left || !o.right || !o.more) {
      logOnce('toolbarMissing', 'attachToolbarCollapse needs toolbar/left/right/more; not attached');
      return { update: function () {}, destroy: function () {}, collapsed: function () { return false; } };
    }
    var tb = o.toolbar;
    var widths = { right: 0, more: 0 };
    var collapsed = false;

    function measureHidden(el) {
      var was = el.hidden;
      el.hidden = false;
      var w = el.getBoundingClientRect().width;
      el.hidden = was;
      return w;
    }

    function update() {
      if (!o.right.hidden) widths.right = o.right.scrollWidth;
      else if (!widths.right) widths.right = measureHidden(o.right);
      widths.more = o.more.hidden ? (widths.more || measureHidden(o.more)) : o.more.getBoundingClientRect().width;
      var cs = window.getComputedStyle(tb);
      var gap = parseFloat(cs.columnGap) || 0;
      var area = tb.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0);
      var r = decideToolbar({ leftWidth: o.left.scrollWidth, rightWidth: widths.right,
                              moreWidth: widths.more, gap: gap, areaWidth: area, collapsed: collapsed });
      collapsed = r.collapsed;
      o.right.hidden = r.collapsed;
      o.more.hidden = !r.collapsed;
      tb.classList.toggle('is-collapsed', r.collapsed);
      tb.classList.toggle('is-overflow', r.overflow);
      if (!r.collapsed && isMenuOpen() && menuOwnerEl === o.more) closeMenu();
    }

    var menuOwnerEl = null;
    var onMore = function (e) {
      e.stopPropagation();
      if (isMenuOpen() && menuOwnerEl === o.more) { closeMenu(); return; }
      var items = typeof o.menuItems === 'function' ? o.menuItems() : [];
      var rect = o.more.getBoundingClientRect();
      var locked = typeof o.isLocked === 'function' ? !!o.isLocked() : false;
      var shown = openMenu(items, rect.left, rect.bottom, {
        locked: locked,
        lockReason: typeof o.lockReason === 'function' ? o.lockReason() : DEFAULT_LOCK_REASON,
        notify: o.notify || null,
        onClose: function () { menuOwnerEl = null; },
        anchor: o.more,
      });
      menuOwnerEl = shown ? o.more : null;
    };
    o.more.addEventListener('click', onMore);

    var ro = null;
    if (typeof ResizeObserver === 'function') {
      ro = new ResizeObserver(function () { update(); });
      ro.observe(tb);
    } else {
      logOnce('noResizeObserver', 'ResizeObserver is unavailable; falling back to window resize');
      window.addEventListener('resize', update);
    }
    update();

    return {
      update: update,
      collapsed: function () { return collapsed; },
      destroy: function () {
        o.more.removeEventListener('click', onMore);
        if (ro) ro.disconnect(); else window.removeEventListener('resize', update);
      },
    };
  }

  function onThemeChange(cb, opts) {
    if (!hasDom || typeof cb !== 'function') {
      logOnce('themeNoop', 'onThemeChange needs a DOM and a callback; nothing observed');
      return function () {};
    }
    var o = opts || {};
    var raf = o.raf || (typeof requestAnimationFrame === 'function'
      ? function (f) { return requestAnimationFrame(f); }
      : null);
    if (!raf) {
      logOnce('themeNoRaf', 'requestAnimationFrame is unavailable; using setTimeout(16)');
      raf = function (f) { return setTimeout(f, 16); };
    }
    var stopped = false;
    var scheduled = false;
    function schedule() {
      if (stopped || scheduled) return;
      scheduled = true;
      raf(function () {
        scheduled = false;
        if (stopped) return;
        try { cb(); } catch (e) { logOnce('themeCbThrew', 'onThemeChange callback threw: ' + e); }
      });
    }

    schedule();

    var observers = [];
    if (typeof MutationObserver === 'function') {
      var onRecords = function (recs) {
        for (var i = 0; i < recs.length; i++) if (isThemeMutation(recs[i])) { schedule(); return; }
      };
      var headMo = new MutationObserver(onRecords);
      headMo.observe(document.head, { subtree: true, childList: true, characterData: true });
      observers.push(headMo);
      if (document.documentElement) {
        var rootMo = new MutationObserver(onRecords);
        rootMo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
        observers.push(rootMo);
      }
      var watchBody = function () {
        if (stopped || !document.body) return;
        var bodyMo = new MutationObserver(onRecords);
        bodyMo.observe(document.body, { attributes: true, attributeFilter: ['data-theme'] });
        observers.push(bodyMo);
      };
      if (document.body) watchBody();
      else document.addEventListener('DOMContentLoaded', watchBody, { once: true });
    } else {
      logOnce('themeNoMo', 'MutationObserver is unavailable; theme changes after startup are not followed');
    }

    var onCustomTheme = function () { schedule(); };
    window.addEventListener('comp-theme-change', onCustomTheme);

    if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === 'function') {
      document.fonts.ready.then(schedule, function () {});
    } else {
      logOnce('themeNoFonts', 'document.fonts is unavailable; font load is not followed');
    }

    return function stop() {
      stopped = true;
      window.removeEventListener('comp-theme-change', onCustomTheme);
      for (var i = 0; i < observers.length; i++) observers[i].disconnect();
    };
  }

  // ---------------------------------------------------------------- 公開

  var api = {
    C: C,
    DATA_COLORS: DATA_COLORS,
    LINE_SHAPES: LINE_SHAPES,
    DEFAULT_LINE_SHAPE: DEFAULT_LINE_SHAPE,
    MENU_LABELS: MENU_LABELS,
    DEFAULT_LOCK_REASON: DEFAULT_LOCK_REASON,
    effectiveLineShape: effectiveLineShape,
    isKnownLineShape: isKnownLineShape,
    clampZoom: clampZoom,
    nextZoom: nextZoom,
    wheelDeltaPx: wheelDeltaPx,
    handleHitRadius: handleHitRadius,
    hitHandle: hitHandle,
    placeMenu: placeMenu,
    decideToolbar: decideToolbar,
    menuOwner: menuOwner,
    menuItemState: menuItemState,
    isEditableTarget: isEditableTarget,
    isThemeMutation: isThemeMutation,
    initialState: initialState,
    step: step,
    defaultMenuItems: defaultMenuItems,
    attach: attach,
    openMenu: openMenu,
    closeMenu: closeMenu,
    isMenuOpen: isMenuOpen,
    attachToolbarCollapse: attachToolbarCollapse,
    onThemeChange: onThemeChange,
  };

  if (typeof module === 'object' && module && module.exports) module.exports = api;
  if (root) root.CompCanvasKit = api;
  injectCss();
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this));
