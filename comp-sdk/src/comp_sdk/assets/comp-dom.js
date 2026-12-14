/* comp-dom.js — DOM を組み立てる小さな口。`CompDom.el('div', { class: 'x', text: '…', hidden: true }, [子, '文字'])`
 * 値が undefined・null・false の属性は付けない。true は空の属性にする。文字は必ずテキストとして入る。
 * `CompDom.esc(値)` は HTML の文字列に埋め込む形にする。`CompDom.toast('文')` は少しの間だけ出る知らせ
 * （残す必要のある知らせは `CompScribe.say`）。 */
(function (global) {
    'use strict';

    function el(tag, attrs, kids) {
        var node = document.createElement(tag);
        Object.keys(attrs || {}).forEach(function (k) {
            var v = attrs[k];
            if (v === undefined || v === null || v === false) return;
            if (k === 'class') node.className = v;
            else if (k === 'text') node.textContent = v;
            else node.setAttribute(k, v === true ? '' : String(v));
        });
        (kids || []).forEach(function (c) { if (c) node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c); });
        return node;
    }

    var ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };
    function esc(value) {
        return String(value === undefined || value === null ? '' : value).replace(/[&<>"]/g, function (c) { return ESC[c]; });
    }

    var TOAST_MS = 2500;
    var toastNode = null, toastTimer = 0;
    function toast(text) {
        if (!toastNode) toastNode = el('div', { class: 'comp-toast', role: 'status' });
        if (!toastNode.isConnected) document.body.appendChild(toastNode);
        toastNode.textContent = String(text || '');
        toastNode.classList.add('show');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { toastNode.classList.remove('show'); }, TOAST_MS);
    }

    global.CompDom = { el: el, esc: esc, toast: toast };
})(window);
