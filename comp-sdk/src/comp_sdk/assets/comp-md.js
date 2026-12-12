/* comp-md.js — Markdown の無害化と描画の入口（UI キット md 群）
 * ------------------------------------------------------------------
 * 使い方（マニフェストに "ui": {"kit": ["md"]} または ["scribe"]）:
 *     el.innerHTML = CompMd.render(text);            // marked + 数式（CompMath）+ XSS 無害化
 *     svgCard = CompMd.render(text, {math: false});  // 数式を組まない（data URI SVG 等）
 *     el.innerHTML = CompMd.sanitize(someHtml);      // HTML を innerHTML へ渡す前の無害化
 */
(function (root) {
  'use strict';

  var DROP_TAGS = new Set([
    'script', 'style', 'iframe', 'object', 'embed', 'link', 'meta', 'form',
    'base', 'noscript', 'template',
  ]);
  var URL_ATTRS = new Set(['href', 'src', 'xlink:href', 'action', 'formaction', 'poster']);

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function sanitizeUrl(raw) {
    if (raw == null) return '';
    var v = String(raw).replace(/[\u0000-\u001f\u007f]/g, '').trim();
    var scheme = (v.match(/^([a-z][a-z0-9+.-]*):/i) || [])[1];
    if (!scheme) return v;
    var lower = scheme.toLowerCase();
    if (lower === 'javascript' || lower === 'vbscript') return null;
    if (lower === 'data') return /^data:image\//i.test(v) ? v : null;
    return v;
  }

  function styleIsUnsafe(raw) {
    var v = String(raw == null ? '' : raw).replace(/[\u0000-\u001f\u007f]/g, '').toLowerCase();
    return /url\s*\(|expression\s*\(|@import|behavior\s*:|-moz-binding|javascript\s*:|vbscript\s*:|\\/.test(v);
  }

  var ATTR_NAME_OK = /^[A-Za-z][A-Za-z0-9_.:-]*$/;

  function sanitize(html) {
    if (!html) return '';
    if (typeof DOMParser === 'undefined') {
      console.warn('CompMd.sanitize: DOMParser is not available; returning the HTML as escaped text');
      return escapeHtml(html);
    }
    var dropped = { elements: 0, attributes: 0, urls: 0 };
    var doc = new DOMParser().parseFromString(String(html), 'text/html');
    var walk = function (node) {
      Array.from(node.childNodes).forEach(function (child) {
        if (child.nodeType !== Node.ELEMENT_NODE) return;
        var tag = child.tagName.toLowerCase();
        if (DROP_TAGS.has(tag)) { child.remove(); dropped.elements++; return; }
        Array.from(child.attributes).forEach(function (attr) {
          var name = attr.name.toLowerCase();
          if (name.startsWith('on') || !ATTR_NAME_OK.test(attr.name)) {
            child.removeAttribute(attr.name); dropped.attributes++; return;
          }
          if (name === 'style' && styleIsUnsafe(attr.value)) {
            child.removeAttribute(attr.name); dropped.attributes++; return;
          }
          if (URL_ATTRS.has(name)) {
            var safe = sanitizeUrl(attr.value);
            if (safe == null) { child.removeAttribute(attr.name); dropped.urls++; }
            else child.setAttribute(attr.name, safe);
          }
        });
        walk(child);
      });
    };
    walk(doc.body);
    if (dropped.elements || dropped.attributes || dropped.urls) {
      console.warn('CompMd.sanitize: dropped unsafe markup', dropped);
    }
    return doc.body.innerHTML;
  }

  var EM_MARK = '\u2060';
  function cjkEmphasisFix(s) {
    if (!s || s.indexOf('*') < 0) return s;
    var isPunct = function (c) { return !!c && c !== '*' && c !== '\\' && /[\p{P}\p{S}]/u.test(c); };
    var isSpace = function (c) { return !c || /\s/.test(c); };
    return s.replace(/(?<!\*)\*{1,3}(?!\*)/g, function (run, at, src) {
      var L = src[at - 1], R = src[at + run.length];
      var out = run;
      if (isPunct(L) && L !== '\\' && !isSpace(R) && !isPunct(R)) out = EM_MARK + out;
      if (isPunct(R) && !isSpace(L) && !isPunct(L) && L !== '\\') out = out + EM_MARK;
      return out;
    });
  }
  function cjkParse(parse) {
    return function (s) { return parse(cjkEmphasisFix(s)).split(EM_MARK).join(''); };
  }

  function render(text, opts) {
    var src = text || '';
    if (typeof root.marked === 'undefined') {
      console.warn('CompMd.render: marked is not loaded (declare "md" in ui.kit); showing the text as is');
      return escapeHtml(src);
    }
    var parse = cjkParse(function (t) { return root.marked.parse(t); });
    var math = !(opts && opts.math === false) && typeof root.CompMath !== 'undefined';
    var raw = math ? root.CompMath.render(src, parse) : parse(src);
    return sanitize(raw);
  }

  root.CompMd = { render: render, sanitize: sanitize, sanitizeUrl: sanitizeUrl };
  if (typeof module !== 'undefined' && module.exports) module.exports = root.CompMd;
})(typeof window !== 'undefined' ? window : globalThis);
