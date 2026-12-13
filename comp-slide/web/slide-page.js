/* slide-page.js — comp-slide の頁（共有ホワイトボード殻 CompScribe の上・canvas レイアウト）。
 *
 * - 左ペイン: 「スライド」/「ストーリーボード」切替タブ ＋ サムネイル／カード一覧
 * - 中央ペイン: ツールバー ＋ 16:9 プレビュー＋ノート／図形サマリー or ストーリーボードインライン編集
 * - 右ペイン: インスペクタ（選択スライド・カード詳細）＋ CompScribe 標準タブ（資料・履歴）＋ チャット
 * - すべての盤編集は CompScribe.write(ops)（CSRF トークン＋base_revision 自動管理）経由で行う。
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

  var S = {
    doc: null,
    docId: '',
    mode: 'slide',        // 'slide' | 'storyboard' | 'script' | 'glossary'
    slideIdx: 0,          // 0-based index in deck_summary.slides
    cardIdx: 0,           // 0-based index in storyboard
    mediaState: null,     // comp_slide_media_state の結果
    mediaLoadedDocId: '',
    videoPreviewOpen: false,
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
    toast._t = setTimeout(function () { el.classList.remove('show'); }, 2600);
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

  function mediaSlidesOf() {
    var ms = S.mediaState;
    if (ms && Array.isArray(ms.slides) && ms.slides.length) return ms.slides;
    return slidesOf();
  }

  function glossaryEntriesOf() {
    var ms = S.mediaState;
    if (!ms) return [];
    if (Array.isArray(ms.glossary)) return ms.glossary;
    if (ms.glossary && Array.isArray(ms.glossary.entries)) return ms.glossary.entries;
    return [];
  }

  function fmtBytes(n) {
    var num = Number(n || 0);
    if (!num) return '';
    if (num < 1024) return num + ' B';
    if (num < 1024 * 1024) return (num / 1024).toFixed(1) + ' KB';
    return (num / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function loadMediaState(silent) {
    return call('comp_slide_media_state', {}).then(function (r) {
      S.mediaState = r || null;
      S.mediaLoadedDocId = S.docId;
      paintAll();
      syncSelection();
      return r;
    }).catch(function () {
      if (!silent) toast('メディア状態の取得に失敗しました');
    });
  }

  function slidesOf() {
    var ds = (S.doc && S.doc.deck_summary) || {};
    return Array.isArray(ds.slides) ? ds.slides : [];
  }

  function cardsOf() {
    return (S.doc && Array.isArray(S.doc.storyboard)) ? S.doc.storyboard : [];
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

  function syncSelection() {
    if (!window.CompScribe || !CompScribe.select) return;
    if (S.mode === 'slide' || S.mode === 'script') {
      var sl = slidesOf()[S.slideIdx] || mediaSlidesOf()[S.slideIdx];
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
      'buildBtn', 'rerenderBtn', 'exportBtn', 'openPptBtn',
      'ttsRunBtn', 'videoRunBtn', 'scriptSaveBtn', 'glossAddBtn', 'mediaReloadBtn'
    ].forEach(function (id) {
      var el = $(id);
      if (el) el.disabled = S.busy;
    });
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

    if (S.mode === 'slide') {
      var slides = slidesOf();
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
        return (
          '<button type="button" class="thumb-item' + active + '" data-slide-idx="' + i + '">' +
          '<div class="thumb-box">' + thumb + '</div>' +
          '<div class="thumb-cap"><span class="thumb-no">#' + no + '</span>' +
          '<span class="thumb-title">' + esc(sl.title || '（無題）') + '</span></div>' +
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
      var mSlides = mediaSlidesOf();
      var baseSlides = slidesOf();
      if ($('palCount')) $('palCount').textContent = mSlides.length + ' 枚';
      if (!mSlides.length) {
        listEl.innerHTML = '<div class="muted" style="font-size:11px;padding:8px;">スライドなし</div>';
        return;
      }
      listEl.innerHTML = mSlides.map(function (msl, i) {
        var no = msl.no || (i + 1);
        var active = i === S.slideIdx ? ' active' : '';
        var bsl = baseSlides[i] || {};
        var title = msl.title || bsl.title || '（無題）';
        var notes = String(msl.notes || '').replace(/\s+/g, ' ').trim();
        var issues = Array.isArray(msl.issues) ? msl.issues : [];
        var chipHtml = '';
        if (msl.audio_url) {
          var dur = msl.duration_sec != null ? (Number(msl.duration_sec).toFixed(1) + 's') : '音声済';
          chipHtml = msl.stale
            ? '<span class="chip warn">要再合成 (' + esc(dur) + ')</span>'
            : '<span class="chip ok">🔊 ' + esc(dur) + '</span>';
        } else {
          chipHtml = '<span class="chip">未合成</span>';
        }
        if (issues.length) {
          chipHtml += '<span class="chip warn">⚠ ' + issues.length + '</span>';
        }
        return (
          '<button type="button" class="script-pal-item' + active + '" data-slide-idx="' + i + '">' +
          '<div class="script-pal-top"><span class="thumb-no">#' + no + '</span>' + chipHtml + '</div>' +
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
    var img = $('slidePreviewImg');
    var empty = $('stageEmpty');
    var notesEl = $('slideNotesView');
    var shapesEl = $('slideShapesView');
    var badgeEl = $('shapeCountBadge');

    if (!sl) {
      if (img) { img.classList.add('hidden'); img.removeAttribute('src'); }
      if (empty) empty.classList.remove('hidden');
      if (notesEl) notesEl.textContent = '（ノートなし）';
      if (shapesEl) shapesEl.textContent = '（図形なし）';
      if (badgeEl) badgeEl.textContent = '';
      return;
    }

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

    if (notesEl) {
      var nt = String(sl.notes || '').trim();
      notesEl.textContent = nt || '（ノートなし）';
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
          return (
            '<div class="shape-row">' +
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
    var ms = S.mediaState || {};
    var v = ms.voice || {};
    var voiceSel = $('voiceSel');
    if (voiceSel && document.activeElement !== voiceSel && v.voice) {
      var hasOpt = false;
      for (var i = 0; i < voiceSel.options.length; i++) {
        if (voiceSel.options[i].value === v.voice) { hasOpt = true; break; }
      }
      if (!hasOpt) {
        var opt = document.createElement('option');
        opt.value = v.voice;
        opt.textContent = v.voice;
        voiceSel.appendChild(opt);
      }
      voiceSel.value = v.voice;
    }
    if ($('voiceRateInp') && document.activeElement !== $('voiceRateInp') && v.rate != null) {
      $('voiceRateInp').value = String(v.rate);
    }
    if ($('voicePitchInp') && document.activeElement !== $('voicePitchInp') && v.pitch != null) {
      $('voicePitchInp').value = String(v.pitch);
    }

    var vid = ms.video || null;
    var vidBar = $('videoInfoBar');
    var vidWrap = $('videoPlayerWrap');
    var vidPlayer = $('videoPlayer');
    if (vid && (vid.filename || vid.video_url || vid.video_path)) {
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
    var baseSlides = slidesOf();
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
    var msl = mSlides[idx] || {};
    var bsl = baseSlides[idx] || {};
    var no = msl.no || (idx + 1);
    if ($('scriptSlideBadge')) $('scriptSlideBadge').textContent = '#' + no;
    if ($('scriptSlideTitle')) $('scriptSlideTitle').textContent = msl.title || bsl.title || '（無題）';

    var stEl = $('scriptAudioStatus');
    if (stEl) {
      stEl.className = 'chip';
      if (msl.audio_url) {
        var dur = msl.duration_sec != null ? (Number(msl.duration_sec).toFixed(1) + ' 秒') : '合成済';
        if (msl.stale) {
          stEl.classList.add('warn');
          stEl.textContent = '要再合成 (' + dur + ')';
        } else {
          stEl.classList.add('ok');
          stEl.textContent = '🔊 合成済 (' + dur + ')';
        }
      } else {
        stEl.textContent = '未合成';
      }
    }

    if ($('scriptSyntaxHint') && ms.syntax_summary) {
      $('scriptSyntaxHint').textContent = ms.syntax_summary;
    }

    var ta = $('scriptTa');
    if (ta && document.activeElement !== ta) {
      ta.value = msl.notes != null ? String(msl.notes) : '';
    }

    var issues = Array.isArray(msl.issues) ? msl.issues : [];
    var issuesBox = $('scriptIssuesBox');
    var issuesList = $('scriptIssuesList');
    if (issuesBox && issuesList) {
      if (issues.length) {
        issuesBox.classList.remove('hidden');
        issuesList.innerHTML = issues.map(function (it) {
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

  function paintGlossaryView() {
    var entries = glossaryEntriesOf();
    if ($('glossCountBadge')) $('glossCountBadge').textContent = entries.length + ' 件';
    var tbody = $('glossTableBody');
    if (!tbody) return;
    if (!entries.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="muted gloss-empty-cell">登録された用語はありません</td></tr>';
      return;
    }
    tbody.innerHTML = entries.map(function (e) {
      var term = String(e.term || '');
      return (
        '<tr>' +
        '<td><strong>' + esc(term) + '</strong></td>' +
        '<td>' + esc(e.reading || '') + '</td>' +
        '<td class="muted">' + esc(e.note || '') + '</td>' +
        '<td class="gloss-op-col"><button type="button" class="btn sm danger" data-gloss-del="' + esc(term) + '">削除</button></td>' +
        '</tr>'
      );
    }).join('');
  }

  // ------------------------------------------------------------------
  // ホワイトボード書込・アクション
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
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function runRerender() {
    setBusy(true);
    toast('プレビューを再描画しています…');
    call('comp_slide_rerender', { renderer: 'auto' }).then(function () {
      toast('プレビューを更新しました');
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function runExportPptx() {
    var title = ((S.doc && S.doc.title) || 'deck').replace(/[<>:"/\\|?*]+/g, '_');
    var fname = title + '.pptx';
    var doExport = function (path) {
      setBusy(true);
      call('comp_slide_export_pptx_dialog', { path: path || '' }).then(function (r) {
        toast('書き出しました: ' + (r.path || fname));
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

  function runOpenPowerPoint() {
    call('comp_slide_open_powerpoint', {}).then(function (r) {
      if (r && r.opened) toast('PowerPoint で開きました');
      else if (r && r.message) toast(r.message);
    }).catch(function () {});
  }

  function sendAskAi() {
    var msg = ($('askInput') && $('askInput').value || '').trim();
    var no = (S.mode === 'slide' || S.mode === 'script') ? (S.slideIdx + 1) : (S.cardIdx + 1);
    call('comp_slide_notify_ui', { slide_no: no, message: msg, mode: S.mode }).then(function (r) {
      if ($('askInput')) $('askInput').value = '';
      if ($('askBar')) $('askBar').classList.add('hidden');
      if (r && r.listening) toast('AI へ送信しました（ライブ応答待ち）');
      else toast('チャットへ記録しました（comp_slide_listen 待機時に処理されます）');
    }).catch(function () {});
  }

  function saveCurrentScript() {
    var mSlides = mediaSlidesOf();
    var msl = mSlides[S.slideIdx];
    if (!msl) { toast('保存対象のスライドがありません'); return; }
    var no = msl.no || (S.slideIdx + 1);
    var text = $('scriptTa') ? $('scriptTa').value : '';
    setBusy(true);
    call('comp_slide_script_save', { slide_no: no, text: text }).then(function (r) {
      S.mediaState = r || S.mediaState;
      S.mediaLoadedDocId = S.docId;
      paintAll();
      syncSelection();
      toast('スライド #' + no + ' の台本を保存しました');
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function runTts() {
    var voice = $('voiceSel') ? $('voiceSel').value : 'ja-JP-NanamiNeural';
    var rate = $('voiceRateInp') ? (parseInt($('voiceRateInp').value, 10) || 0) : 0;
    var pitch = $('voicePitchInp') ? (parseInt($('voicePitchInp').value, 10) || 0) : 0;
    setBusy(true);
    toast('音声合成を実行しています…');
    call('comp_slide_tts_run', { voice: voice, rate: rate, pitch: pitch, force: false }).then(function (r) {
      S.mediaState = r || S.mediaState;
      S.mediaLoadedDocId = S.docId;
      paintAll();
      syncSelection();
      toast('音声合成が完了しました');
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function runVideo() {
    setBusy(true);
    toast('MP4 動画を作成しています…');
    call('comp_slide_video_run', { output_path: '' }).then(function (r) {
      S.mediaState = r || S.mediaState;
      S.mediaLoadedDocId = S.docId;
      paintAll();
      syncSelection();
      var fname = (r && r.video && r.video.filename) || 'MP4';
      toast('動画を作成しました: ' + fname);
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  function addGlossaryEntryUi() {
    var term = ($('glossTermInp') && $('glossTermInp').value || '').trim();
    var reading = ($('glossReadingInp') && $('glossReadingInp').value || '').trim();
    var note = ($('glossNoteInp') && $('glossNoteInp').value || '').trim();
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
      if ($('glossTermInp')) $('glossTermInp').value = '';
      if ($('glossReadingInp')) $('glossReadingInp').value = '';
      if ($('glossNoteInp')) $('glossNoteInp').value = '';
      paintAll();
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
      toast('削除しました: ' + term);
    }).catch(function () {}).finally(function () {
      setBusy(false);
    });
  }

  // ------------------------------------------------------------------
  // 構築（1 回のみ）
  // ------------------------------------------------------------------
  function build(el) {
    el.innerHTML = '';
    el.appendChild(document.importNode($('tplBoard').content, true));
    S.built = true;

    $('prevSlideBtn').addEventListener('click', function () {
      if (S.slideIdx > 0) { S.slideIdx -= 1; paintAll(); syncSelection(); }
    });
    $('nextSlideBtn').addEventListener('click', function () {
      if (S.slideIdx < slidesOf().length - 1) { S.slideIdx += 1; paintAll(); syncSelection(); }
    });
    $('themeSel').addEventListener('change', function () {
      var st = clone((S.doc && S.doc.style) || { theme: 'clean', aspect: '16:9', font: 'Meiryo UI' });
      st.theme = $('themeSel').value;
      writeOps([{ action: 'set', key: 'style', value: st }], 'テーマを変更');
    });
    $('buildBtn').addEventListener('click', runBuildFromStoryboard);
    $('rerenderBtn').addEventListener('click', runRerender);
    $('exportBtn').addEventListener('click', runExportPptx);
    $('openPptBtn').addEventListener('click', runOpenPowerPoint);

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

    $('saveDeckMetaBtn').addEventListener('click', saveDeckMeta);
    $('sbEmptyAddBtn').addEventListener('click', addCard);
    $('sbSaveCardBtn').addEventListener('click', saveCurrentCard);
    $('sbDeleteBtn').addEventListener('click', deleteCurrentCard);
    $('sbMoveUpBtn').addEventListener('click', function () { moveCurrentCard(-1); });
    $('sbMoveDownBtn').addEventListener('click', function () { moveCurrentCard(1); });

    $('scriptSaveBtn').addEventListener('click', saveCurrentScript);
    $('ttsRunBtn').addEventListener('click', runTts);
    $('videoRunBtn').addEventListener('click', runVideo);
    $('mediaReloadBtn').addEventListener('click', function () { loadMediaState(false); });
    $('videoToggleBtn').addEventListener('click', function () {
      S.videoPreviewOpen = !S.videoPreviewOpen;
      paintScriptView();
    });

    $('glossAddBtn').addEventListener('click', addGlossaryEntryUi);
    $('glossReadingInp').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') addGlossaryEntryUi();
    });
    $('glossNoteInp').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') addGlossaryEntryUi();
    });
    $('glossTableBody').addEventListener('click', function (e) {
      var delBtn = e.target.closest('[data-gloss-del]');
      if (delBtn) deleteGlossaryEntryUi(delBtn.dataset.glossDel);
    });

    document.addEventListener('keydown', function (e) {
      var t = e.target;
      if (t && (/^(input|textarea|select)$/i.test(t.tagName) || t.isContentEditable)) return;
      if (S.mode !== 'slide' && S.mode !== 'script') return;
      if (e.key === 'ArrowLeft' && S.slideIdx > 0) {
        S.slideIdx -= 1; paintAll(); syncSelection();
      } else if (e.key === 'ArrowRight' && S.slideIdx < slidesOf().length - 1) {
        S.slideIdx += 1; paintAll(); syncSelection();
      }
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
        var idx = parseInt(glossBtn.dataset.glossIdx, 10) || 0;
        var entry = glossaryEntriesOf()[idx];
        if (entry) {
          if ($('glossTermInp')) $('glossTermInp').value = entry.term || '';
          if ($('glossReadingInp')) $('glossReadingInp').value = entry.reading || '';
          if ($('glossNoteInp')) $('glossNoteInp').value = entry.note || '';
        }
      }
    });
  }

  function inspector(el, selection) {
    el.innerHTML = '';
    var box = document.createElement('div');
    box.className = 'insp-box';

    if (S.mode === 'slide') {
      var sl = slidesOf()[S.slideIdx];
      if (!sl) {
        box.innerHTML = '<div class="muted">スライドを選択すると詳細が表示されます。</div>';
      } else {
        box.innerHTML =
          '<div class="insp-kv"><span class="insp-k">スライド番号 / ID</span><span class="insp-v">#' + esc(sl.no) + ' (slide_id: ' + esc(sl.slide_id) + ')</span></div>' +
          '<div class="insp-kv"><span class="insp-k">レイアウト</span><span class="insp-v">' + esc(sl.layout || '—') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">タイトル</span><span class="insp-v">' + esc(sl.title || '（無題）') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">図形数</span><span class="insp-v">' + esc((sl.shapes || []).length) + ' 個</span></div>' +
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
      var msl = mediaSlidesOf()[S.slideIdx];
      if (!msl) {
        box.innerHTML = '<div class="muted">スライドを選択すると台本・音声の詳細が表示されます。</div>';
      } else {
        var issues = Array.isArray(msl.issues) ? msl.issues : [];
        var durTxt = msl.duration_sec != null ? (Number(msl.duration_sec).toFixed(2) + ' 秒') : '未合成';
        box.innerHTML =
          '<div class="insp-kv"><span class="insp-k">スライド番号</span><span class="insp-v">#' + esc(msl.no || (S.slideIdx + 1)) + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">音声尺 / 状態</span><span class="insp-v">' + esc(durTxt) + (msl.stale ? '（要再合成）' : '') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">構文チェック</span><span class="insp-v">' + (issues.length ? (issues.length + ' 件の確認事項') : '問題なし') + '</span></div>' +
          '<div class="insp-kv"><span class="insp-k">適用後テキスト</span><span class="insp-v">' + esc(msl.plain_text || '（なし）') + '</span></div>';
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
    }
    S.readonly = !!(opts && (opts.readonly || opts.viewing));
    S.doc = clone(doc) || {};
    paintAll();
    if ((S.mode === 'script' || S.mode === 'glossary') && S.docId && S.mediaLoadedDocId !== S.docId) {
      loadMediaState(true);
    }
  }

  window.CompSlidePage = {
    state: function () { return S; },
    rerender: runRerender,
    buildFromStoryboard: runBuildFromStoryboard,
    exportPptx: runExportPptx,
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
      { label: 'PPTX を書き出し…', sub: 'PowerPoint ファイル保存', run: runExportPptx, needsDoc: true },
    ],
  });
})();
