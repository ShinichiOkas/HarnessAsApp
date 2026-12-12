/* sheet-page.js — comp-sheet の頁（共有ホワイトボード殻 CompScribe の上・図の型）。
 *
 * 殻（キット）が持つもの: タイトルバー（保存済み・rev n・住み家）・知らせの帯・会話（下）・プロパティ／📎 資料／🕘 履歴のタブ・
 *   ↶↷・文書▾ のメニュー。ここが書くのは:
 *   render(el, doc)   … 盤の面に表・指示・実行を 1 度だけ組み、以後は処理（doc）が変わるたびに描き直す
 *   palette(el)       … ブック・シート・列
 *   inspector(el, r)  … 選んだ行の読む列・書く列の全文
 *   menu              … この処理を別のブックに当てる・表を書き出す（CSV）
 * 処理の欄（指示・絞り込み・読む列／書く列・資料・並列・試す行数・値がある行の扱い）は op（set）にして CompScribe.write で送る。
 * ブックを開く・シート／見出しの行を替える・行バッチ実行・セル編集は GUI 専用ツール（comp_sheet_*）。 */
(function () {
  'use strict';
  var LOG = '[comp-sheet]';
  var CC = window.CompClient;
  var FIELDS = ['book', 'sheet', 'header_row', 'filters', 'instruction', 'read_cols', 'write_cols', 'refs', 'trial_n', 'parallel', 'lookup', 'on_filled', 'headers'];
  var PAGE_KEYS = ['filters', 'instruction', 'read_cols', 'write_cols', 'refs', 'trial_n', 'parallel', 'on_filled'];
  var ON_FILLED = [['skip', '飛ばす（既定）'], ['overwrite', '上書きする'], ['ask', '聞く']];
  var $ = function (id) { return document.getElementById(id); };
  var S = { doc: null, state: null, table: null, headers: {}, sheets: [], results: {}, kind: {}, run: null, polling: null,
            selRow: null, fold: true, sel: null, edit: null, human: {}, loadedKey: '', built: false, undo: [], readonly: false };

  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function clone(v) { return v == null ? v : JSON.parse(JSON.stringify(v)); }
  function band(text, kind) { if (text && window.CompScribe) CompScribe.say(text, kind || 'warn'); }
  function call(name, args) {
    if (!CC || !CC.callTool) { band('UI キット（CompClient）が読み込まれていません', 'err'); return Promise.reject(new Error('no kit')); }
    return CC.callTool(name, args || {}).then(function (r) {
      if (r && r.ok === false && r.code === 'refused') {
        var msg = r.message || '操作が拒否されました';
        band(msg, 'err');
        throw new Error(msg);
      }
      return r;
    }).catch(function (e) {
      if (e && e.message) band(e.message, 'err');
      throw e;
    });
  }
  function colIdx(l) { var n = 0; for (var i = 0; i < l.length; i++) n = n * 26 + l.charCodeAt(i) - 64; return n; }
  function colLetter(i) { var s = ''; while (i > 0) { var m = (i - 1) % 26; s = String.fromCharCode(65 + m) + s; i = Math.floor((i - 1) / 26); } return s; }
  function bookName(p) { return p ? String(p).split(/[\\/]/).pop() : ''; }

  // ---- 列の読み取り（指示の「X列」）は web/instruction-parse.js（CompInstructionParse）
  function passes(f, row) {
    var v = String(row.c[f.col] || '');
    switch (f.op) {
      case 'startswith': return v.indexOf(f.value) === 0;
      case 'contains': return v.indexOf(f.value) >= 0;
      case 'equals': return v === f.value;
      case 'nonempty': return v !== '';
      case 'empty': return v === '';
    }
    return true;
  }
  function targetRows() {
    if (!S.table) return [];
    var hr = S.state.header_row, fs = S.state.filters || [];
    return S.table.rows.filter(function (row) {
      if (row.r <= hr || row.hidden) return false;
      if (row.fresh) return true;
      var any = false; for (var k in row.c) { if (row.c[k] !== '') { any = true; break; } }
      return any && fs.every(function (f) { return passes(f, row); });
    });
  }
  function filledRows(rows) {
    var w = S.state.write_cols || [];
    return (rows || targetRows()).filter(function (row) { return w.length && w.some(function (c) { return !!row.c[c]; }); });
  }
  function reparse() {
    var st = S.state, rows = targetRows(), IP = window.CompInstructionParse;
    if (!IP) { console.warn(LOG, 'instruction-parse.js が読めていません'); return; }
    var prevR = st.read_cols || [], prevW = st.write_cols || [], auto = S.autoSplit, hr = [], hw = [];
    if (auto) {
      prevR.forEach(function (c) { if (auto.write.indexOf(c) >= 0) hr.push(c); });
      prevW.forEach(function (c) { if (auto.read.indexOf(c) >= 0) hw.push(c); });
    }
    var vals = rows.map(function (row) { return row.c; });
    S.autoSplit = IP.splitCols(st.instruction, S.headers, vals);
    var r = IP.splitCols(st.instruction, S.headers, vals, hr, hw);
    st.read_cols = r.read; st.write_cols = r.write;
  }
  function saveState() {
    if (!S.doc || !window.CompScribe) return Promise.resolve({ ok: false });
    S.state.parallel = +$('parInp').value || 4; S.state.trial_n = +$('trialN').value || 10;
    var ops = [];
    PAGE_KEYS.forEach(function (k) {
      if (JSON.stringify(S.state[k]) !== JSON.stringify(S.doc[k])) ops.push({ action: 'set', key: k, value: clone(S.state[k]) });
    });
    if (!ops.length) return Promise.resolve({ ok: true, nothing: true });
    ops.sort(function (a, b) {
      var ra = (a.key === 'read_cols' || a.key === 'write_cols') ? (a.value.length < (S.doc[a.key] || []).length ? 0 : 1) : 2;
      var rb = (b.key === 'read_cols' || b.key === 'write_cols') ? (b.value.length < (S.doc[b.key] || []).length ? 0 : 1) : 2;
      return ra - rb;
    });
    S.undo.push({ kind: 'board' });
    return CompScribe.write(ops).then(function (r) {
      if (r && r.ok !== false) { ops.forEach(function (op) { S.doc[op.key] = clone(op.value); }); }
      return r;
    });
  }

  // ---- 描く
  function paintAll() { if (!S.built) return; paintPalette(); paintToolbar(); paintGrid(); paintInstr(); paintRun(); }
  function paintPalette() {
    if (!$('sheetList')) return;
    var refs = S.state.refs || [];
    $('sheetList').innerHTML = S.sheets.map(function (sh) {
      var on = refs.indexOf('sheet:' + sh.name) >= 0;
      return '<div class="srow' + (sh.name === S.state.sheet ? ' active' : '') + (sh.hidden ? ' hidcol' : '') + '" data-sheet="' + esc(sh.name) + '"><span class="h">' + esc(sh.name) + (sh.hidden ? '（非表示）' : '') + '</span>' +
        (sh.name === S.state.sheet ? '' : '<span class="tg' + (on ? ' on' : '') + '" data-refsheet="' + esc(sh.name) + '" title="このシートを資料にする／外す">📎</span>') + '</div>';
    }).join('') || '<div class="palhint">—</div>';
    if (!S.table) { $('colList').innerHTML = ''; return; }
    var h = [];
    for (var i = 1; i <= S.table.max_col; i++) {
      var l = colLetter(i), role = (S.state.read_cols || []).indexOf(l) >= 0 ? 'read' : (S.state.write_cols || []).indexOf(l) >= 0 ? 'write' : '';
      var hid = S.table.hidden_cols.indexOf(l) >= 0;
      h.push('<button class="srow' + (hid ? ' hidcol' : '') + '" data-pcol="' + l + '"><span class="l">' + l + '</span><span class="h">' + esc(S.headers[l] || '') + '</span>' +
        (role ? '<span class="b ' + role + '">' + (role === 'read' ? '読む' : '書く') + '</span>' : '') + '</button>');
    }
    $('colList').innerHTML = h.join('');
  }
  function paintToolbar() {
    var st = S.state;
    $('bookName').textContent = st.book ? '📊 ' + bookName(st.book) + ' ›' : '📊 新しい表（まだブックに書いていません）';
    $('sheetSel').innerHTML = S.sheets.map(function (sh) { return '<option' + (sh.name === st.sheet ? ' selected' : '') + '>' + esc(sh.name) + '</option>'; }).join('');
    $('headerInp').value = st.header_row;
    var opts = [];
    if (S.table) for (var i = 1; i <= S.table.max_col; i++) { var l = colLetter(i); opts.push('<option value="' + l + '">' + l + '列 ' + esc(S.headers[l] || '') + '</option>'); }
    var keep = $('fCol').value; $('fCol').innerHTML = opts.join(''); if (keep) $('fCol').value = keep;
    $('filterChips').innerHTML = (st.filters || []).map(function (f, i) {
      var opT = { startswith: 'で始まる', contains: 'を含む', equals: 'と等しい', nonempty: 'が空でない', empty: 'が空' }[f.op];
      return '<span class="fchip">' + f.col + '列 ' + esc(S.headers[f.col] || '') + (f.op === 'nonempty' || f.op === 'empty' ? '' : '「' + esc(f.value) + '」') + opT + '<button data-unfilter="' + i + '" title="絞り込みを外す">✕</button></span>';
    }).join('');
    var n = targetRows().length, all = S.table ? S.table.rows.filter(function (r) { return r.r > st.header_row; }).length : 0;
    $('countText').innerHTML = S.table ? '対象 <b>' + n + '</b> / ' + all + ' 行' : '—';
    $('runBtn').textContent = '▶▶ 全件（' + n + ' 行）を流してブックに書く';
  }
  function showResult(l, row, res, k) {
    var st = S.state, w = (st.write_cols || []).indexOf(l) >= 0;
    if (!res || !w || res[l] == null) return false;
    var v = row.c[l] || '';
    if (!v) return true;
    if (k === 'written') return false;
    if (S.human[l + row.r]) return false;
    return st.on_filled === 'overwrite';
  }
  function paintGrid() {
    if (!S.table) { $('grid').innerHTML = ''; $('emptyMsg').classList.remove('hidden'); return; }
    $('emptyMsg').classList.toggle('hidden', !!S.state.book || S.table.max_col > 0);
    var st = S.state, maxc = S.table.max_col, rc = st.read_cols || [], wc = st.write_cols || [];
    wc.forEach(function (c) { maxc = Math.max(maxc, colIdx(c)); });
    var cols = []; for (var i = 1; i <= maxc; i++) cols.push(colLetter(i));
    var used = rc.concat(wc);
    var folded = function (l) { return S.fold && used.length && l !== 'A' && used.indexOf(l) < 0; };
    var hiddenCol = function (l) { return S.table.hidden_cols.indexOf(l) >= 0; };
    S.visCols = cols.filter(function (l) { return !folded(l) && !hiddenCol(l); });
    var role = function (l) { return rc.indexOf(l) >= 0 ? ' read' : wc.indexOf(l) >= 0 ? ' write' : ''; };
    var h = ['<thead><tr class="letters"><th class="rn"></th>'];
    cols.forEach(function (l) { var thin = folded(l) || hiddenCol(l); h.push('<th data-col="' + l + '" class="' + role(l) + (thin ? ' fold' : '') + '" style="width:' + (thin ? 14 : wc.indexOf(l) >= 0 ? 260 : 160) + 'px">' + (thin ? '' : l) + '</th>'); });
    h.push('</tr><tr class="heads"><th class="rn">' + st.header_row + '</th>');
    cols.forEach(function (l) { var thin = folded(l) || hiddenCol(l); h.push('<th data-col="' + l + '" class="' + role(l) + (thin ? ' fold' : '') + '" title="' + l + '列 ' + esc(S.headers[l] || '') + '">' + (thin ? '' : esc(S.headers[l] || '')) + '</th>'); });
    h.push('</tr></thead><tbody>');
    targetRows().forEach(function (row) {
      var key = String(row.r), res = S.results[key], k = S.kind[key];
      h.push('<tr data-r="' + row.r + '"' + (S.selRow === row.r ? ' class="rsel"' : '') + '><td class="rn">' + row.r + '</td>');
      cols.forEach(function (l) {
        var v = row.c[l] || '', cls = role(l), tip = '';
        if (showResult(l, row, res, k)) {
          v = res[l]; cls += k === 'trial' ? ' trial' : k === 'pending' ? ' pending' : k === 'error' ? ' err' : ' done';
        } else if (res && res[l] != null && v && k !== 'written' && wc.indexOf(l) >= 0) {
          cls += ' keep'; tip = '（値があるので上書きしない。結果: ' + String(res[l]).slice(0, 200) + '）';
        }
        if (S.human[l + row.r]) cls += ' edited';
        if (inSel(l, row.r)) cls += ' inrng';
        if (folded(l) || hiddenCol(l)) { h.push('<td data-col="' + l + '" data-r="' + row.r + '" class="fold"></td>'); return; }
        h.push('<td data-col="' + l + '" data-r="' + row.r + '" class="' + cls + '" title="' + esc(v + tip).slice(0, 600) + '">' + esc(v) + '</td>');
      });
      h.push('</tr>');
    });
    h.push('</tbody>');
    $('grid').innerHTML = h.join('');
    $('foldBtn').classList.toggle('on', S.fold);
  }

  // ---- 範囲の選択
  function inSel(l, r) {
    var g = S.sel; if (!g) return false;
    var c1 = Math.min(colIdx(g.a.l), colIdx(g.b.l)), c2 = Math.max(colIdx(g.a.l), colIdx(g.b.l));
    var r1 = Math.min(g.a.r, g.b.r), r2 = Math.max(g.a.r, g.b.r), c = colIdx(l);
    return c >= c1 && c <= c2 && r >= r1 && r <= r2;
  }
  function rowOf(r) { return S.table ? S.table.rows.filter(function (x) { return x.r === r; })[0] : null; }
  function cellValue(l, r) {
    var row = rowOf(r), key = String(r), res = S.results[key];
    if (!row) return '';
    return showResult(l, row, res, S.kind[key]) ? res[l] : (row.c[l] || '');
  }
  function selMatrix() {
    var g = S.sel; if (!g || !S.visCols) return null;
    var c1 = Math.min(colIdx(g.a.l), colIdx(g.b.l)), c2 = Math.max(colIdx(g.a.l), colIdx(g.b.l));
    var r1 = Math.min(g.a.r, g.b.r), r2 = Math.max(g.a.r, g.b.r);
    var cols = S.visCols.filter(function (l) { var c = colIdx(l); return c >= c1 && c <= c2; });
    var rows = targetRows().map(function (x) { return x.r; }).filter(function (r) { return r >= r1 && r <= r2; });
    return { cols: cols, rows: rows };
  }
  function paintSel() {
    var m = selMatrix();
    $('selInfo').textContent = m ? '選択: ' + m.cols.length + ' 列 × ' + m.rows.length + ' 行' : '選択: —';
    var tds = $('grid').querySelectorAll('tbody td[data-col]');
    for (var i = 0; i < tds.length; i++) { var td = tds[i]; td.classList.toggle('inrng', !td.classList.contains('fold') && inSel(td.dataset.col, +td.dataset.r)); }
  }
  function tsvOf(m) {
    return m.rows.map(function (r) { return m.cols.map(function (l) { var v = String(cellValue(l, r)); return /[\t\n"]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }).join('\t'); }).join('\r\n');
  }
  function htmlOf(m) {
    return '<table>' + m.rows.map(function (r) { return '<tr>' + m.cols.map(function (l) { return '<td>' + esc(cellValue(l, r)).replace(/\n/g, '<br style="mso-data-placement:same-cell;">') + '</td>'; }).join('') + '</tr>'; }).join('') + '</table>';
  }
  function copySel() {
    var m = selMatrix(); if (!m || !m.cols.length || !m.rows.length) { toast('範囲を選んでください（ドラッグ・Shift+クリック・列見出し・行番号）'); return; }
    var tsv = tsvOf(m), html = htmlOf(m), done = false;
    var h = function (e) { e.clipboardData.setData('text/plain', tsv); e.clipboardData.setData('text/html', html); e.preventDefault(); done = true; };
    document.addEventListener('copy', h); try { document.execCommand('copy'); } finally { document.removeEventListener('copy', h); }
    S.lastCopy = { tsv: tsv, html: html, ok: done };
    toast(done ? m.cols.length + ' 列 × ' + m.rows.length + ' 行をコピーしました（Excel に貼れます）' : 'コピーできませんでした');
  }

  // ---- 貼る（Excel・TSV）
  function parseTsv(text) {
    var rows = [], row = [], cell = '', i = 0, q = false, s = String(text).replace(/\r\n?/g, '\n');
    while (i < s.length) {
      var ch = s[i];
      if (q) {
        if (ch === '"' && s[i + 1] === '"') { cell += '"'; i += 2; continue; }
        if (ch === '"') { q = false; i++; continue; }
        cell += ch; i++; continue;
      }
      if (ch === '"' && cell === '') { q = true; i++; continue; }
      if (ch === '\t') { row.push(cell); cell = ''; i++; continue; }
      if (ch === '\n') { row.push(cell); rows.push(row); row = []; cell = ''; i++; continue; }
      cell += ch; i++;
    }
    if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
    return rows;
  }
  function pasteText(text) {
    var rows = parseTsv(text);
    if (!rows.length) return Promise.resolve(null);
    var hasHead = Object.keys(S.headers || {}).length > 0, hasRows = targetRows().some(function (r) { return !r.fresh; });
    var head = $('pasteHead') ? $('pasteHead').checked : (!hasHead && !hasRows);
    var at = S.sel ? { col: colIdx(S.sel.a.l) <= colIdx(S.sel.b.l) ? S.sel.a.l : S.sel.b.l, row: Math.min(S.sel.a.r, S.sel.b.r) } : { col: 'A', row: 0 };
    return call('comp_sheet_paste', { rows: rows, header: !!head, at_col: at.col, at_row: at.row }).then(function (r) {
      S.table = r.table; S.headers = r.headers || S.headers; takeSnap(r);
      if (r.state) FIELDS.forEach(function (k) { if (k in r.state) S.state[k] = clone(r.state[k]); });
      S.state.book = r.book; S.state.sheet = r.sheet; S.loadedKey = tableKey(S.state); S.sheets = S.sheets.length ? S.sheets : [{ name: r.sheet, hidden: false }];
      if ($('pasteHead')) $('pasteHead').checked = false;
      paintAll(); toast(rows.length + ' 行を ' + r.at + ' から貼りました（' + bookName(r.book) + ' に書きました）');
      return r;
    }).catch(function () { return null; });
  }
  function toast(t) { var el = $('toast'); el.textContent = t; el.classList.add('show'); clearTimeout(S.toastT); S.toastT = setTimeout(function () { el.classList.remove('show'); }, 2200); }

  // ---- セルの直接編集
  function openEdit(l, r) {
    if (S.readonly || !S.table || r <= S.state.header_row) return;
    var td = $('grid').querySelector('td[data-col="' + l + '"][data-r="' + r + '"]'); if (!td || td.classList.contains('fold')) return;
    td.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    var b = td.getBoundingClientRect(), ce = $('cellEdit');
    S.edit = { l: l, r: r, old: cellValue(l, r) };
    $('ceAddr').textContent = l + r; $('ceText').value = S.edit.old;
    ce.style.left = Math.max(8, Math.min(b.left, innerWidth - 400)) + 'px';
    ce.style.top = Math.min(b.top, innerHeight - 160) + 'px';
    ce.style.width = Math.max(320, Math.min(520, b.width + 160)) + 'px';
    ce.classList.add('show'); $('ceText').focus(); $('ceText').select();
  }
  function editCell(l, r, v, why) {
    return call('comp_sheet_edit_cell', { addr: l + r, value: v }).then(function (res) {
      takeSnap(res); S.human[l + r] = true;
      var row = rowOf(r);
      if (row) { if (v) row.c[l] = v; else delete row.c[l]; }
      if (S.pending) startPoll();
      paintGrid(); paintRun(); toast(l + r + ' を' + why + (res.locked ? '（ブックへの書き込みは Excel を閉じるまで待ちます）' : '（ブックに書きました）'));
      return res;
    });
  }
  function closeEdit(commit) {
    var e = S.edit; if (!e) return; S.edit = null; $('cellEdit').classList.remove('show');
    var v = $('ceText').value;
    if (!commit || v === e.old) return;
    var raw = (rowOf(e.r) || { c: {} }).c[e.l] || '';
    editCell(e.l, e.r, v, '直しました').then(function () { S.undo.push({ kind: 'cell', l: e.l, r: e.r, old: raw }); }).catch(function () {});
  }

  // ---- 取り消し（新しい物から: セル・試しは頁が戻す／処理の変更は殻の取り消し）
  function undoTop() {
    var t = S.undo[S.undo.length - 1];
    if (!t || t.kind === 'board') { if (t) S.undo.pop(); return false; }
    S.undo.pop();
    if (t.kind === 'cell') editCell(t.l, t.r, t.old, '元に戻しました').catch(function () {});
    else if (t.kind === 'trial') call('comp_sheet_undo_trial', {}).then(function (r) { takeSnap(r); paintGrid(); paintRun(); toast('試しを取り消しました'); }).catch(function () {});
    return true;
  }
  function isEditable(el) { var tag = el && el.tagName; return tag === 'TEXTAREA' || tag === 'INPUT' || tag === 'SELECT' || (el && el.isContentEditable); }
  window.addEventListener('keydown', function (e) {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || String(e.key).toLowerCase() !== 'z' || isEditable(e.target)) return;
    if (undoTop()) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('button');
    if (!b || b.textContent !== '↶' || !b.closest('.ms-hud-tl')) return;
    if (undoTop()) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);

  function paintInstr() {
    var st = S.state, ed = $('editor');
    if (document.activeElement !== ed) ed.value = st.instruction || '';
    var chip = function (c, role) { return '<span class="ref ' + role + '" data-toggle="' + c + '">' + c + '列 ' + esc(S.headers[c] || '') + '<span class="r">' + (role === 'read' ? '読む' : '書く') + '</span></span>'; };
    var nFilled = filledRows().length;
    var of = '<span class="onfill" title="書く列に既に値がある行（手で入れた値など）をどうするか">' + ON_FILLED.map(function (o) {
      return '<button class="chipbtn' + ((st.on_filled || 'skip') === o[0] ? ' on' : '') + '" data-onfilled="' + o[0] + '">' + o[1] + '</button>';
    }).join('') + '</span>';
    $('parsed').innerHTML = '<span class="k">読み取り</span> 読む ' + ((st.read_cols || []).map(function (c) { return chip(c, 'read'); }).join('') || '—') +
      ' → 書く ' + ((st.write_cols || []).map(function (c) { return chip(c, 'write'); }).join('') || '—') + ' ・対象 ' + targetRows().length + ' 行' +
      ' ・<span class="k">値がある行 ' + nFilled + '</span> ' + of;
    $('refsList').innerHTML = (st.refs || []).length ? st.refs.map(function (p, i) { var isSheet = /^sheet:/.test(p), nm = isSheet ? p.slice(6) : bookName(p); var lab = isSheet ? 'シート: ' + nm : nm; return '<span class="ref doc" data-ref="' + esc(isSheet ? 'シート「' + nm + '」' : nm) + '" title="押すと指示に入ります">📄 ' + esc(lab) + '<span class="r" data-unref="' + i + '" title="外す">✕</span></span>'; }).join('') : 'なし';
    $('parInp').value = st.parallel || 4;
    $('trialN').value = String(st.trial_n || 10);
  }
  function paintRun() {
    var r = S.run || {}, running = !!r.running;
    document.body.classList.toggle('running', running);
    document.body.classList.toggle('done', !running && !!r.total);
    $('trialBtn').disabled = running || S.readonly; $('runBtn').disabled = running || S.readonly; $('redoBtn').disabled = running || S.readonly; $('pauseBtn').disabled = !running;
    var pct = r.total ? Math.round(100 * r.done / r.total) : 0;
    $('progress').firstChild.style.width = pct + '%';
    if (running) {
      var el = (Date.now() / 1000 - r.started), left = r.done ? Math.round(el / r.done * (r.total - r.done)) : 0;
      $('runText').textContent = (r.mode === 'trial' ? '試し ' : '全件 ') + r.done + ' / ' + r.total + ' 行' + (r.done ? '・残り 約 ' + left + ' 秒' : '（AI 処理待ち）') + (r.errors ? '・失敗 ' + r.errors : '');
    } else { $('runText').textContent = r.message || ''; }
    if (r.notice && S.noticeShown !== r.started) { S.noticeShown = r.started; band(r.notice, 'warn'); }
    var locked = !!(S.locked || r.locked);
    $('xlState').className = 'xl' + (locked ? ' busy' : running && r.mode === 'all' ? ' busy' : '');
    $('xlText').textContent = locked ? '書き込みは閉じるまで待つ（未書き込み ' + (S.pending || 0) + ' 件）' : running && r.mode === 'all' ? 'ブックに書き込み中 ' + r.done + '/' + r.total : (S.pending ? '書き込み待ち ' + S.pending + ' 件' : 'ブックは閉じている・この表から書けます');
    $('flushBtn').classList.toggle('hidden', !S.pending);
    if (locked && !S.lockShown) band('ブックが Excel で開かれています。読む・試すはできます。ブックへの書き込みは、Excel で閉じるまで待ちます（閉じると自動で続きから書きます）', 'warn');
    S.lockShown = locked;
  }
  function inspector(el, sel) {
    if (sel == null || !S.table) { el.innerHTML = '<div class="palhint">表の行を押すと、読む列の全文と結果がここに出ます。</div>'; return; }
    var row = rowOf(+(sel.r != null ? sel.r : sel.id)); if (!row) { el.innerHTML = ''; return; }
    var st = S.state, res = S.results[String(row.r)] || {};
    var h = ['<div class="sec-h"><span>行 ' + row.r + '</span></div><div class="pgrid">'];
    (st.read_cols || []).forEach(function (c) { h.push('<b>' + c + '列 ' + esc(S.headers[c] || '') + '</b><div class="v">' + esc(row.c[c] || '') + '</div>'); });
    (st.write_cols || []).forEach(function (c) {
      var cur = row.c[c] || '', got = res[c];
      h.push('<b>' + c + '列 ' + esc(S.headers[c] || '') + '</b><div class="v">' + esc(cur || (got != null ? got : '')) +
        (cur && got != null && got !== cur ? '<div class="muted">結果（書いていない）: ' + esc(got) + '</div>' : '') + '</div>');
    });
    h.push('</div>');
    el.innerHTML = h.join('');
  }

  // ---- 受ける
  function takeSnap(r) {
    if (r.results) S.results = r.results;
    if (r.result_kind) S.kind = r.result_kind;
    if (r.run) S.run = r.run;
    if (r.pending != null) S.pending = r.pending;
    if (r.human_cells) { S.human = {}; r.human_cells.forEach(function (a) { S.human[a] = true; }); }
    if (r.locked != null) S.locked = r.locked;
  }
  function tableKey(st) { return st.book ? st.book + '|' + st.sheet + '|' + (st.header_row || 0) : 'blank|' + JSON.stringify((S.doc && S.doc.added_cols) || {}); }
  function loadTable(sheet, header) {
    return call('comp_sheet_table_data', { sheet: sheet || '', header_row: header || 0 }).then(function (r) {
      S.table = r.table; S.headers = r.headers || {}; S.sheets = r.sheets || S.sheets; takeSnap(r);
      if (r.table_rev != null) S.tableRev = r.table_rev;
      if (r.state) { FIELDS.forEach(function (k) { if (k in r.state) S.state[k] = clone(r.state[k]); }); }
      S.loadedKey = tableKey(S.state);
      if ($('pasteHead')) $('pasteHead').checked = !Object.keys(S.headers).length;
      paintAll();
      if (S.run && S.run.running) startPoll();
    });
  }
  function openBook(path) {
    if (!path) return;
    call('comp_sheet_open', { path: path }).then(function (r) {
      S.sheets = r.sheets; S.locked = r.locked; $('pathInp').value = r.state.book;
      FIELDS.forEach(function (k) { if (k in r.state) S.state[k] = clone(r.state[k]); });
      return loadTable();
    }).catch(function () {});
  }
  function poll() {
    call('comp_sheet_status_gui', {}).then(function (r) {
      var was = S.run && S.run.running; takeSnap(r); paintRun(); paintGrid();
      if (S.selRow != null && window.CompScribe) CompScribe.select({ kind: 'row', id: String(S.selRow), r: S.selRow });
      if (was && !S.run.running && S.run.mode !== 'trial') loadTable();
      if (!S.run.running && !S.pending) { clearInterval(S.polling); S.polling = null; }
    }).catch(function () {});
  }
  function startPoll() { if (!S.polling) S.polling = setInterval(poll, 1000); }
  setInterval(function () {
    if (!S.state || S.polling || document.hidden || !CC) return;
    CC.callTool('comp_sheet_status_gui', {}).then(function (r) {
      var hadPending = !!S.pending; takeSnap(r); paintRun();
      if (S.run && S.run.running) startPoll();
      var sig = JSON.stringify(r.result_kind || {});
      if (sig !== S.kindSig) { S.kindSig = sig; paintGrid(); }
      if (hadPending && !S.pending) { paintGrid(); toast('Excel が閉じられたので、待っていた書き込みをブックに書きました'); }
      if (r.table_rev != null && r.table_rev !== S.tableRev && !S.edit) {
        S.tableRev = r.table_rev; S.sheets = []; S.loadedKey = ''; loadTable().catch(function () {});
      }
    }).catch(function () {});
  }, 3000);

  // ---- 盤の面を組む（1 度だけ）
  function build(el) {
    el.appendChild(document.importNode($('tplBoard').content, true));
    S.built = true;
    $('sheetSel').addEventListener('change', function () { loadTable($('sheetSel').value).catch(function () {}); });
    $('headerInp').addEventListener('change', function () { loadTable('', +$('headerInp').value).catch(function () {}); });
    $('fAdd').addEventListener('click', function () {
      S.state.filters = (S.state.filters || []).concat([{ col: $('fCol').value, op: $('fOp').value, value: $('fVal').value }]);
      reparse(); paintAll(); saveState();
    });
    $('filterChips').addEventListener('click', function (e) {
      var b = e.target.closest('[data-unfilter]'); if (!b) return;
      S.state.filters.splice(+b.dataset.unfilter, 1); reparse(); paintAll(); saveState();
    });
    $('refAdd').addEventListener('click', function () {
      if (!CC || !CC.dialog) return;
      CC.dialog('open', { multiple: true, file_types: ['資料 (*.md;*.txt)', 'すべて (*.*)'] }).then(function (r) {
        if (r.status !== 'ok') return;
        S.state.refs = (S.state.refs || []).concat(r.paths || [r.path]); paintInstr(); saveState();
      });
    });
    $('refsList').addEventListener('mousedown', function (e) {
      var t = e.target.closest('[data-unref]');
      if (t) { e.preventDefault(); S.state.refs.splice(+t.dataset.unref, 1); paintAll(); saveState(); return; }
      var c = e.target.closest('[data-ref]'); if (!c) return;
      e.preventDefault(); insertText('参考資料『' + c.dataset.ref + '』');
    });
    var ed = $('editor'), edTimer = null;
    ed.addEventListener('focus', function () { document.body.classList.add('picking'); CompScribe.busy(true); });
    ed.addEventListener('keyup', function () { S.caret = ed.selectionStart; });
    ed.addEventListener('mouseup', function () { S.caret = ed.selectionStart; });
    ed.addEventListener('blur', function () {
      S.caret = ed.selectionStart; clearTimeout(edTimer);
      saveState().then(function () { CompScribe.busy(false); }, function () { CompScribe.busy(false); });
      setTimeout(function () { if (document.activeElement !== ed) document.body.classList.remove('picking'); }, 300);
    });
    ed.addEventListener('input', function () {
      S.state.instruction = ed.value; reparse(); var keep = ed.value; paintInstr(); ed.value = keep; paintPalette();
      clearTimeout(S.gridT); S.gridT = setTimeout(paintGrid, 250);
      clearTimeout(edTimer); edTimer = setTimeout(saveState, 1000);
    });
    $('grid').addEventListener('mousedown', function (e) {
      var th = e.target.closest('th[data-col]');
      if (th && document.body.classList.contains('picking')) { e.preventDefault(); colClick(th.dataset.col); return; }
      var td = e.target.closest('tbody td[data-col]');
      if (td && !td.classList.contains('fold')) {
        var at = { l: td.dataset.col, r: +td.dataset.r };
        S.sel = e.shiftKey && S.sel ? { a: S.sel.a, b: at } : { a: at, b: at }; S.dragging = !e.shiftKey; paintSel();
      }
      var rn = e.target.closest('tbody td.rn');
      if (rn && S.visCols && S.visCols.length) {
        var rr = +rn.parentNode.dataset.r, a0 = e.shiftKey && S.sel ? S.sel.a : { l: S.visCols[0], r: rr };
        S.sel = { a: { l: S.visCols[0], r: a0.r }, b: { l: S.visCols[S.visCols.length - 1], r: rr } }; paintSel();
      }
      var hd = e.target.closest('thead th[data-col]');
      if (hd && !hd.classList.contains('fold')) {
        var tr0 = targetRows(); if (tr0.length) {
          var a1 = e.shiftKey && S.sel ? S.sel.a.l : hd.dataset.col;
          S.sel = { a: { l: a1, r: tr0[0].r }, b: { l: hd.dataset.col, r: tr0[tr0.length - 1].r } }; paintSel();
        }
      }
      var tr = e.target.closest('tbody tr');
      if (tr) {
        S.selRow = +tr.dataset.r;
        CompScribe.select({ kind: 'row', id: String(S.selRow), r: S.selRow });
      }
    });
    $('grid').addEventListener('mouseover', function (e) {
      if (!S.dragging || !(e.buttons & 1)) { S.dragging = false; return; }
      var td = e.target.closest('tbody td[data-col]'); if (!td || td.classList.contains('fold')) return;
      S.sel.b = { l: td.dataset.col, r: +td.dataset.r }; paintSel();
    });
    document.addEventListener('mouseup', function () { S.dragging = false; });
    $('parsed').addEventListener('click', function (e) {
      var o = e.target.closest('[data-onfilled]');
      if (o) { S.state.on_filled = o.dataset.onfilled; paintAll(); saveState(); return; }
      var t = e.target.closest('[data-toggle]'); if (!t) return;
      var c = t.dataset.toggle, st = S.state, i = st.read_cols.indexOf(c);
      if (i >= 0) { st.read_cols.splice(i, 1); st.write_cols.push(c); } else { st.write_cols.splice(st.write_cols.indexOf(c), 1); st.read_cols.push(c); }
      paintAll(); saveState();
    });
    $('grid').addEventListener('dblclick', function (e) { var td = e.target.closest('tbody td[data-col]'); if (td) openEdit(td.dataset.col, +td.dataset.r); });
    $('ceText').addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); closeEdit(true); }
      else if (e.key === 'Escape') { e.preventDefault(); closeEdit(false); }
    });
    $('ceText').addEventListener('blur', function () { if (S.edit) closeEdit(true); });
    document.addEventListener('keydown', function (e) {
      if (isEditable(document.activeElement)) return;
      if ((e.ctrlKey || e.metaKey) && String(e.key).toLowerCase() === 'c' && S.sel) { e.preventDefault(); copySel(); }
      else if ((e.key === 'F2' || e.key === 'Enter') && S.sel) { e.preventDefault(); openEdit(S.sel.b.l, S.sel.b.r); }
    });
    $('copyBtn').addEventListener('click', copySel);
    document.addEventListener('paste', function (e) {
      if (isEditable(document.activeElement) || !S.table || S.readonly) return;
      var text = e.clipboardData ? e.clipboardData.getData('text/plain') : '';
      if (!text) return;
      e.preventDefault(); pasteText(text);
    });
    $('addRowBtn').addEventListener('click', function () {
      if (!S.table) return;
      var last = S.table.rows.reduce(function (m, r) { return Math.max(m, r.r); }, S.state.header_row || 1);
      S.table.rows.push({ r: last + 1, hidden: false, c: {}, fresh: true });
      paintAll(); toast((last + 1) + ' 行目を足しました。セルをダブルクリックして値を入れるとブックに書きます');
    });
    $('foldBtn').addEventListener('click', function () { S.fold = !S.fold; paintGrid(); });
    $('trialBtn').addEventListener('click', function () { go('trial'); });
    $('runBtn').addEventListener('click', function () { go('all'); });
    $('redoBtn').addEventListener('click', function () { go('redo'); });
    $('pauseBtn').addEventListener('click', function () { call('comp_sheet_stop', {}); });
    $('parInp').addEventListener('change', saveState);
    $('trialN').addEventListener('change', saveState);
    $('flushBtn').addEventListener('click', function () { call('comp_sheet_flush', {}).then(function (r) { takeSnap(r); loadTable(); }); });
  }
  function insertCol(l) { insertText(l + '列（' + (S.headers[l] || '') + '）'); }
  function insertText(t) {
    var ed = $('editor');
    var s = document.activeElement === ed ? ed.selectionStart : (S.caret != null ? S.caret : ed.value.length);
    ed.value = ed.value.slice(0, s) + t + ed.value.slice(document.activeElement === ed ? (ed.selectionEnd || s) : s);
    ed.focus(); ed.selectionStart = ed.selectionEnd = s + t.length;
    ed.dispatchEvent(new Event('input'));
  }
  function colClick(l) { if (document.body.classList.contains('picking')) insertCol(l); }
  function askFilled(mode, rows) {
    var st = S.state, how = st.on_filled || 'skip';
    if (mode === 'redo' || how !== 'ask') return Promise.resolve(how === 'ask' ? 'skip' : how);
    var byR = {}; rows.forEach(function (r) { byR[r] = 1; });
    var n = filledRows().filter(function (row) { return byR[row.r]; }).length;
    if (!n) return Promise.resolve('skip');
    var ok = window.confirm('書く列に値がある行が ' + n + ' 行あります。\nOK＝上書きする／キャンセル＝飛ばす');
    return Promise.resolve(ok ? 'overwrite' : 'skip');
  }
  function go(mode) {
    var rows = targetRows().map(function (r) { return r.r; });
    if (mode === 'trial') rows = rows.slice(0, +$('trialN').value || 10);
    saveState().then(function () { return askFilled(mode, rows); }).then(function (how) {
      return call('comp_sheet_run', { mode: mode, rows: rows, on_filled: how });
    }).then(function (r) {
      if (mode === 'trial') S.undo.push({ kind: 'trial' });
      takeSnap(r); paintRun(); startPoll();
    }).catch(function () {});
  }

  // ---- 文書▾ のメニュー: 別のブックに当てる・表を書き出す
  function reapply() {
    if (!CC || !CC.dialog) { band('ファイルの選択は窓の中だけです。'); return; }
    CC.dialog('open', { file_types: ['Excel (*.xlsx;*.xlsm)'] }).then(function (d) {
      if (d.status !== 'ok') return null;
      return call('comp_sheet_reapply', { book: d.path, apply: false }).then(function (p) {
        var lines = ['「' + bookName(d.path) + '」の「' + p.sheet + '」（見出し ' + p.header_row + ' 行目）に当てます。'];
        var mp = Object.keys(p.mapping || {}).map(function (k) { return k + '→' + p.mapping[k]; });
        lines.push('列の対応: ' + (mp.join('・') || 'なし'));
        if ((p.missing || []).length) lines.push('見つからない列: ' + p.missing.join('・') + (Object.keys(p.suggest || {}).length ? '（書く列は ' + Object.keys(p.suggest).map(function (k) { return k + '→' + p.suggest[k]; }).join('・') + ' を使う）' : ''));
        if ((p.ambiguous || []).length) lines.push('決められない列: ' + p.ambiguous.map(function (a) { return a.col + '（' + a.candidates.join('/') + '）'; }).join('・'));
        lines.push('指示: ' + String(p.instruction || '').slice(0, 200));
        if (!window.confirm(lines.join('\n') + '\n\nこの対応で当てますか？')) return null;
        return call('comp_sheet_reapply', { book: d.path, apply: true }).then(function (r) {
          S.sheets = r.sheets || S.sheets; $('pathInp').value = d.path;
          FIELDS.forEach(function (k) { if (r.state && k in r.state) S.state[k] = clone(r.state[k]); });
          toast('処理を「' + bookName(d.path) + '」に当てました'); return loadTable();
        });
      });
    }).catch(function () {});
  }
  function exportCsv() {
    if (!S.table) { band('ブックを開いてください'); return; }
    var cols = S.visCols || [];
    var esc2 = function (v) { v = String(v == null ? '' : v); return /[",\n\r]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; };
    var lines = [['行'].concat(cols.map(function (l) { return l + ' ' + (S.headers[l] || ''); })).map(esc2).join(',')];
    targetRows().forEach(function (row) { lines.push([row.r].concat(cols.map(function (l) { return cellValue(l, row.r); })).map(esc2).join(',')); });
    var text = '\ufeff' + lines.join('\r\n'), name = (bookName(S.state.book).replace(/\.[^.]+$/, '') || 'sheet') + '_' + (S.state.sheet || '') + '.csv';
    S.lastExport = { name: name, text: text };
    var dl = function () { var a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' })); a.download = name; a.click(); toast('書き出しました: ' + name); };
    if (!CC || !CC.dialog) { dl(); return; }
    CC.dialog('save', { save_filename: name, file_types: ['CSV (*.csv)'] }).then(function (d) {
      if (d.status === 'ok') return call('comp_sheet_export_csv_dialog', { path: d.path, text: text }).then(function () { toast('書き出しました: ' + d.path); });
      if (d.status === 'no_dialog') dl();
    }).catch(function () {});
  }

  // ---- 殻に載せる
  function switchProcess() {
    if (window.CompScribe) CompScribe.say('');
    S.run = null; S.results = {}; S.kind = {}; S.kindSig = ''; S.undo = []; S.autoSplit = null; S.selRow = null;
    S.locked = false; S.pending = 0; S.lockShown = false; S.loadedKey = '';
  }
  function render(el, doc, changes, opts) {
    if (!S.built) build(el);
    var docId = (opts && opts.doc && opts.doc.doc_id) || '';
    if (docId) {
      var switched = !!S.docId && docId !== S.docId;
      S.docId = docId;
      if (switched) switchProcess();
    }
    S.readonly = !!(opts && (opts.readonly || opts.viewing));
    S.doc = clone(doc) || {};
    var keepEd = document.activeElement === $('editor') ? $('editor').value : null;
    S.state = {}; FIELDS.forEach(function (k) { S.state[k] = clone(S.doc[k]); });
    S.state.read_cols = S.state.read_cols || []; S.state.write_cols = S.state.write_cols || [];
    if (keepEd != null) S.state.instruction = keepEd;
    if ($('pathInp') && document.activeElement !== $('pathInp')) $('pathInp').value = S.state.book || '';
    var key = tableKey(S.state);
    if (key !== S.loadedKey) {
      S.loadedKey = key;
      if (!S.state.book) S.sheets = [];
      var first = !!S.state.book && !S.sheets.length;
      (first ? call('comp_sheet_open', { path: S.state.book }).then(function (o) { S.sheets = o.sheets; S.locked = o.locked; }) : Promise.resolve())
        .then(function () { return loadTable(); }).catch(function () { S.loadedKey = ''; paintAll(); });
      paintAll();
      return;
    }
    paintAll();
  }
  function palette(el) {
    el.appendChild(document.importNode($('tplPalette').content, true));
    $('pathInp').addEventListener('keydown', function (e) { if (e.key === 'Enter') openBook($('pathInp').value); });
    $('pickBtn').addEventListener('click', function () {
      if (!CC || !CC.dialog) { band('ファイルの選択は窓の中だけです。パスを貼って Enter で開いてください。'); return; }
      CC.dialog('open', { file_types: ['Excel / CSV (*.xlsx;*.xlsm;*.csv)'] }).then(function (r) {
        if (r.status === 'ok') openBook(r.path); else if (r.status === 'no_dialog') band('ここではファイルを選べません。パスを貼って Enter で開いてください。');
      });
    });
    $('sheetList').addEventListener('click', function (e) {
      var t = e.target.closest('[data-refsheet]');
      if (t) {
        var ref = 'sheet:' + t.dataset.refsheet, refs = S.state.refs || [], i = refs.indexOf(ref);
        if (i >= 0) refs.splice(i, 1); else refs.push(ref);
        S.state.refs = refs; paintAll(); saveState(); return;
      }
      var b = e.target.closest('[data-sheet]'); if (b && b.dataset.sheet !== S.state.sheet) loadTable(b.dataset.sheet).catch(function () {});
    });
    $('colList').addEventListener('mousedown', function (e) { var b = e.target.closest('[data-pcol]'); if (b) { e.preventDefault(); colClick(b.dataset.pcol); } });
    var addCol = function () {
      var hd = $('addColInp').value.trim();
      if (!hd) { toast('新しい列の見出しを書いてください'); return; }
      CC.callTool('comp_sheet_add_column', { header: hd }).then(function (r) {
        if (r && r.ok === false) { band(r.message || '列を足せませんでした', 'err'); return; }
        if (r.table) { S.table = r.table; S.headers = r.headers || S.headers; }
        $('addColInp').value = ''; paintAll();
        toast(r.col + ' 列「' + hd + '」を足しました。指示を書いている途中に左の列を押すと書く列になります');
      }, function (e) {
        if (/unknown tool|404/.test(String(e && e.message))) band('列を足すのは未実装です', 'warn'); else band(e.message, 'err');
      });
    };
    $('addColBtn').addEventListener('click', addCol);
    $('addColInp').addEventListener('keydown', function (e) { if (e.key === 'Enter') addCol(); });
  }

  window.CompSheetPage = {
    reload: function () { S.loadedKey = ''; return loadTable(); },
    selMatrix: selMatrix, lastCopy: function () { return S.lastCopy; }, lastExport: function () { return S.lastExport; },
    tsv: function () { var m = selMatrix(); return m ? tsvOf(m) : ''; }, html: function () { var m = selMatrix(); return m ? htmlOf(m) : ''; },
    undo: undoTop, paste: pasteText, parseTsv: parseTsv, reapply: reapply, exportCsv: exportCsv, state: function () { return S; },
  };

  if (!window.CompScribe) {
    document.body.insertAdjacentHTML('afterbegin', '<div class="empty-msg">殻（CompScribe）が差し込まれていません。comp-sheet アプリから開いてください。</div>');
    try { console.error(LOG + ' CompScribe がありません'); } catch (e) { /* console が無い */ }
    return;
  }
  CompScribe.mount({
    render: render, palette: palette, inspector: inspector,
    menu: [{ label: 'この処理を別のブックに当てる…', sub: '列は見出しで照らす', run: reapply, needsDoc: true },
           { label: '表を書き出し…', sub: 'CSV（結果を含む）', run: exportCsv, needsDoc: true }],
  });
})();
