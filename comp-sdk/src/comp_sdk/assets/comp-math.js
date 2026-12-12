/* comp-math.js — Markdown 内の数式・記号レンダリング（UI キット md 群）
 * ------------------------------------------------------------------
 * marked で解析する前に数式スパンをプレースホルダへ退避し、marked.parse 後に KaTeX で描画して差し戻す。
 *
 * ■ 対応区切り
 *   $$...$$ / \[...\]  → display（ブロック数式）
 *   \(...\)            → inline
 *   $...$              → inline（通貨等の誤爆ガード付き）
 *
 * ■ KaTeX が読み込まれていないとき
 *   何もせず素の markdown 描画にフォールバックする。
 */
(function (global) {
  'use strict';

  var MAX_INLINE_LEN = 200;
  var CACHE_LIMIT = 400;

  var TOKEN_HEAD = 'CompMathSpan';
  var TOKEN_TAIL = 'EndCompMath';

  var cache = new Map();

  function escHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function token(i) { return TOKEN_HEAD + i + TOKEN_TAIL; }

  function protect(src, spans) {
    var out = [];
    var i = 0;
    var n = src.length;
    var lineStart = 0;

    while (i < n) {
      if (i === lineStart) {
        var fence = matchFenceOpen(src, i);
        if (fence) {
          var end = skipFence(src, fence);
          out.push(src.slice(i, end));
          i = end;
          lineStart = i;
          continue;
        }
      }

      var ch = src.charAt(i);

      if (ch === '\n') { out.push(ch); i++; lineStart = i; continue; }

      if (ch === '`') {
        var codeEnd = skipInlineCode(src, i);
        out.push(src.slice(i, codeEnd));
        i = codeEnd;
        continue;
      }

      if (ch === '\\') {
        var next = src.charAt(i + 1);
        if (next === '[' || next === '(') {
          var isDisplay = next === '[';
          var closer = isDisplay ? '\\]' : '\\)';
          var close = src.indexOf(closer, i + 2);
          if (close !== -1) {
            var tex = src.slice(i + 2, close);
            if (tex.trim()) {
              out.push(push(spans, tex, isDisplay, src.slice(i, close + 2)));
              i = close + 2;
              continue;
            }
          }
        }
        out.push(src.slice(i, i + 2));
        i += (next ? 2 : 1);
        continue;
      }

      if (ch === '$') {
        var span = matchDollar(src, i);
        if (span) {
          out.push(push(spans, span.tex, span.display, span.raw));
          i = span.end;
          continue;
        }
      }

      out.push(ch);
      i++;
    }

    return out.join('');
  }

  function push(spans, tex, display, raw) {
    spans.push({ tex: tex, display: display, raw: raw });
    return token(spans.length - 1);
  }

  function matchFenceOpen(src, i) {
    var lineEnd = src.indexOf('\n', i);
    if (lineEnd === -1) lineEnd = src.length;
    var m = /^[ \t]{0,3}(`{3,}|~{3,})/.exec(src.slice(i, lineEnd));
    if (!m) return null;
    return { start: i, lineEnd: lineEnd, mark: m[1].charAt(0), len: m[1].length };
  }

  function skipFence(src, fence) {
    var pos = fence.lineEnd;
    while (pos < src.length) {
      var lineFrom = pos + 1;
      if (lineFrom >= src.length) return src.length;
      var lineEnd = src.indexOf('\n', lineFrom);
      if (lineEnd === -1) lineEnd = src.length;
      var line = src.slice(lineFrom, lineEnd);
      var m = /^[ \t]{0,3}(`{3,}|~{3,})[ \t]*$/.exec(line);
      if (m && m[1].charAt(0) === fence.mark && m[1].length >= fence.len) return lineEnd;
      pos = lineEnd;
    }
    return src.length;
  }

  function skipInlineCode(src, i) {
    var run = 0;
    while (src.charAt(i + run) === '`') run++;
    var marker = src.slice(i, i + run);
    var from = i + run;
    while (from < src.length) {
      var found = src.indexOf(marker, from);
      if (found === -1) return i + run;
      if (src.charAt(found + run) !== '`') return found + run;
      from = found + run;
      while (src.charAt(from) === '`') from++;
    }
    return i + run;
  }

  function matchDollar(src, i) {
    if (src.charAt(i + 1) === '$') {
      var close = src.indexOf('$$', i + 2);
      if (close === -1) return null;
      var body = src.slice(i + 2, close);
      if (!body.trim()) return null;
      return { tex: body, display: true, raw: src.slice(i, close + 2), end: close + 2 };
    }

    var head = src.charAt(i + 1);
    if (!head || /[\s\d$]/.test(head)) return null;

    var lineEnd = src.indexOf('\n', i);
    if (lineEnd === -1) lineEnd = src.length;

    var j = i + 1;
    while (j < lineEnd) {
      var c = src.charAt(j);
      if (c === '\\') { j += 2; continue; }
      if (c === '$') break;
      j++;
    }
    if (j >= lineEnd || src.charAt(j) !== '$') return null;

    var tex = src.slice(i + 1, j);
    if (!tex || tex.length > MAX_INLINE_LEN) return null;
    if (/\s$/.test(tex)) return null;
    if (!isMathPlausible(tex)) return null;

    return { tex: tex, display: false, raw: src.slice(i, j + 1), end: j + 1 };
  }

  function isMathPlausible(tex) {
    if (/^[\x20-\x7E]+$/.test(tex)) return true;
    return /\\[a-zA-Z]/.test(tex);
  }

  function renderSpan(span) {
    var key = (span.display ? 'D\n' : 'I\n') + span.tex;
    if (cache.has(key)) return cache.get(key);
    var result;
    try {
      result = {
        ok: true,
        html: global.katex.renderToString(span.tex, {
          displayMode: span.display,
          throwOnError: true,
          strict: false,
          trust: false,
          output: 'html',
        }),
      };
    } catch (e) {
      result = { ok: false, html: escHtml(span.raw) };
    }
    if (cache.size >= CACHE_LIMIT) cache.clear();
    cache.set(key, result);
    return result;
  }

  function restore(html, spans) {
    for (var k = 0; k < spans.length; k++) {
      var mark = token(k);
      var rendered = renderSpan(spans[k]);
      if (spans[k].display && rendered.ok) {
        var solo = '<p>' + mark + '</p>';
        if (html.indexOf(solo) !== -1) {
          html = html.split(solo).join(rendered.html);
          continue;
        }
      }
      html = html.split(mark).join(rendered.html);
    }
    return html;
  }

  var CompMath = {
    available: function () {
      return typeof global.katex !== 'undefined' && !!global.katex.renderToString;
    },

    render: function (text, parseMarkdown) {
      var src = (text === null || text === undefined) ? '' : String(text);
      if (typeof parseMarkdown !== 'function') return escHtml(src);
      if (!CompMath.available()) return parseMarkdown(src);
      if (src.indexOf('$') === -1 && src.indexOf('\\[') === -1 && src.indexOf('\\(') === -1) {
        return parseMarkdown(src);
      }
      var spans = [];
      var guarded = protect(src, spans);
      var html = parseMarkdown(guarded);
      return spans.length ? restore(html, spans) : html;
    },

    _protect: function (src) {
      var spans = [];
      var out = protect(String(src), spans);
      return { text: out, spans: spans };
    },
  };

  function injectStyle() {
    if (!global.document || global.document.getElementById('compMathStyle')) return;
    var st = global.document.createElement('style');
    st.id = 'compMathStyle';
    st.textContent = [
      '.katex { font-size: 1.05em; }',
      '.katex-display { margin: .6em 0; padding: 2px 0; overflow-x: auto; overflow-y: hidden; }',
    ].join('\n');
    (global.document.head || global.document.documentElement).appendChild(st);
  }

  if (global.document) {
    if (global.document.readyState === 'loading') {
      global.document.addEventListener('DOMContentLoaded', injectStyle);
    } else {
      injectStyle();
    }
  }

  global.CompMath = CompMath;

  if (typeof module !== 'undefined' && module.exports) module.exports = CompMath;
})(typeof window !== 'undefined' ? window : globalThis);
