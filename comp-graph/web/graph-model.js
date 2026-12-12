/* ============================================================================
 * graph-model.js — comp-graph の保存形と描画値（DOM・vis に触らない純関数）
 *
 * 仕様: doc/companions/CANVAS_COMPANIONS.md §7.2〜§7.6・§8・§9.3
 *   G-N0  保存形 v2 と描画値の分離 —— 描画値は toVisNode / toVisEdge だけが作る
 *   G-N1  正規化 1 関数（normalizeNode / normalizeEdge）。読み替えは G-N1a の表
 *   G-N2  ラベル先頭の「📌 」除去 ／ G-N3 保存も同じ正規化を通す ／ G-N4 カードの題名は v2.label
 *   G-N5  空ラベルの渡し方 ／ G-N6 真横左向きの線のラベル ／ G-N8 カードの組み立て 1 関数
 *   G-T2  既定値そのものの色だけテーマ色 ／ G-P6 ピンの太さ 4 を戻す
 *   G-H0〜G-H2 描いた枠・接続口 ○ ／ G-E1 置く位置 ／ G-S3 全体表示 ／ OP-6 ホイールの換算
 *   LS-8  線の形（C1・組は扇）／ LS-9 幾何関数 edgeGeometry（vis 9.1.9 の式を写した）
 *
 * データ色（保存 JSON に載る色）は共有部品 comp-canvas-kit.js の DATA_COLORS だけから読む（DR-11）。
 * index.html では comp-canvas-kit.js の後・index.js の前に読む。
 * ============================================================================ */
(function (root) {
  'use strict';

  var KIT = root.CompCanvasKit || (typeof require === 'function' ? require('./comp-canvas-kit.js') : null);
  var C = KIT.C;
  var DATA = KIT.DATA_COLORS;

  // ---------------------------------------------------------------- 定数（vis 固有の値は graph 側 1 か所・LS-8）

  var G = Object.freeze({
    CARD_WIDTH: 260,
    CARD_PADDING: 16,
    NODE_MARGIN: 10,
    DASH_PATTERN: [6, 4],
    // LS-8 表 A: C1 ／ 表 B: 扇
    C1_ROUNDNESS: 0.5,
    FAN_STEP: 0.22,
    // G-N6: 始点と終点の高さの差がこれ未満で終点が左にある線は、vis 9.1.9 がラベルを原点に描く
    //       （実測 2026-09-15: 差 0〜0.99 で原点、1 以上で正常。vis は座標を整数に丸めて持つ）
    LABEL_FLAT_DY: 1,
    // G-H0: 外接矩形（getBoundingBox）から描いた枠への内側余白（実測 2026-09-15・形ごと）
    //       diamond は外接矩形が下のラベルを含むので余白ではなく「中心から上端までの正方形」で求める
    FRAME_INSET: Object.freeze({ box: 8, image: 0, ellipse: 0, circle: 0, database: 0, document: 0, frame: 0 }),
    // G-H1（〔H2-12〕= V1）: 描いた枠の上下左右の辺の中点から外側へ
    HANDLE_LAYOUT: 'V1',
    HANDLE_OUT: 8,
    // G-H2: 張り替え ○ は枠に届く点から arrowLen + この値だけ内側
    RECONNECT_EXTRA: 5,
    // G-E1: 置く位置の探し方
    PLACE_GAP: 16,
    PLACE_STEP: 40,
    PLACE_RINGS: 10,
    PLACE_VIEW_MARGIN_PX: 8,
    // F-S7・G-S3: 全体表示の余白（画面 px）
    FIT_MARGIN_PX: 24,
    // OP-6: deltaMode 1（行）の換算
    WHEEL_LINE_PX: 16,
    NEW_NODE_LABEL: '新しいノード',
    // 構造図: 枠（入れ物）と文書の形（保存形は shape: "frame" / "document"・大きさは width / height）
    FRAME_DEFAULT_W: 320,
    FRAME_DEFAULT_H: 200,
    FRAME_TITLE_BAND: 30,       // 枠の上端の題の帯の高さ（枠を選ぶ・つかむ当たり）
    FRAME_EDGE_BAND_PX: 8,      // 枠の縁の当たりの太さ（画面 px）
    FRAME_FILL_ALPHA: 0.12,     // 背景色を明示した枠の塗りの濃さ
    DOC_MIN_W: 110,
    DOC_MIN_H: 80,
    DOC_PAD: 14,
    DOC_FOLD: 16,
    DOC_LINE_H: 17,
  });

  var NODE_SHAPES = ['box', 'ellipse', 'circle', 'diamond', 'database', 'document', 'frame'];
  var PIN_RE = /^📌\s?/;

  function isObj(v) { return !!v && typeof v === 'object' && !Array.isArray(v); }
  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  function isNil(v) { return v === undefined || v === null; }
  function copyJson(v) { return v === undefined ? undefined : JSON.parse(JSON.stringify(v)); }

  // ---------------------------------------------------------------- 色（G-T2）

  /**
   * G-T2 の比べ方: `#rrggbb` の小文字に直せれば返す。直せない表記は null。
   * 直せる: #rgb / #rrggbb / 不透明の #rgba・#rrggbbaa / rgb(r,g,b) / rgba(r,g,b,1) / white（allowWhite のときだけ）
   */
  function canonicalHex(value, allowWhite) {
    if (typeof value !== 'string') return null;
    var s = value.trim().toLowerCase();
    var m;
    if ((m = /^#([0-9a-f])([0-9a-f])([0-9a-f])([0-9a-f])?$/.exec(s))) {
      if (m[4] !== undefined && m[4] !== 'f') return null;
      return '#' + m[1] + m[1] + m[2] + m[2] + m[3] + m[3];
    }
    if ((m = /^#([0-9a-f]{6})([0-9a-f]{2})?$/.exec(s))) {
      if (m[2] !== undefined && m[2] !== 'ff') return null;
      return '#' + m[1];
    }
    if ((m = /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*([0-9.]+)\s*)?\)$/.exec(s))) {
      var isRgba = s.indexOf('rgba') === 0;
      if (isRgba !== (m[4] !== undefined)) return null;
      if (isRgba && !(Number(m[4]) === 1 && /^1(\.0*)?$/.test(m[4]))) return null;
      var parts = [m[1], m[2], m[3]].map(Number);
      if (parts.some(function (p) { return p > 255; })) return null;
      return '#' + parts.map(function (p) { return (p < 16 ? '0' : '') + p.toString(16); }).join('');
    }
    if (allowWhite && s === 'white') return DATA.NODE_BACKGROUND;   // 地の既定値＝白（データ色表）
    return null;
  }

  function edgeColorValue(v2) {
    if (!has(v2, 'color') || isNil(v2.color)) return undefined;
    if (isObj(v2.color)) return v2.color.color;
    return v2.color;
  }

  /** G-T2: 既定値そのものか。kind = "background" | "text" | "edge"（エッジは color が無いときも既定）。 */
  function isDefaultColor(kind, value) {
    if (kind === 'edge') {
      if (isNil(value)) return true;
      return canonicalHex(value, false) === DATA.EDGE;
    }
    if (kind === 'background') return canonicalHex(value, true) === DATA.NODE_BACKGROUND;
    if (kind === 'text') return canonicalHex(value, false) === DATA.NODE_TEXT;
    return false;
  }

  /** G-N1a 最旧形式の「白」: #ffffff／#fff／white／rgb(255,255,255)（空白・大小文字は問わない。不透明度つきの表記は含めない）。 */
  function isWhiteLegacy(value) {
    var s = String(value).replace(/\s+/g, '').toLowerCase();
    if (/^rgba|^#(?:[0-9a-f]{4}|[0-9a-f]{8})$/.test(s)) return false;
    return canonicalHex(s, true) === DATA.NODE_BACKGROUND;
  }

  function fixedIsTruthy(f) {
    return f === true || (isObj(f) && (!!f.x || !!f.y));
  }

  // ---------------------------------------------------------------- 正規化（G-N1・G-N1a）

  var NODE_ORDER = ['id', 'label', 'type', 'x', 'y', 'fixed', 'shape', 'borderColor', 'backgroundColor',
    'textColor', 'borderWidth', 'rounded', 'dashed', 'width', 'height', 'parent', 'description', 'properties'];
  // 読み替えて消える旧キー（v1・最旧形式）と、保存形に持たない座標
  var NODE_CONSUMED = { color: 1, fillcolor: 1, fontcolor: 1, penwidth: 1, style: 1, x: 1, y: 1 };

  /** ラベル先頭の「📌」と空白 1 つを取る（G-N2）。 */
  function stripPin(label) {
    return String(label).replace(PIN_RE, '');
  }

  /**
   * G-N1 ノードの正規化。v1・最旧形式・v2 を v2 へ読み替え、既定値を補い、📌 を取る。
   * 1 つのノードに複数の形が同居したら後の形（v2）が勝つ（G-N1a の表の順）。
   * 座標（x / y）は保存形に入れない（座標は描画から取る・G-N0）。nodePosition で別に読む。
   */
  function normalizeNode(raw) {
    var n = isObj(raw) ? raw : {};
    var out = {};
    var k;
    for (k in n) if (has(n, k) && !has(NODE_CONSUMED, k)) out[k] = copyJson(n[k]);

    out.id = isNil(n.id) ? '' : String(n.id);
    out.label = isNil(n.label) ? '' : stripPin(n.label);
    out.type = n.type ? n.type : 'concept';
    out.fixed = n.fixed === undefined ? false : copyJson(n.fixed);
    // "image" は描画上の形（カード）で保存形の形ではない（G-N4）。旧版がそのまま保存していた値を読み替える
    out.shape = n.shape && n.shape !== 'image' ? n.shape : 'box';

    var bg = DATA.NODE_BACKGROUND;
    var border = null;
    var text = DATA.NODE_TEXT;
    // 最旧形式: color が {background, border}
    if (isObj(n.color) && n.color.background) {
      if (isWhiteLegacy(n.color.background)) {
        bg = DATA.NODE_BACKGROUND;
        border = n.color.border || DATA.DEFAULT_BORDER;
      } else {
        bg = DATA.NODE_BACKGROUND;             // 暗いテーマ時代の塗り色を枠色へ移す
        border = n.color.background;
      }
    }
    // v1（Graphviz）
    if (n.fillcolor) bg = n.fillcolor;
    if (typeof n.color === 'string') border = n.color;
    if (n.fontcolor) text = n.fontcolor;
    // v2
    if (n.backgroundColor) bg = n.backgroundColor;
    if (n.borderColor) border = n.borderColor;
    if (n.textColor) text = n.textColor;
    var explicitBg = !!(n.backgroundColor || n.fillcolor);
    var explicitBorder = !!(n.borderColor || typeof n.color === 'string');
    if (!explicitBg && !explicitBorder && DATA.TYPE_BORDER[n.type]) border = DATA.TYPE_BORDER[n.type];
    out.borderColor = border || DATA.DEFAULT_BORDER;
    out.backgroundColor = bg;
    out.textColor = text;

    var bw = !isNil(n.borderWidth) ? n.borderWidth : (!isNil(n.penwidth) ? n.penwidth : C.NODE_BORDER_WIDTH);
    // G-P6: ピン留めが書いた太さ 4 は標準へ戻す（fixed からは太さを導かない）
    if (fixedIsTruthy(n.fixed) && Number(bw) === 4) bw = C.NODE_BORDER_WIDTH;
    out.borderWidth = bw;

    var style = typeof n.style === 'string' ? n.style : null;
    if (!isNil(n.rounded)) out.rounded = n.rounded;
    else if (style !== null) out.rounded = style.indexOf('rounded') >= 0;
    else out.rounded = !n.shape || n.shape === 'box' || n.shape === 'image';
    if (!isNil(n.dashed)) out.dashed = n.dashed;
    else out.dashed = style !== null ? style.indexOf('dashed') >= 0 : false;

    out.description = typeof n.description === 'string' ? n.description : '';
    out.properties = isObj(n.properties) ? copyJson(n.properties) : {};
    return out;
  }

  /** 保存データの座標。x・y の両方が有限の数のときだけ返す（null・欠落は「座標を持たない」・G-P1）。 */
  function nodePosition(raw) {
    if (!isObj(raw)) return null;
    var x = raw.x, y = raw.y;
    if (typeof x !== 'number' || typeof y !== 'number' || !isFinite(x) || !isFinite(y)) return null;
    return { x: x, y: y };
  }

  var EDGE_ORDER = ['id', 'source', 'target', 'label', 'type', 'width', 'dashes', 'arrows', 'color', 'lineShape', 'properties'];
  var EDGE_CONSUMED = { from: 1, to: 1 };

  /**
   * G-N1 エッジの正規化。from/to → source/target、無いキーを補う。
   * color と lineShape は元に在るときだけ持つ（LS-3・G-N1a の注記）。値は読んだまま保つ。
   */
  function normalizeEdge(raw) {
    var e = isObj(raw) ? raw : {};
    var out = {};
    var k;
    for (k in e) if (has(e, k) && !has(EDGE_CONSUMED, k)) out[k] = copyJson(e[k]);
    out.id = isNil(e.id) ? '' : String(e.id);
    var src = e.source !== undefined ? e.source : e.from;
    var dst = e.target !== undefined ? e.target : e.to;
    out.source = isNil(src) ? '' : String(src);
    out.target = isNil(dst) ? '' : String(dst);
    out.label = isNil(e.label) ? '' : String(e.label);
    out.type = e.type ? e.type : 'association';
    out.width = isNil(e.width) ? C.EDGE_WIDTH : e.width;
    out.dashes = isNil(e.dashes) ? false : e.dashes;
    out.arrows = isNil(e.arrows) ? 'to' : e.arrows;
    out.properties = isObj(e.properties) ? copyJson(e.properties) : {};
    return out;
  }

  function ordered(obj, order) {
    var out = {};
    var i, k;
    for (i = 0; i < order.length; i++) if (has(obj, order[i])) out[order[i]] = obj[order[i]];
    for (k in obj) if (has(obj, k) && !has(out, k)) out[k] = obj[k];
    return out;
  }

  /** G-N3: 保存するノード。読みと同じ正規化を通し、座標だけ描画から足す。 */
  function serializeNode(v2, pos) {
    var n = normalizeNode(v2);
    if (pos && isFinite(pos.x) && isFinite(pos.y)) { n.x = pos.x; n.y = pos.y; }
    return ordered(n, NODE_ORDER);
  }

  function serializeEdge(v2) {
    return ordered(normalizeEdge(v2), EDGE_ORDER);
  }

  // ---------------------------------------------------------------- 描画値（G-N0・G-T2・DR-*）

  function num(v, fallback) {
    var n = typeof v === 'number' ? v : parseFloat(v);
    return isFinite(n) ? n : fallback;
  }

  function truthyFlag(v) { return v === true || v === 'true'; }

  /** 画面（exporting=false）または書き出し（true）で使う色。書き出しは保存値（G-X1）。 */
  function nodeColors(v2, tokens, exporting) {
    var bg = v2.backgroundColor;
    var text = v2.textColor;
    if (!exporting && isDefaultColor('background', bg)) bg = tokens.bubbleAi;
    if (!exporting && isDefaultColor('text', text)) text = tokens.ink;
    return { background: bg, border: v2.borderColor, text: text };
  }

  function edgeColor(v2, tokens, exporting) {
    var c = edgeColorValue(v2);
    if (isDefaultColor('edge', c)) return exporting ? (isNil(c) ? DATA.EDGE : c) : tokens.muted;
    return c;
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function cssFont(face) { return String(face || '').replace(/"/g, "'"); }

  /**
   * G-N8: カードの中身（題名＋Markdown の HTML）を組み立てる 1 関数。高さ計測とカード SVG の両方が使う。
   * 題名は必ずエスケープする。html は呼び出し側で marked.parse 済み、かつ
   * sanitizeMdHtml() で無害化済み（bugs/20260915_...XSS 差し戻し 2026-09-26。
   * index.js の makeCard() 参照。以前は「無害化は範囲外・H2-11」だったが、
   * measureCardHeight() が本物の document へ挿入する経路が実在の穴だったため撤回）。
   * c: {text, rule, codeBg, quote, muted, font}
   */
  function cardInnerHtml(title, html, c, xmlns) {
    var ns = xmlns ? ' xmlns="http://www.w3.org/1999/xhtml"' : '';
    return '<div' + ns + ' class="comp-card" style="font-family: ' + cssFont(c.font) + '; color: ' + c.text +
      '; font-size: ' + C.CARD_BODY_FONT_PX + 'px; line-height: 1.5; box-sizing: border-box;">' +
      '<div style="font-weight: ' + C.CARD_TITLE_FONT_WEIGHT + '; font-size: ' + C.CARD_TITLE_FONT_PX +
      'px; border-bottom: 1px solid ' + c.rule + '; padding-bottom: 6px; margin-bottom: 8px; white-space: pre-wrap;">' +
      escapeHtml(title) + '</div>' +
      '<div class="markdown-body-node">' + (html || '') + '</div>' +
      '<style>' +
      '.comp-card .markdown-body-node h1, .comp-card .markdown-body-node h2, .comp-card .markdown-body-node h3 { font-size: 13px; font-weight: 600; margin: 10px 0 4px; }' +
      '.comp-card .markdown-body-node p { margin: 0 0 6px; }' +
      '.comp-card .markdown-body-node ul, .comp-card .markdown-body-node ol { margin: 0 0 6px 16px; padding-left: 0; }' +
      '.comp-card .markdown-body-node li { margin-bottom: 2px; }' +
      '.comp-card .markdown-body-node code { background: ' + c.codeBg + '; padding: 1px 4px; border-radius: 4px; font-size: 11px; }' +
      '.comp-card .markdown-body-node pre { background: ' + c.codeBg + '; padding: 4px; border-radius: 4px; overflow-x: auto; margin: 0 0 6px; }' +
      '.comp-card .markdown-body-node pre code { background: transparent; padding: 0; }' +
      '.comp-card .markdown-body-node blockquote { border-left: 3px solid ' + c.quote + '; padding-left: 8px; color: ' + c.muted + '; margin: 6px 0; }' +
      '</style></div>';
  }

  /** カードの SVG（data URI）。高さは cardInnerHtml を同じ幅で測った値（index.js が測る）。 */
  function cardSvgDataUri(inner, height, fill, stroke, strokeWidth, dashed) {
    var w = G.CARD_WIDTH;
    var sw = num(strokeWidth, C.NODE_BORDER_WIDTH);
    var dash = dashed ? ' stroke-dasharray="' + G.DASH_PATTERN.join(',') + '"' : '';
    var p = G.CARD_PADDING;
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + height + '">' +
      '<rect x="' + sw / 2 + '" y="' + sw / 2 + '" width="' + (w - sw) + '" height="' + (height - sw) +
      '" rx="' + C.CARD_RADIUS + '" ry="' + C.CARD_RADIUS + '" fill="' + fill + '" stroke="' + stroke +
      '" stroke-width="' + sw + '"' + dash + '/>' +
      '<foreignObject x="' + p + '" y="' + p + '" width="' + (w - 2 * p) + '" height="' + Math.max(0, height - 2 * p) + '">' +
      inner + '</foreignObject></svg>';
    var b64 = typeof btoa === 'function'
      ? btoa(unescape(encodeURIComponent(svg)))
      : Buffer.from(svg, 'utf8').toString('base64');
    return 'data:image/svg+xml;base64,' + b64;
  }

  function hasCard(v2) {
    return typeof v2.description === 'string' && v2.description.trim() !== '';
  }

  // ---------------------------------------------------------------- 構造図（枠・文書の形・大きさ）

  function posNum(v) {
    var n = typeof v === 'number' ? v : (typeof v === 'string' ? parseFloat(v) : NaN);
    return isFinite(n) && n > 0 ? n : null;
  }

  function isFrameNode(v2) { return !!v2 && v2.shape === 'frame'; }

  /** 枠の大きさ（width / height が無ければ既定）。 */
  function frameSize(v2) {
    return { width: posNum(v2 && v2.width) || G.FRAME_DEFAULT_W, height: posNum(v2 && v2.height) || G.FRAME_DEFAULT_H };
  }

  /** 枠の見た目。塗りは背景色を明示したときだけ（既定の背景色なら枠線だけ）。 */
  function frameStyle(v2, tokens, exporting) {
    var col = nodeColors(v2, tokens, exporting);
    var explicitBg = !isDefaultColor('background', v2.backgroundColor);
    return {
      fill: explicitBg ? v2.backgroundColor : null,
      border: col.border,
      text: col.text,
      borderWidth: num(v2.borderWidth, C.NODE_BORDER_WIDTH),
      dashed: truthyFlag(v2.dashed),
      radius: truthyFlag(v2.rounded) ? C.NODE_RADIUS : 0,
      font: tokens.fontBody,
      accent: tokens.accent,
    };
  }

  function roundRectPath(ctx, x, y, w, h, r) {
    ctx.beginPath();
    if (!r) { ctx.rect(x, y, w, h); return; }
    r = Math.min(r, w / 2, h / 2);
    ctx.moveTo(x + r, y); ctx.lineTo(x + w - r, y); ctx.arcTo(x + w, y, x + w, y + r, r);
    ctx.lineTo(x + w, y + h - r); ctx.arcTo(x + w, y + h, x + w - r, y + h, r);
    ctx.lineTo(x + r, y + h); ctx.arcTo(x, y + h, x, y + h - r, r);
    ctx.lineTo(x, y + r); ctx.arcTo(x, y, x + r, y, r); ctx.closePath();
  }

  /**
   * 枠を描く（盤の背面・vis の線とノードより先）。pos = 枠の中心、st = frameStyle の値。
   * 題（v2.label の 1 行目）は左上。選ばれているときは accent の線。
   */
  function drawFrame(ctx, v2, pos, st, selected) {
    var sz = frameSize(v2);
    var x = pos.x - sz.width / 2, y = pos.y - sz.height / 2;
    ctx.save();
    roundRectPath(ctx, x, y, sz.width, sz.height, st.radius);
    if (st.fill) { ctx.globalAlpha = G.FRAME_FILL_ALPHA; ctx.fillStyle = st.fill; ctx.fill(); ctx.globalAlpha = 1; }
    ctx.lineWidth = selected ? C.SELECTED_NODE_BORDER : st.borderWidth;
    ctx.strokeStyle = selected ? st.accent : st.border;
    ctx.setLineDash(st.dashed ? G.DASH_PATTERN : []);
    ctx.stroke();
    ctx.setLineDash([]);
    var title = String(v2.label == null ? '' : v2.label).split('\n')[0];
    if (title.trim()) {
      ctx.font = '600 ' + (C.NAME_FONT_PX + 1) + 'px ' + st.font;
      ctx.fillStyle = st.text;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(title, x + 14, y + G.FRAME_TITLE_BAND / 2 + 2, Math.max(20, sz.width - 28));
    }
    ctx.restore();
  }

  /** 枠の当たり: 題の帯か縁だけ（中の空きは線とノードに譲る・scale は盤の拡大率）。frame = {left,right,top,bottom}。 */
  function onFrameChrome(frame, p, scale) {
    if (!frame || p.x < frame.left || p.x > frame.right || p.y < frame.top || p.y > frame.bottom) return false;
    var edge = G.FRAME_EDGE_BAND_PX / (scale || 1);
    return p.y <= frame.top + G.FRAME_TITLE_BAND || p.y >= frame.bottom - edge ||
           p.x <= frame.left + edge || p.x >= frame.right - edge;
  }

  /** 点を含む枠のうち面積が最小の物の id（無ければ null）。frames = [{id,left,right,top,bottom}]。 */
  function frameContaining(frames, p) {
    var best = null, bestArea = Infinity;
    (frames || []).forEach(function (f) {
      if (p.x < f.left || p.x > f.right || p.y < f.top || p.y > f.bottom) return;
      var a = (f.right - f.left) * (f.bottom - f.top);
      if (a < bestArea) { best = String(f.id); bestArea = a; }
    });
    return best;
  }

  /** 枠・文書の形（vis の custom）の大きさ。vis の外接矩形は custom では当てにならない（既定の 50×50 のまま）ので頁はこれで枠を求める。 */
  function customSize(v2, measure) {
    if (isFrameNode(v2)) return frameSize(v2);
    var d = documentSize(v2, measure);
    return { width: d.width, height: d.height };
  }

  /** 枠の vis ノードは何も描かない（枠は beforeDrawing で背面に描く）。大きさだけ渡して、選択・接続口・外接矩形を成り立たせる。 */
  function frameRenderer(v2) {
    var sz = frameSize(v2);
    return function () {
      return { drawNode: function () {}, nodeDimensions: { width: sz.width, height: sz.height } };
    };
  }

  /** 文書の形（角が折れた紙）。left/top から w×h。 */
  function documentPath(ctx, left, top, w, h, k) {
    k = Math.min(k, w / 4, h / 4);
    ctx.beginPath();
    ctx.moveTo(left, top); ctx.lineTo(left + w - k, top); ctx.lineTo(left + w, top + k);
    ctx.lineTo(left + w, top + h); ctx.lineTo(left, top + h); ctx.closePath();
  }

  /** 文書の大きさ。width / height の指定があればそれ、無ければラベルの幅・行数から。 */
  function documentSize(v2, measure) {
    var lines = String(v2.label == null ? '' : v2.label).split('\n');
    var textW = 0;
    lines.forEach(function (ln) { textW = Math.max(textW, measure(ln)); });
    return {
      lines: lines,
      width: posNum(v2.width) || Math.max(G.DOC_MIN_W, Math.ceil(textW) + 2 * G.DOC_PAD),
      height: posNum(v2.height) || Math.max(G.DOC_MIN_H, lines.length * G.DOC_LINE_H + 2 * G.DOC_PAD + G.DOC_FOLD),
    };
  }

  /** 文書の形の ctxRenderer（vis shape: 'custom'）。col = {background, border, text}、st = {font, fontSize, accent, borderWidth, dashed}。 */
  function documentRenderer(v2, col, st) {
    return function (a) {
      var ctx = a.ctx, x = a.x, y = a.y;
      var font = st.fontSize + 'px ' + st.font;
      ctx.save();
      ctx.font = font;
      var sz = documentSize(v2, function (t) { return ctx.measureText(t).width; });
      ctx.restore();
      return {
        drawNode: function () {
          var selected = !!(a.state && a.state.selected);
          var left = x - sz.width / 2, top = y - sz.height / 2;
          ctx.save();
          documentPath(ctx, left, top, sz.width, sz.height, G.DOC_FOLD);
          ctx.fillStyle = col.background; ctx.fill();
          ctx.lineWidth = selected ? C.SELECTED_NODE_BORDER : st.borderWidth;
          ctx.strokeStyle = selected ? st.accent : col.border;
          ctx.setLineDash(st.dashed ? G.DASH_PATTERN : []);
          ctx.stroke();
          ctx.setLineDash([]);
          var k = Math.min(G.DOC_FOLD, sz.width / 4, sz.height / 4);
          ctx.beginPath();
          ctx.moveTo(left + sz.width - k, top); ctx.lineTo(left + sz.width - k, top + k); ctx.lineTo(left + sz.width, top + k);
          ctx.stroke();
          ctx.font = font; ctx.fillStyle = col.text; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
          var startY = y + k / 2 - ((sz.lines.length - 1) * G.DOC_LINE_H) / 2;
          sz.lines.forEach(function (ln, i) { ctx.fillText(ln, x, startY + i * G.DOC_LINE_H, sz.width - 2 * G.DOC_PAD); });
          ctx.restore();
        },
        nodeDimensions: { width: sz.width, height: sz.height },
      };
    };
  }

  /**
   * G-N0: vis に渡すノードの描画値を作る唯一の関数。
   * ctx: {tokens, selected, exporting, card(v2, colors, selected) → {image}}（カードの SVG は index.js が計測して作る）
   */
  function toVisNode(v2, ctx) {
    var t = ctx.tokens;
    var col = nodeColors(v2, t, !!ctx.exporting);
    var bw = num(v2.borderWidth, C.NODE_BORDER_WIDTH);
    var dashed = truthyFlag(v2.dashed);
    var shape = NODE_SHAPES.indexOf(v2.shape) >= 0 ? v2.shape : 'box';
    var base = {
      id: v2.id,
      v2: v2,
      fixed: false,
      shadow: false,
      borderWidth: bw,
      borderWidthSelected: C.SELECTED_NODE_BORDER,
      margin: G.NODE_MARGIN,
      color: {
        background: col.background,
        border: col.border,
        highlight: { background: col.background, border: t.accent },
        hover: { background: col.background, border: col.border },
      },
      font: { face: t.fontBody, size: C.NAME_FONT_PX, color: col.text, multi: 'markdown' },
    };
    if (isFrameNode(v2)) {              // 枠: vis には大きさだけ渡す（描くのは頁の beforeDrawing・drawFrame）
      base.shape = 'custom';
      base.ctxRenderer = frameRenderer(v2);
      base.label = ' ';
      base.shapeProperties = {};
      return base;
    }
    if (hasCard(v2) && typeof ctx.card === 'function') {
      var selected = !!ctx.selected && !ctx.exporting;
      var card = ctx.card(v2, col, selected);
      base.shape = 'image';
      base.image = card.image;
      base.label = '';                       // G-N4: 描画上だけ空（題名は SVG の中）
      base.shapeProperties = { useImageSize: true, useBorderWithImage: false };
      return base;
    }
    if (shape === 'document') {
      base.shape = 'custom';
      base.ctxRenderer = documentRenderer(v2, col, { font: t.fontBody, fontSize: C.NAME_FONT_PX, accent: t.accent,
                                                     borderWidth: bw, dashed: dashed });
      base.label = ' ';
      base.shapeProperties = {};
      return base;
    }
    base.shape = shape;
    var wc = posNum(v2.width), hc = posNum(v2.height);   // 大きさの指定（箱はこれより小さくならない）
    if (wc) base.widthConstraint = { minimum: wc };
    if (hc) base.heightConstraint = { minimum: hc };
    // G-N5: vis は空文字の更新でラベルを書き換えない。ノードのラベルに下地は無いので空白 1 文字で消す
    base.label = v2.label === '' ? ' ' : v2.label;
    base.shapeProperties = { borderRadius: truthyFlag(v2.rounded) ? C.NODE_RADIUS : 0,
                             borderDashes: dashed ? G.DASH_PATTERN.slice() : false };
    return base;
  }

  /** LS-8: 同じ 2 ノード間の本数と並び（向きを問わない組・DataSet の順）。 */
  function pairInfo(edgeList) {
    var groups = {};
    var info = {};
    edgeList.forEach(function (e) {
      var s = String(e.source), d = String(e.target);
      var key = s < d ? s + ' ' + d : d + ' ' + s;
      (groups[key] = groups[key] || []).push(e);
    });
    Object.keys(groups).forEach(function (key) {
      var g = groups[key];
      var u = key.split(' ')[0];
      g.forEach(function (e, i) {
        info[e.id] = { count: g.length, index: i, forward: String(e.source) === u, key: key,
                       selfLoop: String(e.source) === String(e.target) };
      });
    });
    return info;
  }

  /** LS-8 表 A・表 B: vis の smooth を 1 か所で決める。 */
  function smoothFor(lineShape, pair) {
    if (pair && pair.count >= 2 && !pair.selfLoop) {
      var cw = pair.index % 2 === 0;
      if (!pair.forward) cw = !cw;
      return { enabled: true, type: cw ? 'curvedCW' : 'curvedCCW',
               roundness: (Math.floor(pair.index / 2) + 1) * G.FAN_STEP };
    }
    if (KIT.effectiveLineShape(lineShape) === 'straight') return { enabled: false };
    return { enabled: true, type: 'cubicBezier', forceDirection: 'horizontal', roundness: G.C1_ROUNDNESS };
  }

  /** G-N6: vis 9.1.9 がラベルを原点に描く条件（終点が始点の左・高さの差が LABEL_FLAT_DY 未満）。 */
  function labelFlatLeftward(from, to) {
    if (!from || !to) return false;
    return to.x < from.x && Math.abs(from.y - to.y) < G.LABEL_FLAT_DY;
  }

  /**
   * G-N0: vis に渡すエッジの描画値を作る唯一の関数。
   * ctx: {tokens, exporting, pair, from, to（両端の位置・G-N6）, ghost（張り替え待ち・OP-11）}
   */
  function toVisEdge(v2, ctx) {
    var t = ctx.tokens;
    var c = edgeColor(v2, t, !!ctx.exporting);
    var flat = labelFlatLeftward(ctx.from, ctx.to);
    // G-N5: vis 9.1.9 は label の ""・null・undefined の更新で描いたラベルを消さない（実測 2026-09-15）。
    //       空白 1 文字に下地なしで渡すと消える。remove＋add は DataSet の順（LS-8 の組の並び）を変えるので使わない
    var empty = v2.label === '';
    return {
      id: v2.id,
      v2: v2,
      from: v2.source,
      to: v2.target,
      label: empty ? ' ' : v2.label,
      width: num(v2.width, C.EDGE_WIDTH),
      selectionWidth: C.SELECTED_EDGE_EXTRA,
      dashes: truthyFlag(v2.dashes),
      arrows: typeof v2.arrows === 'string' ? v2.arrows : 'to',
      color: { color: c, highlight: t.accent, hover: c, inherit: false, opacity: ctx.ghost ? 0.4 : 1 },
      smooth: smoothFor(v2.lineShape, ctx.pair),
      shadow: false,
      font: {
        face: t.fontBody, size: C.EDGE_LABEL_FONT_PX, color: ctx.exporting ? t.exportLabel : t.muted,
        background: empty ? 'none' : (ctx.exporting ? t.exportLabelBg : t.panel), strokeWidth: 0,
        align: flat ? 'horizontal' : 'top',
      },
    };
  }

  // ---------------------------------------------------------------- 幾何（LS-9・G-H0〜G-H2）

  /**
   * LS-9: vis 9.1.9 が smooth から描く線の幾何（同梱 vis-network.min.js の _getViaCoordinates を写した）。
   * 戻り値: {kind: "line", p0, p1} | {kind: "quad", p0, c, p1} | {kind: "cubic", p0, c1, c2, p1}
   */
  function edgeGeometry(from, to, smooth) {
    var p0 = { x: from.x, y: from.y };
    var p1 = { x: to.x, y: to.y };
    if (!smooth || smooth.enabled === false) return { kind: 'line', p0: p0, p1: p1 };
    var r = typeof smooth.roundness === 'number' ? smooth.roundness : 0.5;
    if (smooth.type === 'cubicBezier') {
      var dx = from.x - to.x, dy = from.y - to.y;
      var fd = smooth.forceDirection;
      if ((Math.abs(dx) > Math.abs(dy) || fd === true || fd === 'horizontal') && fd !== 'vertical') {
        return { kind: 'cubic', p0: p0, c1: { x: from.x - r * dx, y: from.y }, c2: { x: to.x + r * dx, y: to.y }, p1: p1 };
      }
      return { kind: 'cubic', p0: p0, c1: { x: from.x, y: from.y - r * dy }, c2: { x: to.x, y: to.y + r * dy }, p1: p1 };
    }
    if (smooth.type === 'curvedCW' || smooth.type === 'curvedCCW') {
      var ddx = to.x - from.x, ddy = from.y - to.y;
      var radius = Math.sqrt(ddx * ddx + ddy * ddy);
      var sign = smooth.type === 'curvedCW' ? 1 : -1;
      var ang = (Math.atan2(ddy, ddx) + (0.5 * sign * r + 0.5) * Math.PI) % (2 * Math.PI);
      return { kind: 'quad', p0: p0,
               c: { x: from.x + (0.5 * r + 0.5) * radius * Math.sin(ang), y: from.y + (0.5 * r + 0.5) * radius * Math.cos(ang) },
               p1: p1 };
    }
    return { kind: 'line', p0: p0, p1: p1 };
  }

  function pointAt(g, t) {
    var u = 1 - t;
    if (g.kind === 'cubic') {
      return { x: u * u * u * g.p0.x + 3 * u * u * t * g.c1.x + 3 * u * t * t * g.c2.x + t * t * t * g.p1.x,
               y: u * u * u * g.p0.y + 3 * u * u * t * g.c1.y + 3 * u * t * t * g.c2.y + t * t * t * g.p1.y };
    }
    if (g.kind === 'quad') {
      return { x: u * u * g.p0.x + 2 * u * t * g.c.x + t * t * g.p1.x, y: u * u * g.p0.y + 2 * u * t * g.c.y + t * t * g.p1.y };
    }
    return { x: g.p0.x + (g.p1.x - g.p0.x) * t, y: g.p0.y + (g.p1.y - g.p0.y) * t };
  }

  /** G-H0: 描いた枠。bb = getBoundingBox の値、pos = ノードの中心。 */
  function drawnFrame(bb, shape, pos) {
    if (!bb) return null;
    if (shape === 'diamond' && pos) {
      var half = pos.y - bb.top;
      return { left: pos.x - half, right: pos.x + half, top: pos.y - half, bottom: pos.y + half };
    }
    var inset = has(G.FRAME_INSET, shape) ? G.FRAME_INSET[shape] : G.FRAME_INSET.box;
    return { left: bb.left + inset, right: bb.right - inset, top: bb.top + inset, bottom: bb.bottom - inset };
  }

  /** G-H1（V1）: 張る ○ は描いた枠の上下左右の辺の中点から外側へ HANDLE_OUT。 */
  function handlePoints(frame) {
    if (!frame) return [];
    var cx = (frame.left + frame.right) / 2, cy = (frame.top + frame.bottom) / 2;
    var o = G.HANDLE_OUT;
    return [{ x: cx, y: frame.top - o, side: 'top' }, { x: frame.right + o, y: cy, side: 'right' },
            { x: cx, y: frame.bottom + o, side: 'bottom' }, { x: frame.left - o, y: cy, side: 'left' }];
  }

  /** vis 9.1.9 が線の太さで描く矢印の長さ（getArrowData: 15 × scale + 3 × width・scale は既定 1）。 */
  function arrowLen(width) {
    return 15 + 3 * num(width, C.EDGE_WIDTH);
  }

  function inside(frame, p) {
    return p.x >= frame.left && p.x <= frame.right && p.y >= frame.top && p.y <= frame.bottom;
  }

  /** 線が枠を出る（入る）t を二分探索する。lo 側が枠の中。 */
  function borderT(g, frame, lo, hi) {
    if (!frame || !inside(frame, pointAt(g, lo))) return lo;
    if (inside(frame, pointAt(g, hi))) return hi;
    for (var i = 0; i < 40; i++) {
      var mid = (lo + hi) / 2;
      if (inside(frame, pointAt(g, mid))) lo = mid; else hi = mid;
    }
    return (lo + hi) / 2;
  }

  var ARC_SAMPLES = 400;

  function arcTable(g, t0, t1) {
    var pts = [];
    var len = [0];
    var prev = pointAt(g, t0);
    pts.push({ t: t0, p: prev });
    for (var i = 1; i <= ARC_SAMPLES; i++) {
      var t = t0 + (t1 - t0) * i / ARC_SAMPLES;
      var p = pointAt(g, t);
      len.push(len[i - 1] + Math.sqrt((p.x - prev.x) * (p.x - prev.x) + (p.y - prev.y) * (p.y - prev.y)));
      pts.push({ t: t, p: p });
      prev = p;
    }
    return { pts: pts, len: len, total: len[len.length - 1] };
  }

  function pointAtLength(table, d) {
    var L = table.len;
    if (d <= 0) return table.pts[0].p;
    if (d >= table.total) return table.pts[table.pts.length - 1].p;
    for (var i = 1; i < L.length; i++) {
      if (L[i] >= d) {
        var f = (d - L[i - 1]) / ((L[i] - L[i - 1]) || 1);
        var a = table.pts[i - 1].p, b = table.pts[i].p;
        return { x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f };
      }
    }
    return table.pts[table.pts.length - 1].p;
  }

  /**
   * G-H2: 張り替え ○ 2 個。線が両端の描いた枠に届く点から、線に沿って内側へ arrowLen(width) + RECONNECT_EXTRA。
   * 線が短く 2 つが中点を越えるときは、両方とも中点から ±hitRadius。
   */
  function reconnectPoints(g, fromFrame, toFrame, width, hitRadius) {
    var tFrom = borderT(g, fromFrame, 0, 0.5);
    var tTo = 1 - borderT(reversed(g), toFrame, 0, 0.5);
    var table = arcTable(g, tFrom, tTo);
    var d = arrowLen(width) + G.RECONNECT_EXTRA;
    var a, b;
    if (2 * d > table.total) {
      var r = num(hitRadius, C.HANDLE_RADIUS);
      a = pointAtLength(table, table.total / 2 - r);
      b = pointAtLength(table, table.total / 2 + r);
    } else {
      a = pointAtLength(table, d);
      b = pointAtLength(table, table.total - d);
    }
    return [{ x: a.x, y: a.y, end: 'from' }, { x: b.x, y: b.y, end: 'to' }];
  }

  function reversed(g) {
    if (g.kind === 'cubic') return { kind: 'cubic', p0: g.p1, c1: g.c2, c2: g.c1, p1: g.p0 };
    if (g.kind === 'quad') return { kind: 'quad', p0: g.p1, c: g.c, p1: g.p0 };
    return { kind: 'line', p0: g.p1, p1: g.p0 };
  }

  /** 線が始点の枠を出る t0 と終点の枠に入る t1（書き出しで矢印の先端を枠の縁に置く・LS-9）。 */
  function borderParams(g, fromFrame, toFrame) {
    return { t0: borderT(g, fromFrame, 0, 0.5), t1: 1 - borderT(reversed(g), toFrame, 0, 0.5) };
  }

  function lerp(a, b, t) { return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t }; }

  /** 幾何の [t0, t1] の部分を同じ種類の曲線として切り出す（de Casteljau）。 */
  function subGeometry(g, t0, t1) {
    function splitRight(h, t) {        // [t, 1] を返す
      if (h.kind === 'cubic') {
        var ab = lerp(h.p0, h.c1, t), bc = lerp(h.c1, h.c2, t), cd = lerp(h.c2, h.p1, t);
        var abc = lerp(ab, bc, t), bcd = lerp(bc, cd, t), p = lerp(abc, bcd, t);
        return { kind: 'cubic', p0: p, c1: bcd, c2: cd, p1: h.p1 };
      }
      if (h.kind === 'quad') {
        var q0 = lerp(h.p0, h.c, t), q1 = lerp(h.c, h.p1, t);
        return { kind: 'quad', p0: lerp(q0, q1, t), c: q1, p1: h.p1 };
      }
      return { kind: 'line', p0: lerp(h.p0, h.p1, t), p1: h.p1 };
    }
    var right = splitRight(g, t0);
    var u = t0 >= 1 ? 0 : (t1 - t0) / (1 - t0);
    return reversed(splitRight(reversed(right), 1 - u));
  }

  /** SVG の path の d（LS-9 の書き出し用）。 */
  function geometryPath(g) {
    function f(v) { return Math.round(v * 100) / 100; }
    if (g.kind === 'cubic') {
      return 'M' + f(g.p0.x) + ',' + f(g.p0.y) + ' C' + f(g.c1.x) + ',' + f(g.c1.y) + ' ' + f(g.c2.x) + ',' + f(g.c2.y) + ' ' + f(g.p1.x) + ',' + f(g.p1.y);
    }
    if (g.kind === 'quad') {
      return 'M' + f(g.p0.x) + ',' + f(g.p0.y) + ' Q' + f(g.c.x) + ',' + f(g.c.y) + ' ' + f(g.p1.x) + ',' + f(g.p1.y);
    }
    return 'M' + f(g.p0.x) + ',' + f(g.p0.y) + ' L' + f(g.p1.x) + ',' + f(g.p1.y);
  }

  // ---------------------------------------------------------------- 置き場・全体表示・ホイール

  function gapOk(a, b, gap) {
    return a.right + gap <= b.left || b.right + gap <= a.left || a.bottom + gap <= b.top || b.bottom + gap <= a.top;
  }

  /**
   * G-E1: 新しいノードの中心。view = 表示領域（ユーザー単位の矩形）、size = 新しいノードの描いた枠の幅・高さ、
   * frames = 既存ノードの描いた枠、scale = 倍率。候補は中心から PLACE_STEP 刻みの正方形の輪
   * （輪の上辺の左から時計回り）を PLACE_RINGS 周まで。見つからなければ表示領域の中心。
   */
  function findPlacement(view, size, frames, scale) {
    var s = num(scale, 1) || 1;
    var m = G.PLACE_VIEW_MARGIN_PX / s;
    var inner = { left: view.left + m, right: view.right - m, top: view.top + m, bottom: view.bottom - m };
    var cx = (view.left + view.right) / 2, cy = (view.top + view.bottom) / 2;
    var hw = size.width / 2, hh = size.height / 2;
    function ok(x, y) {
      var f = { left: x - hw, right: x + hw, top: y - hh, bottom: y + hh };
      if (f.left < inner.left || f.right > inner.right || f.top < inner.top || f.bottom > inner.bottom) return false;
      for (var i = 0; i < frames.length; i++) if (frames[i] && !gapOk(f, frames[i], G.PLACE_GAP)) return false;
      return true;
    }
    var cands = ringCandidates(cx, cy);
    for (var i = 0; i < cands.length; i++) if (ok(cands[i].x, cands[i].y)) return { x: cands[i].x, y: cands[i].y, found: true };
    return { x: cx, y: cy, found: false };
  }

  function ringCandidates(cx, cy) {
    var out = [{ x: cx, y: cy }];
    var st = G.PLACE_STEP;
    for (var k = 1; k <= G.PLACE_RINGS; k++) {
      var n = 2 * k;
      var x0 = cx - k * st, y0 = cy - k * st;
      var j;
      for (j = 0; j < n; j++) out.push({ x: x0 + j * st, y: y0 });              // 上辺 左→右
      for (j = 0; j < n; j++) out.push({ x: cx + k * st, y: y0 + j * st });      // 右辺 上→下
      for (j = 0; j < n; j++) out.push({ x: cx + k * st - j * st, y: cy + k * st }); // 下辺 右→左
      for (j = 0; j < n; j++) out.push({ x: x0, y: cy + k * st - j * st });      // 左辺 下→上
    }
    return out;
  }

  /** F-S7・G-S3: 外接矩形が余白 24px を残して入る倍率と中心。bbox が null なら 1.0。 */
  function fitView(bbox, viewWidth, viewHeight) {
    if (!bbox) return { scale: 1, center: { x: viewWidth / 2, y: viewHeight / 2 } };
    var w = Math.max(bbox.right - bbox.left, 1e-6), h = Math.max(bbox.bottom - bbox.top, 1e-6);
    var m2 = 2 * G.FIT_MARGIN_PX;
    var z = Math.min(1, (viewWidth - m2) / w, (viewHeight - m2) / h);
    if (!(z >= C.ZOOM_MIN)) z = C.ZOOM_MIN;
    return { scale: z, center: { x: (bbox.left + bbox.right) / 2, y: (bbox.top + bbox.bottom) / 2 } };
  }

  /** OP-6: ホイールの差分を画面 px に（deltaMode 0 そのまま・1 ×16・2 ×表示の大きさ）。 */
  function wheelPixels(delta, deltaMode, pageSize) {
    var d = Number(delta) || 0;
    if (deltaMode === 1) return d * G.WHEEL_LINE_PX;
    if (deltaMode === 2) return d * (Number(pageSize) || 0);
    return d;
  }

  function nextId(prefix, ids) {
    var used = {};
    ids.forEach(function (id) { used[String(id)] = true; });
    for (var n = 1; ; n++) if (!used[prefix + n]) return prefix + n;
  }

  // ---------------------------------------------------------------- 公開

  var api = {
    G: G,
    NODE_SHAPES: NODE_SHAPES,
    canonicalHex: canonicalHex,
    isDefaultColor: isDefaultColor,
    edgeColorValue: edgeColorValue,
    stripPin: stripPin,
    normalizeNode: normalizeNode,
    normalizeEdge: normalizeEdge,
    nodePosition: nodePosition,
    serializeNode: serializeNode,
    serializeEdge: serializeEdge,
    nodeColors: nodeColors,
    edgeColor: edgeColor,
    escapeHtml: escapeHtml,
    cardInnerHtml: cardInnerHtml,
    cardSvgDataUri: cardSvgDataUri,
    hasCard: hasCard,
    toVisNode: toVisNode,
    toVisEdge: toVisEdge,
    pairInfo: pairInfo,
    smoothFor: smoothFor,
    labelFlatLeftward: labelFlatLeftward,
    edgeGeometry: edgeGeometry,
    pointAt: pointAt,
    geometryPath: geometryPath,
    borderParams: borderParams,
    subGeometry: subGeometry,
    drawnFrame: drawnFrame,
    posNum: posNum,
    isFrameNode: isFrameNode,
    frameSize: frameSize,
    frameStyle: frameStyle,
    drawFrame: drawFrame,
    onFrameChrome: onFrameChrome,
    frameContaining: frameContaining,
    documentSize: documentSize,
    customSize: customSize,
    documentPath: documentPath,
    handlePoints: handlePoints,
    arrowLen: arrowLen,
    reconnectPoints: reconnectPoints,
    findPlacement: findPlacement,
    ringCandidates: ringCandidates,
    fitView: fitView,
    wheelPixels: wheelPixels,
    nextId: nextId,
  };

  if (typeof module === 'object' && module && module.exports) module.exports = api;
  if (root) root.CompGraphModel = api;
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this));
