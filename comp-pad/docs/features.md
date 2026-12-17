# comp-pad 機能一覧（移植の照合表）

移植元の全機能を残す。この表は、移植が済んだかどうかを照合するための物で、機能を足したら同じコミットで状態を直す。

- 基準: 移植元リポジトリの `1b5e08775`（アプリ部分の最終コミットは `4d6b462f2`）。行番号はこの版の物。
- 略号: `P/` = 移植元アプリの Python パッケージ、`W/` = 移植元アプリの `web/`、`M` = 移植元アプリのマニフェスト、`K/` = 移植元リポジトリの同梱スキル（`default_skills/`）、`R/` = 移植元リポジトリ直下。
- 状態: **済** = 動く ／ **一部** = 動くが元より狭い ／ **未** = 未実装（画面では「未実装」と出す）。
- 「案」欄の番号は、下の「ルールに合わせて形を変える物」の番号。

## 1. 書く

| ID | 機能 | 元の場所 | 状態 | 備考・案 |
|---|---|---|---|---|
| A01 | 「入力」「探す」の 2 タブ。入力が既定 | `W/tabs.js:9-23`・`W/index.html:16-22` | 済 | |
| A02 | 本文を書いて送信ボタンで送る | `W/main.js:232-271` | 済 | |
| A03 | Ctrl+Enter／Cmd+Enter で送る（Enter だけは改行） | `W/main.js:273-278` | 済 | |
| A04 | 空の送信を断る | `W/main.js:247-250` | 済 | |
| A05 | 送信に失敗しても本文を消さず、理由を出す | `W/main.js:259-261` | 済 | |
| A06 | 二重送信の防止 | `W/main.js:233-235` | 済 | |
| A07 | 日時ボタン（カーソル位置へ。選択は置き換え、Ctrl+Z で戻る） | `W/main.js:353-379` | 済 | |
| A08 | 送信後に保存先を出し、クリックで OS で開く | `W/main.js:66-87` | 済 | |
| A09 | 送るとまず未分類（inbox）へ即保存 | `P/tools_write.py:229-251` | 済 | |
| A10 | AI も同じ箱にメモを足せる | `P/tools_write.py:229-251` | 済 | `comp_pad_write` の `add_entry` |
| A11 | 添付と入力の幅を変える | `W/main.js:433-464`・`W/index.html:50` | 済 | |
| A12 | 760×480 の小さな窓で、入力だけがすぐ出る | `M:24`・`W/index.html:27-65` | 済 | 会話・履歴・資料は右上の ☰ の中 |

## 2. 仕分け

| ID | 機能 | 元の場所 | 状態 | 備考・案 |
|---|---|---|---|---|
| B01 | 送信の裏で自動分類し、カテゴリへ移す | `P/tools_write.py:191-206`・`P/classifier.py:102-130` | 一部 | 案 1。AI が待ち受けている間は自動。いなければ未分類で残る |
| B02 | 既存カテゴリを優先し、表記の揺れを寄せる | `P/classifier.py:43-82` | 済 | 仕分けのルールとして AI に渡す |
| B03 | 新カテゴリは 2〜6 字、`inbox` は使わない | `P/classifier.py:24`・`:43-82` | 済 | 同上 |
| B04 | 分類に失敗したら inbox に残す | `P/tools_write.py:191-206` | 済 | |
| B05 | 既存カテゴリの台帳 | `P/category_registry.py:22-53` | 済 | 箱から数えるので台帳は持たない |
| B06 | 直近の添付を分類の手掛かりにする | `P/ingestion.py:255-260` | 済 | 仕分けの知らせに、一緒に届いた添付の名前・時刻・要約を書く |

## 3. 探す

| ID | 機能 | 元の場所 | 状態 | 備考・案 |
|---|---|---|---|---|
| C01 | 空白区切り（全角も）の AND 検索、大小無視、200 字まで | `P/browse.py:84-86`・`:358-375`・`P/tools_read.py:33` | 済 | |
| C02 | 打って 300ms 後に検索、Enter で即時、変換確定の Enter では動かない | `W/browse.js:442-452` | 済 | |
| C03 | 種類（すべて・画像・ファイル・テキスト）で絞る | `W/browse.js:200-206`・`:455`・`P/browse.py:378-386` | 済 | |
| C04 | カテゴリ・月で絞る。候補に件数を出す | `W/browse.js:77-93`・`:453-454`・`P/browse.py:473-490` | 済 | |
| C05 | 新しい順のカード（日時・カテゴリ・種類・本文） | `W/browse.js:285-319` | 済 | |
| C06 | カードのカテゴリを押すと絞り込む | `W/browse.js:295-301` | 済 | |
| C07 | inbox を「inbox（未分類）」と出す | `W/browse.js:58-60` | 済 | |
| C08 | 本文を Markdown で表示（無害化、リンクで頁を移らない） | `W/browse.js:255-265`・`:313-317` | 済 | |
| C09 | 8 行で畳み、クリックで全文 | `W/style.css:497-503`・`W/browse.js:308-319` | 済 | |
| C10 | 検索語の強調 | `W/browse.js:213-253` | 済 | |
| C11 | 50 件ずつの「さらに表示（残り N 件）」 | `W/browse.js:185-198`・`:456` | 済 | |
| C12 | 遅れて返った古い結果を捨てる、失敗を画面に出す | `W/browse.js:111`・`:123-136` | 済 | |
| C13 | 開いている間の自動更新（3 秒おき） | `W/browse.js:141-183` | 済 | 盤が変わった時に更新する |
| C14 | 下まで読み進め中は一覧を動かさず「新しい記録があります」 | `W/browse.js:141-183` | 済 | |
| C15 | 添付の行（遅延サムネイル・原本を開く・テキストを開く・原本なしの表示） | `W/browse.js:340-432` | 済 | |
| C16 | 読み取った文字・文書の中身でも当たり、抜粋を出す | `W/browse.js:321-336`・`:394-404`・`P/browse.py:329-355` | 済 | |
| C17 | 変換した文字の読み直しとキャッシュ、隣の `.md` も見る | `P/browse.py:151-186`・`:268-311` | 済 | 要約は盤に写さないので、文字の無い添付は名前だけで当たる |
| C18 | 検索の道具（カテゴリ・種類・月・件数・続き・誤った引数の断り） | `P/tools_read.py:106-132`・`P/browse.py:415-470` | 済 | `comp_pad_entries` |
| C19 | 言葉が違っても見つかる意味検索（過去月） | `P/months.py:51-152`・`K/pad-analysis/search.py:252-293` | 済 | 案 5。`comp_pad_entries(action="recall")` と ☰ の「思い出す」。本物のモデルで通した（§13） |
| C20 | 当月は文字の一致（どれか 1 語）で補う | `P/browse.py:493-516` | 済 | 同上。`recent` に入る。モデルが無くても働く |
| C21 | 重複したスクリーンショットも、記録どおりに全部出す | `P/browse.py:415-470` | 済 | |

## 4. 添付

| ID | 機能 | 元の場所 | 状態 | 備考・案 |
|---|---|---|---|---|
| D01 | ファイルのドロップで取り込む | `W/main.js:381-402` | 済 | |
| D02 | ゾーンの外へ落としても頁が移らない | `W/main.js:426-431` | 済 | |
| D03 | Ctrl+V で画像・ファイルを貼る。探すタブなら入力へ戻る | `W/main.js:404-424` | 済 | |
| D04 | 貼り付けた画像に重ならない名前を付ける | `W/main.js:281-296` | 済 | |
| D05 | 20 件ずつ・1 件 8MiB まで。断った物の名前と理由を出す | `W/main.js:307-351`・`P/tools_write.py:56-57`・`:260-308` | 済 | 人だけの操作 `comp_pad_attach` |
| D06 | ファイル名の無害化、壊れたデータの断り | `P/tools_write.py:104-140` | 済 | |
| D07 | 取り込み待ちの一覧（サムネイル・要約・変換中・読み取れず） | `W/main.js:105-188` | 済 | |
| D08 | 件数とタブのバッジ | `W/main.js:96-103` | 済 | |
| D09 | 行クリックで原本を開く | `W/main.js:140-145`・`P/tools_read.py:144-166` | 済 | 人だけの操作 `comp_pad_open`。Windows・macOS・Linux |
| D10 | × で送る対象から外す（人だけ） | `W/main.js:168-176`・`:217-229`・`P/tools_write.py:319-336` | 済 | 人だけの操作 `comp_pad_detach`。ファイルは残る |
| D11 | 取り込み待ちを 1 秒おきに読み直し、失敗と回復を出す。入力タブに戻れば即 | `W/main.js:195-215`・`:466-473` | 済 | |
| D12 | 添付だけの送信、本文と添付の結合、送る直前の読み直し | `W/main.js:237-258` | 済 | |
| D13 | 原本を日付のフォルダーへ写す。同名は連番 | `P/attachments.py:292-325` | 済 | アプリのデータ領域の `attachments/` に置く |
| D14 | Word・Excel・PowerPoint・PDF を文字にする。隣に保存する | `P/attachments.py:283-289`・`:328-359` | 済 | Edge などが作る PDF の、形が同じで符号の違う字（⼿・⽇・⻑）は、探す時に普通の字に戻す（元は戻さないので「手引き」で当たらない） |
| D15 | 画像の文字の読み取り（AI の目） | `P/attachments.py:60-68`・`:133-147` | 済 | 案 2。`comp_pad_attachments` の `get` → `write_text`。AI がいない・2 分答えない時は Windows の OCR |
| D16 | 画像の文字の読み取り（Windows の OCR） | `P/attachments.py:153-204` | 済 | AI が待ち受けていない時と、設定で選んだ時に働く |
| D17 | 画像の文字の読み取り（外に置いた NDLOCR-Lite） | `P/ndl_ocr.py:40-197` | 一部 | ☰ の設定から選べる。この PC の NDLOCR-Lite（v1.1.3）は、元のアプリが求めるモデルより古く、元のアプリでも読めない。`cv2`・`networkx` などは、元と同じく自分では入れない |
| D18 | 読み取り方法の選択と、失敗時の切り替え | `P/attachments.py:79-127`・`:210-234` | 済 | 案 2・7。AI がいない時と、NDLOCR-Lite を読み込めない時に、本物の Windows の OCR に切り替わった |
| D19 | 読み取り前の画像の形式そろえ | `P/attachments.py:237-280` | 済 | |
| D20 | 日本語の読み取り結果の余分な空白を詰める | `P/ocr_join.py:20-122` | 済 | Windows の OCR と一緒に働く。「エラー」の先頭を漢字の「工」と読むような読み違いは直さない（元と同じ） |
| D21 | 書き込みが終わるのを待ってから取り込む | `P/ingestion.py:47-71` | 済 | |
| D22 | 先に一覧へ出し、変換は後から追い付く | `P/ingestion.py:158-237` | 済 | |
| D23 | 1 行 60 字の要約（見出し・コードの囲みを飛ばす） | `P/ingestion.py:83-115` | 済 | |
| D24 | メモに残す添付の形（原本・変換した文字へのリンク） | `P/ingestion.py:118-150`・`P/browse.py:59-63`・`:89-148` | 済 | 盤の `attachments` に場所だけを残す。変換した文字は原本の隣の `.md` |
| D25 | 5 分送られなければ単独のメモにする | `P/ingestion.py:263-300`・`:330-361`・`P/pending.py:43` | 済 | |
| D26 | 取り込み待ちを保存し、落ちても次の起動で戻す | `P/pending.py:121-165`・`:196-225` | 済 | |
| D27 | 取り出しを二段にし、途中で落ちても失わない | `P/pending.py:246-300` | 済 | |
| D28 | 終了時に残りを未分類へ書き出す | `P/ingestion.py:303-327`・`P/workers.py:231-294` | 済 | 書けなかった分は次の起動で戻る |
| D29 | 画像の縮小版・原寸を返す（長辺 16〜1024、原寸 8MiB まで、透過・向き） | `P/tools_read.py:61-88`・`:135-141`・`P/browse.py:217-246` | 済 | `comp_pad_attachments(action="get")` |
| D30 | データ領域の外のパスを読まない・開かない | `P/browse.py:199-214`・`:249-265` | 済 | |

## 5. スクリーンショットの見張りと常駐

| ID | 機能 | 元の場所 | 状態 | 備考・案 |
|---|---|---|---|---|
| E01 | 撮ったスクリーンショットを自動で取り込む | `P/watcher.py:201-256`・`P/ingestion.py:240-252` | 一部 | 案 3・4。見本のフォルダーと本物の PNG で確かめた。OS が撮った物が保存先に入る所は未確認 |
| E02 | Windows・macOS・Linux の保存先を自動で見つける | `P/watcher.py:47-89` | 一部 | 案 4。Windows で場所が分かる所まで実機で確かめた。macOS と Linux は代役 |
| E03 | 見張るフォルダーの設定（複数可） | `P/watcher.py:92-137`・`:269-341` | 済 | 案 7。☰ の中の「⚙ 設定」 |
| E04 | 起動していない間の直近 10 分を拾い直す。二重に取り込まない | `P/watcher.py:140-225`・`P/workers.py:181-187` | 済 | 取り込んだ物を 1 枚ずつ覚えるので、途中で落ちても二重にならない |
| E05 | 窓を閉じても裏で動き続ける | `M:22`・`M:24`・`P/workers.py:128-179` | 済 | 案 3。窓を閉じても、起こしたホスト（か端末）が終わるまで見張る |
| E06 | 生きているかとデータの場所を返す道具 | `P/app.py:27-31` | 済 | `comp_pad_docs(action="list")` の `home` |
| E07 | 明るい・暗いテーマ | `W/index.html:8-10` | 済 | UI キット |

## 6. ファイルとの行き来

| ID | 機能 | 元の場所 | 状態 | 備考・案 |
|---|---|---|---|---|
| F01 | 月とカテゴリごとの Markdown に残す | `P/storage.py:23-89` | 済 | 案 6。`action="export"` と ☰ の「出し入れ」。元の読み取りコードで読み直して一致 |
| F02 | その形の Markdown を読む（古い書き方・壊れた塊も） | `P/storage.py:92-166`・`P/browse.py:89-148` | 済 | 案 6。読めない塊は飛ばさず、場所を知らせる |
| F03 | 期間で取り出す（境界を含む） | `P/storage.py:169-196` | 済 | `start`・`end`。☰ の「思い出す」でも、言葉を空にすれば期間の全部が出る |
| F04 | 前身のアプリのメモの取り込み（試し実行・二度流しても同じ） | `R/scripts/import_ainotebook_to_pad.py:84-210` | 済 | 案 6。`action="import"` と ☰ の「出し入れ」。取り込み元の場所は人が選ぶ |
| F05 | 保存済みの要約・空白の手直し | `R/scripts/fix_pad_code_fence_summaries.py:221`・`R/scripts/fix_pad_ocr_spacing.py:111` | 済 | 取り込む時に直す。元のファイルは変えない |
| F06 | 画像の文字の読み取りのやり直し（日付・方法を選ぶ） | `R/scripts/reocr_pad_attachments.py:109-118` | 済 | `comp_pad_attachments` の `unread` と `reread` |

## 7. まとめ・分析

| ID | 機能 | 元の場所 | 状態 | 備考・案 |
|---|---|---|---|---|
| G01 | 期間とトピックを決めて、漏れなく取り出す | `K/pad-analysis/process.py:30-32` | 済 | `start`・`end`・`topic`・`oldest_first`。200 件を超える分は `offset` で最後まで読む |
| G02 | 期間の要約・トピックの集約・やることの抜き出し・傾向 | `K/pad-analysis/SKILL.md:42-62` | 済 | 案 8。`skills/comp-pad/analysis.md` |
| G03 | 1 日のまとめ | `K/pad-daily-summary/SKILL.md:24-98` | 済 | 同上の「5. 1 日のまとめ」 |
| G04 | 予定・画面の履歴との突き合わせ | `K/pad-analysis/SKILL.md:99-141`・`K/pad-daily-summary/SKILL.md:46-75` | 一部 | 同上の「3. ほかの記録と突き合わせる」。予定と履歴は代役で試した。本物では未確認 |
| G05 | 答えに出典と画像を添える | `K/pad-analysis/SKILL.md:142-176` | 済 | 同上の「4. 答え方」。AI は画像を自分で見られる（元は見られない） |

## 8. ルールに合わせて形を変える物

機能は落とさず、`docs/architecture.md` のルールを守る形に置き換える。

1. **分類（L01: アプリは LLM を呼ばない）** — 接続中の AI が `comp_pad_listen` で受けて仕分ける。AI がいない間のメモは未分類で残り、次に待ち受けた時に届く。
2. **AI の目による文字の読み取り（L01）** — 接続中の AI が `comp_pad_attachments` で画像を受け取り、読んだ文字を書き戻す。AI がいない時は、LLM ではない Windows の OCR か NDLOCR-Lite で読む。
3. **常駐（MCP の親が終わるとアプリも終わる）** — 窓を閉じてもアプリは動き続け、見張りも止まらない。終わるのは、起こしたホストか端末が閉じた時。人が `--open-on-start` で先に起動した物には、後から AI が相乗りする。ログイン時の自動起動が要るなら SDK に口を足す。
4. **見張り（M02・M06: 起動しただけで仕事をしない、P01: ホームを推測しない）** — 初めから有効で、人が窓を開いた時に始まる。ホストが起動しただけ・AI がツールを使っただけでは、画面を写した物を取り込まない。始まる前の直近 10 分の分は、開いた時に拾う。保存先は OS に聞く（Windows は「画像」フォルダー、macOS は `screencapture` の設定、Linux は `xdg-user-dir`）。画面の無い起動（`--ui headless`）では、人が決めたフォルダーだけを見張る。
5. **意味検索（D01・R03: ほかのアプリの部品を使わない、写さない）** — SDK の公開の口を使う。増分の索引と文字の一致での検索は `comp_sdk.text_index`（`comp-note` から移した物）、意味検索は `comp_sdk.embedding`（新しく足した物。`comp-note` の検索は文字の一致だけ）。索引は箱ごとに `index/`、モデルはデータ領域の `models/`（一時フォルダーに同じモデルがあれば写す。無ければ、人が ☰ の「思い出す」のボタンで取得する）。モデルが使えない時は、その旨を返し、過去の月は語の重なりで、当月は文字の一致で探す。
6. **月とカテゴリごとの Markdown（盤は 1 つのファイル）** — 箱が正。Markdown は書き出しと取り込みで行き来する（`notes_md.py` が形、`transfer.py` が出し入れ）。書き出しは毎回新しいフォルダーを作る。取り込みは、メモの id を時刻と中身から決めるので、二度流しても、箱の中で仕分け直したり直したりした後でも増えない。カテゴリ名はファイル名に使える字だけを許している。
7. **設定（P01・P02）** — アプリのデータ領域の `settings.json` に置き、☰ の「⚙ 設定」で変える（人だけの操作）。鍵の名前は元と同じ `watch_dir`・`ocr_engine`・`ndlocr_dir` に、止めるための `watch` を足した。環境変数は `COMP_PAD_WATCH_DIR`・`COMP_PAD_OCR_ENGINE`・`COMP_PAD_NDLOCR_DIR`。
8. **分析と 1 日のまとめ（L01）** — 手順を `skills/comp-pad/analysis.md`（`SKILL.md` の §7 から読む）に書き、AI が `comp_pad_entries` で集めて書く。予定や画面の履歴は、AI の側にその道具がある時だけ使う。
9. **箱の大きさ（盤は 1 つのファイル）** — 版の履歴は SDK が前の版との差分で持つ。200 字のメモ 2,000 件（1.4 MB）の箱に 200 回書き足して、履歴は 7.5 MB、1 件の追加は 0.03 秒。

## 9. 残り

作る物は残っていない。「一部」の 5 つは、次の理由で「済」にしていない。

| 物 | 残っていること |
|---|---|
| B01 | AI がいない間は分類されない（案 1 のとおりで、作り足す物は無い） |
| D17 | 新しいモデルの入った NDLOCR-Lite と、`cv2` などの部品がある環境で読めること。この PC では元のアプリでも読めないので、比べる物が無い |
| E01・E02 | Win+PrintScreen で撮った物が、取り込み待ちに出る（本物の保存先はテストで触らない）。macOS と Linux の保存先 |
| G04 | 本物の予定と画面の履歴での突き合わせ |

「済」のうち、作った見本でしか確かめていない物は次のとおり。

| 物 | 確かめること |
|---|---|
| F01・F02・F04・F05 | 以前のメモの本物。☰ の「出し入れ」で、まず「何が入るか数える」で件数と「読めなかった所」を見てから取り込む |
| A08・C15・D09 | 押すと、既定のアプリで実際に開く |
| G02・G03・G05 | 意味検索が使える状態での、うろ覚えからのまとめ |

## 10. 元と違う所

画面の大きさ・配置・文言・制限は元と同じ。違うのは次だけ。

- 右上の ☰。共通の仕組み（AI との会話・変更の履歴と取り消し・資料・文書の操作）と「AI に仕分けを頼む」が入っている。普段は閉じている。
- 配色。明るい・暗いは、ほかの comp-* と同じく OS の設定か ☰ の中の切り替えに従う（元は親アプリのテーマに従う）。
- 仕分けの時機。元はアプリが自分で LLM を呼んで分類する。こちらは接続中の AI が分類するので、AI がいない間のメモは未分類のまま残る（§8 の 1）。
- 設定の画面。元には画面が無く、設定ファイルの鍵を手で書く。こちらは ☰ の「⚙ 設定」。見張りを止める項目も足した（元は、止めるには無いフォルダーを指す）。
- 見張りの始まり。元は起動と同時、こちらは窓を開いた時（§8 の 4）。
- 見張りの仕組み。元は watchdog の通知、こちらは 1 秒おきの見回り。届くまでが最大 1 秒延び、依存が 1 つ減る。見張り始めた時に無かったフォルダーも、出来れば見張る。
- 画像を読む人。元はアプリが自分で LLM を呼ぶ。こちらは待ち受けている AI に渡し、いなければ Windows の OCR で読む（§8 の 2）。
- 設定のフォルダーに `~` は使えない（完全な場所で書く）。
- ☰ の中の「思い出す」と「出し入れ」。元は、意味検索は AI からだけ、取り込みはスクリプト。「入力」と「探す」の画面は変えていない。
- 意味検索の中身。元は、過去の月のメモを LLM で概念の網（グラフ）にし、語が概念の名前に当たった物も返す。アプリは LLM を呼べない（L01）ので、代わりに過去の月を語の重なりでも探して返す（`past_by_words`）。また、元が索引に入れない画像の文字と文書の中身も、過去の月の意味検索で当たる。
- 取り込みで、元の読み手が捨てる物も拾う。本文の中の区切り線で切れた続きは前のメモに戻し、読めない塊は場所を知らせる。文の中に書かれたリンクは添付と見なさず、文ごと本文に残す（元は、その行の文を見せない）。同じ名前で中身の違う添付は、番号を付けて両方残す（元は、前からある方だけを残して知らせる）。
- 部首の字に化けた PDF でも探せる。元は、Edge などが作った PDF の「手」「日」「長」「西」などが別の字のまま残り、打った言葉で当たらない。残したファイルは変えず、探す時と見せる時に普通の字に戻す。
- 取り込む時刻と書き出す時刻は、元と同じ日本時間・秒まで。箱の中の時刻は時差付き。
- 保存の形。元は月とカテゴリごとの Markdown、こちらは 1 つの箱（§8 の 6）。送信後に出る保存先も箱のファイルになる。

## 11. 元でも無い物（移植の対象外）

- 元でも未着手: カテゴリの名前変更・統合・メモの付け替え、AI による仕分けのやり直し（`R/plan/done/PAD3.md:58-64`）。
- 元で廃止済み: タスクトレイ、固定ポート、SSE の通知。

## 12. 「済」を確かめた方法

「画面」は、隔離したデータで本物のプロセスを起こし、Edge（画面なし・760×480）で実際に操作した物（2026-12-17）。OS の既定のアプリで開く所（A08・C15・D09）は、渡す場所までを確かめ、アプリは起こしていない。ほかは `tests/` のテスト。

| ID | 確かめた方法 |
|---|---|
| A01〜A09・A11・A12 | 画面。A04 は `test_empty_notes_are_refused`、A09 は `test_a_note_written_in_the_gui_is_sorted_by_the_ai_and_found_by_both` も |
| A10 | `test_the_gui_and_the_ai_recall_a_past_note_with_other_words`（AI の口で `add_entry`） |
| B02・B03 | `expertise/rules/pad.md` を `comp_pad_materials` で渡す。使えない名前は `test_bad_ops_are_refused_with_a_reason` |
| B04・B05 | `test_a_note_written_in_the_gui_is_sorted_by_the_ai_and_found_by_both` |
| B06 | `test_a_screenshot_is_read_by_the_ai_sent_and_found_and_never_comes_twice` |
| C01〜C15 | 画面 |
| C16・C17 | `test_the_whole_text_of_a_screenshot_is_found_with_an_excerpt`・`test_a_document_is_found_by_what_is_inside`・`test_text_that_arrives_or_changes_later_is_found` |
| C18 | `test_search_refuses_bad_filters`・`test_a_period_takes_both_ends_and_bad_ones_are_refused` |
| C19 | 画面（本物の窓・本物のモデル。§13）・`test_the_installed_library_knows_the_model_and_does_not_fetch_it`。代役のモデルでは `test_the_gui_and_the_ai_recall_a_past_note_with_other_words` |
| C20 | `test_past_months_by_meaning_and_this_month_by_any_word`・`test_the_gui_and_the_ai_recall_a_past_note_with_other_words` |
| C21 | `test_a_screenshot_recorded_twice_is_shown_twice` |
| D01〜D05・D07〜D12 | 画面 |
| D06・D30 | `test_names_contents_and_places_that_are_refused`・`test_text_outside_the_data_folder_is_not_read` |
| D13・D24 | `test_files_become_one_note_with_the_text_and_open_from_the_list` |
| D14 | `test_office_files_are_read`・`test_a_pdf_from_a_browser_is_found_by_the_letters_people_type`。画面でも、落とした 4 種類の中の言葉で当たった。見本 23 個の文字は元のアプリの関数と一致 |
| D15 | `test_a_screenshot_is_read_by_the_ai_sent_and_found_and_never_comes_twice`・`test_what_the_ai_wrote_meanwhile_is_not_replaced` |
| D16・D18・D20 | `test_pictures_and_documents_are_read_in_one_process_in_either_order`（日本語の OCR が入った Windows で、画像が先・文書が先の両方）。画面でも。NDLOCR-Lite からの切り替えは、この PC の物を読み込めない時に通した |
| D19 | `test_picture_is_normalized_for_ocr_and_cleaned_up`・`test_every_picture_format_reaches_ocr_as_png` |
| D21 | `test_a_file_still_being_written_is_waited_for` |
| D22 | `test_converting_ends_whether_or_not_the_text_could_be_read` |
| D23 | `test_the_summary_is_the_first_line_of_the_body` |
| D25・D26・D28 | `test_attachments_nobody_sent_become_notes_of_their_own` |
| D27 | `test_a_taken_item_survives_until_the_note_is_written` |
| D29 | `test_thumbnails_keep_transparency_and_stay_in_range`・`test_the_ai_gets_every_picture_in_a_form_it_can_take` |
| E03 | `test_settings_win_over_the_environment_and_bad_values_change_nothing` |
| E04 | `test_a_restart_picks_up_only_recent_ones_that_were_not_taken`・`test_one_that_could_not_be_taken_is_tried_at_the_next_start` |
| E05 | 本物の窓を × で閉じた後に、見張るフォルダー（一時の物）へ置いた画像が取り込まれ、開き直した窓の一覧に出た。閉じてすぐ開き直せることは `test_a_window_just_closed_is_opened_again_though_its_process_still_cleans_up` |
| E06 | 共通のツール（`test_sdk_public_api.py`） |
| E07 | 画面 |
| F01・F02・F04 | `test_bodies_of_the_old_tests_are_split_the_same`・`test_files_of_the_old_tests_are_read_the_same`（入力は元のテストの物）・`test_what_was_taken_in_and_written_out_reads_the_same_in_the_old_app`・`test_both_the_gui_and_the_ai_take_in_and_write_out` と画面。元のアプリの読み取りコードでも、作った 600 件・添付 346 件が一致 |
| F03 | `test_a_period_takes_both_ends_and_bad_ones_are_refused` と画面 |
| F05 | `test_split_text_of_the_old_tests_is_joined_the_same`・`test_a_summary_that_is_only_a_code_fence_is_taken_from_the_text`（どちらも入力は元のテストの物） |
| F06 | `test_rereading_picks_images_by_day_and_by_missing_text`・`test_the_ai_lists_rereads_and_is_told_what_is_wrong` |
| G01 | `test_a_long_period_is_read_to_the_end_without_a_gap` |
| G02・G03・G05 | 手順書だけを渡した別の AI に、見本の箱（265 件）で期間の傾向・トピックの集約・やることの抜き出し・1 日のまとめを書かせた（2026-12-17。意味検索は無い状態。その時の指摘で手順書を 4 か所直し、直した後は試していない） |

## 13. 本物のモデルで意味検索を確かめる手順

モデル（約 250 MB）が要るので、自動テストには入れていない。fastembed・onnxruntime の版か、`recall.py`・`comp_sdk/embedding.py`・`comp_sdk/text_index.py` を変えたら流す。

1. `COMP_APP_HOME` と `COMP_PAD_WATCH_DIR` に一時フォルダーを渡し、`venv\Scripts\python.exe -P -m comp_pad_app --scratchpad --open-on-start` を起こす。モデルは `%TEMP%\fastembed_cache` から写る（無ければ ☰ の「思い出す」のボタンで取得する）。
2. 先月より前の日付のメモを 30 件ほど入れる（☰ の「出し入れ」か、AI の `add_entry` に `at` を付ける）。当月のメモは意味では探さないので、確かめにならない。
3. 「思い出す」で、同じ言葉を含まない問いを打つ。目当てのメモが「過去の月（意味の近い順）」の上位に出て、「意味では探せていません」と出ないこと。

2026-12-17 の結果（fastembed 0.10.0・onnxruntime 1.32.0、1 行だけのメモ 30 件、問い 29 個）: 1 位が 20、3 位以内が 27。語の重なりだけで見つかるのは 4。例は次のとおり。

| 問い | 目当てのメモ | 順位 |
|---|---|---|
| 自動車の整備 | 社用車のタイヤがすり減っていたので交換を頼んだ | 1 |
| 光熱費の節約 | 電気代が先月の 1.5 倍。暖房の設定を下げる | 1 |
| 打ち合わせを短くするコツ | 会議が長い。議題を先に配ると早く終わる | 2（1 位は「発表の練習。早口になるので区切って話す」） |
| 新入社員の受け入れ準備 | 新人の田村さんは来月から。机と PC を用意する | 4 |
| 返却の期限 | 図書館で借りた本は 30 日までに返す | 4 |

同じメモを元の形（月ごとの Markdown）で元の分け方・同じモデルで探すと、1 位が 9、3 位以内が 26。元は、40 字以上の段落が無い月のファイルを、丸ごと 1 かたまりにするため（元にある、LLM で作る概念の網は比べていない）。全部が 40 字以上なら、どちらも 1 位が 23、3 位以内が 29 で同じ。長短が混じる月は比べていない。
