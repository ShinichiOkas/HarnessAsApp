/* slide-page.js — comp-slide の頁（共有ホワイトボード殻 CompScribe の上・canvas レイアウト）。
 *
 * - 左ペイン: 「スライド」/「ストーリーボード」/「台本・音声」/「読み辞書」タブ ＋ 状態バッジ付き一覧 ＋ 凡例
 * - 中央ペイン: 常時可視トップツールバー（ドロップダウンメニュー付）＋ 16:9 プレビュー＋ノート・音声・図形サマリー／各種エディタ
 * - 右ペイン: インスペクタ（選択要素詳細）＋ CompScribe 標準タブ（資料・履歴）＋ チャット
 * - ルートモーダル: Glossary・記法ヘルプ・声の設定・アイコン一覧・動画再生・動画検証
 */
(function () {
  'use strict';

  var LOG = '[comp-slide]';
  var CC = window.CompClient;
  var $ = function (id) { return document.getElementById(id); };

  var ROLE_LABELS = {
    cover: '表紙',
    section: '章扉',
    summary: '要約',
    body: '本論',
    wrapup: 'まとめ',
    next: '次のアクション',
  };

  var STATE_LABELS = {
    draft: '下書き',
    generated: '生成済',
    edited: '編集済',
  };

  var VOICE_LABELS = {
    'ja-JP-NanamiNeural': 'Nanami',
    'ja-JP-KeitaNeural': 'Keita',
    'ja-JP-AoiNeural': 'Aoi',
    'ja-JP-DaichiNeural': 'Daichi',
    'ja-JP-MayuNeural': 'Mayu',
    'ja-JP-NaokiNeural': 'Naoki',
    'ja-JP-ShioriNeural': 'Shiori',
    'en-US-AriaNeural': 'Aria',
    'en-US-GuyNeural': 'Guy',
  };

  var VERIFY_STATUS_LABELS = {
    fresh: { text: '最新', cls: 'ok' },
    stale: { text: '古い', cls: 'warn' },
    missing: { text: '未作成', cls: 'warn' },
    invalid: { text: '記法誤り', cls: 'err' },
    empty: { text: '台本なし', cls: '' },
  };

  var S = {
    doc: null,
    docId: '',
    mode: 'slide',        // 'slide' | 'storyboard' | 'script' | 'glossary'
    slideIdx: 0,          // 0-based index in deck_summary.slides
    cardIdx: 0,           // 0-based index in storyboard
    mediaState: null,     // comp_slide_media_state の結果
    mediaLoadedDocId: '',
    mediaStamp: 0,
    iconsCache: null,     // comp_slide_icons_list の結果
    videoPreviewOpen: false,
    openMenuKind: '',
    modalsBound: false,
    built: false,
    readonly: false,
    busy: false,
  };

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function clone(v) {
    return v == null ? v : JSON.parse(JSON.stringify(v));
  }

  function toast(msg) {
    var el = $('toast');
    if (!el) return;
    el.textContent = String(msg || '');
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.classList.remove('show'); }, 2800);
  }

  function band(text, kind) {
    if (text && window.CompScribe) CompScribe.say(text, kind || 'warn');
  }

  function call(name, args) {
    var fn = (window.CompScribe && CompScribe.callTool) || (CC && CC.callTool);
    if (!fn) {
      band('UI キット（CompClient / CompScribe）が読み込まれていません', 'err');
      return Promise.reject(new Error('no callTool'));
    }
    return fn(name, args || {}).then(function (r) {
      if (r && r.ok === false) {
        var msg = r.message || r.error || '操作に失敗しました';
        band(msg, 'err');
        throw new Error(msg);
      }
      return r;
    }).catch(function (e) {
      if (e && e.message) band(e.message, 'err');
      throw e;
    });
  }

  function slidesOf() {
    var ds = (S.doc && S.doc.deck_summary) || {};
    return Array.isArray(ds.slides) ? ds.slides : [];
  }

  function cardsOf() {
    return (S.doc && Array.isArray(S.doc.storyboard)) ? S.doc.storyboard : [];
  }

  function safeDocId() {
    var slides = slidesOf();
    for (var i = 0; i < slides.length; i++) {
      var u = String((slides[i] && slides[i].preview_url) || '');
      var m = u.match(/\/_sdk\/data\/previews\/([^/?#]+)\//);
      if (m && m[1]) return m[1];
    }
    var raw = String(S.docId || '').trim();
    return raw ? raw.replace(/[^A-Za-z0-9._-]+/g, '_') : '';
  }

  function isProtectedSlide(sl) {
    if (!sl) return false;
    if (sl.has_protected || sl.protected) return true;
    var shapes = Array.isArray(sl.shapes) ? sl.shapes : [];
    for (var i = 0; i < shapes.length; i++) {
      if (shapes[i] && (shapes[i].protected || shapes[i].is_protected)) return true;
    }
    return false;
  }

  function normalizeMediaSlide(msl, bsl, idx) {
    var src = msl || {};
    var base = bsl || {};
    var no = src.no || base.no || (idx + 1);
    var notes = src.notes != null ? String(src.notes) : String(base.notes || '');
    var issues = Array.isArray(src.issues) ? src.issues : [];
    var hasScript = src.has_script != null ? !!src.has_script : !!notes.trim();
    var audioFname = String(src.audio_filename || src.filename || '').trim();
    var audioUrl = String(src.audio_url || '').trim();
    if (!audioUrl && audioFname) {
      var sid = safeDocId();
      if (sid) {
        audioUrl = '/_sdk/data/media/' + encodeURIComponent(sid) + '/tts/' + encodeURIComponent(audioFname) + '?v=' + (S.mediaStamp || 1);
      }
    }
    var stale = src.stale === true || src.status === 'stale';
    var hasAudio = !!(audioUrl || audioFname || src.audio_exists);
    var status = src.status || (
      issues.length ? 'invalid'
        : (!hasScript ? 'empty'
          : (!hasAudio ? 'missing'
            : (stale ? 'stale' : 'fresh')))
    );
    return {
      no: no,
      slide_id: src.slide_id != null ? src.slide_id : base.slide_id,
      title: src.title || base.title || '',
      notes: notes,
      plain_text: src.plain_text != null ? String(src.plain_text) : '',
      issues: issues,
      has_script: hasScript,
      audio_filename: audioFname,
      audio_url: audioUrl,
      has_audio: hasAudio,
      duration_sec: src.duration_sec != null ? Number(src.duration_sec) : null,
      estimated_sec: src.estimated_sec != null ? Number(src.estimated_sec) : null,
      stale: stale,
      status: status,
    };
  }

  function mediaSlidesOf() {
    var baseSlides = slidesOf();
    var ms = S.mediaState;
    var raw = (ms && Array.isArray(ms.slides) && ms.slides.length) ? ms.slides : [];
    var count = Math.max(baseSlides.length, raw.length);
    var out = [];
    for (var i = 0; i < count; i++) {
      out.push(normalizeMediaSlide(raw[i], baseSlides[i], i));
    }
    return out;
  }

  function mediaSlideAt(idx) {
    var list = mediaSlidesOf();
    return list[idx] || null;
  }

  function videoInfoOf() {
    var ms = S.mediaState;
    var vid = (ms && ms.video) || null;
    if (!vid) return null;
    var fname = String(vid.filename || '').trim();
    var vurl = String(vid.video_url || '').trim();
    if (!vurl && vid.exists && fname) {
      var sid = safeDocId();
      if (sid) {
        vurl = '/_sdk/data/media/' + encodeURIComponent(sid) + '/video/' + encodeURIComponent(fname) + '?v=' + (S.mediaStamp || 1);
      }
    }
    var exists = !!(vid.exists || vurl || vid.video_path);
    return {
      exists: exists,
      filename: fname || (vid.video_path ? String(vid.video_path).split(/[\\/]/).pop() : ''),
      video_url: vurl,
      video_path: String(vid.video_path || ''),
      size: Number(vid.size || 0),
    };
  }

  function voiceInfoOf() {
    var v = (S.mediaState && S.mediaState.voice) || {};
    return {
      voice: String(v.voice || 'ja-JP-NanamiNeural'),
      rate: v.rate != null ? Number(v.rate) : 0,
      pitch: v.pitch != null ? Number(v.pitch) : 0,
    };
  }

  function voiceSummaryText() {
    var v = voiceInfoOf();
    var shortName = VOICE_LABELS[v.voice] || v.voice;
    var rSign = v.rate >= 0 ? '+' : '';
    var pSign = v.pitch >= 0 ? '+' : '';
    return shortName + ' / ' + rSign + v.rate + '% / ' + pSign + v.pitch + 'Hz';
  }

  function glossaryEntriesOf() {
    var ms = S.mediaState;
    if (!ms) return [];
    if (Array.isArray(ms.glossary)) return ms.glossary;
    if (ms.glossary && Array.isArray(ms.glossary.entries)) return ms.glossary.entries;
    return [];
  }

  function audioCountsOf() {
    var list = mediaSlidesOf();
    var c = { total: list.length, fresh: 0, stale: 0, missing: 0, invalid: 0, empty: 0 };
    for (var i = 0; i < list.length; i++) {
      var st = list[i].status;
      if (st === 'fresh') c.fresh++;
      else if (st === 'stale') c.stale++;
      else if (st === 'missing') c.missing++;
      else if (st === 'invalid') c.invalid++;
      else c.empty++;
    }
    c.needsTts = c.stale + c.missing;
    return c;
  }

  function fmtBytes(n) {
    var num = Number(n || 0);
    if (!num) return '';
    if (num < 1024) return num + ' B';
    if (num < 1024 * 1024) return (num / 1024).toFixed(1) + ' KB';
    return (num / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function fmtSec(n) {
    if (n == null || isNaN(n)) return '—';
    return Number(n).toFixed(1) + '秒';
  }

  function applyMediaState(r) {
    if (r && typeof r === 'object') {
      S.mediaState = r;
      S.mediaLoadedDocId = S.docId;
      S.mediaStamp = Date.now();
    }
    paintAll();
    paintGlossaryModal();
    syncSelection();
  }

  function loadMediaState(silent) {
    if (!S.docId) return Promise.resolve(null);
    return call('comp_slide_media_state', {}).then(function (r) {
      applyMediaState(r);
      return r;
    }).catch(function () {
      if (!silent) toast('メディア状態の取得に失敗しました');
      return null;
    });
  }

  function clampIndices() {
    var slides = slidesOf();
    if (slides.length === 0) S.slideIdx = 0;
    else if (S.slideIdx >= slides.length) S.slideIdx = slides.length - 1;
    else if (S.slideIdx < 0) S.slideIdx = 0;

    var cards = cardsOf();
    if (cards.length === 0) S.cardIdx = 0;
    else if (S.cardIdx >= cards.length) S.cardIdx = cards.length - 1;
    else if (S.cardIdx < 0) S.cardIdx = 0;
  }

  function currentSlideNo() {
    var sl = slidesOf()[S.slideIdx] || mediaSlideAt(S.slideIdx);
    return sl ? (sl.no || (S.slideIdx + 1)) : (S.slideIdx + 1);
  }

  function syncSelection() {
    if (!window.CompScribe || !CompScribe.select) return;
    if (S.mode === 'slide' || S.mode === 'script') {
      var sl = slidesOf()[S.slideIdx] || mediaSlideAt(S.slideIdx);
      CompScribe.select(sl ? { kind: S.mode, id: String(sl.no || (S.slideIdx + 1)) } : null);
    } else if (S.mode === 'storyboard') {
      var card = cardsOf()[S.cardIdx];
      CompScribe.select(card ? { kind: 'storyboard', id: card.sb_id } : null);
    } else {
      CompScribe.select({ kind: 'glossary', id: 'all' });
    }
  }

  function setBusy(flag) {
    S.busy = !!flag;
    if (window.CompScribe && CompScribe.busy) CompScribe.busy(S.busy);
    [
      'buildBtn', 'rerenderBtn', 'openPptBtn', 'iconsBtn',
      'menuScriptBtn', 'menuAudioBtn', 'menuVideoBtn', 'menuExportBtn',
      'ttsRunBtn', 'ttsOneBtn', 'stageTtsOneBtn', 'videoRunBtn',
      'scriptSaveBtn', 'glossAddBtn', 'mGlossSaveBtn', 'mVoiceSaveBtn', 'mVoiceSaveRunBtn',
      'mediaReloadBtn', 'mVerifyRerunBtn'
    ].forEach(function (id) {
      var el = $(id);
      if (el) el.disabled = S.busy;
    });
  }

  function setSelectValueWithFallback(sel, val) {
    if (!sel || !val || document.activeElement === sel) return;
    var hasOpt = false;
    for (var i = 0; i < sel.options.length; i++) {
      if (sel.options[i].value === val) { hasOpt = true; break; }
    }
    if (!hasOpt) {
      var opt = document.createElement('option');
      opt.value = val;
      opt.textContent = val;
      sel.appendChild(opt);
    }
    sel.value = val;
  }

  // ------------------------------------------------------------------
  // ドロップダウンメニュー
  // ------------------------------------------------------------------
  function closeMenu() {
    var menu = $('floatMenu');
    if (menu) {
      menu.classList.add('hidden');
      menu.innerHTML = '';
    }
    S.openMenuKind = '';
    document.querySelectorAll('.menu-trigger').forEach(function (btn) {
      btn.classList.remove('menu-open');
      btn.setAttribute('aria-expanded', 'false');
    });
  }

  function menuItemsFor(kind) {
    var slides = slidesOf();
    var hasSlides = slides.length > 0;
    var no = currentSlideNo();

    if (kind === 'script') {
      var glossCount = glossaryEntriesOf().length;
      return [
        {
          label: '全スライドの台本を下書きしてもらう',
          sub: 'AI に全枚分の読み上げ台本を依頼',
          disabled: !hasSlides,
          run: function () {
            sendNotifyToAi(0, '全スライドの読み上げ台本（スピーカーノート）を分かりやすく下書きしてください。', 'script');
          },
        },
        {
          label: '選択中のスライドの台本を書き直してもらう',
          sub: hasSlides ? ('スライド #' + no + ' の台本を AI に依頼') : 'スライドがありません',
          disabled: !hasSlides,
          run: function () {
            sendNotifyToAi(no, 'スライド #' + no + ' の読み上げ台本（スピーカーノート）を自然で聞き取りやすく書き直してください。', 'script');
          },
        },
        {
          label: '台本・音声エディタを開く',
          sub: '台本編集・音声試聴モードへ切替',
          run: function () {
            S.mode = 'script';
            paintAll();
            syncSelection();
            loadMediaState(true);
          },
        },
        { sep: true },
        {
          label: 'Glossary（用語と読み）…',
          sub: '現在 ' + glossCount + ' 件登録・どの画面からでも編集可能',
          run: openGlossaryModal,
        },
        {
          label: '記法ヘルプ（強調・間・音量・ルビ）',
          sub: '読み上げマークアップの完全早見表',
          run: function () { openModal('modalSyntax'); },
        },
      ];
    }

    if (kind === 'audio') {
      var cnt = audioCountsOf();
      var diffSub = !hasSlides
        ? 'スライドがありません'
        : (cnt.needsTts > 0
          ? ('未作成 ' + cnt.missing + ' 枚・古い ' + cnt.stale + ' 枚を合成')
          : (cnt.fresh > 0 ? 'すべて最新です（差分なし）' : '台本のあるスライドがありません'));
      return [
        {
          label: '音声を作る（変わった所だけ）',
          sub: diffSub,
          disabled: !hasSlides,
          run: function () { runTts({ force: false, slideNo: 0 }); },
        },
        {
          label: '選択スライドだけ作り直す',
          sub: hasSlides ? ('スライド #' + no + ' の音声を強制再合成') : 'スライドがありません',
          disabled: !hasSlides,
          run: function () { runTts({ force: true, slideNo: no }); },
        },
        {
          label: 'すべて作り直す',
          sub: '全スライドの音声を最初から再合成',
          disabled: !hasSlides,
          run: function () { runTts({ force: true, slideNo: 0 }); },
        },
        { sep: true },
        {
          label: '声の設定…',
          sub: voiceSummaryText(),
          run: openVoiceModal,
        },
      ];
    }

    if (kind === 'video') {
      var vid = videoInfoOf();
      var vidSub = (vid && vid.exists)
        ? ((vid.filename || 'deck.mp4') + (vid.size ? ' (' + fmtBytes(vid.size) + ')' : ''))
        : 'まだ動画が作成されていません';
      return [
        {
          label: '動画を作る（MP4）',
          sub: '古い・未作成の音声は先に自動合成します',
          disabled: !hasSlides,
          run: runVideo,
        },
        {
          label: '最後の動画を再生する',
          sub: vidSub,
          disabled: !(vid && vid.exists && vid.video_url),
          run: openVideoModal,
        },
        {
          label: '動画を検証する（verify）',
          sub: '台本・音声・動画の整合性チェック結果を表示',
          disabled: !hasSlides,
          run: openVerifyModal,
        },
      ];
    }

    if (kind === 'export') {
      var vid2 = videoInfoOf();
      return [
        {
          label: 'PPTX を別名で書き出し…',
          sub: 'PowerPoint ファイル (.pptx) を保存',
          run: runExportPptx,
        },
        {
          label: 'MP4 動画を書き出し…',
          sub: (vid2 && vid2.exists) ? '生成済みの最新 MP4 を保存' : '先に動画を作成してください',
          disabled: !(vid2 && vid2.exists),
          run: runExportVideo,
        },
        {
          label: 'PNG 一式をフォルダへ書き出し…',
          sub: '全スライドのプレビュー PNG をフォルダ出力',
          disabled: !hasSlides,
          run: runExportPngs,
        },
      ];
    }

    return [];
  }

  function openMenu(kind, triggerEl) {
    if (S.openMenuKind === kind) {
      closeMenu();
      return;
    }
    closeMenu();
    var menu = $('floatMenu');
    if (!menu || !triggerEl) return;
    var items = menuItemsFor(kind);
    if (!items.length) return;

    S.openMenuKind = kind;
    triggerEl.classList.add('menu-open');
    triggerEl.setAttribute('aria-expanded', 'true');

    menu.innerHTML = '';
    items.forEach(function (it) {
      if (it.sep) {
        var sep = document.createElement('div');
        sep.className = 'float-menu-sep';
        menu.appendChild(sep);
        return;
      }
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'float-menu-item';
      btn.setAttribute('role', 'menuitem');
      if (it.disabled || S.busy) btn.disabled = true;
      btn.innerHTML =
        '<span class="float-menu-label">' + esc(it.label) + '</span>' +
        (it.sub ? '<span class="float-menu-sub">' + esc(it.sub) + '</span>' : '');
      btn.addEventListener('click', function () {
        closeMenu();
        if (it.run) it.run();
      });
      menu.appendChild(btn);
    });

    menu.classList.remove('hidden');
    var rect = triggerEl.getBoundingClientRect();
    var mw = menu.offsetWidth || 260;
    var mh = menu.offsetHeight || 200;
    var left = Math.min(Math.max(8, rect.left), window.innerWidth - mw - 8);
    var top = rect.bottom + 4;
    if (top + mh > window.innerHeight - 8) {
      top = Math.max(8, rect.top - mh - 4);
    }
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
  }

  // ------------------------------------------------------------------
  // モーダル制御
  // ------------------------------------------------------------------
  function openModal(id) {
    closeMenu();
    var el = $(id);
    if (!el) return;
    el.classList.remove('hidden');
  }

  function closeModal(id) {
    var el = $(id);
    if (!el) return;
    el.classList.add('hidden');
    if (id === 'modalVideo') {
      var vp = $('mVideoPlayer');
      if (vp) {
        try { vp.pause(); } catch (e) { /* noop */ }
        vp.removeAttribute('src');
        try { vp.load(); } catch (e) { /* noop */ }
      }
    }
  }

  function closeTopModal() {
    var ids = ['modalVerify', 'modalVideo', 'modalIcons', 'modalVoice', 'modalSyntax', 'modalGlossary'];
    for (var i = 0; i < ids.length; i++) {
      var el = $(ids[i]);
      if (el && !el.classList.contains('hidden')) {
        closeModal(ids[i]);
        return true;
      }
    }
    return false;
  }

  function openGlossaryModal() {
    paintGlossaryModal();
    openModal('modalGlossary');
    if (!S.mediaState) loadMediaState(true);
    if ($('mGlossTermInp')) $('mGlossTermInp').focus();
  }

  function openVoiceModal() {
    var v = voiceInfoOf();
    setSelectValueWithFallback($('mVoiceSel'), v.voice);
    if ($('mVoiceRateInp')) $('mVoiceRateInp').value = String(v.rate);
    if ($('mVoicePitchInp')) $('mVoicePitchInp').value = String(v.pitch);
    openModal('modalVoice');
  }

  function openIconsModal() {
    var no = currentSlideNo();
    if ($('mIconsHint')) {
      $('mIconsHint').textContent = 'クリックするとスライド #' + no + ' へのアイコン追加を AI に依頼します';
    }
    openModal('modalIcons');
    if (S.iconsCache) {
      paintIconsModal();
      return;
    }
    if ($('mIconsGrid')) $('mIconsGrid').innerHTML = '<div class="muted">アイコン一覧を読み込んでいます…</div>';
    call('comp_slide_icons_list', {}).then(function (r) {
      S.iconsCache = Array.isArray(r && r.icons) ? r.icons : [];
      paintIconsModal();
    }).catch(function () {
      if ($('mIconsGrid')) $('mIconsGrid').innerHTML = '<div class="muted">アイコン一覧を取得できませんでした</div>';
    });
  }

  function openVideoModal() {
    var vid = videoInfoOf();
    if (!vid || !vid.exists || !vid.video_url) {
      toast('再生できる動画がまだありません。先に「動画を作る（MP4）」を実行してください。');
      return;
    }
    if ($('mVideoMeta')) {
      var parts = [];
      if (vid.filename) parts.push(vid.filename);
      if (vid.size) parts.push(fmtBytes(vid.size));
      $('mVideoMeta').textContent = parts.join(' / ');
    }
    var vp = $('mVideoPlayer');
    if (vp) {
      vp.src = vid.video_url;
      vp.currentTime = 0;
    }
    openModal('modalVideo');
    if (vp) {
      var p = vp.play();
      if (p && p.catch) p.catch(function () {});
    }
  }

  function openVerifyModal() {
    openModal('modalVerify');
    runVerify();
  }

  // ------------------------------------------------------------------
  // 描画
  // ------------------------------------------------------------------
  function paintAll() {
    if (!S.built) return;
    clampIndices();
    paintPalette();
    paintToolbar();
    paintMain();
  }

  function slideStatusBadgesHtml(sl, msl) {
    var pills = [];
    if (isProtectedSlide(sl)) {
      pills.push('<span class="badge-pill lock" title="保護要素を含むスライド">🔒保護</span>');
    }
    if (msl) {
      if (msl.issues && msl.issues.length) {
        pills.push('<span class="badge-pill err" title="台本マークアップの誤り">⚠記法誤り</span>');
      }
      if (msl.status === 'fresh') {
        var d = msl.duration_sec != null ? (' ' + Number(msl.duration_sec).toFixed(0) + 's') : '';
        pills.push('<span class="badge-pill ok" title="最新音声あり">🔊' + esc(d) + '</span>');
      } else if (msl.status === 'stale') {
        pills.push('<span class="badge-pill warn" title="台本更新後に音声未再合成">🔊古い</span>');
      } else if (msl.status === 'missing') {
        pills.push('<span class="badge-pill mute" title="台本あり・音声未作成">🔊未作成</span>');
      }
    }
    return pills.length ? ('<div class="thumb-badges">' + pills.join('') + '</div>') : '';
  }

  function paintPalette() {
    var listEl = $('palList');
    if (!listEl) return;
    var tabS = $('tabSlides');
    var tabSb = $('tabStoryboard');
    var tabSc = $('tabScript');
    var tabGl = $('tabGlossary');
    if (tabS) tabS.classList.toggle('active', S.mode === 'slide');
    if (tabSb) tabSb.classList.toggle('active', S.mode === 'storyboard');
    if (tabSc) tabSc.classList.toggle('active', S.mode === 'script');
    if (tabGl) tabGl.classList.toggle('active', S.mode === 'glossary');

    var addBtn = $('palAddCardBtn');
    if (addBtn) addBtn.style.display = S.mode === 'storyboard' ? '' : 'none';
    var legendEl = $('palLegend');
    if (legendEl) legendEl.classList.toggle('hidden', S.mode !== 'slide' && S.mode !== 'script');

    if (S.mode === 'slide') {
      var slides = slidesOf();
      var mSlides = mediaSlidesOf();
      if ($('palCount')) $('palCount').textContent = slides.length + ' 枚';
      if (!slides.length) {
        listEl.innerHTML = '<div class="muted" style="font-size:11px;padding:8px;">スライドなし</div>';
        return;
      }
      listEl.innerHTML = slides.map(function (sl, i) {
        var no = sl.no || (i + 1);
        var active = i === S.slideIdx ? ' active' : '';
        var thumb = sl.preview_url
          ? '<img src="' + esc(sl.preview_url) + '" alt="Slide ' + no + '" loading="lazy">'
          : '<span class="thumb-placeholder">未描画</span>';
        var badges = slideStatusBadgesHtml(sl, mSlides[i]);
        return (
          '<button type="button" class="thumb-item' + active + '" data-slide-idx="' + i + '">' +
          '<div class="thumb-box">' + thumb + '</div>' +
          '<div class="thumb-cap"><span class="thumb-no">#' + no + '</span>' +
          '<span class="thumb-title">' + esc(sl.title || '（無題）') + '</span></div>' +
          badges +
          '</button>'
        );
      }).join('');
    } else if (S.mode === 'storyboard') {
      var cards = cardsOf();
      if ($('palCount')) $('palCount').textContent = cards.length + ' カード';
      if (!cards.length) {
        listEl.innerHTML = '<div class="muted" style="font-size:11px;padding:8px;">カードなし</div>';
        return;
      }
      listEl.innerHTML = cards.map(function (c, i) {
        var active = i === S.cardIdx ? ' active' : '';
        var roleLbl = ROLE_LABELS[c.role] || c.role || 'body';
        var stLbl = STATE_LABELS[c.state] || c.state || 'draft';
        var stCls = c.state === 'generated' ? 'ok' : (c.state === 'edited' ? 'warn' : '');
        var pt0 = (c.points && c.points[0]) ? c.points[0] : '（要点なし）';
        return (
          '<button type="button" class="sb-card-item' + active + '" data-card-idx="' + i + '">' +
          '<div class="sb-card-top"><span class="thumb-no">#' + (i + 1) + '</span>' +
          '<span class="chip info">' + esc(roleLbl) + '</span>' +
          '<span class="chip ' + stCls + '">' + esc(stLbl) + '</span></div>' +
          '<div class="sb-card-title">' + esc(c.title || '（無題）') + '</div>' +
          '<div class="sb-card-sub">' + esc(pt0) + '</div>' +
          '</button>'
        );
      }).join('');
    } else if (S.mode === 'script') {
      var mList = mediaSlidesOf();
      var baseSlides = slidesOf();
      if ($('palCount')) $('palCount').textContent = mList.length + ' 枚';
      if (!mList.length) {
        listEl.innerHTML = '<div class="muted" style="font-size:11px;padding:8px;">スライドなし</div>';
        return;
      }
      listEl.innerHTML = mList.map(function (msl, i) {
        var no = msl.no || (i + 1);
        var active = i === S.slideIdx ? ' active' : '';
        var bsl = baseSlides[i] || {};
        var title = msl.title || bsl.title || '（無題）';
        var notes = String(msl.notes || '').replace(/\s+/g, ' ').trim();
        var badges = slideStatusBadgesHtml(bsl, msl);
        return (
          '<button type="button" class="script-pal-item' + active + '" data-slide-idx="' + i + '">' +
          '<div class="script-pal-top"><span class="thumb-no">#' + no + '</span>' + badges + '</div>' +
          '<div class="sb-card-title">' + esc(title) + '</div>' +
          '<div class="script-pal-sub">' + esc(notes ? notes.slice(0, 60) : '（台本なし）') + '</div>' +
          '</button>'
        );
      }).join('');
    } else {
      var entries = glossaryEntriesOf();
      if ($('palCount')) $('palCount').textContent = entries.length + ' 件';
      if (!entries.length) {
        listEl.innerHTML = '<div class="muted" style="font-size:11px;padding:8px;">用語なし</div>';
        return;
      }
      listEl.innerHTML = entries.map(function (e, i) {
        return (
          '<button type="button" class="sb-card-item" data-gloss-idx="' + i + '">' +
          '<div class="sb-card-title">' + esc(e.term || '') + '</div>' +
          '<div class="sb-card-sub">→ ' + esc(e.reading || '') + '</div>' +
          '</button>'
        );
      }).join('');
    }
  }

  function paintToolbar() {
    var slides = slidesOf();
    var counter = $('slideCounter');
    if (counter) {
      counter.textContent = slides.length ? ((S.slideIdx + 1) + ' / ' + slides.length) : '0 / 0';
    }
    if ($('prevSlideBtn')) $('prevSlideBtn').disabled = slides.length <= 1 || S.slideIdx <= 0;
    if ($('nextSlideBtn')) $('nextSlideBtn').disabled = slides.length <= 1 || S.slideIdx >= slides.length - 1;

    var themeSel = $('themeSel');
    var theme = (S.doc && S.doc.style && S.doc.style.theme) || 'clean';
    if (themeSel && document.activeElement !== themeSel) {
      themeSel.value = theme;
    }
  }

  function paintMain() {
    var slideView = $('slideView');
    var sbView = $('sbView');
    var scriptView = $('scriptView');
    var glossView = $('glossaryView');
    if (slideView) slideView.classList.toggle('hidden', S.mode !== 'slide');
    if (sbView) sbView.classList.toggle('hidden', S.mode !== 'storyboard');
    if (scriptView) scriptView.classList.toggle('hidden', S.mode !== 'script');
    if (glossView) glossView.classList.toggle('hidden', S.mode !== 'glossary');

    if (S.mode === 'slide') {
      paintSlideStage();
    } else if (S.mode === 'storyboard') {
      paintStoryboardEditor();
    } else if (S.mode === 'script') {
      paintScriptView();
    } else if (S.mode === 'glossary') {
      paintGlossaryView();
    }
  }

  function paintSlideStage() {
    var slides = slidesOf();
    var sl = slides[S.slideIdx] || null;
    var msl = mediaSlideAt(S.slideIdx);
    var img = $('slidePreviewImg');
    var empty = $('stageEmpty');
    var notesEl = $('slideNotesView');
    var shapesEl = $('slideShapesView');
    var badgeEl = $('shapeCountBadge');
    var audioChip = $('stageAudioChip');
    var audioWrap = $('stageAudioWrap');
    var audioPlayer = $('stageAudioPlayer');
    var issuesBox = $('stageIssuesBox');
    var ttsOneBtn = $('stageTtsOneBtn');

    if (!sl) {
      if (img) { img.classList.add('hidden'); img.removeAttribute('src'); }
      if (empty) empty.classList.remove('hidden');
      if (notesEl) notesEl.textContent = '（ノートなし）';
      if (shapesEl) shapesEl.textContent = '（図形なし）';
      if (badgeEl) badgeEl.textContent = '';
      if (audioChip) { audioChip.className = 'chip'; audioChip.textContent = '—'; }
      if (audioWrap) audioWrap.classList.add('hidden');
      if (issuesBox) issuesBox.classList.add('hidden');
      if (ttsOneBtn) ttsOneBtn.disabled = true;
      return;
    }

    if (ttsOneBtn) ttsOneBtn.disabled = S.busy;

    if (sl.preview_url && img) {
      img.src = sl.preview_url;
      img.classList.remove('hidden');
      if (empty) empty.classList.add('hidden');
    } else {
      if (img) img.classList.add('hidden');
      if (empty) {
        empty.classList.remove('hidden');
        empty.querySelector('.stage-empty-title').textContent = 'スライド #' + (sl.no || (S.slideIdx + 1)) + '（プレビュー未描画）';
      }
    }

    var nt = String((msl && msl.notes) || sl.notes || '').trim();
    if (notesEl) notesEl.textContent = nt || '（ノートなし）';

    if (audioChip) {
      audioChip.className = 'chip';
      if (msl && msl.issues && msl.issues.length) {
        audioChip.classList.add('err');
        audioChip.textContent = '⚠ 記法誤り (' + msl.issues.length + ')';
      } else if (msl && msl.status === 'fresh') {
        audioChip.classList.add('ok');
        audioChip.textContent = '🔊 最新' + (msl.duration_sec != null ? (' (' + fmtSec(msl.duration_sec) + ')') : '');
      } else if (msl && msl.status === 'stale') {
        audioChip.classList.add('warn');
        audioChip.textContent = '🔊 古い（要再合成）';
      } else if (msl && msl.status === 'missing') {
        audioChip.textContent = '🔊 未作成';
      } else {
        audioChip.textContent = '台本なし';
      }
    }

    if (issuesBox) {
      var iss = (msl && Array.isArray(msl.issues)) ? msl.issues : [];
      if (iss.length) {
        issuesBox.classList.remove('hidden');
        issuesBox.textContent = '⚠ 記法エラー: ' + iss.map(function (it) {
          return typeof it === 'string' ? it : (it.message || it.detail || JSON.stringify(it));
        }).join(' / ');
      } else {
        issuesBox.classList.add('hidden');
        issuesBox.textContent = '';
      }
    }

    if (audioWrap && audioPlayer) {
      if (msl && msl.audio_url) {
        audioWrap.classList.remove('hidden');
        if (audioPlayer.dataset.url !== msl.audio_url) {
          audioPlayer.dataset.url = msl.audio_url;
          audioPlayer.src = msl.audio_url;
        }
      } else {
        audioWrap.classList.add('hidden');
        if (audioPlayer.dataset.url) {
          audioPlayer.dataset.url = '';
          audioPlayer.removeAttribute('src');
        }
      }
    }

    var shapes = Array.isArray(sl.shapes) ? sl.shapes : [];
    if (badgeEl) badgeEl.textContent = '(' + shapes.length + ' 件)';
    if (shapesEl) {
      if (!shapes.length) {
        shapesEl.textContent = '（図形なし）';
      } else {
        shapesEl.innerHTML = shapes.map(function (sh) {
          var kind = sh.kind || sh.type || 'shape';
          var name = sh.name || ('#' + (sh.shape_id || '?'));
          var txt = String(sh.text || '').replace(/\s+/g, ' ').trim();
          var lockMark = (sh.protected || sh.is_protected) ? '<span class="badge-pill lock">🔒</span>' : '';
          return (
            '<div class="shape-row">' +
            lockMark +
            '<span class="shape-kind">[' + esc(kind) + ']</span>' +
            '<span>' + esc(name) + '</span>' +
            (txt ? '<span class="shape-txt">— ' + esc(txt.slice(0, 80)) + '</span>' : '') +
            '</div>'
          );
        }).join('');
      }
    }
  }

  function paintStoryboardEditor() {
    var doc = S.doc || {};
    if ($('deckTitleInp') && document.activeElement !== $('deckTitleInp')) $('deckTitleInp').value = doc.title || '';
    if ($('deckGoalInp') && document.activeElement !== $('deckGoalInp')) $('deckGoalInp').value = doc.goal || '';
    if ($('deckAudienceInp') && document.activeElement !== $('deckAudienceInp')) $('deckAudienceInp').value = doc.audience || '';

    var cards = cardsOf();
    var emptyEl = $('sbEmpty');
    var formEl = $('sbForm');
    if (!cards.length) {
      if (emptyEl) emptyEl.classList.remove('hidden');
      if (formEl) formEl.classList.add('hidden');
      return;
    }
    if (emptyEl) emptyEl.classList.add('hidden');
    if (formEl) formEl.classList.remove('hidden');

    var c = cards[S.cardIdx];
    if (!c) return;
    if ($('sbCardBadge')) $('sbCardBadge').textContent = '#' + (S.cardIdx + 1) + ' (' + c.sb_id + ')';
    if ($('sbRoleSel') && document.activeElement !== $('sbRoleSel')) $('sbRoleSel').value = c.role || 'body';
    if ($('sbTitleInp') && document.activeElement !== $('sbTitleInp')) $('sbTitleInp').value = c.title || '';
    if ($('sbPointsTa') && document.activeElement !== $('sbPointsTa')) {
      $('sbPointsTa').value = Array.isArray(c.points) ? c.points.join('\n') : '';
    }
    if ($('sbVisualTa') && document.activeElement !== $('sbVisualTa')) $('sbVisualTa').value = c.visual || '';
    if ($('sbScriptTa') && document.activeElement !== $('sbScriptTa')) $('sbScriptTa').value = c.script || '';
    if ($('sbMoveUpBtn')) $('sbMoveUpBtn').disabled = S.cardIdx <= 0;
    if ($('sbMoveDownBtn')) $('sbMoveDownBtn').disabled = S.cardIdx >= cards.length - 1;
  }

  function paintScriptView() {
    var v = voiceInfoOf();
    setSelectValueWithFallback($('voiceSel'), v.voice);
    if ($('voiceRateInp') && document.activeElement !== $('voiceRateInp')) {
      $('voiceRateInp').value = String(v.rate);
    }
    if ($('voicePitchInp') && document.activeElement !== $('voicePitchInp')) {
      $('voicePitchInp').value = String(v.pitch);
    }

    var vid = videoInfoOf();
    var vidBar = $('videoInfoBar');
    var vidWrap = $('videoPlayerWrap');
    var vidPlayer = $('videoPlayer');
    if (vid && vid.exists) {
      if (vidBar) vidBar.classList.remove('hidden');
      if ($('videoInfoName')) $('videoInfoName').textContent = vid.filename || vid.video_path || 'deck.mp4';
      if ($('videoInfoMeta')) {
        var metaParts = [];
        if (vid.size) metaParts.push(fmtBytes(vid.size));
        if (vid.video_path) metaParts.push(vid.video_path);
        $('videoInfoMeta').textContent = metaParts.join(' — ');
      }
      if ($('videoToggleBtn')) {
        $('videoToggleBtn').style.display = vid.video_url ? '' : 'none';
        $('videoToggleBtn').textContent = S.videoPreviewOpen ? '▼ プレビューを閉じる' : '▶ プレビュー表示';
      }
      if (vidWrap) vidWrap.classList.toggle('hidden', !S.videoPreviewOpen || !vid.video_url);
      if (vidPlayer && vid.video_url && S.videoPreviewOpen) {
        if (vidPlayer.dataset.url !== vid.video_url) {
          vidPlayer.dataset.url = vid.video_url;
          vidPlayer.src = vid.video_url;
        }
      }
    } else {
      if (vidBar) vidBar.classList.add('hidden');
      if (vidWrap) vidWrap.classList.add('hidden');
    }

    var mSlides = mediaSlidesOf();
    var emptyEl = $('scriptEmpty');
    var cardEl = $('scriptCard');
    if (!mSlides.length) {
      if (emptyEl) emptyEl.classList.remove('hidden');
      if (cardEl) cardEl.classList.add('hidden');
      return;
    }
    if (emptyEl) emptyEl.classList.add('hidden');
    if (cardEl) cardEl.classList.remove('hidden');

    var idx = Math.min(S.slideIdx, mSlides.length - 1);
    var msl = mSlides[idx];
    if ($('scriptSlideBadge')) $('scriptSlideBadge').textContent = '#' + msl.no;
    if ($('scriptSlideTitle')) $('scriptSlideTitle').textContent = msl.title || '（無題）';

    var stEl = $('scriptAudioStatus');
    if (stEl) {
      stEl.className = 'chip';
      if (msl.issues.length) {
        stEl.classList.add('err');
        stEl.textContent = '⚠ 記法誤り (' + msl.issues.length + ')';
      } else if (msl.status === 'fresh') {
        stEl.classList.add('ok');
        stEl.textContent = '🔊 最新' + (msl.duration_sec != null ? (' (' + fmtSec(msl.duration_sec) + ')') : '');
      } else if (msl.status === 'stale') {
        stEl.classList.add('warn');
        stEl.textContent = '🔊 古い（要再合成）';
      } else if (msl.status === 'missing') {
        stEl.textContent = '🔊 未作成';
      } else {
        stEl.textContent = '台本なし';
      }
    }

    if ($('scriptSyntaxHint') && S.mediaState && S.mediaState.syntax_summary) {
      $('scriptSyntaxHint').textContent = S.mediaState.syntax_summary;
    }

    var ta = $('scriptTa');
    if (ta && document.activeElement !== ta) {
      ta.value = msl.notes || '';
    }

    var issuesBox = $('scriptIssuesBox');
    var issuesList = $('scriptIssuesList');
    if (issuesBox && issuesList) {
      if (msl.issues.length) {
        issuesBox.classList.remove('hidden');
        issuesList.innerHTML = msl.issues.map(function (it) {
          var msg = typeof it === 'string' ? it : (it.message || it.detail || JSON.stringify(it));
          return '<li>' + esc(msg) + '</li>';
        }).join('');
      } else {
        issuesBox.classList.add('hidden');
        issuesList.innerHTML = '';
      }
    }

    var audioBox = $('scriptAudioBox');
    var audioPlayer = $('scriptAudioPlayer');
    var audioMeta = $('scriptAudioMeta');
    if (audioBox && audioPlayer) {
      if (msl.audio_url) {
        audioBox.classList.remove('hidden');
        if (audioPlayer.dataset.url !== msl.audio_url) {
          audioPlayer.dataset.url = msl.audio_url;
          audioPlayer.src = msl.audio_url;
        }
        if (audioMeta) {
          var am = [];
          if (msl.audio_filename) am.push(msl.audio_filename);
          if (msl.duration_sec != null) am.push(Number(msl.duration_sec).toFixed(2) + ' 秒');
          if (msl.stale) am.push('※台本が変更されています');
          audioMeta.textContent = am.join(' / ');
        }
      } else {
        audioBox.classList.add('hidden');
        if (audioPlayer.dataset.url) {
          audioPlayer.dataset.url = '';
          audioPlayer.removeAttribute('src');
        }
      }
    }

    var plainBox = $('scriptPlainBox');
    var plainBody = $('scriptPlainBody');
    if (plainBox && plainBody) {
      var pt = String(msl.plain_text || '').trim();
      if (pt) {
        plainBox.classList.remove('hidden');
        plainBody.textContent = pt;
      } else {
        plainBox.classList.add('hidden');
      }
    }
  }

  function renderGlossaryRows(tbody, includeEditBtn) {
    if (!tbody) return;
    var entries = glossaryEntriesOf();
    if (!entries.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="muted gloss-empty-cell">登録された用語はありません</td></tr>';
      return;
    }
    tbody.innerHTML = entries.map(function (e, i) {
      var term = String(e.term || '');
      var editHtml = includeEditBtn
        ? '<button type="button" class="btn xs" data-gloss-edit="' + i + '">編集</button> '
        : '';
      return (
        '<tr>' +
        '<td><strong>' + esc(term) + '</strong></td>' +
        '<td>' + esc(e.reading || '') + '</td>' +
        '<td class="muted">' + esc(e.note || '') + '</td>' +
        '<td class="' + (includeEditBtn ? 'gloss-op-col-wide' : 'gloss-op-col') + '">' +
        editHtml +
        '<button type="button" class="btn xs danger" data-gloss-del="' + esc(term) + '">削除</button>' +
        '</td>' +
        '</tr>'
      );
    }).join('');
  }

  function paintGlossaryView() {
    var entries = glossaryEntriesOf();
    if ($('glossCountBadge')) $('glossCountBadge').textContent = entries.length + ' 件';
    renderGlossaryRows($('glossTableBody'), true);
  }

  function paintGlossaryModal() {
    var entries = glossaryEntriesOf();
    if ($('mGlossCountBadge')) $('mGlossCountBadge').textContent = entries.length + ' 件';
    renderGlossaryRows($('mGlossTableBody'), true);
  }

  function paintIconsModal() {
    var grid = $('mIconsGrid');
    if (!grid) return;
    var all = Array.isArray(S.iconsCache) ? S.iconsCache : [];
    var q = String(($('mIconsSearchInp') && $('mIconsSearchInp').value) || '').trim().toLowerCase();
    var filtered = all.filter(function (ic) {
      if (!q) return true;
      return String(ic.name || '').toLowerCase().indexOf(q) >= 0 ||
        String(ic.category || '').toLowerCase().indexOf(q) >= 0;
    });
    if ($('mIconsCount')) $('mIconsCount').textContent = filtered.length + ' / ' + all.length + ' 個';
    if (!filtered.length) {
      grid.innerHTML = '<div class="muted">該当するアイコンがありません</div>';
      return;
    }
    grid.innerHTML = filtered.map(function (ic) {
      var name = String(ic.name || '');
      var cat = String(ic.category || '');
      return (
        '<button type="button" class="icon-tile" data-icon-name="' + esc(name) + '" title="' + esc(name) + ' をスライドへ追加依頼">' +
        '<div class="icon-svg-box">' + (ic.svg || '') + '</div>' +
        '<span class="icon-name">' + esc(name) + '</span>' +
        (cat ? '<span class="icon-cat">' + esc(cat) + '</span>' : '') +
        '</button>'
      );
    }).join('');
  }

  function paintVerifyReport(r) {
    var badge = $('mVerifyBadge');
    var body = $('mVerifyBody');
    if (!body) return;
    if (!r) {
      body.innerHTML = '<div class="muted">検証結果を取得できませんでした</div>';
      return;
    }
    var ready = !!r.ready_for_video;
    if (badge) {
      badge.className = 'chip ' + (ready ? 'ok' : 'warn');
      badge.textContent = ready ? '✅ 動画作成 OK' : '⚠ 要確認';
    }
    var vid = r.video || {};
    var vidText = vid.exists
      ? ((vid.filename || 'deck.mp4') + (vid.size ? ' (' + fmtBytes(vid.size) + ')' : ''))
      : '未作成';
    var rows = Array.isArray(r.slides) ? r.slides : [];
    var issues = Array.isArray(r.issues) ? r.issues : [];

    var html =
      '<div class="verify-summary-grid">' +
      '<div class="verify-stat"><span class="verify-stat-k">スライド総数</span><span class="verify-stat-v">' + esc(r.slide_count || 0) + ' 枚</span></div>' +
      '<div class="verify-stat"><span class="verify-stat-k">最新音声</span><span class="verify-stat-v">' + esc(r.fresh_count || 0) + ' 枚</span></div>' +
      '<div class="verify-stat"><span class="verify-stat-k">古い / 未作成</span><span class="verify-stat-v">' + esc((r.stale_count || 0) + ' / ' + (r.missing_count || 0)) + '</span></div>' +
      '<div class="verify-stat"><span class="verify-stat-k">記法誤り</span><span class="verify-stat-v">' + esc(r.invalid_count || 0) + ' 枚</span></div>' +
      '<div class="verify-stat"><span class="verify-stat-k">推定総尺</span><span class="verify-stat-v">' + esc(fmtSec(r.estimated_total_sec)) + '</span></div>' +
      '<div class="verify-stat"><span class="verify-stat-k">最新動画</span><span class="verify-stat-v" style="font-size:11px">' + esc(vidText) + '</span></div>' +
      '</div>';

    if (issues.length) {
      html += '<div class="issues-box"><div class="issues-title">⚠ 台本マークアップの確認事項 (' + issues.length + ' 件)</div><ul class="issues-list">';
      issues.forEach(function (it) {
        var msg = typeof it === 'string' ? it : (it.message || it.detail || JSON.stringify(it));
        var slNo = it && it.slide_no ? ('#' + it.slide_no + ': ') : '';
        html += '<li>' + esc(slNo + msg) + '</li>';
      });
      html += '</ul></div>';
    }

    html += '<div class="gloss-table-wrap"><table class="gloss-table"><thead><tr>' +
      '<th>#</th><th>状態</th><th>音声尺 / 推定</th><th>音声ファイル</th></tr></thead><tbody>';
    if (!rows.length) {
      html += '<tr><td colspan="4" class="muted gloss-empty-cell">スライドがありません</td></tr>';
    } else {
      rows.forEach(function (sl) {
        var meta = VERIFY_STATUS_LABELS[sl.status] || { text: sl.status || '—', cls: '' };
        var dur = sl.duration_sec > 0 ? fmtSec(sl.duration_sec) : (sl.estimated_sec > 0 ? ('推定 ' + fmtSec(sl.estimated_sec)) : '—');
        html +=
          '<tr>' +
          '<td><strong>#' + esc(sl.no) + '</strong></td>' +
          '<td><span class="chip ' + meta.cls + '">' + esc(meta.text) + '</span></td>' +
          '<td>' + esc(dur) + '</td>' +
          '<td class="muted">' + esc(sl.filename || '—') + '</td>' +
          '</tr>';
      });
    }
    html += '</tbody></table></div>';
    body.innerHTML = html;
  }

  // ------------------------------------------------------------------
  // ホワイトボード書込・ツール呼び出しアクション
  // ------------------------------------------------------------------
  function writeOps(ops, note) {
    if (!window.CompScribe || !ops || !ops.length) return Promise.resolve({ ok: false });
    return CompScribe.write(ops, { note: note || '' }).then(function (r) {
      if (r && r.ok !== false) toast('保存しました');
      return r;
    });
  }

  function saveDeckMeta() {
    var ops = [];
    var t = $('deckTitleInp').value.trim();
    var g = $('deckGoalInp').value.trim();
    var a = $('deckAudienceInp').value.trim();
    if (t && t !== (S.doc.title || '')) ops.push({ action: 'set', key: 'title', value: t });
    if (g !== (S.doc.goal || '')) ops.push({ action: 'set', key: 'goal', value: g });
    if (a !== (S.doc.audience || '')) ops.push({ action: 'set', key: 'audience', value: a });
    if (!ops.length) { toast('変更はありません'); return; }
    writeOps(ops, 'デッキメタ情報を更新');
  }

  function addCard() {
    var cards = cardsOf();
    var role = cards.length === 0 ? 'cover' : 'body';
    var title = cards.length === 0 ? ((S.doc && S.doc.title) || '表紙タイトル') : ('新しいスライド ' + (cards.length + 1));
    S.cardIdx = cards.length;
    writeOps([
      { action: 'sb_add', card: { role: role, title: title, points: [], visual: '', script: '' } }
    ], 'カードを追加');
  }

  function saveCurrentCard() {
    var cards = cardsOf();
    var c = cards[S.cardIdx];
    if (!c) return;
    var points = $('sbPointsTa').value.split(/\r?\n/).map(function (s) { return s.trim(); }).filter(Boolean);
    var patch = {
      role: $('sbRoleSel').value || 'body',
      title: $('sbTitleInp').value.trim() || ('スライド ' + (S.cardIdx + 1)),
      points: points,
      visual: $('sbVisualTa').value.trim(),
      script: $('sbScriptTa').value.trim(),
      state: c.state === 'generated' ? 'edited' : (c.state || 'draft'),
    };
    writeOps([{ action: 'sb_update', sb_id: c.sb_id, patch: patch }], 'ストーリーボードカードを更新');
  }

  function deleteCurrentCard() {
    var cards = cardsOf();
    var c = cards[S.cardIdx];
    if (!c) return;
    if (S.cardIdx > 0) S.cardIdx -= 1;
    writeOps([{ action: 'sb_delete', sb_id: c.sb_id }], 'カードを削除');
  }

  function moveCurrentCard(delta) {
    var cards = cardsOf();
    var c = cards[S.cardIdx];
    if (!c) return;
    var toIdx = S.cardIdx + delta;
    if (toIdx < 0 || toIdx >= cards.length) return;
    S.cardIdx = toIdx;
    writeOps([{ action: 'sb_move', sb_id: c.sb_id, to_index: toIdx }], 'カードの順序を変更');
  }

  function runBuildFromStoryboard() {
    var theme = $('themeSel') ? $('themeSel').value : 'clean';
    setBusy(true);
    toast('ストーリーボードから PPTX を生成しています…');
    call('comp_slide_build_from_storyboard_ui', { replace: true, theme: theme }).then(function (r) {
      S.mode = 'slide';
      S.slideIdx = 0;
      toast('PPTX を生成しました（' + (r.slide_count || 0) + ' 枚）');
      return loadMediaState(true);
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function runRerender() {
    setBusy(true);
    toast('プレビューを再描画しています…');
    call('comp_slide_rerender', { renderer: 'auto' }).then(function () {
      toast('プレビューを更新しました');
      return loadMediaState(true);
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function safeDeckFilename() {
    return ((S.doc && S.doc.title) || 'deck').replace(/[<>:"/\\|?*]+/g, '_');
  }

  function runExportPptx() {
    var fname = safeDeckFilename() + '.pptx';
    var doExport = function (path) {
      setBusy(true);
      call('comp_slide_export_pptx_dialog', { path: path || '' }).then(function (r) {
        toast('PPTX を書き出しました: ' + (r.path || fname));
      }).catch(function () {}).finally(function () {
        setBusy(false);
      });
    };
    if (CC && CC.dialog) {
      CC.dialog('save', { save_filename: fname, file_types: ['PowerPoint (*.pptx)'] }).then(function (d) {
        if (d && d.status === 'ok') doExport(d.path);
        else if (d && d.status === 'no_dialog') doExport('');
      }).catch(function () { doExport(''); });
    } else {
      doExport('');
    }
  }

  function runExportVideo() {
    var fname = safeDeckFilename() + '.mp4';
    var doExport = function (path) {
      setBusy(true);
      call('comp_slide_export_video', { path: path || '' }).then(function (r) {
        toast('MP4 を書き出しました: ' + (r.path || fname));
      }).catch(function () {}).finally(function () {
        setBusy(false);
      });
    };
    if (CC && CC.dialog) {
      CC.dialog('save', { save_filename: fname, file_types: ['MP4 動画 (*.mp4)'] }).then(function (d) {
        if (d && d.status === 'ok') doExport(d.path);
        else if (d && d.status === 'no_dialog') doExport('');
      }).catch(function () { doExport(''); });
    } else {
      doExport('');
    }
  }

  function runExportPngs() {
    var doExport = function (folder) {
      setBusy(true);
      call('comp_slide_export_pngs', { folder: folder || '' }).then(function (r) {
        toast('PNG ' + (r.count || 0) + ' 枚を書き出しました: ' + (r.folder || ''));
      }).catch(function () {}).finally(function () {
        setBusy(false);
      });
    };
    if (CC && CC.dialog) {
      CC.dialog('folder', {}).then(function (d) {
        if (d && d.status === 'ok') doExport(d.path);
        else if (d && d.status === 'no_dialog') doExport('');
      }).catch(function () { doExport(''); });
    } else {
      doExport('');
    }
  }

  function runOpenPowerPoint() {
    call('comp_slide_open_powerpoint', {}).then(function (r) {
      if (r && r.opened) toast('PowerPoint で開きました');
      else if (r && r.message) toast(r.message);
    }).catch(function () {});
  }

  function sendNotifyToAi(slideNo, message, mode) {
    return call('comp_slide_notify_ui', {
      slide_no: slideNo || 0,
      message: message || '',
      mode: mode || S.mode,
    }).then(function (r) {
      if (r && r.listening) toast('AI へ送信しました（ライブ応答待ち）');
      else toast('チャットへ記録しました（comp_slide_listen 待機時に処理されます）');
      return r;
    }).catch(function () {});
  }

  function sendAskAi() {
    var msg = ($('askInput') && $('askInput').value || '').trim();
    var no = (S.mode === 'slide' || S.mode === 'script') ? currentSlideNo() : (S.cardIdx + 1);
    sendNotifyToAi(no, msg, S.mode).then(function () {
      if ($('askInput')) $('askInput').value = '';
      if ($('askBar')) $('askBar').classList.add('hidden');
    });
  }

  function saveCurrentScript() {
    var msl = mediaSlideAt(S.slideIdx);
    if (!msl) { toast('保存対象のスライドがありません'); return; }
    var no = msl.no;
    var text = $('scriptTa') ? $('scriptTa').value : '';
    setBusy(true);
    call('comp_slide_script_save', { slide_no: no, text: text }).then(function (r) {
      applyMediaState(r);
      toast('スライド #' + no + ' の台本を保存しました');
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function runTts(opts) {
    opts = opts || {};
    var v = voiceInfoOf();
    var voice = opts.voice || ($('voiceSel') && S.mode === 'script' ? $('voiceSel').value : v.voice);
    var rate = opts.rate != null ? opts.rate : ($('voiceRateInp') && S.mode === 'script' ? (parseInt($('voiceRateInp').value, 10) || 0) : v.rate);
    var pitch = opts.pitch != null ? opts.pitch : ($('voicePitchInp') && S.mode === 'script' ? (parseInt($('voicePitchInp').value, 10) || 0) : v.pitch);
    var slideNo = opts.slideNo ? Number(opts.slideNo) : 0;
    var force = !!opts.force;
    setBusy(true);
    toast(slideNo > 0 ? ('スライド #' + slideNo + ' の音声を合成しています…') : '音声合成を実行しています…');
    return call('comp_slide_tts_run', {
      voice: voice,
      rate: rate,
      pitch: pitch,
      force: force,
      slide_no: slideNo,
    }).then(function (r) {
      applyMediaState(r);
      toast(slideNo > 0 ? ('スライド #' + slideNo + ' の音声合成が完了しました') : '音声合成が完了しました');
      return r;
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function saveVoiceFromModal(andRunTts) {
    var voice = $('mVoiceSel') ? $('mVoiceSel').value : 'ja-JP-NanamiNeural';
    var rate = $('mVoiceRateInp') ? (parseInt($('mVoiceRateInp').value, 10) || 0) : 0;
    var pitch = $('mVoicePitchInp') ? (parseInt($('mVoicePitchInp').value, 10) || 0) : 0;
    setBusy(true);
    call('comp_slide_voice_save', { voice: voice, rate: rate, pitch: pitch }).then(function (r) {
      applyMediaState(r);
      closeModal('modalVoice');
      if (andRunTts) {
        setBusy(false);
        return runTts({ voice: voice, rate: rate, pitch: pitch, force: false, slideNo: 0 });
      }
      toast('声の設定を保存しました（' + voiceSummaryText() + '）');
      setBusy(false);
    }).catch(function () {
      setBusy(false);
    });
  }

  function runVideo() {
    setBusy(true);
    toast('MP4 動画を作成しています（古い音声は自動合成します）…');
    call('comp_slide_video_run', { output_path: '', auto_tts: true }).then(function (r) {
      applyMediaState(r);
      var vid = videoInfoOf();
      toast('動画を作成しました: ' + ((vid && vid.filename) || 'MP4'));
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function runVerify() {
    if ($('mVerifyBadge')) {
      $('mVerifyBadge').className = 'chip';
      $('mVerifyBadge').textContent = '検証中…';
    }
    if ($('mVerifyBody')) {
      $('mVerifyBody').innerHTML = '<div class="muted">検証を実行しています…</div>';
    }
    setBusy(true);
    call('comp_slide_video_verify', {}).then(function (r) {
      paintVerifyReport(r);
    }).catch(function () {
      if ($('mVerifyBody')) $('mVerifyBody').innerHTML = '<div class="muted">検証に失敗しました</div>';
    }).finally(function () {
      setBusy(false);
    });
  }

  function saveGlossaryEntry(termId, readingId, noteId) {
    var term = ($(termId) && $(termId).value || '').trim();
    var reading = ($(readingId) && $(readingId).value || '').trim();
    var note = ($(noteId) && $(noteId).value || '').trim();
    if (!term || !reading) {
      toast('用語と読み方を入力してください');
      return;
    }
    var exists = glossaryEntriesOf().some(function (e) { return e.term === term; });
    var sub = exists ? 'update' : 'add';
    setBusy(true);
    call('comp_slide_glossary_op', { sub_action: sub, term: term, reading: reading, note: note }).then(function (r) {
      if (!S.mediaState) S.mediaState = {};
      S.mediaState.glossary = (r && r.entries) ? r.entries : glossaryEntriesOf();
      if ($(termId)) $(termId).value = '';
      if ($(readingId)) $(readingId).value = '';
      if ($(noteId)) $(noteId).value = '';
      paintAll();
      paintGlossaryModal();
      toast(exists ? '用語を更新しました: ' + term : '用語を追加しました: ' + term);
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function deleteGlossaryEntryUi(term) {
    if (!term) return;
    setBusy(true);
    call('comp_slide_glossary_op', { sub_action: 'delete', term: term }).then(function (r) {
      if (!S.mediaState) S.mediaState = {};
      S.mediaState.glossary = (r && r.entries) ? r.entries : [];
      paintAll();
      paintGlossaryModal();
      toast('削除しました: ' + term);
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function fillGlossaryForm(idx, termId, readingId, noteId) {
    var entry = glossaryEntriesOf()[idx];
    if (!entry) return;
    if ($(termId)) $(termId).value = entry.term || '';
    if ($(readingId)) $(readingId).value = entry.reading || '';
    if ($(noteId)) $(noteId).value = entry.note || '';
    if ($(readingId)) $(readingId).focus();
  }

  // ------------------------------------------------------------------
  // グローバルモーダル・メニューイベント結線（1 回のみ）
  // ------------------------------------------------------------------
  function bindRootEvents() {
    if (S.modalsBound) return;
    S.modalsBound = true;

    document.addEventListener('click', function (e) {
      var closeBtn = e.target.closest('[data-modal-close]');
      if (closeBtn) {
        closeModal(closeBtn.dataset.modalClose);
        return;
      }
      if (e.target.classList && e.target.classList.contains('modal-backdrop') && e.target.id) {
        closeModal(e.target.id);
        return;
      }
      if (S.openMenuKind) {
        var inMenu = e.target.closest('#floatMenu');
        var inTrigger = e.target.closest('.menu-trigger');
        if (!inMenu && !inTrigger) closeMenu();
      }
    });

    window.addEventListener('resize', closeMenu);

    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        if (S.openMenuKind) { closeMenu(); return; }
        if (closeTopModal()) return;
      }
      var t = e.target;
      if (t && (/^(input|textarea|select)$/i.test(t.tagName) || t.isContentEditable)) return;
      if (S.mode !== 'slide' && S.mode !== 'script') return;
      if (e.key === 'ArrowLeft' && S.slideIdx > 0) {
        S.slideIdx -= 1; paintAll(); syncSelection();
      } else if (e.key === 'ArrowRight' && S.slideIdx < slidesOf().length - 1) {
        S.slideIdx += 1; paintAll(); syncSelection();
      }
    });

    // Glossary モーダル
    if ($('mGlossSaveBtn')) {
      $('mGlossSaveBtn').addEventListener('click', function () {
        saveGlossaryEntry('mGlossTermInp', 'mGlossReadingInp', 'mGlossNoteInp');
      });
    }
    ['mGlossReadingInp', 'mGlossNoteInp'].forEach(function (id) {
      if ($(id)) {
        $(id).addEventListener('keydown', function (e) {
          if (e.key === 'Enter') saveGlossaryEntry('mGlossTermInp', 'mGlossReadingInp', 'mGlossNoteInp');
        });
      }
    });
    if ($('mGlossTableBody')) {
      $('mGlossTableBody').addEventListener('click', function (e) {
        var editBtn = e.target.closest('[data-gloss-edit]');
        if (editBtn) {
          fillGlossaryForm(parseInt(editBtn.dataset.glossEdit, 10) || 0, 'mGlossTermInp', 'mGlossReadingInp', 'mGlossNoteInp');
          return;
        }
        var delBtn = e.target.closest('[data-gloss-del]');
        if (delBtn) deleteGlossaryEntryUi(delBtn.dataset.glossDel);
      });
    }

    // 声の設定モーダル
    if ($('mVoiceSaveBtn')) {
      $('mVoiceSaveBtn').addEventListener('click', function () { saveVoiceFromModal(false); });
    }
    if ($('mVoiceSaveRunBtn')) {
      $('mVoiceSaveRunBtn').addEventListener('click', function () { saveVoiceFromModal(true); });
    }

    // アイコン一覧モーダル
    if ($('mIconsSearchInp')) {
      $('mIconsSearchInp').addEventListener('input', paintIconsModal);
    }
    if ($('mIconsGrid')) {
      $('mIconsGrid').addEventListener('click', function (e) {
        var tile = e.target.closest('[data-icon-name]');
        if (!tile) return;
        var name = tile.dataset.iconName;
        var no = currentSlideNo();
        closeModal('modalIcons');
        sendNotifyToAi(no, 'スライド #' + no + ' に `' + name + '` アイコンを追加してください。', 'slide');
      });
    }

    // 動画再生・検証モーダル
    if ($('mVideoExportBtn')) {
      $('mVideoExportBtn').addEventListener('click', runExportVideo);
    }
    if ($('mVerifyRerunBtn')) {
      $('mVerifyRerunBtn').addEventListener('click', runVerify);
    }
  }

  // ------------------------------------------------------------------
  // 盤構築（1 回のみ）
  // ------------------------------------------------------------------
  function build(el) {
    el.innerHTML = '';
    el.appendChild(document.importNode($('tplBoard').content, true));
    S.built = true;
    bindRootEvents();

    $('prevSlideBtn').addEventListener('click', function () {
      if (S.slideIdx > 0) { S.slideIdx -= 1; paintAll(); syncSelection(); }
    });
    $('nextSlideBtn').addEventListener('click', function () {
      if (S.slideIdx < slidesOf().length - 1) { S.slideIdx += 1; paintAll(); syncSelection(); }
    });
    $('openPptBtn').addEventListener('click', runOpenPowerPoint);
    $('iconsBtn').addEventListener('click', openIconsModal);
    $('rerenderBtn').addEventListener('click', runRerender);

    ['menuScriptBtn', 'menuAudioBtn', 'menuVideoBtn', 'menuExportBtn'].forEach(function (id) {
      var btn = $(id);
      if (!btn) return;
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        openMenu(btn.dataset.menu, btn);
      });
    });

    $('askAiBtn').addEventListener('click', function () {
      var bar = $('askBar');
      bar.classList.toggle('hidden');
      if (!bar.classList.contains('hidden')) $('askInput').focus();
    });
    $('askSendBtn').addEventListener('click', sendAskAi);
    $('askCancelBtn').addEventListener('click', function () { $('askBar').classList.add('hidden'); });
    $('askInput').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') sendAskAi();
      else if (e.key === 'Escape') $('askBar').classList.add('hidden');
    });

    // スライドプレビュー下部の音声・台本ショートカット
    $('stageTtsOneBtn').addEventListener('click', function () {
      runTts({ force: true, slideNo: currentSlideNo() });
    });
    $('stageEditScriptBtn').addEventListener('click', function () {
      S.mode = 'script';
      paintAll();
      syncSelection();
      loadMediaState(true);
    });

    // ストーリーボード
    $('themeSel').addEventListener('change', function () {
      var st = clone((S.doc && S.doc.style) || { theme: 'clean', aspect: '16:9', font: 'Meiryo UI' });
      st.theme = $('themeSel').value;
      writeOps([{ action: 'set', key: 'style', value: st }], 'テーマを変更');
    });
    $('buildBtn').addEventListener('click', runBuildFromStoryboard);
    $('saveDeckMetaBtn').addEventListener('click', saveDeckMeta);
    $('sbEmptyAddBtn').addEventListener('click', addCard);
    $('sbSaveCardBtn').addEventListener('click', saveCurrentCard);
    $('sbDeleteBtn').addEventListener('click', deleteCurrentCard);
    $('sbMoveUpBtn').addEventListener('click', function () { moveCurrentCard(-1); });
    $('sbMoveDownBtn').addEventListener('click', function () { moveCurrentCard(1); });

    // 台本・音声タブ
    $('scriptSaveBtn').addEventListener('click', saveCurrentScript);
    $('ttsRunBtn').addEventListener('click', function () { runTts({ force: false, slideNo: 0 }); });
    $('ttsOneBtn').addEventListener('click', function () { runTts({ force: true, slideNo: currentSlideNo() }); });
    $('videoRunBtn').addEventListener('click', runVideo);
    $('scriptHelpBtn').addEventListener('click', function () { openModal('modalSyntax'); });
    $('mediaReloadBtn').addEventListener('click', function () { loadMediaState(false); });
    $('videoToggleBtn').addEventListener('click', function () {
      S.videoPreviewOpen = !S.videoPreviewOpen;
      paintScriptView();
    });

    // 読み辞書タブ
    $('glossAddBtn').addEventListener('click', function () {
      saveGlossaryEntry('glossTermInp', 'glossReadingInp', 'glossNoteInp');
    });
    ['glossReadingInp', 'glossNoteInp'].forEach(function (id) {
      $(id).addEventListener('keydown', function (e) {
        if (e.key === 'Enter') saveGlossaryEntry('glossTermInp', 'glossReadingInp', 'glossNoteInp');
      });
    });
    $('glossTableBody').addEventListener('click', function (e) {
      var editBtn = e.target.closest('[data-gloss-edit]');
      if (editBtn) {
        fillGlossaryForm(parseInt(editBtn.dataset.glossEdit, 10) || 0, 'glossTermInp', 'glossReadingInp', 'glossNoteInp');
        return;
      }
      var delBtn = e.target.closest('[data-gloss-del]');
      if (delBtn) deleteGlossaryEntryUi(delBtn.dataset.glossDel);
    });
  }

  function palette(el) {
    el.innerHTML = '';
    el.appendChild(document.importNode($('tplPalette').content, true));
    $('tabSlides').addEventListener('click', function () {
      S.mode = 'slide'; paintAll(); syncSelection();
    });
    $('tabStoryboard').addEventListener('click', function () {
      S.mode = 'storyboard'; paintAll(); syncSelection();
    });
    $('tabScript').addEventListener('click', function () {
      S.mode = 'script'; paintAll(); syncSelection();
      loadMediaState(true);
    });
    $('tabGlossary').addEventListener('click', function () {
      S.mode = 'glossary'; paintAll(); syncSelection();
      loadMediaState(true);
    });
    $('palAddCardBtn').addEventListener('click', addCard);
    $('palList').addEventListener('click', function (e) {
      var slBtn = e.target.closest('[data-slide-idx]');
      if (slBtn) {
        S.slideIdx = parseInt(slBtn.dataset.slideIdx, 10) || 0;
        paintAll(); syncSelection();
        return;
      }
      var cardBtn = e.target.closest('[data-card-idx]');
      if (cardBtn) {
        S.cardIdx = parseInt(cardBtn.dataset.cardIdx, 10) || 0;
        paintAll(); syncSelection();
        return;
      }
      var glossBtn = e.target.closest('[data-gloss-idx]');
      if (glossBtn) {
        fillGlossaryForm(parseInt(glossBtn.dataset.glossIdx, 10) || 0, 'glossTermInp', 'glossReadingInp', 'glossNoteInp');
      }
    });
  }

  function inspector(el) {
    el.innerHTML = '';
    var box = document.createElement('div');
    box.className = 'insp-box';

    if (S.mode === 'slide') {
      var sl = slidesOf()[S.slideIdx];
      var msl = mediaSlideAt(S.slideIdx);
      if (!sl) {
        box.innerHTML = '<div class="muted">スライドを選択すると詳細が表示されます。</div>';
      } else {
        var audioTxt = (msl && msl.has_audio)
          ? ((msl.duration_sec != null ? fmtSec(msl.duration_sec) : '合成済') + (msl.stale ? '（古い）' : '（最新）'))
          : (msl && msl.has_script ? '未作成' : '台本なし');
        box.innerHTML =
          '<div class="insp-kv"><span class="insp-k">スライド番号 / ID</span><span class="insp-v">#' + esc(sl.no) + ' (slide_id: ' + esc(sl.slide_id) + ')</span></div>' +
          '<div class="insp-kv"><span class="insp-k">レイアウト</span><span class="insp-v">' + esc(sl.layout || '—') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">タイトル</span><span class="insp-v">' + esc(sl.title || '（無題）') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">図形数 / 保護</span><span class="insp-v">' + esc((sl.shapes || []).length) + ' 個' + (isProtectedSlide(sl) ? '（🔒保護要素あり）' : '') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">音声状態</span><span class="insp-v">' + esc(audioTxt) + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">ノート</span><span class="insp-v">' + esc(sl.notes || '（なし）') + '</span></div>';
      }
    } else if (S.mode === 'storyboard') {
      var c = cardsOf()[S.cardIdx];
      if (!c) {
        box.innerHTML = '<div class="muted">ストーリーボードのカードを選択すると詳細が表示されます。</div>';
      } else {
        box.innerHTML =
          '<div class="insp-kv"><span class="insp-k">カード ID</span><span class="insp-v">' + esc(c.sb_id) + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">役割 / 状態</span><span class="insp-v">' + esc(ROLE_LABELS[c.role] || c.role) + ' / ' + esc(STATE_LABELS[c.state] || c.state) + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">紐付き slide_id</span><span class="insp-v">' + esc(c.slide_id != null ? c.slide_id : '未生成') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">ビジュアル案</span><span class="insp-v">' + esc(c.visual || '（なし）') + '</span></div>';
      }
    } else if (S.mode === 'script') {
      var msl2 = mediaSlideAt(S.slideIdx);
      if (!msl2) {
        box.innerHTML = '<div class="muted">スライドを選択すると台本・音声の詳細が表示されます。</div>';
      } else {
        var durTxt = msl2.duration_sec != null ? (Number(msl2.duration_sec).toFixed(2) + ' 秒') : '未合成';
        box.innerHTML =
          '<div class="insp-kv"><span class="insp-k">スライド番号</span><span class="insp-v">#' + esc(msl2.no) + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">音声尺 / 状態</span><span class="insp-v">' + esc(durTxt) + (msl2.stale ? '（古い・要再合成）' : '') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">構文チェック</span><span class="insp-v">' + (msl2.issues.length ? (msl2.issues.length + ' 件の記法誤り') : '問題なし') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">適用後テキスト</span><span class="insp-v">' + esc(msl2.plain_text || '（なし）') + '</span></div>';
      }
    } else {
      var entries = glossaryEntriesOf();
      box.innerHTML =
        '<div class="insp-kv"><span class="insp-k">登録用語数</span><span class="insp-v">' + esc(entries.length) + ' 件</span></div>' +
        '<div class="insp-kv"><span class="insp-k">使い方</span><span class="insp-v">固有名詞や英字略語の読み方を登録すると、音声合成（TTS）時に自動で読み替えられます。</span></div>';
    }
    el.appendChild(box);
  }

  function render(el, doc, changes, opts) {
    if (!S.built) build(el);
    var docId = (opts && opts.doc && opts.doc.doc_id) || '';
    if (docId && docId !== S.docId) {
      S.docId = docId;
      S.slideIdx = 0;
      S.cardIdx = 0;
      S.mediaState = null;
      S.mediaLoadedDocId = '';
      S.videoPreviewOpen = false;
      closeMenu();
    }
    S.readonly = !!(opts && (opts.readonly || opts.viewing));
    S.doc = clone(doc) || {};
    paintAll();
    if (S.docId && S.mediaLoadedDocId !== S.docId) {
      loadMediaState(true);
    }
  }

  window.CompSlidePage = {
    state: function () { return S; },
    rerender: runRerender,
    buildFromStoryboard: runBuildFromStoryboard,
    exportPptx: runExportPptx,
    exportVideo: runExportVideo,
    exportPngs: runExportPngs,
    openGlossaryModal: openGlossaryModal,
    openVoiceModal: openVoiceModal,
    openIconsModal: openIconsModal,
    openVideoModal: openVideoModal,
    openVerifyModal: openVerifyModal,
  };

  if (!window.CompScribe) {
    document.body.insertAdjacentHTML(
      'afterbegin',
      '<div class="stage-empty">殻（CompScribe）が読み込まれていません。comp-slide アプリから開いてください。</div>'
    );
    try { console.error(LOG + ' CompScribe がありません'); } catch (e) { /* noop */ }
    return;
  }

  CompScribe.mount({
    render: render,
    palette: palette,
    inspector: inspector,
    menu: [
      { label: 'ストーリーボードから PPTX を生成', sub: '全カードを一括反映', run: runBuildFromStoryboard, needsDoc: true },
      { label: 'プレビュー画像を再描画', sub: 'PNG を最新化', run: runRerender, needsDoc: true },
      { label: 'Glossary（用語と読み）…', sub: '読み辞書モーダルを開く', run: openGlossaryModal, needsDoc: true },
      { label: '声の設定…', sub: '話者・話速・高さの設定', run: openVoiceModal, needsDoc: true },
      { label: 'PPTX を書き出し…', sub: 'PowerPoint ファイル保存', run: runExportPptx, needsDoc: true },
    ],
  });
})();
