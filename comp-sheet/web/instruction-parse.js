/* instruction-parse.js — 指示の「X列」を読む列と書く列に分ける（ルールベース・LLM 不使用）。
 * comp_sheet_app/instruction_parse.py と同じ規則。
 * 決め方: ⑴ 人が札を押して決めた列（prevRead / prevWrite）はそのまま ⑵ 書き先の形（書く側の節で直後が「に／へ」
 * 「を埋め・記入」の列。並んだ列はまとめて 1 つ）は書く列。書き先がある節・文では、直後が「の／を／から」「に入っている」
 * などの列は材料＝読む列 ⑶ 文の手掛かり（列の言及がある節の書く動詞／読む語。手掛かりの無い節は同じ文の次の・無ければ前の節に倣う。括弧の中は数えない）
 * ⑷ 手掛かりが無ければ「対象の行が全部空なら書く列・値があれば読む列」。 */
(function (root) {
  'use strict';
  // 手掛かりの語の表。web/instruction-cues.json の写し（Python 側はそれを読む）。
  // CUES_BEGIN
  var CUES = {
    "write": ["記入", "書く", "書き", "書い", "書け", "書か", "入れ", "出力", "付け", "付与", "埋め", "埋ま"],
    "read": ["参考", "参照", "突合", "読む", "読み", "読ん", "もとに", "元に", "基に", "見て", "から"]
  };
  // CUES_END
  var WRITE = new RegExp(CUES.write.join('|'), 'g');
  var READ = new RegExp(CUES.read.join('|'), 'g');
  var OPEN = '（(「『[', CLOSE = '）)」』]';
  // 列の言及の直後の形（括弧を伏せた文で見る）。comp_sheet_app/instruction_parse.py と同じ形
  var JOIN = /^\s*(?:と|や|・|及び|および|並びに|ならびに|\/|／|&|＆)?\s*$/;
  var NI_SOURCE = '(?:基づ|もとづ|対し|対する|つい|関し|関する|応じ|よっ|より|よる|従っ|従い|沿っ|沿い|合わせ|あわせ|ある|あっ|含まれ' +
    '|書かれ|書いて[あい]|記入され|入力され|記載され|入っ)';
  var FILL = '(?:埋め|記入|更新|上書き|書き換え)';
  var DEST_AFTER = new RegExp('^\\s*(?:の[^にへを、。]{0,8}(?:欄|セル))?(?:(?:に(?!' + NI_SOURCE + ')|へ)|を' + FILL + ')');
  var SOURCE_AFTER = new RegExp('^\\s*(?:に' + NI_SOURCE + '|の(?!それぞれ|各)|を(?!' + FILL + ')|から|で(?!き|す)|と(?:同じ|比べ|比較|照ら|一致))');
  var SOURCE_AFTER_FAR = new RegExp('^\\s*(?:に' + NI_SOURCE + '|の(?!それぞれ|各)[^にへを、。]{0,20}を(?!' + FILL + ')|から)');

  function mentioned(text) {
    var out = [], re = /([A-Z]{1,3})列/g, m;
    while ((m = re.exec(text || ''))) { if (out.indexOf(m[1]) < 0) out.push(m[1]); }
    return out;
  }
  function mask(text) {
    var out = '', depth = 0;
    for (var i = 0; i < text.length; i++) {
      var ch = text.charAt(i);
      if (OPEN.indexOf(ch) >= 0) { depth++; out += ' '; }
      else if (CLOSE.indexOf(ch) >= 0 && depth) { depth--; out += ' '; }
      else out += depth ? ' ' : ch;
    }
    return out;
  }
  function cuePositions(masked, lo, hi) {
    var seg = masked.slice(lo, hi), found = [], m;
    [[WRITE, 'w'], [READ, 'r']].forEach(function (p) {
      var re = new RegExp(p[0].source, 'g');
      while ((m = re.exec(seg))) found.push([lo + m.index, p[1]]);
    });
    return found.sort(function (a, b) { return a[0] - b[0]; });
  }
  function clauses(masked) {
    var sentences = [], cur = [], start = 0;
    for (var i = 0; i < masked.length; i++) {
      var ch = masked.charAt(i);
      if ('、，,；;'.indexOf(ch) >= 0) { cur.push([start, i]); start = i + 1; }
      else if ('。！？!?\n'.indexOf(ch) >= 0) { cur.push([start, i]); start = i + 1; sentences.push(cur); cur = []; }
    }
    cur.push([start, masked.length]); sentences.push(cur);
    return sentences;
  }
  function groupsOf(masked, mentions) {
    var groups = [];
    mentions.forEach(function (m) {
      var last = groups[groups.length - 1];
      if (last && JOIN.test(masked.slice(last[last.length - 1].end, m.start))) last.push(m);
      else groups.push([m]);
    });
    return groups;
  }
  function cueSides(text) {
    text = text || '';
    var masked = mask(text), sides = {}, destinations = [];
    clauses(masked).forEach(function (sentence) {
      var cues = sentence.map(function (c) { return cuePositions(masked, c[0], c[1]); });
      var infos = sentence.map(function (c, k) {
        var seg = text.slice(c[0], c[1]), re = /([A-Z]{1,3})列/g, m, mentions = [];
        while ((m = re.exec(seg))) mentions.push({ col: m[1], start: c[0] + m.index, end: c[0] + m.index + m[0].length });
        var own = cues[k], donor = null;
        if (!own.length) {
          var after = cues.slice(k + 1).filter(function (x) { return x.length; });
          var before = cues.slice(0, k).filter(function (x) { return x.length; });
          donor = after.length ? after[0] : (before.length ? before[before.length - 1] : null);
        }
        var writing = own.length ? own.some(function (x) { return x[1] === 'w'; }) : !!(donor && donor[donor.length - 1][1] === 'w');
        var groups = groupsOf(masked, mentions).map(function (g) {
          var tail = masked.slice(g[g.length - 1].end, c[1]);
          return { cols: g, tail: tail, dest: writing && DEST_AFTER.test(tail) };
        });
        return { own: own, donor: donor, writing: writing, groups: groups };
      });
      var isDest = function (g) { return g.dest; };
      var sentenceHasDest = infos.some(function (i) { return i.groups.some(isDest); });
      infos.forEach(function (info) {
        var source = info.groups.some(isDest) ? SOURCE_AFTER : SOURCE_AFTER_FAR;
        info.groups.forEach(function (g) {
          var material = !g.dest && info.writing && sentenceHasDest && source.test(g.tail);
          g.cols.forEach(function (mm) {
            if (g.dest) destinations.push(mm.col);
            if (sides[mm.col]) return;
            var kind;
            if (g.dest) kind = 'w';
            else if (material) kind = 'r';
            else if (info.own.length) {
              var ahead = info.own.filter(function (x) { return x[0] >= mm.end; });
              kind = (ahead.length ? ahead[0] : info.own[info.own.length - 1])[1];
            } else if (info.donor) kind = info.donor[info.donor.length - 1][1];
            else return;
            sides[mm.col] = kind === 'w' ? 'write' : 'read';
          });
        });
      });
    });
    destinations.forEach(function (c) { sides[c] = 'write'; });
    return sides;
  }
  // rowsValues: 対象の行の {列: 値} の並び
  function splitCols(text, headers, rowsValues, prevRead, prevWrite) {
    var sides = cueSides(text), read = [], write = [];
    prevRead = prevRead || []; prevWrite = prevWrite || [];
    mentioned(text).forEach(function (c) {
      var side;
      if (prevWrite.indexOf(c) >= 0) side = 'write';
      else if (prevRead.indexOf(c) >= 0) side = 'read';
      else if (sides[c]) side = sides[c];
      else side = (rowsValues || []).every(function (r) { return !r[c]; }) ? 'write' : 'read';
      (side === 'write' ? write : read).push(c);
    });
    return { read: read, write: write };
  }
  root.CompInstructionParse = { mentioned: mentioned, cueSides: cueSides, splitCols: splitCols };
})(typeof window !== 'undefined' ? window : this);
